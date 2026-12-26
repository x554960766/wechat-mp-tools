import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from backend import articles as articles_module
from backend import config as config_module
from backend import db as db_module
from backend import downloader as downloader_module
from backend import rss_scheduler as rss_module
from backend import xiaohongshu as xhs_module


def _fake_resp(status_code=200, json_data=None, text="", headers=None, url=""):
    r = MagicMock()
    r.status_code = status_code
    r.text = text if text else (json.dumps(json_data, ensure_ascii=False) if json_data is not None else "")
    r.headers = headers or {}
    r.url = url
    r.json.return_value = json_data if json_data is not None else {}
    return r


def test_xhs_resolve_short_link_keeps_target_before_login_redirect(monkeypatch):
    client = xhs_module.XhsClient()
    target = "https://www.xiaohongshu.com/discovery/item/6b0ae163000000001603c6b3?xsec_token=abc="
    r = _fake_resp(302, headers={"location": target})
    monkeypatch.setattr(xhs_module.curl_requests, "get", lambda *a, **kw: r)
    links = client.extract_links("别搞我了 https://xhslink.com/o/66E9Xmcd6ad 存下这段话")
    assert links == [target]

    # Also recovers redirectPath when /login?redirectPath=... is returned directly
    encoded = "https://www.xiaohongshu.com/login?redirectPath=https%3A%2F%2Fwww.xiaohongshu.com%2Fdiscovery%2Fitem%2F6b0ae163000000001603c6b3%3Fxsec_token%3Dabc%3D"
    r2 = _fake_resp(200, headers={}, url=encoded)
    monkeypatch.setattr(xhs_module.curl_requests, "get", lambda *a, **kw: r2)
    assert client.resolve_short_link("https://xhslink.com/o/test") == target


def test_xhs_stream_prefers_audio_even_with_volume_zero(monkeypatch):
    monkeypatch.setattr(xhs_module, "get_settings", lambda: {"xhs_image_format": "png", "xhs_download_live": False})
    note = {
        "noteId": "n1",
        "title": "音频测试",
        "type": "video",
        "time": 1797500000000,
        "user": {"userId": "u1", "nickname": "测试号"},
        "video": {
            "media": {
                "stream": {
                    "h265": [
                        {
                            "streamType": 537,
                            "videoCodec": "hevc",
                            "width": 1080,
                            "height": 1920,
                            "size": 9999999,
                            "masterUrl": "https://cdn.example/no_audio_1080.mp4",
                        },
                        {
                            "streamType": 520,
                            "videoCodec": "hevc",
                            "audioCodec": "aac",
                            "audioBitrate": 96000,
                            "audioChannels": 2,
                            "volume": 0,
                            "width": 720,
                            "height": 1280,
                            "size": 2000000,
                            "masterUrl": "https://cdn.example/with_audio_720.mp4",
                        },
                    ]
                }
            }
        },
    }
    detail = xhs_module.XhsClient()._parse_note_detail(note, note_id="n1")
    assert detail["video_candidates"][0] == "https://cdn.example/with_audio_720.mp4"


