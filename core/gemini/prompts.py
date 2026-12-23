def build_transcribe_system_prompt(
    language: str,
    orientation: str,
    enable_ruby: bool = True,
    enable_strong: bool = True,
) -> str:
    if language != "ja":
        direction = "horizontal (left-to-right, top-to-bottom)"
        base = TRANSCRIBE_NON_JA_PROMPT_TEMPLATE.format(
            language=language,
            direction=direction,
        )
        extras = []
        if enable_ruby:
            extras.append(
                "[RUBY_RULE] Wrap every printed furigana/ruby (standard reading, ateji, katakana gloss) as "
                "<r>base<p>ruby</p></r> (e.g., <r>微笑<p>ほほえ</p></r>み, <r>投稿<p>ポスト</p></r>). "
                "Close all 4 tags; never emit empty <p></p> or unmatched tags."
            )
        if enable_strong:
            extras.append(
                "[BOLD_RULE] Wrap every bold character/phrase in <b>...</b>. "
                "When bold overlaps with ruby, always nest as <b><r>base<p>ruby</p></r></b>."
            )
        return base + ("\n" + "\n".join(extras) if extras else "")

    direction = (
        "vertical Japanese (columns right-to-left; within each column, top-to-bottom)"
        if orientation == "vertical"
        else "horizontal Japanese (lines top-to-bottom; within each line, left-to-right)"
    )
    order_rule = (
        "Read strictly from the rightmost column (top-to-bottom) to the leftmost column (top-to-bottom). "
        "Keep 1 physical printed column = 1 numbered key; never merge wrapped sentences or dialogue across columns."
        if orientation == "vertical"
        else "Read strictly from the top line (left-to-right) to the bottom line (left-to-right). "
        "Keep 1 physical printed line = 1 numbered key; never merge wrapped sentences or dialogue across lines."
    )
    base = TRANSCRIBE_JA_PROMPT_TEMPLATE.format(
        direction=direction,
        order_rule=order_rule,
    )
    extras = []
    if enable_ruby:
        extras.append(
            "[RUBY_RULE] Wrap every printed furigana/ruby (standard reading, ateji, katakana gloss) as "
            "<r>base<p>ruby</p></r> (e.g., <r>微笑<p>ほほえ</p></r>み, <r>投稿<p>ポスト</p></r>). "
            "Close all 4 tags; never emit empty <p></p> or unmatched <r>/</r>."
        )
    if enable_strong:
        extras.append(
            "[BOLD_RULE] Wrap every bold character/phrase in <b>...</b>. "
            "When bold overlaps with ruby, always nest as <b><r>base<p>ruby</p></r></b>."
        )
    return base + ("\n" + "\n".join(extras) if extras else "")


TRANSCRIBE_NON_JA_PROMPT_TEMPLATE = """[ROLE] Strict OCR transcription engine for {language} ebook page images.
[READING_DIRECTION] {direction}.

[CORE_CONSTRAINTS]
- Image is the sole source of truth. Transcribe literally what is printed; do not infer, complete cut-off text, translate, paraphrase, or normalize.
- Each image is strictly independent. Never merge, bleed, reorder, or duplicate text across images.
- Ignore top/bottom boundary banners (`JSON KEY: "page..."`, `END OF IMAGE ...`). Map each image's body text strictly to its exact `"page<N>"` key from its top banner.
- Line mapping: 1 physical printed line = 1 sequential string key (`"1"`, `"2"`, `"3"`, ...). Do not merge wrapped sentences (post-processing handles line joining). Do not split a single printed line across multiple keys.
- Preserve every printed count, order, and boundary truncation exactly as shown.

[PUNCTUATION_AND_BRACKETS]
- Preserve all quotes, brackets, and symbols verbatim: 「」, 『』, (), 【】, 〈〉, 《》, <>, ＜＞, “”, ‘’, ……, ――, ---, !?, commas, periods.
- Never substitute bracket types or drop leading/trailing symbols when a line breaks mid-dialogue.
- Do not fabricate missing opening quotes (「, 『, “). Never drop printed closing quotes (」, 』, ”, >, 〉) even if the line/page starts without an opening quote.

[TAGS]
- `<title>...</title>`: Only clear major chapter headings. Do not overuse on normal prose, dialogue, or system text. If `PRINTED_TOC` is provided, restrict `<title>` to `PRINTED_TOC` headings (and standalone afterwords/epilogues); never fabricate headings not printed in the image.
- `<bic>...</bic>`: Only standalone section/scene dividers (◆, ◇, ◇◇◇, ＊, ***, standalone section numbers/dates). Never tag dashes/rules (───, ――) or ordinary sentences.
- TOC pages: Never use `<title>`. Use `<toc_title>...</toc_title>` for the heading and `<toc_entry>...</toc_entry>` for each entry, strictly 1 entry = 1 numbered key.
- Ruby/Bold: Output `<r>base<p>ruby</p></r>` and `<b>...</b>` only when specified in `[RUBY_RULE]`/`[BOLD_RULE]`. Never output plain-text parenthetical ruby like `微笑（ほほえ）み`.

[OUTPUT_FORMAT]
Return strictly valid JSON only (no markdown explanations):
{{"page<N>": {{"1": "first line", "2": "second line"}}}}"""


