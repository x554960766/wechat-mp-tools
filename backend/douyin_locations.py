"""Resolve downloaded Douyin items from local records, never a client supplied path."""
import re
import subprocess
import sys
from pathlib import Path

from backend.config import load_json
from backend.douyin_queue import atomic_json

POST_ID = re.compile(r"^[0-9]{6,32}$")
MEDIA_EXTENSIONS = {".mp4", ".mov", ".jpeg", ".jpg", ".png", ".webp", ".heic", ".mp3", ".m4a"}


def valid_post_id(value):
    return isinstance(value, str) and bool(POST_ID.fullmatch(value))


def history_post_id(record):
    if record.get("type") not in (None, "视频", "图文", "直播回放"):
        return None
    explicit = record.get("aweme_id")
    if valid_post_id(explicit):
        return explicit
    # Old releases named both videos and image folders <aweme_id>_<title>.
    match = re.match(r"^([0-9]{6,32})_", Path(str(record.get("path") or "")).name)
    return match.group(1) if match else None


def safe_download_path(raw, root):
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        return None
    try:
        path = Path(raw)
        if not path.is_absolute() or ".." in path.parts:
            return None
        path = path.resolve()
        if path == root.resolve() or not path.is_relative_to(root.resolve()):
            return None
        return path
    except (OSError, ValueError, RuntimeError):
        return None


def remember_location(index_file, root, record):
    post_id = history_post_id(record)
    path = safe_download_path(record.get("path"), root)
    if not post_id or path is None or not path.exists():
        return
    index = load_json(index_file, {})
    if not isinstance(index, dict):
        index = {}
    saved = {"aweme_id": post_id, "path": str(path), "type": record.get("type"), "time": record.get("time")}
    if path.is_dir():
        saved["files"] = sorted(p.name for p in path.iterdir()
                                if p.is_file() and not p.is_symlink() and p.suffix.lower() in MEDIA_EXTENSIONS)
    previous = index.get(post_id, [])
    previous = previous if isinstance(previous, list) else []
    index[post_id] = [saved] + [item for item in previous if isinstance(item, dict) and item.get("path") != str(path)][:4]
    atomic_json(index_file, index)


def _describe(record, root):
    path = safe_download_path(record.get("path"), root)
    if path is None:
        return None
    kind = "directory" if record.get("type") == "图文" else "file"
    result = {"state": "missing", "available": False, "kind": kind, "name": path.name,
              "file_count": 0, "missing_count": 0}
    if not path.exists():
        return result
    if path.is_dir():
        result["kind"] = "directory"
        names = record.get("files")
        if not isinstance(names, list):
            names = [p.name for p in path.iterdir() if p.is_file() and p.suffix.lower() in MEDIA_EXTENSIONS]
        for name in names:
            if not isinstance(name, str) or Path(name).name != name:
                continue
            target = safe_download_path(str(path / name), root)
            sizes = record.get("sizes") or {}
            expected = sizes.get(name) if isinstance(sizes, dict) else None
            if target and target.is_file() and target.stat().st_size > 0 and (expected is None or target.stat().st_size == expected):
                result["file_count"] += 1
            else:
                result["missing_count"] += 1
        result["available"] = result["file_count"] > 0
        if result["available"]:
            result["state"] = "partial" if result["missing_count"] else "downloaded"
    elif path.is_file() and path.stat().st_size > 0 and path.suffix.lower() in MEDIA_EXTENSIONS:
        result.update(state="downloaded", available=True, kind="file", file_count=1)
    return result


def _queue_records(post_ids, root):
    """Read existing queue receipts only; do not scan downloaded media trees."""
    records = {post_id: [] for post_id in post_ids}
    if not root.is_dir():
        return records
    sources = []
    private_root = root.parent / "media_receipts" / "douyin"
    if private_root.is_dir() and not private_root.is_symlink():
        for receipt in sorted(private_root.glob("*-resources.json")):
            if receipt.is_symlink():
                continue
            saved = load_json(receipt, {})
            if not isinstance(saved, dict):
                continue
            saved_dir = saved.get("directory")
            directory = root.resolve() if saved_dir in (str(root), str(root.resolve())) else safe_download_path(saved_dir, root)
            if directory and directory.is_dir() and isinstance(saved.get("entries"), dict):
                sources.append((directory, saved["entries"]))
    for directory in root.iterdir():
        if not directory.is_dir() or directory.is_symlink():
            continue
        receipt = directory / ".下载资源记录.json"
        if receipt.is_file() and not receipt.is_symlink():
            sources.append((directory, load_json(receipt, {})))
    for directory, index in sources:
        if not isinstance(index, dict):
            continue
        albums = {}
        for relative, entry in index.items():
            if (not isinstance(relative, str) or not isinstance(entry, dict)
                    or not valid_post_id(entry.get("post_id")) or entry["post_id"] not in records):
                continue
            if Path(relative).is_absolute() or ".." in Path(relative).parts:
                continue
            path = safe_download_path(str(directory / relative), root)
            if path is None or not path.is_relative_to(directory.resolve()):
                continue
            post_id, resource = entry["post_id"], str(entry.get("resource_id") or "")
            if resource == "video":
                records[post_id].append({"aweme_id": post_id, "path": str(path), "type": "视频"})
            elif resource.startswith(("image:", "live:")) or resource == "music":
                key = (post_id, path.parent)
                row = albums.setdefault(key, {"aweme_id": post_id, "path": str(path.parent), "type": "图文", "files": [], "sizes": {}})
                row["files"].append(path.name)
                row["sizes"][path.name] = entry.get("size")
        for (post_id, _), row in albums.items():
            records[post_id].append(row)
    return records


def lookup_locations(post_ids, history, root, index_file):
    index = load_json(index_file, {})
    index = index if isinstance(index, dict) else {}
    queued = _queue_records(set(post_ids), root)
    results, paths = {}, {}
    for post_id in post_ids:
        rows = index.get(post_id, [])
        rows = list(rows) if isinstance(rows, list) else []
        rows.extend(queued.get(post_id, []))
        rows.extend(item for item in history if isinstance(item, dict) and history_post_id(item) == post_id)
        chosen = None
        chosen_path = None
        seen_paths = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            resolved = safe_download_path(row.get("path"), root)
            if resolved is None or resolved in seen_paths:
                continue
            # Durable manifests precede legacy history. Never reinterpret the
            # same partial album as complete by listing only surviving files.
            seen_paths.add(resolved)
            try:
                item = _describe(row, root)
            except OSError:
                continue
            if item is None:
                continue
            if chosen is None or (item["available"] and not chosen["available"]):
                chosen, chosen_path = item, safe_download_path(row.get("path"), root)
            if item["state"] == "downloaded":
                chosen, chosen_path = item, safe_download_path(row.get("path"), root)
                break
        results[post_id] = chosen or {"state": "not_downloaded", "available": False, "file_count": 0}
        if chosen_path is not None and results[post_id]["available"]:
            paths[post_id] = chosen_path
    return results, paths


def show_in_file_manager(path):
    """The caller resolves a recorded path and verifies it before reaching here."""
    if sys.platform == "darwin":
        command = ["open", str(path)] if path.is_dir() else ["open", "-R", str(path)]
    elif sys.platform == "win32":
        command = ["explorer", str(path)] if path.is_dir() else ["explorer", f"/select,{path}"]
    else:
        command = ["xdg-open", str(path if path.is_dir() else path.parent)]
    subprocess.run(command, check=True, timeout=10)
