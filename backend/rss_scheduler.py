"""
RSS 自动订阅调度模块
后台定时抓取已订阅公众号的最新文章，供 RSS Feed 输出
"""

import time
import datetime
import threading
from concurrent.futures import ThreadPoolExecutor
import logging
import base64
import binascii
import html
import json
import random
import re
import requests
from pathlib import Path

from backend.config import DATA_DIR, load_json, save_json, normalize_wechat_url

logger = logging.getLogger(__name__)

RSS_SUBSCRIPTIONS_FILE = DATA_DIR / "rss_subscriptions.json"
RSS_ARTICLES_FILE = DATA_DIR / "rss_articles.json"
RSS_UPLOAD_LOG_FILE = DATA_DIR / "rss_upload_log.json"

# 每个公众号 RSS 最多保留的文章数
MAX_ARTICLES_PER_ACCOUNT = 200

# 单次上传最多携带的文章数（超出部分留待下一轮）
UPLOAD_BATCH_LIMIT = 100
# 上传子批次的初始大小（自适应：遇到数据量过大的失败时自动减半，最小为 1）
UPLOAD_INITIAL_BATCH_SIZE = 20
# 单篇连续失败达到该次数即隔离（quarantine），不再阻塞其他文章
UPLOAD_QUARANTINE_THRESHOLD = 3
# 上传审计日志最多保留的记录条数
MAX_UPLOAD_LOG = 100

# 并发抓取的最大线程数（设为 8 个兼顾并发与风控，同时极大减少 Linux glibc 线程内存池 arena 碎片）
MAX_FETCH_WORKERS = 8

# 全局兜底上传的间隔（分钟）：扫描所有账号的待传文章，兜住因账号不属于
# 当前启用订阅（改名/退订/禁用/手动下载）而永远不会被按账号触发上传的文章
GLOBAL_UPLOAD_SWEEP_MINUTES = 30