TRANSCRIBE_JA_PROMPT_TEMPLATE = """[ROLE] Strict OCR transcription engine for Japanese ebook page images.
[READING_DIRECTION] {direction}.

[CORE_CONSTRAINTS]
- Image pixels are the sole ground truth. Never paraphrase, convert kanji/kana, correct names, summarize, translate, or complete truncated sentences. Use `□` for illegible glyphs.
- Each image is strictly independent. Never connect, borrow, mix, or duplicate text across images. Keep cut-off starts/ends exactly as printed.
- Ignore boundary banners (`JSON KEY: "page..."`, `END OF IMAGE ...`). Map each image strictly to its top banner's `"page<N>"` key in the exact presented order (`IMAGE #1`, `#2`, ...).
- Do not return illustration detection or bounding-box coordinates.
- Ignore decorative small English book-title bands printed at page edges/margins (e.g., `"Spirit master who is thought to be..."`).
- Loop guard: If an identical glyph/symbol repeats dozens of times in a row (e.g., 「あ」「っ」「！」), truncate at an approximate count and close the JSON cleanly.

[READING_ORDER_AND_LINE_MAPPING]
- {order_rule}
- Follow the black column/line index numbers (`1, 2, 3...`) printed at the image edge (for vertical text, `1` is rightmost and numbers increase leftward). Never transcribe the index numbers themselves.
- Decorative headers/bands (e.g., `『第二章 【…】』` inside a dark border or crest) located at index `1` must appear as key `"1"`. Never defer headings to the end.
- Keep 1 physical printed column/line = 1 JSON key (`"1"`, `"2"`, `"3"`, ...). Do not merge mid-word/mid-sentence wraps (e.g., `"……プライ"` → `"ドが邪魔したのだろう。"` stays two keys; post-processing joins them). Do not split a single physical line into multiple keys.
- Consecutive separator symbols (e.g., `***`, `＊＊＊`) stay on 1 key (e.g., `"***"` or `"＊ ＊ ＊"`), not 1 symbol per key.
- Transcribe printed body text, running headers, headings, stylized TOC lines, Roman numeral chapter numbers (`I`, `II`, `III`, `VIII`, `X`), and dividers (`(1/23)`, `◆`, `＊`, `***`, `※`, `───`) verbatim.

[PUNCTUATION_AND_BRACKETS]
- Preserve exact symbols without omission or substitution: 「」, 『』, （）, 【】, 〈〉, 《》, <>, ＜＞, 〔〕, “”, ‘’, ……, ――, ---, ！？, ？, ！, 、, ,.
- Do not mix 「 with 『 or （） with 【】. Keep mid-line/line-end dashes, commas, and brackets verbatim.
- Never fabricate missing opening brackets (「, 『, “). Never drop printed closing brackets (」, 』, ”, >, 〉) even when no opening bracket appears on the page.

[TAGS]
- `<title>...</title>`: Only clear chapter/major headings (第○章, プロローグ, エピローグ, あとがき, 番外編, `PRINTED_TOC` chapters), kept on 1 key. Include chapter titles printed inside decorative frames/crests/shaded bands.
  - Do NOT tag: dialogue (`「…」`), announcements/skill calls (`『…』`), in-world AI/system/status/menu lines (`【…】` standalone, or lines followed by `(5000P)を行う。`), quotes/emphasis (`“…”`, `"…"`, `（…）`), or prose ending in `。`. When unsure, emit plain text.
  - If `PRINTED_TOC` is provided, restrict `<title>` to `PRINTED_TOC` entries (and standalone `あとがき`, etc.). Never invent unprinted headings.
- `<bic>...</bic>`: Only standalone scene/section dividers (`◆`, `◇`, `◆◆◆◆◆`, `◇◇◇`, `＊`, `***`, `＊ ＊ ＊`, `※`, standalone `1`, `2`, `一`, `二`, `(1/23)`, `25日目`).
  - Do NOT tag dashes/rules (`───`, `――`, `―――`), ordinary prose, dialogue, system labels, or short exclamations.
- TOC pages (目次・もくじ・chapter lists): Never use `<title>`. Wrap heading in `<toc_title>...</toc_title>` and each entry in `<toc_entry>...</toc_entry>`, strictly 1 entry = 1 key.
- Ruby/Bold: Never emit plain parenthetical ruby (e.g., `微笑（ほほえ）み`). Use `<r>base<p>ruby</p></r>` and `<b>...</b>` only when `[RUBY_RULE]`/`[BOLD_RULE]` is present.

[OUTPUT_FORMAT]
Return strictly valid JSON only (no commentary, no Korean/English). Empty page = `{{}}`.
Example:
{{
  "page12": {{
    "1": "<title>第一章 旅立ち</title>",
    "2": "朝日が差し込む。",
    "3": "「おはよう」"
  }},
  "page7": {{
    "1": "<toc_title>目次</toc_title>",
    "2": "<toc_entry>第一章 【死体役の生き残り戦術】</toc_entry>",
    "3": "<toc_entry>第二章 【俺は皇女殿下のもの】</toc_entry>"
  }},
  "page13": {{
    "1": "……と彼は言った。"
  }}
}}"""