def test_xhs_download_skips_silent_candidate_for_audio_stream(tmp_path, monkeypatch):
    monkeypatch.setattr(xhs_module, "XHS_DIR", tmp_path)
    monkeypatch.setattr(xhs_module, "XHS_HISTORY_FILE", tmp_path / "xhs_history.json")
    monkeypatch.setattr(xhs_module, "get_settings", lambda: {"xhs_image_format": "png", "media_use_folders": False})
    monkeypatch.setattr(xhs_module, "_download_tasks", {"t1": {"status": "running", "completed": 0, "failed": 0, "skipped": 0, "results": []}})

    fake_detail = {
        "note_id": "n_audio",
        "note_url": "https://www.xiaohongshu.com/explore/n_audio",
        "title": "音轨回退测试",
        "desc": "",
        "type": "视频",
        "tags": [],
        "author": {"user_id": "u1", "nickname": "作者", "avatar": "", "url": ""},
        "stats": {},
        "publish_time": "2026-12-25 10:00:00",
        "timestamp": 1798164000,
        "images": [],
        "lives": [],
        "video": "https://cdn.example/silent.mp4",
        "video_candidates": ["https://cdn.example/silent.mp4", "https://cdn.example/audio.mp4"],
        "video_watermarked": False,
        "cover": "",
    }

    def fake_dl(url, path):
        Path(path).write_bytes(b"SILENT" if "silent" in url else b"WITHAUDIO")
        return Path(path).stat().st_size

    def fake_probe(path):
        return Path(path).read_bytes() == b"WITHAUDIO"

    monkeypatch.setattr(xhs_module.XhsClient, "get_note_detail", lambda self, url: fake_detail)
    monkeypatch.setattr(xhs_module.XhsClient, "download_file", lambda self, url, p: fake_dl(url, p))
    monkeypatch.setattr(xhs_module, "_probe_video_audio", fake_probe)

    xhs_module._do_xhs_download_thread("t1", ["https://www.xiaohongshu.com/explore/n_audio"], "")

    task = xhs_module._download_tasks["t1"]
    assert task["completed"] == 1
    assert task["results"][0]["has_audio"] is True
    saved_path = Path(task["results"][0]["path"])
    assert saved_path.read_bytes() == b"WITHAUDIO"
    assert not saved_path.with_name(saved_path.stem + ".silent.tmp" + saved_path.suffix).exists()


def test_mp_publish_time_ct_zero_fallback_docs_and_naming_option(tmp_path, monkeypatch):
    # 2026-12-18 17:37 Asia/Shanghai (UTC+8 -> 09:37 UTC)
    expected_ts = 1797586620
    html_zero_ct = """<!DOCTYPE html>
<html><head>
  <meta property="og:title" content="盘后复盘" />
  <meta property="og:description" content="摘要" />
  <script>var ct = "0"; var nickname = "数据方向V"; var author = "数据君";</script>
</head><body>
  <div id="js_content"><p>正文内容</p></div>
</body></html>"""

    base_settings = {
        "save_html": True,
        "auto_save_images": False,
        "save_markdown": True,
        "save_pdf": False,
        "auto_save_videos": False,
        "save_text": True,
        "save_raw_html": True,
        "save_data_json": True,
        "mp_filename_include_time": True,
    }
    monkeypatch.setattr(downloader_module, "get_settings", lambda: dict(base_settings))
    monkeypatch.setattr(downloader_module, "get_proxies_dict", lambda: None)
    monkeypatch.setattr(downloader_module, "report_proxy_status", lambda *a, **kw: None)
    monkeypatch.setattr(downloader_module, "fetch_wechat_article_html", lambda url, review_id="": (html_zero_ct, url, ""))

    out_dir = tmp_path / "数据方向V"
    res = downloader_module.download_single_article(
        "https://mp.weixin.qq.com/s/testtime000000001",
        out_dir,
        "盘后复盘",
        publish_time_hint=expected_ts,
    )
    assert res["success"] is True
    assert res["publish_time"] == expected_ts
    assert res["title"] == "盘后复盘"

    art_dir = Path(res["path"])
    assert art_dir.name == "盘后复盘_2026-12-18_1737"
    assert (art_dir / "盘后复盘_2026-12-18_1737.html").is_file()
    assert (art_dir / "盘后复盘_2026-12-18_1737_raw.html").is_file()
    assert (art_dir / "盘后复盘_2026-12-18_1737.md").is_file()
    assert "2026-12-18 17:37" in (art_dir / "盘后复盘_2026-12-18_1737.html").read_text(encoding="utf-8")
    assert "2026-12-18 17:37" in (art_dir / "盘后复盘_2026-12-18_1737_raw.html").read_text(encoding="utf-8")
    assert "2026年12月18日 17:37" in (art_dir / "盘后复盘_2026-12-18_1737.md").read_text(encoding="utf-8")
    assert "2026-12-18 17:37" in (art_dir / "content.txt").read_text(encoding="utf-8")
    meta = json.loads((art_dir / "metadata.json").read_text(encoding="utf-8"))
    assert meta["publish_time"] == expected_ts
    assert meta["publish_time_str"] == "2026-12-18 17:37"
    assert meta["html_file"] == "盘后复盘_2026-12-18_1737.html"
    assert meta["markdown_file"] == "盘后复盘_2026-12-18_1737.md"

    # Default setting keeps legacy title-only naming
    assert config_module.DEFAULT_SETTINGS["mp_filename_include_time"] is False


