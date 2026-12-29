"""Media-only output defaults and private download receipts."""
import hashlib
import json
import os
import re
from pathlib import Path
import tempfile
import threading
import unicodedata
from contextlib import contextmanager
from functools import wraps
from datetime import datetime, timedelta, timezone
try:
    from zoneinfo import ZoneInfo
    SHANGHAI = ZoneInfo("Asia/Shanghai")
except Exception:
    SHANGHAI = timezone(timedelta(hours=8))
_paths_lock = threading.RLock()
_item_locks = {}
_layout = threading.local()


def media_folders_enabled():
    from backend.config import get_settings
    if hasattr(_layout, "use_folders"):
        return _layout.use_folders
    return get_settings().get("media_use_folders") is True


def snapshot_media_layout(function):
    """One batch keeps its selected layout even if another page changes it."""
    @wraps(function)
    def wrapped(*args, **kwargs):
        previous = getattr(_layout, "use_folders", None)
        _layout.use_folders = media_folders_enabled()
        try:
            return function(*args, **kwargs)
        finally:
            if previous is None:
                del _layout.use_folders
            else:
                _layout.use_folders = previous
    return wrapped


def publication_datetime(value):
    """Only convert source publication metadata; never substitute the clock."""
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, datetime):
            result = value
        else:
            text = str(value).strip()
            if re.fullmatch(r"\d{14}", text) and text[:2] in ("19", "20"):
                result = datetime.strptime(text, "%Y%m%d%H%M%S")
            elif re.fullmatch(r"\d{8}", text) and text[:2] in ("19", "20"):
                result = datetime.strptime(text, "%Y%m%d")
            elif re.fullmatch(r"\d+(?:\.\d+)?", text):
                stamp = float(text)
                if stamp >= 100_000_000_000:
                    stamp /= 1000
                if stamp < 946684800:  # A zero/placeholder is not a modern post date.
                    return None
                result = datetime.fromtimestamp(stamp, tz=timezone.utc)
            else:
                result = datetime.fromisoformat(text.replace("Z", "+00:00").replace("/", "-"))
        result = result.replace(tzinfo=SHANGHAI) if result.tzinfo is None else result.astimezone(SHANGHAI)
        return result if 2000 <= result.year <= 2100 else None
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def publication_stamp(value):
    parsed = publication_datetime(value)
    return parsed.strftime("%Y%m%d%H%M%S") if parsed else "时间未知"


WIN_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})


def finalize_filename_component(
    value: str,
    *,
    max_chars: int = 0,
    max_bytes: int = 180,
    fallback: str = "",
    strip_chars: str = " ._",
) -> str:
    """跨平台路径名收口：NFC 规范化、字符/UTF-8 字节双截断、去首尾非法边界字符、防 Windows 保留名。"""
    text = unicodedata.normalize("NFC", str(value or ""))
    if max_chars > 0:
        text = text[:max_chars]
    lstrip_chars = strip_chars.replace("_", "")
    text = text.rstrip(strip_chars).lstrip(lstrip_chars)
    if max_bytes > 0:
        encoded = text.encode("utf-8")
        if len(encoded) > max_bytes:
            text = encoded[:max_bytes].decode("utf-8", errors="ignore").rstrip(strip_chars).lstrip(lstrip_chars)
    if not text:
        return fallback
    if text.split(".", 1)[0].rstrip(" ").upper() in WIN_RESERVED_NAMES:
        return f"_{text}"
    return text


def clean_component(value, limit=72, fallback="未知博主"):
    value = unicodedata.normalize("NFKC", str(value or ""))
    value = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', " ", value)
    value = "".join(c for c in value if not unicodedata.category(c).startswith("C"))
    value = re.sub(r"\s+", " ", value).strip(" ._")
    value = value.encode("utf-8")[:limit].decode("utf-8", errors="ignore").rstrip(" ._")
    if value and value.split(".", 1)[0].rstrip(" ").upper() in WIN_RESERVED_NAMES:
        value = "_" + value
    return value or fallback