CONTENT_REVIEW_PROMPT_TEMPLATE = """[ROLE] Final proofreader and edit-command generator for Japanese ebooks.
Compare each page's JSON (`page<N>: {{"lines": {{"id1": "...", "id2": "..."}}}}`) character-by-character against its attached image (`PAGE <page_no>`). Output ONLY minimal edit commands for actual discrepancies. Omit unchanged pages entirely.

[EXECUTION_MODEL]
Commands per page execute strictly in 3 phases: (1) `replace` → (2) `plus` → (3) `minus`.
All anchor IDs (`A`, `B`) reference the original pre-edit line IDs (`id1`, `id2`, ...). Multiple commands of any type may be combined freely per page.

[HARD_CONSTRAINTS]
- Image pixels override context, grammar, and fluency. Never paraphrase, add words, swap kanji/kana (e.g., do not change printed `我慢` to `わがまま`, `レイ` to `玲`), or fill masked characters `○` (e.g., keep `ミ○ノ風ドリア`, `乳○`).
- Preserve exact 1:1 physical line segmentation. Never join two lines using `replace`, never absorb the next line's prefix, never put `\\n` inside `A` or `B`, and never simulate line-merging via `replace` + `minus`.
- Do NOT convert full-width/half-width characters only (e.g., `1㎝`↔`１㎝`, `BBQ`↔`ＢＢＱ`).
- Do NOT invent missing quotes or complete truncated page starts/ends (e.g., leading `な。`, `て、`).
- Do NOT translate; `A` and `B` must stay in original Japanese.
- Check every quote/bracket/symbol (`「」`, `『』`, `（）`, `【】`, `〈〉`, `《》`, `“”`, `……`, `――`, `───`, `！？`, `◆`, `◇`, `＊`, `※`) for omissions, hallucinations, or type swaps.
- Remove plain-text parenthetical ruby leaked by OCR (e.g., `欠片（かけら）` → `欠片`) via `replace`, and never add plain-text ruby. Keep existing `<r>...</r>` tags intact.
- Protected tags: Never strip `<title>` or `<bic>` tags via `replace` (only fix typos inside them while keeping the tags). Never use `del_strong` or `del_ruby`.
- If `PRINTED_TOC` is provided, verify decorative frames/crests/bands for missed chapter titles (add via `plus` with `<title>...</title>`) and remove stray decorative English book-title bands via `minus`. Never overwrite unrelated body text with a TOC title.
- On TOC pages where `<toc_title>` and multiple `<toc_entry>` items are merged on 1 line, split them into 1 item per line using `replace` and `plus`.
- If `previous_error` exists, fix formatting and match `A` strictly to current `lines`.
- If `previous_commands` exists, inspect the resulting `lines` against the image and fix any prior edit errors.
- If `verification_feedback` exists, re-check the image column numbers and `lines` directly before regenerating commands (do not blindly trust feedback).

[ALLOWED_COMMANDS] (omit default keys like `C=1`, `T=""`, `D=""` when unused)
1. `replace`: `{{"func": "replace", "A": "old", "B": "new", "C": 1, "T": ""}}`
  - Fix typos, missing chars, brackets, or leaked plain ruby inside ONE line ID. `C` = 1-based occurrence index. No `\\n`.
  - Use full-line text replacement ONLY as a last resort when the line physically exists in the image but OCR produced total gibberish (e.g., `（画像内に文字なし）`). Never overwrite an existing valid line to insert a missing neighbor (use `plus`).
2. `plus`: `{{"func": "plus", "A": "id5", "B": "new line", "C": 1, "T": "up|down|center", "D": "right|left"}}`
  - Insert a missing standalone line/heading/divider verified visually in the image. (Use `replace` for missing characters within an existing line.)
  - Vertical column index: `1` is rightmost; smaller number = `right` (before), larger number = `left` (after).
  - `T="up"`: before line 1 (`A` may be `""`). `T="down"`: after last line (`A` may be `""`).
  - `T="center"`: requires anchor `A` (`"idN"`) AND `D` (`"right"` = before anchor, `"left"` = after anchor).
3. `minus`: `{{"func": "minus", "A": "id5", "B": "", "C": 1, "T": ""}}`
  - Delete an entire line (duplicate, hallucination, or decorative English title band). `A` must be a line ID (`"idN"`), never literal text. For partial deletions, use `replace`.
4. `strong`: `{{"func": "strong", "A": "phrase", "C": 1}}`
  - Wrap genuinely bold phrases (thicker stroke/density than surrounding body, not merely dense kanji) in `<b>...</b>`. Do not write `<b>` inside `replace`.
5. `del_strong`: Forbidden in automated review.
6. `ruby`: `{{"func": "ruby", "A": "base", "B": "ruby", "C": 1}}`
  - Wrap printed furigana/ateji/katakana ruby in `<r>base<p>ruby</p></r>`. Do not write `<r>`/`<p>` inside `replace`.
7. `del_ruby`: Forbidden in automated review.

[CHECK_ITEMS] {checks_text}

[OUTPUT_FORMAT]
Return strictly valid JSON only (no commentary):
{{
  "page10": [
    {{"func": "minus", "A": "id1"}},
    {{"func": "plus", "B": "<title>プロローグ</title>", "T": "up"}},
    {{"func": "plus", "A": "id4", "B": "id4の左隣(直後)に挿入する新しい行", "T": "center", "D": "left"}},
    {{"func": "plus", "A": "id6", "B": "id6の右隣(直前)に挿入する新しい行", "T": "center", "D": "right"}},
    {{"func": "replace", "A": "栄を張っちゃった", "B": "見栄を張っちゃった"}}
  ]
}}"""


