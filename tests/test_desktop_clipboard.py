"""The native bridge exposes links only, and only to the foreground local page."""
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from backend.desktop_clipboard import DesktopClipboard, extract_download_links


@pytest.mark.parametrize("text,count", [
    ("文案 http://xhslink.com/abc。 https://v.douyin.com/abc/", 2),
    ("https://www.xiaohongshu.com/explore/123?xsec_token=abc&utm_source=x", 1),
    ("https://www.bilibili.com/video/BV1234567890?p=2 BV1234567890", 1),
    ("https://www.bilibili.com/video/bv1234567890?p=2", 1),
    ("BV1234567890 av12345", 2),
    ("https://channels.weixin.qq.com/mobile/sf/abc_123", 1),
    ("https://mp.weixin.qq.com/s?__biz=abc&mid=1", 1),
    ("https://www.bilibili.com/ https://www.douyin.com/", 0),
    ("https://www.douyin.com.evil.example/video/123 https://evil.example/?url=https://v.douyin.com/a", 0),
    ("https://user:password@v.douyin.com/abc https://v.douyin.com:5200/abc", 0),
    ("密码=private unrelated sentence", 0),
    ("https://v.douyin.com/a https://v.douyin.com/a", 1),
])
def test_extraction_and_browser_parity(text, count):
    expected = extract_download_links(text)
    assert len(expected) == count
    script = "const L=require('./frontend/js/utils/download_links.js');process.stdout.write(JSON.stringify(L.extract(JSON.parse(process.argv[1]))));"
    result = subprocess.run(["node", "-e", script, json.dumps(text)], cwd=Path(__file__).resolve().parents[1], capture_output=True, check=True, text=True)
    assert json.loads(result.stdout) == expected


def test_native_origin_focus_and_private_text(monkeypatch):
    board = SimpleNamespace(changeCount=lambda: 3, stringForType_=lambda _: "private message https://v.douyin.com/demo/ secret")
    active = [True]
    monkeypatch.setitem(sys.modules, "AppKit", SimpleNamespace(NSApplication=SimpleNamespace(sharedApplication=lambda: SimpleNamespace(isActive=lambda:active[0])), NSPasteboard=SimpleNamespace(generalPasteboard=lambda:board), NSPasteboardTypeString="public.utf8-plain-text"))
    monkeypatch.setattr(sys, "platform", "darwin")
    bridge = DesktopClipboard("http://127.0.0.1:5200")
    address = ["http://127.0.0.1:5200/#dy_parse"]
    bridge._window = SimpleNamespace(get_current_url=lambda:address[0])
    result=bridge.read_download_links()
    assert result["links"] == [{"platform":"douyin","url":"https://v.douyin.com/demo/"}]
    assert "private" not in json.dumps(result) and "secret" not in json.dumps(result)
    active[0]=False
    board.stringForType_=lambda _:pytest.fail("background clipboard must not be read")
    assert bridge.read_download_links()["active"] is False
    active[0]=True
    for value in ("https://v.douyin.com/", "http://127.0.0.1:5201/", "http://localhost:5200/", "http://127.0.0.1:5200/external.html"):
        address[0]=value
        assert bridge.read_download_links()["reason"] == "untrusted_page"


def test_clipboard_size_bound():
    assert extract_download_links("https://v.douyin.com/a " + "x"*65536) == []
