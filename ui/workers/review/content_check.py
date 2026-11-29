from difflib import SequenceMatcher
import re
import unicodedata

from core.config.paths import DIR_OUT
from core.export.epub import deduplicate_entries
from core.export.epub.text_utils import _plain_key
from core.export.exporters import export_light_novel, save_ocr_backup
from core.ocr import merge_consecutive_special_paragraphs
from ui.workers.review.helpers import is_safe_content_correction, strip_for_diff


def _find_nth(haystack: str, needle: str, n: int) -> int:
    if not needle:
        return -1
    idx = -1
    start = 0
    for _ in range(max(1, int(n or 1))):
        idx = haystack.find(needle, start)
        if idx < 0:
            return -1
        start = idx + len(needle)
    return idx


def _norm_line_id(val: str) -> str:
    s = str(val or "").strip().lstrip("<").rstrip(">").strip()
    if s.isdigit():
        return f"id{s}"
    m = re.fullmatch(r"id\[?(\d+)\]?", s, re.IGNORECASE)
    if m:
        return f"id{m.group(1)}"
    return s


def _sync_line_items(old_items: list, new_cur: str) -> list:
    old_lines = [it["text"] for it in old_items]
    new_lines = new_cur.split("\n") if new_cur else []
    sm = SequenceMatcher(None, old_lines, new_lines)
    synced = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            synced.extend(old_items[i1:i2])
        elif tag == "replace":
            old_span = i2 - i1
            for k in range(j2 - j1):
                lid = old_items[i1 + k]["id"] if k < old_span else None
                synced.append({"id": lid, "text": new_lines[j1 + k]})
        elif tag == "insert":
            for k in range(j1, j2):
                synced.append({"id": None, "text": new_lines[k]})
    return synced