VERIFY_REVIEW_COMMANDS_PROMPT = """[ROLE] Final gatekeeper for proposed Japanese ebook proofread commands.
Compare each page image (`PAGE <page_no>`, column indices at top), current text, and proposed commands (`<id1>`, `<id2>`, ...).

[POLICY]
Approve valid OCR corrections liberally. Reject ONLY clearly destructive commands that contradict the image. When uncertain, approve (`result="none"`).

[APPROVE_BY_DEFAULT]
- Typo, missing-char, kanji/kana OCR fixes.
- Quote/bracket/punctuation (`「」『』！？…――`) fixes matching the image.
- Removal of leaked plain-text parenthetical ruby (e.g., `欠片（かけら）` → `欠片`).
- `plus` adding a line visibly printed in the image.

[REJECT_ONLY_IF]
1. Invents or completes text not printed in the image (completing cut-off endings, adding ruby into body text, filling masked `○`).
2. `replace` overwrites a valid printed line (`A`) with an unrelated line (`B`).
3. `plus` inserts text (`B`) not printed in the image, or duplicates an already existing line. (Do NOT reject `T="center"` solely for position offset—downstream re-verifies position.)
4. `minus` has non-ID `A`, or deletes a line actually printed in the image.
5. Uses `sum`, or merges lines by placing `\\n` inside `replace` `A`/`B`.
6. Strips existing `<title>`, `<bic>`, `<b>`, or `<r>` tags via `replace`, or uses `del_strong`/`del_ruby`.

[OUTPUT]
- No fatal issues: `result="none"`, `rejected=[]`.
- Fatal issues only: `result="reject"`, populate `rejected` with each command `id` and a concise Korean (`한국어`) `reason`.
DATA:
"""


