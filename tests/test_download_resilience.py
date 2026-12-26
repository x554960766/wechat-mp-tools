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


if __name__ == "__main__":
    unittest.main()