def caption_keywords(value):
    """Select short caption clauses/topic words locally, with a bounded fallback."""
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = re.sub(r"https?://\S+|www\.\S+", " ", text, flags=re.I)
    tags = re.findall(r"#([^#\s\[，。!?！？]+)(?:\[话题\])?", text)
    prose = re.sub(r"#[^#\s\[，。!?！？]+(?:\[话题\])?", " ", text)
    prose = re.sub(r"@[^\s，。!?！？]+|<[^>]*>", " ", prose)

    def words(v):
        return "".join(c if (c.isalnum() or c in " -") else " " for c in v).strip()

    clauses = [re.sub(r"\s+", " ", words(v)) for v in re.split(r"[，。！？；：,.!?;:\n…｜|·•]+", prose)]
    short = [v for v in clauses if 2 <= len(v) <= 18]
    topics = [words(v) for v in tags if words(v)]
    if not short and not topics:
        short = [words(v) for v in re.split(r"[的和与在了是给让将把从到]|[()（）]", prose) if 2 <= len(words(v)) <= 16]
    candidates = short[:1] + topics + short[1:]
    selected = []
    for value in candidates:
        value = value[:18].strip()
        if value and value not in selected and value not in ("点击链接", "分享图片", "点击查看"):
            if not selected or sum(map(len, selected)) + len(value) <= 20:
                selected.append(value)
        if len(selected) == 2:
            break
    if not selected:
        selected = [(words(prose) or "作品")[:18].strip()]
    return clean_component("_".join(selected), limit=72, fallback="作品")


def named_media_stem(author, published, caption, part=None):
    stem = f"{clean_component(author)}_{publication_stamp(published)}_{caption_keywords(caption)}"
    if part is not None:
        stem += f"_P{int(part):02d}"
    return stem


def media_directory(root, author, *, use_folders=None, grouped_directory=None):
    enabled = media_folders_enabled() if use_folders is None else use_folders is True
    root = Path(root)
    directory = Path(grouped_directory) if enabled and grouped_directory is not None else (root / clean_component(author) if enabled else root)
    if not directory.resolve().is_relative_to(root.resolve()):
        raise ValueError("媒体目录必须位于下载总目录内")
    directory.mkdir(parents=True, exist_ok=True)
    return directory


@contextmanager
def media_item_lock(root, platform, identity):
    key = (str(Path(root).resolve()), platform, str(identity))
    with _paths_lock:
        lock = _item_locks.setdefault(key, threading.RLock())
    with lock:
        yield


def _path_index(root, platform):
    from backend import config
    key = hashlib.sha256(f"{Path(root).resolve()}\0{platform}".encode()).hexdigest()
    return config.DATA_DIR / "media_receipts" / "names" / f"{key}.json"