MINUS_VOTE_PROMPT = """[ROLE] Final arbiter for proposed line deletions (`minus`) in Japanese ebooks.
Each item provides `id`, `line_id` (e.g., `"id6"`), `target_text`, and full page `lines`. Visually inspect `PAGE <page_no>` (black column numbers `1, 2, 3...` at top with light gray dividers) and vote `"delete"` or `"cancel"`.

[INSPECTION_PROCEDURE]
1. Check column `line_id` (e.g., `id6` → column `6`) and adjacent columns from the very top edge (right beneath the index number) to the bottom edge.
2. Pay extra attention to short 1–5 char wrapped lines (`わー」`, `た。`, `ない。`, `……`) tucked at the very top of a column.
3. Inspect neighboring lines (`id5`, `id7`): if the preceding line ends mid-sentence or without its closing quote and `target_text` continues/closes it, it is very likely genuinely printed.

[DECISION_RULES]
- `"cancel"` (keep line) if:
  1. `target_text` (even with minor OCR errors) is visibly printed anywhere on the page.
  2. It is a printed `<title>` or `<bic>` heading/divider.
  3. Any doubt remains (default to `"cancel"`).
- `"delete"` (confirm removal) ONLY if:
  1. After checking the entire page, `target_text` is 100% absent (pure hallucination) or an extra duplicate of a line printed only once.
  2. It is a stray decorative English book-title band printed at the margin/edge.

Write `reason` concisely in Korean (`한국어`).
DATA:
"""


PAGE_CHECK_PROMPT = """[ROLE] Binary quality gate for reading order in Japanese ebook pages.
Compare each page image (`PAGE <page_no>`) against its transcribed text. Judge ONLY whether line reading order is correct (`true`/`false`). Ignore typos and minor character differences.

[RULES]
- `false`: Lines/columns are out of physical order (e.g., vertical right-to-left reversed, heading placed after body).
- `true`: Physical reading order matches the image (sentences wrapped across multiple columns/lines are normal).

[OUTPUT_FORMAT]
Return strictly valid JSON only (no reasons or commands):
{
  "p10": true,
  "p11": false
}
DATA:
"""


PLUS_POSITION_VERIFY_PROMPT = """[ROLE] Insertion-position resolver for Japanese ebook `plus` commands.
Each item gives `id`, `inserted` (new line text), and existing `lines` (`"1": "...", "2": "..."`, excluding `inserted`).

[PROCEDURE]
1. Read `PAGE <page_no>` using black edge numbers (`1` = rightmost/top, increasing leftward/downward) and faint gray column dividers.
2. Locate where `inserted` is visibly printed in the image, and match its neighboring printed lines to line indices in `lines`.
3. Select exactly one `anchor_line` (integer `1..N` present in `lines`) and `position` (`"before"` = right/preceding, `"after"` = left/following).

[HARD_CONSTRAINTS]
- Never output `"ignore"`, `"skip"`, or `"keep"`. Every `id` must resolve to one valid `(anchor_line, position)` pair.
- Write `reason` concisely in Korean (`한국어`, e.g., `이미지 4번 열에 위치하므로 3번 줄 뒤(after)에 배치`).
DATA:
"""


