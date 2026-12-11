from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from core.config.paths import DIR_OUT
from core.export.epub import deduplicate_entries
from core.export.epub.chapters import _collect_printed_toc_items, _ordered_paragraphs, _toc_norm_key
from core.export.epub.headings import is_printed_toc_page, is_toc_title_text
from core.export.epub.text_utils import _clean_ruby, _plain_key
from core.export.exporters import export_light_novel, save_ocr_backup
from core.gemini import parse_inline_bold_spans
from core.gemini.markup import strip_structure_tags
from core.ocr import OCRParagraph, TextSpan, is_scene_break_text, merge_consecutive_special_paragraphs
from ui.workers.review.content_check import apply_review_commands, format_commands_ko


class MissingTocWorkerMixin:
    @staticmethod
    def _is_missing_toc_candidate_page(by_page, p_no: int, prev_was_non_text: bool) -> bool:
        ent = by_page.get(p_no)
        if ent is None:
            return True
        if ent.get("type") == "illustration":
            return not (p_no == 1 and ent.get("is_cover", False))
        paras = _ordered_paragraphs(ent.get("paragraphs", []))
        if not paras:
            return True
        if is_printed_toc_page(paras):
            return False
        if prev_was_non_text:
            return True
        total_chars = sum(len(_clean_ruby(pr.plain_text).strip()) for pr in paras)
        if len(paras) <= 8 or total_chars <= 420:
            return True
        for pr in paras[:3]:
            t = _clean_ruby(pr.plain_text).strip()
            if not t:
                continue
            if pr.is_heading or pr.is_toc_candidate or pr.is_all_bold:
                return True
            if len(t) <= 45 and not t.startswith(("「", "『", "（", "(")) and not t.endswith(("。", "、", "」", "』")):
                return True
        return False

    def _apply_recovered_chapter(self, item, ordered, by_page, part_meta_by_page, remaining_titles):
        p_no = item["page_no"]
        title = item["chapter_title"]
        para_idx = item["para_index"]
        need_reocr = item["need_full_reocr"]
        commands = list(item.get("commands", []) or [])
        raw_paras = item["paragraphs"]
        if title in remaining_titles:
            remaining_titles.remove(title)

        ent = by_page.get(p_no)
        if ent is not None and ent.get("type") == "illustration":
            ent["chapter_title"] = title
            self.log.emit(f"[누락 목차 이미지 장 분할] p{p_no}: '{title}'" + (f" ({item['reason']})" if item.get("reason") else ""))
            return ordered, True

        cmd_descs = []
        if (ent is None or ent.get("type") != "text") and raw_paras:
            new_paras = []
            has_title_in_paras = False
            t_key = _plain_key(title)
            for r_idx, r_txt in enumerate(raw_paras):
                clean_r = strip_structure_tags(r_txt).strip()
                if not clean_r:
                    continue
                is_t = (_plain_key(clean_r) == t_key) or (r_idx == 0 and len(clean_r) <= 65 and _plain_key(clean_r) in t_key)
                if is_t and not has_title_in_paras:
                    new_paras.append(OCRParagraph(spans=[TextSpan(title, True)], is_heading=True, heading_level=1, block_type="chapter_heading", reading_order=len(new_paras), is_toc_candidate=True))
                    has_title_in_paras = True
                else:
                    new_paras.append(
                        OCRParagraph(
                            spans=parse_inline_bold_spans(clean_r, False),
                            is_scene_break=is_scene_break_text(clean_r),
                            reading_order=len(new_paras),
                        )
                    )
            if not has_title_in_paras:
                new_paras.insert(0, OCRParagraph(spans=[TextSpan(title, True)], is_heading=True, heading_level=1, block_type="chapter_heading", reading_order=0, is_toc_candidate=True))
                for idx_u, p_u in enumerate(new_paras):
                    p_u.reading_order = idx_u
            src_name, p_idx_m, part_m, fp_m = part_meta_by_page.get(p_no, ("", 0, None, ""))
            if ent is not None:
                ent["type"] = "text"
                ent.pop("image", None)
                ent.pop("image_path", None)
                ent.pop("chapter_title", None)
                ent["paragraphs"] = new_paras
                ent["ocr_error"] = ""
            elif part_m is not None:
                new_ent = {
                    "type": "text",
                    "page_no": p_no,
                    "source_name": src_name,
                    "source_part_index": p_idx_m,
                    "source_key": ent.get("source_key", "") if ent else "",
                    "page_fingerprint": fp_m,
                    "paragraphs": new_paras,
                    "ocr_error": "",
                }
                if ent is not None:
                    ordered = [new_ent if int(e.get("page_no", 0)) == p_no else e for e in ordered]
                else:
                    ordered.append(new_ent)
                by_page[p_no] = new_ent
        elif ent is not None and ent.get("type") == "text":
            paras = _ordered_paragraphs(ent.get("paragraphs", []))
            t_key = _plain_key(title)
            if commands:
                old_text = self._paragraphs_to_editable_text(paras)
                prev_ent = by_page.get(p_no - 1)
                next_ent = by_page.get(p_no + 1)
                prev_txt = self._paragraphs_to_editable_text(prev_ent.get("paragraphs", [])) if prev_ent and prev_ent.get("type") == "text" else ""
                next_txt = self._paragraphs_to_editable_text(next_ent.get("paragraphs", [])) if next_ent and next_ent.get("type") == "text" else ""
                new_text, cmd_descs, _ = apply_review_commands(old_text, commands, prev_txt, next_txt, allowed_funcs={"plus", "replace"})
                if cmd_descs and new_text:
                    prev_heading_map = {
                        _plain_key(p.plain_text): (p.is_heading, p.heading_level, p.block_type, p.is_toc_candidate, p.is_bic_candidate, p.is_toc_entry)
                        for p in paras
                        if p.plain_text.strip()
                    }
                    new_paras = self._editable_text_to_paragraphs(new_text)
                    for np_obj in new_paras:
                        if np_obj.is_toc_candidate and not np_obj.is_heading:
                            np_obj.is_heading = True
                            np_obj.heading_level = 1
                            np_obj.block_type = "chapter_heading"
                        elif np_obj.is_bic_candidate and not np_obj.is_heading:
                            np_obj.is_heading = True
                            np_obj.heading_level = 2
                            np_obj.block_type = "divider"
                        k = _plain_key(np_obj.plain_text)
                        if k in prev_heading_map:
                            ih, hl, bt, itc, ibc, ite = prev_heading_map[k]
                            if ih and not np_obj.is_heading:
                                np_obj.is_heading = ih
                                np_obj.heading_level = hl
                                np_obj.block_type = bt
                            if itc and not np_obj.is_bic_candidate:
                                np_obj.is_toc_candidate = True
                            if ibc and not np_obj.is_toc_candidate:
                                np_obj.is_bic_candidate = True
                            if ite:
                                np_obj.is_toc_entry = True
                                np_obj.block_type = bt
                    paras = new_paras

            matched_heading = any(
                p.is_toc_candidate and (_plain_key(p.plain_text) == t_key or (t_key and t_key in _plain_key(p.plain_text)))
                for p in paras
            )
            if matched_heading and not cmd_descs:
                return ordered, False
            if not matched_heading:
                if cmd_descs:
                    for p in paras:
                        pk = _plain_key(p.plain_text)
                        if pk == t_key or (t_key and t_key in pk):
                            p.is_toc_entry = False
                            p.is_scene_break = False
                            p.is_heading = True
                            p.heading_level = 1
                            p.block_type = "chapter_heading"
                            p.is_toc_candidate = True
                            p.is_bic_candidate = False
                            matched_heading = True
                            break
                if not matched_heading:
                    if 0 <= para_idx < len(paras) and (_plain_key(paras[para_idx].plain_text) == t_key or _plain_key(paras[para_idx].plain_text) in t_key or t_key in _plain_key(paras[para_idx].plain_text)):
                        tp = paras[para_idx]
                        tp.is_toc_entry = False
                        tp.is_scene_break = False
                        tp.is_heading = True
                        tp.heading_level = 1
                        tp.block_type = "chapter_heading"
                        tp.is_toc_candidate = True
                        tp.is_bic_candidate = False
                        tp.spans = [TextSpan(title, tp.is_all_bold)]
                    else:
                        paras.insert(
                            0,
                            OCRParagraph(
                                spans=[TextSpan(title, True)],
                                is_heading=True,
                                heading_level=1,
                                block_type="chapter_heading",
                                reading_order=0,
                                is_toc_candidate=True,
                            ),
                        )
                        for idx_u, p_u in enumerate(paras):
                            p_u.reading_order = idx_u
            ent["paragraphs"] = paras

        cur_ent = by_page.get(p_no)
        if cur_ent and cur_ent.get("type") == "text":
            if cmd_descs:
                self.page_commands.emit(p_no, list(cmd_descs))
                reason_ko = format_commands_ko(cmd_descs)
                log_msg = f"[누락 목차 복구] {reason_ko}" if reason_ko else f"[누락 목차 복구] '<title>{title}</title>' 추가"
            else:
                log_msg = f"[누락 목차 복구] '<title>{title}</title>' 추가"
            self.page_status.emit(p_no, "성공", log_msg, self._paragraphs_to_editable_text(cur_ent.get("paragraphs", [])))
        self.log.emit(f"[누락 목차 이미지 복구] p{p_no}: '{title}'" + (f" ({item['reason']})" if item.get("reason") else ""))
        return ordered, True

    def _recover_missing_toc_chapters(self, transcriber, ordered, chapters, epub_path, part_meta_by_page, original_loader, backup_dir, design):
        toc_items = _collect_printed_toc_items(ordered)
        if not toc_items:
            return ordered, chapters
        toc_titles = [(t, fk, sk) for t, fk, sk, _ in toc_items]

        ch_list = []
        for ch in chapters:
            if not ch.title or is_toc_title_text(ch.title):
                continue
            pages_in_ch = [int(it.get("page_no", 0)) for it in ch.items if int(it.get("page_no", 0)) > 0]
            first_p = min(pages_in_ch) if pages_in_ch else 0
            ch_list.append((ch.title, _toc_norm_key(ch.title), first_p))

        anchor_page_by_toc_idx = {}
        used_ch = set()
        for t_idx, (_, t_full_key, t_suffix_key) in enumerate(toc_titles):
            for c_idx, (_, c_key, c_page) in enumerate(ch_list):
                if c_idx in used_ch or c_page <= 0:
                    continue
                if c_key == t_full_key or (t_suffix_key and len(t_suffix_key) >= 3 and (c_key == t_suffix_key or c_key.endswith(t_suffix_key) or t_full_key in c_key)):
                    anchor_page_by_toc_idx[t_idx] = c_page
                    used_ch.add(c_idx)
                    break

        missing_indices = [idx for idx in range(len(toc_titles)) if idx not in anchor_page_by_toc_idx]
        if not missing_indices:
            return ordered, chapters

        local_promoted = 0
        still_missing = []
        for m_idx in missing_indices:
            t_title, t_full_key, t_suffix_key = toc_titles[m_idx]
            found_local = False
            for entry in ordered:
                if entry.get("type") != "text":
                    continue
                p_no = int(entry.get("page_no", 0))
                paras = _ordered_paragraphs(entry.get("paragraphs", []))
                if is_printed_toc_page(paras):
                    continue
                for pr in paras:
                    pk = _plain_key(pr.plain_text)
                    if not pk:
                        continue
                    is_match = (pk == t_full_key) or (t_suffix_key and len(t_suffix_key) >= 3 and (pk == t_suffix_key or pk.endswith(t_suffix_key)))
                    if not is_match:
                        continue
                    if not pr.is_toc_candidate:
                        pr.is_toc_entry = False
                        pr.is_scene_break = False
                        pr.is_heading = True
                        pr.heading_level = 1
                        pr.block_type = "chapter_heading"
                        pr.is_toc_candidate = True
                        pr.is_bic_candidate = False
                        local_promoted += 1
                        self.page_status.emit(p_no, "성공", f"[누락 목차 복구] '<title>{t_title}</title>' 태그 승격", self._paragraphs_to_editable_text(paras))
                    anchor_page_by_toc_idx[m_idx] = p_no
                    found_local = True
                    break
                if found_local:
                    break
            if not found_local:
                still_missing.append(m_idx)
        missing_indices = still_missing
        if local_promoted > 0:
            ordered = deduplicate_entries(sorted(ordered, key=lambda entry: int(entry.get("page_no", 0))))
            save_ocr_backup(backup_dir, ordered)
            _, chapters = export_light_novel(DIR_OUT, epub_path.stem, ordered, epub_path, self.opts.save_txt_folder, True, design)
            self.chapters_updated.emit([c.title for c in chapters if c.title])
        if not missing_indices:
            return ordered, chapters

        if any(toc_items[m_idx][3] is None for m_idx in missing_indices):
            toc_images = []
            for entry in ordered:
                p_no_e = int(entry.get("page_no", 0))
                if p_no_e <= 0:
                    continue
                is_toc_ent = False
                if entry.get("type") == "illustration" and entry.get("toc_entries"):
                    is_toc_ent = True
                elif entry.get("type") == "text" and is_printed_toc_page(_ordered_paragraphs(entry.get("paragraphs", []))):
                    is_toc_ent = True
                if is_toc_ent:
                    im = original_loader(p_no_e)
                    if im is not None:
                        toc_images.append((p_no_e, im))
                    if len(toc_images) >= 4:
                        break
            if toc_images:
                need_titles = [t for t, _, _, pn in toc_items if pn is None]
                try:
                    extracted_nums = transcriber.extract_toc_page_numbers(
                        need_titles, toc_images, cancelled_fn=lambda: self._cancelled, log_cb=self._log_and_track
                    )
                    self._emit_token_usage(transcriber)
                    if extracted_nums:
                        ext_by_key = {_plain_key(k): v for k, v in extracted_nums.items() if _plain_key(k)}
                        new_items = []
                        for t, fk, sk, pn in toc_items:
                            if pn is None:
                                pn = extracted_nums.get(t) or ext_by_key.get(_plain_key(t)) or ext_by_key.get(fk)
                            new_items.append((t, fk, sk, pn))
                        toc_items = new_items
                except InterruptedError:
                    return ordered, chapters
                except Exception as exc:
                    self.log.emit(f"[목차 페이지 번호 추출 실패] {exc}")

        max_page_no = max([int(e.get("page_no", 0)) for e in ordered] + list(part_meta_by_page.keys()), default=1)
        by_page = {int(entry.get("page_no", 0)): entry for entry in ordered}
        header_loader = getattr(transcriber, "_header_loader", None)
        remaining_titles = [toc_items[m_idx][0] for m_idx in missing_indices]

        def _build_page_meta(p_no: int):
            ent = by_page.get(p_no)
            if ent is None:
                return {"page_no": p_no, "type": "missing_or_blank", "preview": ""}
            if ent.get("type") == "illustration":
                return {"page_no": p_no, "type": "illustration", "reason": ent.get("reason", ""), "preview": ""}
            paras = _ordered_paragraphs(ent.get("paragraphs", []))
            return {"page_no": p_no, "type": "text", "para_count": len(paras), "lines": self._paragraphs_to_line_dict(paras)}

        def _get_header_img(p_no: int):
            if callable(header_loader):
                h_im = header_loader(p_no)
                if h_im is not None:
                    return h_im
            full_im = original_loader(p_no)
            if full_im is not None and full_im.height >= 20:
                h_px = max(1, int(round(full_im.height * 0.10)))
                return full_im.crop((0, 0, full_im.width, h_px))
            return None

        def _pick_unvisited_near(target_p: int, lo: int, hi: int, visited: set):
            best = None
            best_dist = 10**9
            for cand in range(lo, hi + 1):
                if cand in visited:
                    continue
                d = abs(cand - target_p)
                if d < best_dist:
                    best_dist = d
                    best = cand
            return best

        recovered_total = 0
        guided_indices = [m_idx for m_idx in missing_indices if toc_items[m_idx][3] is not None]
        fallback_indices = [m_idx for m_idx in missing_indices if toc_items[m_idx][3] is None]

        if guided_indices:
            self.progress_stage.emit(f"5/5 누락 목차 상단 번호 기반 탐색 (0/{len(guided_indices)})")
            self.progress.emit(0, len(guided_indices))
            self.log.emit(f"누락된 인쇄 목차 {len(guided_indices)}개 감지 → 상단 페이지 번호 기반 반복 탐색 시작")

        for g_step, m_idx in enumerate(guided_indices, start=1):
            if self._cancelled:
                return ordered, chapters
            t_title, _, _, target_printed = toc_items[m_idx]
            low = next((anchor_page_by_toc_idx[j] + 1 for j in range(m_idx - 1, -1, -1) if j in anchor_page_by_toc_idx), 1)
            high = next((anchor_page_by_toc_idx[j] - 1 for j in range(m_idx + 1, len(toc_titles)) if j in anchor_page_by_toc_idx), max_page_no)
            low = max(1, low)
            high = min(max_page_no, high)
            if low > high:
                self.progress_stage.emit(f"5/5 누락 목차 상단 번호 기반 탐색 ({g_step}/{len(guided_indices)})")
                self.progress.emit(g_step, len(guided_indices))
                continue

            cur_p = None
            for j in range(m_idx - 1, -1, -1):
                if j in anchor_page_by_toc_idx and toc_items[j][3] is not None:
                    cur_p = anchor_page_by_toc_idx[j] + (target_printed - toc_items[j][3])
                    break
            if cur_p is None:
                for j in range(m_idx + 1, len(toc_titles)):
                    if j in anchor_page_by_toc_idx and toc_items[j][3] is not None:
                        cur_p = anchor_page_by_toc_idx[j] - (toc_items[j][3] - target_printed)
                        break
            if cur_p is None:
                cur_p = (low + high) // 2
            cur_p = max(low, min(high, cur_p))

            def _same_physical_origin(pa: int, pb: int) -> bool:
                ma = part_meta_by_page.get(pa)
                mb = part_meta_by_page.get(pb)
                if not ma or not mb:
                    return False
                if ma[0] != mb[0]:
                    return False
                part_a, part_b = ma[2], mb[2]
                if part_a is not None and part_b is not None:
                    ok_a = getattr(part_a, "side_crop_origin_key", "")
                    ok_b = getattr(part_b, "side_crop_origin_key", "")
                    if ok_a and ok_a == ok_b:
                        return True
                    sn_a = getattr(part_a, "split_note", "")
                    sn_b = getattr(part_b, "split_note", "")
                    if sn_a.startswith("본문·삽화 분할") and sn_b.startswith("본문·삽화 분할"):
                        return True
                return False

            visited = set()
            found_item = None
            last_dir = 0
            none_streak = 0
            max_iters = 12
            for _ in range(max_iters):
                if self._cancelled or low > high:
                    break
                if cur_p in visited or cur_p < low or cur_p > high:
                    cur_p = _pick_unvisited_near(cur_p, low, high, visited)
                    if cur_p is None:
                        break
                visited.add(cur_p)

                ent_cur = by_page.get(cur_p)
                if ent_cur is not None and ent_cur.get("type") == "text":
                    if is_printed_toc_page(_ordered_paragraphs(ent_cur.get("paragraphs", []))):
                        low = max(low, cur_p + 1)
                        cur_p = min(high, cur_p + 1)
                        continue

                try:
                    res = transcriber.check_page_for_missing_chapter(
                        t_title,
                        cur_p,
                        _build_page_meta(cur_p),
                        page_image=original_loader(cur_p),
                        header_image=_get_header_img(cur_p),
                        cancelled_fn=lambda: self._cancelled,
                        log_cb=self._log_and_track,
                    )
                    self._emit_token_usage(transcriber)
                except InterruptedError:
                    return ordered, chapters
                except Exception as exc:
                    self.log.emit(f"[누락 목차 확인 실패] '{t_title}' p{cur_p}: {exc}")
                    break

                if res.get("found"):
                    found_item = res
                    break

                cur_printed = res.get("printed_page_no")
                if cur_printed is not None:
                    none_streak = 0
                    diff = target_printed - cur_printed
                    self.log.emit(f"[누락 목차 탐색] '{t_title}' p{cur_p}: 미발견 · 상단 번호={cur_printed} (목표={target_printed}, 차이={diff:+d})")
                    if diff > 0:
                        last_dir = 1
                        base_p = cur_p
                        while base_p + 1 <= high and _same_physical_origin(cur_p, base_p + 1):
                            visited.add(base_p + 1)
                            base_p += 1
                        low = max(low, base_p + 1)
                        cur_p = max(low, min(high, base_p + diff))
                    elif diff < 0:
                        last_dir = -1
                        base_p = cur_p
                        while base_p - 1 >= low and _same_physical_origin(cur_p, base_p - 1):
                            visited.add(base_p - 1)
                            base_p -= 1
                        high = min(high, base_p - 1)
                        cur_p = max(low, min(high, base_p + diff))
                    else:
                        adj = _pick_unvisited_near(cur_p, max(low, cur_p - 1), min(high, cur_p + 1), visited)
                        if adj is None:
                            break
                        cur_p = adj
                else:
                    none_streak += 1
                    self.log.emit(f"[누락 목차 탐색] '{t_title}' p{cur_p}: 미발견 · 상단 번호 미검출 (다음 페이지 추정)")
                    if last_dir != 0:
                        step = 1 if none_streak == 1 else 2
                        cand = max(low, min(high, cur_p + last_dir * step))
                        adj = _pick_unvisited_near(cand, low, high, visited)
                    else:
                        adj = _pick_unvisited_near(cur_p, low, high, visited)
                    if adj is None:
                        break
                    cur_p = adj

            if found_item is not None:
                ordered, ok = self._apply_recovered_chapter(found_item, ordered, by_page, part_meta_by_page, remaining_titles)
                if ok:
                    recovered_total += 1
                    anchor_page_by_toc_idx[m_idx] = found_item["page_no"]
            else:
                self.log.emit(f"[누락 목차 미발견] '{t_title}' (목표={target_printed}p)")

            self.progress_stage.emit(f"5/5 누락 목차 상단 번호 기반 탐색 ({g_step}/{len(guided_indices)})")
            self.progress.emit(g_step, len(guided_indices))

        if fallback_indices and not self._cancelled:
            intervals = []
            cur_group = []
            cur_range = None
            for m_idx in fallback_indices:
                prev_p = next((anchor_page_by_toc_idx[j] for j in range(m_idx - 1, -1, -1) if j in anchor_page_by_toc_idx), 1)
                next_p = next((anchor_page_by_toc_idx[j] for j in range(m_idx + 1, len(toc_titles)) if j in anchor_page_by_toc_idx), max_page_no)
                rng = (max(1, prev_p), min(max_page_no, next_p))
                if cur_range == rng:
                    cur_group.append(toc_titles[m_idx][0])
                else:
                    if cur_group and cur_range is not None:
                        intervals.append((cur_group, cur_range[0], cur_range[1]))
                    cur_group = [toc_titles[m_idx][0]]
                    cur_range = rng
            if cur_group and cur_range is not None:
                intervals.append((cur_group, cur_range[0], cur_range[1]))

            interval_batches = []
            total_img_batches = 0
            for m_titles, start_p, end_p in intervals:
                all_range = [p for p in range(start_p, end_p + 1) if p in part_meta_by_page]
                cand_pages = []
                prev_non_text = True
                for p_no in all_range:
                    ent = by_page.get(p_no)
                    if self._is_missing_toc_candidate_page(by_page, p_no, prev_non_text):
                        cand_pages.append(p_no)
                    prev_non_text = (ent is None or ent.get("type") == "illustration")
                target_pages = cand_pages if cand_pages else all_range
                miss_bs = max(1, int(getattr(self.opts, "gemini_missing_toc_batch_size", 8)))
                img_batches = [target_pages[i:i + miss_bs] for i in range(0, len(target_pages), miss_bs)]
                interval_batches.append((m_titles, start_p, end_p, target_pages, img_batches))
                total_img_batches += max(1, len(img_batches))

            if interval_batches:
                self.progress_stage.emit(f"5/5 누락 목차 구간 이미지 탐색 (0/{total_img_batches})")
                self.progress.emit(0, total_img_batches)
                done_img_batches = 0
                max_workers = max(1, min(4, int(self.opts.gemini_max_concurrent)))

                for m_titles, start_p, end_p, target_pages, img_batches in interval_batches:
                    if self._cancelled:
                        break
                    range_meta = []
                    for p_no in target_pages:
                        ent = by_page.get(p_no)
                        if ent is not None and ent.get("type") == "text" and is_printed_toc_page(_ordered_paragraphs(ent.get("paragraphs", []))):
                            continue
                        range_meta.append(_build_page_meta(p_no))
                    if not img_batches:
                        done_img_batches += 1
                        continue

                    def run_one_batch(b_pages):
                        b_meta = [m for m in range_meta if m["page_no"] in set(b_pages)]
                        b_imgs = [(p, img) for p in b_pages if (img := original_loader(p)) is not None]
                        return transcriber.locate_missing_chapters_in_range(
                            list(remaining_titles), b_meta, range_images=b_imgs, cancelled_fn=lambda: self._cancelled, log_cb=self._log_and_track
                        )

                    batch_results = []
                    ex = ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(img_batches))))
                    try:
                        futs = {ex.submit(run_one_batch, bp): bp for bp in img_batches}
                        pending = set(futs.keys())
                        while pending:
                            if self._cancelled:
                                ex.shutdown(wait=False, cancel_futures=True)
                                return ordered, chapters
                            done, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
                            for fut in done:
                                done_img_batches += 1
                                self.progress_stage.emit(f"5/5 누락 목차 구간 이미지 탐색 ({done_img_batches}/{total_img_batches})")
                                self.progress.emit(done_img_batches, total_img_batches)
                                try:
                                    found = fut.result()
                                    self._emit_token_usage(transcriber)
                                    if found:
                                        batch_results.extend(found)
                                except InterruptedError:
                                    ex.shutdown(wait=False, cancel_futures=True)
                                    return ordered, chapters
                                except Exception as exc:
                                    self.log.emit(f"[누락 목차 구간 {start_p}~{end_p} 탐색 실패] {exc}")
                    except BaseException:
                        ex.shutdown(wait=False, cancel_futures=True)
                        raise
                    else:
                        ex.shutdown(wait=True)

                    existing_ch_keys = {_plain_key(c_t) for c_t, _, _ in ch_list}
                    toc_pos_map = {_plain_key(t_t): idx_t for idx_t, (t_t, _, _) in enumerate(toc_titles)}
                    deduped_found = []
                    seen_found_keys = set()
                    last_accepted_p = start_p - 1
                    for item in sorted(batch_results, key=lambda x: (toc_pos_map.get(_plain_key(str(x.get("chapter_title", ""))), 999999), int(x.get("page_no", 0)))):
                        t_key = _plain_key(str(item.get("chapter_title", "")))
                        p_no_item = int(item.get("page_no", 0))
                        if not t_key or t_key in seen_found_keys or t_key in existing_ch_keys:
                            continue
                        if p_no_item < start_p or p_no_item > end_p or p_no_item <= last_accepted_p:
                            continue
                        seen_found_keys.add(t_key)
                        existing_ch_keys.add(t_key)
                        last_accepted_p = p_no_item
                        deduped_found.append(item)
                    for item in deduped_found:
                        ordered, ok = self._apply_recovered_chapter(item, ordered, by_page, part_meta_by_page, remaining_titles)
                        if ok:
                            recovered_total += 1

        if recovered_total > 0:
            ordered = deduplicate_entries(sorted(ordered, key=lambda entry: int(entry.get("page_no", 0))))
            save_ocr_backup(backup_dir, ordered)
            _, chapters = export_light_novel(DIR_OUT, epub_path.stem, ordered, epub_path, self.opts.save_txt_folder, True, design)
            self.chapters_updated.emit([c.title for c in chapters if c.title])
            self.log.emit(f"누락 목차 복구 완료: {recovered_total}개 장 추가 · 총 {len(chapters)}개 장으로 EPUB 재생성")
        return ordered, chapters