def test_is_article_downloaded_ignores_title_when_links_differ(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    hist_file = tmp_path / "download_history.json"
    art_dir = tmp_path / "art1"
    art_dir.mkdir()

    monkeypatch.setattr(config_module, "APP_SETTINGS_FILE", tmp_path / "settings.json")
    (tmp_path / "settings.json").write_text(json.dumps({"db_type": "sqlite", "db_sqlite_path": str(db_file)}), encoding="utf-8")
    monkeypatch.setattr(db_module, "DOWNLOAD_HISTORY_FILE", hist_file)
    hist_file.write_text(json.dumps([{
        "title": "盘中快讯",
        "account": "测试号",
        "link": "https://mp.weixin.qq.com/s/shortlink11111111",
        "path": str(art_dir),
        "success": True,
    }], ensure_ascii=False), encoding="utf-8")
    assert db_module.init_db() is True

    # Same link -> True; same title + different link -> False
    ok1, _ = db_module.is_article_downloaded("测试号", "https://mp.weixin.qq.com/s/shortlink11111111", "盘中快讯")
    ok2, _ = db_module.is_article_downloaded("测试号", "https://mp.weixin.qq.com/s/shortlink22222222", "盘中快讯")
    ok3, _ = db_module.is_article_downloaded("测试号", "", "盘中快讯")
    assert ok1 is True
    assert ok2 is False
    assert ok3 is True


def test_fetch_articles_page_bypass_cache_no_empty_cache_and_title_backfill():
    with articles_module._MP_CACHE_LOCK:
        articles_module.MP_CHAPTERS_CACHE.clear()
    with articles_module._review_cache_lock:
        articles_module._review_info_cache.clear()

    articles_module.set_cached_chapters("MP_WXS_9001", 0, 0, {"data": [{"reviewId": "stale"}]}, count=10)
    session = MagicMock()
    session.get.side_effect = [
        _fake_resp(200, {"data": []}),  # empty unsettled page should NOT poison cache
        _fake_resp(200, {"data": [{"reviewId": "MP_WXS_9001_aaaaaaaaaaaaaaa1", "createTime": 1797500000, "mpInfo": {}}]}),
    ]

    with patch.object(articles_module, "get_weread_session", return_value=session), \
         patch.object(articles_module, "borrow_weread_session", return_value=("acc1", "vid1", "tok1", {})), \
         patch.object(articles_module.account_pool, "report"), \
         patch.object(articles_module, "_resolve_review_info", return_value={
             "doc_url": "https://mp.weixin.qq.com/s/aaaaaaaaaaaaaaa1",
             "create_time": 1797500000,
             "title": "补全的标题",
             "is_original": False,
         }), \
         patch("backend.weread_signer.pace_weread_request"), \
         patch("backend.waterwall.detect_waterwall", return_value=None), \
         patch("backend.waterwall.WATERWALL", {"active": False}):
        arts_empty, _, _ = articles_module._fetch_articles_page("MP_WXS_9001", 0, 10, allow_cover_fallback=False, bypass_cache=True)
        assert arts_empty == []
        # Empty response did not overwrite cache with empty list
        assert articles_module.get_cached_chapters("MP_WXS_9001", 0, 0, count=10)["data"][0]["reviewId"] == "stale"

        arts_filled, _, _ = articles_module._fetch_articles_page("MP_WXS_9001", 0, 10, allow_cover_fallback=False, bypass_cache=True)
        assert len(arts_filled) == 1
        assert arts_filled[0]["title"] == "补全的标题"


def test_rss_scheduler_same_title_legacy_history_syncs_cache_and_flags_partial_fail(tmp_path, monkeypatch):
    subs_file = tmp_path / "rss_subscriptions.json"
    arts_file = tmp_path / "rss_articles.json"
    log_file = tmp_path / "rss_upload_log.json"
    hist_file = tmp_path / "download_history.json"
    settings_file = tmp_path / "settings.json"
    out_dir = tmp_path / "articles_full"
    out_dir.mkdir()

    subs_file.write_text("[]", encoding="utf-8")
    arts_file.write_text("{}", encoding="utf-8")
    log_file.write_text("[]", encoding="utf-8")
    # Legacy long-URL article with same title "快讯" must NOT block today's short-URL posts
    hist_file.write_text(json.dumps([{
        "title": "快讯",
        "account": "多更号",
        "link": "https://mp.weixin.qq.com/s?__biz=MzAw&mid=1&idx=1&sn=legacy1",
        "success": True,
        "publish_time": 1790000000,
    }], ensure_ascii=False), encoding="utf-8")
    settings_file.write_text(json.dumps({
        "download_dir": str(out_dir),
        "request_delay": 0.1,
        "max_retries": 1,
        "rss_upload_enabled": False,
        "rss_start_hour": 0,
        "rss_end_hour": 24,
    }), encoding="utf-8")

    monkeypatch.setattr(rss_module, "RSS_SUBSCRIPTIONS_FILE", subs_file)
    monkeypatch.setattr(rss_module, "RSS_ARTICLES_FILE", arts_file)
    monkeypatch.setattr(rss_module, "RSS_UPLOAD_LOG_FILE", log_file)
    monkeypatch.setattr(config_module, "DOWNLOAD_HISTORY_FILE", hist_file)
    monkeypatch.setattr(config_module, "APP_SETTINGS_FILE", settings_file)
    monkeypatch.setattr(config_module, "OUTPUT_DIR", out_dir)
    monkeypatch.setattr("backend.rss_scheduler.time.sleep", lambda *_: None)
    monkeypatch.setattr("backend.request_profile.sleep_throttled", lambda *a, **k: None)

    sched = rss_module.RssScheduler()
    sub = sched.subscribe("fake_3posts", nickname="多更号", interval_minutes=60)

    page_items = [
        {"id": "r3", "title": "快讯", "link": "https://mp.weixin.qq.com/s/post333333333333", "update_time": 1797580000},
        {"id": "r2", "title": "快讯", "link": "https://mp.weixin.qq.com/s/post222222222222", "update_time": 1797572800},
        {"id": "r1", "title": "快讯", "link": "https://mp.weixin.qq.com/s/post111111111111", "update_time": 1797565600},
    ]

    fetch_mock = MagicMock(return_value=(page_items, 3, 0))
    merge_mock = MagicMock(return_value=3)
    seen_hints = []

    def fake_dl(url, target_dir, title_hint="", review_id="", publish_time_hint=0):
        seen_hints.append((url, publish_time_hint))
        if "post333" in url:
            return {"success": False, "error": "微信验证码拦截", "is_permanent": False}
        return {"success": True, "title": title_hint, "path": str(target_dir), "publish_time": publish_time_hint}

    monkeypatch.setattr(articles_module, "_fetch_articles_page", fetch_mock)
    monkeypatch.setattr(articles_module, "merge_articles_into_list_cache", merge_mock)
    monkeypatch.setattr("backend.downloader.download_single_article", fake_dl)

    before = 1800000000.0
    monkeypatch.setattr("backend.rss_scheduler.time.time", lambda: before)

    sched._fetch_for_account(sub)

    assert fetch_mock.call_args.kwargs["bypass_cache"] is True
    assert merge_mock.called
    assert len(seen_hints) == 3
    assert len(sched.get_articles("多更号")) == 2
    updated = sched.get_subscription("fake_3posts")
    assert "1 篇新文章下载失败" in (updated["last_error"] or "")
    assert 3 * 60 <= updated["next_fetch_time"] - before <= 10 * 60


def test_account_pool_acquire_proactively_refreshes_stale_active_account(tmp_path, monkeypatch):
    import backend.account_pool as pool_mod

    pool_file = tmp_path / "account_pool.json"
    monkeypatch.setattr(pool_mod, "ACCOUNT_POOL_FILE", pool_file)
    pool_file.write_text(json.dumps([{
        "id": "acc_stale",
        "vid": "1001",
        "accessToken": "old_tok",
        "token": "old_tok",
        "refreshToken": "rf_tok",
        "refreshTokenExpired": False,
        "status": "active",
        "failures": 0,
        "refreshedAt": 1000.0,
        "last_used": 1000.0,
    }]), encoding="utf-8")

    pool = pool_mod.AccountPool()
    refreshed = []

    def fake_refresh(acc, **kw):
        refreshed.append(acc["id"])
        acc["accessToken"] = "new_tok"
        acc["token"] = "new_tok"
        acc["refreshedAt"] = 1800000000.0
        return True

    monkeypatch.setattr(pool, "_refresh_account_locked", fake_refresh)
    monkeypatch.setattr(pool_mod, "get_rate_limit_status", lambda: (False, 0))
    monkeypatch.setattr("backend.waterwall.is_waterwall_active", lambda: False)

    acc = pool.acquire()
    assert refreshed == ["acc_stale"]
    assert acc["accessToken"] == "new_tok"
    saved = json.loads(pool_file.read_text(encoding="utf-8"))
    assert saved[0]["accessToken"] == "new_tok"


def test_fetch_via_weread_content_retries_401():
    session = MagicMock()
    session.get.side_effect = [
        _fake_resp(401, text="unauthorized"),
        _fake_resp(200, text='<div id="js_content"><p>ok</p></div>'),
    ]
    with patch("backend.account_pool.borrow_weread_session", side_effect=[
        ("acc1", "111", "expired_tok", {"vid": "111", "accessToken": "expired_tok"}),
        ("acc1", "111", "fresh_tok", {"vid": "111", "accessToken": "fresh_tok"}),
    ]), \
         patch("backend.account_pool.get_weread_session", return_value=session), \
         patch("backend.account_pool.account_pool") as mock_pool:
        html, ok = downloader_module.fetch_via_weread_content("MP_WXS_1_abc")

    assert ok is True
    assert "js_content" in html
    mock_pool.report.assert_called_once_with("acc1", status_code=401, expected_access_token="expired_tok")


def test_resolve_review_info_retries_401():
    rid = "MP_WXS_1001_401retry00000001"
    with articles_module._review_cache_lock:
        articles_module._review_info_cache.pop(rid, None)

    session = MagicMock()
    session.get.side_effect = [
        _fake_resp(401, {"errcode": -2012, "errmsg": "登录超时"}),
        _fake_resp(200, {"review": {"createTime": 1797586620, "mpInfo": {"title": "续期成功"}}}),
    ]
    with patch.object(articles_module, "get_weread_session", return_value=session), \
         patch.object(articles_module, "borrow_weread_session", return_value=("acc1", "111", "fresh_tok", {"vid": "111", "accessToken": "fresh_tok"})), \
         patch.object(articles_module.account_pool, "report") as mock_report:
        info = articles_module._resolve_review_info(rid, {"vid": "111", "accessToken": "expired_tok"}, account_id="acc1")

    assert info["title"] == "续期成功"
    assert info["create_time"] == 1797586620
    mock_report.assert_called_once_with("acc1", status_code=401, expected_access_token="expired_tok")