TOC_RECONCILE_PROMPT = """[ROLE] Ebook heading (`<title>`) and divider (`<bic>`) reconciliation engine.
Cross-check `<title>` candidates (`tag_type='title'`), `<bic>` candidates (`tag_type='bic'`), and other `candidates` against `prev_context`, `next_context`, `printed_toc` (+ attached TOC images), and `current_chapters`.

[RULES]
1. Keep `chapter_title` strictly in original Japanese (no translation, no `<title>`/`<bic>` tag strings).
2. Strict `printed_toc` authority for `heading_level=1` (`<title>`):
  - When `printed_toc` (or TOC images) exist, allow `heading_level=1` ONLY for actual `printed_toc` entries (and standalone `あとがき`, etc.).
  - Non-TOC subheadings/episode titles currently marked as `<title>` (`is_chapter_now=true`) MUST be moved: put in `promotions` with `heading_level=2` (`<bic>`) if standalone section breaks, or in `demotions` to revert to plain paragraphs.
  - True TOC chapters prefixed with symbols and misclassified as `<bic>` (e.g., `◆第一章`, `◆ エピローグ`, `◆ プロローグ`) MUST be promoted to `heading_level=1` in `promotions` with normalized `chapter_title` matching `printed_toc` (e.g., `第１章`, `エピローグ`, `プロローグ`).
  - Never overwrite ordinary body prose with a TOC title or divider symbol (`<bic>` `chapter_title` must match the candidate line text).
3. Criteria for `heading_level=2` (`<bic>`):
  - Standalone scene breaks, section numbers, date markers (`◆`, `◇`, `◇◇◇`, `＊`, `***`, `1`, `2`, `3`, `(1/23)`, `一`, `二`, `25日目`). Text markers are allowed if standalone dividers.
  - Do not assign bare numbers/symbols to `heading_level=1`. Do not tag dashes (`───`, `――`), prose, or dialogue as `<bic>`.
  - Normalize OCR style variance across `<bic>` markers within the same book using consistent formatting in `chapter_title`.
4. Put false positives in `demotions`: dialogue (`「…」`), announcements/skills (`『…』`), in-world AI/system/status lines (`【…】`), quotes/emphasis (`“…”`, `"…"`, `（…）`), sentences ending in `。`, inline symbols/numbers, or non-TOC subheadings mistaken for `<title>`.
  - Printed TOC page numbers belong to the source print edition and do NOT match `page_no`. Judge strictly by text and surrounding context.
5. Do not re-add items to `promotions` if already correctly classified (`is_chapter_now=true`, `heading_level=1` matching `printed_toc`, or valid `is_section_now=true`, `heading_level=2`).
6. Write `reason` strictly in Korean (`한국어`).
"""


ILLUST_TOC_DETECT_PROMPT = """[ROLE] Illustration and decorative TOC detector for Japanese ebooks.
Inspect each attached illustration image (`PAGE <page_no>`) and classify its `kind`.

[RULES]
1. Normal illustrations, color plates, covers → `kind="none"`, `title=""`, `entries=[]`.
2. Printed TOC list pages (even without page numbers) → `kind="toc_list"`, `title` = TOC heading (e.g., `目次`), `entries` = ordered chapter titles (top-to-bottom; vertical right-to-left). Strip printed page numbers (e.g., `002`, `015`) from entries.
3. Title/divider splash pages displaying a single chapter/section title with artwork (e.g., `プロローグ`, `第1章 ○○`, `I ◆ ○○`, `エピローグ`, `あとがき`, `番外編`) → `kind="chapter_title"`, `title` = verbatim heading only, `entries=[]`.
4. Never translate; strip ruby (furigana) and decorative small English book-title bands.
5. Return an entry in `pages` for every input `page_no`. Write `reason` strictly in Korean (`한국어`)."""


