"""Regression tests for PR #57 bug fixes and backward compatibility."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.request import urlopen

import pytest
from flask import Flask

from backend import config, media_output
from test_media_only_outputs import settings, source
from test_douyin_locations import local_app


def test_symlink_root_finish_media_and_known_paths(tmp_path, settings):
    real_root = tmp_path / "real_media"
    real_root.mkdir()
    sym_root = tmp_path / "sym_media"
    sym_root.symlink_to(real_root)

    dest = media_output.allocate_media_path(sym_root, "fixture", "work1", "作者", 1794724200, "标题")
    dest.write_bytes(b"video-data")
    media_output.finish_media(sym_root, "fixture", "work1", dest)

    completed = media_output.known_media_paths(sym_root, "fixture", "work1", completed=True)
    assert len(completed) == 1
    assert completed[0] == dest.resolve()


def test_shanghai_tz_fallback_produces_utc8(monkeypatch):
    from datetime import timezone, timedelta
    monkeypatch.setattr(media_output, "SHANGHAI", timezone(timedelta(hours=8)))
    assert media_output.publication_stamp(1794724200) == "20261115143000"


def test_bili_delete_history_item_preserves_collision_sibling_and_root(monkeypatch, tmp_path):
    from backend import bilibili as bili
    root = tmp_path / "bili"
    root.mkdir()
    monkeypatch.setattr(bili, "BILI_DIR", root)
    history_file = tmp_path / "bili_history.json"
    monkeypatch.setattr(bili, "HISTORY_FILE", history_file)

    v1 = root / "UP主_20261115143000_同名视频.mp4"
    v1_ass = root / "UP主_20261115143000_同名视频.ass"
    v1_srt = root / "UP主_20261115143000_同名视频.zh-CN.srt"
    v1_poster = root / "UP主_20261115143000_同名视频-poster.jpg"
    v2 = root / "UP主_20261115143000_同名视频_BV1234567890.mp4"
    for p in (v1, v1_ass, v1_srt, v1_poster, v2):
        p.write_bytes(b"data")

    history_file.write_text(json.dumps([{"title": "v1", "path": str(v1)}, {"title": "v2", "path": str(v2)}]), encoding="utf-8")
    app = Flask(__name__)
    app.register_blueprint(bili.bilibili_bp)
    client = app.test_client()

    resp = client.delete("/api/bilibili/history/0")
    assert resp.status_code == 200
    assert not v1.exists() and not v1_ass.exists() and not v1_srt.exists() and not v1_poster.exists()
    assert v2.exists(), "collision sibling with shared stem prefix must not be deleted"
    assert root.is_dir(), "BILI_DIR root itself must never be removed"

    resp2 = client.delete("/api/bilibili/history/0")
    assert resp2.status_code == 200
    assert not v2.exists()
    assert root.is_dir(), "BILI_DIR root must remain even when empty"


def test_config_inherits_legacy_bili_flags(monkeypatch, tmp_path):
    settings_file = tmp_path / "app_settings.json"
    settings_file.write_text(json.dumps({"bili_download_danmaku": True, "bili_download_subtitle": True}), encoding="utf-8")
    monkeypatch.setattr(config, "APP_SETTINGS_FILE", settings_file)
    loaded = config.get_settings()
    assert loaded["media_bili_danmaku"] is True
    assert loaded["media_bili_subtitle"] is True
    assert loaded["media_bili_poster"] is False
    assert loaded["save_xhs_html"] is False
    assert loaded["save_douyin_bgm"] is True


def test_bili_optional_poster_download(monkeypatch, tmp_path, source, settings):
    settings["media_bili_poster"] = True
    from backend import bilibili as bili
    monkeypatch.setattr(bili, "get_settings", lambda: settings)
    monkeypatch.setattr(bili, "HISTORY_FILE", tmp_path / "history.json")
    detail = {"pubdate": 1794724200, "title": "带封面视频", "owner": {"name": "UP"},
              "pages": [{"cid": "1", "part": "P1"}], "pic": source + "/poster.jpg", "desc": ""}

    def transfer(urls, path, **kwargs):
        path.write_bytes(urlopen(urls[0]).read())
        return path.stat().st_size

    client = SimpleNamespace(
        get_video_detail=lambda *a: detail,
        get_playurl=lambda *a, **k: ([source + "/video"], []),
        download_file=transfer,
        session=SimpleNamespace(get=lambda url, **k: SimpleNamespace(status_code=200, content=urlopen(url).read())),
    )
    res = bili.download_video_item(client, "BV1999999999", 1, tmp_path / "media")
    poster = Path(res["path"]).with_name(Path(res["path"]).stem + "-poster.jpg")
    assert poster.is_file() and poster.read_bytes().startswith(b"local-media-fixture:")


def test_xhs_optional_html_generation(monkeypatch, tmp_path, source, settings):
    settings["save_xhs_html"] = True
    from backend import xiaohongshu as xhs
    root = tmp_path / "xhs"
    history = tmp_path / "history.json"
    monkeypatch.setattr(xhs, "XHS_DIR", root)
    monkeypatch.setattr(xhs, "XHS_HISTORY_FILE", history)
    monkeypatch.setattr(xhs, "get_settings", lambda: settings)
    monkeypatch.setattr(xhs, "get_proxies_dict", lambda: {})
    monkeypatch.setattr(xhs, "lognormal_sleep", lambda **_: None)
    monkeypatch.setattr(xhs.time, "sleep", lambda _: None)

    client = object.__new__(xhs.XhsClient)
    client.get_headers = lambda: {}
    client.extract_note_id = lambda u: u
    client.get_note_detail = lambda note_id: dict(
        note_id=note_id, title="测试笔记", desc="正文", author={"nickname": "博主"},
        publish_time="2026-11-15 12:00:00", type="视频",
        video=source + "/video", images=[], lives=[]
    )
    monkeypatch.setattr(xhs, "XhsClient", lambda: client)
    xhs._download_tasks["t_html"] = {"status": "running", "completed": 0, "failed": 0, "skipped": 0, "results": []}
    xhs._do_xhs_download_thread("t_html", ["n1", "n2"], "")

    html_files = sorted(root.glob("*.html"))
    assert len(html_files) == 2
    assert all(p.with_suffix(".mp4").is_file() for p in html_files)


@pytest.mark.parametrize("save_bgm", [True, False])
def test_douyin_album_bgm_and_replay_folder(local_app, monkeypatch, settings, source, save_bgm):
    app = local_app
    monkeypatch.setattr(app.douyin, "get_settings", lambda: settings)
    settings["save_douyin_bgm"] = save_bgm
    settings["media_use_folders"] = True
    parsed = {
        "aweme_id": "7300000000000000055",
        "title": "图集测试",
        "type": "image",
        "urls": [source + "/1.jpeg"],
        "live_photo_urls": [""],
        "music_url": source + "/bgm.mp3",
        "nickname": "测试作者",
        "published": 1794724200,
    }
    app.douyin.download_media(parsed, app.root)
    bgm = next(app.root.rglob("bgm.mp3"), None)
    assert (bgm is not None and bgm.read_bytes().startswith(b"local-media-fixture:")) == save_bgm

    replay = {
        "aweme_id": "7300000000000000056",
        "title": "回放测试",
        "type": "video",
        "is_replay": True,
        "urls": [source + "/replay.mp4"],
        "nickname": "测试作者",
        "published": 1794724200,
    }
    app.douyin.download_media(replay, app.root)
    replay_file = next(app.root.rglob("*回放测试*.mp4"))
    assert replay_file.parent == app.root / "测试作者" / "回放"


def test_desktop_clipboard_caches_unchanged_change_count(monkeypatch):
    from backend.desktop_clipboard import DesktopClipboard
    calls = {"read": 0}

    def read_str(_):
        calls["read"] += 1
        return "https://v.douyin.com/demo/"

    board = SimpleNamespace(changeCount=lambda: 7, stringForType_=read_str)
    monkeypatch.setitem(sys.modules, "AppKit", SimpleNamespace(
        NSApplication=SimpleNamespace(sharedApplication=lambda: SimpleNamespace(isActive=lambda: True)),
        NSPasteboard=SimpleNamespace(generalPasteboard=lambda: board),
        NSPasteboardTypeString="public.utf8-plain-text",
    ))
    monkeypatch.setattr(sys, "platform", "darwin")
    bridge = DesktopClipboard("http://127.0.0.1:5200")
    bridge._window = SimpleNamespace(get_current_url=lambda: "http://127.0.0.1:5200/#dy_parse")

    r1 = bridge.read_download_links()
    r2 = bridge.read_download_links()
    assert r1["links"] == r2["links"] == [{"platform": "douyin", "url": "https://v.douyin.com/demo/"}]
    assert calls["read"] == 1
