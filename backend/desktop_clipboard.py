"""Narrow desktop-only clipboard bridge. No clipboard HTTP route is exposed."""
import re
import sys
from urllib.parse import urlsplit


def download_platform(url):
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in ("http", "https") or parsed.username or parsed.password or parsed.port not in (None, 80, 443):
            return None
    except ValueError:
        return None
    path = parsed.path
    if ((host in ("v.douyin.com", "live.douyin.com") and path.strip("/"))
            or (host in ("douyin.com", "www.douyin.com", "www.iesdouyin.com", "iesdouyin.com")
                and re.match(r"/(video|note|user|mix|music|vsdetail|episode|share)/", path))):
        return "douyin"
    if ((host in ("v.kuaishou.com", "v.gifshow.com") and path.strip("/"))
            or (host in ("kuaishou.com", "www.kuaishou.com") and re.match(r"/(short-video|f|s)/", path))):
        return "kuaishou"
    if host in ("xhslink.com", "www.xhslink.com") or (host in ("xiaohongshu.com", "www.xiaohongshu.com") and re.match(r"/(explore|discovery/item)/", path)):
        return "xhs"
    if ((host in ("b23.tv", "www.b23.tv") and path.strip("/"))
            or (host == "space.bilibili.com" and re.match(r"/\d+", path))
            or (host in ("bilibili.com", "www.bilibili.com", "m.bilibili.com")
                and re.match(r"/(video/(BV[A-Za-z0-9]{10}|av\d+)|bangumi/(play|media)/|medialist/|list/)", path, re.I))):
        return "bili"
    if host == "mp.weixin.qq.com" and (path == "/s" or path.startswith("/s/")):
        return "wechat"
    if host in ("weixin.qq.com", "www.weixin.qq.com", "channels.weixin.qq.com") and path.startswith(("/sph/", "/mobile/sf/", "/web/pages/feed", "/finder/")):
        return "channels"
    return None


def extract_download_links(text):
    """Return only supported URLs; discard share copy and all unrelated text."""
    if not isinstance(text, str) or len(text) > 65536:
        return []
    found, seen = [], set()
    for raw in re.findall(r"https?://[^\s<>\"'，。；！？【】（）\u4e00-\u9fff]+", text, re.I):
        url = raw.rstrip(").,;!?]}>:、…")
        platform = download_platform(url)
        if platform and url not in seen:
            found.append({"platform": platform, "url": url})
            seen.add(url)
    # Bare BV/AV identifiers are supported by the Bilibili parser too.
    for match in re.finditer(r"(?<![A-Za-z0-9/])(BV[A-Za-z0-9]{10}|av\d{1,16})(?![A-Za-z0-9])", text, re.I):
        value = match.group(1)
        value = ("BV" + value[2:]) if value[:2].lower() == "bv" else value.lower()
        url = "https://www.bilibili.com/video/" + value
        if not any(value.lower() in item["url"].lower() for item in found):
            found.append({"platform": "bili", "url": url})
    return found[:100]


class DesktopClipboard:
    def __init__(self, origin):
        self._origin = origin.rstrip("/")
        self._window = None
        self._last_change_count = None
        self._last_links = []

    def read_download_links(self):
        """pywebview method; origin and native foreground are checked on every call."""
        if self._window is None:
            return {"available": False, "reason": "window_unavailable", "links": []}
        try:
            current = urlsplit(self._window.get_current_url() or "")
            expected = urlsplit(self._origin)
            if (current.scheme, current.netloc, current.path) != (expected.scheme, expected.netloc, "/"):
                return {"available": False, "reason": "untrusted_page", "links": []}
            if sys.platform != "darwin":
                return {"available": False, "reason": "manual_clipboard", "links": []}
            from AppKit import NSApplication, NSPasteboard, NSPasteboardTypeString
            if not NSApplication.sharedApplication().isActive():
                return {"available": True, "active": False, "links": []}
            board = NSPasteboard.generalPasteboard()
            change_count = int(board.changeCount())
            if change_count != self._last_change_count:
                text = board.stringForType_(NSPasteboardTypeString)
                self._last_links = extract_download_links(str(text) if text else "")
                self._last_change_count = change_count
            return {"available": True, "active": True, "revision": change_count,
                    "links": list(self._last_links)}
        except Exception:
            # Never include clipboard contents, exception text or account URLs in logs.
            return {"available": False, "reason": "clipboard_unavailable", "links": []}
