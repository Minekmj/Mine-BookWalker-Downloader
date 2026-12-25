from collections import OrderedDict
import io
import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional

from PIL import Image

from core.config.paths import SESSION_TMP

SQLITE_SCHEME = "sqlite://"
_HOT_MAX_ITEMS = 24
_lock = threading.RLock()
_conn: Optional[sqlite3.Connection] = None
_conn_path: Optional[Path] = None
_hot_cache: "OrderedDict[str, Image.Image]" = OrderedDict()


def default_cache_db_path() -> Path:
    return SESSION_TMP / "preview" / "vision_cache.db"


def _get_conn() -> sqlite3.Connection:
    global _conn, _conn_path
    db_path = default_cache_db_path()
    with _lock:
        if _conn is not None and _conn_path == db_path and db_path.exists():
            return _conn
        if _conn is not None:
            try:
                _conn.close()
            except Exception:
                pass
            _conn = None
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path), timeout=30.0, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("PRAGMA cache_size=-16000")
        conn.execute("PRAGMA mmap_size=67108864")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS img_cache ("
            "k TEXT PRIMARY KEY, "
            "data BLOB NOT NULL, "
            "w INTEGER NOT NULL, "
            "h INTEGER NOT NULL, "
            "ts REAL NOT NULL"
            ")"
        )
        conn.commit()
        _conn = conn
        _conn_path = db_path
        return conn


def close_cache_db() -> None:
    global _conn, _conn_path
    with _lock:
        _hot_cache.clear()
        if _conn is not None:
            try:
                _conn.close()
            except Exception:
                pass
            _conn = None
            _conn_path = None


def is_sqlite_ref(ref) -> bool:
    return isinstance(ref, str) and ref.startswith(SQLITE_SCHEME)


def _namespace_for_dir(cache_dir: Path) -> str:
    return Path(cache_dir).name or "default"


def _make_key(cache_dir: Path, key_name: str) -> str:
    return f"{_namespace_for_dir(cache_dir)}/{key_name}"


def _encode_image(img: Image.Image) -> bytes:
    rgb = img if img.mode == "RGB" else img.convert("RGB")
    buf = io.BytesIO()
    rgb.save(buf, format="PNG", compress_level=1)
    return buf.getvalue()


def _hot_put(ref: str, img: Image.Image) -> None:
    with _lock:
        _hot_cache[ref] = img
        _hot_cache.move_to_end(ref)
        while len(_hot_cache) > _HOT_MAX_ITEMS:
            _hot_cache.popitem(last=False)


def put_cached_part(cache_dir: Path, key_name: str, img: Image.Image) -> str:
    key = _make_key(cache_dir, key_name)
    ref = f"{SQLITE_SCHEME}{key}"
    rgb = img if img.mode == "RGB" else img.convert("RGB")
    blob = _encode_image(rgb)
    conn = _get_conn()
    with _lock:
        conn.execute(
            "INSERT OR REPLACE INTO img_cache (k, data, w, h, ts) VALUES (?, ?, ?, ?, ?)",
            (key, blob, rgb.width, rgb.height, time.time()),
        )
        conn.commit()
    _hot_put(ref, rgb)
    return ref


def cache_ref_exists(ref) -> bool:
    if ref is None:
        return False
    if is_sqlite_ref(ref):
        if ref in _hot_cache:
            return True
        key = ref[len(SQLITE_SCHEME):]
        try:
            conn = _get_conn()
            with _lock:
                row = conn.execute("SELECT 1 FROM img_cache WHERE k = ? LIMIT 1", (key,)).fetchone()
            return row is not None
        except Exception:
            return False
    try:
        return Path(ref).is_file()
    except Exception:
        return False


def get_cached_image(ref) -> Optional[Image.Image]:
    if not is_sqlite_ref(ref):
        return None
    with _lock:
        hot = _hot_cache.get(ref)
        if hot is not None:
            _hot_cache.move_to_end(ref)
            return hot
    key = ref[len(SQLITE_SCHEME):]
    try:
        conn = _get_conn()
        with _lock:
            row = conn.execute("SELECT data FROM img_cache WHERE k = ? LIMIT 1", (key,)).fetchone()
    except Exception:
        return None
    if not row:
        return None
    with Image.open(io.BytesIO(row[0])) as im:
        rgb = im.convert("RGB")
    _hot_put(ref, rgb)
    return rgb


def get_cached_size(ref) -> Optional[tuple]:
    if not is_sqlite_ref(ref):
        return None
    with _lock:
        hot = _hot_cache.get(ref)
        if hot is not None:
            return hot.size
    key = ref[len(SQLITE_SCHEME):]
    try:
        conn = _get_conn()
        with _lock:
            row = conn.execute("SELECT w, h FROM img_cache WHERE k = ? LIMIT 1", (key,)).fetchone()
        if row:
            return (int(row[0]), int(row[1]))
    except Exception:
        pass
    return None


def clear_cache_prefix(cache_dir: Optional[Path] = None) -> None:
    try:
        conn = _get_conn()
    except Exception:
        return
    with _lock:
        if cache_dir is None:
            conn.execute("DELETE FROM img_cache")
            _hot_cache.clear()
        else:
            prefix = f"{_namespace_for_dir(cache_dir)}/"
            conn.execute("DELETE FROM img_cache WHERE k LIKE ?", (prefix + "%",))
            scheme_prefix = f"{SQLITE_SCHEME}{prefix}"
            for k in [k for k in _hot_cache.keys() if k.startswith(scheme_prefix)]:
                _hot_cache.pop(k, None)
        conn.commit()


def clear_other_cache_prefixes(keep_dir: Optional[Path]) -> None:
    try:
        conn = _get_conn()
    except Exception:
        return
    with _lock:
        if keep_dir is None:
            conn.execute("DELETE FROM img_cache")
            _hot_cache.clear()
        else:
            keep_prefix = f"{_namespace_for_dir(keep_dir)}/"
            conn.execute("DELETE FROM img_cache WHERE k NOT LIKE ?", (keep_prefix + "%",))
            scheme_keep = f"{SQLITE_SCHEME}{keep_prefix}"
            for k in [k for k in _hot_cache.keys() if not k.startswith(scheme_keep)]:
                _hot_cache.pop(k, None)
        conn.commit()