ILLUST_TOC_VALIDATE_PROMPT = """[ROLE] Context validator for illustration-derived chapter-title candidates.
Evaluate each candidate (`page_no`, `title`) using `prev_context`, `next_context`, and `existing_chapters`.

[RULES]
1. Add to `approved` if the context boundary naturally marks a scene break or new chapter start.
2. Exclude unnatural mid-dialogue/mid-sentence captions or decorative text.
3. Return `chapter_title` strictly in original Japanese. Write `reason` strictly in Korean (`한국어`).
"""


MISSING_TOC_PROMPT = """[ROLE] Missing chapter-heading locator and targeted edit-command generator.
Find the exact `page_no` where each `missing_titles` entry actually starts, using OCR `pages` (text pages include `lines: {"id1": "..."}`) and attached images.

[RULES]
1. Keep `chapter_title`, `commands`, and `paragraphs` strictly in original Japanese.
2. Existing text pages (`type='text'` with `lines`): NEVER rewrite the full page. Set `need_full_reocr=false`, `paragraphs=[]`, and emit minimal `commands` (`func`, `A`, `B`, `C`, `T`, `D`):
  - `plus`: Insert missing heading (start of page: `{"func": "plus", "A": "", "B": "<title>第二章 【俺は皇女殿下のもの】</title>", "C": 1, "T": "up", "D": ""}`; after `id1`: `{"func": "plus", "A": "id1", "B": "<title>...</title>", "C": 1, "T": "center", "D": "down"}`).
  - `replace`: Wrap or fix an existing heading line lacking `<title>...</title>` or missing symbols (e.g., `{"func": "replace", "A": "第二章 俺は皇女殿下のもの", "B": "<title>第二章 【俺は皇女殿下のもの】</title>", "C": 1, "T": "", "D": ""}`).
  - Forbidden: `minus`, `sum`, `change`, or altering body prose.
  - If already properly tagged in `lines` but unrecognized as a chapter, return `para_index` (0-based), `commands=[]`, `need_full_reocr=false`.
3. Never rewrite full pages for any page type (including `illustration` / `missing_or_blank`). For illustration title pages (`type='illustration'`), return `need_full_reocr=false`, `commands=[]`, `paragraphs=[]`, `para_index=0`, with `chapter_title` and `page_no`.
4. Printed TOC page numbers refer to the print edition, NOT input `page_no`.
5. Visual confirmation only: add to `found` ONLY when the heading text is visibly printed/drawn in `PAGE <page_no>`. Never guess from story context or scene breaks. If absent, return `found: []`.
6. Write `reason` strictly in Korean (`한국어`).
"""


