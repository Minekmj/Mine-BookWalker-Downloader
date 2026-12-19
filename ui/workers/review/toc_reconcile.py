import re
import unicodedata

from core.config.paths import DIR_OUT
from core.export.epub import deduplicate_entries, is_chapter_heading, is_section_heading
from core.export.epub.chapters import _collect_printed_toc_titles, _ordered_paragraphs, _toc_norm_key
from core.export.epub.headings import is_printed_toc_page, is_toc_title_text
from core.export.epub.text_utils import _clean_ruby, _plain_key
from core.export.exporters import export_light_novel, save_ocr_backup
from core.gemini.markup import strip_structure_tags
from core.ocr import TextSpan


class TocReconcileWorkerMixin:
    def _fix_misclassified_toc_pages(self, ordered, chapters, epub_path, backup_dir, design):
        empty_pages = {}
        for ch in chapters:
            if not ch.title or is_toc_title_text(ch.title):
                continue
            body_count = sum(1 for it in ch.items if it.get("type") in {"paragraph", "illustration", "toc_entry", "scene_break"})
            if body_count == 0 and ch.items:
                p_no = int(ch.items[0].get("page_no", 0))
                if p_no > 0:
                    empty_pages[p_no] = empty_pages.get(p_no, 0) + 1
        suspect_pages = {p_no for p_no, cnt in empty_pages.items() if cnt >= 2}
        for entry in ordered:
            if entry.get("type") != "text":
                continue
            p_no = int(entry.get("page_no", 0))
            if p_no <= 0:
                continue
            paras = _ordered_paragraphs(entry.get("paragraphs", []))
            if not paras:
                continue
            if is_printed_toc_page(paras) and any(pr.is_heading or pr.is_toc_candidate for pr in paras if not pr.is_scene_break):
                suspect_pages.add(p_no)
        if not suspect_pages:
            return ordered, chapters
        fixed = 0
        for entry in ordered:
            if entry.get("type") != "text":
                continue
            p_no = int(entry.get("page_no", 0))
            if p_no not in suspect_pages:
                continue
            paras = _ordered_paragraphs(entry.get("paragraphs", []))
            if not paras:
                continue
            has_narrative = any(
                len(_clean_ruby(pr.plain_text).strip()) > 65 or _clean_ruby(pr.plain_text).strip().endswith("。")
                for pr in paras if not pr.is_scene_break
            )
            if has_narrative:
                continue
            for idx_p, pr in enumerate(paras):
                if pr.is_scene_break:
                    continue
                pr.is_heading = False
                pr.heading_level = 0
                if idx_p == 0 and len(_clean_ruby(pr.plain_text).strip()) <= 15 and "目" in pr.plain_text:
                    pr.block_type = "toc_title"
                    pr.is_toc_entry = False
                else:
                    pr.block_type = "toc_entry"
                    pr.is_toc_entry = True
            fixed += 1
            self.log.emit(f"[목차 오분류 자동 보정] p{p_no}: 빈 본문 장을 생성한 제목 나열 페이지를 목차로 변환")
        if fixed > 0:
            ordered = deduplicate_entries(sorted(ordered, key=lambda entry: int(entry.get("page_no", 0))))
            save_ocr_backup(backup_dir, ordered)
            _, chapters = export_light_novel(DIR_OUT, epub_path.stem, ordered, epub_path, self.opts.save_txt_folder, True, design)
            self.chapters_updated.emit([c.title for c in chapters if c.title])
        return ordered, chapters

    def _reconcile_toc_headings(self, transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design):
        printed_toc = []
        toc_images = []
        flat_paras = []
        for entry in ordered:
            page_no = int(entry.get("page_no", 0))
            if entry.get("type") == "illustration":
                for row in entry.get("toc_entries", []) or []:
                    t = str(row).strip()
                    if t:
                        printed_toc.append(t)
                if entry.get("toc_entries") and len(toc_images) < 4 and page_no > 0:
                    loaded = original_loader(page_no)
                    if loaded is not None:
                        toc_images.append((page_no, loaded))
                continue
            if entry.get("type") != "text":
                continue
            paragraphs = _ordered_paragraphs(entry.get("paragraphs", []))
            if is_printed_toc_page(paragraphs):
                if len(toc_images) < 4 and page_no > 0:
                    loaded = original_loader(page_no)
                    if loaded is not None:
                        toc_images.append((page_no, loaded))
                for p in paragraphs:
                    t = _clean_ruby(p.plain_text).strip()
                    if t and p.block_type != "toc_title":
                        printed_toc.append(t)
                for idx, p in enumerate(paragraphs):
                    flat_paras.append((page_no, idx, p, True))
                continue
            for idx, p in enumerate(paragraphs):
                flat_paras.append((page_no, idx, p, False))

        printed_toc_keys = {_plain_key(pt) for pt in printed_toc if _plain_key(pt)}
        candidates = []
        title_count = 0
        bic_count = 0
        for flat_idx, (page_no, idx, p, is_toc) in enumerate(flat_paras):
            if is_toc or p.is_scene_break or p.is_toc_entry:
                continue
            t = _clean_ruby(p.plain_text).strip()
            if not t:
                continue
            if p.is_toc_candidate or p.is_bic_candidate or p.is_heading:
                tag_type = "title" if (p.is_toc_candidate or (p.is_heading and not p.is_bic_candidate)) else "bic"
                if tag_type == "title":
                    title_count += 1
                else:
                    bic_count += 1
                candidates.append({
                    "page_no": page_no,
                    "para_index": idx,
                    "text": t[:90],
                    "tag_type": tag_type,
                    "from_title": tag_type == "title",
                    "from_bic": tag_type == "bic",
                    "is_chapter_now": is_chapter_heading(p),
                    "is_section_now": is_section_heading(p),
                    "prev_context": self._collect_context_window(flat_paras, flat_idx, -1),
                    "next_context": self._collect_context_window(flat_paras, flat_idx, 1),
                })
                continue
            t_key_cand = _plain_key(t)
            matches_printed_toc = any(ptk and (ptk == t_key_cand or (len(ptk) >= 3 and ptk in t_key_cand)) for ptk in printed_toc_keys)
            if not matches_printed_toc and (len(t) > 65 or t.startswith(("「", "『", "（", "(")) or t.endswith(("。", "、", "」", "』"))):
                continue
            if matches_printed_toc or idx < 6 or p.is_heading or p.is_all_bold or len(t) <= 35 or any(sym in t for sym in "◆◇■□●○★☆第章話節"):
                candidates.append({
                    "page_no": page_no,
                    "para_index": idx,
                    "text": t,
                    "tag_type": "none",
                    "from_title": False,
                    "from_bic": False,
                    "is_chapter_now": is_chapter_heading(p),
                    "is_section_now": is_section_heading(p),
                    "prev_context": self._collect_context_window(flat_paras, flat_idx, -1),
                    "next_context": self._collect_context_window(flat_paras, flat_idx, 1),
                })

        if not candidates:
            return ordered, chapters
        if not printed_toc and not toc_images and title_count == 0 and bic_count == 0:
            return ordered, chapters

        current_chapters = [{"order": idx, "title": ch.title} for idx, ch in enumerate(chapters, start=1) if ch.title]
        total_chunks = max(1, (len(candidates) + 49) // 50)
        self.progress_stage.emit(f"5/5 <title>·<bic> 문맥 판별 및 상호 교정 (0/{total_chunks})")
        self.progress.emit(0, total_chunks)
        self.log.emit(f"Gemini 목차·구분자 문맥 검수: <title> {title_count}개 · <bic> {bic_count}개 · 전체 후보 {len(candidates)}개 · 인쇄 목차 {len(printed_toc)}개")

        by_page = {int(entry.get("page_no", 0)): entry for entry in ordered if entry.get("type") == "text"}
        applied = 0
        page_logs = {}

        def _apply_chunk_changes(chunk_res: dict):
            nonlocal applied
            promotions = chunk_res.get("promotions", []) if isinstance(chunk_res, dict) else []
            demotions = chunk_res.get("demotions", []) if isinstance(chunk_res, dict) else []
            chunk_changed = set()
            for item in promotions:
                page_no = item["page_no"]
                para_index = item["para_index"]
                title = strip_structure_tags(str(item["chapter_title"])).strip()
                level = max(1, min(2, int(item.get("heading_level", 1) or 1)))
                entry = by_page.get(page_no)
                if not entry:
                    continue
                paragraphs = _ordered_paragraphs(entry.get("paragraphs", []))
                if is_printed_toc_page(paragraphs):
                    continue
                if not (0 <= para_index < len(paragraphs)):
                    continue
                target_p = paragraphs[para_index]
                cur_plain_pre = _clean_ruby(target_p.plain_text).strip()
                if level == 2:
                    def _bic_inner_key(s: str) -> str:
                        t = unicodedata.normalize("NFKC", _clean_ruby(s or "")).strip()
                        t = re.sub(r"^[#＃\s　]+", "", t)
                        return re.sub(r"[\s　]+", "", t).casefold()
                    cur_bk = _bic_inner_key(cur_plain_pre)
                    tit_bk = _bic_inner_key(title)
                    if not target_p.is_bic_candidate:
                        if not cur_bk or not tit_bk or cur_bk != tit_bk:
                            continue
                    elif cur_bk and tit_bk and cur_bk != tit_bk and tit_bk not in cur_bk and cur_bk not in tit_bk:
                        continue
                elif not target_p.is_heading and not target_p.is_toc_candidate and not target_p.is_bic_candidate:
                    cur_k = unicodedata.normalize("NFKC", _plain_key(cur_plain_pre))
                    tit_k = unicodedata.normalize("NFKC", _plain_key(title))
                    if tit_k and tit_k not in cur_k and cur_k not in tit_k:
                        continue
                old_tagged = self._paragraphs_to_editable_text([target_p])
                was_title = target_p.is_toc_candidate
                was_bic = target_p.is_bic_candidate
                if was_bic and level == 1:
                    level = 2
                target_p.is_toc_entry = False
                target_p.is_scene_break = False
                target_p.is_heading = True
                target_p.heading_level = level
                target_p.block_type = "chapter_heading" if level == 1 else "divider"
                target_p.is_toc_candidate = level == 1
                target_p.is_bic_candidate = level == 2
                entry["paragraphs"] = paragraphs
                cur_plain = _clean_ruby(target_p.plain_text).strip()
                if level == 1 and title and cur_plain != title:
                    target_p.spans = [TextSpan(title, target_p.is_all_bold)]
                elif level == 2 and title and cur_plain != title and len(title) <= 40:
                    target_p.spans = [TextSpan(title, target_p.is_all_bold)]
                new_tagged = self._paragraphs_to_editable_text([target_p])
                if new_tagged == old_tagged:
                    continue
                applied += 1
                chunk_changed.add(page_no)
                if level == 1 and was_bic:
                    kind = "구분자→목차 교정"
                elif level == 2 and was_title:
                    kind = "목차→구분자 교정"
                else:
                    kind = "장 제목(title)" if level == 1 else "구분자(bic)"
                msg_ch = f"[목차·구분자 반영 · {kind}] '{old_tagged}' → '{new_tagged}'로 변경했습니다."
                page_logs.setdefault(page_no, []).append(msg_ch)
                self.log.emit(f"[목차·구분자 반영 · {kind}] p{page_no}: '{old_tagged}' → '{new_tagged}'" + (f" ({item['reason']})" if item.get("reason") else ""))

            for item in demotions:
                page_no = item["page_no"]
                para_index = item["para_index"]
                entry = by_page.get(page_no)
                if not entry:
                    continue
                paragraphs = _ordered_paragraphs(entry.get("paragraphs", []))
                if not (0 <= para_index < len(paragraphs)):
                    continue
                target_p = paragraphs[para_index]
                if target_p.is_heading or target_p.is_toc_candidate or target_p.is_bic_candidate or target_p.block_type in ("chapter_heading", "section_heading", "divider"):
                    old_tagged = self._paragraphs_to_editable_text([target_p])
                    target_p.is_heading = False
                    target_p.heading_level = 0
                    target_p.block_type = "paragraph"
                    target_p.is_toc_candidate = False
                    target_p.is_bic_candidate = False
                    target_p.is_scene_break = False
                    new_tagged = self._paragraphs_to_editable_text([target_p])
                    applied += 1
                    chunk_changed.add(page_no)
                    msg_dm = f"[제목·구분자 제외 반영] '{old_tagged}' → '{new_tagged}'로 변경했습니다."
                    page_logs.setdefault(page_no, []).append(msg_dm)
                    self.log.emit(f"[제목·구분자 제외 반영] p{page_no}: '{old_tagged}' → '{new_tagged}'" + (f" ({item['reason']})" if item.get("reason") else ""))

            for p_ch in sorted(chunk_changed):
                ent_ch = by_page.get(p_ch)
                if ent_ch and ent_ch.get("type") == "text":
                    self.page_status.emit(p_ch, "성공", "\n".join(page_logs.get(p_ch, [f"[목차·구분자 반영] p{p_ch}"])), self._paragraphs_to_editable_text(ent_ch.get("paragraphs", [])))

        def on_toc_progress(done: int, total_c: int):
            self.progress_stage.emit(f"5/5 <title>·<bic> 문맥 판별 및 상호 교정 ({done}/{total_c})")
            self.progress.emit(done, total_c)
            self._emit_token_usage(transcriber)

        try:
            transcriber.reconcile_chapters_and_toc(
                printed_toc,
                current_chapters,
                candidates,
                toc_images=toc_images,
                cancelled_fn=lambda: self._cancelled,
                progress_cb=on_toc_progress,
                on_chunk_done=_apply_chunk_changes,
                log_cb=self._log_and_track,
                max_concurrent=max(1, int(self.opts.gemini_max_concurrent)),
            )
            self._emit_token_usage(transcriber)
        except Exception as exc:
            self.log.emit(f"[목차·구분자 재구성 검수 실패] {exc}")
            self.progress.emit(total_chunks, total_chunks)
            return ordered, chapters

        if applied > 0:
            ordered = deduplicate_entries(sorted(ordered, key=lambda entry: int(entry.get("page_no", 0))))
            save_ocr_backup(backup_dir, ordered)
            _, chapters = export_light_novel(DIR_OUT, epub_path.stem, ordered, epub_path, self.opts.save_txt_folder, True, design)
            self.chapters_updated.emit([c.title for c in chapters if c.title])
            self.log.emit(f"목차·구분자 재구성 완료: {applied}건 반영 · 총 {len(chapters)}개 장으로 EPUB 재생성")
        return ordered, chapters

    def _cleanup_duplicate_or_inverted_chapters(self, transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design):
        occurrences_by_key = {}
        for entry in ordered:
            p_no = int(entry.get("page_no", 0))
            if p_no <= 0:
                continue
            if entry.get("type") == "illustration":
                ct = str(entry.get("chapter_title", "")).strip()
                if ct and not is_toc_title_text(ct):
                    k = _toc_norm_key(ct)
                    if k:
                        occurrences_by_key.setdefault(k, []).append({
                            "page_no": p_no,
                            "para_index": 0,
                            "type": "illustration",
                            "text": ct,
                            "lines": {},
                        })
            elif entry.get("type") == "text":
                paras = _ordered_paragraphs(entry.get("paragraphs", []))
                if is_printed_toc_page(paras):
                    continue
                line_dict = self._paragraphs_to_line_dict(paras)
                for idx_p, pr in enumerate(paras):
                    if is_chapter_heading(pr) or pr.is_toc_candidate:
                        t_raw = _clean_ruby(pr.plain_text).strip()
                        if not t_raw or is_toc_title_text(t_raw):
                            continue
                        k = _toc_norm_key(t_raw)
                        if k:
                            occurrences_by_key.setdefault(k, []).append({
                                "page_no": p_no,
                                "para_index": idx_p,
                                "type": "text",
                                "text": t_raw,
                                "lines": line_dict,
                            })

        dup_groups = []
        for k, cands in occurrences_by_key.items():
            if len(cands) >= 2:
                dup_groups.append({"title_key": k, "candidates": cands})

        if not dup_groups:
            return ordered, chapters

        decisions_map = {}
        if transcriber is not None:
            try:
                self.log.emit(f"중복 목차 {len(dup_groups)}건 감지 → AI 원본 이미지 대조 판정 시작 (유지/하강/삭제)")
                decs = transcriber.judge_duplicate_chapters(
                    dup_groups,
                    original_loader=original_loader,
                    cancelled_fn=lambda: self._cancelled,
                    log_cb=self._log_and_track,
                )
                self._emit_token_usage(transcriber)
                for d in decs:
                    decisions_map[(d["page_no"], d["para_index"])] = (d["action"], d["reason"])
            except InterruptedError:
                raise
            except Exception as exc:
                self.log.emit(f"[중복 목차 AI 판정 실패 · 기존 규칙으로 정리] {exc}")
                decisions_map = {}

        if not decisions_map:
            toc_titles = _collect_printed_toc_titles(ordered)
            toc_order = {_plain_key(t): idx for idx, (t, _, _) in enumerate(toc_titles)}
            seen = {}
            drop_pages = set()
            for ch in chapters:
                if not ch.title or is_toc_title_text(ch.title):
                    continue
                k = _plain_key(ch.title)
                pages = [int(it.get("page_no", 0)) for it in ch.items if int(it.get("page_no", 0)) > 0]
                if not pages:
                    continue
                p_no = min(pages)
                body_cnt = sum(1 for it in ch.items if it.get("type") in {"paragraph", "illustration", "scene_break"})
                if k in seen:
                    prev_p, prev_body, prev_title = seen[k]
                    prev_idx = toc_order.get(k, -1)
                    later_conflict = False
                    if prev_idx >= 0:
                        for ch2 in chapters:
                            if not ch2.title:
                                continue
                            k2 = _plain_key(ch2.title)
                            idx2 = toc_order.get(k2, -1)
                            p2s = [int(it.get("page_no", 0)) for it in ch2.items if int(it.get("page_no", 0)) > 0]
                            if idx2 >= 0 and p2s:
                                p2 = min(p2s)
                                if idx2 < prev_idx and prev_p < p2 < p_no:
                                    later_conflict = True
                                    break
                    if later_conflict or (prev_body == 0 and body_cnt > 0):
                        drop_pages.add((prev_p, k))
                        seen[k] = (p_no, body_cnt, ch.title)
                    else:
                        drop_pages.add((p_no, k))
                else:
                    seen[k] = (p_no, body_cnt, ch.title)
            if not drop_pages:
                return ordered, chapters
            fixed = 0
            for entry in ordered:
                p_no = int(entry.get("page_no", 0))
                if entry.get("type") == "illustration":
                    ct = str(entry.get("chapter_title", "")).strip()
                    if ct and (p_no, _plain_key(ct)) in drop_pages:
                        entry.pop("chapter_title", None)
                        fixed += 1
                        self.log.emit(f"[중복 목차 자동 정리] p{p_no}: '{ct}'")
                elif entry.get("type") == "text":
                    paras = _ordered_paragraphs(entry.get("paragraphs", []))
                    for pr in paras:
                        if pr.is_heading and (p_no, _plain_key(pr.plain_text)) in drop_pages:
                            pr.is_heading = False
                            pr.heading_level = 0
                            pr.block_type = "paragraph"
                            pr.is_toc_candidate = False
                            fixed += 1
                            self.log.emit(f"[중복 목차 자동 정리] p{p_no}: '{pr.plain_text.strip()[:30]}'")
                    entry["paragraphs"] = paras
            if fixed > 0:
                ordered = deduplicate_entries(sorted(ordered, key=lambda entry: int(entry.get("page_no", 0))))
                save_ocr_backup(backup_dir, ordered)
                _, chapters = export_light_novel(DIR_OUT, epub_path.stem, ordered, epub_path, self.opts.save_txt_folder, True, design)
                self.chapters_updated.emit([c.title for c in chapters if c.title])
            return ordered, chapters

        by_page = {int(entry.get("page_no", 0)): entry for entry in ordered}
        toc_reason_pages = set()
        page_dup_counts = {}
        for grp in dup_groups:
            for cand in grp["candidates"]:
                p_no_c = int(cand["page_no"])
                p_idx_c = int(cand["para_index"])
                if cand.get("type") == "text":
                    page_dup_counts[p_no_c] = page_dup_counts.get(p_no_c, 0) + 1
                    _, rsn_c = decisions_map.get((p_no_c, p_idx_c), ("keep", ""))
                    if any(tok in (rsn_c or "") for tok in ("목차 페이지", "목차페이지", "目次", "목차 항목", "목차에 나열", "목차에 있는")):
                        toc_reason_pages.add(p_no_c)
        for p_no_c, cnt_c in page_dup_counts.items():
            if cnt_c >= 3:
                ent_chk = by_page.get(p_no_c)
                if ent_chk and ent_chk.get("type") == "text":
                    paras_chk = _ordered_paragraphs(ent_chk.get("paragraphs", []))
                    has_narr = any(
                        len(_clean_ruby(pr.plain_text).strip()) > 65 or _clean_ruby(pr.plain_text).strip().endswith(("。", "」", "』"))
                        for pr in paras_chk if not pr.is_scene_break
                    )
                    if not has_narr:
                        toc_reason_pages.add(p_no_c)

        fixed = 0
        touched_pages = {}
        converted_toc_pages = set()
        for p_toc in sorted(toc_reason_pages):
            ent_toc = by_page.get(p_toc)
            if not ent_toc or ent_toc.get("type") != "text":
                continue
            paras_toc = _ordered_paragraphs(ent_toc.get("paragraphs", []))
            if not paras_toc:
                continue
            changed_toc = False
            for idx_t, pr_t in enumerate(paras_toc):
                if pr_t.is_scene_break:
                    continue
                if pr_t.is_heading or pr_t.is_toc_candidate or not pr_t.is_toc_entry:
                    pr_t.is_heading = False
                    pr_t.heading_level = 0
                    pr_t.is_toc_candidate = False
                    pr_t.is_bic_candidate = False
                    if idx_t == 0 and is_toc_title_text(_clean_ruby(pr_t.plain_text).strip()):
                        pr_t.block_type = "toc_title"
                        pr_t.is_toc_entry = False
                    else:
                        pr_t.block_type = "toc_entry"
                        pr_t.is_toc_entry = True
                    changed_toc = True
            if changed_toc:
                ent_toc["paragraphs"] = paras_toc
                converted_toc_pages.add(p_toc)
                fixed += 1
                msg_toc = "[중복 목차 → 인쇄 목차 보존] 목차 페이지로 판정되어 행 삭제 대신 toc_entry로 변환"
                touched_pages.setdefault(p_toc, []).append(msg_toc)
                self.log.emit(f"[중복 목차 → 인쇄 목차 보존] p{p_toc}: 삭제하지 않고 toc_entry로 보존")

        for grp in dup_groups:
            for cand in sorted(grp["candidates"], key=lambda c: -int(c["para_index"])):
                if int(cand["page_no"]) in toc_reason_pages:
                    continue
                p_no = cand["page_no"]
                p_idx = cand["para_index"]
                act, reason = decisions_map.get((p_no, p_idx), ("keep", ""))
                entry = by_page.get(p_no)
                if not entry:
                    continue
                if entry.get("type") == "illustration":
                    ct = str(entry.get("chapter_title", "")).strip()
                    if act in ("demote", "delete") and ct:
                        entry.pop("chapter_title", None)
                        fixed += 1
                        lbl = "하강" if act == "demote" else "삭제"
                        self.log.emit(f"[중복 목차 AI 판정 · {lbl}] p{p_no}: '{ct}'" + (f" ({reason})" if reason else ""))
                    elif act == "keep" and ct:
                        self.log.emit(f"[중복 목차 AI 판정 · 유지(승격)] p{p_no}: '{ct}'" + (f" ({reason})" if reason else ""))
                elif entry.get("type") == "text":
                    paras = _ordered_paragraphs(entry.get("paragraphs", []))
                    if not (0 <= p_idx < len(paras)):
                        continue
                    pr = paras[p_idx]
                    t_disp = pr.plain_text.strip()[:30]
                    if act == "keep":
                        pr.is_toc_entry = False
                        pr.is_scene_break = False
                        pr.is_heading = True
                        pr.heading_level = 1
                        pr.block_type = "chapter_heading"
                        pr.is_toc_candidate = True
                        pr.is_bic_candidate = False
                        self.log.emit(f"[중복 목차 AI 판정 · 유지(승격)] p{p_no}: '{t_disp}'" + (f" ({reason})" if reason else ""))
                    elif act == "demote":
                        pr.is_heading = False
                        pr.heading_level = 0
                        pr.block_type = "paragraph"
                        pr.is_toc_candidate = False
                        pr.is_bic_candidate = False
                        fixed += 1
                        msg = f"[중복 목차 AI 판정 · 하강] '{t_disp}' → 일반 문단" + (f" ({reason})" if reason else "")
                        touched_pages.setdefault(p_no, []).append(msg)
                        self.log.emit(f"[중복 목차 AI 판정 · 하강] p{p_no}: '{t_disp}'" + (f" ({reason})" if reason else ""))
                    elif act == "delete":
                        if is_printed_toc_page(paras) or any(tok in (reason or "") for tok in ("목차", "目次")):
                            pr.is_heading = False
                            pr.heading_level = 0
                            pr.block_type = "toc_entry"
                            pr.is_toc_entry = True
                            pr.is_toc_candidate = False
                            pr.is_bic_candidate = False
                            entry["paragraphs"] = paras
                            fixed += 1
                            msg = f"[중복 목차 AI 판정 · 목차 보존] '{t_disp}' → toc_entry" + (f" ({reason})" if reason else "")
                            touched_pages.setdefault(p_no, []).append(msg)
                            self.log.emit(f"[중복 목차 AI 판정 · 목차 보존] p{p_no}: '{t_disp}'" + (f" ({reason})" if reason else ""))
                        else:
                            paras.pop(p_idx)
                            for idx_u, p_u in enumerate(paras):
                                p_u.reading_order = idx_u
                            entry["paragraphs"] = paras
                            fixed += 1
                            msg = f"[중복 목차 AI 판정 · 삭제] '{t_disp}' 행 삭제" + (f" ({reason})" if reason else "")
                            touched_pages.setdefault(p_no, []).append(msg)
                            self.log.emit(f"[중복 목차 AI 판정 · 삭제] p{p_no}: '{t_disp}'" + (f" ({reason})" if reason else ""))

        for p_no, msgs in touched_pages.items():
            ent_u = by_page.get(p_no)
            if ent_u and ent_u.get("type") == "text":
                self.page_status.emit(p_no, "성공", "\n".join(msgs), self._paragraphs_to_editable_text(ent_u.get("paragraphs", [])))

        if fixed > 0:
            ordered = deduplicate_entries(sorted(ordered, key=lambda entry: int(entry.get("page_no", 0))))
            save_ocr_backup(backup_dir, ordered)
            _, chapters = export_light_novel(DIR_OUT, epub_path.stem, ordered, epub_path, self.opts.save_txt_folder, True, design)
            self.chapters_updated.emit([c.title for c in chapters if c.title])
        return ordered, chapters


    def _unify_dividers_and_scene_breaks(self, transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design):
        import re as _re
        _NON_SYMBOL_RE = _re.compile(r"[0-9０-９A-Za-zＡ-Ｚａ-ｚ\u3040-\u30FF\u4E00-\u9FFF\uAC00-\uD7A3]")

        def _is_symbol_only(txt: str) -> bool:
            compact = "".join((txt or "").split())
            return bool(compact) and not _NON_SYMBOL_RE.search(compact)

        flat_all = []
        for entry in ordered:
            if entry.get("type") != "text":
                continue
            p_no = int(entry.get("page_no", 0))
            paras = _ordered_paragraphs(entry.get("paragraphs", []))
            for idx_p, pr in enumerate(paras):
                t = _clean_ruby(pr.plain_text).strip()
                if not t:
                    continue
                flat_all.append((entry, p_no, idx_p, pr, t))

        def _get_2_ctx(center_i: int, step_dir: int) -> str:
            out = []
            pos = center_i + step_dir
            while 0 <= pos < len(flat_all) and len(out) < 2:
                _, _, _, pr_c, t_c = flat_all[pos]
                if not pr_c.is_scene_break and not pr_c.is_bic_candidate:
                    out.append(t_c[:120])
                pos += step_dir
            if step_dir < 0:
                out.reverse()
            return " / ".join(out)

        symbol_groups = {}
        skipped_text_cnt = 0
        for flat_i, (entry, p_no, idx_p, pr, t) in enumerate(flat_all):
            if pr.is_scene_break or pr.is_bic_candidate or pr.block_type in {"divider", "scene_break"}:
                if not _is_symbol_only(t):
                    skipped_text_cnt += 1
                    continue
                sym_key = "".join(t.split())
                kind = "scene_break" if pr.is_scene_break else "bic"
                symbol_groups.setdefault(sym_key, []).append({
                    "entry": entry,
                    "pr": pr,
                    "page_no": p_no,
                    "kind": kind,
                    "text": t,
                    "prev_context": _get_2_ctx(flat_i, -1),
                    "next_context": _get_2_ctx(flat_i, 1),
                })

        if not symbol_groups:
            if skipped_text_cnt > 0:
                self.log.emit(f"기호 구분자 통일 건너뜀: 글자/숫자형 구분자 {skipped_text_cnt}건은 원문 그대로 유지")
            return ordered, chapters

        rep_items = []
        group_by_rep_id = {}
        sample_images = []
        for seq, (sym_key, grp) in enumerate(symbol_groups.items(), start=1):
            rep = grp[0]
            rep_img = None
            if original_loader is not None:
                for cand in grp:
                    loaded = original_loader(cand["page_no"])
                    if loaded is not None:
                        rep = cand
                        rep_img = loaded
                        break
            rep_id = f"id{seq}"
            rep_items.append({
                "id": rep_id,
                "page_no": rep["page_no"],
                "kind": rep["kind"],
                "text": rep["text"],
                "count": len(grp),
                "prev_context": rep["prev_context"],
                "next_context": rep["next_context"],
            })
            group_by_rep_id[rep_id] = grp
            if rep_img is not None and len(sample_images) < 30:
                sample_images.append((rep["page_no"], f"{rep_id}={rep['text']} (총 {len(grp)}회)", rep_img))

        total_sym_count = sum(len(g) for g in symbol_groups.values())
        self.progress_stage.emit("5/5 기호 구분자·전환기호 규격 통일 (0/3)")
        self.progress.emit(0, 3)
        self.log.emit(
            f"기호 구분자·전환기호 규격 통일 시작 (3회 다수결): 기호 {len(rep_items)}종 (총 {total_sym_count}건, 대표 이미지 {len(sample_images)}장"
            + (f", 글자형 {skipped_text_cnt}건 제외" if skipped_text_cnt else "")
            + ")"
        )
        from collections import Counter
        from concurrent.futures import ThreadPoolExecutor, as_completed
        import random

        temps = [0.2, 0.2, 0.2]
        run_results = []
        try:
            with ThreadPoolExecutor(max_workers=3) as ex:
                futs = {
                    ex.submit(
                        transcriber.unify_dividers_and_scene_breaks,
                        rep_items,
                        sample_images=sample_images,
                        cancelled_fn=lambda: self._cancelled,
                        log_cb=self._log_and_track,
                        temperature=t_val,
                        label=f"기호 구분자·전환기호 규격 통일 {r_idx + 1}/3",
                    ): r_idx
                    for r_idx, t_val in enumerate(temps)
                }
                done_v = 0
                for fut in as_completed(futs):
                    if self._cancelled:
                        break
                    r_res = fut.result()
                    if isinstance(r_res, dict):
                        run_results.append(r_res)
                    done_v += 1
                    self.progress_stage.emit(f"5/5 기호 구분자·전환기호 규격 통일 ({done_v}/3)")
                    self.progress.emit(done_v, 3)
                    self._emit_token_usage(transcriber)
        except Exception as exc:
            self.log.emit(f"[기호 구분자·전환기호 규격 통일 실패] {exc}")
            self.progress.emit(3, 3)
            return ordered, chapters

        if not run_results:
            self.progress.emit(3, 3)
            return ordered, chapters

        votes_by_id = {it["id"]: [] for it in rep_items}
        reason_by_vote = {}
        for r_res in run_results:
            seen_in_run = {}
            for dm in r_res.get("demote", []) or []:
                if not isinstance(dm, dict):
                    continue
                tid = str(dm.get("id", "") or "").strip().lstrip("<").rstrip(">")
                reason = str(dm.get("reason", "") or "").strip()
                if tid in votes_by_id and tid not in seen_in_run:
                    seen_in_run[tid] = ("demote", "")
                    if reason:
                        reason_by_vote[(tid, ("demote", ""))] = reason
            for pick in r_res.get("select", []) or []:
                if not isinstance(pick, dict):
                    continue
                chosen = strip_structure_tags(str(pick.get("select", "") or "")).strip()
                targets = [str(tid).strip().lstrip("<").rstrip(">") for tid in (pick.get("target", []) or []) if str(tid).strip()]
                reason = str(pick.get("reason", "") or "").strip()
                if not chosen:
                    continue
                for tid in targets:
                    if tid in votes_by_id and tid not in seen_in_run:
                        seen_in_run[tid] = ("select", chosen)
                        if reason:
                            reason_by_vote[(tid, ("select", chosen))] = reason
            for tid in votes_by_id:
                if tid not in seen_in_run:
                    votes_by_id[tid].append(("keep", ""))
                else:
                    votes_by_id[tid].append(seen_in_run[tid])

        applied = 0
        touched_pages = set()
        unified_groups = {}
        for it in rep_items:
            tid = it["id"]
            v_list = votes_by_id.get(tid, [])
            if not v_list:
                continue
            counts = Counter(v_list)
            max_cnt = max(counts.values())
            top_choices = [k for k, cnt in counts.items() if cnt == max_cnt]
            winner = random.choice(top_choices) if len(top_choices) > 1 else top_choices[0]
            vote_note = f"{max_cnt}/{len(v_list)}표" + (" · 동률 랜덤 선택" if len(top_choices) > 1 else "")
            action_kind, val = winner
            grp = group_by_rep_id.get(tid, [])
            if action_kind == "demote":
                for member in grp:
                    ent, pr = member["entry"], member["pr"]
                    old_t = pr.plain_text.strip()
                    pr.is_heading = False
                    pr.heading_level = 0
                    pr.block_type = "paragraph"
                    pr.is_toc_candidate = False
                    pr.is_bic_candidate = False
                    pr.is_scene_break = False
                    applied += 1
                    p_no_dm = int(ent.get("page_no", 0))
                    touched_pages.add(p_no_dm)
                    rsn = reason_by_vote.get((tid, winner), "")
                    self.log.emit(f"[기호 구분자→일반 문단 복원] p{p_no_dm}: '{old_t}' ({vote_note}" + (f", {rsn}" if rsn else "") + ")")
            elif action_kind == "select" and val:
                clean_val = strip_structure_tags(val).strip()
                if not clean_val:
                    continue
                for member in grp:
                    ent, pr = member["entry"], member["pr"]
                    if pr.plain_text.strip() != clean_val:
                        pr.spans = [TextSpan(clean_val, pr.is_all_bold)]
                        applied += 1
                        touched_pages.add(int(ent.get("page_no", 0)))
                        rsn = reason_by_vote.get((tid, winner), "")
                        unified_groups.setdefault(clean_val, [0, vote_note, rsn])[0] += 1

        for chosen, (grp_cnt, vote_note, rsn) in unified_groups.items():
            if grp_cnt > 0:
                self.log.emit(f"[기호 구분자·전환기호 통일] {grp_cnt}건 → '{chosen}' ({vote_note}" + (f", {rsn}" if rsn else "") + ")")

        if applied > 0:
            for p_no in sorted(touched_pages):
                ent = next((e for e in ordered if int(e.get("page_no", 0)) == p_no), None)
                if ent:
                    self.page_status.emit(p_no, "성공", "기호 구분자/전환기호 규격 통일", self._paragraphs_to_editable_text(ent.get("paragraphs", [])))
            ordered = deduplicate_entries(sorted(ordered, key=lambda entry: int(entry.get("page_no", 0))))
            save_ocr_backup(backup_dir, ordered)
            _, chapters = export_light_novel(DIR_OUT, epub_path.stem, ordered, epub_path, self.opts.save_txt_folder, True, design)
            self.chapters_updated.emit([c.title for c in chapters if c.title])
        else:
            self.log.emit("기호 구분자·전환기호 판별 및 규격 통일 완료: 변경 사항 없음")
        self.progress.emit(3, 3)
        return ordered, chapters
