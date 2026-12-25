import json
import hashlib

from core.config.paths import DIR_OUT
from core.export.epub import deduplicate_entries, is_chapter_heading, read_epub_structure, validate_epub_package
from core.export.epub.chapters import _collect_printed_toc_titles, _ordered_paragraphs
from core.export.epub.headings import is_printed_toc_page, is_toc_title_text
from core.export.epub.styles import EpubDesignConfig
from core.export.epub.text_utils import _plain_key
from core.export.exporters import export_light_novel, save_ocr_backup
from core.gemini.markup import strip_structure_tags
from core.ocr import OCRParagraph, TextSpan, merge_consecutive_title_entries
from core.vision.image_utils import get_image_size, load_entry_image


class StructureCheckWorkerMixin:
    def _run_final_gemini_check(self, transcriber, entries, chapters, epub_path, part_meta_by_page, original_loader, backup_dir):
        ordered = deduplicate_entries(sorted(entries, key=lambda entry: int(entry.get("page_no", 0))))
        state_path = backup_dir / "pipeline_state.json"
        completed_stages = set()
        if bool(getattr(self.opts, "resume_from_backup", False)) and state_path.is_file():
            try:
                loaded_state = json.loads(state_path.read_text(encoding="utf-8"))
                if isinstance(loaded_state, dict):
                    completed_stages = {str(x) for x in (loaded_state.get("completed_stages") or [])}
            except Exception:
                completed_stages = set()

        def _mark_stage_done(stage_key: str, cur_ordered):
            completed_stages.add(stage_key)
            try:
                backup_dir.mkdir(parents=True, exist_ok=True)
                save_ocr_backup(backup_dir, cur_ordered)
                state_path.write_text(
                    json.dumps({"completed_stages": sorted(completed_stages)}, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                pass

        design = EpubDesignConfig.from_dict(self.opts.epub_design or {})
        design.writing_mode = self.opts.epub_writing_mode
        design.scene_break_style = self.opts.scene_break_style
        checks = [
            key for enabled, key in (
                (self.opts.gemini_review_ocr, "ocr"),
                (self.opts.gemini_review_paragraphs, "paragraphs"),
                (self.opts.gemini_review_headings, "headings"),
                (self.opts.gemini_review_toc, "toc"),
                (self.opts.gemini_review_duplicates, "duplicates"),
                (self.opts.gemini_review_illustrations, "illustrations"),
                (bool(getattr(self.opts, "ocr_enable_ruby", True)), "ruby"),
                (bool(getattr(self.opts, "ocr_enable_strong", True)), "strong"),
            ) if enabled
        ]
        if not self.opts.gemini_final_review:
            self.log.emit("Gemini 최종 검수가 설정에서 비활성화되어 있습니다.")
            if not self._cancelled and hasattr(self, "_process_queued_retries"):
                ordered, chapters, _ = self._process_queued_retries(
                    transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design, checks, [],
                    printed_toc=[t[0] for t in _collect_printed_toc_titles(ordered)],
                )
                entries[:] = ordered
            return
        toc_enabled = bool(self.opts.gemini_review_illust_toc and (self.opts.gemini_review_toc or self.opts.gemini_review_headings))
        reconcile_enabled = bool(self.opts.gemini_review_toc or self.opts.gemini_review_headings)
        if toc_enabled:
            if "illust_toc" in completed_stages:
                self.log.emit("[체크포인트 재사용] 삽화 이미지 목차 판별 이미 완료됨 (건너뜀)")
            else:
                ordered, chapters = self._detect_toc_in_illustrations(transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design)
                entries[:] = ordered
                if self._cancelled:
                    return
                ordered, chapters = self._fix_misclassified_toc_pages(ordered, chapters, epub_path, backup_dir, design)
                entries[:] = ordered
                _mark_stage_done("illust_toc", ordered)
        if reconcile_enabled and not self._cancelled:
            if "reconcile_1" in completed_stages:
                self.log.emit("[체크포인트 재사용] 1차 목차-제목 정합성 이미 완료됨 (건너뜀)")
            else:
                ordered, chapters = self._reconcile_toc_headings(transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design)
                ordered, chapters = self._cleanup_duplicate_or_inverted_chapters(transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design)
                entries[:] = ordered
                if self._cancelled:
                    return
                _mark_stage_done("reconcile_1", ordered)
        printed_toc = [t[0] for t in _collect_printed_toc_titles(ordered)]
        content_checks = [key for key in checks if key != "illustrations"]
        if content_checks:
            if "content_review" in completed_stages:
                self.log.emit("[체크포인트 재사용] 본문 AI 최종 검수 이미 완료됨 (건너뜀)")
            else:
                ordered, chapters, cancelled = self._run_content_review_passes(
                    transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design, checks, content_checks,
                    printed_toc=printed_toc,
                )
                entries[:] = ordered
                if cancelled:
                    return
                _mark_stage_done("content_review", ordered)
        if toc_enabled:
            if "recover_missing_toc" in completed_stages:
                self.log.emit("[체크포인트 재사용] 누락 목차 복원 이미 완료됨 (건너뜀)")
            else:
                ordered, chapters = self._fix_misclassified_toc_pages(ordered, chapters, epub_path, backup_dir, design)
                entries[:] = ordered
                ordered, chapters = self._recover_missing_toc_chapters(transcriber, ordered, chapters, epub_path, part_meta_by_page, original_loader, backup_dir, design)
                ordered, chapters = self._fix_misclassified_toc_pages(ordered, chapters, epub_path, backup_dir, design)
                entries[:] = ordered
                if self._cancelled:
                    return
                _mark_stage_done("recover_missing_toc", ordered)
            if "reconcile_2" in completed_stages:
                self.log.emit("[체크포인트 재사용] 2차 목차-제목 정합성 이미 완료됨 (건너뜀)")
            else:
                ordered, chapters = self._reconcile_toc_headings(transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design)
                ordered, chapters = self._cleanup_duplicate_or_inverted_chapters(transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design)
                entries[:] = ordered
                if self._cancelled:
                    return
                _mark_stage_done("reconcile_2", ordered)

        if not self._cancelled:
            tm_events = merge_consecutive_title_entries(ordered)
            if tm_events:
                by_p_tm = {int(e.get("page_no", 0)): e for e in ordered if e.get("type") == "text"}
                for p_a, p_b, desc_tm in tm_events:
                    self.log.emit(f"[명령어: title 병합] p{p_a}" + (f"+p{p_b}" if p_b != p_a else "") + f": {desc_tm}")
                    for p_upd in ({p_a, p_b}):
                        ent_upd = by_p_tm.get(p_upd)
                        if ent_upd is not None:
                            self.page_status.emit(p_upd, "성공", f"명령어: title 병합 ({desc_tm})", self._paragraphs_to_editable_text(ent_upd.get("paragraphs", [])))
                ordered = deduplicate_entries(sorted(ordered, key=lambda entry: int(entry.get("page_no", 0))))
                save_ocr_backup(backup_dir, ordered)
                _, chapters = export_light_novel(DIR_OUT, epub_path.stem, ordered, epub_path, self.opts.save_txt_folder, True, design)
                self.chapters_updated.emit([c.title for c in chapters if c.title])
                entries[:] = ordered
            
        if (self.opts.gemini_review_toc or self.opts.gemini_review_headings) and not self._cancelled:
            if "unify_dividers" in completed_stages:
                self.log.emit("[체크포인트 재사용] 구분자·장면 전환 통일 이미 완료됨 (건너뜀)")
            else:
                ordered, chapters = self._unify_dividers_and_scene_breaks(transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design)
                entries[:] = ordered
                if self._cancelled:
                    return
                _mark_stage_done("unify_dividers", ordered)

        self.progress_stage.emit("5/5 최종 구조·삽화 검수")
        self.progress.emit(0, 3)
        page_summaries = []
        toc_images = []
        illustration_order = 0
        previous_page = 0
        source_page_fingerprints = {}
        duplicate_fingerprints = []
        toc_markers = {"目次", "もくじ", "목차", "차례", "contents", "table of contents"}

        for entry in ordered:
            page_no = int(entry.get("page_no", 0))
            row = {"page": page_no, "type": entry.get("type"), "source": entry.get("source_name", ""), "source_part": entry.get("source_part_index", 0), "fingerprint": entry.get("page_fingerprint", "")[:18]}
            if page_no <= previous_page:
                row["order_warning"] = True
            previous_page = page_no
            fingerprint = entry.get("page_fingerprint", "")
            if fingerprint and entry.get("type") != "illustration":
                if fingerprint in source_page_fingerprints:
                    duplicate_fingerprints.append([page_no, source_page_fingerprints[fingerprint]])
                else:
                    source_page_fingerprints[fingerprint] = page_no
            if entry.get("type") == "illustration":
                illustration_order += 1
                row["illustration_order"] = illustration_order
                row["crop_size"] = list(get_image_size(entry))
                if entry.get("chapter_title"):
                    row["chapter_title"] = entry.get("chapter_title")
                if entry.get("toc_entries") and len(toc_images) < 4 and page_no > 0:
                    loaded = load_entry_image(entry) or original_loader(page_no)
                    if loaded is not None:
                        toc_images.append((page_no, loaded))
            else:
                paragraphs = entry.get("paragraphs", [])
                row["blocks"] = []
                normalized_ocr = "".join("".join(paragraph.plain_text.split()) for paragraph in paragraphs)
                row["ocr_chars"] = len(normalized_ocr)
                row["ocr_hash"] = hashlib.sha256(normalized_ocr.encode("utf-8")).hexdigest()[:20] if len(normalized_ocr) >= 80 else ""
                for index, paragraph in enumerate(paragraphs):
                    if not paragraph.plain_text.strip():
                        continue
                    row["blocks"].append({
                        "para_index": index,
                        "order": paragraph.reading_order if paragraph.reading_order >= 0 else index,
                        "type": "chapter_heading" if is_chapter_heading(paragraph) else paragraph.block_type,
                        "heading_level": paragraph.heading_level if paragraph.is_heading else 0,
                        "toc_entry": paragraph.is_toc_entry,
                        "text": paragraph.plain_text.strip()[:90] if paragraph.is_heading or paragraph.is_toc_entry or paragraph.block_type in {"toc_title", "toc_entry"} else "",
                    })
                if is_printed_toc_page(paragraphs) or any(p.is_toc_entry or p.block_type in {"toc_title", "toc_entry"} or p.plain_text.strip().casefold() in toc_markers for p in paragraphs):
                    if len(toc_images) < 4:
                        loaded = original_loader(page_no)
                        if loaded is not None:
                            toc_images.append((page_no, loaded))
            page_summaries.append(row)

        chapter_summaries = []
        for chapter_index, chapter in enumerate(chapters, start=1):
            items = []
            for item in chapter.items:
                item_type = item.get("type")
                if item_type not in {"heading", "subheading", "toc_entry", "illustration"}:
                    continue
                text = "".join(span.text for span in item.get("spans", [])) if item_type == "toc_entry" else item.get("text", "")
                items.append({"type": item_type, "page": int(item.get("page_no", 0)), "level": int(item.get("level", 0)), "text": str(text)[:90]})
            all_p = [int(it.get("page_no", 0)) for it in chapter.items if int(it.get("page_no", 0)) > 0]
            para_cnt = sum(1 for it in chapter.items if it.get("type") == "paragraph")
            chapter_summaries.append({
                "order": chapter_index,
                "title": chapter.title,
                "in_navigation": bool(chapter.title),
                "page_range": [min(all_p), max(all_p)] if all_p else [],
                "paragraph_count": para_cnt,
                "items": items,
            })

        self.progress.emit(1, 3)
        local_issues = []
        if duplicate_fingerprints:
            local_issues.append("중복 원본 이미지 지문이 남아 있습니다: " + str(duplicate_fingerprints[:12]))
        empty_chapters = [
            ch.title for ch in chapters
            if ch.title and not is_toc_title_text(ch.title) and sum(1 for it in ch.items if it.get("type") in {"paragraph", "illustration", "toc_entry", "scene_break"}) == 0
        ]
        if empty_chapters:
            local_issues.append(f"본문이 비어 있는 장 {len(empty_chapters)}개 검출 (목차 오분류 의심): " + ", ".join(empty_chapters[:8]))
        try:
            validation = validate_epub_package(epub_path)
            local_issues.extend(validation.get("warnings", []))
            epub_structure = read_epub_structure(epub_path)
            self.log.emit("EPUB 로컬 검사 완료: XML, manifest, spine, 목차 링크, 이미지 참조")
        except Exception as exc:
            epub_structure = {"spine": [], "navigation": []}
            local_issues.append(f"EPUB 로컬 검사 실패: {exc}")

        contact_sheet = self._make_illustration_contact_sheet(ordered, original_loader) if self.opts.gemini_review_illustrations else None
        self.progress.emit(2, 3)
        self.log.emit(f"Gemini 최종 구조 검수: 페이지 {len(page_summaries)}장, 장 {len(chapter_summaries)}개, 인쇄 목차 {len(toc_images)}장, 삽화 {illustration_order}개")
        try:
            audit_res = transcriber.audit_epub_structure(
                page_summaries,
                chapter_summaries,
                epub_structure,
                contact_sheet=contact_sheet,
                toc_images=toc_images,
                printed_toc=[t[0] for t in _collect_printed_toc_titles(ordered)],
                cancelled_fn=lambda: self._cancelled,
                log_cb=self._log_and_track,
            )
            self._emit_token_usage(transcriber)
            issues = audit_res.get("issues", []) if isinstance(audit_res, dict) else list(audit_res or [])
            fixes = audit_res.get("fixes", {}) if isinstance(audit_res, dict) else {}
            page_fix_logs = {}
            struct_applied = self._apply_structure_fixes(ordered, fixes, page_logs=page_fix_logs, duplicate_fingerprints=duplicate_fingerprints)
            if struct_applied > 0:
                by_p_sc = {int(e.get("page_no", 0)): e for e in ordered if e.get("type") == "text"}
                for p_sc, msgs_sc in sorted(page_fix_logs.items()):
                    ent_sc = by_p_sc.get(p_sc)
                    if ent_sc is not None:
                        self.page_status.emit(p_sc, "성공", "\n".join(msgs_sc), self._paragraphs_to_editable_text(ent_sc.get("paragraphs", [])))
                ordered = deduplicate_entries(sorted(ordered, key=lambda entry: int(entry.get("page_no", 0))))
                entries[:] = ordered
                save_ocr_backup(backup_dir, ordered)
                _, chapters = export_light_novel(DIR_OUT, epub_path.stem, ordered, epub_path, self.opts.save_txt_folder, True, design)
                self.chapters_updated.emit([c.title for c in chapters if c.title])
                self.log.emit(f"최종 구조 검수 수정 반영 완료: {struct_applied}건 · 총 {len(chapters)}개 장으로 EPUB 재생성")
            if issues:
                for issue in issues:
                    self.log.emit(f"[Gemini 최종 구조 검수] {issue}")
            elif struct_applied == 0:
                self.log.emit("Gemini 최종 구조 검수: 명확한 구조·순서·목차·크롭 오류가 발견되지 않았습니다.")
        except Exception as exc:
            self.log.emit(f"[Gemini 최종 구조 검수 실패] {exc}")
        self.progress.emit(3, 3)
        if not self._cancelled and hasattr(self, "_process_queued_retries"):
            ordered, chapters, cancelled_rq = self._process_queued_retries(
                transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design, checks, content_checks,
                printed_toc=[t[0] for t in _collect_printed_toc_titles(ordered)],
            )
            entries[:] = ordered
            if cancelled_rq:
                return
        for issue in local_issues:
            self.log.emit(f"[로컬 검사] {issue}")
        self.log.emit("최종 검수 완료: 적용 가능한 본문 수정은 OCR 백업과 EPUB에 반영됨")

    def _apply_structure_fixes(self, ordered, fixes: dict, page_logs: dict = None, duplicate_fingerprints=None) -> int:
        struct_applied = 0
        if page_logs is None:
            page_logs = {}
        by_page_audit = {int(e.get("page_no", 0)): e for e in ordered}
        for dm in fixes.get("demote_headings", []) or []:
            if not isinstance(dm, dict):
                continue
            p_no = int(dm.get("page_no", 0) or 0)
            t_txt = _plain_key(str(dm.get("text", "")))
            to_sec = bool(dm.get("to_section", False))
            ent = by_page_audit.get(p_no)
            if ent and ent.get("type") == "text":
                paras = _ordered_paragraphs(ent.get("paragraphs", []))
                for pr in paras:
                    if (pr.is_heading or pr.is_toc_candidate or pr.is_bic_candidate) and (not t_txt or _plain_key(pr.plain_text) == t_txt):
                        old_tg = self._paragraphs_to_editable_text([pr])
                        pr.is_heading = to_sec
                        pr.heading_level = 2 if to_sec else 0
                        pr.block_type = "divider" if to_sec else "paragraph"
                        pr.is_toc_candidate = False
                        pr.is_bic_candidate = to_sec
                        new_tg = self._paragraphs_to_editable_text([pr])
                        struct_applied += 1
                        page_logs.setdefault(p_no, []).append(f"[최종 구조 검수] '{old_tg}' → '{new_tg}'로 변경했습니다.")
                        self.log.emit(f"[최종 구조 검수 자동 수정] p{p_no}: '{old_tg}' → '{new_tg}' ({dm.get('reason', '')})")
                ent["paragraphs"] = paras
        for pm in fixes.get("promote_chapters", []) or []:
            if not isinstance(pm, dict):
                continue
            p_no = int(pm.get("page_no", 0) or 0)
            target_t = _plain_key(str(pm.get("target_text", "") or ""))
            ch_t = strip_structure_tags(str(pm.get("chapter_title", "") or "")).strip()
            ent = by_page_audit.get(p_no)
            if not ent or not ch_t:
                continue
            if ent.get("type") == "illustration":
                if str(ent.get("chapter_title", "") or "").strip() != ch_t:
                    ent["chapter_title"] = ch_t
                    struct_applied += 1
                    self.log.emit(f"[최종 구조 검수 장 승격(삽화)] p{p_no}: '{ch_t}' ({pm.get('reason', '')})")
            elif ent.get("type") == "text":
                paras = _ordered_paragraphs(ent.get("paragraphs", []))
                matched = False
                for pr in paras:
                    pk = _plain_key(pr.plain_text)
                    if target_t and (pk == target_t or pk.startswith(target_t) or target_t in pk):
                        old_tg = self._paragraphs_to_editable_text([pr])
                        pr.spans = [TextSpan(ch_t, True)]
                        pr.is_heading = True
                        pr.heading_level = 1
                        pr.block_type = "chapter_heading"
                        pr.is_toc_candidate = True
                        pr.is_bic_candidate = False
                        pr.is_scene_break = False
                        new_tg = self._paragraphs_to_editable_text([pr])
                        matched = True
                        struct_applied += 1
                        page_logs.setdefault(p_no, []).append(f"[최종 구조 검수 장 승격] '{old_tg}' → '{new_tg}'")
                        self.log.emit(f"[최종 구조 검수 장 승격] p{p_no}: '{old_tg}' → '{new_tg}' ({pm.get('reason', '')})")
                        break
                if not matched:
                    new_pr = OCRParagraph(
                        spans=[TextSpan(ch_t, True)],
                        is_heading=True,
                        heading_level=1,
                        block_type="chapter_heading",
                        reading_order=0,
                        is_toc_candidate=True,
                    )
                    paras.insert(0, new_pr)
                    for idx_u, p_u in enumerate(paras):
                        p_u.reading_order = idx_u
                    struct_applied += 1
                    page_logs.setdefault(p_no, []).append(f"[최종 구조 검수 장 삽입] '<title>{ch_t}</title>'")
                    self.log.emit(f"[최종 구조 검수 장 삽입] p{p_no}: '<title>{ch_t}</title>' ({pm.get('reason', '')})")
                ent["paragraphs"] = paras

        for rn in fixes.get("rename_chapters", []) or []:
            if not isinstance(rn, dict):
                continue
            p_no = int(rn.get("page_no", 0) or 0)
            old_t = _plain_key(str(rn.get("old_title", "")))
            new_t = strip_structure_tags(str(rn.get("new_title", ""))).strip()
            ent = by_page_audit.get(p_no)
            if not ent or not new_t:
                continue
            if ent.get("type") == "illustration":
                if not old_t or _plain_key(str(ent.get("chapter_title", ""))) == old_t:
                    ent["chapter_title"] = new_t
                    struct_applied += 1
                    self.log.emit(f"[최종 구조 검수 제목 수정] p{p_no}: '{new_t}' ({rn.get('reason', '')})")
            elif ent.get("type") == "text":
                paras = _ordered_paragraphs(ent.get("paragraphs", []))
                renamed = False
                for pr in paras:
                    is_cand = pr.is_heading or pr.is_toc_candidate or pr.block_type == "chapter_heading"
                    pk = _plain_key(pr.plain_text)
                    if (is_cand and (not old_t or pk == old_t or old_t in pk)) or (old_t and pk == old_t):
                        old_tg = self._paragraphs_to_editable_text([pr])
                        pr.spans = [TextSpan(new_t, pr.is_all_bold)]
                        pr.is_heading = True
                        pr.heading_level = 1
                        pr.block_type = "chapter_heading"
                        pr.is_toc_candidate = True
                        pr.is_bic_candidate = False
                        new_tg = self._paragraphs_to_editable_text([pr])
                        renamed = True
                        struct_applied += 1
                        page_logs.setdefault(p_no, []).append(f"[최종 구조 검수 제목 수정] '{old_tg}' → '{new_tg}'로 변경했습니다.")
                        self.log.emit(f"[최종 구조 검수 제목 수정] p{p_no}: '{old_tg}' → '{new_tg}' ({rn.get('reason', '')})")
                        break
                if renamed:
                    ent["paragraphs"] = paras
        drop_pages = set()
        dup_fp_pages = {p for pair in (duplicate_fingerprints or []) for p in pair}
        for rm in fixes.get("remove_duplicate_pages", []) or []:
            if not isinstance(rm, dict):
                continue
            p_no = int(rm.get("page_no", 0) or 0)
            ent_rm = by_page_audit.get(p_no)
            if p_no > 0 and ent_rm is not None:
                is_empty_text = ent_rm.get("type") == "text" and not any(pr.plain_text.strip() for pr in ent_rm.get("paragraphs", []))
                if is_empty_text or p_no in dup_fp_pages or "중복" in str(rm.get("reason", "")) or "重複" in str(rm.get("reason", "")):
                    if not is_empty_text and ent_rm.get("type") == "text" and p_no not in dup_fp_pages:
                        continue
                    drop_pages.add(p_no)
                    struct_applied += 1
                    self.log.emit(f"[최종 구조 검수 중복 페이지 제거] p{p_no} ({rm.get('reason', '')})")
        for ep in fixes.get("edit_paragraphs", []) or []:
            if not isinstance(ep, dict):
                continue
            p_no = int(ep.get("page_no", 0) or 0)
            p_idx = int(ep.get("para_index", -1))
            act = str(ep.get("action", "") or "").strip().lower()
            new_txt = strip_structure_tags(str(ep.get("text", "") or "")).strip()
            bt = str(ep.get("block_type", "paragraph") or "paragraph").strip().lower()
            ent = by_page_audit.get(p_no)
            if not ent or ent.get("type") != "text":
                continue
            paras = _ordered_paragraphs(ent.get("paragraphs", []))
            def _make_para(t_val, b_val):
                is_h = b_val in ("chapter_heading", "section_heading", "divider")
                hl = 1 if b_val == "chapter_heading" else (2 if b_val in ("section_heading", "divider") else 0)
                return OCRParagraph(
                    spans=[TextSpan(t_val, is_h)],
                    is_scene_break=(b_val == "scene_break"),
                    is_heading=is_h,
                    heading_level=hl,
                    block_type=b_val,
                    is_toc_entry=(b_val == "toc_entry"),
                    is_toc_candidate=(b_val == "chapter_heading"),
                    is_bic_candidate=(b_val == "divider"),
                )
            if act == "delete" and 0 <= p_idx < len(paras):
                paras.pop(p_idx)
                struct_applied += 1
                self.log.emit(f"[최종 구조 검수 줄 삭제] p{p_no}[{p_idx}] ({ep.get('reason', '')})")
            elif act == "replace" and 0 <= p_idx < len(paras) and new_txt:
                paras[p_idx] = _make_para(new_txt, bt)
                struct_applied += 1
                self.log.emit(f"[최종 구조 검수 줄 수정] p{p_no}[{p_idx}]: '{new_txt[:30]}' ({ep.get('reason', '')})")
            elif act == "set_type" and 0 <= p_idx < len(paras):
                cur_t = paras[p_idx].plain_text.strip() or new_txt
                if cur_t:
                    paras[p_idx] = _make_para(cur_t, bt)
                    struct_applied += 1
                    self.log.emit(f"[최종 구조 검수 속성 변경] p{p_no}[{p_idx}] → {bt} ({ep.get('reason', '')})")
            elif act in ("insert_before", "insert_after") and new_txt:
                ins_pos = max(0, min(len(paras), p_idx if act == "insert_before" else p_idx + 1))
                paras.insert(ins_pos, _make_para(new_txt, bt))
                struct_applied += 1
                self.log.emit(f"[최종 구조 검수 줄 삽입] p{p_no}[{ins_pos}]: '{new_txt[:30]}' ({ep.get('reason', '')})")
            for idx_u, p_u in enumerate(paras):
                p_u.reading_order = idx_u
            ent["paragraphs"] = paras

        toc_fix = fixes.get("set_toc_title")
        if isinstance(toc_fix, dict):
            new_toc_t = str(toc_fix.get("new_title", "") or "").strip()
            if new_toc_t:
                for ent in ordered:
                    if ent.get("type") != "text":
                        continue
                    paras = _ordered_paragraphs(ent.get("paragraphs", []))
                    if is_printed_toc_page(paras):
                        found_tt = False
                        changed_tt = False
                        for pr in paras[:4]:
                            if pr.block_type == "toc_title" or is_toc_title_text(pr.plain_text):
                                if pr.plain_text.strip() != new_toc_t:
                                    pr.spans = [TextSpan(new_toc_t, True)]
                                    pr.block_type = "toc_title"
                                    changed_tt = True
                                found_tt = True
                                break
                        if not found_tt:
                            paras.insert(0, OCRParagraph(spans=[TextSpan(new_toc_t, True)], block_type="toc_title", reading_order=0))
                            for idx_u, p_u in enumerate(paras):
                                p_u.reading_order = idx_u
                            changed_tt = True
                        if changed_tt:
                            ent["paragraphs"] = paras
                            struct_applied += 1
                            self.log.emit(f"[최종 구조 검수 목차 제목 수정] '{new_toc_t}' ({toc_fix.get('reason', '')})")
                        break

        for fi in fixes.get("fix_illustrations", []) or []:
            if not isinstance(fi, dict):
                continue
            p_no = int(fi.get("page_no", 0) or 0)
            act = str(fi.get("action", "") or "").strip().lower()
            ch_t = str(fi.get("chapter_title", "") or "").strip()
            ent = by_page_audit.get(p_no)
            if not ent or ent.get("type") != "illustration":
                continue
            if act == "clear_chapter_title" and ent.get("chapter_title"):
                ent.pop("chapter_title", None)
                struct_applied += 1
                self.log.emit(f"[최종 구조 검수 삽화 장 해제] p{p_no} ({fi.get('reason', '')})")
            elif act == "set_chapter_title" and ch_t:
                ent["chapter_title"] = ch_t
                struct_applied += 1
                self.log.emit(f"[최종 구조 검수 삽화 장 설정] p{p_no}: '{ch_t}' ({fi.get('reason', '')})")
            elif act == "remove":
                drop_pages.add(p_no)
                struct_applied += 1
                self.log.emit(f"[최종 구조 검수 삽화 제거] p{p_no} ({fi.get('reason', '')})")

        if drop_pages:
            ordered[:] = [e for e in ordered if int(e.get("page_no", 0)) not in drop_pages]
        return struct_applied