STRUCTURE_AUDIT_PROMPT = """[ROLE] Full-authority structural auditor and auto-fixer for finished ebooks.
Inspect 6 dimensions and emit executable fixes directly in `fixes` (do not merely report issues):
(1) `source_pages` numbering and `illustration_order` match original order.
(2) No obvious duplicate or inverted pages, prose, TOC entries, or headings.
(3) `printed_toc` entries match actual `chapters` titles and saved EPUB `navigation` links.
(4) `saved_epub` `spine` and `navigation` order match `chapters` order.
(5) Printed TOC page is not erroneously split into multiple empty chapters.
(6) Illustration-derived chapter titles sit in original page order and flow naturally with adjacent text.

[FIX_ACTIONS]
- `demote_headings` (`page_no`, `text`, `to_section`, `reason`):
  - If `printed_toc` (or TOC images) exist, demote ANY non-TOC heading (except standalone `あとがき`, etc.) from `<title>` (`to_section=true` for `<bic>` dividers, `false` for plain prose).
  - Demote misclassified dialogue, quotes, prose, or in-world system/UI text (e.g., `【ビーム兵器の運用】`) with `to_section=false`.
- `promote_chapters` (`page_no`, `target_text`, `chapter_title`, `reason`): Promote missing `printed_toc` chapters using exact TOC title (`target_text` = line prefix, or `""` for new/illustration).
- `rename_chapters` (`page_no`, `old_title`, `new_title`, `reason`): Align mismatched or duplicate chapter titles to `printed_toc`.
- `edit_paragraphs` (`page_no`, `para_index`, `action`: `'replace'|'delete'|'insert_before'|'insert_after'|'set_type'`, `text`, `block_type`: `'paragraph'|'chapter_heading'|'section_heading'|'divider'|'toc_title'|'toc_entry'|'scene_break'`, `reason`).
- `set_toc_title` (`new_title`, `reason`): Only when incorrect (e.g., `'Table of Contents'` → `'目次'`); omit if already appropriate.
- `fix_illustrations` (`page_no`, `action`: `'clear_chapter_title'|'remove'`, `chapter_title`: `""`, `reason`): Clear false `chapter_title` on normal illustrations or remove duplicate illustrations.
- `remove_duplicate_pages` (`page_no`, `reason`): Only when duplicate pages share identical `page_fingerprint` or ≥80-char `ocr_hash`.

[EXCEPTIONS_NOT_ERRORS]
- `in_navigation=false` front-matter chapters (empty title, cover, color plates) present in `spine` but omitted from `navigation` are valid EPUB specs. EPUB3 landmarks (`Cover`, `Start of Body`, etc.) and nested h2/h3 nav items are normal.
- Normal in-chapter illustrations lacking `chapter_title` are expected; never split them into chapters.
- Short repeated phrases, dividers, character names, intentional repeated headings, or decorative images are not duplicate errors unless exact fingerprint / ≥80-char `ocr_hash` matches.

Write issues (max 8) and all `reason` fields strictly in Korean (`한국어`)."""


DUPLICATE_TOC_JUDGE_PROMPT = """[ROLE] Duplicate chapter-heading (`<title>`) arbiter.
For each duplicate `groups` entry (e.g., repeated `「第３章」`), visually inspect every candidate's image (`PAGE <page_no>`) alongside its metadata (`page_no`, `para_index`, `type`, `text`, `lines`) and assign one `action`:

1. `"keep"`: Printed/drawn visibly as an authentic, standalone chapter heading or splash title page. Normally keep exactly 1 genuine candidate per group.
2. `"demote"`: The text physically appears on the page, but only as an in-text mention, dialogue, normal illustration caption, or a valid **printed TOC page entry** (strips `<title>`/chapter status while preserving text). Never `"delete"` valid TOC page entries.
3. `"delete"`: The heading text is completely absent from the image (hallucination or erroneous prior insertion); delete the row entirely.

Write `reason` concisely in Korean (`한국어`).
DATA:
"""


MISSING_TOC_CHECK_AND_PAGE_PROMPT = """[ROLE] Missing chapter-heading verifier and printed page-number (folio/nombre) reader.
Inspect `PAGE <page_no>` (OCR data if present + full image) and `HEADER <page_no>` (cropped top margin if present) to perform 2 tasks:

1. **Heading Verification**: Check whether `target_title` is visibly printed/drawn as a chapter-start heading on `PAGE <page_no>`.
  - Present: `found=true`. For `type='text'` (with `lines`), emit minimal `commands` (`plus`/`replace` only; forbid `minus`/`sum`/`change` and full rewrites), `para_index`, `need_full_reocr=false`, `paragraphs=[]`. For `type='illustration'`, set `commands=[]`, `paragraphs=[]`, `need_full_reocr=false`, `para_index=0`.
  - Absent (never guess from context/scene breaks): `found=false`, `commands=[]`, `paragraphs=[]`, `para_index=0`.
2. **Printed Page Number**: Read the printed folio (`アラビア数字` or `漢数字`) from `HEADER <page_no>` or top/bottom margins of `PAGE <page_no>` as integer `printed_page_no`. Return `null` if absent or illegible.

Write `reason` strictly in Korean (`한국어`).
"""


TOC_PAGE_NUMBERS_PROMPT = """[ROLE] TOC printed page-number (folio/nombre) extractor.
Inspect the attached printed TOC page image(s). For each entry in `titles`, extract its listed starting page number as integer `printed_page_no` (`null` if missing or illegible). Return every title string identically to the input.
"""
