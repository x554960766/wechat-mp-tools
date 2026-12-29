import datetime
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from backend import accounts as accounts_module
from backend import articles as articles_module
from backend import config as config_module
from backend import rss_scheduler as rss_module
from backend.rss_scheduler import RssScheduler


@pytest.fixture()
def isolated_rss(monkeypatch, tmp_path):
    """Create an isolated RssScheduler and temp config/history/articles files."""
    subs_file = tmp_path / "rss_subscriptions.json"
    arts_file = tmp_path / "rss_articles.json"
    log_file = tmp_path / "rss_upload_log.json"
    history_file = tmp_path / "download_history.json"
    accounts_file = tmp_path / "accounts.json"
    settings_file = tmp_path / "app_settings.json"
    output_dir = tmp_path / "articles_full"
    output_dir.mkdir(parents=True, exist_ok=True)

    subs_file.write_text("[]", encoding="utf-8")
    arts_file.write_text("{}", encoding="utf-8")
    log_file.write_text("[]", encoding="utf-8")
    history_file.write_text("[]", encoding="utf-8")
    accounts_file.write_text(
        json.dumps([{"fakeid": "fake_multi", "bookId": "MP_WXS_12345", "nickname": "多图文测试号"}], ensure_ascii=False),
        encoding="utf-8",
    )
    settings_file.write_text(
        json.dumps(
            {
                "download_dir": str(output_dir),
                "request_delay": 0.1,
                "max_retries": 1,
                "rss_start_hour": 0,
                "rss_start_minute": 0,
                "rss_end_hour": 24,
                "rss_end_minute": 0,
                "rss_upload_enabled": False,
                "rss_interval_schedules_enabled": False,
                "rss_interval_schedules": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(rss_module, "RSS_SUBSCRIPTIONS_FILE", subs_file)
    monkeypatch.setattr(rss_module, "RSS_ARTICLES_FILE", arts_file)
    monkeypatch.setattr(rss_module, "RSS_UPLOAD_LOG_FILE", log_file)
    monkeypatch.setattr(config_module, "ACCOUNTS_FILE", accounts_file)
    monkeypatch.setattr(config_module, "DOWNLOAD_HISTORY_FILE", history_file)
    monkeypatch.setattr(config_module, "APP_SETTINGS_FILE", settings_file)
    monkeypatch.setattr(config_module, "OUTPUT_DIR", output_dir)

    sched = RssScheduler()
    monkeypatch.setattr(rss_module, "rss_scheduler", sched)

    yield SimpleNamespace(
        scheduler=sched,
        subs_file=subs_file,
        arts_file=arts_file,
        log_file=log_file,
        history_file=history_file,
        accounts_file=accounts_file,
        settings_file=settings_file,
        output_dir=output_dir,
    )


def _fake_resp(status_code=200, json_data=None, text=""):
    body = text if text else (json.dumps(json_data, ensure_ascii=False) if json_data is not None else "")
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = body
    resp.headers = {}
    resp.json.return_value = json_data if json_data is not None else {}
    return resp


class TestFetchArticlesMultiArticle:
    def setup_method(self):
        with articles_module._MP_CACHE_LOCK:
            articles_module.MP_CHAPTERS_CACHE.clear()
        with articles_module._review_cache_lock:
            articles_module._review_info_cache.clear()
            articles_module._review_url_cache.clear()

    def test_allow_cover_fallback_false_raises_on_499_and_errcode_2014(self):
        session = MagicMock()
        session.get.return_value = _fake_resp(499, {"errcode": -2014, "errmsg": "rate limit"}, '{"errcode":-2014}')

        with patch.object(articles_module, "get_weread_session", return_value=session), \
             patch.object(articles_module, "borrow_weread_session", return_value=("acc1", "vid1", "tok1", {})), \
             patch.object(articles_module.account_pool, "report"), \
             patch("backend.weread_signer.pace_weread_request"), \
             patch("backend.weread_signer.mark_rate_limited", return_value=15), \
             patch("backend.waterwall.detect_waterwall", return_value=None), \
             patch("backend.waterwall.record_failure"), \
             patch("backend.waterwall.WATERWALL", {"active": False}), \
             patch("backend.articles.time.sleep"):
            with pytest.raises(RuntimeError, match="499"):
                articles_module._fetch_articles_page(
                    "MP_WXS_1001", 0, 10, allow_cover_fallback=False, wait_on_rate_limit=False
                )

        # HTTP 200 with business errcode=-2014 must also raise and never cache error payload
        session.get.return_value = _fake_resp(200, {"errcode": -2014, "errmsg": "freq"})
        with patch.object(articles_module, "get_weread_session", return_value=session), \
             patch.object(articles_module, "borrow_weread_session", return_value=("acc1", "vid1", "tok1", {})), \
             patch.object(articles_module.account_pool, "report"), \
             patch("backend.weread_signer.pace_weread_request"), \
             patch("backend.weread_signer.mark_rate_limited", return_value=15), \
             patch("backend.waterwall.detect_waterwall", return_value=None), \
             patch("backend.waterwall.record_failure"), \
             patch("backend.waterwall.WATERWALL", {"active": False}), \
             patch("backend.articles.time.sleep"):
            with pytest.raises(RuntimeError, match="-2014"):
                articles_module._fetch_articles_page(
                    "MP_WXS_1001", 0, 10, allow_cover_fallback=False, wait_on_rate_limit=False
                )
        assert articles_module.get_cached_chapters("MP_WXS_1001", 0, 0, count=10) is None

    def test_wait_on_rate_limit_retries_and_returns_all_same_day_articles(self):
        payload = {
            "data": [
                {
                    "reviewId": "MP_WXS_1001_aaaaaaaaaaaaaaa1",
                    "createTime": 1797500000,
                    "mpInfo": {"title": "同日同题快讯"},
                },
                {
                    "reviewId": "MP_WXS_1001_bbbbbbbbbbbbbbb2",
                    "createTime": 1797500000,
                    "mpInfo": {"title": "同日同题快讯"},
                },
                {
                    "reviewId": "MP_WXS_1001_ccccccccccccc~c3",
                    "createTime": 1797500000,
                    "mpInfo": {"title": "第三篇推文"},
                },
            ]
        }
        session = MagicMock()
        session.get.side_effect = [
            _fake_resp(499, {"errcode": -2014}, '{"errcode":-2014}'),
            _fake_resp(200, payload),
        ]

        with patch.object(articles_module, "get_weread_session", return_value=session), \
             patch.object(articles_module, "borrow_weread_session", return_value=("acc1", "vid1", "tok1", {})), \
             patch.object(articles_module.account_pool, "report"), \
             patch("backend.weread_signer.pace_weread_request"), \
             patch("backend.weread_signer.get_rate_limit_status", return_value=(False, 0)), \
             patch("backend.weread_signer.mark_rate_limited", return_value=2), \
             patch("backend.waterwall.detect_waterwall", return_value=None), \
             patch("backend.waterwall.record_failure"), \
             patch("backend.waterwall.WATERWALL", {"active": False}), \
             patch("backend.articles.time.sleep"):
            arts, _, can_continue = articles_module._fetch_articles_page(
                "MP_WXS_1001", 0, 10, allow_cover_fallback=False, wait_on_rate_limit=True
            )

        assert can_continue == 1
        assert len(arts) == 3
        assert [a["link"] for a in arts] == [
            "https://mp.weixin.qq.com/s/aaaaaaaaaaaaaaa1",
            "https://mp.weixin.qq.com/s/bbbbbbbbbbbbbbb2",
            "https://mp.weixin.qq.com/s/ccccccccccccc_c3",
        ]

    def test_resolve_review_info_does_not_cache_failed_lookup(self):
        session = MagicMock()
        session.get.side_effect = [
            _fake_resp(500, {}),
            _fake_resp(200, {"review": {"createTime": 1797501234, "mpInfo": {"title": "恢复成功"}}}),
        ]
        with patch.object(articles_module, "get_weread_session", return_value=session):
            first = articles_module._resolve_review_info("MP_WXS_1001_ddddddddddddddd4", {})
            assert first["create_time"] == 0
            assert "MP_WXS_1001_ddddddddddddddd4" not in articles_module._review_info_cache
            second = articles_module._resolve_review_info("MP_WXS_1001_ddddddddddddddd4", {})
            assert second["create_time"] == 1797501234
            assert "MP_WXS_1001_ddddddddddddddd4" in articles_module._review_info_cache

    def test_refresh_article_cache_collects_same_batch_siblings_after_existing_item(self):
        old_cache = {
            "articles": [{"id": "old_1", "title": "旧文章"}],
            "total": 1,
            "buffer_begin": 0,
            "buffer_can_continue": False,
            "source": "db_cache",
            "account_name": "测试号",
        }
        batch = [
            {"id": "new_1", "title": "今日头条"},
            {"id": "old_1", "title": "旧文章"},
            {"id": "new_2", "title": "今日次条(同批较靠后)"},
        ]
        fetch = MagicMock(return_value=(batch, 3, 0, 1))
        with patch.object(articles_module, "_fetch_articles_accumulated", fetch), \
             patch.object(articles_module, "save_article_list_cache", return_value=True) as save, \
             patch("backend.waterwall.is_waterwall_active", return_value=False), \
             patch("backend.weread_signer.get_rate_limit_status", return_value=(False, 0)):
            updated, _, new_cnt, found_existing = articles_module._refresh_article_cache(
                "fake", "", old_cache, "测试号"
            )

        assert found_existing is True
        assert new_cnt == 3
        ids = [a["id"] for a in updated["articles"]]
        assert ids == ["new_1", "old_1", "new_2"]
        assert save.called

    def test_accumulated_advances_cursor_by_push_count_and_keeps_full_push_page(self):
        # Simulate count=5 pushes returning 7 articles on page 0 and 6 articles on page 1
        page0 = [{"id": f"p0_{i}", "title": f"A{i}", "link": f"https://mp.weixin.qq.com/s/p0_{i:015d}"} for i in range(7)]
        page1 = [{"id": f"p1_{i}", "title": f"B{i}", "link": f"https://mp.weixin.qq.com/s/p1_{i:015d}"} for i in range(6)]
        fetch_page = MagicMock(side_effect=[(page0, 27, 1), (page1, 26, 0)])
        with patch.object(articles_module, "_WEREAD_LIST_PAGE_SIZE", 5), \
             patch.object(articles_module, "_fetch_articles_page", fetch_page), \
             patch("backend.articles.time.sleep"):
            matched, _, can_continue, fetched = articles_module._fetch_articles_accumulated("fake", 0, 10)

        assert fetched == 2
        assert can_continue == 0
        assert len(matched) == 13
        assert fetch_page.call_args_list[0].args[1] == 0
        assert fetch_page.call_args_list[1].args[1] == 5


class TestRssSchedulerMultiArticle:
    def test_fetch_for_account_downloads_all_same_day_articles_and_same_titles(self, isolated_rss, monkeypatch):
        sched = isolated_rss.scheduler
        sub = sched.subscribe("fake_multi", nickname="多图文测试号", interval_minutes=15)

        page_items = [
            {
                "id": "MP_WXS_12345_art111111111111111",
                "title": "快讯",
                "link": "https://mp.weixin.qq.com/s/art111111111111111",
                "cover": "",
                "digest": "",
                "update_time": 1797580000,
            },
            {
                "id": "MP_WXS_12345_art222222222222222",
                "title": "快讯",
                "link": "https://mp.weixin.qq.com/s/art222222222222222",
                "cover": "",
                "digest": "",
                "update_time": 1797580000,
            },
            {
                "id": "MP_WXS_12345_art33333333333~333",
                "title": "深度分析",
                "link": "https://mp.weixin.qq.com/s/art33333333333~333",
                "cover": "",
                "digest": "",
                "update_time": 1797580000,
            },
        ]

        fetch_mock = MagicMock(return_value=(page_items, 3, 0))
        dl_calls = []

        def fake_download(url, out_dir, title_hint="", _redirect_depth=0, review_id="", publish_time_hint=0):
            dl_calls.append((url, title_hint, review_id))
            art_dir = Path(out_dir) / f"art_{len(dl_calls)}"
            art_dir.mkdir(parents=True, exist_ok=True)
            return {
                "success": True,
                "title": f"{title_hint}_{len(dl_calls)}",
                "path": str(art_dir),
                "cover_url": "",
                "digest": "",
                "publish_time": 1797580000,
            }

        monkeypatch.setattr(articles_module, "_fetch_articles_page", fetch_mock)
        monkeypatch.setattr("backend.downloader.download_single_article", fake_download)
        monkeypatch.setattr("backend.rss_scheduler.time.sleep", lambda *_: None)
        monkeypatch.setattr("backend.request_profile.sleep_throttled", lambda *a, **k: None)

        sched._fetch_for_account(sub)

        assert len(dl_calls) == 3
        assert {c[2] for c in dl_calls} == {
            "MP_WXS_12345_art111111111111111",
            "MP_WXS_12345_art222222222222222",
            "MP_WXS_12345_art33333333333~333",
        }
        updated_sub = sched.get_subscription("fake_multi")
        assert updated_sub["last_fetch_count"] == 3
        assert updated_sub["last_error"] is None
        assert len(sched.get_articles("多图文测试号")) == 3

    def test_fetch_for_account_continues_on_short_page_and_top_hole(self, isolated_rss, monkeypatch):
        sched = isolated_rss.scheduler
        sub = sched.subscribe("fake_multi", nickname="多图文测试号", interval_minutes=15)

        # Pre-seed only the latest article ("art_top") so page 0 has a top-hole duplicate + 2 missed articles,
        # and len(page0)=3 < count=10 with can_continue=1, plus page 1 has 2 more new articles.
        sched._save_articles(
            "多图文测试号",
            [{"title": "最新篇", "link": "https://mp.weixin.qq.com/s/arttop11111111111", "update_time": 1797580300}],
        )

        page0 = [
            {"id": "r0", "title": "最新篇", "link": "https://mp.weixin.qq.com/s/arttop11111111111", "update_time": 1797580300},
            {"id": "r1", "title": "漏抓二条", "link": "https://mp.weixin.qq.com/s/artmiss1111111111", "update_time": 1797580200},
            {"id": "r2", "title": "漏抓三条", "link": "https://mp.weixin.qq.com/s/artmiss2222222222", "update_time": 1797580100},
        ]
        page1 = [
            {"id": "r3", "title": "第二页新篇", "link": "https://mp.weixin.qq.com/s/artpage1new111111", "update_time": 1797570000},
        ]

        fetch_mock = MagicMock(side_effect=[(page0, 13, 1), (page1, 11, 0)])
        dl_links = []

        def fake_download(url, out_dir, title_hint="", _redirect_depth=0, review_id="", publish_time_hint=0):
            dl_links.append(url)
            return {"success": True, "title": title_hint, "path": str(out_dir), "publish_time": 1797580000}

        monkeypatch.setattr(articles_module, "_fetch_articles_page", fetch_mock)
        monkeypatch.setattr("backend.downloader.download_single_article", fake_download)
        monkeypatch.setattr("backend.rss_scheduler.time.sleep", lambda *_: None)
        monkeypatch.setattr("backend.request_profile.sleep_throttled", lambda *a, **k: None)

        sched._fetch_for_account(sub)

        assert fetch_mock.call_count == 2
        assert fetch_mock.call_args_list[0].kwargs["begin"] == 0
        assert fetch_mock.call_args_list[1].kwargs["begin"] == 10
        assert len(dl_links) == 3
        assert sched.get_subscription("fake_multi")["last_fetch_count"] == 3

    def test_fetch_for_account_schedules_short_retry_on_list_error(self, isolated_rss, monkeypatch):
        sched = isolated_rss.scheduler
        sub = sched.subscribe("fake_multi", nickname="多图文测试号", interval_minutes=120)

        monkeypatch.setattr(
            articles_module,
            "_fetch_articles_page",
            MagicMock(side_effect=RuntimeError("mp/chapters 返回 HTTP 499")),
        )
        monkeypatch.setattr("backend.rss_scheduler.time.sleep", lambda *_: None)

        before = 1800000000.0
        monkeypatch.setattr("backend.rss_scheduler.time.time", lambda: before)

        sched._fetch_for_account(sub)

        updated = sched.get_subscription("fake_multi")
        assert "499" in (updated["last_error"] or "")
        delay_sec = updated["next_fetch_time"] - before
        assert 3 * 60 <= delay_sec <= 10 * 60

    def test_fetch_for_account_keeps_first_page_when_second_page_fails_and_sanitizes_dir(self, isolated_rss, monkeypatch):
        sched = isolated_rss.scheduler
        sub = sched.subscribe("fake_dots", nickname="卡兹克...", interval_minutes=60)

        page1 = [
            {
                "id": "r_1",
                "title": "第1页新文章...",
                "link": "https://mp.weixin.qq.com/s/page1art1",
                "update_time": 1797580000,
            }
        ]
        fetch_mock = MagicMock(side_effect=[
            (page1, 20, True),
            RuntimeError("mp/chapters 请求无响应"),
            RuntimeError("mp/chapters 请求无响应"),
        ])
        seen_out_dirs = []

        def fake_download(url, out_dir, title_hint, review_id="", publish_time_hint=0):
            seen_out_dirs.append(Path(out_dir))
            return {"success": True, "title": title_hint, "path": str(out_dir), "publish_time": 1797580000}

        monkeypatch.setattr(articles_module, "_fetch_articles_page", fetch_mock)
        monkeypatch.setattr("backend.downloader.download_single_article", fake_download)
        monkeypatch.setattr("backend.rss_scheduler.time.sleep", lambda *_: None)
        monkeypatch.setattr("backend.request_profile.sleep_throttled", lambda *a, **k: None)

        sched._fetch_for_account(sub)

        updated = sched.get_subscription("fake_dots")
        assert updated["last_fetch_count"] == 1
        assert "无响应" in (updated["last_error"] or "")
        assert seen_out_dirs and seen_out_dirs[0].name == "卡兹克"


class TestRssTimeWindowScheduling:
    def test_schedule_matching_precedence_and_cross_midnight(self, isolated_rss):
        sched = isolated_rss.scheduler
        config_module.save_settings(
            {
                **config_module.get_settings(),
                "rss_interval_schedules_enabled": True,
                "rss_interval_schedules": [
                    {"start": "09:00", "end": "18:00", "interval_minutes": 10},
                    {"start": "18:00", "end": "09:00", "interval_minutes": 90},
                ],
            }
        )

        # Sub without custom schedule inherits global schedule
        sub = sched.subscribe("fake_multi", nickname="多图文测试号", interval_minutes=60)
        day_info = sched.get_effective_interval_info(sub, datetime.datetime(2026, 12, 18, 10, 30))
        night_info = sched.get_effective_interval_info(sub, datetime.datetime(2026, 12, 18, 23, 30))
        early_info = sched.get_effective_interval_info(sub, datetime.datetime(2026, 12, 19, 2, 15))
        assert day_info["interval_minutes"] == 10 and day_info["source"] == "global"
        assert night_info["interval_minutes"] == 90 and night_info["source"] == "global"
        assert early_info["interval_minutes"] == 90 and early_info["source"] == "global"

        # Sub with custom schedule overrides global, and falls back to default if unmatched
        sub = sched.subscribe(
            "fake_multi",
            nickname="多图文测试号",
            interval_minutes=45,
            schedule_enabled=True,
            interval_schedules=[
                {"start": "08:00", "end": "12:00", "interval_minutes": 5},
                {"start": "22:00", "end": "06:00", "interval_minutes": 120},
            ],
        )
        assert sched.get_effective_interval_info(sub, datetime.datetime(2026, 12, 18, 8, 15))["interval_minutes"] == 5
        assert sched.get_effective_interval_info(sub, datetime.datetime(2026, 12, 18, 8, 15))["source"] == "subscription"
        assert sched.get_effective_interval_info(sub, datetime.datetime(2026, 12, 18, 23, 0))["interval_minutes"] == 120
        unmatched = sched.get_effective_interval_info(sub, datetime.datetime(2026, 12, 18, 15, 0))
        assert unmatched["interval_minutes"] == 45 and unmatched["source"] == "default"

    def test_boundary_clamping_from_slow_night_to_fast_morning(self, isolated_rss):
        sched = isolated_rss.scheduler
        sub = sched.subscribe(
            "fake_multi",
            nickname="多图文测试号",
            interval_minutes=60,
            schedule_enabled=True,
            interval_schedules=[
                {"start": "08:00", "end": "22:00", "interval_minutes": 15},
                {"start": "22:00", "end": "08:00", "interval_minutes": 120},
            ],
        )
        base_dt = datetime.datetime(2026, 12, 18, 7, 50, 0)
        next_ts = sched._schedule_next_fetch(sub, start_time=base_dt.timestamp(), now_dt=base_dt)
        next_dt = datetime.datetime.fromtimestamp(next_ts)
        # Must be clamped near 08:00 (between 08:00 and 08:19), not 09:20-10:20
        boundary_dt = datetime.datetime(2026, 12, 18, 8, 0, 0)
        assert boundary_dt <= next_dt <= boundary_dt + datetime.timedelta(minutes=20)
        assert sub["scheduled_interval_minutes"] == 120

    def test_tick_dynamically_transitions_between_night_and_day_windows(self, isolated_rss, monkeypatch):
        sched = isolated_rss.scheduler
        submitted = []
        monkeypatch.setattr(sched, "submit_fetch", lambda s: submitted.append(s["fakeid"]) or True)

        sub = sched.subscribe(
            "fake_multi",
            nickname="多图文测试号",
            interval_minutes=60,
            schedule_enabled=True,
            interval_schedules=[
                {"start": "08:00", "end": "22:00", "interval_minutes": 15},
                {"start": "22:00", "end": "08:00", "interval_minutes": 120},
            ],
        )
        # Simulate last fetch at 06:30 (night window, 120m -> next_fetch around 08:30)
        last_dt = datetime.datetime(2026, 12, 18, 6, 30, 0)
        with sched._lock:
            subs = sched.get_subscriptions()
            subs[0]["last_fetch_time"] = last_dt.timestamp()
            subs[0]["next_fetch_time"] = (last_dt + datetime.timedelta(minutes=120)).timestamp()
            subs[0]["scheduled_interval_minutes"] = 120
            sched._save_subscriptions(subs)

        # At 08:05, daytime fast interval (15m) is active and >95m elapsed since 06:30 -> rescheduled to <= 08:07 (stagger)
        dt_morning = datetime.datetime(2026, 12, 18, 8, 5, 0)
        sched._tick(now_ts=dt_morning.timestamp(), now_dt=dt_morning)
        recalculated = sched.get_subscription("fake_multi")
        assert recalculated["scheduled_interval_minutes"] == 15
        assert recalculated["next_fetch_time"] <= (dt_morning + datetime.timedelta(seconds=120)).timestamp()

        # Within 2 minutes after transition, _tick fires fetch
        dt_morning_2 = dt_morning + datetime.timedelta(seconds=125)
        sched._tick(now_ts=dt_morning_2.timestamp(), now_dt=dt_morning_2)
        assert len(submitted) == 1

        # Now simulate last fetch at 21:55 during 15m window -> next_fetch at 22:10
        submitted.clear()
        late_dt = datetime.datetime(2026, 12, 18, 21, 55, 0)
        with sched._lock:
            subs = sched.get_subscriptions()
            subs[0]["last_fetch_time"] = late_dt.timestamp()
            subs[0]["next_fetch_time"] = (late_dt + datetime.timedelta(minutes=15)).timestamp()
            subs[0]["scheduled_interval_minutes"] = 15
            sched._save_subscriptions(subs)

        # At 22:15 (night window 120m), _tick must extend next_fetch_time instead of firing at 22:15
        dt_night = datetime.datetime(2026, 12, 18, 22, 15, 0)
        sched._tick(now_ts=dt_night.timestamp(), now_dt=dt_night)
        assert len(submitted) == 0
        updated = sched.get_subscription("fake_multi")
        assert updated["scheduled_interval_minutes"] == 120
        assert updated["next_fetch_time"] >= (late_dt + datetime.timedelta(minutes=90)).timestamp()


class TestRssScheduleApiRoutes:
    def test_accounts_rss_subscribe_and_list_routes(self, isolated_rss):
        app = Flask(__name__)
        app.register_blueprint(accounts_module.accounts_bp)
        app.config["TESTING"] = True
        client = app.test_client()

        resp = client.post(
            "/api/accounts/fake_multi/rss-subscribe",
            json={
                "interval_minutes": 60,
                "schedule_enabled": True,
                "interval_schedules": [
                    {"start": "08:00", "end": "22:00", "interval_minutes": 15},
                    {"start": "22:00", "end": "08:00", "interval_minutes": 120},
                    {"start": "12:00", "end": "12:00", "interval_minutes": 10},  # zero-length -> dropped
                ],
            },
        )
        assert resp.status_code == 200
        sub = resp.get_json()["subscription"]
        assert sub["schedule_enabled"] is True
        assert len(sub["interval_schedules"]) == 2
        assert "effective_interval_minutes" in sub

        list_resp = client.get("/api/accounts/rss-subscriptions")
        assert list_resp.status_code == 200
        subs = list_resp.get_json()["subscriptions"]
        assert len(subs) == 1
        assert subs[0]["schedule_enabled"] is True
        assert subs[0]["effective_schedule_source"] in ("subscription", "default")

    def test_settings_routes_normalize_and_recalculate(self, isolated_rss, monkeypatch):
        sched = isolated_rss.scheduler
        sub = sched.subscribe("fake_multi", nickname="多图文测试号", interval_minutes=60)
        old_next = sub["next_fetch_time"]

        with patch("backend.config.ensure_dirs"), \
             patch("backend.account_pool.migrate_legacy_config"), \
             patch("backend.account_pool.start_session_keepalive_thread"), \
             patch.object(RssScheduler, "start"):
            import app_mp
            monkeypatch.setattr(app_mp, "rss_scheduler", sched, raising=False)
            app_mp.app.config["TESTING"] = True
            client = app_mp.app.test_client()

            resp = client.post(
                "/api/settings",
                json={
                    "rss_interval_schedules_enabled": True,
                    "rss_interval_schedules": [
                        {"start": "00:00", "end": "24:00", "interval_minutes": 10},
                        {"start": "bad", "end": "10:00", "interval_minutes": 5},
                    ],
                },
            )
            assert resp.status_code == 200

        saved = config_module.get_settings()
        assert saved["rss_interval_schedules_enabled"] is True
        assert saved["rss_interval_schedules"] == [{"start": "00:00", "end": "24:00", "interval_minutes": 10}]
        updated = sched.get_subscription("fake_multi")
        assert updated["scheduled_interval_minutes"] == 10
        assert updated["next_fetch_time"] != old_next


class TestFirstClickRotationAndCacheSafety:
    def setup_method(self):
        with articles_module._MP_CACHE_LOCK:
            articles_module.MP_CHAPTERS_CACHE.clear()

    def test_fetch_articles_page_survives_two_401_refreshes_and_succeeds(self):
        payload = {
            "data": [
                {"reviewId": "MP_WXS_1001_aaaaaaaaaaaaaaa1", "createTime": 1797500000, "mpInfo": {"title": "第1篇"}},
                {"reviewId": "MP_WXS_1001_bbbbbbbbbbbbbbb2", "createTime": 1797500000, "mpInfo": {"title": "第2篇"}},
            ]
        }
        session = MagicMock()
        session.get.side_effect = [
            _fake_resp(401, {"errcode": -2001}, '{"errcode":-2001}'),
            _fake_resp(401, {"errcode": -2001}, '{"errcode":-2001}'),
            _fake_resp(200, payload),
        ]
        sessions = [
            ("acc1", "vid1", "old_tok1", {}),
            ("acc2", "vid2", "old_tok2", {}),
            ("acc1", "vid1", "new_tok1", {}),
        ]
        with patch.object(articles_module, "get_weread_session", return_value=session), \
             patch.object(articles_module, "borrow_weread_session", side_effect=sessions), \
             patch.object(articles_module.account_pool, "report") as report_mock, \
             patch("backend.weread_signer.pace_weread_request"), \
             patch("backend.waterwall.detect_waterwall", return_value=None), \
             patch("backend.waterwall.WATERWALL", {"active": False}), \
             patch("backend.articles.time.sleep"):
            arts, _, can_continue = articles_module._fetch_articles_page(
                "MP_WXS_1001", 0, 20, allow_cover_fallback=False, wait_on_rate_limit=False
            )

        assert len(arts) == 2
        assert can_continue == 1
        assert [c.args[0] for c in report_mock.call_args_list[:2]] == ["acc1", "acc2"]

    def test_fetch_articles_page_rotates_on_2014_without_waiting(self):
        payload = {
            "data": [
                {"reviewId": "MP_WXS_1001_aaaaaaaaaaaaaaa1", "createTime": 1797500000, "mpInfo": {"title": "备用号成功"}},
            ]
        }
        session = MagicMock()
        session.get.side_effect = [
            _fake_resp(499, {"errcode": -2014}, '{"errcode":-2014}'),
            _fake_resp(200, payload),
        ]
        with patch.object(articles_module, "get_weread_session", return_value=session), \
             patch.object(articles_module, "borrow_weread_session", side_effect=[
                 ("acc1", "vid1", "tok1", {}),
                 ("acc2", "vid2", "tok2", {}),
             ]), \
             patch.object(articles_module.account_pool, "has_other_active_account", return_value=True), \
             patch.object(articles_module.account_pool, "report"), \
             patch("backend.weread_signer.pace_weread_request"), \
             patch("backend.weread_signer.mark_rate_limited") as mark_rl, \
             patch("backend.waterwall.detect_waterwall", return_value=None), \
             patch("backend.waterwall.record_failure"), \
             patch("backend.waterwall.WATERWALL", {"active": False}), \
             patch("backend.articles.time.sleep"):
            arts, _, _ = articles_module._fetch_articles_page(
                "MP_WXS_1001", 0, 20, allow_cover_fallback=False, wait_on_rate_limit=False
            )

        assert len(arts) == 1
        assert arts[0]["title"] == "备用号成功"
        mark_rl.assert_not_called()

    def test_account_pool_has_other_active_account(self, tmp_path, monkeypatch):
        import time as _time
        import backend.account_pool as pool_mod

        pool_file = tmp_path / "account_pool.json"
        monkeypatch.setattr(pool_mod, "ACCOUNT_POOL_FILE", pool_file)
        now = _time.time()
        accounts = [
            {"id": "acc1", "vid": "1", "status": "active"},
            {"id": "acc2", "vid": "2", "status": "cooldown", "cooldown_until": now + 60},
            {"id": "acc3", "vid": "3", "status": "invalid"},
        ]
        pool_file.write_text(json.dumps(accounts), encoding="utf-8")

        pool = pool_mod.AccountPool()
        assert pool.has_other_active_account(exclude_ids={"acc1"}) is False
        assert pool.has_other_active_account(exclude_ids={"acc2"}) is True

        # Expired cooldown counts as immediately usable
        accounts[1]["cooldown_until"] = now - 5
        pool_file.write_text(json.dumps(accounts), encoding="utf-8")
        assert pool.has_other_active_account(exclude_ids={"acc1"}) is True

    def test_accumulated_preserves_partial_pages_and_never_falls_back_to_cover(self):
        page1 = [{"id": f"a{i}", "title": f"第{i}篇"} for i in range(20)]
        fetch_page = MagicMock(side_effect=[
            (page1, 40, 1),
            RuntimeError("mp/chapters 返回 HTTP 499"),
        ])
        with patch.object(articles_module, "_fetch_articles_page", fetch_page), \
             patch("backend.articles.time.sleep"):
            arts, _, can_continue, fetched = articles_module._fetch_articles_accumulated(
                "MP_WXS_1001", 0, 100
            )

        assert len(arts) == 20
        assert can_continue == 1
        assert fetched == 1
        assert fetch_page.call_args_list[0].kwargs["allow_cover_fallback"] is False

        # When page 1 itself fails, raise instead of silently returning 1 cover article
        with patch.object(articles_module, "_fetch_articles_page", side_effect=RuntimeError("mp/chapters 返回 HTTP 499")):
            with pytest.raises(RuntimeError, match="499"):
                articles_module._fetch_articles_accumulated("MP_WXS_1001", 0, 100)

    def test_get_articles_does_not_poison_cache_on_rate_limit_and_invalidates_on_refresh(self):
        app = Flask(__name__)
        app.register_blueprint(articles_module.articles_bp)
        app.config["TESTING"] = True
        client = app.test_client()

        articles_module.set_cached_chapters("MP_WXS_1001", 0, 0, {"data": [{"reviewId": "old"}]}, count=20)
        session = MagicMock()
        session.get.return_value = _fake_resp(499, {"errcode": -2014}, '{"errcode":-2014}')

        with patch.object(articles_module, "get_article_list_cache", return_value=None), \
             patch.object(articles_module, "save_article_list_cache") as save_cache, \
             patch.object(articles_module, "get_weread_session", return_value=session), \
             patch.object(articles_module, "borrow_weread_session", return_value=("acc1", "vid1", "tok1", {})), \
             patch.object(articles_module.account_pool, "has_other_active_account", return_value=False), \
             patch.object(articles_module.account_pool, "report"), \
             patch("backend.weread_signer.pace_weread_request"), \
             patch("backend.weread_signer.mark_rate_limited", return_value=15), \
             patch("backend.weread_signer.get_rate_limit_status", return_value=(True, 15)), \
             patch("backend.waterwall.detect_waterwall", return_value=None), \
             patch("backend.waterwall.record_failure"), \
             patch("backend.waterwall.is_waterwall_active", return_value=False), \
             patch("backend.waterwall.WATERWALL", {"active": False}), \
             patch("backend.articles.time.sleep"):
            resp = client.get("/api/articles/list/MP_WXS_1001?begin=0&count=100&refresh=1")

        assert resp.status_code == 200
        data = resp.get_json()
        assert data["articles"] == []
        assert data["throttled"] is True
        assert data["errcode"] == -2014
        save_cache.assert_not_called()
        assert articles_module.get_cached_chapters("MP_WXS_1001", 0, 0, count=20) is None