def apply_review_commands(old_text: str, commands: list, prev_page_text: str = "", next_page_text: str = ""):
    cur = old_text
    line_items = []
    id_counter = 1
    for ln in (old_text.split("\n") if old_text else []):
        if ln.strip():
            line_items.append({"id": f"id{id_counter}", "text": ln})
            id_counter += 1
        else:
            line_items.append({"id": None, "text": ln})
    applied_desc = []
    errors = []
    prev_c = "".join((prev_page_text or "").split())
    next_c = "".join((next_page_text or "").split())
    for idx, cmd in enumerate(commands or [], start=1):
        if not isinstance(cmd, dict):
            errors.append(f"#{idx}: 명령 객체가 dict가 아님")
            continue
        func = str(cmd.get("func") or cmd.get("op") or "").strip().lower()
        if func not in ("replace", "plus", "minus", "change", "sum"):
            errors.append(f"#{idx}: 지원하지 않는 func('{func}')")
            continue
        a_str = str(cmd.get("A", "") or "")
        b_str = str(cmd.get("B", "") or "")
        t_pos = str(cmd.get("T", "") or "").strip().lower()
        d_dir = str(cmd.get("D", "") or "down").strip().lower()
        try:
            c_idx = int(cmd.get("C", 1) if cmd.get("C") is not None else 1)
            if c_idx < 1:
                errors.append(f"#{idx}: C는 1 이상의 정수여야 함 (입력={c_idx})")
                continue
        except (TypeError, ValueError):
            errors.append(f"#{idx}: C가 정수가 아님")
            continue

        if func == "replace":
            if not a_str:
                errors.append(f"#{idx} replace: A(원본 문자열)가 비어 있음")
                continue
            if a_str == b_str or unicodedata.normalize("NFKC", a_str) == unicodedata.normalize("NFKC", b_str):
                continue
            a_plain_c = "".join(re.sub(r"</?(?:title|bic|toc_title|toc_entry|b|ft)\b[^>]*>", "", a_str, flags=re.IGNORECASE).split())
            b_plain_c = "".join(re.sub(r"</?(?:title|bic|toc_title|toc_entry|b|ft)\b[^>]*>", "", b_str, flags=re.IGNORECASE).split())
            if len(a_plain_c) >= 4 and len(b_plain_c) >= 4 and a_plain_c not in b_plain_c and b_plain_c not in a_plain_c:
                sim_ab = SequenceMatcher(None, a_plain_c, b_plain_c).ratio()
                if sim_ab < 0.25:
                    errors.append(f"#{idx} replace: 원문 '{a_str[:20]}'과 전혀 다른 문장으로 교체 불가 (누락 행 추가는 plus 사용)")
                    continue
            pos = _find_nth(cur, a_str, c_idx)
            if pos < 0:
                errors.append(f"#{idx} replace: 원문에서 {c_idx}번째 '{a_str[:24]}'를 찾지 못함")
                continue
            cur = cur[:pos] + b_str + cur[pos + len(a_str):]
            line_items = _sync_line_items(line_items, cur)
            applied_desc.append(("replace", a_str, b_str))
        elif func == "plus":
            if not b_str:
                errors.append(f"#{idx} plus: B(추가 문자열)가 비어 있음")
                continue
            if t_pos not in ("up", "down", "center"):
                errors.append(f"#{idx} plus: T는 up/down/center 중 하나여야 함 (입력='{t_pos}')")
                continue
            b_c = "".join(b_str.split())
            cur_c = "".join(cur.split())
            if t_pos == "up":
                if b_c and cur_c.startswith(b_c):
                    continue
                if prev_c and b_c and len(prev_c) >= len(b_c) and prev_c[-len(b_c):] == b_c:
                    continue
                cur = (b_str + "\n" + cur) if cur else b_str
                line_items = _sync_line_items(line_items, cur)
                applied_desc.append(("plus_up", b_str))
            elif t_pos == "down":
                if b_c and cur_c.endswith(b_c):
                    continue
                if next_c and b_c and len(next_c) >= len(b_c) and next_c[:len(b_c)] == b_c:
                    continue
                cur = (cur + "\n" + b_str) if cur else b_str
                line_items = _sync_line_items(line_items, cur)
                applied_desc.append(("plus_down", b_str))
            else:
                if not a_str:
                    errors.append(f"#{idx} plus(center): 기준 A가 비어 있음")
                    continue
                if d_dir not in ("up", "down"):
                    errors.append(f"#{idx} plus(center): D는 up/down 중 하나여야 함 (입력='{d_dir}')")
                    continue
                pos = _find_nth(cur, a_str, c_idx)
                if pos < 0:
                    errors.append(f"#{idx} plus(center): 원문에서 {c_idx}번째 '{a_str[:24]}'를 찾지 못함")
                    continue
                if d_dir == "up":
                    before_c = "".join(cur[:pos].split())
                    if b_c and before_c.endswith(b_c):
                        continue
                    cur = cur[:pos] + b_str + "\n" + cur[pos:]
                    line_items = _sync_line_items(line_items, cur)
                    applied_desc.append(("plus_center_up", a_str, b_str))
                else:
                    end_pos = pos + len(a_str)
                    after_c = "".join(cur[end_pos:].split())
                    if b_c and after_c.startswith(b_c):
                        continue
                    cur = cur[:end_pos] + "\n" + b_str + cur[end_pos:]
                    line_items = _sync_line_items(line_items, cur)
                    applied_desc.append(("plus_center", a_str, b_str))
        elif func == "minus":
            if not a_str:
                errors.append(f"#{idx} minus: 삭제할 A가 비어 있음")
                continue
            pos = _find_nth(cur, a_str, c_idx)
            if pos < 0:
                errors.append(f"#{idx} minus: 원문에서 {c_idx}번째 '{a_str[:24]}'를 찾지 못함")
                continue
            a_c = "".join(a_str.split())
            if pos == 0 and a_c and prev_c and not prev_c.endswith(a_c) and cur.count(a_str) == 1:
                continue
            if pos + len(a_str) >= len(cur.rstrip()) and a_c and next_c and not next_c.startswith(a_c) and cur.count(a_str) == 1:
                continue
            before = cur[:pos]
            after = cur[pos + len(a_str):]
            if before.endswith("\n") and after.startswith("\n"):
                cur = before[:-1] + after
            elif not before and after.startswith("\n"):
                cur = after[1:]
            elif before.endswith("\n") and not after:
                cur = before[:-1]
            else:
                cur = before + after
            line_items = _sync_line_items(line_items, cur)
            applied_desc.append(("minus", a_str))
        elif func == "change":
            a_id = _norm_line_id(a_str)
            b_id = _norm_line_id(b_str)
            if not a_id or not b_id:
                errors.append(f"#{idx} change: A와 B의 줄 ID가 필요함")
                continue
            if a_id == b_id:
                continue
            ia = next((i for i, it in enumerate(line_items) if it["id"] == a_id), -1)
            ib = next((i for i, it in enumerate(line_items) if it["id"] == b_id), -1)
            if ia < 0 or ib < 0:
                errors.append(f"#{idx} change: 줄 ID('{a_id}', '{b_id}')를 찾지 못함")
                continue
            line_items[ia], line_items[ib] = line_items[ib], line_items[ia]
            cur = "\n".join(it["text"] for it in line_items)
            applied_desc.append(("change", a_id, b_id))
        elif func == "sum":
            a_id = _norm_line_id(a_str)
            b_id = _norm_line_id(b_str)
            if not a_id or not b_id:
                errors.append(f"#{idx} sum: A와 B의 줄 ID가 필요함")
                continue
            if a_id == b_id:
                continue
            ia = next((i for i, it in enumerate(line_items) if it["id"] == a_id), -1)
            ib = next((i for i, it in enumerate(line_items) if it["id"] == b_id), -1)
            if ia < 0 or ib < 0:
                errors.append(f"#{idx} sum: 줄 ID('{a_id}', '{b_id}')를 찾지 못함")
                continue
            merged_text = line_items[ia]["text"] + line_items[ib]["text"]
            line_items[ia] = {"id": line_items[ia]["id"], "text": merged_text}
            line_items.pop(ib)
            cur = "\n".join(it["text"] for it in line_items)
            applied_desc.append(("sum", a_id, b_id))
    return cur.strip(), applied_desc, errors


