import io
from core.gemini.prompts import STRUCTURE_AUDIT_PROMPT
import json
from typing import Callable, Dict, List, Optional, Tuple

from PIL import Image


class StructureAuditMixin:
    def audit_epub_structure(
        self,
        page_summaries: List[Dict],
        chapter_summaries: List[Dict],
        epub_structure: Dict,
        contact_sheet: Optional[Image.Image] = None,
        toc_images: Optional[List[Tuple[int, Image.Image]]] = None,
        printed_toc: Optional[List[str]] = None,
        cancelled_fn: Optional[Callable[[], bool]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> Dict:
        from google.genai import types
        payload = {
            "printed_toc": list(printed_toc or []),
            "source_pages": page_summaries,
            "chapters": chapter_summaries,
            "saved_epub": epub_structure,
        }
        prompt = (
            self._extra_prompt("prompt_extra_structure_audit")
            + STRUCTURE_AUDIT_PROMPT
            + "DATA: "
            + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        )
        schema = {
            "type": "OBJECT",
            "properties": {
                "issues": {"type": "ARRAY", "items": {"type": "STRING"}},
                "fixes": {
                    "type": "OBJECT",
                    "properties": {
                        "demote_headings": {
                            "type": "ARRAY",
                            "items": {
                                "type": "OBJECT",
                                "properties": {
                                    "page_no": {"type": "INTEGER"},
                                    "text": {"type": "STRING"},
                                    "to_section": {"type": "BOOLEAN"},
                                    "reason": {"type": "STRING"},
                                },
                                "required": ["page_no", "text", "to_section", "reason"],
                            },
                        },
                        "promote_chapters": {
                            "type": "ARRAY",
                            "items": {
                                "type": "OBJECT",
                                "properties": {
                                    "page_no": {"type": "INTEGER"},
                                    "target_text": {"type": "STRING"},
                                    "chapter_title": {"type": "STRING"},
                                    "reason": {"type": "STRING"},
                                },
                                "required": ["page_no", "target_text", "chapter_title", "reason"],
                            },
                        },
                        "rename_chapters": {
                            "type": "ARRAY",
                            "items": {
                                "type": "OBJECT",
                                "properties": {
                                    "page_no": {"type": "INTEGER"},
                                    "old_title": {"type": "STRING"},
                                    "new_title": {"type": "STRING"},
                                    "reason": {"type": "STRING"},
                                },
                                "required": ["page_no", "old_title", "new_title", "reason"],
                            },
                        },
                        "edit_paragraphs": {
                            "type": "ARRAY",
                            "items": {
                                "type": "OBJECT",
                                "properties": {
                                    "page_no": {"type": "INTEGER"},
                                    "para_index": {"type": "INTEGER"},
                                    "action": {"type": "STRING"},
                                    "text": {"type": "STRING"},
                                    "block_type": {"type": "STRING"},
                                    "reason": {"type": "STRING"},
                                },
                                "required": ["page_no", "para_index", "action", "text", "block_type", "reason"],
                            },
                        },
                        "set_toc_title": {
                            "type": "OBJECT",
                            "properties": {
                                "new_title": {"type": "STRING"},
                                "reason": {"type": "STRING"},
                            },
                            "required": ["new_title", "reason"],
                        },
                        "fix_illustrations": {
                            "type": "ARRAY",
                            "items": {
                                "type": "OBJECT",
                                "properties": {
                                    "page_no": {"type": "INTEGER"},
                                    "action": {"type": "STRING"},
                                    "chapter_title": {"type": "STRING"},
                                    "reason": {"type": "STRING"},
                                },
                                "required": ["page_no", "action", "chapter_title", "reason"],
                            },
                        },
                        "remove_duplicate_pages": {
                            "type": "ARRAY",
                            "items": {
                                "type": "OBJECT",
                                "properties": {
                                    "page_no": {"type": "INTEGER"},
                                    "reason": {"type": "STRING"},
                                },
                                "required": ["page_no", "reason"],
                            },
                        },
                    },
                    "required": [
                        "demote_headings",
                        "promote_chapters",
                        "rename_chapters",
                        "edit_paragraphs",
                        "fix_illustrations",
                        "remove_duplicate_pages",
                    ],
                },
            },
            "required": ["issues", "fixes"],
        }
        config = self._make_config(types, 0.2, 16384, schema, "HIGH")
        contents = [prompt]
        for page_no, image in toc_images or []:
            buffer = io.BytesIO()
            image.convert("RGB").save(buffer, format="JPEG", quality=78, optimize=True)
            contents.append(f"PRINTED TOC SOURCE PAGE {page_no}")
            contents.append(types.Part.from_bytes(data=buffer.getvalue(), mime_type="image/jpeg"))
        if contact_sheet is not None:
            buffer = io.BytesIO()
            contact_sheet.convert("RGB").save(buffer, format="JPEG", quality=78, optimize=True)
            contents.append("ILLUSTRATION CROP CONTACT SHEET; EACH PAIR SHOWS ORIGINAL THEN CROPPED")
            contents.append(types.Part.from_bytes(data=buffer.getvalue(), mime_type="image/jpeg"))
        data = self._generate_json_with_retry(
            contents=contents,
            config=config,
            cancelled_fn=cancelled_fn,
            log_cb=log_cb,
            label="최종 구조 검수",
        )
        empty_fixes = {
            "demote_headings": [],
            "promote_chapters": [],
            "rename_chapters": [],
            "edit_paragraphs": [],
            "set_toc_title": None,
            "fix_illustrations": [],
            "remove_duplicate_pages": [],
        }
        if not isinstance(data, dict):
            return {"issues": [], "fixes": empty_fixes}
        issues = [str(issue).strip() for issue in (data.get("issues", []) or []) if str(issue).strip()][:8]
        fixes = data.get("fixes", {}) if isinstance(data.get("fixes"), dict) else {}
        return {
            "issues": issues,
            "fixes": {
                "demote_headings": list(fixes.get("demote_headings", []) or []),
                "promote_chapters": list(fixes.get("promote_chapters", []) or []),
                "rename_chapters": list(fixes.get("rename_chapters", []) or []),
                "edit_paragraphs": list(fixes.get("edit_paragraphs", []) or []),
                "set_toc_title": fixes.get("set_toc_title") if isinstance(fixes.get("set_toc_title"), dict) else None,
                "fix_illustrations": list(fixes.get("fix_illustrations", []) or []),
                "remove_duplicate_pages": list(fixes.get("remove_duplicate_pages", []) or []),
            },
        }
