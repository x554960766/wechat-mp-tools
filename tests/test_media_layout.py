"""Platform metadata -> real temporary media files, with no accounts or internet."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from urllib.request import urlopen

import pytest
from flask import Flask

from backend import media_output as output
from test_media_only_outputs import settings, source
from test_douyin_locations import local_app

PUBLISHED = 1794724200  # 2026-11-15 14:30:00 Asia/Shanghai.


@pytest.mark.parametrize("value", [PUBLISHED, str(PUBLISHED), PUBLISHED * 1000,
    "2026-11-15T06:30:00Z", "2026-11-15 14:30:00", "20261115143000"])
def test_source_time_is_shanghai(value):
    assert output.publication_stamp(value) == "20261115143000"


@pytest.mark.parametrize("value", [None, "", 0, "bad", True, "NaN", 1])
def test_unknown_time_is_honest_and_stable(value):
    assert output.publication_stamp(value) == "时间未知"


def test_concurrent_distinct_works_do_not_overwrite_and_retry_keeps_path(tmp_path, settings):
    root = tmp_path / "files"
    def allocate(number):
        return output.allocate_media_path(root, "fixture", str(number), "同名博主", PUBLISHED, "#舞蹈#纳西族")
    with ThreadPoolExecutor(max_workers=8) as pool:
        paths = list(pool.map(allocate, range(20)))
    assert len(set(paths)) == 20 and all(p.parent == root for p in paths)
    for number, path in enumerate(paths):
        path.write_bytes(str(number).encode())
        assert allocate(number) == path
    assert {p.read_bytes() for p in paths} == {str(i).encode() for i in range(20)}
    assert not list(root.glob("*.json"))


def test_layout_media_kind_and_missing_reservation_ownership(tmp_path, settings):
    root = tmp_path / "files"
    def allocate(identity, **kwargs):
        return output.allocate_media_path(root, "test", identity, "同名博主", None, "#舞蹈#纳西族", **kwargs)
    flat = allocate("post1")
    flat.unlink()  # Interrupted task or text-only selection retains its identity.
    other = allocate("post2")
    assert other != flat
    assert allocate("post1") == flat
    grouped = allocate("post1", use_folders=True)
    album = allocate("post1", album=True)
    assert grouped.parent == root / "同名博主" and album.is_dir()
    assert len({flat, other, grouped, album}) == 4
    assert "时间未知" in flat.name


def dy_detail(identity, source, *, image=False):
    detail = {"aweme_id": identity, "desc": "舞蹈训练。#零基础#跟练 https://example.invalid/share",
              "create_time": PUBLISHED, "author": {"nickname": "测试博主"},
              "video": {"play_addr": {"url_list": [source + "/video"]}}}
    if image:
        detail["images"] = [{"url_list": [source + "/image1"]}, {"url_list": [source + "/image2"]}]
    return detail


@pytest.mark.parametrize("folders", [False, True])
@pytest.mark.parametrize("image", [False, True])
def test_douyin_parser_real_writer_and_location(local_app, settings, source, folders, image):
    settings["media_use_folders"] = folders
    app = local_app
    parsed = app.douyin.DouyinClient.parse_media_info(dy_detail("7300000000000000001", source, image=image))
    assert parsed["published"] == PUBLISHED
    result = app.douyin.download_media(parsed, app.root)
    history = json.loads(app.douyin.HISTORY_FILE.read_text())
    path = Path(history[0]["path"])
    assert path.parent == (app.root / "测试博主" if folders else app.root)
    assert path.name.startswith("测试博主_20261115143000_舞蹈训练")
    assert result["location"]["available"]
    files = list(path.iterdir()) if image else [path]
    assert all(p.read_bytes().startswith(b"local-media-fixture:") for p in files)
    assert not list(app.root.rglob("*.txt")) and not list(app.root.rglob("*.json"))


def test_douyin_explicit_redownload_leaves_legacy_and_honors_toggle(local_app, settings, source):
    app = local_app
    identity = "7300000000000000001"
    old = app.root / "测试博主" / (identity + "_旧标题.mp4")
    old.parent.mkdir(); old.write_bytes(b"old-media")
    app.douyin.add_history_item("旧标题", "视频", old, 9, aweme_id=identity)
    parsed = app.douyin.DouyinClient.parse_media_info(dy_detail(identity, source))
    # Batch resume reports the old completed item without migrating it.
    assert app.douyin.download_media(parsed, app.root, skip_existing=True)["skipped"]
    # The explicit single-item re-download must allocate the new flat path.
    app.douyin.download_media(parsed, app.root)
    first = Path(json.loads(app.douyin.HISTORY_FILE.read_text())[0]["path"])
    assert first.parent == app.root and old.read_bytes() == b"old-media"
    settings["media_use_folders"] = True
    app.douyin.download_media(parsed, app.root)
    second = Path(json.loads(app.douyin.HISTORY_FILE.read_text())[0]["path"])
    assert second.parent == old.parent and second != old and first.is_file()


@pytest.mark.parametrize("folders", [False, True])
def test_douyin_collection_batch_keeps_layout_snapshot(local_app, monkeypatch, settings, source, folders):
    app = local_app
    settings["media_use_folders"] = folders
    items = [dy_detail(str(7300000000000000000 + i), source) for i in (1, 2)]
    paths = []
    def transfer(url, path):
        paths.append(path); path.write_bytes(urlopen(url).read())
        settings["media_use_folders"] = not folders
        return path.stat().st_size
    monkeypatch.setattr(app.douyin, "download_file", transfer)
    monkeypatch.setattr(app.douyin.time, "sleep", lambda _: None)
    app.douyin._run_batch_items_download_task(items, app.root, "我的收藏")
    assert len(paths) == 2
    assert all(p.parent == (app.root / "我的收藏" if folders else app.root) for p in paths)
    history = json.loads(app.douyin.HISTORY_FILE.read_text())
    assert history[0]["type"] == "批量" and Path(history[0]["path"]) == paths[0].parent
    assert all(Path(row["path"]).exists() for row in history)


@pytest.mark.parametrize("folders", [False, True])
@pytest.mark.parametrize("image", [False, True])
def test_kuaishou_nested_metadata_and_real_output(monkeypatch, tmp_path, settings, source, folders, image):
    from backend import kuaishou as ks
    settings["media_use_folders"] = folders
    root = tmp_path / "kuaishou"
    monkeypatch.setattr(ks, "HISTORY_FILE", tmp_path / "history.json")
    monkeypatch.setattr(ks, "get_proxies_dict", lambda: {})
    monkeypatch.setattr(ks, "report_proxy_status", lambda *a, **k: None)
    ks._task_cancel_event.clear()
    photo = {"id": "ks-work-1", "caption": "舞蹈训练 #跟练", "userName": "快手作者", "timestamp": PUBLISHED * 1000,
             "photoUrls": [{"url": source + "/video"}]}
    if image:
        photo.pop("photoUrls"); photo["imgUrls"] = [source + "/a", source + "/b"]
    parsed = ks.KuaishouClient.parse_media_info({"photo": photo})
    result = ks.download_media(parsed, root)
    path = Path(result["path"])
    assert path.parent == (root / "快手作者" if folders else root)
    assert path.name.startswith("快手作者_20261115143000_舞蹈训练")
    assert len([p for p in root.rglob("*") if p.is_file()]) == (2 if image else 1)


@pytest.mark.parametrize("value,expected", [(PUBLISHED * 1000, "2026-11-15 14:30:00"), (None, ""), ("broken", "")])
def test_xhs_actual_parser_never_uses_download_or_edit_time(monkeypatch, settings, value, expected):
    from backend import xiaohongshu as xhs
    monkeypatch.setattr(xhs, "get_settings", lambda: settings)
    client = object.__new__(xhs.XhsClient)
    note = {"title": "测试笔记", "desc": "说明", "time": value, "last_update_time": PUBLISHED * 1000,
            "user": {"nickname": "作者"}, "type": "normal", "imageList": []}
    parsed = client._parse_note_detail(note, "note-id")
    assert parsed["publish_time"] == expected
    assert parsed["timestamp"] == (PUBLISHED if expected else 0)


@pytest.mark.parametrize("folders", [False, True])
@pytest.mark.parametrize("async_route", [False, True])
def test_channels_routes_forward_author_time_identity(monkeypatch, tmp_path, settings, source, folders, async_route):
    from backend import channels
    settings["media_use_folders"] = folders
    monkeypatch.setattr(channels, "get_settings", lambda: settings)
    monkeypatch.setattr(channels, "CHANNELS_HISTORY_FILE", tmp_path / "history.json")
    class InlineThread:
        def __init__(self, target, args, **kwargs): self.target, self.args = target, args
        def start(self): self.target(*self.args)
    monkeypatch.setattr(channels.threading, "Thread", InlineThread)
    app = Flask(__name__); app.register_blueprint(channels.channels_bp)
    response = app.test_client().post("/api/channels/download/start" if async_route else "/api/channels/download",
        json={"url": source + "/channels", "description": "舞蹈训练 #跟练", "createtime": PUBLISHED,
              "author": "视频号作者", "work_id": "channels-one"})
    assert response.status_code == 200
    if async_route:
        task = channels._download_tasks[response.json["task_id"]]
        assert task["status"] == "success"
        result = task["result"]
    else:
        result = response.json
    root = Path(settings["download_dir"]) / "channels"
    path = Path(result["path"])
    assert path.parent == (root / "视频号作者" if folders else root)
    assert path.name.startswith("视频号作者_20261115143000_舞蹈训练")
    assert path.read_bytes().startswith(b"local-media-fixture:")


def test_channels_empty_response_fails_and_cleans_reservation(monkeypatch, tmp_path, settings):
    from backend import channels
    monkeypatch.setattr(channels, "get_settings", lambda: settings)
    response = SimpleNamespace(raise_for_status=lambda: None, headers={}, iter_content=lambda **kwargs: [])
    monkeypatch.setattr(channels.requests, "Session", lambda: SimpleNamespace(get=lambda *a, **k: response))
    channels._download_tasks["empty"] = {"cancel_event": threading.Event(), "status": "pending"}
    channels._do_async_download_video("empty", "https://fixture.invalid/empty", "空视频", PUBLISHED, None)
    assert channels._download_tasks["empty"]["status"] == "failed"
    assert not list(Path(settings["download_dir"]).rglob("*.mp4"))


@pytest.mark.parametrize("folders", [False, True])
@pytest.mark.parametrize("kind", ["music", "live"])
def test_other_douyin_media_entries_follow_selected_layout(local_app, settings, source, folders, kind):
    app = local_app; settings["media_use_folders"] = folders
    if kind == "music":
        app.douyin.download_music_file({"id": "music1", "title": "舞蹈音乐", "author": "测试作者",
            "create_time": PUBLISHED, "play_url": {"url_list": [source + "/music"]}}, app.root)
    else:
        app.douyin.download_live_stream({"room": {"id": "live1", "title": "舞蹈直播", "create_time": PUBLISHED,
            "stream_url": {"flv_pull_url": {"HD": source + "/live"}}}, "user": {"nickname": "测试作者"}}, app.root)
    files = [p for p in app.root.rglob("*") if p.is_file()]
    assert len(files) == 1 and files[0].name.startswith("测试作者_20261115143000_")
    assert (files[0].parent != app.root) == folders
    assert files[0].read_bytes().startswith(b"local-media-fixture:")


def test_channels_midstream_cancel_and_retry_reuses_name(monkeypatch, settings):
    from backend import channels
    monkeypatch.setattr(channels, "get_settings", lambda: settings)
    monkeypatch.setattr(channels, "CHANNELS_HISTORY_FILE", Path(settings["download_dir"]).parent / "history.json")
    event = threading.Event()
    def chunks(**kwargs):
        yield b"first"
        event.set()
        yield b"cancelled"
    response = SimpleNamespace(raise_for_status=lambda: None, headers={}, iter_content=chunks)
    monkeypatch.setattr(channels.requests, "Session", lambda: SimpleNamespace(get=lambda *a, **k: response))
    channels._download_tasks["cancel-mid"] = {"cancel_event": event, "status": "pending"}
    channels._do_async_download_video("cancel-mid", "https://fixture.invalid/video", "舞蹈", PUBLISHED, None, "作者", "post")
    root = Path(settings["download_dir"]) / "channels"
    assert channels._download_tasks["cancel-mid"]["status"] == "cancelled" and not list(root.glob("*.mp4"))
    event.clear(); response.iter_content = lambda **kwargs: [b"complete"]
    channels._do_async_download_video("cancel-mid", "https://fixture.invalid/video", "舞蹈", PUBLISHED, None, "作者", "post")
    assert channels._download_tasks["cancel-mid"]["status"] == "success"
    assert [p.name for p in root.iterdir()] == ["作者_20261115143000_舞蹈.mp4"]


@pytest.mark.parametrize("folders", [False, True])
def test_queue_layout_timestamp_and_flat_receipt_lookup(tmp_path, settings, folders):
    from test_douyin_queue import profile_queue, Client, post
    from backend.douyin_locations import lookup_locations
    item = post(7300000000000000001); item["create_time"] = PUBLISHED
    calls = []
    def transfer(url, path, ctx): calls.append(path); path.write_bytes(b"queue-media")
    queue, job = profile_queue(tmp_path, Client({0: ([item], 0, False)}), transfer, {"use_folders": folders})
    queue._run(job)
    root = tmp_path / "downloads"
    path = next(root.rglob("*.mp4"))
    assert (path.parent != root) == folders
    assert path.name.startswith("同名作者_20261115143000_")
    assert lookup_locations([item["aweme_id"]], [], root, tmp_path / "locations.json")[0][item["aweme_id"]]["available"]
    calls.clear(); queue._run(job); assert not calls
    assert not list(root.rglob("*.json")) and not list(root.rglob("*.txt"))
