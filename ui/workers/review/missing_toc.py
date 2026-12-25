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
            if is_printed_toc_page(paras):
                return ordered, False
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
        if missing_indices and ch_list and hasattr(transcriber, "match_toc_titles_with_chapters"):
            unmatched_ch_indices = [c_i for c_i in range(len(ch_list)) if c_i not in used_ch and ch_list[c_i][2] > 0]
            if unmatched_ch_indices:
                try:
                    ai_matches = transcriber.match_toc_titles_with_chapters(
                        [toc_titles[m_i][0] for m_i in missing_indices],
                        [ch_list[c_i][0] for c_i in unmatched_ch_indices],
                        cancelled_fn=lambda: self._cancelled,
                        log_cb=self._log_and_track,
                    )
                    for rel_ti, rel_ci in ai_matches.items():
                        orig_ti = missing_indices[rel_ti]
                        orig_ci = unmatched_ch_indices[rel_ci]
                        anchor_page_by_toc_idx[orig_ti] = ch_list[orig_ci][2]
                        used_ch.add(orig_ci)
                    if ai_matches:
                        self.log.emit(f"[누락 목차 AI 매칭] 유사 제목 {len(ai_matches)}건을 기존 장과 일치 판정")
                except InterruptedError:
                    raise
                except Exception as exc:
                    self.log.emit(f"[누락 목차 AI 매칭 오류 · 기존 방식으로 진행] {exc}")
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
                    nk = _toc_norm_key(pr.plain_text)
                    if not pk and not nk:
                        continue
                    is_match = (
                        pk == t_full_key
                        or nk == t_full_key
                        or (t_suffix_key and len(t_suffix_key) >= 3 and (
                            pk == t_suffix_key or pk.endswith(t_suffix_key)
                            or nk == t_suffix_key or nk.endswith(t_suffix_key)
                        ))
                    )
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

        max_page_no = max([int(e.get("page_no", 0)) for e in ordered] + list(part_meta_by_page.keys()), default=1)
        by_page = {int(entry.get("page_no", 0)): entry for entry in ordered}
        remaining_titles = [toc_items[m_idx][0] for m_idx in missing_indices]

        def _build_page_meta(p_no: int):
            ent = by_page.get(p_no)
            if ent is None:
                return {"page_no": p_no, "type": "missing_or_blank", "preview": ""}
            if ent.get("type") == "illustration":
                return {"page_no": p_no, "type": "illustration", "reason": ent.get("reason", ""), "preview": ""}
            paras = _ordered_paragraphs(ent.get("paragraphs", []))
            return {"page_no": p_no, "type": "text", "para_count": len(paras), "lines": self._paragraphs_to_line_dict(paras)}

        recovered_total = 0
        if missing_indices and not self._cancelled:
            intervals = []
            cur_group = []
            cur_range = None
            for m_idx in missing_indices:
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
            total_target_pages = 0
            for m_titles, start_p, end_p in intervals:
                target_pages = []
                for p_no in range(start_p, end_p + 1):
                    if p_no not in part_meta_by_page and p_no not in by_page:
                        continue
                    ent = by_page.get(p_no)
                    if ent is not None:
                        if ent.get("type") == "illustration" and p_no == 1 and ent.get("is_cover", False):
                            continue
                        if ent.get("type") == "text" and is_printed_toc_page(_ordered_paragraphs(ent.get("paragraphs", []))):
                            continue
                    target_pages.append(p_no)
                miss_bs = max(1, int(getattr(self.opts, "gemini_missing_toc_batch_size", 8)))
                img_batches = [target_pages[i:i + miss_bs] for i in range(0, len(target_pages), miss_bs)]
                interval_batches.append((m_titles, start_p, end_p, target_pages, img_batches))
                total_target_pages += len(target_pages)
                total_img_batches += max(1, len(img_batches))

            if interval_batches:
                self.progress_stage.emit(f"5/5 누락 목차 장 사이 전체 탐색 (0/{total_img_batches})")
                self.progress.emit(0, total_img_batches)
                self.log.emit(
                    f"누락된 인쇄 목차 {len(missing_indices)}개 감지 → 장 사이 본문 전체 구간 재검토 시작 ({len(intervals)}개 구간, 총 {total_target_pages}페이지)"
                )
                done_img_batches = 0
                max_workers = max(1, min(4, int(self.opts.gemini_max_concurrent)))

                for m_titles, start_p, end_p, target_pages, img_batches in interval_batches:
                    if self._cancelled:
                        break
                    range_meta = [_build_page_meta(p_no) for p_no in target_pages]
                    if not img_batches:
                        done_img_batches += 1
                        self.progress_stage.emit(f"5/5 누락 목차 장 사이 전체 탐색 ({done_img_batches}/{total_img_batches})")
                        self.progress.emit(done_img_batches, total_img_batches)
                        continue

                    interval_titles = [t for t in m_titles if t in remaining_titles] or list(remaining_titles)

                    def run_one_batch(b_pages, target_t=interval_titles, r_meta=range_meta):
                        b_set = set(b_pages)
                        b_meta = [m for m in r_meta if m["page_no"] in b_set]
                        b_imgs = [(p, img) for p in b_pages if (img := original_loader(p)) is not None]
                        return transcriber.locate_missing_chapters_in_range(
                            target_t, b_meta, range_images=b_imgs, cancelled_fn=lambda: self._cancelled, log_cb=self._log_and_track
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
                                self.progress_stage.emit(f"5/5 누락 목차 장 사이 전체 탐색 ({done_img_batches}/{total_img_batches})")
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

                    existing_ch_keys = {_toc_norm_key(c_t) for c_t, _, _ in ch_list if _toc_norm_key(c_t)}
                    toc_pos_map = {_toc_norm_key(t_t): idx_t for idx_t, (t_t, _, _) in enumerate(toc_titles) if _toc_norm_key(t_t)}
                    deduped_found = []
                    seen_found_keys = set()
                    last_accepted_p = start_p - 1
                    for item in sorted(batch_results, key=lambda x: (toc_pos_map.get(_toc_norm_key(str(x.get("chapter_title", ""))), 999999), int(x.get("page_no", 0)))):
                        t_key = _toc_norm_key(str(item.get("chapter_title", "")))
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
                    for rem_t in interval_titles:
                        if rem_t in remaining_titles:
                            self.log.emit(f"[누락 목차 미발견] '{rem_t}' (구간 p{start_p}~p{end_p} 전체 재검토)")

        if recovered_total > 0:
            ordered = deduplicate_entries(sorted(ordered, key=lambda entry: int(entry.get("page_no", 0))))
            save_ocr_backup(backup_dir, ordered)
            _, chapters = export_light_novel(DIR_OUT, epub_path.stem, ordered, epub_path, self.opts.save_txt_folder, True, design)
            self.chapters_updated.emit([c.title for c in chapters if c.title])
            self.log.emit(f"누락 목차 복구 완료: {recovered_total}개 장 추가 · 총 {len(chapters)}개 장으로 EPUB 재생성")
        return ordered, chapters