def format_commands_ko(actions: list) -> str:
    if not actions:
        return ""
    clauses = []
    for idx, act in enumerate(actions):
        is_last = idx == len(actions) - 1
        kind = act[0]
        if kind == "replace":
            _, a_s, b_s = act
            a_p = a_s[:28] + ("…" if len(a_s) > 28 else "")
            b_p = b_s[:28] + ("…" if len(b_s) > 28 else "")
            clauses.append(f"원문 '{a_p}'를 '{b_p}'로 변경" + ("했습니다." if is_last else "하고"))
        elif kind == "plus_up":
            _, b_s = act
            b_p = b_s[:28] + ("…" if len(b_s) > 28 else "")
            clauses.append(f"'{b_p}'를 맨 위에 추가" + ("했습니다." if is_last else "하고"))
        elif kind == "plus_down":
            _, b_s = act
            b_p = b_s[:28] + ("…" if len(b_s) > 28 else "")
            clauses.append(f"'{b_p}'를 맨 아래에 추가" + ("했습니다." if is_last else "하고"))
        elif kind == "plus_center":
            _, a_s, b_s = act
            a_p = a_s[:20] + ("…" if len(a_s) > 20 else "")
            b_p = b_s[:28] + ("…" if len(b_s) > 28 else "")
            clauses.append(f"'{b_p}'를 중간('{a_p}' 다음)에 추가" + ("했습니다." if is_last else "하고"))
        elif kind == "plus_center_up":
            _, a_s, b_s = act
            a_p = a_s[:20] + ("…" if len(a_s) > 20 else "")
            b_p = b_s[:28] + ("…" if len(b_s) > 28 else "")
            clauses.append(f"'{b_p}'를 중간('{a_p}' 이전)에 추가" + ("했습니다." if is_last else "하고"))
        elif kind == "minus":
            _, a_s = act
            a_p = a_s[:28] + ("…" if len(a_s) > 28 else "")
            clauses.append(f"'{a_p}'를 삭제" + ("했습니다." if is_last else "하고"))
        elif kind == "change":
            _, a_id, b_id = act
            clauses.append(f"{a_id}와 {b_id}의 순서를 변경" + ("했습니다." if is_last else "하고"))
        elif kind == "sum":
            _, a_id, b_id = act
            clauses.append(f"{a_id}와 {b_id}를 하나로 병합" + ("했습니다." if is_last else "하고"))
    return ", ".join(clauses)


def _prevent_cross_page_completion(old_text: str, new_text: str, prev_page_text: str, next_page_text: str) -> str:
    old_c = "".join(old_text.split())
    new_c = "".join(new_text.split())
    if not old_c or not new_c:
        return new_text
    if next_page_text and new_c.startswith(old_c) and len(new_c) > len(old_c):
        added_tail = new_c[len(old_c):]
        next_c = "".join(next_page_text.split())
        if len(added_tail) >= 2 and next_c.startswith(added_tail):
            return old_text.strip()
    if next_page_text:
        next_c = "".join(next_page_text.split())
        for k in range(min(30, len(next_c), len(new_c)), 1, -1):
            piece = next_c[:k]
            if new_c.endswith(piece) and not old_c.endswith(piece):
                stripped = new_text.rstrip()
                pos = len(stripped) - 1
                p_idx = len(piece) - 1
                while pos >= 0 and p_idx >= 0:
                    if stripped[pos].isspace():
                        pos -= 1
                        continue
                    if stripped[pos] == piece[p_idx]:
                        pos -= 1
                        p_idx -= 1
                    else:
                        break
                if p_idx < 0:
                    return stripped[:pos + 1].rstrip()
                break
    return new_text


_ISSUE_PAGE_RE = re.compile(r"(?:PAGE\s*|p|페이지|ページ)\s*(\d+)|\b(\d+)\s*(?:페이지|ページ)", re.IGNORECASE)


