from difflib import SequenceMatcher
import re
import unicodedata

from core.config.paths import DIR_OUT
from core.export.epub import deduplicate_entries
from core.export.epub.text_utils import _plain_key
from core.export.exporters import export_light_novel, save_ocr_backup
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


def _format_line_label(line_id: str) -> str:
    m = re.fullmatch(r"id(\d+)", str(line_id or "").strip(), re.IGNORECASE)
    if m:
        return f"{int(m.group(1))}번째 줄"
    return str(line_id)


def _norm_width_and_quotes(s: str) -> str:
    t = unicodedata.normalize("NFKC", s or "")
    return t.translate(str.maketrans({
        "“": '"', "”": '"', "＂": '"',
        "‘": "'", "’": "'", "＇": "'",
    }))


def _collapse_inline_tag_newlines(s: str) -> str:
    if not s or "\n" not in s:
        return s
    return re.sub(
        r"<(title|bic|toc_title|toc_entry)\b([^>]*)>(.*?)</\1>",
        lambda m: f"<{m.group(1)}{m.group(2)}>{''.join(m.group(3).splitlines())}</{m.group(1)}>",
        s,
        flags=re.IGNORECASE | re.DOTALL,
    )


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


def apply_review_commands(old_text: str, commands: list, prev_page_text: str = "", next_page_text: str = "", allowed_funcs=None):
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
    last_down_insert_offset = {}
    prev_c = "".join((prev_page_text or "").split())
    next_c = "".join((next_page_text or "").split())
    _ORDER_PRIORITY = {"replace": 0, "plus": 1, "minus": 2, "del_ruby": 3, "del_strong": 4, "ruby": 5, "strong": 6}
    ordered_cmds = [
        c for _, c in sorted(
            enumerate(commands or []),
            key=lambda pair: (
                _ORDER_PRIORITY.get(str((pair[1] or {}).get("func") or (pair[1] or {}).get("op") or "").strip().lower(), 99)
                if isinstance(pair[1], dict) else 99,
                pair[0],
            ),
        )
    ]
    for idx, cmd in enumerate(ordered_cmds, start=1):
        if not isinstance(cmd, dict):
            errors.append(f"#{idx}: 명령 객체가 dict가 아님")
            continue
        func = str(cmd.get("func") or cmd.get("op") or "").strip().lower()
        if func not in ("replace", "plus", "minus", "strong", "ruby", "del_strong", "del_ruby"):
            errors.append(f"#{idx}: 지원하지 않는 func('{func}') (줄 병합은 로컬에서 자동 처리되므로 사용하지 마세요)")
            continue
        if allowed_funcs is not None and func not in allowed_funcs:
            errors.append(f"#{idx}: 이 단계에서는 '{func}' 명령을 사용할 수 없음 (허용: {', '.join(sorted(allowed_funcs))})")
            continue
        a_str = str(cmd.get("A", "") or "")
        b_str = _collapse_inline_tag_newlines(str(cmd.get("B", "") or ""))
        t_pos = str(cmd.get("T", "") or "").strip().lower()
        d_raw = cmd.get("D")
        d_dir = str(d_raw if d_raw is not None else "").strip().lower()
        if d_dir == "right":
            d_dir = "up"
        elif d_dir == "left":
            d_dir = "down"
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
            if "\n" in a_str or "\r" in a_str or "\n" in b_str or "\r" in b_str:
                errors.append(f"#{idx} replace: 줄바꿈(\\n)을 포함하거나 여러 줄을 합칠 수 없음 (한 줄 내부만 수정하고 줄 추가는 plus 사용)")
                continue
            for _tag in ("title", "bic"):
                _a_has = bool(re.search(rf"<\s*/?{_tag}\b", a_str, re.IGNORECASE))
                _b_has = bool(re.search(rf"<\s*/?{_tag}\b", b_str, re.IGNORECASE))
                if _a_has and not _b_has:
                    _full_m = re.fullmatch(rf"\s*<{_tag}\b[^>]*>(.*)</{_tag}>\s*", a_str, re.IGNORECASE | re.DOTALL)
                    if _full_m:
                        _inner_b = b_str.strip()
                        b_str = f"<{_tag}>{_inner_b}</{_tag}>" if _inner_b else a_str
                    else:
                        b_str = a_str
                    break
            if a_str == b_str or _norm_width_and_quotes(a_str) == _norm_width_and_quotes(b_str):
                continue

            pos = _find_nth(cur, a_str, c_idx)
            if pos >= 0 and len(b_str) > len(a_str) + 4 and b_str.startswith(a_str):
                extra_tail = b_str[len(a_str):].strip()
                l_idx_r = cur[:pos].count("\n")
                if l_idx_r + 1 < len(line_items) and extra_tail:
                    nxt_t = line_items[l_idx_r + 1]["text"].strip()
                    if nxt_t and (extra_tail in nxt_t or nxt_t.startswith(extra_tail[:min(8, len(extra_tail))])):
                        errors.append(f"#{idx} replace: 다음 줄과 병합하는 수정은 불가 (원문 줄바꿈 구조 유지)")
                        continue
            if pos < 0:
                errors.append(f"#{idx} replace: 원문에서 {c_idx}번째 '{a_str[:24]}'를 찾지 못함")
                continue
            if len(b_str) > len(a_str) and b_str.endswith(a_str):
                added_prefix = b_str[:-len(a_str)]
                if added_prefix and pos >= len(added_prefix) and cur[pos - len(added_prefix):pos] == added_prefix:
                    continue
            if len(b_str) > len(a_str) and b_str.startswith(a_str):
                added_suffix = b_str[len(a_str):]
                end_p = pos + len(a_str)
                if added_suffix and cur[end_p:end_p + len(added_suffix)] == added_suffix:
                    continue
            cur = cur[:pos] + b_str + cur[pos + len(a_str):]
            line_idx = cur[:pos].count("\n")
            if 0 <= line_idx < len(line_items):
                line_items[line_idx]["text"] = cur.split("\n")[line_idx]
            else:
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
                a_id = _norm_line_id(a_str)
                if not re.fullmatch(r"id\d+", a_id or "", re.IGNORECASE):
                    errors.append(f"#{idx} plus(center): 기준 A는 반드시 줄 ID(예: id5)여야 함 (입력='{a_str[:24]}')")
                    continue
                if d_dir not in ("up", "down"):
                    errors.append(f"#{idx} plus(center): D는 반드시 'up'(이전) 또는 'down'(이후) 중 하나를 필수 지정해야 함 (입력='{d_dir}')")
                    continue
                ia = next((i for i, it in enumerate(line_items) if it["id"] == a_id), -1)
                if ia < 0:
                    errors.append(f"#{idx} plus(center): 줄 ID('{a_id}')를 찾지 못함")
                    continue
                if d_dir == "up":
                    if ia > 0 and b_c and "".join(line_items[ia - 1]["text"].split()) == b_c:
                        continue
                    line_items.insert(ia, {"id": None, "text": b_str})
                    cur = "\n".join(it["text"] for it in line_items)
                    applied_desc.append(("plus_center_up", a_id, b_str))
                else:
                    offset = last_down_insert_offset.get(a_id, 0)
                    ins_pos = min(len(line_items), ia + 1 + offset)
                    if ins_pos < len(line_items) and b_c and "".join(line_items[ins_pos]["text"].split()) == b_c:
                        continue
                    if ia + 1 < len(line_items) and b_c and "".join(line_items[ia + 1]["text"].split()) == b_c:
                        continue
                    line_items.insert(ins_pos, {"id": None, "text": b_str})
                    last_down_insert_offset[a_id] = offset + 1
                    cur = "\n".join(it["text"] for it in line_items)
                    applied_desc.append(("plus_center", a_id, b_str))
        elif func == "minus":
            a_id = _norm_line_id(a_str)
            if not re.fullmatch(r"id\d+", a_id or "", re.IGNORECASE):
                errors.append(f"#{idx} minus: 삭제할 줄 ID(예: id5)를 지정해야 함 (문장 내 일부 삭제는 replace 사용, 입력='{a_str[:24]}')")
                continue
            ia = next((i for i, it in enumerate(line_items) if it["id"] == a_id), -1)
            if ia < 0:
                errors.append(f"#{idx} minus: 줄 ID('{a_id}')를 찾지 못함")
                continue
            del_text = line_items[ia]["text"]
            del_c = "".join(del_text.split())
            if ia == 0 and del_c and prev_c and not prev_c.endswith(del_c) and sum(1 for it in line_items if "".join(it["text"].split()) == del_c) == 1:
                continue
            if ia == len(line_items) - 1 and del_c and next_c and not next_c.startswith(del_c) and sum(1 for it in line_items if "".join(it["text"].split()) == del_c) == 1:
                continue
            line_items.pop(ia)
            cur = "\n".join(it["text"] for it in line_items)
            applied_desc.append(("minus", a_id, del_text))
        elif func == "strong":
            if not a_str or "\n" in a_str or "\r" in a_str:
                errors.append(f"#{idx} strong: A(대상 문자열)가 비어 있거나 줄바꿈을 포함함")
                continue
            pos = _find_nth(cur, a_str, c_idx)
            if pos < 0:
                errors.append(f"#{idx} strong: 원문에서 {c_idx}번째 '{a_str[:24]}'를 찾지 못함")
                continue
            if pos >= 3 and cur[pos - 3:pos].lower() == "<b>" and cur[pos + len(a_str):pos + len(a_str) + 4].lower() == "</b>":
                continue
            cur = cur[:pos] + f"<b>{a_str}</b>" + cur[pos + len(a_str):]
            line_items = _sync_line_items(line_items, cur)
            applied_desc.append(("strong", a_str))
        elif func == "del_strong":
            if not a_str or "\n" in a_str or "\r" in a_str:
                errors.append(f"#{idx} del_strong: A(대상 문자열)가 비어 있거나 줄바꿈을 포함함")
                continue
            pat = re.compile(rf"<b>({re.escape(a_str)})</b>", re.IGNORECASE)
            matches = list(pat.finditer(cur))
            if len(matches) < c_idx:
                errors.append(f"#{idx} del_strong: 원문에서 {c_idx}번째 '<b>{a_str[:24]}</b>'를 찾지 못함")
                continue
            m = matches[c_idx - 1]
            cur = cur[:m.start()] + m.group(1) + cur[m.end():]
            line_items = _sync_line_items(line_items, cur)
            applied_desc.append(("del_strong", a_str))
        elif func == "ruby":
            if not a_str or not b_str or "\n" in a_str or "\r" in a_str or "\n" in b_str or "\r" in b_str:
                errors.append(f"#{idx} ruby: A(원본 글자)와 B(루비 글자)가 필요하며 줄바꿈을 포함할 수 없음")
                continue
            if "<" in a_str or ">" in a_str or "<" in b_str or ">" in b_str:
                errors.append(f"#{idx} ruby: A 또는 B에 태그 문자(<, >)를 포함할 수 없음")
                continue
            pos = _find_nth(cur, a_str, c_idx)
            if pos < 0:
                errors.append(f"#{idx} ruby: 원문에서 {c_idx}번째 '{a_str[:24]}'를 찾지 못함")
                continue
            if pos >= 3 and cur[pos - 3:pos].lower() == "<r>" and cur[pos + len(a_str):pos + len(a_str) + 3].lower() == "<p>":
                continue
            cur = cur[:pos] + f"<r>{a_str}<p>{b_str}</p></r>" + cur[pos + len(a_str):]
            line_items = _sync_line_items(line_items, cur)
            applied_desc.append(("ruby", a_str, b_str))
        elif func == "del_ruby":
            if not a_str or "\n" in a_str or "\r" in a_str:
                errors.append(f"#{idx} del_ruby: A(원본 글자)가 비어 있거나 줄바꿈을 포함함")
                continue
            pat = re.compile(rf"<r>({re.escape(a_str)})<p>[^<>]*</p></r>", re.IGNORECASE)
            matches = list(pat.finditer(cur))
            if len(matches) < c_idx:
                errors.append(f"#{idx} del_ruby: 원문에서 {c_idx}번째 '<r>{a_str[:24]}<p>...</p></r>'를 찾지 못함")
                continue
            m = matches[c_idx - 1]
            cur = cur[:m.start()] + m.group(1) + cur[m.end():]
            line_items = _sync_line_items(line_items, cur)
            applied_desc.append(("del_ruby", a_str))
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
            if ib != ia + 1:
                errors.append(f"#{idx} sum: 바로 다음 인접한 줄(1칸 차이)만 병합 가능 ('{a_id}', '{b_id}')")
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
            _, a_id, b_s = act
            b_p = b_s[:28] + ("…" if len(b_s) > 28 else "")
            clauses.append(f"'{b_p}'를 {_format_line_label(a_id)} 다음에 추가" + ("했습니다." if is_last else "하고"))
        elif kind == "plus_center_up":
            _, a_id, b_s = act
            b_p = b_s[:28] + ("…" if len(b_s) > 28 else "")
            clauses.append(f"'{b_p}'를 {_format_line_label(a_id)} 이전에 추가" + ("했습니다." if is_last else "하고"))
        elif kind == "minus":
            _, a_id, a_s = act
            a_p = a_s[:24] + ("…" if len(a_s) > 24 else "")
            clauses.append(f"{_format_line_label(a_id)}('{a_p}')을 삭제" + ("했습니다." if is_last else "하고"))
        elif kind == "strong":
            _, a_s = act
            a_p = a_s[:28] + ("…" if len(a_s) > 28 else "")
            clauses.append(f"'{a_p}'에 굵은 글자(strong)를 적용" + ("했습니다." if is_last else "하고"))
        elif kind == "del_strong":
            _, a_s = act
            a_p = a_s[:28] + ("…" if len(a_s) > 28 else "")
            clauses.append(f"'{a_p}'의 굵은 글자(strong)를 해제" + ("했습니다." if is_last else "하고"))
        elif kind == "ruby":
            _, a_s, b_s = act
            clauses.append(f"'{a_s}'에 루비('{b_s}')를 적용" + ("했습니다." if is_last else "하고"))
        elif kind == "del_ruby":
            _, a_s = act
            clauses.append(f"'{a_s}'의 루비를 삭제" + ("했습니다." if is_last else "하고"))
        elif kind == "sum":
            _, a_id, b_id = act
            clauses.append(f"{_format_line_label(a_id)}과 {_format_line_label(b_id)}을 하나로 병합" + ("했습니다." if is_last else "하고"))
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
        plus_inserted_by_page = {}
        prev_commands_by_page = {}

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

                if p_no in prev_commands_by_page:
                    page_item["previous_commands"] = list(prev_commands_by_page[p_no])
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
                    _, test_acts, cmd_errors = apply_review_commands(old_text, cmds, prev_txt, next_txt)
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
                    est_retry_b = max(1, (len(retry_pages) + batch_size - 1) // batch_size)
                    self.progress_stage.emit(f"5/5 검수 오류 재시도 {pass_no}/{max_passes} (0/{est_retry_b})")
                    self.progress.emit(0, est_retry_b)
                    self.log.emit(f"[검수 명령 오류 페이지 재시도] {len(retry_pages)}페이지 ({batch_size}장씩 묶음)")
                    failed_review_pages.clear()
                    def on_retry_progress(done: int, total_b: int):
                        self.progress_stage.emit(f"5/5 검수 오류 재시도 {pass_no}/{max_passes} ({done}/{total_b})")
                        self.progress.emit(done, total_b)
                        self._emit_token_usage(transcriber)
                    try:
                        transcriber.review_epub_content(
                            retry_pages,
                            content_checks,
                            cancelled_fn=lambda: self._cancelled,
                            max_concurrent=max(1, int(self.opts.gemini_max_concurrent)),
                            progress_cb=on_retry_progress,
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
                    return {}, {}
                verify_items = []
                id_seq = 1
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
                        tagged_cmds.append({**c, "id": cid})
                    if tagged_cmds:
                        verify_items.append({
                            "page_no": p_no,
                            "text": "\n".join(f"{k}: {v}" for k, v in self._paragraphs_to_line_dict(ent_v.get("paragraphs", [])).items()),
                            "commands": tagged_cmds,
                        })
                if not verify_items:
                    return prop_map, {}
                v_bs = max(1, min(10, batch_size))
                est_v_b = max(1, (len(verify_items) + v_bs - 1) // v_bs)
                self.progress_stage.emit(f"5/5 수정 명령 체크 {pass_no}/{max_passes} (0/{est_v_b})")
                self.progress.emit(0, est_v_b)
                self.log.emit(f"수정 명령 체크 시작: {len(verify_items)}페이지")
                def on_verify_progress(done: int, total_b: int):
                    self.progress_stage.emit(f"5/5 수정 명령 체크 {pass_no}/{max_passes} ({done}/{total_b})")
                    self.progress.emit(done, total_b)
                    self._emit_token_usage(transcriber)
                try:
                    rejected_reasons = transcriber.verify_review_commands(
                        verify_items,
                        cancelled_fn=lambda: self._cancelled,
                        max_concurrent=max(1, int(self.opts.gemini_max_concurrent)),
                        progress_cb=on_verify_progress,
                        log_cb=self._log_and_track,
                        original_loader=original_loader,
                        batch_size=v_bs,
                    )
                    self._emit_token_usage(transcriber)
                except InterruptedError:
                    raise
                except Exception as exc:
                    self.log.emit(f"[수정 명령 체크 오류 · 통과 처리] {exc}")
                    rejected_reasons = {}

                approved_map = {}
                feedback_by_page = {}
                for item in verify_items:
                    p_no = item["page_no"]
                    kept = []
                    rej_list = []
                    for tc in item["commands"]:
                        clean_cmd = {k: v for k, v in tc.items() if k != "id"}
                        if tc["id"] in rejected_reasons:
                            rej_list.append({"command": clean_cmd, "reason": rejected_reasons[tc["id"]] or "이미지 불일치"})
                        else:
                            kept.append(clean_cmd)
                    if kept:
                        approved_map[p_no] = kept
                    if rej_list:
                        feedback_by_page[p_no] = {
                            "approved": kept,
                            "rejected": rej_list,
                            "note": "이전 수정 중 맞은 것과 틀린 것(이유 포함)입니다. 참고하되 맹신하지 말고 반드시 원본 이미지와 직접 대조해 다시 작성하세요.",
                        }
                if feedback_by_page:
                    self.log.emit(f"[수정 명령 체크] {len(rejected_reasons)}개 오류 검출 재시도 대상: {sorted(feedback_by_page.keys())}")
                else:
                    self.log.emit("[수정 명령 체크] 제외된 명령 없음 (none)")
                return approved_map, feedback_by_page

            approved_map, feedback_by_page = _verify_and_filter_proposals(proposed_by_page)

            if feedback_by_page and not self._cancelled:
                rej_retry_pages = [
                    {**rp, "verification_feedback": feedback_by_page[int(rp["page_no"])]}
                    for rp in review_pages
                    if int(rp["page_no"]) in feedback_by_page
                ]
                if rej_retry_pages:
                    est_rej_b = max(1, (len(rej_retry_pages) + batch_size - 1) // batch_size)
                    self.progress_stage.emit(f"5/5 체크 오류 재시도 {pass_no}/{max_passes} (0/{est_rej_b})")
                    self.progress.emit(0, est_rej_b)
                    self.log.emit(f"[체크 재시도] {len(rej_retry_pages)}페이지")
                    retry_proposed = {}
                    def _collect_rej_retry(batch_data: dict):
                        for corr in batch_data.get("corrections", []) or []:
                            if isinstance(corr, dict):
                                p_no = int(corr.get("page_no", 0) or 0)
                                cmds = corr.get("commands")
                                if p_no > 0 and isinstance(cmds, list) and cmds:
                                    retry_proposed[p_no] = cmds
                    def on_rej_progress(done: int, total_b: int):
                        self.progress_stage.emit(f"5/5 체크 오류 재시도 {pass_no}/{max_passes} ({done}/{total_b})")
                        self.progress.emit(done, total_b)
                        self._emit_token_usage(transcriber)
                    try:
                        transcriber.review_epub_content(
                            rej_retry_pages,
                            content_checks,
                            cancelled_fn=lambda: self._cancelled,
                            max_concurrent=max(1, int(self.opts.gemini_max_concurrent)),
                            progress_cb=on_rej_progress,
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
                        self.log.emit(f"[체크 재시도 오류 · 넘어감] {exc}")

            if approved_map and not self._cancelled:
                approved_map, cancelled_mv = self._vote_minus_deletions_after_review(
                    transcriber, approved_map, by_page, original_loader
                )
                if cancelled_mv:
                    return ordered, chapters, True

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
                entry["paragraphs"] = new_paras
                entry["ocr_error"] = ""
                old_line_map = self._paragraphs_to_line_dict(old_paras)
                for act in cmd_descs:
                    if act[0] == "plus_up":
                        first_anchor = next(iter(old_line_map.values()), "")
                        plus_inserted_by_page.setdefault(page_no, []).append({
                            "inserted": act[1], "anchor": first_anchor, "current": "front"
                        })
                    elif act[0] == "plus_down":
                        last_anchor = list(old_line_map.values())[-1] if old_line_map else ""
                        plus_inserted_by_page.setdefault(page_no, []).append({
                            "inserted": act[1], "anchor": last_anchor, "current": "back"
                        })
                    elif act[0] == "plus_center_up":
                        plus_inserted_by_page.setdefault(page_no, []).append({
                            "inserted": act[2], "anchor": old_line_map.get(act[1], ""), "current": "front"
                        })
                    elif act[0] == "plus_center":
                        plus_inserted_by_page.setdefault(page_no, []).append({
                            "inserted": act[2], "anchor": old_line_map.get(act[1], ""), "current": "back"
                        })

                changed += 1
                reason = format_commands_ko(cmd_descs)
                prev_commands_by_page.setdefault(page_no, []).append(f"{pass_no}회차: {reason}" if reason else f"{pass_no}회차 수정")
                page_select[page_no] = f"수정 반영 ({reason})" if reason else "수정 반영"
                msg_ok = f"[Gemini 수정 반영] p{page_no}" + (f": {reason}" if reason else "")
                self.log.emit(msg_ok)
                self.page_commands.emit(page_no, list(cmd_descs))
                self.page_status.emit(page_no, "성공", msg_ok, self._paragraphs_to_editable_text(new_paras))



            if not changed:
                self.log.emit("Gemini 최종 내용 검수: 적용할 수정 사항이 없습니다.")
                ordered, chapters, cancelled_rq = self._process_queued_retries(
                    transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design, checks, content_checks, printed_toc=printed_toc
                )
                if cancelled_rq:
                    return ordered, chapters, True
                break
            ordered = deduplicate_entries(sorted(ordered, key=lambda entry: int(entry.get("page_no", 0))))
            save_ocr_backup(backup_dir, ordered)
            _, chapters = export_light_novel(DIR_OUT, epub_path.stem, ordered, epub_path, self.opts.save_txt_folder, True, design)
            self.chapters_updated.emit([c.title for c in chapters if c.title])
            self.log.emit(f"최종 검수 수정 적용 완료: {changed}페이지 수정 · EPUB 재생성")
            if plus_inserted_by_page and not self._cancelled:
                ordered, chapters, cancelled_pv = self._verify_plus_positions_after_review(
                    transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design, plus_inserted_by_page
                )
                plus_inserted_by_page.clear()
                if cancelled_pv:
                    return ordered, chapters, True


            if self._cancelled:
                return ordered, chapters, True
            ordered, chapters, cancelled_rq = self._process_queued_retries(
                transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design, checks, content_checks, printed_toc=printed_toc
            )
            if cancelled_rq:
                return ordered, chapters, True
        return ordered, chapters, False


    def _process_queued_retries(self, transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design, checks, content_checks, printed_toc=None):
        retry_nos = self._pop_queued_retry_pages() if hasattr(self, "_pop_queued_retry_pages") else []
        if not retry_nos or self._cancelled:
            return ordered, chapters, False
        retry_set = set(retry_nos)
        by_page = {int(entry.get("page_no", 0)): entry for entry in ordered}
        self.log.emit(f"[재시도 대기열 실행] 대상 페이지: {sorted(retry_set)}")
        any_changed = False
        ocr_updated_pages = set()

        ocr_retry_targets = []
        for p_no in sorted(retry_set):
            entry = by_page.get(p_no)
            if not entry or entry.get("type") != "text":
                continue
            img = original_loader(p_no) if original_loader else None
            if img is not None:
                ocr_retry_targets.append((p_no, img))

        if ocr_retry_targets and not self._cancelled:
            self.progress_stage.emit(f"5/5 재시도 OCR (0/{len(ocr_retry_targets)})")
            self.progress.emit(0, len(ocr_retry_targets))
            rq_ocr_done = 0
            def _on_rq_ocr_batch(batch_res):
                nonlocal any_changed, rq_ocr_done
                for p_no_r, res_r in batch_res.items():
                    ent_r = by_page.get(p_no_r)
                    if ent_r is None:
                        continue
                    ent_r["paragraphs"] = res_r.paragraphs
                    ent_r["ocr_error"] = ""
                    any_changed = True
                    ocr_updated_pages.add(p_no_r)
                    rq_ocr_done += 1
                    char_cnt = sum(len(pr.plain_text) for pr in res_r.paragraphs)
                    msg_r = f"재시도 OCR 반영 ({char_cnt}자)"
                    self.log.emit(f"[재시도 OCR 반영] p{p_no_r}: {char_cnt}자")
                    self.page_status.emit(p_no_r, "성공", msg_r, self._paragraphs_to_editable_text(res_r.paragraphs))
                    self.progress_stage.emit(f"5/5 재시도 OCR ({rq_ocr_done}/{len(ocr_retry_targets)})")
                    self.progress.emit(min(len(ocr_retry_targets), rq_ocr_done), len(ocr_retry_targets))
                self._emit_token_usage(transcriber)
            try:
                _, rq_ocr_failed = transcriber.transcribe_pages_parallel(
                    ocr_retry_targets,
                    batch_size=1,
                    max_concurrent=max(1, int(self.opts.gemini_max_concurrent)),
                    on_batch_done=_on_rq_ocr_batch,
                    log_cb=self._log_and_track,
                    cancelled_fn=lambda: self._cancelled,
                    skip_on_empty=False,
                )
                for p_no_f, err_f in rq_ocr_failed.items():
                    self.log.emit(f"[재시도 OCR 실패] p{p_no_f}: {err_f}")
                    self.page_status.emit(p_no_f, "실패", f"재시도 OCR 실패: {err_f}", "")
            except InterruptedError:
                return ordered, chapters, True
            except Exception as exc:
                self.log.emit(f"[재시도 OCR 오류] {exc}")

        if self._cancelled:
            return ordered, chapters, True

        if self.opts.gemini_final_review and content_checks:
            retry_review_pages = []
            for p_no in sorted(retry_set):
                entry = by_page.get(p_no)
                if not entry or entry.get("type") != "text":
                    continue
                paras = entry.get("paragraphs", [])
                text = self._paragraphs_to_editable_text(paras)
                if not text.strip():
                    continue
                has_long_line = any(len(line.strip()) >= 110 for line in text.splitlines())
                retry_review_pages.append({
                    "page_no": p_no,
                    "type": "text",
                    "needs_paragraph_split": has_long_line,
                    "lines": self._paragraphs_to_line_dict(paras),
                    "text": text,
                })

            if retry_review_pages:
                batch_size = max(1, int(getattr(self.opts, "gemini_review_batch_size", 15)))
                est_b = max(1, (len(retry_review_pages) + batch_size - 1) // batch_size)
                self.progress_stage.emit(f"5/5 재시도 검수 1회 (0/{est_b})")
                self.progress.emit(0, est_b)
                proposed = {}

                def _on_rq_prog(done: int, total_b: int):
                    self.progress_stage.emit(f"5/5 재시도 검수 1회 ({done}/{total_b})")
                    self.progress.emit(done, total_b)
                    self._emit_token_usage(transcriber)

                def _collect_rq(batch_data: dict):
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
                        _, test_acts, cmd_errors = apply_review_commands(old_text, cmds, prev_txt, next_txt)
                        if test_acts and not cmd_errors:
                            proposed[p_no] = cmds

                try:
                    transcriber.review_epub_content(
                        retry_review_pages,
                        content_checks,
                        cancelled_fn=lambda: self._cancelled,
                        max_concurrent=max(1, int(self.opts.gemini_max_concurrent)),
                        progress_cb=_on_rq_prog,
                        log_cb=self._log_and_track,
                        original_loader=original_loader,
                        batch_size=batch_size,
                        on_batch_done=_collect_rq,
                        printed_toc=printed_toc,
                    )
                    self._emit_token_usage(transcriber)
                except InterruptedError:
                    return ordered, chapters, True
                except Exception as exc:
                    self.log.emit(f"[재시도 검수 오류] {exc}")

                if self._cancelled:
                    return ordered, chapters, True

                plus_ins = {}
                updated_pages = set()
                for page_no in sorted(proposed):
                    cmds = proposed[page_no]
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
                        new_text = guarded
                    if not new_text or new_text == old_text.strip():
                        continue
                    if not is_safe_content_correction(old_text, new_text):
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
                        if act != "apply":
                            continue
                        edited = str(decision.get("edited_text", "")).strip()
                        if edited:
                            new_text = edited

                    prev_heading_map = {
                        _plain_key(p.plain_text): (p.is_heading, p.heading_level, p.block_type, p.is_toc_candidate, p.is_bic_candidate, p.is_toc_entry)
                        for p in old_paras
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
                    entry["paragraphs"] = new_paras
                    entry["ocr_error"] = ""
                    old_line_map = self._paragraphs_to_line_dict(old_paras)
                    for act in cmd_descs:
                        if act[0] == "plus_up":
                            plus_ins.setdefault(page_no, []).append({"inserted": act[1], "anchor": next(iter(old_line_map.values()), ""), "current": "front"})
                        elif act[0] == "plus_down":
                            plus_ins.setdefault(page_no, []).append({"inserted": act[1], "anchor": list(old_line_map.values())[-1] if old_line_map else "", "current": "back"})
                        elif act[0] == "plus_center_up":
                            plus_ins.setdefault(page_no, []).append({"inserted": act[2], "anchor": old_line_map.get(act[1], ""), "current": "front"})
                        elif act[0] == "plus_center":
                            plus_ins.setdefault(page_no, []).append({"inserted": act[2], "anchor": old_line_map.get(act[1], ""), "current": "back"})

                    any_changed = True
                    updated_pages.add(page_no)
                    reason = format_commands_ko(cmd_descs)
                    msg_ok = f"[재시도 검수 반영] p{page_no}" + (f": {reason}" if reason else "")
                    self.log.emit(msg_ok)
                    self.page_commands.emit(page_no, list(cmd_descs))
                    self.page_status.emit(page_no, "성공", msg_ok, self._paragraphs_to_editable_text(new_paras))

                for p_no in sorted(retry_set - updated_pages - ocr_updated_pages):
                    ent_u = by_page.get(p_no)
                    if ent_u is not None and ent_u.get("type") == "text":
                        self.page_status.emit(p_no, "성공", "재시도 검수 완료 (변경 없음)", self._paragraphs_to_editable_text(ent_u.get("paragraphs", [])))

                if any_changed and plus_ins and not self._cancelled:
                    ordered = deduplicate_entries(sorted(ordered, key=lambda entry: int(entry.get("page_no", 0))))
                    save_ocr_backup(backup_dir, ordered)
                    _, chapters = export_light_novel(DIR_OUT, epub_path.stem, ordered, epub_path, self.opts.save_txt_folder, self.opts.make_epub, design)
                    self.chapters_updated.emit([c.title for c in chapters if c.title])
                    ordered, chapters, cancelled_pv = self._verify_plus_positions_after_review(
                        transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design, plus_ins
                    )
                    if cancelled_pv:
                        return ordered, chapters, True

        if any_changed:
            ordered = deduplicate_entries(sorted(ordered, key=lambda entry: int(entry.get("page_no", 0))))
            save_ocr_backup(backup_dir, ordered)
            _, chapters = export_light_novel(DIR_OUT, epub_path.stem, ordered, epub_path, self.opts.save_txt_folder, self.opts.make_epub, design)
            self.chapters_updated.emit([c.title for c in chapters if c.title])
            self.log.emit("[재시도 대기열 반영 완료] 백업 및 EPUB 재생성 완료")

        if (self.opts.gemini_review_toc or self.opts.gemini_review_headings) and not self._cancelled:
            ordered, chapters = self._reconcile_toc_headings(transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design)
            ordered, chapters = self._cleanup_duplicate_or_inverted_chapters(transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design)
            if self._cancelled:
                return ordered, chapters, True

        return ordered, chapters, False

    def _vote_minus_deletions_after_review(self, transcriber, approved_map: dict, by_page: dict, original_loader):
        minus_items = []
        meta_by_id = {}
        cmd_key_by_pos = {}
        seq = 1
        for p_no in sorted(approved_map):
            ent = by_page.get(p_no)
            if not ent or ent.get("type") != "text":
                continue
            line_map = self._paragraphs_to_line_dict(ent.get("paragraphs", []))
            targets = []
            for c_idx, cmd in enumerate(approved_map[p_no]):
                if not isinstance(cmd, dict):
                    continue
                func = str(cmd.get("func") or cmd.get("op") or "").strip().lower()
                if func != "minus":
                    continue
                lid = _norm_line_id(cmd.get("A", ""))
                if lid not in line_map:
                    continue
                cid = f"m_p{p_no}_{seq}"
                seq += 1
                t_txt = line_map[lid]
                targets.append({"id": cid, "line_id": lid, "target_text": t_txt})
                meta_by_id[cid] = {"page_no": p_no, "cmd_idx": c_idx, "line_id": lid, "target_text": t_txt}
                cmd_key_by_pos[(p_no, c_idx)] = cid
            if targets:
                minus_items.append({"page_no": p_no, "lines": line_map, "targets": targets})

        if not minus_items:
            return approved_map, False

        temps = [0.2, 0.2, 0.2]
        total_votes = len(temps)
        self.progress_stage.emit(f"5/5 minus 삭제 3표 만장일치 투표 (0/{total_votes})")
        self.progress.emit(0, total_votes)
        self.log.emit(f"minus 삭제 3표 만장일치 투표 시작 ({total_votes}회 · 1페이지씩): {len(minus_items)}페이지 ({len(meta_by_id)}건)")

        from concurrent.futures import ThreadPoolExecutor, as_completed

        vote_runs = []
        try:
            with ThreadPoolExecutor(max_workers=total_votes) as ex_mv:
                futs = {
                    ex_mv.submit(
                        transcriber.verify_minus_deletions,
                        minus_items,
                        cancelled_fn=lambda: self._cancelled,
                        max_concurrent=max(1, int(self.opts.gemini_max_concurrent)),
                        log_cb=self._log_and_track,
                        original_loader=original_loader,
                        batch_size=1,
                        temperature=t_val,
                        label_prefix=f"minus 삭제 투표({r_idx + 1}/{total_votes})",
                    ): r_idx
                    for r_idx, t_val in enumerate(temps)
                }
                done_mv = 0
                for fut in as_completed(futs):
                    if self._cancelled:
                        break
                    r_map = fut.result()
                    if isinstance(r_map, dict):
                        vote_runs.append(r_map)
                    done_mv += 1
                    self.progress_stage.emit(f"5/5 minus 삭제 3표 만장일치 투표 ({done_mv}/{total_votes})")
                    self.progress.emit(done_mv, total_votes)
                    self._emit_token_usage(transcriber)
        except InterruptedError:
            return approved_map, True
        except Exception as exc:
            self.log.emit(f"[minus 삭제 투표 실패 · 삭제 전부 취소] {exc}")
            vote_runs = []

        if self._cancelled:
            return approved_map, True

        approved_cids = set()
        for cid, meta in meta_by_id.items():
            votes = [r[cid] for r in vote_runs if isinstance(r, dict) and cid in r]
            del_cnt = sum(1 for v in votes if v.get("decision") == "delete")
            txt_p = meta["target_text"][:28] + ("…" if len(meta["target_text"]) > 28 else "")
            if len(votes) == total_votes and del_cnt == total_votes:
                approved_cids.add(cid)
                reason_s = next((v.get("reason", "") for v in votes if v.get("reason")), "")
                self.log.emit(
                    f"[minus 삭제 확정 ({del_cnt}/{total_votes} 만장일치)] p{meta['page_no']}: {_format_line_label(meta['line_id'])}('{txt_p}') 삭제 승인"
                    + (f" ({reason_s})" if reason_s else "")
                )
            else:
                cancel_reason = next((v.get("reason", "") for v in votes if v.get("decision") != "delete" and v.get("reason")), "")
                if not cancel_reason:
                    cancel_reason = next((v.get("reason", "") for v in votes if v.get("reason")), "")
                self.log.emit(
                    f"[minus 삭제 취소 ({del_cnt}/{len(votes)}표 · 만장일치 미달)] p{meta['page_no']}: {_format_line_label(meta['line_id'])}('{txt_p}') 삭제 취소"
                    + (f" ({cancel_reason})" if cancel_reason else "")
                )

        filtered_map = {}
        for p_no, cmds in approved_map.items():
            kept_cmds = []
            for c_idx, cmd in enumerate(cmds):
                cid = cmd_key_by_pos.get((p_no, c_idx))
                if cid is not None and cid not in approved_cids:
                    continue
                kept_cmds.append(cmd)
            if kept_cmds:
                filtered_map[p_no] = kept_cmds
        return filtered_map, False

    def _verify_plus_positions_after_review(self, transcriber, ordered, chapters, epub_path, original_loader, backup_dir, design, plus_inserted_by_page):
        by_page = {int(entry.get("page_no", 0)): entry for entry in ordered if entry.get("type") == "text"}
        plus_items = []
        meta_by_id = {}
        for p_no in sorted(plus_inserted_by_page):
            ent = by_page.get(p_no)
            if not ent:
                continue
            paras = [pr for pr in ent.get("paragraphs", []) if pr.plain_text.strip() or pr.is_scene_break]
            if len(paras) < 2:
                continue
            cands = []
            for seq_i, ev in enumerate(plus_inserted_by_page[p_no], start=1):
                ins_key = strip_for_diff(ev.get("inserted", ""))
                if not ins_key:
                    continue
                ins_idx = next((i for i, pr in enumerate(paras) if strip_for_diff(pr.plain_text) == ins_key), -1)
                if ins_idx < 0:
                    continue
                ins_plain = paras[ins_idx].plain_text.strip()
                base_list = [pr.plain_text.strip() for i, pr in enumerate(paras) if i != ins_idx]
                if not base_list:
                    continue
                cid = f"p{p_no}_{seq_i}"
                lines_dict = {str(i + 1): ln for i, ln in enumerate(base_list)}
                cand_obj = {
                    "id": cid,
                    "inserted": ins_plain,
                    "lines": lines_dict,
                }
                cands.append(cand_obj)
                meta_by_id[cid] = {
                    "page_no": p_no,
                    "ins_key": ins_key,
                    "cur_gap": ins_idx,
                    "line_count": len(base_list),
                }
            if cands:
                plus_items.append({"page_no": p_no, "candidates": cands})
        if not plus_items:
            return ordered, chapters, False

        pv_bs = 1
        temps = [0.2, 0.2, 0.2, 0.2, 0.2]
        total_votes = len(temps)
        self.progress_stage.emit(f"5/5 plus 삽입 위치 확인 (0/{total_votes})")
        self.progress.emit(0, total_votes)
        self.log.emit(f"plus 삽입 위치 재확인 시작 ({total_votes}회 다수결 · 온도 1.0 · 1페이지씩): {len(plus_items)}페이지 ({len(meta_by_id)}건)")

        from collections import Counter
        from concurrent.futures import ThreadPoolExecutor, as_completed

        vote_runs = []
        try:
            with ThreadPoolExecutor(max_workers=total_votes) as ex_pv:
                futs = {
                    ex_pv.submit(
                        transcriber.verify_plus_positions,
                        plus_items,
                        cancelled_fn=lambda: self._cancelled,
                        max_concurrent=max(1, int(self.opts.gemini_max_concurrent)),
                        log_cb=self._log_and_track,
                        original_loader=original_loader,
                        batch_size=pv_bs,
                        temperature=t_val,
                        label_prefix=f"plus 위치 재확인({r_idx + 1}/{total_votes})",
                    ): r_idx
                    for r_idx, t_val in enumerate(temps)
                }
                done_pv = 0
                for fut in as_completed(futs):
                    if self._cancelled:
                        break
                    r_map = fut.result()
                    if isinstance(r_map, dict):
                        vote_runs.append(r_map)
                    done_pv += 1
                    self.progress_stage.emit(f"5/5 plus 삽입 위치 확인 ({done_pv}/{total_votes})")
                    self.progress.emit(done_pv, total_votes)
                    self._emit_token_usage(transcriber)
        except InterruptedError:
            return ordered, chapters, True
        except Exception as exc:
            self.log.emit(f"[plus 위치 재확인 실패 · 넘어감] {exc}")
            return ordered, chapters, False

        def _extract_gap_votes(runs, cid, line_cnt):
            g_votes = []
            for r in runs:
                if cid not in r:
                    continue
                a_ln = max(1, min(line_cnt, int(r[cid]["anchor_line"])))
                pos = r[cid]["position"]
                t_gap = (a_ln - 1) if pos == "before" else a_ln
                g_votes.append((t_gap, a_ln, pos, r[cid].get("reason", "")))
            return g_votes

        choices_by_id = {}
        non_unanimous_cids = []
        cand_by_cid = {c["id"]: (item["page_no"], c) for item in plus_items for c in item["candidates"]}

        for cid, meta in meta_by_id.items():
            line_cnt = meta["line_count"]
            gap_votes = _extract_gap_votes(vote_runs, cid, line_cnt)
            if not gap_votes:
                continue
            counts = Counter(g for g, _, _, _ in gap_votes)
            if len(counts) == 1 and len(gap_votes) >= total_votes:
                winner_gap = next(iter(counts.keys()))
                win_entry = next((it for it in gap_votes if it[3]), gap_votes[0])
                _, win_aln, win_pos, win_reason = win_entry
                choices_by_id[cid] = {
                    "target_gap": winner_gap,
                    "anchor_line": win_aln,
                    "position": win_pos,
                    "reason": f"{len(gap_votes)}/{len(gap_votes)} 만장일치" + (f" · {win_reason}" if win_reason else ""),
                }
            else:
                non_unanimous_cids.append(cid)

        if non_unanimous_cids and not self._cancelled:
            focused_by_page = {}
            for cid in non_unanimous_cids:
                if cid in cand_by_cid:
                    p_no_f, cand_f = cand_by_cid[cid]
                    focused_by_page.setdefault(p_no_f, []).append(cand_f)
            focused_items = [{"page_no": p_no_f, "candidates": cands_f} for p_no_f, cands_f in sorted(focused_by_page.items())]
            focus_votes = 3
            self.progress_stage.emit(f"5/5 plus 불일치 집중 재투표 (0/{focus_votes})")
            self.progress.emit(0, focus_votes)
            self.log.emit(f"plus 만장일치 미달 {len(non_unanimous_cids)}건 집중 재투표 시작 ({focus_votes}회)")
            focused_runs = []
            try:
                with ThreadPoolExecutor(max_workers=focus_votes) as ex_f:
                    f_futs = {
                        ex_f.submit(
                            transcriber.verify_plus_positions,
                            focused_items,
                            cancelled_fn=lambda: self._cancelled,
                            max_concurrent=max(1, int(self.opts.gemini_max_concurrent)),
                            log_cb=self._log_and_track,
                            original_loader=original_loader,
                            batch_size=1,
                            temperature=0.2,
                            label_prefix=f"plus 집중 재투표({r_idx + 1}/{focus_votes})",
                        ): r_idx
                        for r_idx in range(focus_votes)
                    }
                    done_f = 0
                    for fut in as_completed(f_futs):
                        if self._cancelled:
                            break
                        r_map = fut.result()
                        if isinstance(r_map, dict):
                            focused_runs.append(r_map)
                        done_f += 1
                        self.progress_stage.emit(f"5/5 plus 불일치 집중 재투표 ({done_f}/{focus_votes})")
                        self.progress.emit(done_f, focus_votes)
                        self._emit_token_usage(transcriber)
            except InterruptedError:
                return ordered, chapters, True
            except Exception as exc:
                self.log.emit(f"[plus 집중 재투표 실패 · 기존 투표 기준 유지] {exc}")

            for cid in non_unanimous_cids:
                meta = meta_by_id[cid]
                line_cnt = meta["line_count"]
                cur_gap = meta["cur_gap"]
                use_votes = _extract_gap_votes(focused_runs, cid, line_cnt) if focused_runs else _extract_gap_votes(vote_runs, cid, line_cnt)
                if not use_votes:
                    continue
                counts = Counter(g for g, _, _, _ in use_votes)
                max_cnt = max(counts.values())
                tops = [g for g, cnt in counts.items() if cnt == max_cnt]
                winner_gap = cur_gap if (len(tops) > 1 and cur_gap in tops) else tops[0]
                win_entry = next((it for it in use_votes if it[0] == winner_gap and it[3]), None)
                if win_entry is None:
                    win_entry = next((it for it in use_votes if it[0] == winner_gap), use_votes[0])
                _, win_aln, win_pos, win_reason = win_entry
                prefix = "집중 재투표 " if focused_runs else ""
                choices_by_id[cid] = {
                    "target_gap": winner_gap,
                    "anchor_line": win_aln,
                    "position": win_pos,
                    "reason": f"{prefix}{max_cnt}/{len(use_votes)}표" + (f" · {win_reason}" if win_reason else ""),
                }

        moved_pages = 0
        pages_to_update = {}
        for cid, ch in choices_by_id.items():
            meta = meta_by_id.get(cid)
            if not meta:
                continue
            if ch["target_gap"] == meta["cur_gap"]:
                self.log.emit(f"[plus 위치 확인] p{meta['page_no']}: {ch['anchor_line']}번 줄 {'앞(before)' if ch['position']=='before' else '뒤(after)'} 확정 ({ch['reason']})")
                continue
            pages_to_update.setdefault(meta["page_no"], []).append((meta, ch))

        if not pages_to_update:
            self.log.emit("plus 삽입 위치 재확인 완료: 모든 삽입 위치 확정")
            return ordered, chapters, False

        for p_no in sorted(pages_to_update):
            ent = by_page.get(p_no)
            if not ent:
                continue
            paras = [pr for pr in ent.get("paragraphs", []) if pr.plain_text.strip() or pr.is_scene_break]
            changed_p = False
            msgs_p = []
            for meta, ch in pages_to_update[p_no]:
                ins_idx = next((i for i, pr in enumerate(paras) if strip_for_diff(pr.plain_text) == meta["ins_key"]), -1)
                if ins_idx < 0:
                    continue
                reason = ch.get("reason", "")
                moving = paras.pop(ins_idx)
                target_idx = max(0, min(len(paras), ch["target_gap"]))
                paras.insert(target_idx, moving)
                changed_p = True
                pos_ko = f"{ch['anchor_line']}번 줄 {'앞(before)' if ch['position']=='before' else '뒤(after)'}"
                msg_m = f"[plus 위치 재확인 수정] p{p_no}: '{moving.plain_text.strip()[:22]}' 위치를 {pos_ko}로 이동" + (f" ({reason})" if reason else "")
                msgs_p.append(msg_m)
                self.log.emit(msg_m)
            if changed_p:
                for idx_u, p_u in enumerate(paras):
                    p_u.reading_order = idx_u
                ent["paragraphs"] = paras
                moved_pages += 1
                self.page_status.emit(p_no, "성공", "\n".join(msgs_p), self._paragraphs_to_editable_text(paras))

        if moved_pages > 0:
            ordered = deduplicate_entries(sorted(ordered, key=lambda entry: int(entry.get("page_no", 0))))
            save_ocr_backup(backup_dir, ordered)
            _, chapters = export_light_novel(DIR_OUT, epub_path.stem, ordered, epub_path, self.opts.save_txt_folder, True, design)
            self.chapters_updated.emit([c.title for c in chapters if c.title])
            self.log.emit(f"plus 삽입 위치 수정 반영 완료: {moved_pages}페이지 수정 · EPUB 재생성")
        return ordered, chapters, False

