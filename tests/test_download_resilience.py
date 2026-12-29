import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from backend import articles, config, downloader


class DownloadResilienceTests(unittest.TestCase):
    def setUp(self):
        downloader._canonical_url_cache.clear()
        articles._review_info_cache.clear()
        articles._review_url_cache.clear()

    def test_mobile_headers_accept_encoding_depends_on_brotli_support(self):
        with patch.object(downloader, "_supports_brotli", return_value=False):
            headers = downloader.get_wechat_mobile_headers()
            self.assertEqual(headers["Accept-Encoding"], "gzip, deflate")

        with patch.object(downloader, "_supports_brotli", return_value=True):
            headers = downloader.get_wechat_mobile_headers()
            self.assertEqual(headers["Accept-Encoding"], "gzip, deflate, br")

    def test_resolve_review_info_preserves_short_url_over_long_doc_url(self):
        review_id = "MP_WXS_2940696320_fhXpymab9lsM6K_4LcyLAQ"
        long_url = "https://mp.weixin.qq.com/s?__biz=Mjk0MDY5NjMyMA==&mid=1&idx=1&sn=abc"
        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = {
            "review": {
                "createTime": 1700000000,
                "mpInfo": {
                    "originalId": "",
                    "doc_url": long_url,
                    "title": "测试标题",
                },
            }
        }
        mock_session = MagicMock()
        mock_session.get.return_value = mock_resp

        with patch.object(articles, "get_weread_session", return_value=mock_session):
            info = articles._resolve_review_info(review_id, {})

        self.assertEqual(info["doc_url"], "https://mp.weixin.qq.com/s/fhXpymab9lsM6K_4LcyLAQ")

    def test_resolve_canonical_short_url_retries_401_and_does_not_cache_long_url_failure(self):
        long_url = "https://mp.weixin.qq.com/s?__biz=Mjk0MDY5NjMyMA==&mid=1&idx=1&sn=abc"

        # 1) First call fails (500) -> must NOT cache the long URL failure
        resp_500 = MagicMock(status_code=500)
        mock_session = MagicMock()
        mock_session.post.return_value = resp_500

        with patch("backend.account_pool.borrow_weread_session", return_value=("acc1", "123", "tok1", {"vid": "123"})), \
             patch("backend.account_pool.get_weread_session", return_value=mock_session), \
             patch("backend.account_pool.account_pool") as mock_pool:
            resolved_fail = downloader.resolve_canonical_short_url(long_url)

        self.assertEqual(resolved_fail, long_url)
        self.assertNotIn(f"{long_url}::", downloader._canonical_url_cache)
        mock_pool.report.assert_not_called()

        # 2) Next call hits 401 -> refreshes account -> succeeds with short URL and caches it
        resp_401 = MagicMock(status_code=401)
        resp_200 = MagicMock(status_code=200)
        resp_200.json.return_value = {
            "reviewIds": [{"reviewId": "MP_WXS_2940696320_fhXpymab9lsM6K_4LcyLAQ"}]
        }
        mock_session.post.side_effect = [resp_401, resp_200]

        with patch("backend.account_pool.borrow_weread_session", side_effect=[
            ("acc1", "123", "expired_tok", {"vid": "123"}),
            ("acc1", "123", "fresh_tok", {"vid": "123"}),
        ]), \
             patch("backend.account_pool.get_weread_session", return_value=mock_session), \
             patch("backend.account_pool.account_pool") as mock_pool:
            resolved_ok = downloader.resolve_canonical_short_url(long_url)

        mock_pool.report.assert_called_once_with("acc1", status_code=401, expected_access_token="expired_tok")
        self.assertEqual(resolved_ok, "https://mp.weixin.qq.com/s/fhXpymab9lsM6K_4LcyLAQ")
        self.assertIn(f"{long_url}::", downloader._canonical_url_cache)

    def test_fetch_via_weread_content_uses_cookie_and_browser_user_agent(self):
        mock_resp = MagicMock(status_code=200, text='<div id="js_content"><p>hello</p></div>')
        mock_session = MagicMock()
        mock_session.get.return_value = mock_resp

        # Simulate sanitize_apk_headers() behavior where Cookie is stripped and UA is Dalvik
        apk_headers = {
            "User-Agent": "WeRead/10.2.2 Dalvik/2.1.0",
            "vid": "999",
            "accessToken": "secret_skey",
        }

        with patch("backend.account_pool.borrow_weread_session", return_value=("acc1", "999", "secret_skey", apk_headers)), \
             patch("backend.account_pool.get_weread_session", return_value=mock_session):
            html, ok = downloader.fetch_via_weread_content("MP_WXS_1_abc")

        self.assertTrue(ok)
        self.assertIn("js_content", html)
        mock_session.cookies.clear.assert_called_once()
        sent_headers = mock_session.get.call_args.kwargs["headers"]
        self.assertEqual(sent_headers["Cookie"], "wr_vid=999; wr_skey=secret_skey")
        self.assertNotIn("Dalvik", sent_headers["User-Agent"])
        self.assertEqual(sent_headers["User-Agent"], config.DEFAULT_HEADERS["User-Agent"])

    def test_fetch_wechat_article_html_falls_through_non_content_200_and_formats_lite_error(self):
        long_url = "https://mp.weixin.qq.com/s?__biz=Mjk0MDY5NjMyMA==&mid=1&idx=1&sn=abc"
        empty_200 = MagicMock(status_code=200, url=long_url)
        empty_200.content = b"<html><body><div>placeholder</div></body></html>"
        mock_client = MagicMock()
        mock_client.get.return_value = empty_200

        # 1) Falls through empty 200 to WeRead fallback when review_id is present
        with patch.object(downloader, "resolve_canonical_short_url", return_value=long_url), \
             patch.object(downloader, "get_proxies_dict", return_value=None), \
             patch.object(downloader, "get_data_client", return_value=mock_client), \
             patch.object(downloader, "fetch_via_weread_content", return_value=('<div id="js_content">ok</div>', True)) as mock_weread, \
             patch.object(downloader, "fetch_via_headless_browser") as mock_browser:
            html, _, err = downloader.fetch_wechat_article_html(long_url, review_id="MP_WXS_1_abc")

        self.assertEqual(err, "")
        self.assertIn("js_content", html)
        mock_weread.assert_called_once_with("MP_WXS_1_abc")
        mock_browser.assert_not_called()

        # 2) When WeRead doesn't recover and playwright is missing, returns actionable error
        with patch.object(downloader, "resolve_canonical_short_url", return_value=long_url), \
             patch.object(downloader, "get_proxies_dict", return_value=None), \
             patch.object(downloader, "get_data_client", return_value=mock_client), \
             patch.object(downloader, "fetch_via_headless_browser", return_value=("", "浏览器兜底抓取异常: No module named 'playwright'")):
            html, _, err = downloader.fetch_wechat_article_html(long_url)

        self.assertEqual(html, "")
        self.assertIn("页面缺少正文或未能完整解析", err)
        self.assertIn("INSTALL_BROWSERS=1", err)

    def test_do_batch_download_sanitizes_account_dir_logs_failure_and_handles_mkdir_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            history_file = tmp_path / "download_history.json"
            task_id = "batch_test_1"
            with articles._download_lock:
                articles._download_tasks[task_id] = {
                    "status": "running",
                    "total": 1,
                    "completed": 0,
                    "failed": 0,
                    "current": "",
                    "results": [],
                    "start_time": 0.0,
                }

            fake_settings = {
                "download_dir": str(tmp_path),
                "request_delay": 0.0,
                "max_retries": 1,
            }
            buf = io.StringIO()
            with patch.object(articles, "get_settings", return_value=fake_settings), \
                 patch.object(articles, "DOWNLOAD_HISTORY_FILE", history_file), \
                 patch("backend.downloader.download_single_article", return_value={"success": False, "error": "微信验证码拦截 (wappoc_appmsgcaptcha)"}), \
                 patch("backend.db.record_history", side_effect=RuntimeError("skip db")), \
                 redirect_stdout(buf):
                articles._do_batch_download(
                    task_id,
                    [{"title": "测试文章", "link": "https://mp.weixin.qq.com/s/fhXpymab9lsM6K_4LcyLAQ"}],
                    "../bad/name:1",
                )

            with articles._download_lock:
                task = articles._download_tasks.pop(task_id)

            self.assertEqual(task["status"], "completed")
            self.assertEqual(task["failed"], 1)
            self.assertEqual(task["results"][0]["error"], "微信验证码拦截 (wappoc_appmsgcaptcha)")
            self.assertTrue((tmp_path / "_bad_name_1").is_dir())
            self.assertIn("最终下载失败", buf.getvalue())
            self.assertIn("wappoc_appmsgcaptcha", buf.getvalue())

            # Verify mkdir PermissionError is caught inside try and marks task failed
            task_id_err = "batch_test_2"
            with articles._download_lock:
                articles._download_tasks[task_id_err] = {
                    "status": "running",
                    "total": 1,
                    "completed": 0,
                    "failed": 0,
                    "current": "",
                    "results": [],
                    "start_time": 0.0,
                }
            with patch.object(articles, "get_settings", return_value=fake_settings), \
                 patch.object(articles, "DOWNLOAD_HISTORY_FILE", history_file), \
                 patch.object(Path, "mkdir", side_effect=PermissionError("Read-only file system")):
                articles._do_batch_download(
                    task_id_err,
                    [{"title": "测试文章", "link": "https://mp.weixin.qq.com/s/fhXpymab9lsM6K_4LcyLAQ"}],
                    "normal_acc",
                )

            with articles._download_lock:
                task_err = articles._download_tasks.pop(task_id_err)

            self.assertEqual(task_err["status"], "failed")
            self.assertIn("Read-only file system", task_err["stop_reason"])

    def test_get_settings_falls_back_to_output_dir_in_docker_for_foreign_path(self):
        foreign_settings = {"download_dir": "/Users/nonexistent_user/wechat/articles_full"}
        with patch.object(config, "load_json", return_value=foreign_settings), \
             patch.dict(os.environ, {"DOWNLOAD_DIR": ""}, clear=False), \
             patch("os.path.exists", side_effect=lambda p: p == "/.dockerenv"):
            settings = config.get_settings()

        self.assertEqual(settings["download_dir"], str(config.OUTPUT_DIR))

    def test_issue66_sanitize_windows_trailing_dots_and_reserved_names(self):
        # Exact title pattern from GitHub issue #66
        raw_title = "实测GPT-6.3 Astra，抱歉，这次我真的眩晕瘫坐了..."
        safe = downloader.sanitize(raw_title)
        self.assertEqual(safe, "实测GPT-6.3 Astra，抱歉，这次我真的眩晕瘫坐了")
        self.assertFalse(safe.endswith((".", " ", "_")))

        # Trailing dots exposed by truncation
        trunc = downloader.sanitize("a" * 58 + "...")
        self.assertEqual(trunc, "a" * 58)

        # Edge cases: all dots/spaces, leading dots, control chars, Windows reserved names
        self.assertEqual(downloader.sanitize("..."), "article")
        self.assertEqual(downloader.sanitize("  .foo. . "), "foo")
        self.assertEqual(downloader.sanitize("a\x00b\nb"), "a_b_b")
        self.assertEqual(downloader.sanitize("CON"), "_CON")
        self.assertEqual(downloader.sanitize("nul.txt"), "_nul.txt")

        # _build_article_file_base also guards trailing dots/spaces
        self.assertEqual(
            downloader._build_article_file_base("标题...", 0, False),
            "标题",
        )
        self.assertTrue(
            downloader._build_article_file_base("标题...", 1797580000, True).startswith("标题_2026-")
        )

        # _safe_account_dirname strips trailing dots, spaces, control chars and reserved names
        self.assertEqual(articles._safe_account_dirname("测试号... "), "测试号")
        self.assertEqual(articles._safe_account_dirname("AUX"), "_AUX")

    def test_issue66_real_requests_response_499_not_reported_as_no_response(self):
        import requests

        resp_499 = requests.Response()
        resp_499.status_code = 499
        resp_499._content = b'{"errcode":-2014,"errmsg":"freq limit"}'
        resp_499.headers["Content-Type"] = "application/json"
        # Confirm the exact requests quirk: bool(Response(499)) is False
        self.assertFalse(bool(resp_499))

        session = MagicMock()
        session.get.return_value = resp_499
        with patch.object(articles, "MP_CHAPTERS_CACHE", {}), \
             patch.object(articles, "get_weread_session", return_value=session), \
             patch.object(articles, "borrow_weread_session", return_value=("acc1", "vid1", "tok1", {})), \
             patch.object(articles.account_pool, "has_other_active_account", return_value=False), \
             patch.object(articles.account_pool, "report"), \
             patch("backend.weread_signer.pace_weread_request"), \
             patch("backend.weread_signer.mark_rate_limited", return_value=15), \
             patch("backend.waterwall.detect_waterwall", return_value=None), \
             patch("backend.waterwall.record_failure"), \
             patch("backend.waterwall.WATERWALL", {"active": False}), \
             patch("backend.articles.time.sleep"):
            with self.assertRaises(RuntimeError) as ctx:
                articles._fetch_articles_page("MP_WXS_1001", 0, 20, allow_cover_fallback=False)

        msg = str(ctx.exception)
        self.assertIn("499", msg)
        self.assertIn("-2014", msg)
        self.assertNotIn("无响应", msg)

    def test_issue66_fetch_articles_page_retries_transient_502(self):
        import requests

        resp_502 = requests.Response()
        resp_502.status_code = 502
        resp_502._content = b"Bad Gateway"

        resp_200 = requests.Response()
        resp_200.status_code = 200
        resp_200._content = b'{"data":[{"reviewId":"123_1","mpInfo":{"title":"ok","doc_url":"https://mp.weixin.qq.com/s/abc123","createTime":1797580000}}],"hasMore":false}'
        resp_200.headers["Content-Type"] = "application/json"

        session = MagicMock()
        session.get.side_effect = [resp_502, resp_200]
        with patch.object(articles, "MP_CHAPTERS_CACHE", {}), \
             patch.object(articles, "get_weread_session", return_value=session), \
             patch.object(articles, "borrow_weread_session", return_value=("acc1", "vid1", "tok1", {})), \
             patch.object(articles, "_resolve_review_info", return_value={
                 "title": "ok",
                 "doc_url": "https://mp.weixin.qq.com/s/abc123",
                 "create_time": 1797580000,
             }), \
             patch("backend.weread_signer.pace_weread_request"), \
             patch("backend.waterwall.detect_waterwall", return_value=None), \
             patch("backend.waterwall.WATERWALL", {"active": False}), \
             patch("backend.articles.sleep_backoff"):
            arts, _, can_continue = articles._fetch_articles_page("MP_WXS_1001", 0, 20, allow_cover_fallback=False)

        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(len(arts), 1)
        self.assertFalse(can_continue)

    def test_issue66_range_download_preserves_partial_progress_and_uses_cache_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            history_file = tmp_path / "download_history.json"
            fake_settings = {
                "download_dir": str(tmp_path),
                "request_delay": 0.0,
                "max_retries": 1,
            }

            # Fast virtual clock so cancelable backoff waits complete instantly
            clock = [1000.0]

            def _fake_sleep(sec):
                clock[0] += float(sec or 0.0)

            # Case 1: Page 1 succeeds, page 2 fails after retries -> keeps progress as completed
            tid1 = "range_partial_1"
            with articles._download_lock:
                articles._download_tasks[tid1] = {
                    "status": "running", "total": 0, "completed": 0, "failed": 0,
                    "scanned": 0, "current": "", "results": [], "start_time": 0.0,
                    "cancel_requested": False, "stop_reason": "",
                }
            page1 = [{"title": "第1篇", "link": "https://mp.weixin.qq.com/s/test1", "update_time": 1797580000}]
            with patch.object(articles, "get_settings", return_value=fake_settings), \
                 patch.object(articles, "DOWNLOAD_HISTORY_FILE", history_file), \
                 patch.object(articles, "_fetch_articles_page", side_effect=[
                     (page1, 2, True),
                     RuntimeError("mp/chapters 请求无响应"),
                     RuntimeError("mp/chapters 请求无响应"),
                     RuntimeError("mp/chapters 请求无响应"),
                 ]) as fetch_mock, \
                 patch.object(articles, "_download_article_into_task") as dl_mock, \
                 patch("backend.waterwall.is_waterwall_active", return_value=False), \
                 patch("backend.articles.time.time", side_effect=lambda: clock[0]), \
                 patch("backend.articles.time.sleep", side_effect=_fake_sleep), \
                 patch("backend.articles.sleep_throttled"):
                articles._do_range_download(tid1, "MP_WXS_1", "测试号", 1797500000, 1797600000, "", 10)

            with articles._download_lock:
                t1 = articles._download_tasks.pop(tid1)
            self.assertEqual(t1["status"], "completed")
            self.assertEqual(t1["scanned"], 1)
            self.assertIn("已保留前 1 篇进度", t1["stop_reason"])
            self.assertEqual(dl_mock.call_count, 1)
            self.assertEqual(fetch_mock.call_count, 4)

            # Case 2: Page 1 fails -> falls back to local article list cache
            tid2 = "range_cache_2"
            with articles._download_lock:
                articles._download_tasks[tid2] = {
                    "status": "running", "total": 0, "completed": 0, "failed": 0,
                    "scanned": 0, "current": "", "results": [], "start_time": 0.0,
                    "cancel_requested": False, "stop_reason": "",
                }
            cached_payload = {
                "articles": [{"title": "缓存文章", "link": "https://mp.weixin.qq.com/s/cache1", "update_time": 1797580000}]
            }
            with patch.object(articles, "get_settings", return_value=fake_settings), \
                 patch.object(articles, "DOWNLOAD_HISTORY_FILE", history_file), \
                 patch.object(articles, "_fetch_articles_page", side_effect=RuntimeError("mp/chapters 请求无响应")), \
                 patch.object(articles, "get_article_list_cache", return_value=cached_payload), \
                 patch.object(articles, "_download_article_into_task") as dl_mock2, \
                 patch("backend.waterwall.is_waterwall_active", return_value=False), \
                 patch("backend.articles.time.time", side_effect=lambda: clock[0]), \
                 patch("backend.articles.time.sleep", side_effect=_fake_sleep), \
                 patch("backend.articles.sleep_throttled"):
                articles._do_range_download(tid2, "MP_WXS_1", "测试号", 1797500000, 1797600000, "", 10)

            with articles._download_lock:
                t2 = articles._download_tasks.pop(tid2)
            self.assertEqual(t2["status"], "completed")
            self.assertEqual(t2["scanned"], 1)
            self.assertIn("已降级使用本地缓存列表", t2["stop_reason"])
            self.assertEqual(dl_mock2.call_count, 1)

    def test_cross_platform_sanitizers_macos_utf8_limit_and_open_folder_safety(self):
        import unicodedata
        from flask import Flask
        from backend import bilibili, douyin, kuaishou, media_output, xiaohongshu

        # 60 emojis = 240 UTF-8 bytes -> must clamp <= 180 bytes so macOS APFS 255-byte limit is safe
        emoji_60 = "🎉" * 60
        for fn in (
            downloader.sanitize,
            articles._safe_account_dirname,
            bilibili.clean_filename,
            kuaishou.clean_filename,
            xiaohongshu.clean_filename,
            douyin.clean_filename,
        ):
            out = fn(emoji_60)
            self.assertLessEqual(len(out.encode("utf-8")), 180)
            self.assertTrue(out)

        # NFD -> NFC normalization (macOS paste compatibility)
        nfd = unicodedata.normalize("NFD", "café...")
        self.assertEqual(downloader.sanitize(nfd), unicodedata.normalize("NFC", "café"))

        # Platform-specific sanitizer contracts preserved
        self.assertEqual(bilibili.clean_filename("标题... "), "标题")
        self.assertEqual(bilibili.clean_filename("CON.mp4"), "_CON.mp4")
        self.assertEqual(kuaishou.clean_filename("作品...\x00"), "作品")
        self.assertEqual(kuaishou.clean_filename("AUX"), "_AUX")
        self.assertEqual(xiaohongshu.clean_filename(""), "")
        self.assertEqual(xiaohongshu.clean_filename("..."), "")
        self.assertEqual(xiaohongshu.clean_filename("你好 世界..."), "你好_世界")
        self.assertEqual(douyin.clean_filename("a  b..."), "a  b")
        self.assertEqual(douyin.clean_filename("NUL"), "_NUL")
        self.assertEqual(media_output.clean_component("CON.txt"), "_CON.txt")
        self.assertEqual(media_output.media_stem("id", "标题..."), "id_标题")

        # Real macOS filesystem creation check with sanitized emoji + ellipsis title
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            safe_dir = downloader.sanitize("实测GPT-6.3 Astra，抱歉，这次我真的眩晕瘫坐了...")
            file_base = downloader._build_article_file_base(safe_dir, 1797580000, True)
            media_dir = base / file_base / "media"
            media_dir.mkdir(parents=True, exist_ok=True)
            self.assertTrue(media_dir.is_dir())

            # open_folder sanitizes account name and ignores path traversal
            app = Flask(__name__)
            app.register_blueprint(articles.articles_bp)
            client = app.test_client()
            with patch.object(articles, "get_settings", return_value={"download_dir": str(base)}), \
                 patch.object(articles, "desktop_available", return_value=True), \
                 patch.object(articles.sys, "platform", "darwin"), \
                 patch.object(articles.subprocess, "run") as run_mock:
                r1 = client.post("/api/articles/open-folder", json={"account": "卡兹克..."})
                self.assertEqual(r1.status_code, 200)
                self.assertEqual(run_mock.call_args[0][0], ["open", str((base / "卡兹克").resolve())])

                r2 = client.post("/api/articles/open-folder", json={"account": "../../outside"})
                self.assertEqual(r2.status_code, 200)
                opened = Path(run_mock.call_args[0][0][1]).resolve()
                self.assertTrue(opened.is_relative_to(base.resolve()))


if __name__ == "__main__":
    unittest.main()