class ContentCheckWorkerMixin:
    @staticmethod
    def _paragraphs_to_line_dict(paragraphs) -> dict:
        lines = {}
        idx = 1
        for p in paragraphs:
            line = "".join(f"<b>{span.text}</b>" if span.is_bold else span.text for span in p.spans)
            if not line.strip():
                continue
            if not p.is_scene_break:
                if p.block_type == "toc_title":
                    line = f"<toc_title>{line}</toc_title>"
                elif p.is_toc_entry or p.block_type == "toc_entry":
                    line = f"<toc_entry>{line}</toc_entry>"
                elif p.is_toc_candidate:
                    line = f"<title>{line}</title>"
                elif p.is_bic_candidate:
                    line = f"<bic>{line}</bic>"
            lines[f"id{idx}"] = line
            idx += 1
        return lines

    def _run_content_review_passes(self, transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design, checks, content_checks, printed_toc=None):
        bulk_large_policy = None
        max_passes = max(1, min(3, int(self.opts.gemini_review_passes)))
        review_history_by_page = {}

        for pass_no in range(1, max_passes + 1):
            if self._cancelled:
                return ordered, chapters, True
            review_pages = []
            for entry in ordered:
                if entry.get("type") != "text":
                    continue
                p_no = int(entry.get("page_no", 0))
                paras = entry.get("paragraphs", [])
                text = self._paragraphs_to_editable_text(paras)
                if not text.strip():
                    continue
                has_long_line = any(len(line.strip()) >= 110 for line in text.splitlines())
                page_item = {
                    "page_no": p_no,
                    "type": "text",
                    "needs_paragraph_split": has_long_line,
                    "lines": self._paragraphs_to_line_dict(paras),
                    "text": text,
                }
                if p_no in review_history_by_page:
                    for rk, rv in review_history_by_page[p_no].items():
                        page_item[rk] = rv
                review_pages.append(page_item)
            if not review_pages:
                break
            batch_size = max(1, int(getattr(self.opts, "gemini_review_batch_size", 15)))
            est_batches = max(1, (len(review_pages) + batch_size - 1) // batch_size)
            self.progress_stage.emit(f"5/5 최종 내용 검수 {pass_no}/{max_passes} (0/{est_batches})")
            self.progress.emit(0, est_batches)
            self.log.emit(f"Gemini 최종 내용 검수 {pass_no}/{max_passes}: 본문 {len(review_pages)}페이지 · {', '.join(checks)}")

            def on_review_progress(done: int, total_b: int):
                self.progress_stage.emit(f"5/5 최종 내용 검수 {pass_no}/{max_passes} ({done}/{total_b})")
                self.progress.emit(done, total_b)
                self._emit_token_usage(transcriber)

            by_page = {int(entry.get("page_no", 0)): entry for entry in ordered}
            proposed_by_page = {}
            failed_review_pages = {}

            def _collect_batch_proposals(batch_data: dict):
                for corr in batch_data.get("corrections", []) or []:
                    if not isinstance(corr, dict):
                        continue
                    p_no = int(corr.get("page_no", 0) or 0)
                    entry = by_page.get(p_no)
                    if not entry or entry.get("type") != "text":
                        continue
                    cmds = corr.get("commands")
                    if not isinstance(cmds, list) or not cmds:
                        continue
                    old_text = self._paragraphs_to_editable_text(entry.get("paragraphs", []))
                    prev_ent = by_page.get(p_no - 1)
                    next_ent = by_page.get(p_no + 1)
                    prev_txt = self._paragraphs_to_editable_text(prev_ent.get("paragraphs", [])) if prev_ent and prev_ent.get("type") == "text" else ""
                    next_txt = self._paragraphs_to_editable_text(next_ent.get("paragraphs", [])) if next_ent and next_ent.get("type") == "text" else ""
                    test_text, test_acts, cmd_errors = apply_review_commands(old_text, cmds, prev_txt, next_txt)
                    if cmd_errors:
                        err_msg = "; ".join(cmd_errors)
                        failed_review_pages[p_no] = err_msg
                        self.log.emit(f"[검수 명령 규격/적용 오류 · 재시도 예정] p{p_no}: {err_msg}")
                    if test_acts:
                        proposed_by_page[p_no] = cmds
                        if not cmd_errors:
                            failed_review_pages.pop(p_no, None)

            try:
                transcriber.review_epub_content(
                    review_pages,
                    content_checks,
                    cancelled_fn=lambda: self._cancelled,
                    max_concurrent=max(1, int(self.opts.gemini_max_concurrent)),
                    progress_cb=on_review_progress,
                    log_cb=self._log_and_track,
                    original_loader=original_loader,
                    batch_size=batch_size,
                    on_batch_done=_collect_batch_proposals,
                    printed_toc=printed_toc,
                )
                self._emit_token_usage(transcriber)
            except InterruptedError:
                return ordered, chapters, True
            except Exception as exc:
                self.log.emit(f"[Gemini 최종 내용 검수 실패] {exc}")
                break
            if self._cancelled:
                return ordered, chapters, True

            if failed_review_pages and not self._cancelled:
                retry_pages = [
                    {**rp, "previous_error": failed_review_pages[int(rp["page_no"])]}
                    for rp in review_pages
                    if int(rp["page_no"]) in failed_review_pages
                ]
                if retry_pages:
                    self.log.emit(f"[검수 명령 오류 페이지 재시도] {len(retry_pages)}페이지 ({batch_size}장씩 묶음)")
                    failed_review_pages.clear()
                    try:
                        transcriber.review_epub_content(
                            retry_pages,
                            content_checks,
                            cancelled_fn=lambda: self._cancelled,
                            max_concurrent=max(1, int(self.opts.gemini_max_concurrent)),
                            progress_cb=on_review_progress,
                            log_cb=self._log_and_track,
                            original_loader=original_loader,
                            batch_size=batch_size,
                            on_batch_done=_collect_batch_proposals,
                            printed_toc=printed_toc,
                        )
                        self._emit_token_usage(transcriber)
                    except InterruptedError:
                        return ordered, chapters, True
                    except Exception as exc:
                        self.log.emit(f"[검수 명령 오류 재시도 실패] {exc}")

            def _verify_and_filter_proposals(prop_map: dict):
                if not prop_map:
                    return {}, set()
                verify_items = []
                id_seq = 1
                id_to_page = {}
                for p_no in sorted(prop_map):
                    ent_v = by_page.get(p_no)
                    if not ent_v:
                        continue
                    tagged_cmds = []
                    for c in prop_map[p_no]:
                        if not isinstance(c, dict):
                            continue
                        cid = f"id{id_seq}"
                        id_seq += 1
                        id_to_page[cid] = p_no
                        tagged_cmds.append({**c, "id": cid})
                    if tagged_cmds:
                        verify_items.append({
                            "page_no": p_no,
                            "text": "\n".join(f"{k}: {v}" for k, v in self._paragraphs_to_line_dict(ent_v.get("paragraphs", [])).items()),
                            "commands": tagged_cmds,
                        })
                if not verify_items:
                    return prop_map, set()
                self.progress_stage.emit(f"5/5 수정 명령 체크 {pass_no}/{max_passes} ({len(verify_items)}페이지)")
                self.log.emit(f"수정 명령 체크 시작: {len(verify_items)}페이지")
                try:
                    rejected_ids = transcriber.verify_review_commands(
                        verify_items,
                        cancelled_fn=lambda: self._cancelled,
                        max_concurrent=max(1, int(self.opts.gemini_max_concurrent)),
                        log_cb=self._log_and_track,
                        original_loader=original_loader,
                        batch_size=min(10, batch_size),
                    )
                    self._emit_token_usage(transcriber)
                except InterruptedError:
                    raise
                except Exception as exc:
                    self.log.emit(f"[수정 명령 체크 오류 · 통과 처리] {exc}")
                    rejected_ids = set()

                approved_map = {}
                rejected_pages = set()
                for item in verify_items:
                    p_no = item["page_no"]
                    kept = []
                    for tc in item["commands"]:
                        if tc["id"] in rejected_ids:
                            rejected_pages.add(p_no)
                        else:
                            kept.append({k: v for k, v in tc.items() if k != "id"})
                    if kept:
                        approved_map[p_no] = kept
                if rejected_ids:
                    self.log.emit(f"[수정 명령 체크] {len(rejected_ids)}개 부적절한 명령 제외 (대상 페이지: {sorted(rejected_pages)})")
                else:
                    self.log.emit("[수정 명령 체크] 제외된 명령 없음 (none)")
                return approved_map, rejected_pages

            approved_map, rejected_pages = _verify_and_filter_proposals(proposed_by_page)

            if rejected_pages and not self._cancelled:
                rej_retry_pages = [
                    {**rp, "previous_error": "이전 수정 명령이 이미지와 불일치하거나 부적절하여(루비 추가/문맥 추측/문장 완성 등) 거부되었습니다. 이미지를 다시 확인해 정확한 명령만 반환하세요."}
                    for rp in review_pages
                    if int(rp["page_no"]) in rejected_pages and int(rp["page_no"]) not in approved_map
                ]
                if rej_retry_pages:
                    self.log.emit(f"[체크 거부 페이지 재시도] {len(rej_retry_pages)}페이지")
                    retry_proposed = {}
                    def _collect_rej_retry(batch_data: dict):
                        for corr in batch_data.get("corrections", []) or []:
                            if isinstance(corr, dict):
                                p_no = int(corr.get("page_no", 0) or 0)
                                cmds = corr.get("commands")
                                if p_no > 0 and isinstance(cmds, list) and cmds:
                                    retry_proposed[p_no] = cmds
                    try:
                        transcriber.review_epub_content(
                            rej_retry_pages,
                            content_checks,
                            cancelled_fn=lambda: self._cancelled,
                            max_concurrent=max(1, int(self.opts.gemini_max_concurrent)),
                            progress_cb=on_review_progress,
                            log_cb=self._log_and_track,
                            original_loader=original_loader,
                            batch_size=batch_size,
                            on_batch_done=_collect_rej_retry,
                            printed_toc=printed_toc,
                        )
                        self._emit_token_usage(transcriber)
                        if retry_proposed:
                            re_approved, _ = _verify_and_filter_proposals(retry_proposed)
                            approved_map.update(re_approved)
                    except InterruptedError:
                        return ordered, chapters, True
                    except Exception as exc:
                        self.log.emit(f"[체크 거부 페이지 재시도 오류 · 넘어감] {exc}")

            changed = 0
            page_select = {}
            for page_no in sorted(approved_map):
                cmds = approved_map[page_no]
                entry = by_page.get(page_no)
                if not entry or entry.get("type") != "text":
                    continue
                old_paras = entry.get("paragraphs", [])
                old_text = self._paragraphs_to_editable_text(old_paras)
                prev_ent = by_page.get(page_no - 1)
                next_ent = by_page.get(page_no + 1)
                prev_txt = self._paragraphs_to_editable_text(prev_ent.get("paragraphs", [])) if prev_ent and prev_ent.get("type") == "text" else ""
                next_txt = self._paragraphs_to_editable_text(next_ent.get("paragraphs", [])) if next_ent and next_ent.get("type") == "text" else ""
                new_text, cmd_descs, _ = apply_review_commands(old_text, cmds, prev_txt, next_txt)
                if not cmd_descs:
                    continue
                guarded = _prevent_cross_page_completion(old_text, new_text, prev_txt, next_txt)
                if guarded != new_text:
                    self.log.emit(f"[페이지 간 문장 완성 차단] p{page_no}: 다음 페이지 문장 보완 부분 제거")
                    new_text = guarded
                if not new_text or new_text == old_text.strip():
                    continue
                if not is_safe_content_correction(old_text, new_text):
                    if bulk_large_policy == "keep":
                        page_select[page_no] = "사용자 유지 선택"
                        self.log.emit(f"[수정 제외 · 사용자 유지 선택] p{page_no}")
                        continue
                    if bulk_large_policy != "apply":
                        old_pl = strip_for_diff(old_text)
                        new_pl = strip_for_diff(new_text)
                        sim = SequenceMatcher(None, old_pl, new_pl).ratio() * 100.0
                        decision = self._ask_user_correction_preview({
                            "page_no": page_no,
                            "image": original_loader(page_no),
                            "old_text": old_text,
                            "new_text": new_text,
                            "reason": format_commands_ko(cmd_descs),
                            "similarity": sim,
                        })
                        act = decision.get("action", "keep")
                        if act == "cancel":
                            self._cancelled = True
                            return ordered, chapters, True
                        if decision.get("apply_all"):
                            bulk_large_policy = act
                        if act != "apply":
                            page_select[page_no] = "사용자 유지 선택"
                            self.log.emit(f"[수정 제외 · 사용자 유지 선택] p{page_no}")
                            continue
                        edited = str(decision.get("edited_text", "")).strip()
                        if edited:
                            new_text = edited

                prev_heading_map = {
                    _plain_key(p.plain_text): (p.is_heading, p.heading_level, p.block_type, p.is_toc_candidate, p.is_bic_candidate, p.is_toc_entry)
                    for p in old_paras
                    if p.plain_text.strip()
                }
                new_paras = merge_consecutive_special_paragraphs(self._editable_text_to_paragraphs(new_text))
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
                entry["paragraphs"] = new_paras
                entry["ocr_error"] = ""
                changed += 1
                reason = format_commands_ko(cmd_descs)
                page_select[page_no] = f"수정 반영 ({reason})" if reason else "수정 반영"
                msg_ok = f"[Gemini 수정 반영] p{page_no}" + (f": {reason}" if reason else "")
                self.log.emit(msg_ok)
                self.page_status.emit(page_no, "성공", msg_ok, self._paragraphs_to_editable_text(new_paras))

            if pass_no < max_passes:
                res_key = f"result{pass_no}"
                for rp in review_pages:
                    p_no = int(rp["page_no"])
                    ent_cur = by_page.get(p_no)
                    cur_lines = self._paragraphs_to_line_dict(ent_cur.get("paragraphs", [])) if ent_cur else rp.get("lines", {})
                    review_history_by_page.setdefault(p_no, {})[res_key] = {
                        "select": page_select.get(p_no, "유지 (수정 없음)"),
                        "text": cur_lines,
                    }

            if not changed:
                self.log.emit("Gemini 최종 내용 검수: 적용할 수정 사항이 없습니다.")
                break
            ordered = deduplicate_entries(sorted(ordered, key=lambda entry: int(entry.get("page_no", 0))))
            save_ocr_backup(backup_dir, ordered)
            _, chapters = export_light_novel(DIR_OUT, epub_path.stem, ordered, epub_path, self.opts.save_txt_folder, True, design)
            self.chapters_updated.emit([c.title for c in chapters if c.title])
            self.log.emit(f"최종 검수 수정 적용 완료: {changed}페이지 수정 · EPUB 재생성")
            if self._cancelled:
                return ordered, chapters, True
        if getattr(self.opts, "gemini_review_page_check", True) and not self._cancelled:
            ordered, chapters, cancelled_pc = self._run_page_check_pass(
                transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design, checks, content_checks, printed_toc=printed_toc
            )
            if cancelled_pc:
                return ordered, chapters, True
        return ordered, chapters, False

    def _run_page_check_pass(self, transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design, checks, content_checks, printed_toc=None):
        check_pages = []
        for entry in ordered:
            if entry.get("type") != "text":
                continue
            p_no = int(entry.get("page_no", 0))
            text = self._paragraphs_to_editable_text(entry.get("paragraphs", []))
            if text.strip():
                check_pages.append({"page_no": p_no, "text": text})
        if not check_pages:
            return ordered, chapters, False

        pc_bs = max(1, int(getattr(self.opts, "gemini_page_check_batch_size", 15)))
        est_b = max(1, (len(check_pages) + pc_bs - 1) // pc_bs)
        self.progress_stage.emit(f"5/5 페이지 체크 (0/{est_b})")
        self.progress.emit(0, est_b)
        self.log.emit(f"페이지 체크 시작: 본문 {len(check_pages)}페이지 ({pc_bs}장씩 청크 검사)")

        def on_pc_progress(done: int, total_b: int):
            self.progress_stage.emit(f"5/5 페이지 체크 ({done}/{total_b})")
            self.progress.emit(done, total_b)
            self._emit_token_usage(transcriber)

        try:
            flagged = transcriber.check_pages_after_review(
                check_pages,
                cancelled_fn=lambda: self._cancelled,
                max_concurrent=max(1, int(self.opts.gemini_max_concurrent)),
                progress_cb=on_pc_progress,
                log_cb=self._log_and_track,
                original_loader=original_loader,
                batch_size=pc_bs,
            )
            self._emit_token_usage(transcriber)
        except InterruptedError:
            return ordered, chapters, True
        except Exception as exc:
            self.log.emit(f"[페이지 체크 오류 · 전체 통과 처리] {exc}")
            return ordered, chapters, False

        if not flagged:
            self.log.emit("페이지 체크 완료: 모든 페이지 이상 없음")
            return ordered, chapters, False

        self.log.emit(f"페이지 체크 결과: {len(flagged)}페이지 재검수 필요")
        by_page = {int(entry.get("page_no", 0)): entry for entry in ordered}
        re_pages = []
        for p_no in sorted(flagged):
            ent = by_page.get(p_no)
            if not ent or ent.get("type") != "text":
                continue
            paras = ent.get("paragraphs", [])
            txt_p = self._paragraphs_to_editable_text(paras)
            re_pages.append({
                "page_no": p_no,
                "type": "text",
                "needs_paragraph_split": any(len(l.strip()) >= 110 for l in txt_p.splitlines()),
                "lines": self._paragraphs_to_line_dict(paras),
                "text": txt_p,
            })
        if not re_pages:
            return ordered, chapters, False

        rev_bs = max(1, int(getattr(self.opts, "gemini_review_batch_size", 15)))
        re_proposed = {}

        def _collect_recheck(batch_data: dict):
            for corr in batch_data.get("corrections", []) or []:
                if isinstance(corr, dict):
                    p_no_c = int(corr.get("page_no", 0) or 0)
                    cmds = corr.get("commands")
                    if p_no_c > 0 and isinstance(cmds, list) and cmds:
                        re_proposed[p_no_c] = cmds

        try:
            transcriber.review_epub_content(
                re_pages,
                content_checks,
                cancelled_fn=lambda: self._cancelled,
                max_concurrent=max(1, int(self.opts.gemini_max_concurrent)),
                progress_cb=lambda d, t: self._emit_token_usage(transcriber),
                log_cb=self._log_and_track,
                original_loader=original_loader,
                batch_size=rev_bs,
                on_batch_done=_collect_recheck,
                printed_toc=printed_toc,
            )
            self._emit_token_usage(transcriber)
        except InterruptedError:
            return ordered, chapters, True
        except Exception as exc:
            self.log.emit(f"[페이지 체크 재검수 실패] {exc}")
            return ordered, chapters, False

        verify_items = []
        id_seq = 1
        for p_no in sorted(re_proposed):
            ent_v = by_page.get(p_no)
            if not ent_v or ent_v.get("type") != "text":
                continue
            tagged_cmds = []
            for c in re_proposed[p_no]:
                if isinstance(c, dict):
                    tagged_cmds.append({**c, "id": f"id{id_seq}"})
                    id_seq += 1
            if tagged_cmds:
                verify_items.append({
                    "page_no": p_no,
                    "text": "\n".join(f"{k}: {v}" for k, v in self._paragraphs_to_line_dict(ent_v.get("paragraphs", [])).items()),
                    "commands": tagged_cmds,
                })
        if verify_items:
            try:
                rej_ids = transcriber.verify_review_commands(
                    verify_items,
                    cancelled_fn=lambda: self._cancelled,
                    max_concurrent=max(1, int(self.opts.gemini_max_concurrent)),
                    log_cb=self._log_and_track,
                    original_loader=original_loader,
                    batch_size=min(10, rev_bs),
                )
                self._emit_token_usage(transcriber)
            except InterruptedError:
                return ordered, chapters, True
            except Exception:
                rej_ids = set()
            filtered_pc = {}
            for item in verify_items:
                kept = [{k: v for k, v in tc.items() if k != "id"} for tc in item["commands"] if tc["id"] not in rej_ids]
                if kept:
                    filtered_pc[item["page_no"]] = kept
            re_proposed = filtered_pc

        changed = 0
        for p_no in sorted(re_proposed):
            ent = by_page.get(p_no)
            if not ent or ent.get("type") != "text":
                continue
            old_paras = ent.get("paragraphs", [])
            old_text = self._paragraphs_to_editable_text(old_paras)
            prev_ent = by_page.get(p_no - 1)
            next_ent = by_page.get(p_no + 1)
            prev_txt = self._paragraphs_to_editable_text(prev_ent.get("paragraphs", [])) if prev_ent and prev_ent.get("type") == "text" else ""
            next_txt = self._paragraphs_to_editable_text(next_ent.get("paragraphs", [])) if next_ent and next_ent.get("type") == "text" else ""
            new_text, cmd_descs, _ = apply_review_commands(old_text, re_proposed[p_no], prev_txt, next_txt)
            if not cmd_descs:
                continue
            guarded = _prevent_cross_page_completion(old_text, new_text, prev_txt, next_txt)
            if guarded != new_text:
                new_text = guarded
            if not new_text or new_text == old_text.strip():
                continue
            if not is_safe_content_correction(old_text, new_text):
                self.log.emit(f"[페이지 체크 재검수 차단 · 과도한 변경] p{p_no}")
                continue
            new_paras = merge_consecutive_special_paragraphs(self._editable_text_to_paragraphs(new_text))
            ent["paragraphs"] = new_paras
            ent["ocr_error"] = ""
            changed += 1
            reason = format_commands_ko(cmd_descs)
            msg_ok = f"[페이지 체크 재검수 반영] p{p_no}: {reason}"
            self.log.emit(msg_ok)
            self.page_status.emit(p_no, "성공", msg_ok, self._paragraphs_to_editable_text(new_paras))

        if changed > 0:
            ordered = deduplicate_entries(sorted(ordered, key=lambda entry: int(entry.get("page_no", 0))))
            save_ocr_backup(backup_dir, ordered)
            _, chapters = export_light_novel(DIR_OUT, epub_path.stem, ordered, epub_path, self.opts.save_txt_folder, True, design)
            self.chapters_updated.emit([c.title for c in chapters if c.title])
            self.log.emit(f"페이지 체크 재검수 반영 완료: {changed}페이지 수정 · EPUB 재생성")
        return ordered, chapters, False