class RssScheduler:
    """RSS 自动抓取调度器"""

    def __init__(self):
        self._thread = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()          # 保护 rss_subscriptions.json
        self._articles_lock = threading.Lock() # 保护 rss_articles.json
        self._history_lock = threading.Lock()  # 保护 DOWNLOAD_HISTORY_FILE 读改写
        self._executor = ThreadPoolExecutor(max_workers=MAX_FETCH_WORKERS, thread_name_prefix="rss-fetch")
        self._fetching: set[str] = set()       # 正在抓取中的 fakeid，防重复提交
        self._fetching_lock = threading.Lock() # 保护 _fetching 集合
        self._last_upload_response: str | None = None  # 最近一次网关响应摘要（排查静默丢弃用）

    # ── 订阅管理 ──────────────────────────────────────────

    @staticmethod
    def _is_legacy_fakeid(fakeid: str) -> bool:
        if not fakeid:
            return True
        fid = str(fakeid).strip()
        if fid == "${window.biz}" or "${" in fid:
            return True
        return False

    def get_subscriptions(self) -> list:
        raw_subs = load_json(RSS_SUBSCRIPTIONS_FILE, [])
        if not isinstance(raw_subs, list):
            return []
        valid_subs = [s for s in raw_subs if isinstance(s, dict) and not self._is_legacy_fakeid(s.get("fakeid"))]
        if len(valid_subs) != len(raw_subs):
            save_json(RSS_SUBSCRIPTIONS_FILE, valid_subs)
        return valid_subs

    def _save_subscriptions(self, subs: list):
        save_json(RSS_SUBSCRIPTIONS_FILE, subs)

    def get_subscription(self, fakeid: str) -> dict | None:
        for sub in self.get_subscriptions():
            if sub.get("fakeid") == fakeid:
                return sub
        return None

    def subscribe(
        self,
        fakeid: str,
        nickname: str = "",
        interval_minutes: int = 60,
        schedule_enabled: bool | None = None,
        interval_schedules: list | None = None,
    ) -> dict:
        with self._lock:
            interval_minutes = self._normalize_interval_minutes(interval_minutes)
            subs = self.get_subscriptions()

            # 若未传入 nickname，尝试从现有订阅或已收藏列表中恢复
            if not nickname:
                for s in subs:
                    if s.get("fakeid") == fakeid and s.get("nickname"):
                        nickname = s["nickname"]
                        break
                if not nickname:
                    try:
                        from backend.config import load_json, ACCOUNTS_FILE
                        accounts = load_json(ACCOUNTS_FILE, [])
                        for a in accounts:
                            if a.get("fakeid") == fakeid or a.get("bookId") == fakeid:
                                nickname = a.get("nickname", "")
                                break
                    except Exception:
                        pass
                if not nickname:
                    nickname = fakeid

            for sub in subs:
                if sub.get("fakeid") == fakeid:
                    old_interval = self._normalize_interval_minutes(sub.get("interval_minutes", 60))
                    old_sched_enabled = bool(sub.get("schedule_enabled", False))
                    old_schedules = self.normalize_interval_schedules(sub.get("interval_schedules"))
                    new_sched_enabled = old_sched_enabled if schedule_enabled is None else bool(schedule_enabled)
                    new_schedules = (
                        old_schedules
                        if interval_schedules is None
                        else self.normalize_interval_schedules(interval_schedules)
                    )

                    sub["nickname"] = nickname
                    sub["interval_minutes"] = interval_minutes
                    sub["schedule_enabled"] = new_sched_enabled
                    sub["interval_schedules"] = new_schedules
                    sub["enabled"] = True
                    if (
                        old_interval != interval_minutes
                        or old_sched_enabled != new_sched_enabled
                        or old_schedules != new_schedules
                        or not self._safe_float(sub.get("next_fetch_time"), 0)
                    ):
                        self._schedule_next_fetch(sub)
                    self._save_subscriptions(subs)
                    return self._enrich_subscription(dict(sub))

            new_sub = {
                "fakeid": fakeid,
                "nickname": nickname,
                "interval_minutes": interval_minutes,
                "schedule_enabled": bool(schedule_enabled) if schedule_enabled is not None else False,
                "interval_schedules": (
                    self.normalize_interval_schedules(interval_schedules)
                    if interval_schedules is not None
                    else []
                ),
                "enabled": True,
                "last_fetch_time": 0,
                "last_fetch_count": 0,
                "last_error": None,
                "total_articles": 0,
                "last_upload_time": 0,
                "last_upload_count": 0,
                "last_upload_error": None,
                "pending_upload_count": 0,
                "quarantined_count": 0,
                "last_upload_attempted": False,
                "last_upload_disabled": False,
            }
            self._schedule_next_fetch(new_sub)
            subs.append(new_sub)
            self._save_subscriptions(subs)
            return self._enrich_subscription(dict(new_sub))

    def unsubscribe(self, fakeid: str) -> bool:
        with self._lock:
            subs = self.get_subscriptions()
            new_subs = [s for s in subs if s.get("fakeid") != fakeid]
            if len(new_subs) == len(subs):
                return False
            self._save_subscriptions(new_subs)
            return True

    # ── 别名兼容方法 ───────────────────────────────────────

    def add_subscription(
        self,
        fakeid: str,
        nickname: str = "",
        interval_minutes: int = 60,
        schedule_enabled: bool | None = None,
        interval_schedules: list | None = None,
    ) -> dict:
        return self.subscribe(
            fakeid,
            nickname,
            interval_minutes,
            schedule_enabled=schedule_enabled,
            interval_schedules=interval_schedules,
        )

    def remove_subscription(self, fakeid: str) -> bool:
        return self.unsubscribe(fakeid)

    def list_subscriptions(self) -> dict:
        from backend.config import load_json as _load_json, DOWNLOAD_HISTORY_FILE, get_settings
        subs = self.get_subscriptions()
        history = _load_json(DOWNLOAD_HISTORY_FILE, [])
        settings = get_settings()
        for sub in subs:
            nick = sub.get("nickname", "")
            sub["pending_upload_count"] = self.count_pending(history, nick)
            sub["quarantined_count"] = self.count_quarantined(history, nick)
            self._enrich_subscription(sub, settings=settings)
        return {"subscriptions": subs}

    def force_upload_account(self, fakeid: str) -> dict:
        sub = self.get_subscription(fakeid)
        if not sub:
            return {"error": "未找到订阅", "success": False}
        return self.force_upload_all(sub.get("nickname", ""))

    def get_upload_logs(self, limit: int = 50, account: str | None = None) -> list:
        return self.get_upload_log(limit=limit, account=account)

    # ── 文章存储 ──────────────────────────────────────────

    def get_articles(self, nickname: str) -> list:
        with self._articles_lock:
            all_articles = load_json(RSS_ARTICLES_FILE, {})
            return all_articles.get(nickname, [])

    def _save_articles(self, nickname: str, articles: list):
        with self._articles_lock:
            all_articles = load_json(RSS_ARTICLES_FILE, {})
            all_articles[nickname] = articles[:MAX_ARTICLES_PER_ACCOUNT]
            save_json(RSS_ARTICLES_FILE, all_articles)

    # ── 新文章上传 ────────────────────────────────────────

    @staticmethod
    def _content_looks_base64(value: str) -> bool:
        if not isinstance(value, str) or not value or len(value) % 4 != 0:
            return False
        try:
            base64.b64decode(value.encode("utf-8", errors="ignore"), validate=True).decode("utf-8", errors="replace")
            return True
        except Exception:
            return False

    def _normalize_upload_article(self, article: dict, encode_content: bool = True) -> dict | None:
        if not isinstance(article, dict):
            return None
        normalized = dict(article)
        normalized["source"] = normalized.get("source") or normalized.get("author") or ""
        normalized["title"] = normalized.get("title") or ""
        normalized["url"] = normalized.get("url") or normalized.get("link") or ""
        if not normalized["title"] or not normalized["url"]:
            return None

        content = normalized.get("content")
        content_encoding = normalized.pop("content_encoding", None)
        content_is_base64 = (
            bool(normalized.pop("_rss_content_base64", False))
            or content_encoding == "base64"
            or self._content_looks_base64(content)
        )
        if isinstance(content, str) and content:
            if encode_content:
                if not content_is_base64:
                    normalized["content"] = base64.b64encode(content.encode("utf-8")).decode("ascii")
            elif content_is_base64:
                normalized["_rss_content_base64"] = True
        return normalized

    def _article_upload_key(self, article: dict) -> str:
        url = article.get("url") or article.get("link")
        if url:
            return normalize_wechat_url(url)
        return json.dumps(article, ensure_ascii=False, sort_keys=True)

    def _dedupe_upload_articles(self, articles: list, encode_content: bool = True) -> list:
        seen = set()
        deduped = []
        for article in articles:
            normalized = self._normalize_upload_article(article, encode_content=encode_content)
            if not normalized:
                continue
            key = self._article_upload_key(normalized)
            if key in seen:
                continue
            seen.add(key)
            deduped.append(normalized)
        return deduped

    def _read_downloaded_article_data(self, article_dir: str, fallback: dict) -> dict | None:
        if article_dir:
            art_dir = Path(article_dir)
            data = load_json(art_dir / "data.json", {})
            if isinstance(data, dict) and data:
                return data

            if art_dir.is_dir():
                meta = load_json(art_dir / "metadata.json", {})
                if not isinstance(meta, dict):
                    meta = {}

                content = ""
                preferred_html = art_dir / f"{art_dir.name}.html"
                html_candidates = sorted(
                    f for f in art_dir.glob("*.html") if not f.name.endswith(("_raw.html", ".bak"))
                )
                html_path = preferred_html if preferred_html.is_file() else (html_candidates[0] if html_candidates else None)
                if html_path is not None:
                    raw_html = html_path.read_text(encoding="utf-8", errors="replace")
                    start = re.search(r'<div id="js_content"[^>]*>', raw_html)
                    if start:
                        end = raw_html.rfind("</div>")
                        content = raw_html[start.end():end if end > start.end() else None].strip()
                    else:
                        body_m = re.search(r"<body[^>]*>(.*)</body>", raw_html, re.IGNORECASE | re.DOTALL)
                        content = (body_m.group(1) if body_m else raw_html).strip()
                elif (art_dir / "content.txt").is_file():
                    text = (art_dir / "content.txt").read_text(encoding="utf-8", errors="replace")
                    content = "\n".join(f"<p>{html.escape(ln)}</p>" for ln in text.splitlines() if ln.strip())
                else:
                    md_files = sorted(art_dir.glob("*.md"))
                    if md_files:
                        md_text = md_files[0].read_text(encoding="utf-8", errors="replace")
                        content = "\n".join(f"<p>{html.escape(ln)}</p>" for ln in md_text.splitlines() if ln.strip())

                title = meta.get("title") or fallback.get("title") or ""
                url = meta.get("url") or fallback.get("url") or ""
                if content or (title and url):
                    return {
                        "source": meta.get("source") or fallback.get("source") or "",
                        "author": meta.get("author") or "",
                        "title": title,
                        "url": url,
                        "cover_url": meta.get("cover_url") or fallback.get("cover_url") or "",
                        "publish_time": meta.get("publish_time") or fallback.get("publish_time") or 0,
                        "content": content,
                    }

        if fallback.get("title") and fallback.get("url"):
            return fallback
        return None

    # 以下载历史为唯一事实来源：候选 = success 且未上传、未隔离的条目

    def _collect_unuploaded(self, history: list, account: str | None = None) -> list:
        """从下载历史中挑出待上传的条目（直接返回 history 中的对象引用，便于原地标记）"""
        out = []
        for item in history:
            if not isinstance(item, dict):
                continue
            if not item.get("success") or item.get("uploaded") or item.get("upload_quarantined"):
                continue
            if not item.get("link"):
                continue
            if account is not None and item.get("account") != account:
                continue
            out.append(item)
            if len(out) >= UPLOAD_BATCH_LIMIT:
                break
        return out

    def count_pending(self, history: list, account: str | None = None) -> int:
        return sum(
            1 for it in history
            if isinstance(it, dict) and it.get("success") and not it.get("uploaded")
            and not it.get("upload_quarantined") and it.get("link")
            and (account is None or it.get("account") == account)
        )

    def count_quarantined(self, history: list, account: str | None = None) -> int:
        return sum(
            1 for it in history
            if isinstance(it, dict) and it.get("upload_quarantined")
            and (account is None or it.get("account") == account)
        )

    def _payload_for_item(self, item: dict) -> dict | None:
        """读取该条目对应的文章正文，构造可上传的（已编码）article"""
        data = self._read_downloaded_article_data(
            item.get("path") or "",
            {"source": item.get("account", ""), "title": item.get("title", ""), "url": item.get("link", "")},
        )
        if not data:
            return None
        return self._normalize_upload_article(data, encode_content=True)

    def _post_articles(self, articles: list, settings: dict) -> tuple[bool, str | None]:
        """POST 一批文章到远端网关，返回 (是否成功, 错误信息)"""
        from backend.config import get_proxies_dict

        upload_url = (settings.get("rss_upload_url") or "").strip()
        payload = {
            "articles": articles,
            "deviceId": settings.get("device_id") or "公众号_caiji100",
        }
        self._last_upload_response = None
        try:
            resp = requests.post(
                upload_url, json=payload,
                headers={"Content-Type": "application/json"},
                proxies=get_proxies_dict(), timeout=30,
            )
            resp_text = resp.content.decode("utf-8", errors="replace") if hasattr(resp, "content") and resp.content else (resp.text or "")
            self._last_upload_response = f"HTTP {resp.status_code} | {resp_text[:500]}"
            logger.info("RSS 上传响应[%d篇]: %s", len(articles), self._last_upload_response[:300])
            resp.raise_for_status()
            try:
                data = json.loads(resp_text)
                if isinstance(data, dict) and data.get("success") is False:
                    return False, (data.get("message") or data.get("error") or "远端接口返回失败")
            except Exception:
                pass
            return True, None
        except Exception as e:
            # 已拿到响应体（如 4xx/5xx）则保留它，否则记录连接异常
            if self._last_upload_response is None:
                self._last_upload_response = f"ERROR | {e}"
            return False, str(e)

    @staticmethod
    def _mark_uploaded(item: dict):
        item["uploaded"] = True
        item["upload_time"] = time.time()
        item["upload_error"] = None
        item["upload_quarantined"] = False

    @staticmethod
    def _mark_attempt(item: dict, error: str | None, allow_quarantine: bool = False):
        item["upload_attempts"] = item.get("upload_attempts", 0) + 1
        item["upload_error"] = error
        if allow_quarantine and item["upload_attempts"] >= UPLOAD_QUARANTINE_THRESHOLD:
            item["upload_quarantined"] = True

    @staticmethod
    def _is_size_related_error(error: str | None) -> bool:
        """判断上传失败是否由数据量过大导致（仅限真正的体积类错误）。

        注意：超时/连接重置等瞬时网络错误**不**计入此处——它们是可重试的，
        若误判为「数据过大」会在单篇批次时被永久隔离，造成文章漏上传。
        """
        if not error:
            return False
        err_lower = error.lower()
        indicators = [
            "413", "too large", "payload too large", "entity too large",
            "request entity too large", "content length",
        ]
        return any(ind in err_lower for ind in indicators)

    def _append_upload_log(self, record: dict):
        log = load_json(RSS_UPLOAD_LOG_FILE, [])
        if not isinstance(log, list):
            log = []
        log.insert(0, record)
        save_json(RSS_UPLOAD_LOG_FILE, log[:MAX_UPLOAD_LOG])

    def get_upload_log(self, limit: int = 50, account: str | None = None) -> list:
        log = load_json(RSS_UPLOAD_LOG_FILE, [])
        if not isinstance(log, list):
            return []
        if account:
            log = [
                r for r in log
                if isinstance(r, dict) and (
                    r.get("account") == account
                    or any(i.get("account") == account for i in r.get("items", []))
                )
            ]
        return log[:max(1, limit)]

    def _run_upload(self, history: list, trigger: str = "auto", account: str | None = None) -> dict:
        """上传编排器：以 history 为事实来源，原地标记上传/重试/隔离，并写审计日志。

        注意：本方法只修改 history 中的对象，不负责保存，由调用方统一保存。
        """
        from backend.config import get_settings

        settings = get_settings()
        result = {
            "success": True, "attempted": False, "count": 0,
            "succeeded": 0, "failed": 0, "quarantined": 0,
            "pending_count": self.count_pending(history, account), "error": None, "disabled": False,
        }

        if not settings.get("rss_upload_enabled", False):
            result["disabled"] = True
            return result

        if not (settings.get("rss_upload_url") or "").strip():
            result["success"] = False
            result["error"] = "RSS 上传接口地址未配置"
            return result

        candidates = self._collect_unuploaded(history, account)
        if not candidates:
            result["pending_count"] = 0
            return result

        # 构造上传载荷，无法读取正文的视为坏数据（计为一次尝试，达阈值即隔离）
        built = []
        for item in candidates:
            art = self._payload_for_item(item)
            if art:
                built.append((item, art))
            else:
                self._mark_attempt(item, "文章内容缺失或无法读取", allow_quarantine=True)

        succeeded = 0
        quarantined = 0
        last_error = None

        if built:
            # 自适应分批上传：初始批次 UPLOAD_INITIAL_BATCH_SIZE，失败时自动减半
            batch_size = min(UPLOAD_INITIAL_BATCH_SIZE, len(built))
            pos = 0

            while pos < len(built):
                chunk = built[pos:pos + batch_size]
                ok, err = self._post_articles([art for _, art in chunk], settings)

                if ok:
                    for item, _ in chunk:
                        self._mark_uploaded(item)
                    succeeded += len(chunk)
                    pos += len(chunk)
                else:
                    last_error = err
                    if batch_size > 1 and self._is_size_related_error(err):
                        # 疑似数据量过大，自动缩小批次并从当前位置重试
                        new_size = max(1, batch_size // 2)
                        logger.info("RSS 上传批次失败(疑似数据过大)，自动缩小批次: %d → %d", batch_size, new_size)
                        batch_size = new_size
                        continue
                    # 已缩至单条或非数据量问题 → 标记/隔离并跳过
                    for item, _ in chunk:
                        if batch_size == 1 and self._is_size_related_error(err):
                            # 单条仍因数据过大失败 → 判定为坏文章，立即隔离跳过
                            item["upload_quarantined"] = True
                            item["upload_error"] = err
                            logger.info("RSS 上传: 单篇文章过大已自动跳过 [%s]", item.get("title", ""))
                        else:
                            self._mark_attempt(item, err, allow_quarantine=False)
                    pos += len(chunk)
                    # 跳过坏文章后恢复初始批次大小，继续高效上传剩余文章
                    if batch_size == 1:
                        batch_size = UPLOAD_INITIAL_BATCH_SIZE

            # 整批反复失败后逐篇隔离：定位坏文章，避免阻塞其他文章
            needs_quarantine = any(
                not item.get("uploaded") and item.get("upload_attempts", 0) >= UPLOAD_QUARANTINE_THRESHOLD
                for item, _ in built
            )
            if needs_quarantine:
                failed_pairs = [
                    (item, art) for item, art in built
                    if not item.get("uploaded") and not item.get("upload_quarantined")
                ]
                if failed_pairs:
                    singles = [(item, *self._post_articles([art], settings)) for item, art in failed_pairs]
                    any_ok = any(ok_i for _, ok_i, _ in singles)
                    for item, ok_i, err_i in singles:
                        if ok_i:
                            self._mark_uploaded(item)
                            succeeded += 1
                        elif any_ok and item.get("upload_attempts", 0) >= UPLOAD_QUARANTINE_THRESHOLD:
                            # 其他文章能上传、唯独这篇逐篇也失败 → 判定为坏文章并隔离
                            item["upload_quarantined"] = True
                            item["upload_error"] = err_i
                        else:
                            item["upload_error"] = err_i

        quarantined = sum(1 for item in candidates if item.get("upload_quarantined"))
        failed = len(candidates) - succeeded

        record = {
            "time": time.time(),
            "trigger": trigger,
            "account": account,
            "attempted": len(candidates),
            "succeeded": succeeded,
            "failed": failed,
            "quarantined": quarantined,
            "success": failed == 0,
            "error": last_error,
            "response": self._last_upload_response,
            "items": [
                {
                    "url": item.get("link", ""),
                    "title": item.get("title", ""),
                    "account": item.get("account", ""),
                    "ok": bool(item.get("uploaded")),
                }
                for item in candidates[:50]
            ],
        }
        self._append_upload_log(record)
        logger.info(
            "RSS 上传[%s]: 成功 %d / 共 %d，隔离 %d%s",
            trigger, succeeded, len(candidates), quarantined,
            f"，错误: {last_error}" if last_error else "",
        )

        result.update({
            "success": failed == 0,
            "attempted": True,
            "count": succeeded,
            "succeeded": succeeded,
            "failed": failed,
            "quarantined": quarantined,
            "pending_count": self.count_pending(history, account),
            "error": last_error,
        })
        return result

    def _revive_quarantined(self, history: list, account: str | None = None) -> int:
        """解除隔离：把（指定账号的）已隔离文章重置为可重试状态，返回恢复数量。

        隔离一旦发生便没有自动恢复出口，瞬时故障误隔离的文章会永久漏传；
        强制上传时调用本方法，给这些文章再来一次机会。
        """
        revived = 0
        for item in history:
            if not isinstance(item, dict) or not item.get("upload_quarantined"):
                continue
            if account is not None and item.get("account") != account:
                continue
            item["upload_quarantined"] = False
            item["upload_attempts"] = 0
            item["upload_error"] = None
            revived += 1
        return revived

    def force_upload_all(self, nickname: str) -> dict:
        """强制上传该公众号所有待上传的文章（含此前被隔离的，同步）"""
        from backend.config import load_json as _load_json, save_json as _save_json, DOWNLOAD_HISTORY_FILE

        with self._history_lock:
            history = _load_json(DOWNLOAD_HISTORY_FILE, [])
            revived = self._revive_quarantined(history, nickname)
            if revived:
                logger.info("RSS 强制上传[%s]: 解除隔离 %d 篇，重新尝试上传", nickname, revived)
            result = self._run_upload(history, trigger="manual", account=nickname)
            _save_json(DOWNLOAD_HISTORY_FILE, history)
        if revived:
            result["revived"] = revived
        return result

    def upload_all_pending(self, trigger: str = "sweep") -> dict:
        """全局兜底上传：扫描所有账号(account=None)的待传文章并上传。

        捞回那些 account 不属于当前启用订阅、因而永远不会被按账号触发上传的文章。
        """
        from backend.config import load_json as _load_json, save_json as _save_json, DOWNLOAD_HISTORY_FILE

        with self._history_lock:
            history = _load_json(DOWNLOAD_HISTORY_FILE, [])
            result = self._run_upload(history, trigger=trigger, account=None)
            _save_json(DOWNLOAD_HISTORY_FILE, history)
        return result

    def _global_upload_sweep(self):
        """周期性兜底上传（仅在上传开启且处于抓取窗口内时执行）"""
        from backend.config import get_settings

        if not get_settings().get("rss_upload_enabled", False):
            return
        if not self.is_in_fetch_window():
            return
        self.upload_all_pending(trigger="sweep")

    # ── 抓取逻辑 ──────────────────────────────────────────

    def submit_fetch(self, sub: dict) -> bool:
        """提交抓取任务到线程池（自动去重，同一公众号不会重复提交）"""
        fakeid = sub.get("fakeid", "")
        with self._fetching_lock:
            if fakeid in self._fetching:
                logger.debug("RSS 抓取跳过 [%s]: 已在抓取队列中", sub.get("nickname", fakeid))
                return False
            self._fetching.add(fakeid)
        self._executor.submit(self._fetch_wrapper, sub)
        return True

    def _fetch_wrapper(self, sub: dict):
        """线程池执行入口：执行抓取并在完成后清理 _fetching 状态"""
        try:
            self._fetch_for_account(sub)
        except Exception as e:
            logger.error("RSS 抓取线程异常 [%s]: %s", sub.get("nickname", ""), e)
        finally:
            with self._fetching_lock:
                self._fetching.discard(sub.get("fakeid", ""))
                is_idle = len(self._fetching) == 0
            if is_idle:
                try:
                    from backend.runtime import release_memory
                    release_memory()
                except Exception:
                    pass

    @staticmethod
    def _is_short_wechat_url(norm_link: str) -> bool:
        return bool(norm_link and norm_link.startswith("https://mp.weixin.qq.com/s/") and "?" not in norm_link)

    def _fetch_for_account(self, sub: dict):
        """为单个订阅抓取最新文章并执行离线下载（由线程池调度）"""
        from backend.articles import _fetch_articles_page, _safe_account_dirname, merge_articles_into_list_cache
        from backend.downloader import download_single_article
        from backend.request_profile import sleep_throttled
        from backend.config import load_json, save_json, DOWNLOAD_HISTORY_FILE, OUTPUT_DIR, get_settings
        import random

        fakeid = sub["fakeid"]
        nickname = sub["nickname"]

        last_error = None
        list_fetch_failed = False
        new_count = 0
        dl_failed_count = 0
        last_dl_error = ""
        total_articles = sub.get("total_articles", 0)
        upload_result = None

        # 错峰延时：随机等待 3 到 8 秒，分散高并发请求，避免触发微信风控
        time.sleep(random.uniform(3.0, 8.0))

        try:
            existing = self.get_articles(nickname)
            existing_links = {normalize_wechat_url(a.get("link")) for a in existing if a.get("link")}

            # 加载历史记录，仅按归一化链接去重；仅当链接缺失时才回落到 (账号, 标题) 去重，
            # 避免同一天或历史上出现过同标题推文（含旧长链接）时误跳过新文章
            history = load_json(DOWNLOAD_HISTORY_FILE, [])
            history_links = set()
            history_no_link_titles = set()
            for item in history:
                if not isinstance(item, dict) or not item.get("success"):
                    continue
                h_link = normalize_wechat_url(item.get("link")) if item.get("link") else ""
                h_acc = item.get("account")
                h_title = item.get("title")
                if h_link:
                    history_links.add(h_link)
                elif h_acc and h_title:
                    history_no_link_titles.add((h_acc, h_title))

            new_articles = []
            observed_articles = []
            begin = 0
            count = 10
            max_pages = 5 # 限制最大翻页数，防死循环

            try:
                from backend.waterwall import is_waterwall_active
                for page_idx in range(max_pages):
                    res = None
                    page_err = None
                    for page_att in range(2):
                        try:
                            res = _fetch_articles_page(
                                fakeid,
                                begin=begin,
                                count=count,
                                account_name=nickname,
                                allow_cover_fallback=False,
                                wait_on_rate_limit=True,
                                bypass_cache=True,
                            )
                            page_err = None
                            break
                        except PermissionError:
                            raise
                        except Exception as pe:
                            page_err = pe
                            if is_waterwall_active() or page_att >= 1:
                                break
                            time.sleep(random.uniform(1.5, 3.0))

                    if page_err is not None:
                        list_fetch_failed = True
                        last_error = str(page_err)
                        logger.warning(
                            "RSS 列表 [%s] page=%d 拉取失败（保留前 %d 条已获取文章）: %s",
                            nickname, page_idx, len(observed_articles), page_err,
                        )
                        break

                    page_articles, _total, can_continue = res[0], res[1], res[2]
                    if not page_articles:
                        logger.info("RSS 列表 [%s] page=%d 空页停止 (can_continue=%s)", nickname, page_idx, can_continue)
                        break

                    observed_articles.extend(page_articles)
                    dup_count = 0
                    new_on_page = 0
                    last_is_dup = False
                    for art in page_articles:
                        link = art.get("link", "")
                        title = art.get("title", "")
                        norm_link = normalize_wechat_url(link)

                        if norm_link:
                            is_duplicate = norm_link in existing_links or norm_link in history_links
                        else:
                            is_duplicate = bool(title and (nickname, title) in history_no_link_titles)

                        last_is_dup = is_duplicate
                        if is_duplicate:
                            dup_count += 1
                        else:
                            new_articles.append(art)
                            new_on_page += 1
                            if norm_link:
                                existing_links.add(norm_link)
                            elif title:
                                history_no_link_titles.add((nickname, title))

                    logger.info(
                        "RSS 列表 [%s] page=%d begin=%d got=%d new=%d dup=%d can_continue=%s last_is_dup=%s",
                        nickname, page_idx, begin, len(page_articles), new_on_page, dup_count, can_continue, last_is_dup,
                    )

                    # 仅当上游无更多、或本页末尾已是已抓文章时停止翻页；
                    # 不因 len(page_articles) < count 或中间混入单条旧/置顶文章而提前结束
                    if not can_continue or (dup_count > 0 and last_is_dup):
                        break

                    begin += count
                    # 翻页间稍作延时，避免被微信风控
                    time.sleep(random.uniform(2.0, 4.5))

                if observed_articles:
                    try:
                        merged_cnt = merge_articles_into_list_cache(fakeid, nickname, observed_articles)
                        if merged_cnt > 0:
                            logger.info("RSS 同步列表缓存 [%s]: 新增 %d 条", nickname, merged_cnt)
                    except Exception as sync_e:
                        logger.debug("RSS 同步列表缓存失败 [%s]: %s", nickname, sync_e)

                if new_articles:
                    # 准备下载目录
                    settings = get_settings()
                    download_dir = Path(settings.get("download_dir") or str(OUTPUT_DIR))
                    out_dir = download_dir / _safe_account_dirname(nickname)
                    out_dir.mkdir(parents=True, exist_ok=True)

                    delay = settings.get("request_delay", 0.8)
                    max_retries = settings.get("max_retries", 3)

                    # 按时间升序排序（最旧的新文章先下载，保证顺序正确）
                    for i, art in enumerate(reversed(new_articles)):
                        link = art.get("link", "")
                        title = art.get("title", "")
                        if not link:
                            continue

                        norm_link = normalize_wechat_url(link)
                        review_id = art.get("id") or ""

                        # 尝试下载
                        success = False
                        downloaded_path = None
                        error_msg = ""
                        result = {}

                        for attempt in range(1, max_retries + 1):
                            try:
                                result = download_single_article(
                                    link, out_dir, title, review_id=review_id,
                                    publish_time_hint=art.get("update_time") or 0,
                                )
                                if result.get("success"):
                                    success = True
                                    downloaded_path = result.get("path")
                                    break
                                error_msg = result.get("error", "未知错误")
                            except Exception as e:
                                error_msg = str(e)
                            time.sleep(1)

                        # 寻找历史记录中是否已存在该链接或标题
                        existing_history_item = None
                        for item in history:
                            if isinstance(item, dict):
                                item_link = normalize_wechat_url(item.get("link", ""))
                                same_link = bool(norm_link and item_link == norm_link)
                                same_no_link_title = (
                                    (not norm_link or not item_link)
                                    and bool(title and item.get("account") == nickname and item.get("title") == title)
                                )
                                if same_link or same_no_link_title:
                                    existing_history_item = item
                                    break

                        is_permanent = result.get("is_permanent", False) if isinstance(result, dict) else False

                        if existing_history_item:
                            # 只有当新结果成功，或者之前也是失败时，才更新（避免用失败覆盖成功）
                            if success or not existing_history_item.get("success"):
                                existing_history_item["success"] = success
                                existing_history_item["time"] = time.time()
                                existing_history_item["error"] = error_msg if not success else None
                                existing_history_item["path"] = downloaded_path
                                existing_history_item["account"] = nickname
                                if result.get("cover_url"):
                                    existing_history_item["cover_url"] = result.get("cover_url")
                                if result.get("digest"):
                                    existing_history_item["digest"] = result.get("digest")
                                if result.get("publish_time"):
                                    existing_history_item["publish_time"] = result["publish_time"]
                                if "has_html" in result:
                                    existing_history_item["has_html"] = bool(result["has_html"])
                                if "has_markdown" in result:
                                    existing_history_item["has_markdown"] = bool(result["has_markdown"])
                                if "has_pdf" in result:
                                    existing_history_item["has_pdf"] = bool(result["has_pdf"])
                        else:
                            existing_history_item = {
                                "title": result.get("title") or title,
                                "link": link,
                                "account": nickname,
                                "success": success,
                                "time": time.time(),
                                "error": error_msg if not success else None,
                                "path": downloaded_path,
                                "cover_url": result.get("cover_url") or art.get("cover", ""),
                                "digest": result.get("digest") or art.get("digest", ""),
                                "publish_time": result.get("publish_time") or art.get("update_time", int(time.time())),
                                "has_html": result.get("has_html", True),
                                "has_markdown": result.get("has_markdown", False),
                                "has_pdf": result.get("has_pdf", False),
                            }
                            history.append(existing_history_item)
                            if norm_link:
                                history_links.add(norm_link)
                            elif title:
                                history_no_link_titles.add((nickname, title))

                        # 仅在下载成功，或该失败是永久性失败（如作者已删除/内容被屏蔽）时，才加入到订阅缓存列表中（防止重复重试）
                        if success or is_permanent:
                            rss_item = {
                                "title": result.get("title") or title,
                                "link": link,
                                "cover": result.get("cover_url") or art.get("cover", ""),
                                "digest": result.get("digest") or art.get("digest", ""),
                                "author": nickname,
                                "update_time": result.get("publish_time") or art.get("update_time", int(time.time())),
                                "path": downloaded_path or "",
                            }
                            existing.insert(0, rss_item)
                            new_count += 1
                        else:
                            dl_failed_count += 1
                            last_dl_error = error_msg or "下载失败"

                        # 避免抓取频率过快，加入长尾随机抖动延迟
                        if i < len(new_articles) - 1:
                            sleep_throttled(max(1.0, delay) + 0.5, min_delay=1.0)

            except PermissionError as e:
                list_fetch_failed = True
                last_error = "登录已过期"
                logger.warning("RSS 抓取跳过 [%s]: 登录已过期", nickname)
            except Exception as e:
                list_fetch_failed = True
                last_error = str(e)
                logger.warning("RSS 抓取失败 [%s]: %s", nickname, e)

            # 截断保留上限
            existing = existing[:MAX_ARTICLES_PER_ACCOUNT]
            self._save_articles(nickname, existing)
            
            # ── 提交阶段：加锁合并 + 上传 + 保存 ──
            _upload_fields = {"uploaded", "upload_time", "upload_error", "upload_quarantined", "upload_attempts"}
            with self._history_lock:
                # 重新读取磁盘版本，合并其他线程的并发修改
                disk_history = load_json(DOWNLOAD_HISTORY_FILE, [])
                disk_by_link = {
                    (normalize_wechat_url(it["link"]) or it["link"]): it for it in disk_history
                    if isinstance(it, dict) and it.get("link")
                }
                # 将本线程下载阶段的修改合并到磁盘版本中
                for item in history:
                    if not isinstance(item, dict) or not item.get("link"):
                        continue
                    link_key = normalize_wechat_url(item["link"]) or item["link"]
                    if link_key in disk_by_link:
                        disk_item = disk_by_link[link_key]
                        # 取本线程的下载字段，保留磁盘上的上传状态（可能被其他线程更新）
                        for key, value in item.items():
                            if key not in _upload_fields:
                                disk_item[key] = value
                    else:
                        disk_history.append(item)
                history = disk_history

                total_articles = sum(
                    1 for item in history
                    if isinstance(item, dict) and item.get("account") == nickname and item.get("success")
                )
                # 以下载历史为准上传（本轮新文章 + 历史中所有未上传/未隔离的文章会一并重试）
                upload_result = self._run_upload(history, trigger="auto", account=nickname)
                save_json(DOWNLOAD_HISTORY_FILE, history)

        except Exception as outer_e:
            if not last_error:
                last_error = str(outer_e)
            logger.warning("RSS 抓取失败 [%s]: %s", nickname, outer_e)

        # 写入状态更新
        with self._lock:
            subs = self.get_subscriptions()
            for s in subs:
                if s.get("fakeid") == fakeid:
                    now = time.time()
                    s["last_fetch_time"] = now
                    s["last_fetch_count"] = new_count
                    if dl_failed_count > 0 and not last_error:
                        last_error = f"{dl_failed_count} 篇新文章下载失败（将短时重试）: {last_dl_error}"
                    s["last_error"] = last_error
                    s["total_articles"] = total_articles
                    if list_fetch_failed or dl_failed_count > 0:
                        eff_interval = self.get_effective_interval_info(s).get("interval_minutes", 60)
                        retry_min = min(eff_interval, 10)
                        retry_low = max(3, retry_min // 2)
                        retry_high = max(5, retry_min)
                        s["next_fetch_time"] = now + random.randint(retry_low * 60, retry_high * 60)
                        s["scheduled_interval_minutes"] = eff_interval
                    else:
                        self._schedule_next_fetch(s, now)
                    if upload_result:
                        if upload_result.get("attempted", False):
                            s["last_upload_time"] = time.time()
                            s["last_upload_count"] = upload_result.get("count", 0)
                        s["last_upload_error"] = upload_result.get("error")
                        # 以该账号在下载历史中的实际状态为准（单一事实来源）
                        s["pending_upload_count"] = self.count_pending(history, nickname)
                        s["quarantined_count"] = self.count_quarantined(history, nickname)
                        s["last_upload_attempted"] = upload_result.get("attempted", False)
                        s["last_upload_disabled"] = upload_result.get("disabled", False)
                    break
            self._save_subscriptions(subs)

        if new_count > 0 or dl_failed_count > 0:
            logger.info("RSS 抓取并下载 [%s]: 新增 %d 篇，暂失败 %d 篇", nickname, new_count, dl_failed_count)

    # ── 调度循环 ──────────────────────────────────────────

    def _run_loop(self):
        logger.info("RSS 调度器已启动")
        last_sweep = 0.0
        last_trim = time.time()
        while not self._stop_event.is_set():
            try:
                self._tick()
                now = time.time()
                if now - last_sweep >= GLOBAL_UPLOAD_SWEEP_MINUTES * 60:
                    last_sweep = now
                    self._global_upload_sweep()
                # 每 3 分钟执行一次主动内存清理，归还 Linux 容器堆内存
                if now - last_trim >= 180:
                    last_trim = now
                    try:
                        from backend.runtime import release_memory
                        release_memory()
                    except Exception:
                        pass
            except Exception as e:
                logger.error("RSS 调度器异常: %s", e)
            # 每 5 秒检查一次是否有订阅需要执行
            self._stop_event.wait(5)
        logger.info("RSS 调度器已停止")

    @staticmethod
    def _safe_int(value, default: int = 0) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _safe_float(value, default: float = 0) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    @classmethod
    def _normalize_interval_minutes(cls, value) -> int:
        return max(1, cls._safe_int(value, 60))

    @classmethod
    def _get_interval_range_minutes(cls, interval_minutes: int) -> tuple[int, int]:
        interval = cls._normalize_interval_minutes(interval_minutes)
        jitter = max(1, round(interval * 0.25))
        return max(1, interval - jitter), interval + jitter

    @classmethod
    def _parse_hhmm(cls, value, allow_24: bool = False) -> int | None:
        if not isinstance(value, str):
            return None
        s = value.strip()
        if ":" not in s:
            return None
        parts = s.split(":", 1)
        if len(parts) != 2:
            return None
        try:
            hh = int(parts[0])
            mm = int(parts[1])
        except ValueError:
            return None
        if allow_24 and hh == 24 and mm == 0:
            return 1440
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return hh * 60 + mm
        return None

    @classmethod
    def _format_hhmm(cls, minutes: int) -> str:
        if minutes == 1440:
            return "24:00"
        minutes = max(0, min(1439, int(minutes)))
        return f"{minutes // 60:02d}:{minutes % 60:02d}"

    @classmethod
    def normalize_interval_schedules(cls, raw) -> list[dict]:
        """校验并规范化分时段抓取规则列表: [{start, end, interval_minutes}]"""
        if not isinstance(raw, list):
            return []
        normalized = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            start_m = cls._parse_hhmm(item.get("start"), allow_24=False)
            end_m = cls._parse_hhmm(item.get("end"), allow_24=True)
            if start_m is None or end_m is None or start_m == end_m:
                continue
            interval_m = cls._normalize_interval_minutes(item.get("interval_minutes", 60))
            normalized.append({
                "start": cls._format_hhmm(start_m),
                "end": cls._format_hhmm(end_m),
                "interval_minutes": interval_m,
            })
            if len(normalized) >= 12:
                break
        return normalized

    @classmethod
    def _match_schedule_slot(cls, schedules: list[dict], now_dt: datetime.datetime) -> dict | None:
        cur = now_dt.hour * 60 + now_dt.minute
        for rule in schedules:
            s = cls._parse_hhmm(rule.get("start"), allow_24=False)
            e = cls._parse_hhmm(rule.get("end"), allow_24=True)
            if s is None or e is None or s == e:
                continue
            matched = (s <= cur < e) if s < e else (cur >= s or cur < e)
            if matched:
                return dict(rule)
        return None

    def get_effective_interval_info(
        self,
        sub: dict,
        now_dt: datetime.datetime | None = None,
        settings: dict | None = None,
    ) -> dict:
        """按优先级解析当前时刻生效的抓取间隔: 单订阅分时段 > 全局分时段 > 默认间隔"""
        from backend.config import get_settings

        dt = now_dt or datetime.datetime.now()
        default_interval = self._normalize_interval_minutes(sub.get("interval_minutes", 60))

        if sub.get("schedule_enabled"):
            sub_schedules = self.normalize_interval_schedules(sub.get("interval_schedules"))
            slot = self._match_schedule_slot(sub_schedules, dt) if sub_schedules else None
            if slot:
                return {
                    "interval_minutes": self._normalize_interval_minutes(slot["interval_minutes"]),
                    "source": "subscription",
                    "slot": slot,
                    "schedules": sub_schedules,
                }
            return {
                "interval_minutes": default_interval,
                "source": "default",
                "slot": None,
                "schedules": sub_schedules,
            }

        cfg = settings if settings is not None else get_settings()
        if cfg.get("rss_interval_schedules_enabled"):
            global_schedules = self.normalize_interval_schedules(cfg.get("rss_interval_schedules"))
            slot = self._match_schedule_slot(global_schedules, dt) if global_schedules else None
            if slot:
                return {
                    "interval_minutes": self._normalize_interval_minutes(slot["interval_minutes"]),
                    "source": "global",
                    "slot": slot,
                    "schedules": global_schedules,
                }
            return {
                "interval_minutes": default_interval,
                "source": "default",
                "slot": None,
                "schedules": global_schedules,
            }

        return {
            "interval_minutes": default_interval,
            "source": "default",
            "slot": None,
            "schedules": [],
        }

    def _enrich_subscription(
        self,
        sub: dict,
        now_dt: datetime.datetime | None = None,
        settings: dict | None = None,
    ) -> dict:
        sub["schedule_enabled"] = bool(sub.get("schedule_enabled", False))
        sub["interval_schedules"] = self.normalize_interval_schedules(sub.get("interval_schedules"))
        info = self.get_effective_interval_info(sub, now_dt=now_dt, settings=settings)
        sub["effective_interval_minutes"] = info["interval_minutes"]
        sub["effective_schedule_source"] = info["source"]
        sub["effective_schedule_slot"] = info["slot"]
        return sub

    def _clamp_candidate_to_faster_boundary(
        self,
        sub: dict,
        base_ts: float,
        base_dt: datetime.datetime,
        candidate_ts: float,
        cur_interval: int,
        schedules: list[dict],
        settings: dict | None = None,
    ) -> float:
        if not schedules or candidate_ts <= base_ts:
            return candidate_ts
        day_midnight = base_dt.replace(hour=0, minute=0, second=0, microsecond=0)
        marks = set()
        for rule in schedules:
            s = self._parse_hhmm(rule.get("start"), allow_24=False)
            e = self._parse_hhmm(rule.get("end"), allow_24=True)
            if s is not None:
                marks.add(s)
            if e is not None:
                marks.add(e % 1440)
        if not marks:
            return candidate_ts

        total_days = max(1, int((candidate_ts - base_ts) // 86400) + 2)
        boundaries = []
        for day_offset in range(total_days + 1):
            day_start = day_midnight + datetime.timedelta(days=day_offset)
            for m in marks:
                b_dt = day_start + datetime.timedelta(minutes=m)
                b_ts = b_dt.timestamp()
                if base_ts < b_ts < candidate_ts:
                    boundaries.append((b_ts, b_dt))
        boundaries.sort(key=lambda item: item[0])

        for b_ts, b_dt in boundaries:
            next_info = self.get_effective_interval_info(sub, b_dt, settings=settings)
            next_interval = next_info["interval_minutes"]
            if next_interval < cur_interval:
                n_min_m, n_max_m = self._get_interval_range_minutes(next_interval)
                fast_from_base = base_ts + random.randint(n_min_m * 60, n_max_m * 60)
                stagger_at_boundary = b_ts + random.randint(0, min(120, n_min_m * 60))
                return min(candidate_ts, max(stagger_at_boundary, fast_from_base))
        return candidate_ts

    def _schedule_next_fetch(
        self,
        sub: dict,
        start_time: float | None = None,
        now_dt: datetime.datetime | None = None,
        settings: dict | None = None,
    ) -> float:
        if start_time is not None:
            base_ts = float(start_time)
            base_dt = now_dt or datetime.datetime.fromtimestamp(base_ts)
        else:
            base_dt = now_dt or datetime.datetime.now()
            base_ts = base_dt.timestamp()

        info = self.get_effective_interval_info(sub, base_dt, settings=settings)
        cur_interval = info["interval_minutes"]
        min_minutes, max_minutes = self._get_interval_range_minutes(cur_interval)
        candidate_ts = base_ts + random.randint(min_minutes * 60, max_minutes * 60)
        candidate_ts = self._clamp_candidate_to_faster_boundary(
            sub,
            base_ts,
            base_dt,
            candidate_ts,
            cur_interval,
            info["schedules"],
            settings=settings,
        )
        sub["next_fetch_time"] = candidate_ts
        sub["scheduled_interval_minutes"] = cur_interval
        return candidate_ts

    def _ensure_next_fetch_time(self, sub: dict, now: float) -> bool:
        if self._safe_float(sub.get("next_fetch_time"), 0) > 0:
            return False

        last_fetch = self._safe_float(sub.get("last_fetch_time"), 0)
        self._schedule_next_fetch(sub, last_fetch or now)
        return True

    def _apply_effective_schedule_if_changed(
        self,
        sub: dict,
        now: float,
        now_dt: datetime.datetime,
        settings: dict,
    ) -> bool:
        info = self.get_effective_interval_info(sub, now_dt, settings=settings)
        cur_interval = info["interval_minutes"]
        if (
            sub.get("scheduled_interval_minutes") == cur_interval
            and self._safe_float(sub.get("next_fetch_time"), 0) > 0
        ):
            return False

        last_fetch = self._safe_float(sub.get("last_fetch_time"), 0)
        if last_fetch > 0:
            min_minutes, max_minutes = self._get_interval_range_minutes(cur_interval)
            min_s = min_minutes * 60
            max_s = max_minutes * 60
            target = last_fetch + random.randint(min_s, max_s)
            if target <= now:
                target = now + random.randint(0, min(120, min_s))
            else:
                target = self._clamp_candidate_to_faster_boundary(
                    sub,
                    now,
                    now_dt,
                    target,
                    cur_interval,
                    info["schedules"],
                    settings=settings,
                )
            sub["next_fetch_time"] = target
            sub["scheduled_interval_minutes"] = cur_interval
        else:
            self._schedule_next_fetch(sub, now, now_dt=now_dt, settings=settings)
        return True

    def recalculate_schedules(self):
        """系统设置更新后，立即重算所有已启用订阅的下次抓取时间。"""
        from backend.config import get_settings

        settings = get_settings()
        now = time.time()
        now_dt = datetime.datetime.now()
        with self._lock:
            subs = self.get_subscriptions()
            changed = False
            for sub in subs:
                if not sub.get("enabled"):
                    continue
                sub["scheduled_interval_minutes"] = None
                if self._apply_effective_schedule_if_changed(sub, now, now_dt, settings):
                    changed = True
            if changed:
                self._save_subscriptions(subs)

    def _get_fetch_window_minutes(self, settings: dict | None = None) -> tuple[int, int]:
        from backend.config import get_settings

        cfg = settings if settings is not None else get_settings()
        start_hour = max(0, min(23, self._safe_int(cfg.get("rss_start_hour", 0), 0)))
        start_minute = max(0, min(59, self._safe_int(cfg.get("rss_start_minute", 0), 0)))
        end_hour = max(0, min(24, self._safe_int(cfg.get("rss_end_hour", 24), 24)))
        end_minute = 0 if end_hour == 24 else max(0, min(59, self._safe_int(cfg.get("rss_end_minute", 0), 0)))
        return start_hour * 60 + start_minute, end_hour * 60 + end_minute

    def is_in_fetch_window(self, now=None, settings: dict | None = None) -> bool:
        current = now or datetime.datetime.now()
        start_minute, end_minute = self._get_fetch_window_minutes(settings=settings)
        current_minute = current.hour * 60 + current.minute

        if start_minute <= end_minute:
            return start_minute <= current_minute < end_minute
        return current_minute >= start_minute or current_minute < end_minute

    def _tick(self, now_ts: float | None = None, now_dt: datetime.datetime | None = None):
        from backend.config import get_settings

        settings = get_settings()
        current_dt = now_dt or (datetime.datetime.fromtimestamp(now_ts) if now_ts is not None else datetime.datetime.now())
        if not self.is_in_fetch_window(current_dt, settings=settings):
            return

        now = float(now_ts) if now_ts is not None else time.time()
        due_subs = []

        with self._lock:
            subs = self.get_subscriptions()
            changed = False

            for sub in subs:
                if not sub.get("enabled"):
                    continue

                interval_minutes = self._normalize_interval_minutes(sub.get("interval_minutes", 60))
                if sub.get("interval_minutes") != interval_minutes:
                    sub["interval_minutes"] = interval_minutes
                    changed = True

                if self._apply_effective_schedule_if_changed(sub, now, current_dt, settings):
                    changed = True

                if self._ensure_next_fetch_time(sub, now):
                    changed = True

                if now >= self._safe_float(sub.get("next_fetch_time"), 0):
                    due_subs.append(dict(sub))

            if changed:
                self._save_subscriptions(subs)

        for sub in due_subs:
            self.submit_fetch(sub)


    # ── 启停控制 ──────────────────────────────────────────

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="rss-scheduler")
        self._thread.start()

    def stop(self):
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=5)
        self._executor.shutdown(wait=False)


# 全局单例
rss_scheduler = RssScheduler()
