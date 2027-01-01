from path_clean import resource_path

SCRIPT_PATH = resource_path("ui", "tabs", "web_script", "js", "web_script.js")


def render_web_script(
    *,
    dpr: int,
    idle_ms: int,
    min_wait_ms: int,
    start_page: int,
    port: int,
    wide_illust: bool = False,
    auto_fit_on_start: bool = True,
    load_prev_crop: bool = False,
    resume_page: bool = False,
    resume_auto: bool = False,
    resume_jump_to_page: bool = True,
) -> str:
    source = SCRIPT_PATH.read_text(encoding="utf-8")
    eff_load_prev_crop = bool(load_prev_crop) and not bool(auto_fit_on_start)
    values = {
        "DPR": dpr,
        "IDLE_MS": idle_ms,
        "MIN_WAIT_MS": min_wait_ms,
        "START_PAGE": max(1, int(start_page)),
        "SERVER_PORT": port,
        "WIDE_ILLUST": "true" if wide_illust else "false",
        "AUTO_FIT_ON_START": "true" if auto_fit_on_start else "false",
        "LOAD_PREV_CROP": "true" if eff_load_prev_crop else "false",
        "RESUME_PAGE": "true" if resume_page else "false",
        "RESUME_AUTO": "true" if resume_auto else "false",
        "RESUME_JUMP_TO_PAGE": "true" if resume_jump_to_page else "false",
        "TARGET": 'url.includes("bw-bv-epubs.bookwalker.jp") || url.includes(".jpeg") || url.includes(".jpg") || url.includes(".json")',
    }
    for key, value in values.items():
        source = source.replace(f"@@{key}@@", str(value))
    return source