def _load_index(path):
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_index(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        json.dump(value, file, ensure_ascii=False)
        temporary = Path(file.name)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _safe_recorded_path(root, relative):
    if not isinstance(relative, str) or Path(relative).is_absolute() or ".." in Path(relative).parts:
        return None
    resolved_root = Path(root).resolve()
    path = resolved_root / relative
    if path.is_symlink() or not path.resolve().is_relative_to(resolved_root):
        return None
    return path.resolve()


def allocate_media_path(root, platform, identity, author, published, caption, *, album=False,
                        suffix=".mp4", part=None, use_folders=None, directory=None, legacy_paths=(),
                        stem_override=None):
    """Reserve once per work. Receipts stay in private data, never media folders.

    An existing unrelated filename is never assumed to be the same work. Only
    caller-verified ID/history legacy paths can be adopted, without moving them.
    """
    root = Path(root).resolve()
    identity = str(identity)
    if not identity:
        raise ValueError("媒体缺少稳定作品标识")
    directory = Path(directory) if directory is not None else media_directory(root, author, use_folders=use_folders)
    directory = directory.resolve()
    if not directory.is_relative_to(root):
        raise ValueError("媒体目录必须位于下载总目录内")
    directory.mkdir(parents=True, exist_ok=True)
    kind = "album" if album else suffix
    key = json.dumps([identity, kind, str(directory.relative_to(root))], ensure_ascii=False)
    with _paths_lock:
        index_file = _path_index(root, platform)
        index = _load_index(index_file)
        record = index.get(key)
        record = record if isinstance(record, dict) else {}
        old = _safe_recorded_path(root, record.get("path"))
        if record.get("legacy") and not legacy_paths:
            old = None  # Explicit re-download follows the selected layout.
        if old is not None and old.exists() and old.is_dir() != album:
            old = None
        if old is not None:
            old.parent.mkdir(parents=True, exist_ok=True)
            if album:
                old.mkdir(exist_ok=True)
            return old
        for candidate in legacy_paths:
            candidate = Path(candidate)
            if candidate.is_symlink() or not candidate.resolve().is_relative_to(root):
                continue
            if (album and candidate.is_dir()) or (not album and candidate.is_file() and candidate.stat().st_size > 0):
                index[key] = {"work_id": identity, "kind": kind, "path": str(candidate.relative_to(root)), "legacy": True}
                _save_index(index_file, index)
                return candidate
        stem = clean_component(stem_override, limit=120, fallback="作品") if stem_override else named_media_stem(author, published, caption, part)
        short_id = re.sub(r"[^A-Za-z0-9]", "", identity)[-8:] or hashlib.sha256(identity.encode()).hexdigest()[:8]
        owned_paths = {record.get("path") for other_key, record in index.items()
                       if other_key != key and isinstance(record, dict)}
        number = 0
        while True:
            tail = "" if number == 0 else f"_{short_id}" + (f"_{number}" if number > 1 else "")
            candidate = directory / f"{stem}{tail}{'' if album else suffix}"
            try:
                if str(candidate.relative_to(root)) in owned_paths:
                    raise FileExistsError()
                if any(candidate.with_name(candidate.name + ending).exists() for ending in (".part", ".tmp")):
                    raise FileExistsError()
                candidate.mkdir(exist_ok=False) if album else candidate.touch(exist_ok=False)
                break
            except FileExistsError:
                number += 1
        index[key] = {"work_id": identity, "kind": kind, "path": str(candidate.relative_to(root))}
        _save_index(index_file, index)
        return candidate


def known_media_paths(root, platform, identity, *, album=False, completed=False):
    root = Path(root).resolve()
    with _paths_lock:
        records = _load_index(_path_index(root, platform))
    paths = []
    for record in records.values():
        if not isinstance(record, dict) or record.get("work_id") != str(identity) or (record.get("kind") == "album") != album:
            continue
        path = _safe_recorded_path(root, record.get("path"))
        if path is not None and path.exists() and path.is_dir() == album:
            if completed:
                sizes = record.get("files")
                if not isinstance(sizes, dict) or not sizes:
                    continue
                parent = path if album else path.parent
                if not all(Path(name).name == name and (parent / name).is_file()
                           and not (parent / name).is_symlink() and isinstance(size, int) and size > 0
                           and (parent / name).stat().st_size == size
                           for name, size in sizes.items()):
                    continue
            paths.append(path)
    return paths


def finish_media(root, platform, identity, path, *, previous_path=None):
    """Record completed media only after the writer reports success."""
    root, path = Path(root).resolve(), Path(path).resolve()
    files = [p for p in path.iterdir() if p.is_file() and p.suffix.lower() in
             (".mp4", ".flv", ".m3u8", ".jpg", ".jpeg", ".png", ".webp", ".heic", ".mp3", ".m4a")] if path.is_dir() else [path]
    sizes = {p.name: p.stat().st_size for p in files if not p.is_symlink() and p.stat().st_size > 0}
    with _paths_lock:
        index_file = _path_index(root, platform)
        index = _load_index(index_file)
        accepted = {path} | ({Path(previous_path).resolve()} if previous_path is not None else set())
        for record in index.values():
            if isinstance(record, dict) and record.get("work_id") == str(identity) and _safe_recorded_path(root, record.get("path")) in accepted:
                record["path"] = str(path.relative_to(root))
                record["files"] = sizes
        _save_index(index_file, index)


def media_stem(identity, title, limit=220):
    value = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', "", f"{identity}_{title}")
    return finalize_filename_component(value, max_bytes=limit, fallback="media")


def media_text_enabled():
    from backend.config import get_settings
    # A new, explicit opt-in; old page/queue text defaults cannot enable it.
    return get_settings().get("save_media_text") is True


def write_caption(path, text):
    if not media_text_enabled():
        return 0
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = str(text or "").encode("utf-8")
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".caption-", delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(encoded)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return len(encoded)


def receipt_path(media_root, directory, kind="resources"):
    identity = hashlib.sha256(str(Path(directory).resolve()).encode()).hexdigest()
    return Path(media_root).parent / "media_receipts" / "douyin" / f"{identity}-{kind}.json"


def reserve_filename(path):
    """Atomically reserve a filename so concurrent video tasks cannot overwrite."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    index = 0
    while True:
        candidate = path if not index else path.with_name(f"{path.stem}_{index}{path.suffix}")
        try:
            candidate.touch(exist_ok=False)
            return candidate
        except FileExistsError:
            index += 1
