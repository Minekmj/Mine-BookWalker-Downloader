import re
from typing import List


def parse_api_keys(raw: str) -> List[str]:
    parts = re.split(r"[\r\n,;]+", raw or "")
    keys: List[str] = []
    seen = set()
    for p in parts:
        k = p.strip()
        if k and k not in seen:
            seen.add(k)
            keys.append(k)
    return keys


_MODEL_LIST_CACHE = {}


def filter_gemini_models(names: List[str]) -> List[str]:
    out: List[str] = []
    for raw in names:
        name = str(raw or "").strip()
        low = name.lower()
        if "gemini" not in low:
            continue
        if re.search(r"gemini[-_ ]?2(?:\.|\b|-)", low):
            continue
        is_4 = bool(re.search(r"gemini[-_ ]?4(?:\.|\b|-)", low))
        if ("flash" in low) or ("lite" in low) or is_4:
            out.append(name)
    return sorted(set(out))


def list_gemini_models(api_key: str, use_cache: bool = True) -> List[str]:
    from google import genai

    key_s = (api_key or "").strip()
    if use_cache and key_s in _MODEL_LIST_CACHE:
        return list(_MODEL_LIST_CACHE[key_s])

    client = genai.Client(api_key=key_s)
    names: List[str] = []
    for m in client.models.list():
        name = getattr(m, "name", "") or ""
        if name.startswith("models/"):
            name = name[len("models/"):]
        if "gemini" not in name.lower():
            continue
        if "image" in name.lower():
            continue
        if "omni" in name.lower():
            continue
        methods = getattr(m, "supported_actions", None) or getattr(m, "supported_generation_methods", None) or []
        if methods and not any("generateContent" in str(act) for act in methods):
            continue
        names.append(name)
    filtered = filter_gemini_models(names)
    if filtered:
        _MODEL_LIST_CACHE[key_s] = list(filtered)
    return filtered
