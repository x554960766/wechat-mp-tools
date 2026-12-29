"""
抖音资源下载模块 — 纯 API 调用版本
移植自 douyin-downloader-rust 项目，使用直接 HTTP API 调用代替 Playwright 渲染

功能：
- 单条链接解析下载（视频/图文）
- 用户主页批量下载（游标分页，自动翻页）
- 纯 Python a_bogus 签名（无需 JS 引擎）
- 代理池 + 故障转移
"""

import os
import re
import json
import time
import random
import string
import threading
import subprocess
import urllib.parse
from pathlib import Path
from typing import Any
from flask import Blueprint, jsonify, request, g

import requests as http_requests

from backend.media_output import snapshot_media_layout
from backend.media_output import (media_stem, media_text_enabled, write_caption, media_folders_enabled,
                                  media_directory, allocate_media_path, media_item_lock, finish_media, known_media_paths)
from backend.config import (
    DATA_DIR, get_settings, get_proxy_config, get_proxy_url,
    get_proxies_dict, report_proxy_status, load_json, save_json
)
from backend.douyin_sign import sign_detail, sign_params, sign_secsdk_url

douyin_bp = Blueprint("douyin", __name__, url_prefix="/api/douyin")

# 抖音下载保存的主目录
DOUYIN_DIR = DATA_DIR / "douyin_downloads"
HISTORY_FILE = DATA_DIR / "douyin_history.json"
# 批量下载断点续传进度记录（按任务键持久化已下载的作品 ID）
PROGRESS_FILE = DATA_DIR / "douyin_progress.json"
_progress_lock = threading.Lock()

# ── 常量 ──────────────────────────────────────────────────

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/133.0.0.0 Safari/537.36"
)

REFERER = "https://www.douyin.com/"

# 抖音 API 端点
API_VIDEO_DETAIL = "https://www.douyin.com/aweme/v1/web/aweme/detail/"
API_MULTI_DETAIL = "https://www.douyin.com/aweme/v1/web/multi/aweme/detail/"
API_USER_POST = "https://www.douyin.com/aweme/v1/web/aweme/post/"
API_MIX_AWEME = "https://www.douyin.com/aweme/v1/web/mix/aweme/"
API_MUSIC_DETAIL = "https://www.douyin.com/aweme/v1/web/music/detail/"
API_WEBCAST_ROOM = "https://live.douyin.com/webcast/room/web/enter/"
API_REFLOW_EPISODE = "https://webcast.amemv.com/webcast/reflow/episode/info/"

# ── 全局任务状态管理 ──────────────────────────────────────

_task_state = {
    "status": "idle",          # idle / running / completed / failed / cancelled
    "task_type": "batch",      # batch / single / live
    "total": 0,
    "current_index": 0,
    "current_title": "",
    "logs": [],
    "downloaded_count": 0,
    "failed_count": 0,
    "start_time": 0,
    "duration_seconds": 0,
    "recorded_size": 0,
    "last_saved_path": "",
}
_task_lock = threading.Lock()
_task_cancel_event = threading.Event()  # 取消标志
_task_local = threading.local()
_download_activity_lock = threading.RLock()
_history_lock = threading.RLock()
_browser_api_lock = threading.Lock()
_queue_instance = None
_queue_init_lock = threading.Lock()


def _add_log(message: str):
    local_logger = getattr(_task_local, "logger", None)
    if local_logger:
        local_logger(message)
        return
    with _task_lock:
        timestamp = time.strftime("%H:%M:%S")
        _task_state["logs"].append(f"[{timestamp}] {message}")
        if len(_task_state["logs"]) > 300:
            _task_state["logs"] = _task_state["logs"][-300:]


def _set_task_state(status: str = None, total: int = None, current_index: int = None,
                     current_title: str = None, downloaded_count: int = None, failed_count: int = None,
                     task_type: str = None, duration_seconds: int = None, recorded_size: int = None,
                     last_saved_path: str = None):
    with _task_lock:
        if status is not None:
            _task_state["status"] = status
        if total is not None:
            _task_state["total"] = total
        if current_index is not None:
            _task_state["current_index"] = current_index
        if current_title is not None:
            _task_state["current_title"] = current_title
        if downloaded_count is not None:
            _task_state["downloaded_count"] = downloaded_count
        if failed_count is not None:
            _task_state["failed_count"] = failed_count
        if task_type is not None:
            _task_state["task_type"] = task_type
        if duration_seconds is not None:
            _task_state["duration_seconds"] = duration_seconds
        if recorded_size is not None:
            _task_state["recorded_size"] = recorded_size
        if last_saved_path is not None:
            _task_state["last_saved_path"] = last_saved_path


def _reset_task_state(total: int = 0, task_type: str = "batch"):
    with _task_lock:
        _task_state["status"] = "running"
        _task_state["task_type"] = task_type
        _task_state["total"] = total
        _task_state["current_index"] = 0
        _task_state["current_title"] = ""
        _task_state["logs"] = []
        _task_state["downloaded_count"] = 0
        _task_state["failed_count"] = 0
        _task_state["start_time"] = time.time()
        _task_state["duration_seconds"] = 0
        _task_state["recorded_size"] = 0
        _task_state["last_saved_path"] = ""
    _add_log(f"任务启动，共计需要处理 {total} 项内容" if task_type != "live" else "🔴 直播录制任务已启动")


def ensure_douyin_dirs():
    """确保抖音下载目录存在"""
    DOUYIN_DIR.mkdir(parents=True, exist_ok=True)


from backend.douyin_mstoken import get_real_ms_token

# Windows 禁用字符与控制字符; POSIX 只禁 / 与 NUL
_ILLEGAL_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_EDGE_STRIP_CHARS = ". "


def clean_filename(filename: str, max_length: int = 80) -> str:
    """清理文件名：只处理底层真正不能落盘的非法字符与控制字符，保留 #话题、连续空格等合法内容"""
    from backend.media_output import finalize_filename_component
    if not filename:
        return "untitled"
    filename = filename.replace("\n", " ").replace("\r", " ").replace("\t", " ")
    filename = _ILLEGAL_FILENAME_CHARS_RE.sub("_", filename)
    return finalize_filename_component(
        filename,
        max_chars=max_length,
        max_bytes=180,
        fallback="untitled",
        strip_chars=_EDGE_STRIP_CHARS,
    )


def generate_ms_token(size: int = 107) -> str:
    """生成有效 msToken（优先请求真实 Token 并自动降级）"""
    return get_real_ms_token(USER_AGENT)


def generate_verify_fp() -> str:
    """生成 verify_fp"""
    chars = string.ascii_lowercase + string.digits
    random_str = ''.join(random.choice(chars) for _ in range(16))
    return f"verify_0{random_str}"


def _save_douyin_history(history):
    from backend.douyin_queue import atomic_json
    atomic_json(HISTORY_FILE, history)


def add_history_item(title: str, item_type: str, file_path: str, size_bytes: int, source: str = "", aweme_id: str = ""):
    """保存下载记录到历史记录文件"""
    # 提取来源（优先使用传入的 source，否则从下载目录下的第一级子目录名提取）
    path_str = str(file_path)
    if not source:
        marker = "douyin_downloads/"
        idx = path_str.find(marker)
        if idx >= 0:
            rest = path_str[idx + len(marker):]
            parts = rest.split("/")
            if parts:
                source = parts[0]

    with _history_lock:
        history = load_json(HISTORY_FILE, [])
        record = {
            "title": title,
            "type": item_type,
            "path": str(file_path),
            "source": source,
            "size": f"{size_bytes / (1024 * 1024):.2f} MB" if size_bytes else "未知",
            "time": time.strftime("%Y-%m-%d %H:%M:%S")
        }
        from backend.douyin_locations import history_post_id, remember_location
        record["aweme_id"] = aweme_id or history_post_id(record) or ""
        # Keep the durable lookup even after the visible history's 150-item cap.
        remember_location(HISTORY_FILE.with_name("douyin_download_locations.json"), DOUYIN_DIR, record)
        history.insert(0, record)
        _save_douyin_history(history[:150])


def _download_locations(post_ids):
    from backend.douyin_locations import lookup_locations
    with _history_lock:
        history = load_json(HISTORY_FILE, [])
        return lookup_locations(post_ids, history if isinstance(history, list) else [], DOUYIN_DIR,
                                HISTORY_FILE.with_name("douyin_download_locations.json"))


# ── 断点续传进度记录 ──────────────────────────────────────

def _progress_downloaded_ids(key: str) -> list:
    """读取某个任务键下已下载的作品 ID 列表（如 post:<sec_uid> / mix:<mix_id>）"""
    if not key:
        return []
    with _progress_lock:
        entry = load_json(PROGRESS_FILE, {}).get(key) or {}
        ids = entry.get("downloaded") or []
        return list(ids) if isinstance(ids, list) else []


def _progress_mark(key: str, aweme_id: str):
    """将一个作品标记为已下载并立即持久化（断点续传依据之一，磁盘文件存在性检查兜底）"""
    if not key or not aweme_id or aweme_id == "unknown":
        return
    with _progress_lock:
        data = load_json(PROGRESS_FILE, {})
        if not isinstance(data, dict):
            data = {}
        entry = data.get(key)
        if not isinstance(entry, dict):
            entry = {}
        ids = entry.get("downloaded")
        if not isinstance(ids, list):
            ids = []
        if aweme_id not in ids:
            ids.append(aweme_id)
            entry["downloaded"] = ids
            entry["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
            data[key] = entry
            save_json(PROGRESS_FILE, data)


def _log_resume_status(task_label: str, all_items: list, progress_key: str):
    """批量任务收集完列表后，提示检测到的历史下载进度"""
    if not progress_key:
        return
    existing_ids = _progress_downloaded_ids(progress_key)
    if not existing_ids:
        return
    id_set = set(existing_ids)
    matched = 0
    for item in all_items:
        mid = str(item.get("aweme_id") or item.get("awemeId") or "")
        if mid and mid in id_set:
            matched += 1
    if matched > 0:
        _add_log(f"📂 {task_label}检测到历史下载进度：{matched} 个作品已下载过，将自动跳过并从上次进度继续")


# ── 抖音 API 客户端 ──────────────────────────────────────

class DouyinClient:
    """抖音 API 客户端 — 直接 HTTP 调用 + a_bogus 签名"""

    def __init__(self):
        self.session = http_requests.Session()
        
        # 加载用户设置中的 Cookie
        settings = get_settings()
        cookie = settings.get("douyin_cookie", "").strip()
        
        headers = self._get_common_headers()
        if cookie:
            headers["Cookie"] = cookie
            
        self.session.headers.update(headers)
        
        proxies = get_proxies_dict()
        if proxies:
            self.session.proxies.update(proxies)
        else:
            self.session.trust_env = False

        if "ttwid=" not in self.session.headers.get("Cookie", "") and not self.session.cookies.get("ttwid"):
            self.ensure_ttwid_cookie()

    def ensure_ttwid_cookie(self, force_refresh: bool = False) -> bool:
        """确保会话中含有有效的 ttwid 和 UIFID_TEMP，支持自动获取和受控自愈刷新"""
        try:
            if not force_refresh and ("ttwid=" in self.session.headers.get("Cookie", "") or self.session.cookies.get("ttwid")):
                return True
            resp = self.session.get("https://live.douyin.com/", timeout=8)
            ttwid = self.session.cookies.get("ttwid") or resp.cookies.get("ttwid")
            uifid = self.session.cookies.get("UIFID_TEMP") or resp.cookies.get("UIFID_TEMP")
            appended = []
            if ttwid and "ttwid=" not in self.session.headers.get("Cookie", ""):
                appended.append(f"ttwid={ttwid}")
            if uifid and "UIFID_TEMP=" not in self.session.headers.get("Cookie", ""):
                appended.append(f"UIFID_TEMP={uifid}")
            if appended:
                current_ck = self.session.headers.get("Cookie", "").strip()
                if current_ck:
                    self.session.headers["Cookie"] = f"{current_ck}; " + "; ".join(appended)
                else:
                    self.session.headers["Cookie"] = "; ".join(appended)
            return bool(ttwid)
        except Exception as e:
            _add_log(f"⚠️ 自动获取抖音匿名身份凭证失败: {e}")
            return False

    def get_uifid(self) -> str:
        """从 Cookie 或会话中提取有效 UIFID"""
        ck_str = self.session.headers.get("Cookie", "")
        for p in ck_str.split(";"):
            p = p.strip()
            if p.startswith("UIFID=") and not p.startswith("UIFID_TEMP="):
                return p.split("UIFID=", 1)[1].strip()
        return self.session.cookies.get("UIFID") or ""

    def _get_common_headers(self) -> dict:
        """通用请求头"""
        return {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Referer": REFERER,
            "User-Agent": USER_AGENT,
            "sec-fetch-site": "same-origin",
            "sec-fetch-mode": "cors",
            "sec-fetch-dest": "empty",
            "sec-ch-ua-platform": '"Windows"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua": '"Not(A:Brand";v="99", "Google Chrome";v="133", "Chromium";v="133"',
            "priority": "u=1, i",
        }

    def _get_common_params(self) -> dict:
        """通用请求参数"""
        return {
            "device_platform": "webapp",
            "aid": "6383",
            "channel": "channel_pc_web",
            "update_version_code": "170400",
            "pc_client_type": "1",
            "version_code": "190500",
            "version_name": "29.3.0",
            "cookie_enabled": "true",
            "screen_width": "1920",
            "screen_height": "1080",
            "browser_language": "zh-CN",
            "browser_platform": "Win32",
            "browser_name": "Chrome",
            "browser_version": "133.0.0.0",
            "browser_online": "true",
            "engine_name": "Blink",
            "engine_version": "133.0.0.0",
            "os_name": "Windows",
            "os_version": "10",
            "cpu_core_num": "16",
            "device_memory": "8",
            "platform": "PC",
            "downlink": "10",
            "effective_type": "4g",
            "round_trip_time": "50",
            "pc_libra_divert": "Windows",
            "support_h265": "1",
            "support_dash": "1",
            "disable_rs": "0",
            "need_filter_settings": "1",
            "list_type": "single",
            "msToken": generate_ms_token(),
            "verifyFp": generate_verify_fp(),
        }

    def _enrich_and_sign(self, params: dict, skip_sign: bool = False) -> dict:
        """补充通用参数并添加签名，返回字典"""
        all_params = self._get_common_params()
        all_params.update(params)

        if not skip_sign:
            try:
                # 构造用于签名的 query string
                query_parts = []
                for k, v in all_params.items():
                    query_parts.append(f"{k}={urllib.parse.quote(str(v))}")
                query = "&".join(query_parts)

                from backend.sign import sign_detail
                a_bogus = sign_detail(query, USER_AGENT)
                all_params["a_bogus"] = a_bogus
            except Exception as e:
                _add_log(f"⚠️ 签名生成失败: {e}")
                
        return all_params

    def api_get(self, url: str, params: dict, skip_sign: bool = False, timeout: int = 15) -> dict:
        """发起签名后的 GET 请求，返回 JSON（带 x-secsdk 签名与风控自愈重试）"""
        uifid = self.get_uifid()
        if uifid and "uifid" not in self.session.headers:
            self.session.headers["uifid"] = uifid

        for attempt in range(2):
            all_params = self._enrich_and_sign(params, skip_sign)
            try:
                if uifid:
                    qs = urllib.parse.urlencode(all_params)
                    full_req_url = f"{url}?{qs}" if qs else url
                    full_req_url = sign_secsdk_url(full_req_url, uifid=uifid)
                    resp = self.session.get(full_req_url, timeout=timeout)
                else:
                    resp = self.session.get(url, params=all_params, timeout=timeout)

                if resp.status_code == 403 or "Argus" in resp.text or "Uifid" in resp.text:
                    if attempt == 0:
                        _add_log("⚠️ 抖音请求受 Argus/风控拦截，自动刷新匿名凭证重试...")
                        self.ensure_ttwid_cookie(force_refresh=True)
                        continue
                resp.raise_for_status()
                
                # 抖音在未登录或Cookie失效且无有效签名时，可能会直接返回 0 字节的响应
                if len(resp.content) == 0:
                    if attempt == 0:
                        _add_log("⚠️ 抖音响应为空，自动刷新匿名凭证重试...")
                        self.ensure_ttwid_cookie(force_refresh=True)
                        continue
                    raise ValueError("未获取到有效数据。请检查是否已在左侧菜单「扫码登录」并获取有效 Cookie。")
                    
                try:
                    return resp.json()
                except Exception:
                    if b"\xe6\x9a\x82\xe6\x97\xb6\xe6\xb2\xa1\xe6\x9c\x89\xe6\x9b\xb4\xe5\xa4\x9a\xe4\xba\x86" in resp.content or "application/x-protobuf" in resp.headers.get("content-type", ""):
                        return {"status_code": 0, "aweme_list": [], "has_more": False}
                    if attempt == 0:
                        _add_log("⚠️ 抖音接口返回非 JSON 数据，重试刷新凭证...")
                        self.ensure_ttwid_cookie(force_refresh=True)
                        continue
                    raise ValueError("抖音接口返回非 JSON 数据，请确认是否已在左侧菜单「扫码登录」并获取有效 Cookie。")
            except ValueError as ve:
                raise Exception(str(ve))
            except Exception as e:
                err_str = str(e)
                if attempt == 0 and ("403" in err_str or "Argus" in err_str or "Forbidden" in err_str):
                    _add_log("⚠️ 抖音请求异常，自动刷新匿名凭证重试...")
                    self.ensure_ttwid_cookie(force_refresh=True)
                    continue
                raise Exception(f"API 请求失败: {url} — {str(e)}")

    def api_post(self, url: str, params: dict, data: dict = None, skip_sign: bool = False, timeout: int = 15) -> dict:
        """发起签名后的 POST 请求，返回 JSON（带 x-secsdk 签名与风控自愈重试）"""
        uifid = self.get_uifid()
        if uifid and "uifid" not in self.session.headers:
            self.session.headers["uifid"] = uifid

        for attempt in range(2):
            all_params = self._enrich_and_sign(params, skip_sign)
            try:
                if data is not None:
                    if uifid:
                        qs = urllib.parse.urlencode(all_params)
                        full_req_url = f"{url}?{qs}" if qs else url
                        full_req_url = sign_secsdk_url(full_req_url, uifid=uifid)
                        resp = self.session.post(full_req_url, data=data, timeout=timeout)
                    else:
                        resp = self.session.post(url, params=all_params, data=data, timeout=timeout)
                else:
                    if uifid:
                        full_req_url = sign_secsdk_url(url, uifid=uifid)
                        resp = self.session.post(full_req_url, data=all_params, timeout=timeout)
                    else:
                        resp = self.session.post(url, data=all_params, timeout=timeout)

                if resp.status_code == 403 or "Argus" in resp.text or "Uifid" in resp.text:
                    if attempt == 0:
                        _add_log("⚠️ 抖音请求受 Argus/风控拦截，自动刷新匿名凭证重试...")
                        self.ensure_ttwid_cookie(force_refresh=True)
                        continue
                resp.raise_for_status()
                
                if len(resp.content) == 0:
                    if attempt == 0:
                        _add_log("⚠️ 抖音响应为空，自动刷新匿名凭证重试...")
                        self.ensure_ttwid_cookie(force_refresh=True)
                        continue
                    raise ValueError("未获取到有效数据。请检查是否已在左侧菜单「扫码登录」并获取有效 Cookie。")
                    
                try:
                    return resp.json()
                except Exception:
                    if b"\xe6\x9a\x82\xe6\x97\xb6\xe6\xb2\xa1\xe6\x9c\x89\xe6\x9b\xb4\xe5\xa4\x9a\xe4\xba\x86" in resp.content or "application/x-protobuf" in resp.headers.get("content-type", ""):
                        return {"status_code": 0, "aweme_list": [], "has_more": False}
                    if attempt == 0:
                        _add_log("⚠️ 抖音接口返回非 JSON 数据，重试刷新凭证...")
                        self.ensure_ttwid_cookie(force_refresh=True)
                        continue
                    raise ValueError("抖音接口返回非 JSON 数据，请确认是否已在左侧菜单「扫码登录」并获取有效 Cookie。")
            except ValueError as ve:
                raise Exception(str(ve))
            except Exception as e:
                err_str = str(e)
                if attempt == 0 and ("403" in err_str or "Argus" in err_str or "Forbidden" in err_str):
                    _add_log("⚠️ 抖音请求异常，自动刷新匿名凭证重试...")
                    self.ensure_ttwid_cookie(force_refresh=True)
                    continue
                raise Exception(f"API 请求失败: {url} — {str(e)}")

    # ── 数据查询接口 ──────────────────────────────────────────

    def search_user(self, keyword: str, offset: int = 0) -> dict:
        """搜索用户"""
        import urllib.parse
        encoded_keyword = urllib.parse.quote(keyword)
        self.session.headers["Referer"] = f"https://www.douyin.com/jingxuan/search/{encoded_keyword}?type=user"
        params = {
            "keyword": keyword,
            "search_channel": "aweme_user_web",
            "search_source": "normal_search",
            "query_correct_type": "1",
            "is_filter_search": "0",
            "from_group_id": "",
            "offset": str(offset),
            "count": "10",
            "pc_search_top_1_params": '{"enable_ai_search_top_1":1}'
        }
        return self.api_get("https://www.douyin.com/aweme/v1/web/discover/search/", params, skip_sign=True)

    def get_user_detail(self, sec_uid: str) -> dict:
        """获取用户详情"""
        ref_url = f"https://www.douyin.com/user/{sec_uid}"
        self.session.headers["Referer"] = ref_url
        params = {
            "sec_user_id": sec_uid,
            "personal_center_strategy": "1",
            "source": "channel_pc_web"
        }
        try:
            return self.api_get("https://www.douyin.com/aweme/v1/web/user/profile/other/", params, skip_sign=True)
        except Exception as e:
            err_str = str(e)
            if "403" in err_str or "Argus" in err_str or "Uifid" in err_str or "Forbidden" in err_str:
                _add_log("⚠️ 抖音用户详情直连受风控拦截，自动切换至浏览器会话安全通道获取...")
                return self._fetch_via_browser("/aweme/v1/web/user/profile/other/", method="GET", params=params, referer=ref_url)
            raise

    def get_recommended_feed(self, count: int = 10, cursor: int = 0) -> dict:
        """获取推荐视频流"""
        self.session.headers["Referer"] = "https://www.douyin.com/?recommend=1"
        params = {
            "module_id": "3003101",
            "count": str(count),
            "pull_type": "0",
            "refresh_index": "1",
            "refer_type": "10",
            "use_lite_type": "2",
            "awemePcRecRawData": '{"is_xigua_user":0,"danmaku_switch_status":0,"is_client":false}'
        }
        if cursor > 0:
            params["cursor"] = str(cursor)
        return self.api_post("https://www.douyin.com/aweme/v2/web/module/feed/", params)

    def get_self_sec_uid(self) -> str:
        """获取登录用户自己的 sec_uid"""
        try:
            res = self.api_get("https://www.douyin.com/aweme/v1/web/user/profile/self/", {}, skip_sign=True)
            if res.get("status_code") == 0 and "user" in res:
                return res["user"].get("sec_uid", "")
        except Exception as e:
            _add_log(f"⚠️ 获取登录用户个人信息失败: {e}")
        return ""

    def get_liked_videos(self, sec_uid: str = "", max_cursor: int = 0, count: int = 18) -> dict:
        """获取点赞/喜欢视频列表 (支持本人及任意公开博主)"""
        if not sec_uid:
            sec_uid = self.get_self_sec_uid()

        params = {
            "sec_user_id": sec_uid,
            "max_cursor": str(max_cursor),
            "min_cursor": "0",
            "count": str(count),
            "whale_cut_token": "",
            "cut_version": "1",
            "publish_video_strategy_type": "2",
            "locate_query": "false"
        }
        ref_url = f"https://www.douyin.com/user/{sec_uid}" if sec_uid else "https://www.douyin.com/user/self"
        self.session.headers["Referer"] = ref_url

        try:
            res = self.api_get("https://www.douyin.com/aweme/v1/web/aweme/favorite/", params, skip_sign=True)
            if res.get("status_code") == 0 and res.get("aweme_list"):
                return res
        except Exception:
            pass

        # 切换至浏览器会话安全通道
        return self._fetch_liked_via_browser(sec_uid=sec_uid, max_cursor=max_cursor, count=count)

    def _fetch_liked_via_browser(self, sec_uid: str = "", max_cursor: int = 0, count: int = 18) -> dict:
        """通过后台浏览器会话获取点赞/喜欢视频列表 (支持本人及公开博主，自动激活 Tab 与无限滚动翻页)"""
        from playwright.sync_api import sync_playwright
        from backend.runtime import launch_chromium

        settings = get_settings()
        cookie_str = settings.get("douyin_cookie", "").strip()
        cookie_objs = []
        for item in cookie_str.split(";"):
            item = item.strip()
            if "=" in item:
                k, _, v = item.partition("=")
                if k.strip() and v.strip():
                    cookie_objs.append({
                        "name": k.strip(),
                        "value": v.strip(),
                        "domain": ".douyin.com",
                        "path": "/"
                    })

        self_uid = self.get_self_sec_uid()
        is_self = not sec_uid or sec_uid == "self" or (self_uid and sec_uid == self_uid)
        target_url = "https://www.douyin.com/user/self" if is_self else f"https://www.douyin.com/user/{sec_uid}"

        with sync_playwright() as p:
            browser = launch_chromium(p.chromium, headless=True, args=["--disable-blink-features=AutomationControlled"])
            try:
                context = browser.new_context(
                    user_agent=USER_AGENT,
                    viewport={"width": 1440, "height": 900}
                )
                if cookie_objs:
                    context.add_cookies(cookie_objs)
                page = context.new_page()

                captured_pages = []
                def on_res(resp):
                    if "favorite" in resp.url and resp.status == 200:
                        try:
                            data = resp.json()
                            if isinstance(data, dict) and data.get("status_code") == 0 and data.get("aweme_list"):
                                if not any(cp.get("max_cursor") == data.get("max_cursor") and len(cp.get("aweme_list", [])) == len(data.get("aweme_list", [])) for cp in captured_pages):
                                    captured_pages.append(data)
                        except Exception:
                            pass

                page.on("response", on_res)
                try:
                    page.goto(target_url, wait_until="domcontentloaded", timeout=15000)
                except Exception:
                    pass

                # 点击喜欢 Tab 触发第一页加载
                for _ in range(8):
                    if captured_pages:
                        break
                    try:
                        tab = page.locator("#semiTablike")
                        if tab.is_visible():
                            tab.click(force=True)
                    except Exception:
                        pass
                    time.sleep(0.8)

                # 如果请求的是非首页游标（翻页），通过滚动页面触发后续游标请求
                if max_cursor != 0 and str(max_cursor) != "0":
                    for _ in range(8):
                        found = False
                        for idx in range(len(captured_pages) - 1):
                            if str(captured_pages[idx].get("max_cursor")) == str(max_cursor):
                                found = True
                                break
                        if found:
                            break
                        page.evaluate("() => window.scrollBy(0, 4000)")
                        time.sleep(1.5)

                # 提取匹配游标的页数据
                result = None
                if max_cursor == 0 or str(max_cursor) == "0":
                    if captured_pages:
                        result = captured_pages[0]
                else:
                    for idx in range(len(captured_pages) - 1):
                        if str(captured_pages[idx].get("max_cursor")) == str(max_cursor):
                            result = captured_pages[idx + 1]
                            break
                    if not result and captured_pages:
                        result = captured_pages[-1]

                if not result:
                    result = {"status_code": 0, "aweme_list": [], "has_more": False, "max_cursor": 0}

                # 自动将最新产生的 Cookie 回写设置
                try:
                    updated_cookies = context.cookies()
                    if updated_cookies:
                        new_ck = "; ".join([f"{c['name']}={c['value']}" for c in updated_cookies])
                        settings["douyin_cookie"] = new_ck
                        save_settings(settings)
                except Exception:
                    pass

                return result
            finally:
                browser.close()

    def _fetch_via_browser(self, endpoint: str, method: str = "GET", params: dict = None, body: dict = None, referer: str = "") -> dict:
        with _browser_api_lock:
            return self._fetch_via_browser_impl(endpoint, method, params, body, referer)

    def _fetch_via_browser_impl(self, endpoint: str, method: str = "GET", params: dict = None, body: dict = None, referer: str = "") -> dict:
        """通过后台无头浏览器在已授权的上下文中执行 fetch 请求，以绕过 Argus/uifid 等高级风控拦截"""
        from playwright.sync_api import sync_playwright
        from backend.runtime import launch_chromium

        settings = get_settings()
        cookie_str = settings.get("douyin_cookie", "").strip()
        cookie_objs = []
        for item in cookie_str.split(";"):
            item = item.strip()
            if "=" in item:
                k, _, v = item.partition("=")
                if k.strip() and v.strip():
                    cookie_objs.append({
                        "name": k.strip(),
                        "value": v.strip(),
                        "domain": ".douyin.com",
                        "path": "/"
                    })

        ref_url = referer or "https://www.douyin.com/user/self?showTab=favorite_collection"

        with sync_playwright() as p:
            browser = launch_chromium(p.chromium, headless=True, args=["--disable-blink-features=AutomationControlled"])
            try:
                context = browser.new_context(
                    user_agent=USER_AGENT
                )
                if cookie_objs:
                    context.add_cookies(cookie_objs)
                page = context.new_page()
                try:
                    page.goto(ref_url, wait_until="domcontentloaded", timeout=12000)
                except Exception:
                    pass

                # 构建请求参数
                fetch_url = endpoint
                fetch_params = {}
                if "/aweme/" in endpoint:
                    fetch_params = {
                        "device_platform": "webapp",
                        "aid": "6383",
                        "channel": "channel_pc_web",
                    }
                if params:
                    fetch_params.update(params)

                if fetch_params:
                    import urllib.parse
                    qs = urllib.parse.urlencode(fetch_params)
                    fetch_url = f"{endpoint}?{qs}" if "?" not in endpoint else f"{endpoint}&{qs}"

                body_str = None
                if body:
                    import urllib.parse
                    body_str = urllib.parse.urlencode(body)

                res = {}
                for _ in range(3):
                    try:
                        res = page.evaluate("""async ({url, method, bodyStr}) => {
                            let lastErr = '';
                            for (let i = 0; i < 6; i++) {
                                try {
                                    const opts = {
                                        method: method,
                                        headers: {
                                            'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8'
                                        }
                                    };
                                    if (bodyStr && method.toUpperCase() !== 'GET') {
                                        opts.body = bodyStr;
                                    }
                                    const resp = await window.fetch(url, opts);
                                    const text = await resp.text();
                                    if (text.startsWith('{')) {
                                        return JSON.parse(text);
                                    }
                                    lastErr = text.slice(0, 150);
                                } catch (e) {
                                    lastErr = e.message;
                                }
                                await new Promise(r => setTimeout(r, 600));
                            }
                            return { status_code: -1, error: lastErr || 'SecSDK initialization timeout' };
                        }""", {"url": fetch_url, "method": method, "bodyStr": body_str})
                        break
                    except Exception as eval_err:
                        if "destroyed" in str(eval_err) or "navigation" in str(eval_err):
                            time.sleep(1)
                            continue
                        raise eval_err

                # 自动将浏览器更新产生的最新 Cookie 写回设置及会话
                try:
                    updated_cookies = context.cookies()
                    if updated_cookies:
                        new_ck = "; ".join([f"{c['name']}={c['value']}" for c in updated_cookies])
                        settings["douyin_cookie"] = new_ck
                        save_settings(settings)
                        self.session.headers["Cookie"] = new_ck
                except Exception:
                    pass

                return res or {}
            finally:
                browser.close()

    def get_collected_videos(self, cursor: int = 0, count: int = 18) -> dict:
        """获取收藏视频列表 (需要登录)"""
        params = {
            "cursor": str(cursor),
            "count": str(count)
        }

        # 添加特殊的 headers
        self.session.headers.update({
            "Referer": "https://www.douyin.com/user/self?from_tab_name=main&showTab=favorite_collection",
            "Origin": "https://www.douyin.com",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"
        })

        body_data = {
            "cursor": str(cursor),
            "count": str(count)
        }

        try:
            return self.api_post("https://www.douyin.com/aweme/v1/web/aweme/listcollection/", params, data=body_data)
        except Exception as e:
            err_str = str(e)
            if "403" in err_str or "Argus" in err_str or "Uifid" in err_str or "Forbidden" in err_str:
                _add_log(f"⚠️ 抖音收藏直连受风控拦截，自动切换至浏览器会话安全通道获取 (cursor={cursor})...")
                return self._fetch_via_browser("/aweme/v1/web/aweme/listcollection/", method="POST", body=body_data)
            raise


    def get_collect_folders(self, cursor: int = 0, count: int = 10) -> dict:
        """获取收藏夹列表 (需要登录)"""
        params = {
            "cursor": str(cursor),
            "count": str(count)
        }
        self.session.headers.update({
            "Referer": "https://www.douyin.com/user/self?showTab=favorite_collection",
            "Origin": "https://www.douyin.com"
        })
        try:
            return self.api_get("https://www.douyin.com/aweme/v1/web/collects/list/", params)
        except Exception as e:
            err_str = str(e)
            if "403" in err_str or "Argus" in err_str or "Uifid" in err_str or "Forbidden" in err_str:
                _add_log("⚠️ 抖音收藏夹直连受风控拦截，自动切换至浏览器会话安全通道获取...")
                return self._fetch_via_browser("/aweme/v1/web/collects/list/", method="GET", params=params)
            raise


    def get_collect_folder_videos(self, collect_id: str, cursor: int = 0, count: int = 18) -> dict:
        """获取特定收藏夹下的视频列表 (需要登录)"""
        params = {
            "collect_id": str(collect_id),
            "collects_id": str(collect_id),
            "cursor": str(cursor),
            "count": str(count)
        }
        self.session.headers.update({
            "Referer": f"https://www.douyin.com/collection/{collect_id}",
            "Origin": "https://www.douyin.com"
        })
        try:
            return self.api_get("https://www.douyin.com/aweme/v1/web/collects/video/list/", params)
        except Exception as e:
            err_str = str(e)
            if "403" in err_str or "Argus" in err_str or "Uifid" in err_str or "Forbidden" in err_str:
                _add_log(f"⚠️ 抖音收藏夹视频直连受风控拦截，自动切换至浏览器会话安全通道获取 (collect_id={collect_id})...")
                return self._fetch_via_browser("/aweme/v1/web/collects/video/list/", method="GET", params=params, referer=f"https://www.douyin.com/collection/{collect_id}")
            raise

    def get_collected_mixes(self, cursor: int = 0, count: int = 18) -> dict:
        """获取收藏合集列表 (对应 collectmix 模式，需要登录)"""
        params = {
            "cursor": str(cursor),
            "count": str(count)
        }
        ref_url = "https://www.douyin.com/user/self?showTab=favorite_collection"
        self.session.headers.update({
            "Referer": ref_url,
            "Origin": "https://www.douyin.com"
        })
        try:
            return self.api_get("https://www.douyin.com/aweme/v1/web/mix/listcollection/", params)
        except Exception as e:
            err_str = str(e)
            if "403" in err_str or "Argus" in err_str or "Uifid" in err_str or "Forbidden" in err_str:
                _add_log(f"⚠️ 抖音收藏合集直连受风控拦截，自动切换至浏览器会话安全通道获取 (cursor={cursor})...")
                return self._fetch_via_browser("/aweme/v1/web/mix/listcollection/", method="GET", params=params, referer=ref_url)
            raise


    # ── 链接解析 ──────────────────────────────────────────

    def resolve_share_url(self, url: str) -> str:
        """解析抖音分享链接（短链重定向到最终 URL）"""
        url_clean = url.strip()
        # 1. 优先精准匹配 v.douyin.com 短链 (避免后接的口令、标签、冒号等字符影响)
        v_match = re.search(r"https?://v\.douyin\.com/[A-Za-z0-9_\-]+/?", url_clean)
        if v_match:
            target = v_match.group(0)
        else:
            match = re.search(r"https?://[a-zA-Z0-9.\-_]+(?::\d+)?(?:/[^\s<>'\"\u4e00-\u9fa5]*)?", url_clean)
            if not match:
                return url_clean
            target = match.group(0).rstrip("，。！？；、,.!;:")

        try:
            resp = self.session.get(target, allow_redirects=True, timeout=10)
            if "douyin.com" in resp.url:
                return resp.url
            for h in resp.history:
                loc = h.headers.get("Location", "")
                if "douyin.com" in loc:
                    return loc
            return resp.url
        except Exception:
            try:
                resp = self.session.get(target, allow_redirects=False, timeout=8)
                loc = resp.headers.get("Location", "")
                if loc:
                    return loc
            except Exception:
                pass
            return target

    @staticmethod
    def extract_aweme_id(url: str) -> str:
        """从 URL 中提取 aweme_id 或回放 ID"""
        url = url.strip()
        # 纯数字
        if re.match(r"^\d+$", url):
            return url
        # 各种 URL 格式（含短视频、图文、直播回放 vsdetail 与 episode）
        patterns = [
            r"vsdetail/(\d+)",
            r"reflow/episode/(\d+)",
            r"episode/(\d+)",
            r"episode_id=(\d+)",
            r"video/(\d+)",
            r"note/(\d+)",
            r"slides/(\d+)",
            r"itemId=(\d+)",
            r"item_id=(\d+)",
            r"aweme_id=(\d+)",
            r"modal_id=(\d+)",
            r"/(\d{18,21})",
        ]
        for pattern in patterns:
            m = re.search(pattern, url)
            if m:
                return m.group(1)
        return ""

    @staticmethod
    def extract_live_room_id(url: str) -> str:
        """从 URL 中提取直播间 room_id / web_rid"""
        url = url.strip()
        patterns = [
            r"live\.douyin\.com/(\d+)",
            r"/follow/live/(\d+)",
            r"webcast/reflow/(\d+)",
            r"room_id=(\d+)",
            r"web_rid=(\d+)",
        ]
        for pattern in patterns:
            m = re.search(pattern, url)
            if m:
                return m.group(1)
        return ""

    # ── 单条作品详情 API ──────────────────────────────────

    @staticmethod
    def extract_aweme_from_html(html: str, aweme_id: str = "") -> dict:
        """从抖音网页 HTML (SSR/RSC) 中提取单条作品详情字典"""
        if not html:
            return {}

        # 1. 优先尝试从 self.__pace_f.push (Next.js React Server Components) 提取
        for m in re.finditer(r"self\.__pace_f\.push\(\[1,\s*\"(.*?)\"\s*\]\)", html, re.DOTALL):
            chunk = m.group(1)
            if "detail" in chunk and ("awemeId" in chunk or "aweme_id" in chunk or (aweme_id and aweme_id in chunk)):
                try:
                    unescaped = json.loads("\"" + chunk + "\"")
                    colon = unescaped.find(":")
                    candidate_str = unescaped[colon + 1:] if colon != -1 else unescaped
                    first_bracket = -1
                    for idx, ch in enumerate(candidate_str):
                        if ch in ("[", "{"):
                            first_bracket = idx
                            break
                    if first_bracket != -1:
                        raw_json = candidate_str[first_bracket:].rstrip("\n\r ")
                        obj = None
                        try:
                            obj = json.loads(raw_json)
                        except Exception:
                            for end_idx in range(len(raw_json), max(0, len(raw_json) - 60), -1):
                                try:
                                    obj = json.loads(raw_json[:end_idx])
                                    break
                                except Exception:
                                    pass

                        if obj:
                            def find_aweme(node):
                                if isinstance(node, dict):
                                    if "aweme" in node and isinstance(node["aweme"], dict) and "detail" in node["aweme"]:
                                        return node["aweme"]["detail"]
                                    if "detail" in node and isinstance(node["detail"], dict):
                                        if "awemeId" in node["detail"] or "aweme_id" in node["detail"] or "images" in node["detail"] or "video" in node["detail"]:
                                            return node["detail"]
                                    if "aweme_detail" in node and isinstance(node["aweme_detail"], dict):
                                        return node["aweme_detail"]
                                    for v in node.values():
                                        res = find_aweme(v)
                                        if res: return res
                                elif isinstance(node, list):
                                    for item in node:
                                        res = find_aweme(item)
                                        if res: return res
                                return None

                            target_detail = find_aweme(obj)
                            if target_detail and (target_detail.get("awemeId") or target_detail.get("aweme_id")):
                                return target_detail
                except Exception:
                    pass

        # 2. 尝试从 RENDER_DATA 提取
        render_match = re.search(r"<script id=\"RENDER_DATA\"[^>]*>(.*?)</script>", html, re.DOTALL)
        if render_match:
            try:
                raw_data = render_match.group(1).strip()
                decoded = urllib.parse.unquote(raw_data)
                data = json.loads(decoded)

                def find_in_render(node):
                    if isinstance(node, dict):
                        if "aweme_detail" in node and isinstance(node["aweme_detail"], dict):
                            return node["aweme_detail"]
                        if "detail" in node and isinstance(node["detail"], dict):
                            if "awemeId" in node["detail"] or "aweme_id" in node["detail"] or "video" in node["detail"]:
                                return node["detail"]
                        for v in node.values():
                            res = find_in_render(v)
                            if res: return res
                    elif isinstance(node, list):
                        for item in node:
                            res = find_in_render(item)
                            if res: return res
                    return None

                target_detail = find_in_render(data)
                if target_detail:
                    return target_detail
            except Exception:
                pass

        # 3. 尝试从 window._ROUTER_DATA 提取
        router_match = re.search(r"window\._ROUTER_DATA\s*=\s*(.*?)</script>", html, re.DOTALL)
        if router_match:
            try:
                data = json.loads(router_match.group(1).rstrip("; \n\r"))

                def find_in_router(node):
                    if isinstance(node, dict):
                        if "aweme_detail" in node and isinstance(node["aweme_detail"], dict):
                            return node["aweme_detail"]
                        if "item_list" in node and isinstance(node["item_list"], list):
                            if node["item_list"]:
                                return node["item_list"][0]
                        for v in node.values():
                            res = find_in_router(v)
                            if res: return res
                    elif isinstance(node, list):
                        for item in node:
                            res = find_in_router(item)
                            if res: return res
                    return None

                target_detail = find_in_router(data)
                if target_detail:
                    return target_detail
            except Exception:
                pass

        return {}

    def get_video_detail(self, aweme_id: str, share_url: str = "") -> dict:
        """获取单条作品详情（多通道高可靠解析：API + x-secsdk -> 网页SSR/RSC直出 -> 无头浏览器网页渲染）"""
        # 1. 优先调用带 x-secsdk-web-signature / uifid 的 API 接口（极速直接返回）
        try:
            data = self.api_get(API_VIDEO_DETAIL, {
                "aweme_id": aweme_id,
            }, skip_sign=False)

            if data.get("status_code") == 0 and data.get("aweme_detail"):
                return data["aweme_detail"]
        except Exception:
            pass

        # 2. 网页直出 SSR / RSC 解析通道（无需无头浏览器，秒级提取）
        urls_to_try = []
        if share_url and ("note/" in share_url or "video/" in share_url):
            urls_to_try.append(share_url)
        urls_to_try.extend([
            f"https://www.douyin.com/note/{aweme_id}",
            f"https://www.douyin.com/video/{aweme_id}",
        ])

        page_headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Referer": "https://www.douyin.com/",
        }

        for p_url in urls_to_try:
            try:
                resp = self.session.get(p_url, headers=page_headers, allow_redirects=True, timeout=10)
                if resp.status_code == 200 and len(resp.text) > 5000:
                    d = DouyinClient.extract_aweme_from_html(resp.text, aweme_id)
                    if d:
                        return d
            except Exception:
                pass

        # 3. multi detail API 兜底
        try:
            data = self.api_get(API_MULTI_DETAIL, {
                "aweme_ids": f"[{aweme_id}]",
                "request_source": "200",
            }, skip_sign=False)

            if data.get("status_code") == 0:
                details = data.get("aweme_details", [])
                if details:
                    for d in details:
                        if d.get("aweme_id") == aweme_id or d.get("awemeId") == aweme_id:
                            return d
                    return details[0]
        except Exception:
            pass

        # 4. 终极兜底：通过后台无头浏览器渲染页面并提取完整数据
        try:
            _add_log(f"⚠️ 正在通过无头浏览器安全渲染通道获取作品 {aweme_id} 详情...")
            from playwright.sync_api import sync_playwright
            from backend.runtime import launch_chromium

            settings = get_settings()
            cookie_str = settings.get("douyin_cookie", "").strip()
            cookie_objs = []
            for item in cookie_str.split(";"):
                item = item.strip()
                if "=" in item:
                    k, _, v = item.partition("=")
                    if k.strip() and v.strip():
                        cookie_objs.append({
                            "name": k.strip(),
                            "value": v.strip(),
                            "domain": ".douyin.com",
                            "path": "/"
                        })

            browser_urls = urls_to_try or [f"https://www.douyin.com/video/{aweme_id}"]
            with sync_playwright() as p:
                browser = launch_chromium(p.chromium, headless=True, args=["--disable-blink-features=AutomationControlled"])
                try:
                    context = browser.new_context(user_agent=USER_AGENT)
                    if cookie_objs:
                        context.add_cookies(cookie_objs)
                    page = context.new_page()

                    for b_url in browser_urls:
                        try:
                            page.goto(b_url, wait_until="domcontentloaded", timeout=12000)
                            page_html = page.content()
                            d = DouyinClient.extract_aweme_from_html(page_html, aweme_id)
                            if d:
                                # 自动回写更新 Cookie
                                try:
                                    new_cookies = context.cookies()
                                    if new_cookies:
                                        new_ck = "; ".join([f"{c['name']}={c['value']}" for c in new_cookies])
                                        settings["douyin_cookie"] = new_ck
                                        save_settings(settings)
                                        self.session.headers["Cookie"] = new_ck
                                except Exception:
                                    pass
                                return d
                        except Exception:
                            pass
                finally:
                    browser.close()
        except Exception as be:
            _add_log(f"⚠️ 无头浏览器渲染解析异常: {be}")

        raise Exception(f"无法获取作品 {aweme_id} 的详情，可能需要有效的 Cookie 或作品已删除")

    # ── 直播与回放 API ──────────────────────────────────

    def get_live_room_info(self, room_id: str, sec_user_id: str = "") -> dict:
        """获取直播间信息与实时流地址（多通道兜底）"""
        # 1. 尝试从 webcast.amemv.com/douyin/webcast/reflow/ 提取 RSC 页面渲染数据
        try:
            room = self._extract_room_from_webcast(room_id, sec_user_id)
            if room:
                return {"room": room, "user": room.get("owner") or room.get("ownerUser") or {}}
        except Exception:
            pass

        # 2. 尝试 live.douyin.com 网页 HTML 提取
        try:
            room = self._extract_room_from_live_web(room_id)
            if room:
                return {"room": room, "user": room.get("owner") or room.get("ownerUser") or {}}
        except Exception:
            pass

        # 3. 尝试 live.douyin.com API 接口
        self.session.headers["Referer"] = f"https://live.douyin.com/{room_id}"
        params = {
            "aid": "6383",
            "app_name": "douyin_web",
            "live_id": "1",
            "device_platform": "web",
            "language": "zh-CN",
            "enter_from": "web_live",
            "cookie_enabled": "true",
            "screen_width": "1920",
            "screen_height": "1080",
            "browser_language": "zh-CN",
            "browser_platform": "MacIntel",
            "browser_name": "Chrome",
            "browser_version": "120.0.0.0",
            "web_rid": room_id,
            "room_id_str": room_id,
        }
        if sec_user_id:
            params["sec_user_id"] = sec_user_id

        try:
            res = self.api_get(API_WEBCAST_ROOM, params, skip_sign=True)
            if res.get("status_code") == 0 and "data" in res:
                data_obj = res.get("data", {})
                if "data" in data_obj and isinstance(data_obj["data"], list) and len(data_obj["data"]) > 0:
                    return data_obj["data"][0]
                return data_obj
        except Exception:
            pass

        return {}

    def _extract_room_from_webcast(self, room_id: str, sec_user_id: str = "") -> dict:
        """从 webcast.amemv.com reflow 页面提取直播间数据"""
        url = f"https://webcast.amemv.com/douyin/webcast/reflow/{room_id}"
        if sec_user_id:
            url += f"?sec_user_id={sec_user_id}"
        resp = self.session.get(url, timeout=10)
        resp.encoding = "utf-8"
        html = resp.text

        # 1. 查找 RSC payload (self.__rsc_f.push)
        rsc_chunks = re.findall(r"self\.__rsc_f\.push\(\[1,\s*\"(.*?)\"\]\)", html, re.DOTALL)
        if rsc_chunks:
            full_text = ""
            for c in rsc_chunks:
                try:
                    full_text += json.loads(f"\"{c}\"")
                except Exception:
                    full_text += c
            idx = full_text.find("\"room\":{")
            if idx != -1:
                start = idx + 7
                depth = 0
                end = start
                for i in range(start, len(full_text)):
                    if full_text[i] == "{":
                        depth += 1
                    elif full_text[i] == "}":
                        depth -= 1
                        if depth == 0:
                            end = i + 1
                            break
                room_str = full_text[start:end]
                room = json.loads(room_str)
                return room

        # 2. 查找 RENDER_DATA
        render_match = re.search(r'<script\s+id="RENDER_DATA"\s+type="application/json">([^<]+)</script>', html)
        if render_match:
            raw_data = urllib.parse.unquote(render_match.group(1))
            data = json.loads(raw_data)
            if isinstance(data, dict):
                for v in data.values():
                    if isinstance(v, dict) and "room" in v:
                        return v["room"]
        return {}

    def _extract_room_from_live_web(self, room_id: str) -> dict:
        """从 live.douyin.com 页面提取直播间数据"""
        url = f"https://live.douyin.com/{room_id}"
        resp = self.session.get(url, timeout=10)
        resp.encoding = "utf-8"
        html = resp.text

        render_match = re.search(r'<script\s+id="RENDER_DATA"\s+type="application/json">([^<]+)</script>', html)
        if render_match:
            raw_data = urllib.parse.unquote(render_match.group(1))
            data = json.loads(raw_data)
            if isinstance(data, dict):
                for v in data.values():
                    if isinstance(v, dict) and "room" in v:
                        return v["room"]
        return {}

    def get_replay_detail(self, replay_id: str) -> dict:
        """获取直播回放/剧集详情（多通道兜底）"""
        # 1. 首先尝试普通 video_detail (很多 vsdetail 在 aweme/detail 中可直接查到)
        try:
            detail = self.get_video_detail(replay_id)
            if detail:
                detail["is_live_replay"] = True
                return detail
        except Exception:
            pass

        # 2. 尝试 webcast episode info 接口
        try:
            res = self.api_get(API_REFLOW_EPISODE, {
                "episode_id": replay_id,
            }, skip_sign=True)
            if res.get("status_code") == 0 and "data" in res:
                ep_data = res.get("data", {})
                detail = self._adapt_episode_to_aweme(ep_data, replay_id)
                if detail:
                    return detail
        except Exception:
            pass

        # 3. 尝试网页 HTML 提取渲染数据 (RENDER_DATA / _ROUTER_DATA)
        try:
            detail = self._fetch_vsdetail_from_html(replay_id)
            if detail:
                return detail
        except Exception:
            pass

        raise Exception(f"无法获取回放作品 {replay_id} 的详情，可能需要有效的 Cookie 或回放已过期/被删除")

    def _adapt_episode_to_aweme(self, ep_data: dict, replay_id: str) -> dict:
        """将 webcast episode 数据格式适配为标准 aweme_detail"""
        item = ep_data.get("episode") or ep_data.get("item") or ep_data
        user = ep_data.get("user") or item.get("user") or item.get("author") or {}
        title = item.get("title") or item.get("desc") or f"直播回放_{replay_id}"

        video_info = item.get("video") or {}
        play_addr = video_info.get("play_addr") or {}
        url_list = play_addr.get("url_list") or []
        if not url_list and "stream_url" in item:
            flv_map = item["stream_url"].get("flv_pull_url") or {}
            url_list = list(flv_map.values())

        return {
            "aweme_id": replay_id,
            "desc": title,
            "author": {
                "nickname": user.get("nickname") or "未知主播",
                "sec_uid": user.get("sec_uid") or "",
            },
            "video": {
                "play_addr": {
                    "url_list": url_list
                },
                "bit_rate": video_info.get("bit_rate") or [],
                "duration": item.get("duration", 0),
            },
            "is_live_replay": True,
        }

    def _fetch_vsdetail_from_html(self, vs_id: str) -> dict:
        """从 vsdetail 网页 HTML 提取渲染数据"""
        urls_to_try = [
            f"https://www.douyin.com/vsdetail/{vs_id}",
            f"https://live.douyin.com/vsdetail/{vs_id}",
        ]
        for page_url in urls_to_try:
            try:
                resp = self.session.get(page_url, timeout=10)
                if resp.status_code != 200 or not resp.text:
                    continue
                html = resp.text

                # 1. 尝试 RENDER_DATA
                render_match = re.search(r'<script\s+id="RENDER_DATA"\s+type="application/json">([^<]+)</script>', html)
                if render_match:
                    raw_data = urllib.parse.unquote(render_match.group(1))
                    data = json.loads(raw_data)
                    aweme = self._find_aweme_in_dict(data)
                    if aweme:
                        aweme["is_live_replay"] = True
                        return aweme

                # 2. 尝试 _ROUTER_DATA
                router_match = re.search(r'window\._ROUTER_DATA\s*=\s*(\{.+?\});?</script>', html)
                if router_match:
                    data = json.loads(router_match.group(1))
                    aweme = self._find_aweme_in_dict(data)
                    if aweme:
                        aweme["is_live_replay"] = True
                        return aweme

                # 3. 尝试 __UNIVERSAL_DATA_FOR_REHYDRATION__
                univ_match = re.search(r'window\.__UNIVERSAL_DATA_FOR_REHYDRATION__\s*=\s*(\{.+?\});?</script>', html)
                if univ_match:
                    data = json.loads(univ_match.group(1))
                    aweme = self._find_aweme_in_dict(data)
                    if aweme:
                        aweme["is_live_replay"] = True
                        return aweme
            except Exception as e:
                _add_log(f"⚠️ 网页回放数据解析尝试失败: {e}")
        return {}

    @staticmethod
    def _find_aweme_in_dict(obj: Any) -> dict:
        """递归查找字典中的 aweme 或 video 结构"""
        if isinstance(obj, dict):
            if "aweme_detail" in obj and isinstance(obj["aweme_detail"], dict):
                return obj["aweme_detail"]
            if "aweme" in obj and isinstance(obj["aweme"], dict):
                return obj["aweme"]
            if "video" in obj and "desc" in obj:
                return obj
            for v in obj.values():
                res = DouyinClient._find_aweme_in_dict(v)
                if res:
                    return res
        elif isinstance(obj, list):
            for item in obj:
                res = DouyinClient._find_aweme_in_dict(item)
                if res:
                    return res
        return {}

    def get_mix_videos(self, mix_id: str, cursor: int = 0, count: int = 20) -> tuple:
        """获取合集作品列表，返回 (aweme_list, next_cursor, has_more)"""
        params = {
            "mix_id": mix_id,
            "cursor": str(cursor),
            "count": str(count),
        }
        ref_url = f"https://www.douyin.com/collection/{mix_id}"
        self.session.headers["Referer"] = ref_url
        try:
            data = self.api_get(API_MIX_AWEME, params, skip_sign=False)
        except Exception as e:
            err_str = str(e)
            if "403" in err_str or "Argus" in err_str or "Uifid" in err_str or "Forbidden" in err_str:
                _add_log(f"⚠️ 抖音合集作品列表直连受风控拦截，自动切换至浏览器会话安全通道获取 (mix_id={mix_id}, cursor={cursor})...")
                data = self._fetch_via_browser("/aweme/v1/web/mix/aweme/", method="GET", params=params, referer=ref_url)
            else:
                raise

        if data.get("status_code") != 0:
            msg = data.get("status_msg", data.get("error", "未知错误"))
            raise Exception(f"获取合集作品列表失败: {msg}")

        aweme_list = data.get("aweme_list") or []
        has_more = data.get("has_more", 0)
        if isinstance(has_more, bool):
            has_more = has_more
        else:
            has_more = int(has_more) == 1
        next_cursor = data.get("cursor", 0)

        return aweme_list, next_cursor, has_more

    def get_user_series(self, sec_uid: str, cursor: int = 0, count: int = 20) -> tuple:
        """获取用户的短剧/系列合集列表 (series/list?read_new_mix=true)"""
        params = {
            "sec_user_id": sec_uid,
            "cursor": str(cursor),
            "count": str(count),
            "read_new_mix": "true",
            "req_from": "channel_pc_web",
        }
        ref_url = f"https://www.douyin.com/user/{sec_uid}"
        self.session.headers["Referer"] = ref_url
        try:
            try:
                data = self.api_get("https://www.douyin.com/aweme/v1/web/series/list/", params, skip_sign=False)
            except Exception as e:
                err_str = str(e)
                if "403" in err_str or "Argus" in err_str or "Uifid" in err_str or "Forbidden" in err_str:
                    data = self._fetch_via_browser("/aweme/v1/web/series/list/", method="GET", params=params, referer=ref_url)
                else:
                    raise
            series_infos = data.get("series_infos") or []
            has_more = data.get("has_more", 0)
            if isinstance(has_more, bool):
                has_more = has_more
            else:
                has_more = int(has_more) == 1
            next_cursor = data.get("cursor", 0)
            # 整形成 mix_infos 结构以兼容下游
            mix_like_items = []
            for entry in series_infos:
                if isinstance(entry, dict) and entry.get("series_id"):
                    mix_like_items.append({
                        "mix_id": str(entry.get("series_id") or ""),
                        "mix_name": entry.get("series_name") or "",
                        "statis": entry.get("stats") or {},
                        "author": entry.get("author") or {},
                        "cover_url": entry.get("cover_url"),
                    })
            return mix_like_items, next_cursor, has_more
        except Exception as e:
            _add_log(f"⚠️ 获取 series 合集列表分支异常: {e}")
            return [], 0, False

    def get_user_mixes(self, sec_uid: str, cursor: int = 0, count: int = 20) -> tuple:
        """获取用户的合集列表，合并传统 mix/list 与新版 series/list 双来源，返回 (mix_infos, next_cursor, has_more)"""
        mix_infos = []
        next_cursor = 0
        has_more = False
        mix_error = None

        # 1. 请求传统合集 mix/list
        params = {
            "sec_user_id": sec_uid,
            "cursor": str(cursor),
            "count": str(count),
        }
        ref_url = f"https://www.douyin.com/user/{sec_uid}"
        self.session.headers["Referer"] = ref_url
        try:
            try:
                data = self.api_get("https://www.douyin.com/aweme/v1/web/mix/list/", params, skip_sign=False)
            except Exception as e:
                err_str = str(e)
                if "403" in err_str or "Argus" in err_str or "Uifid" in err_str or "Forbidden" in err_str:
                    _add_log(f"⚠️ 抖音合集列表直连受风控拦截，自动切换至浏览器会话安全通道获取 (cursor={cursor})...")
                    data = self._fetch_via_browser("/aweme/v1/web/mix/list/", method="GET", params=params, referer=ref_url)
                else:
                    raise
            if data.get("status_code") == 0:
                mix_infos = data.get("mix_infos") or []
                hm = data.get("has_more", 0)
                has_more = hm if isinstance(hm, bool) else int(hm) == 1
                next_cursor = data.get("cursor", 0)
        except Exception as e:
            mix_error = e

        # 2. 首页时尝试拉取短剧/系列合集 series/list (2026-09 最新结构，互不相交)
        if cursor == 0:
            series_items, _, _ = self.get_user_series(sec_uid, cursor=0, count=count)
            if series_items:
                existing_ids = {str(item.get("mix_id")) for item in mix_infos if item.get("mix_id")}
                for s_item in series_items:
                    if str(s_item.get("mix_id")) not in existing_ids:
                        mix_infos.append(s_item)
                        existing_ids.add(str(s_item.get("mix_id")))

        # 如果两者都空且传统合集遇到明确错误，再抛出异常
        if not mix_infos and mix_error is not None and cursor == 0:
            raise mix_error

        return mix_infos, next_cursor, has_more


    def get_music_detail(self, music_id: str) -> dict:
        """获取音乐详情，带兜底"""
        try:
            data = self.api_get(API_MUSIC_DETAIL, {
                "music_id": music_id,
            }, skip_sign=True)
            if data.get("status_code") == 0 and data.get("music_info"):
                return data["music_info"]
        except Exception:
            pass

        try:
            data = self.api_get(API_MUSIC_DETAIL, {
                "music_id": music_id,
            }, skip_sign=False)
            if data.get("status_code") == 0 and data.get("music_info"):
                return data["music_info"]
        except Exception:
            pass

        raise Exception(f"无法获取音乐 {music_id} 的详情，可能需要有效的 Cookie 或作品已删除")

    # ── 用户作品列表 API ──────────────────────────────────

    def get_user_videos(self, sec_uid: str, max_cursor: int = 0, count: int = 18) -> tuple:
        """获取用户发布的作品列表，返回 (aweme_list, next_cursor, has_more)"""
        params = {
            "publish_video_strategy_type": "2",
            "sec_user_id": sec_uid,
            "max_cursor": str(max_cursor),
            "locate_query": "false",
            "show_live_replay_strategy": "1",
            "need_time_list": "0",
            "time_list_query": "0",
            "whale_cut_token": "",
            "count": str(count),
        }
        ref_url = f"https://www.douyin.com/user/{sec_uid}"
        self.session.headers["Referer"] = ref_url
        try:
            data = self.api_get(API_USER_POST, params, skip_sign=True)
        except Exception as e:
            err_str = str(e)
            if "403" in err_str or "Argus" in err_str or "Uifid" in err_str or "Forbidden" in err_str:
                _add_log(f"⚠️ 抖音用户作品列表直连受风控拦截，自动切换至浏览器会话安全通道获取 (cursor={max_cursor})...")
                data = self._fetch_via_browser("/aweme/v1/web/aweme/post/", method="GET", params=params, referer=ref_url)
            else:
                raise

        if data.get("status_code") != 0:
            msg = data.get("status_msg", data.get("error", "未知错误"))
            raise Exception(f"获取用户作品列表失败: {msg}")

        if "aweme_list" not in data or not isinstance(data["aweme_list"], list) or "has_more" not in data:
            from backend.douyin_rules import RuleError
            raise RuleError("主页接口缺少作品列表或分页结束标记，无法确认完整范围")
        aweme_list = data["aweme_list"]
        has_more = data["has_more"]
        if has_more not in (True, False, 0, 1, "0", "1"):
            from backend.douyin_rules import RuleError
            raise RuleError("主页接口的分页结束标记无效，无法确认完整范围")
        if isinstance(has_more, bool):
            has_more = has_more
        else:
            has_more = int(has_more) == 1
        next_cursor = data.get("max_cursor", 0)

        return aweme_list, next_cursor, has_more

    def get_user_stories(self, sec_uid: str, max_cursor: int = 0, count: int = 18) -> tuple:
        """获取用户日常列表，返回 (aweme_list, next_cursor, has_more)"""
        params = {
            "publish_video_strategy_type": "1",
            "sec_user_id": sec_uid,
            "max_cursor": str(max_cursor),
            "locate_query": "false",
            "show_live_replay_strategy": "1",
            "need_time_list": "0",
            "time_list_query": "0",
            "whale_cut_token": "",
            "count": str(count),
        }
        ref_url = f"https://www.douyin.com/user/{sec_uid}"
        self.session.headers["Referer"] = ref_url
        try:
            data = self.api_get(API_USER_POST, params, skip_sign=True)
        except Exception as e:
            err_str = str(e)
            if "403" in err_str or "Argus" in err_str or "Uifid" in err_str or "Forbidden" in err_str:
                _add_log(f"⚠️ 抖音用户日常列表直连受风控拦截，自动切换至浏览器会话安全通道获取 (cursor={max_cursor})...")
                data = self._fetch_via_browser("/aweme/v1/web/aweme/post/", method="GET", params=params, referer=ref_url)
            else:
                raise

        if data.get("status_code") != 0:
            msg = data.get("status_msg", data.get("error", "未知错误"))
            raise Exception(f"获取用户日常列表失败: {msg}")

        aweme_list = data.get("aweme_list") or []
        has_more = data.get("has_more", 0)
        if isinstance(has_more, bool):
            has_more = has_more
        else:
            has_more = int(has_more) == 1
        next_cursor = data.get("max_cursor", 0)

        return aweme_list, next_cursor, has_more

    def get_user_replays(self, sec_uid: str, max_cursor: int = 0, count: int = 18) -> tuple:
        """获取博主直播回放列表，返回 (aweme_list, next_cursor, has_more)"""
        params = {
            "publish_video_strategy_type": "2",
            "sec_user_id": sec_uid,
            "max_cursor": str(max_cursor),
            "locate_query": "false",
            "show_live_replay_strategy": "1",
            "need_time_list": "0",
            "time_list_query": "0",
            "whale_cut_token": "",
            "count": str(count),
        }
        ref_url = f"https://www.douyin.com/user/{sec_uid}"
        self.session.headers["Referer"] = ref_url
        try:
            data = self.api_get(API_USER_POST, params, skip_sign=True)
        except Exception as e:
            err_str = str(e)
            if "403" in err_str or "Argus" in err_str or "Uifid" in err_str or "Forbidden" in err_str:
                _add_log(f"⚠️ 抖音博主直播回放列表直连受风控拦截，自动切换至浏览器会话安全通道获取 (cursor={max_cursor})...")
                data = self._fetch_via_browser("/aweme/v1/web/aweme/post/", method="GET", params=params, referer=ref_url)
            else:
                raise

        if data.get("status_code") != 0:
            msg = data.get("status_msg", data.get("error", "未知错误"))
            raise Exception(f"获取用户回放列表失败: {msg}")

        all_aweme = data.get("aweme_list") or []
        replays = []
        for item in all_aweme:
            if item.get("aweme_type") in [101, 103] or item.get("is_live_replay") is True or item.get("vs_entry") is not None:
                item["is_live_replay"] = True
                replays.append(item)

        has_more = data.get("has_more", 0)
        if isinstance(has_more, bool):
            has_more = has_more
        else:
            has_more = int(has_more) == 1
        next_cursor = data.get("max_cursor", 0)

        return replays, next_cursor, has_more

    def get_aweme_comments(self, aweme_id: str, cursor: int = 0, count: int = 20, include_replies: bool = False) -> dict:
        """
        获取单个作品的评论列表（单页）
        参考 douyin-downloader: /aweme/v1/web/comment/list/
        """
        self.session.headers["Referer"] = f"https://www.douyin.com/video/{aweme_id}"
        params = {
            "aweme_id": str(aweme_id),
            "cursor": str(cursor),
            "count": str(min(count, 20)),
            "item_type": "0",
            "insert_ids": "",
            "whale_cut_token": "",
            "cut_version": "1",
            "rcFT": "",
        }
        res = self.api_get("https://www.douyin.com/aweme/v1/web/comment/list/", params, skip_sign=False)
        comments = res.get("comments") or []
        if include_replies:
            for c in comments:
                if isinstance(c, dict):
                    cid = c.get("cid") or c.get("comment_id")
                    reply_total = int(c.get("reply_comment_total") or 0)
                    if cid and reply_total > 0:
                        try:
                            replies_res = self.get_aweme_comment_replies(aweme_id=str(aweme_id), comment_id=str(cid), count=count)
                            c["_replies"] = replies_res.get("comments") or []
                        except Exception:
                            c["_replies"] = []
        return res

    def get_aweme_comment_replies(self, aweme_id: str, comment_id: str, cursor: int = 0, count: int = 20) -> dict:
        """
        获取单条评论的二级回复列表
        参考 douyin-downloader: /aweme/v1/web/comment/list/reply/
        """
        self.session.headers["Referer"] = f"https://www.douyin.com/video/{aweme_id}"
        params = {
            "item_id": str(aweme_id),
            "comment_id": str(comment_id),
            "cursor": str(cursor),
            "count": str(count),
        }
        return self.api_get("https://www.douyin.com/aweme/v1/web/comment/list/reply/", params, skip_sign=False)

    def get_all_comments(self, aweme_id: str, max_comments: int = 0, include_replies: bool = False, delay: float = 0.3) -> list:
        """
        自动翻页抓取作品的全部（或上限条数）评论
        """
        all_comments = []
        cursor = 0
        seen_ids = set()

        while True:
            res = self.get_aweme_comments(aweme_id, cursor=cursor, count=20, include_replies=include_replies)
            items = res.get("comments") or []
            if not items:
                break

            for item in items:
                if not isinstance(item, dict):
                    continue
                cid = item.get("cid") or item.get("comment_id")
                key = str(cid) if cid else None
                if key and key in seen_ids:
                    continue
                if key:
                    seen_ids.add(key)
                all_comments.append(item)
                if 0 < max_comments <= len(all_comments):
                    return all_comments[:max_comments]

            has_more = res.get("has_more", 0)
            if isinstance(has_more, bool):
                has_more = has_more
            else:
                has_more = int(has_more) == 1
            if not has_more:
                break

            next_cursor = res.get("cursor") or 0
            if next_cursor == cursor:
                break
            cursor = next_cursor
            time.sleep(delay)

        return all_comments

    # ── 解析资源信息 ──────────────────────────────────────

    @staticmethod
    def parse_media_info(detail: dict) -> dict:
        """
        从 aweme_detail 中提取下载所需的资源信息
        同时兼容 API 字段 (snake_case) 与网页 SSR/RSC 字段 (camelCase)
        返回: {type, title, urls, live_photo_urls, aweme_id, nickname, cover, music_url}
        """
        aweme_id = detail.get("aweme_id") or detail.get("awemeId") or "unknown"
        desc = detail.get("desc") or detail.get("item_title") or detail.get("itemTitle") or detail.get("preview_title") or ""
        title = clean_filename(desc) if desc else f"抖音作品_{aweme_id}"

        author = detail.get("author") or detail.get("authorInfo") or {}
        author_nickname = ""
        if isinstance(author, dict):
            author_nickname = author.get("nickname", "")
        nickname = clean_filename(author_nickname.strip()) if author_nickname else ""
        if not nickname or nickname == "untitled":
            nickname = "未知用户"

        # 判断类型：images 存在且非空 → 图文；否则 → 视频
        images = detail.get("images") or detail.get("imagesList") or detail.get("imgList")
        if not images:
            image_post_info = detail.get("image_post_info") or detail.get("imagePostInfo")
            if isinstance(image_post_info, dict):
                images = image_post_info.get("images") or image_post_info.get("imagesList")

        is_replay = bool(detail.get("is_live_replay") or detail.get("aweme_type") == 101 or detail.get("awemeType") == 101)

        # 提取封面
        cover = ""
        video = detail.get("video") or {}
        if isinstance(video, dict):
            for ck in ["origin_cover", "originCover", "cover", "dynamic_cover", "dynamicCover"]:
                c_dict = video.get(ck)
                if isinstance(c_dict, dict):
                    c_urls = c_dict.get("url_list") or c_dict.get("urlList") or []
                    if c_urls:
                        cover = c_urls[0]
                        break
                elif isinstance(c_dict, str) and c_dict.startswith("http"):
                    cover = c_dict
                    break
            if not cover:
                cover_list = video.get("coverUrlList") or video.get("cover_url_list") or []
                if cover_list:
                    cover = cover_list[0]
                elif isinstance(video.get("cover"), str) and video["cover"].startswith("http"):
                    cover = video["cover"]

        if not cover and images and isinstance(images, list) and len(images) > 0:
            first_img = images[0]
            if isinstance(first_img, dict):
                c_urls = first_img.get("url_list") or first_img.get("urlList") or first_img.get("download_url_list") or first_img.get("downloadUrlList") or []
                if c_urls:
                    cover = c_urls[0]
        if not cover and "cover" in detail and isinstance(detail["cover"], dict):
            c_urls = detail["cover"].get("url_list") or detail["cover"].get("urlList") or []
            if c_urls:
                cover = c_urls[0]

        if images and isinstance(images, list) and len(images) > 0:
            # 图文类型
            urls = []
            live_photo_urls = []
            for img in images:
                url_list = img.get("url_list") or img.get("urlList") or img.get("download_url_list") or img.get("downloadUrlList") or []
                if not url_list and "display_image" in img:
                    display_image = img.get("display_image")
                    if isinstance(display_image, dict):
                        url_list = display_image.get("url_list") or display_image.get("urlList") or []
                if not url_list and "owner_watermark_image" in img:
                    watermark_image = img.get("owner_watermark_image")
                    if isinstance(watermark_image, dict):
                        url_list = watermark_image.get("url_list") or watermark_image.get("urlList") or []

                if url_list:
                    # 取最后一个（通常是最高清）
                    urls.append(url_list[-1] if len(url_list) > 1 else url_list[0])

                # 实况照片 (Live Photo) 视频流检测
                live_vid = ""
                if "video" in img and isinstance(img["video"], dict):
                    v = img["video"]
                    play_addr = v.get("play_addr") or v.get("playAddr")
                    if isinstance(play_addr, list) and play_addr:
                        live_vid = play_addr[0].get("src") or play_addr[0].get("url") or ""
                    elif isinstance(play_addr, dict):
                        p_urls = play_addr.get("url_list") or play_addr.get("urlList") or []
                        if p_urls:
                            live_vid = p_urls[0]
                live_photo_urls.append(live_vid)

            # 提取背景音乐 URL
            music_url = ""
            music = detail.get("music")
            if music and isinstance(music, dict):
                play_url = music.get("play_url") or music.get("playUrl")
                if play_url and isinstance(play_url, dict):
                    music_urls = play_url.get("url_list") or play_url.get("urlList") or []
                    if music_urls:
                        music_url = music_urls[0]
                elif isinstance(play_url, str) and play_url.startswith("http"):
                    music_url = play_url

            return {
                "type": "image",
                "is_replay": False,
                "title": title,
                "cover": cover,
                "urls": urls,
                "live_photo_urls": live_photo_urls,
                "aweme_id": aweme_id,
                "nickname": nickname,
                "published": detail.get("create_time", detail.get("createTime")),
                "description": desc,
                "music_url": music_url,
            }
        else:
            # 视频类型 — 从多个地址源中选择最佳无水印版本
            url_candidates = []

            # 1. bit_rate / bitRateList 中的最佳质量
            bit_rates = video.get("bit_rate") or video.get("bitRateList") or []
            if bit_rates:
                sorted_rates = sorted(bit_rates, key=lambda x: (x.get("data_size") or x.get("dataSize") or x.get("bit_rate") or 0), reverse=True)
                for br in sorted_rates:
                    play_addr = br.get("play_addr") or br.get("playAddr")
                    if isinstance(play_addr, list):
                        for item in play_addr:
                            s = item.get("src") or item.get("url")
                            if s and "watermark=1" not in s.lower():
                                url_candidates.append(s)
                                break
                    elif isinstance(play_addr, dict):
                        url_list = play_addr.get("url_list") or play_addr.get("urlList") or []
                        for u in url_list:
                            if u and "watermark=1" not in u.lower() and "playwm" not in u.lower():
                                url_candidates.append(u)
                                break

            # 2. play_addr_h264
            h264 = video.get("play_addr_h264") or video.get("playAddrH264") or {}
            if isinstance(h264, dict):
                for u in (h264.get("url_list") or h264.get("urlList") or []):
                    if u and "watermark=1" not in u.lower() and "playwm" not in u.lower():
                        url_candidates.append(u)
                        break

            # 3. play_addr (主播放地址)
            play_addr = video.get("play_addr") or video.get("playAddr")
            if isinstance(play_addr, list):
                for item in play_addr:
                    s = item.get("src") or item.get("url")
                    if s:
                        url_candidates.append(s)
            elif isinstance(play_addr, dict):
                for u in (play_addr.get("url_list") or play_addr.get("urlList") or []):
                    if u:
                        clean = u.replace("watermark=1", "watermark=0").replace("playwm", "play")
                        url_candidates.append(clean)
                        break

            # 4. download_addr
            download_addr = video.get("download_addr") or video.get("downloadAddr")
            if isinstance(download_addr, dict):
                for u in (download_addr.get("url_list") or download_addr.get("urlList") or []):
                    if u:
                        url_candidates.append(u)
                        break

            # 5. play_addr_lowbr
            lowbr = video.get("play_addr_lowbr")
            if isinstance(lowbr, dict):
                for u in (lowbr.get("url_list") or lowbr.get("urlList") or []):
                    if u:
                        url_candidates.append(u)
                        break

            # 选择第一个无水印的链接
            chosen_url = ""
            for u in url_candidates:
                lower = u.lower()
                if "watermark=1" not in lower and "playwm" not in lower:
                    chosen_url = u
                    break
            if not chosen_url and url_candidates:
                chosen_url = url_candidates[0]

            return {
                "type": "video",
                "is_replay": is_replay,
                "title": title,
                "cover": cover,
                "urls": [chosen_url] if chosen_url else [],
                "aweme_id": aweme_id,
                "nickname": nickname,
                "published": detail.get("create_time", detail.get("createTime")),
                "description": desc,
            }


# ── 文件下载 ──────────────────────────────────────────────

def download_file(url: str, save_path: Path) -> int:
    """下载文件到指定路径，返回文件大小(bytes)，支持流式读取中断自动重试与断点续传"""
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": REFERER,
    }

    proxies = get_proxies_dict()
    proxy_url = proxies.get("http") if proxies else None
    temp_path = save_path.with_suffix(save_path.suffix + ".tmp")
    save_path.parent.mkdir(parents=True, exist_ok=True)

    max_retries = 3
    last_error = None

    for attempt in range(1, max_retries + 1):
        try:
            req_headers = headers.copy()
            start_byte = 0
            if temp_path.exists() and temp_path.stat().st_size > 0:
                start_byte = temp_path.stat().st_size
                req_headers["Range"] = f"bytes={start_byte}-"

            r = http_requests.get(url, headers=req_headers, proxies=proxies, stream=True, timeout=30)
            if r.status_code == 206:
                open_mode = "ab"
            elif r.status_code == 200:
                open_mode = "wb"
                start_byte = 0
            else:
                if temp_path.exists() and start_byte > 0:
                    try:
                        temp_path.unlink()
                    except Exception:
                        pass
                raise Exception(f"HTTP {r.status_code}")

            with open(temp_path, open_mode) as f:
                for chunk in r.iter_content(chunk_size=1024 * 1024):
                    if _task_cancel_event.is_set():
                        raise Exception("用户取消了任务")
                    if chunk:
                        f.write(chunk)

            if temp_path.exists() and temp_path.stat().st_size > 0:
                if save_path.exists():
                    try:
                        save_path.unlink()
                    except Exception:
                        pass
                temp_path.rename(save_path)
                report_proxy_status(proxy_url, success=True)
                return save_path.stat().st_size

        except Exception as e:
            last_error = e
            err_msg = str(e)
            if "用户取消" in err_msg or _task_cancel_event.is_set():
                if temp_path.exists():
                    try:
                        temp_path.unlink()
                    except Exception:
                        pass
                raise e
            # 遇到 stream reading error: unexpected EOF 或连接中断，等待 1 秒后自动重试
            if "unexpected EOF" in err_msg or "IncompleteRead" in err_msg or "ChunkedEncodingError" in err_msg or "Connection" in err_msg or "timeout" in err_msg:
                time.sleep(1.0)
                continue
            else:
                if temp_path.exists():
                    try:
                        temp_path.unlink()
                    except Exception:
                        pass
                report_proxy_status(proxy_url, success=False)
                time.sleep(1.0)

    if temp_path.exists():
        try:
            temp_path.unlink()
        except Exception:
            pass
    report_proxy_status(proxy_url, success=False)
    raise last_error or Exception("下载流读取失败: unexpected EOF")


def download_media(media_info: dict, target_dir: Path, custom_dir: Path = None,
                   skip_existing: bool = False, progress_key: str = "") -> dict:
    with media_item_lock(target_dir, "douyin", media_info["aweme_id"]):
        return _download_media_locked(media_info, target_dir, custom_dir, skip_existing, progress_key)


def _download_media_locked(media_info, target_dir, custom_dir=None, skip_existing=False, progress_key=""):
    """根据解析的媒体信息执行下载

    skip_existing=True 时启用断点续传：目标文件/图集已完整存在于磁盘则跳过下载
    （用于批量任务重启后从上次进度继续）；单条下载保持默认覆盖重新下载。
    progress_key 非空时，会把已下载的作品 ID 记入持久化进度文件。
    """
    aweme_id = media_info["aweme_id"]
    if not aweme_id or aweme_id == "unknown":
        raise ValueError("作品缺少有效 ID，未写入文件")
    title = media_info["title"]
    item_type = media_info["type"]
    urls = media_info["urls"]
    nickname = media_info.get("nickname", "未知用户")
    is_replay = media_info.get("is_replay", False)

    if not urls:
        raise Exception("无法获取资源下载链接")

    total_bytes = 0
    user_dir = media_directory(
        target_dir,
        nickname,
        grouped_directory=(target_dir / nickname / "回放") if (is_replay and not custom_dir) else custom_dir,
    )
    legacy = []
    if skip_existing:
        # Existing downloads remain in place, including old author/work folders.
        legacy = known_media_paths(target_dir, "douyin", aweme_id, album=item_type != "video", completed=True)
        legacy += [path for path in Path(target_dir).rglob(f"{aweme_id}_*")
                  if not path.is_symlink() and path.resolve().is_relative_to(Path(target_dir).resolve())
                  and (path.is_dir() if item_type != "video" else path.suffix == ".mp4")]
    destination = allocate_media_path(target_dir, "douyin", aweme_id, nickname,
                                     media_info.get("published"), media_info.get("description") or title,
                                     album=item_type != "video", directory=user_dir, legacy_paths=legacy)

    if item_type == "video":
        type_label = "直播回放" if is_replay else "无水印视频"
        history_type = "直播回放" if is_replay else "视频"
        save_file = destination

        if skip_existing and save_file.exists() and save_file.stat().st_size > 0:
            _add_log(f"⏭️ 已下载过，跳过: {save_file.name}")
            _progress_mark(progress_key, aweme_id)
            return {
                "id": aweme_id,
                "title": title,
                "type": "replay" if is_replay else item_type,
                "size_bytes": 0,
                "skipped": True,
            }

        _add_log(f"🎬 正在下载{type_label}: {save_file.name}")
        total_bytes = download_file(urls[0], save_file)
        _add_log(f"✅ {type_label}下载完成! 大小: {total_bytes / (1024 * 1024):.2f} MB")
        add_history_item(title, history_type, save_file, total_bytes, aweme_id=aweme_id)
        _progress_mark(progress_key, aweme_id)
    else:
        folder_path = destination
        folder_path.mkdir(parents=True, exist_ok=True)

        # 图集断点续传：文件夹内图片数量已达到预期张数则整个跳过
        if skip_existing:
            expected = [folder_path / f"{i}.jpeg" for i in range(1, len(urls) + 1)]
            expected += [folder_path / f"{i}_live.mp4" for i, url in enumerate(media_info.get("live_photo_urls") or [], 1) if url]
            if all(p.is_file() and p.stat().st_size > 0 for p in expected):
                _add_log(f"⏭️ 图集已下载过，跳过: {folder_path.name}")
                _progress_mark(progress_key, aweme_id)
                return {
                    "id": aweme_id,
                    "title": title,
                    "type": item_type,
                    "size_bytes": 0,
                    "skipped": True,
                }

        _add_log(f"📸 正在下载图集 (共 {len(urls)} 张) 到目录: {folder_path.name}")
        for idx, img_url in enumerate(urls, 1):
            save_file = folder_path / f"{idx}.jpeg"
            if skip_existing and save_file.exists() and save_file.stat().st_size > 0:
                total_bytes += save_file.stat().st_size
                continue
            img_bytes = download_file(img_url, save_file)
            total_bytes += img_bytes

        # 下载实况照片 (Live Photo) 对应的动态短视频
        live_photo_urls = media_info.get("live_photo_urls") or []
        for idx, live_url in enumerate(live_photo_urls, 1):
            if live_url:
                try:
                    live_file = folder_path / f"{idx}_live.mp4"
                    if skip_existing and live_file.exists() and live_file.stat().st_size > 0:
                        total_bytes += live_file.stat().st_size
                        continue
                    _add_log(f"🎬 发现第 {idx} 张为实况照片，正在下载动态视频...")
                    live_bytes = download_file(live_url, live_file)
                    total_bytes += live_bytes
                    _add_log(f"✅ 第 {idx} 张实况动态视频下载完成 ({live_bytes / (1024 * 1024):.2f} MB)")
                except Exception as le:
                    _add_log(f"⚠️ 第 {idx} 张实况动图下载跳过: {le}")

        _add_log(f"✅ 图集全部下载完成! 总大小: {total_bytes / (1024 * 1024):.2f} MB")

        # 下载图文背景音乐 (BGM，默认开启，可在设置中关闭)
        music_url = media_info.get("music_url")
        if music_url and get_settings().get("save_douyin_bgm", True) is not False:
            save_music = folder_path / "bgm.mp3"
            if not (skip_existing and save_music.exists() and save_music.stat().st_size > 0):
                _add_log("🎵 发现图文背景音乐，正在下载...")
                try:
                    music_bytes = download_file(music_url, save_music)
                    total_bytes += music_bytes
                    _add_log(f"✅ 背景音乐下载成功! 大小: {music_bytes / (1024 * 1024):.2f} MB")
                except Exception as me:
                    _add_log(f"⚠️ 背景音乐下载失败: {me}")

        add_history_item(title, "图文", folder_path, total_bytes, aweme_id=aweme_id)
        _progress_mark(progress_key, aweme_id)

    finish_media(target_dir, "douyin", aweme_id, destination)
    caption_path = save_file.with_suffix(".txt") if item_type == "video" else folder_path / "文案.txt"
    write_caption(caption_path, media_info.get("description") or media_info.get("desc") or title)

    return {
        "id": aweme_id,
        "title": title,
        "type": "replay" if is_replay else item_type,
        "size_bytes": total_bytes,
        "location": _download_locations([aweme_id])[0].get(aweme_id),
    }


def download_live_stream(room_info: dict, target_dir: Path, custom_dir: Path = None, max_duration: int = 0, quality: str = "") -> dict:
    """下载/录制抖音直播间实时流 (FLV)，支持自选清晰度/码率"""
    room = room_info.get("room") or room_info
    user = room_info.get("user") or room.get("owner") or room.get("ownerUser") or {}
    room_id = str(room.get("idStr") or room.get("id_str") or room.get("room_id") or room.get("id") or "live")
    title = clean_filename(room.get("title") or f"直播_{room_id}")
    author = clean_filename(user.get("nickname") or "未知主播")

    # 提取多清晰度流地址
    stream_url = ""
    stream_url_dict = room.get("stream_url") or room.get("streamUrl") or {}
    flv_map = stream_url_dict.get("flv_pull_url") or stream_url_dict.get("flvPullUrl") or {}
    hls_map = stream_url_dict.get("hls_pull_url_map") or stream_url_dict.get("hlsPullUrlMap") or {}

    # 如果用户指定了具体码率/清晰度
    if quality and quality != "auto":
        # 1. 精确匹配 FLV
        if quality in flv_map and flv_map[quality]:
            stream_url = flv_map[quality]
        # 2. 精确匹配 HLS
        elif quality in hls_map and hls_map[quality]:
            stream_url = hls_map[quality]
        # 3. 模糊匹配 (例如 'HD' 匹配 'HD1', 'SD' 匹配 'SD2', 'FULL_HD' 匹配 'FULL_HD1')
        else:
            for k in flv_map:
                if quality in k or k in quality:
                    stream_url = flv_map[k]
                    break
            if not stream_url:
                for k in hls_map:
                    if quality in k or k in quality:
                        stream_url = hls_map[k]
                        break

    # 兜底：如果未指定或没匹配到，按画质优先级选取
    if not stream_url:
        for q in ["HD", "SD2", "HD1", "FULL_HD1", "FULL_HD", "ORIGIN", "SD1", "SD", "LD"]:
            if q in flv_map and flv_map[q]:
                stream_url = flv_map[q]
                break
        if not stream_url and flv_map:
            stream_url = next(iter(flv_map.values()))
        if not stream_url:
            for q in ["HD", "SD2", "HD1", "FULL_HD1", "FULL_HD", "ORIGIN", "SD1", "SD", "LD"]:
                if q in hls_map and hls_map[q]:
                    stream_url = hls_map[q]
                    break
            if not stream_url and hls_map:
                stream_url = next(iter(hls_map.values()))

    if not stream_url:
        raise Exception(f"未找到直播间 {room_id} 的可用播放流地址，可能主播尚未开播或已下播")

    user_dir = media_directory(target_dir, author, grouped_directory=custom_dir or (target_dir / author / "直播"))
    user_dir.mkdir(parents=True, exist_ok=True)

    is_hls = ".m3u8" in stream_url.split("?")[0]
    ext = ".m3u8" if is_hls else ".flv"
    save_file = allocate_media_path(target_dir, "douyin-live", f"{room_id}:{time.time_ns()}", author,
                                    room.get("create_time") or room.get("start_time"), title,
                                    suffix=ext, directory=user_dir)
    file_name = save_file.name

    _add_log(f"🔴 正在连接并录制直播流: {file_name}")
    total_bytes = 0
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": "https://live.douyin.com/",
    }
    proxies = get_proxies_dict()
    s = http_requests.Session()
    if proxies:
        s.proxies.update(proxies)
    else:
        s.trust_env = False

    try:
        r = s.get(stream_url, headers=headers, stream=True, timeout=15)
        if r.status_code == 200:
            with open(save_file, "wb") as f:
                start_time = time.time()
                last_update = start_time
                for chunk in r.iter_content(chunk_size=128 * 1024):
                    if _task_cancel_event.is_set():
                        _add_log("⚠️ 收到取消信号，已停止直播录制")
                        break
                    if max_duration > 0 and (time.time() - start_time) > max_duration:
                        _add_log(f"⏰ 达到最大录制时长 {max_duration} 秒，停止录制")
                        break
                    if chunk:
                        f.write(chunk)
                        total_bytes += len(chunk)
                        now = time.time()
                        if now - last_update >= 0.8:
                            _set_task_state(
                                duration_seconds=int(now - start_time),
                                recorded_size=total_bytes
                            )
                            last_update = now
            total_bytes = save_file.stat().st_size if save_file.exists() else total_bytes
            _set_task_state(duration_seconds=int(time.time() - start_time), recorded_size=total_bytes, last_saved_path=str(save_file))
            _add_log(f"✅ 直播录制完成! 大小: {total_bytes / (1024 * 1024):.2f} MB")
            add_history_item(title, "直播", save_file, total_bytes)
        else:
            raise Exception(f"直播流 HTTP 错误 {r.status_code}")
    except Exception as e:
        if total_bytes > 0:
            _set_task_state(recorded_size=total_bytes, last_saved_path=str(save_file))
            _add_log(f"⚠️ 直播流断开，已保存录制内容: {total_bytes / (1024 * 1024):.2f} MB")
            add_history_item(title, "直播", save_file, total_bytes)
        else:
            raise e

    return {
        "id": room_id,
        "title": title,
        "type": "live",
        "size_bytes": total_bytes,
    }


def download_music_file(music_info: dict, target_dir: Path) -> dict:
    """下载音乐原声 mp3 文件"""
    music_id = str(music_info["id"])
    title = clean_filename(music_info["title"])
    author = clean_filename(music_info.get("author", "未知歌手"))

    play_url = music_info.get("play_url", {})
    urls = play_url.get("url_list", [])
    if not urls:
        raise Exception("该音乐没有可用的播放/下载链接")

    save_file = allocate_media_path(target_dir, "douyin-music", music_id, author,
                                    music_info.get("create_time") or music_info.get("publish_time"), title, suffix=".mp3")
    _add_log(f"🎵 正在下载音乐原声: {save_file.name}")

    total_bytes = download_file(urls[0], save_file)
    _add_log(f"✅ 音乐下载完成! 大小: {total_bytes / (1024 * 1024):.2f} MB")

    add_history_item(title, "音乐", save_file, total_bytes)

    return {
        "id": music_id,
        "title": f"原声 - {title}",
        "type": "music",
        "size_bytes": total_bytes,
    }


# ── 后台批处理执行器 ──────────────────────────────────────

@snapshot_media_layout
def _run_profile_download_task(sec_uid: str, max_pages: int, target_dir: Path):
    """后台线程：使用 API 获取用户所有发布作品并下载"""
    _add_log(f"正在准备抓取主页资源，目标 sec_uid: {sec_uid[:20]}...")

    client = DouyinClient()

    try:
        nickname = "未知用户"
        try:
            user_res = client.get_user_detail(sec_uid)
            if user_res and user_res.get("user"):
                nickname = user_res["user"].get("nickname", "未知用户")
        except Exception:
            pass
        nickname = clean_filename(nickname)
        profile_dir = media_directory(target_dir, nickname, grouped_directory=target_dir / f"{nickname}的作品")
        profile_dir.mkdir(parents=True, exist_ok=True)

        # 第一步：收集所有作品列表
        _add_log("正在通过 API 获取用户作品列表...")
        all_items = []
        cursor = 0
        page = 0

        while page < max_pages:
            # 检查是否取消
            if _task_cancel_event.is_set():
                _add_log("⚠️ 用户取消了任务")
                _set_task_state(status="cancelled")
                return

            page += 1
            _add_log(f"正在获取第 {page} 页作品数据 (cursor={cursor})...")

            try:
                aweme_list, next_cursor, has_more = client.get_user_videos(sec_uid, cursor)
            except Exception as e:
                _add_log(f"⚠️ 获取第 {page} 页数据失败: {str(e)}，尝试继续...")
                break

            if not aweme_list:
                _add_log(f"第 {page} 页返回空数据，已到达最后一页")
                break

            all_items.extend(aweme_list)
            _add_log(f"第 {page} 页获取到 {len(aweme_list)} 个作品，累计 {len(all_items)} 个")

            if not has_more:
                _add_log("已获取全部作品数据")
                break

            cursor = next_cursor
            # 随机延迟避免风控
            delay = random.uniform(1.5, 4.0)
            _add_log(f"休眠 {delay:.1f} 秒规避频率风控...")
            time.sleep(delay)

        if not all_items:
            _set_task_state(status="failed")
            _add_log("❌ 未能获取到任何作品数据，请确认用户主页链接正确")
            return

        progress_key = f"profile:{sec_uid}"
        _log_resume_status("主页批量任务", all_items, progress_key)
        _add_log(f"🚀 作品列表获取完成！共 {len(all_items)} 个作品待处理")
        _reset_task_state(total=len(all_items))

        # 第二步：逐个下载
        downloaded = 0
        skipped = 0
        failed = 0

        for idx, item in enumerate(all_items, 1):
            # 检查是否取消
            if _task_cancel_event.is_set():
                _add_log("⚠️ 用户取消了任务")
                _set_task_state(status="cancelled")
                return

            _set_task_state(current_index=idx)

            try:
                media_info = DouyinClient.parse_media_info(item)
                if not media_info["urls"]:
                    _add_log(f"⚠️ 第 {idx} 项无可用资源链接，跳过")
                    failed += 1
                    _set_task_state(failed_count=failed)
                    continue

                _add_log(f"[{idx}/{len(all_items)}] 正在下载: {media_info['title'][:30]}...")
                result = download_media(media_info, target_dir, custom_dir=profile_dir,
                                        skip_existing=True, progress_key=progress_key)
                if result.get("skipped"):
                    skipped += 1
                downloaded += 1
                _set_task_state(downloaded_count=downloaded, current_title=result["title"])
            except Exception as e:
                failed += 1
                _set_task_state(failed_count=failed)
                _add_log(f"❌ 第 {idx} 项下载失败: {str(e)}")

            # 每个作品之间的间隔
            if idx < len(all_items):
                delay = random.uniform(1.0, 3.0)
                time.sleep(delay)

        _add_log(f"🎉 批量下载任务结束! 成功: {downloaded - skipped}，跳过已下载: {skipped}，失败: {failed}")
        add_history_item(f"{nickname}的作品", "批量", profile_dir, downloaded)
        _set_task_state(status="completed")

    except Exception as outer_err:
        _add_log(f"💥 批量下载任务发生错误: {str(outer_err)}")
        _set_task_state(status="failed")


@snapshot_media_layout
def _run_mix_download_task(mix_id: str, target_dir: Path):
    """后台线程：使用 API 获取合集所有视频并下载"""
    _add_log(f"正在准备抓取合集资源，目标 mix_id: {mix_id}...")

    client = DouyinClient()

    try:
        # 第一步：收集所有作品列表
        _add_log("正在通过 API 获取合集作品列表...")
        all_items = []
        cursor = 0
        page = 0
        mix_name = ""

        # Capture cookies first
        try:
            client.session.get("https://www.douyin.com/", timeout=10)
        except Exception:
            pass

        while True:
            # 检查是否取消
            if _task_cancel_event.is_set():
                _add_log("⚠️ 用户取消了任务")
                _set_task_state(status="cancelled")
                return

            page += 1
            _add_log(f"正在获取第 {page} 页合集数据 (cursor={cursor})...")

            try:
                aweme_list, next_cursor, has_more = client.get_mix_videos(mix_id, cursor)
            except Exception as e:
                _add_log(f"⚠️ 获取第 {page} 页数据失败: {str(e)}，尝试继续...")
                break

            if not aweme_list:
                _add_log(f"第 {page} 页返回空数据，已到达最后一页")
                break

            # Extract mix name if not already done
            if not mix_name and aweme_list[0].get("mix_info"):
                mix_name = aweme_list[0]["mix_info"].get("mix_name", "")

            all_items.extend(aweme_list)
            _add_log(f"第 {page} 页获取到 {len(aweme_list)} 个作品，累计 {len(all_items)} 个")

            if not has_more:
                _add_log("已获取全部合集作品数据")
                break

            cursor = next_cursor
            # 随机延迟避免风控
            delay = random.uniform(1.5, 4.0)
            _add_log(f"休眠 {delay:.1f} 秒规避频率风控...")
            time.sleep(delay)

        if not all_items:
            _set_task_state(status="failed")
            _add_log("❌ 未能获取到任何合集作品数据，请确认合集 ID 正确")
            return

        mix_name = clean_filename(mix_name or f"合集_{mix_id}")
        progress_key = f"mix:{mix_id}"
        _log_resume_status(f"合集 「{mix_name}」", all_items, progress_key)
        _add_log(f"🚀 合集列表获取完成！合集名称: {mix_name}，共 {len(all_items)} 个作品待处理")
        _reset_task_state(total=len(all_items))

        # 第二步：逐个下载
        downloaded = 0
        skipped = 0
        failed = 0

        # 获取作者昵称
        first_author = all_items[0].get("author", {})
        nickname = "未知用户"
        if isinstance(first_author, dict):
            nickname = first_author.get("nickname", "未知用户")
        nickname = clean_filename(nickname)

        mix_dir = media_directory(target_dir, nickname, grouped_directory=target_dir / nickname / f"合集_{mix_name}")
        mix_dir.mkdir(parents=True, exist_ok=True)

        for idx, item in enumerate(all_items, 1):
            # 检查是否取消
            if _task_cancel_event.is_set():
                _add_log("⚠️ 用户取消了任务")
                _set_task_state(status="cancelled")
                return

            _set_task_state(current_index=idx)

            try:
                media_info = DouyinClient.parse_media_info(item)
                if not media_info["urls"]:
                    _add_log(f"⚠️ 第 {idx} 项无可用资源链接，跳过")
                    failed += 1
                    _set_task_state(failed_count=failed)
                    continue

                _add_log(f"[{idx}/{len(all_items)}] 正在下载: {media_info['title'][:30]}...")
                result = download_media(media_info, target_dir, custom_dir=mix_dir,
                                        skip_existing=True, progress_key=progress_key)
                if result.get("skipped"):
                    skipped += 1
                downloaded += 1
                _set_task_state(downloaded_count=downloaded, current_title=result["title"])
            except Exception as e:
                failed += 1
                _set_task_state(failed_count=failed)
                _add_log(f"❌ 第 {idx} 项下载失败: {str(e)}")

            # 每个作品之间的间隔
            if idx < len(all_items):
                delay = random.uniform(1.0, 3.0)
                time.sleep(delay)

        _add_log(f"🎉 批量下载合集任务结束! 成功: {downloaded - skipped}，跳过已下载: {skipped}，失败: {failed}")
        add_history_item(mix_name, "合集", mix_dir, 0)
        _set_task_state(status="completed")

    except Exception as outer_err:
        _add_log(f"💥 批量下载合集任务发生错误: {str(outer_err)}")
        _set_task_state(status="failed")


@snapshot_media_layout
def _run_user_download_task(sec_uid: str, types: list, max_pages: int, target_dir: Path):
    """后台线程：下载博主的作品、喜欢或合集（支持组合）"""
    _add_log(f"正在准备抓取博主资源，目标 sec_uid: {sec_uid[:20]}...")
    client = DouyinClient()

    try:
        # Capture cookies first
        try:
            client.session.get("https://www.douyin.com/", timeout=10)
        except Exception:
            pass

        # 解析昵称
        _add_log("正在获取博主资料...")
        nickname = "未知用户"
        try:
            user_res = client.get_user_detail(sec_uid)
            if user_res and user_res.get("user"):
                nickname = user_res["user"].get("nickname", "未知用户")
        except Exception:
            pass
        nickname = clean_filename(nickname)
        _add_log(f"当前博主: {nickname}")

        # 1. 下载作品 (Post)
        if "post" in types:
            if _task_cancel_event.is_set():
                _add_log("⚠️ 用户取消了任务")
                _set_task_state(status="cancelled")
                return

            _add_log(f"🚀 [1/4] 开始抓取博主作品列表...")
            all_items = []
            cursor = 0
            page = 0
            while page < max_pages if max_pages > 0 else True:
                if _task_cancel_event.is_set():
                    _add_log("⚠️ 用户取消了任务")
                    _set_task_state(status="cancelled")
                    return
                page += 1
                _add_log(f"正在获取作品第 {page} 页 (cursor={cursor})...")
                try:
                    aweme_list, next_cursor, has_more = client.get_user_videos(sec_uid, cursor)
                except Exception as e:
                    _add_log(f"⚠️ 获取作品第 {page} 页失败: {e}")
                    break
                if not aweme_list:
                    break
                all_items.extend(aweme_list)
                if not has_more:
                    break
                cursor = next_cursor
                time.sleep(random.uniform(1.0, 2.5))

            if all_items:
                post_key = f"post:{sec_uid}"
                _log_resume_status("作品批量任务", all_items, post_key)
                _add_log(f"作品列表获取完成！共 {len(all_items)} 个作品待下载。")
                _reset_task_state(total=len(all_items))
                downloaded = 0
                skipped = 0
                failed = 0
                for idx, item in enumerate(all_items, 1):
                    if _task_cancel_event.is_set():
                        _add_log("⚠️ 用户取消了任务")
                        _set_task_state(status="cancelled")
                        return
                    _set_task_state(current_index=idx)
                    try:
                        media_info = DouyinClient.parse_media_info(item)
                        _add_log(f"[{idx}/{len(all_items)}] 正在下载作品: {media_info['title'][:30]}")
                        result = download_media(media_info, target_dir, custom_dir=target_dir / nickname,
                                                skip_existing=True, progress_key=post_key)
                        if result.get("skipped"):
                            skipped += 1
                        downloaded += 1
                        _set_task_state(downloaded_count=downloaded, current_title=result["title"])
                    except Exception as e:
                        if _task_cancel_event.is_set() or "用户取消" in str(e):
                            _add_log("⚠️ 用户取消了任务")
                            _set_task_state(status="cancelled")
                            return
                        failed += 1
                        _set_task_state(failed_count=failed)
                        _add_log(f"❌ 第 {idx} 项作品下载失败: {e}")
                    if _task_cancel_event.is_set():
                        _add_log("⚠️ 用户取消了任务")
                        _set_task_state(status="cancelled")
                        return
                    time.sleep(random.uniform(0.3, 0.8))
                _add_log(f"🎉 博主作品下载结束! 成功: {downloaded - skipped}，跳过已下载: {skipped}，失败: {failed}")
                add_history_item(f"{nickname}的作品", "批量", media_directory(target_dir, nickname), downloaded)
            else:
                _add_log("该博主作品列表为空或获取失败。")

        # 2. 下载喜欢 (Like)
        if "like" in types:
            if _task_cancel_event.is_set():
                _add_log("⚠️ 用户取消了任务")
                _set_task_state(status="cancelled")
                return

            _add_log(f"🚀 [2/4] 开始抓取博主喜欢列表...")
            all_items = []
            cursor = 0
            page = 0
            while page < max_pages if max_pages > 0 else True:
                if _task_cancel_event.is_set():
                    _add_log("⚠️ 用户取消了任务")
                    _set_task_state(status="cancelled")
                    return
                page += 1
                _add_log(f"正在获取喜欢第 {page} 页 (cursor={cursor})...")
                try:
                    res = client.get_liked_videos(sec_uid, cursor)
                    if res.get("status_code") != 0:
                        _add_log(f"⚠️ 获取喜欢失败: {res.get('status_msg')}")
                        break
                    aweme_list = res.get("aweme_list") or []
                    next_cursor = res.get("max_cursor", 0)
                    has_more = res.get("has_more", 0)
                    has_more_bool = has_more if isinstance(has_more, bool) else (int(has_more) == 1)
                except Exception as e:
                    _add_log(f"⚠️ 获取喜欢第 {page} 页失败: {e}")
                    break
                if not aweme_list:
                    break
                all_items.extend(aweme_list)
                if not has_more_bool:
                    break
                cursor = next_cursor
                time.sleep(random.uniform(1.0, 2.5))

            if all_items:
                like_dir = media_directory(target_dir, nickname, grouped_directory=target_dir / f"{nickname}的喜欢")
                like_key = f"like:{sec_uid}"
                _log_resume_status("喜欢批量任务", all_items, like_key)
                _add_log(f"喜欢列表获取完成！共 {len(all_items)} 个作品待下载。")
                _reset_task_state(total=len(all_items))
                downloaded = 0
                skipped = 0
                failed = 0
                for idx, item in enumerate(all_items, 1):
                    if _task_cancel_event.is_set():
                        _add_log("⚠️ 用户取消了任务")
                        _set_task_state(status="cancelled")
                        return
                    _set_task_state(current_index=idx)
                    try:
                        media_info = DouyinClient.parse_media_info(item)
                        _add_log(f"[{idx}/{len(all_items)}] 正在下载喜欢: {media_info['title'][:30]}")
                        result = download_media(media_info, target_dir, custom_dir=like_dir,
                                                skip_existing=True, progress_key=like_key)
                        if result.get("skipped"):
                            skipped += 1
                        downloaded += 1
                        _set_task_state(downloaded_count=downloaded, current_title=result["title"])
                    except Exception as e:
                        failed += 1
                        _set_task_state(failed_count=failed)
                        _add_log(f"❌ 第 {idx} 项喜欢下载失败: {e}")
                    time.sleep(random.uniform(0.5, 1.5))
                _add_log(f"🎉 博主喜欢下载结束! 成功: {downloaded - skipped}，跳过已下载: {skipped}，失败: {failed}")
                add_history_item(f"{nickname}的喜欢", "批量", like_dir, downloaded)
                _set_task_state(last_saved_path=str(like_dir))
            else:
                _add_log("该博主未公开喜欢列表，或喜欢列表为空。")

        # 3. 下载合集 (Mix)
        if "mix" in types:
            if _task_cancel_event.is_set():
                _add_log("⚠️ 用户取消了任务")
                _set_task_state(status="cancelled")
                return

            _add_log(f"🚀 [3/4] 开始抓取博主创建的合集列表...")
            mix_infos = []
            try:
                mix_infos, _, _ = client.get_user_mixes(sec_uid)
            except Exception as e:
                _add_log(f"⚠️ 获取合集列表失败: {e}")

            if mix_infos:
                _add_log(f"已获取到 {len(mix_infos)} 个合集，开始逐个下载...")
                for m_idx, m_info in enumerate(mix_infos, 1):
                    if _task_cancel_event.is_set():
                        _add_log("⚠️ 用户取消了任务")
                        _set_task_state(status="cancelled")
                        return
                    mix_id = m_info.get("mix_id")
                    mix_name = m_info.get("mix_name", f"合集_{mix_id}")
                    _add_log(f"📦 正在处理第 {m_idx}/{len(mix_infos)} 个合集: 「{mix_name}」")

                    mix_items = []
                    cursor = 0
                    while True:
                        if _task_cancel_event.is_set():
                            _add_log("⚠️ 用户取消了任务")
                            _set_task_state(status="cancelled")
                            return
                        try:
                            aweme_list, next_cursor, has_more = client.get_mix_videos(mix_id, cursor)
                            if not aweme_list:
                                break
                            mix_items.extend(aweme_list)
                            if not has_more:
                                break
                            cursor = next_cursor
                            time.sleep(random.uniform(1.0, 2.5))
                        except Exception as e:
                            _add_log(f"⚠️ 获取合集 {mix_name} 列表失败: {e}")
                            break

                    if mix_items:
                        mix_key = f"mix:{mix_id}"
                        _log_resume_status(f"合集 「{mix_name}」", mix_items, mix_key)
                        _reset_task_state(total=len(mix_items))
                        downloaded = 0
                        skipped = 0
                        failed = 0
                        mix_dir = media_directory(target_dir, nickname, grouped_directory=target_dir / nickname / f"合集_{clean_filename(mix_name)}")
                        mix_dir.mkdir(parents=True, exist_ok=True)
                        for idx, item in enumerate(mix_items, 1):
                            if _task_cancel_event.is_set():
                                _add_log("⚠️ 用户取消了任务")
                                _set_task_state(status="cancelled")
                                return
                            _set_task_state(current_index=idx)
                            try:
                                media_info = DouyinClient.parse_media_info(item)
                                _add_log(f"[{idx}/{len(mix_items)}] 正在下载合集视频: {media_info['title'][:30]}")
                                result = download_media(media_info, target_dir, custom_dir=mix_dir,
                                                        skip_existing=True, progress_key=mix_key)
                                if result.get("skipped"):
                                    skipped += 1
                                downloaded += 1
                                _set_task_state(downloaded_count=downloaded, current_title=result["title"], last_saved_path=str(mix_dir))
                            except Exception as e:
                                failed += 1
                                _set_task_state(failed_count=failed)
                                _add_log(f"❌ 下载失败: {e}")
                            time.sleep(random.uniform(0.5, 1.5))
                        _add_log(f"🎉 合集 「{mix_name}」 下载结束! 成功: {downloaded - skipped}，跳过已下载: {skipped}，失败: {failed}")
                        add_history_item(mix_name, "合集", mix_dir, downloaded)
            else:
                _add_log("该博主未创建任何合集。")

        # 4. 下载日常 (Story)
        if "story" in types:
            if _task_cancel_event.is_set():
                _add_log("⚠️ 用户取消了任务")
                _set_task_state(status="cancelled")
                return

            _add_log(f"🚀 [4/4] 开始抓取博主日常列表...")
            all_items = []
            cursor = 0
            page = 0
            while page < max_pages if max_pages > 0 else True:
                if _task_cancel_event.is_set():
                    _add_log("⚠️ 用户取消了任务")
                    _set_task_state(status="cancelled")
                    return
                page += 1
                _add_log(f"正在获取日常第 {page} 页 (cursor={cursor})...")
                try:
                    aweme_list, next_cursor, has_more = client.get_user_stories(sec_uid, cursor)
                except Exception as e:
                    _add_log(f"⚠️ 获取日常第 {page} 页失败: {e}")
                    break
                if not aweme_list:
                    break
                all_items.extend(aweme_list)
                if not has_more:
                    break
                cursor = next_cursor
                time.sleep(random.uniform(1.0, 2.5))

            if all_items:
                story_key = f"story:{sec_uid}"
                _log_resume_status("日常批量任务", all_items, story_key)
                _add_log(f"日常列表获取完成！共 {len(all_items)} 个日常待下载。")
                _reset_task_state(total=len(all_items))
                downloaded = 0
                skipped = 0
                failed = 0
                for idx, item in enumerate(all_items, 1):
                    if _task_cancel_event.is_set():
                        _add_log("⚠️ 用户取消了任务")
                        _set_task_state(status="cancelled")
                        return
                    _set_task_state(current_index=idx)
                    try:
                        media_info = DouyinClient.parse_media_info(item)
                        _add_log(f"[{idx}/{len(all_items)}] 正在下载日常: {media_info['title'][:30]}")
                        result = download_media(media_info, target_dir, custom_dir=target_dir / f"{nickname}的日常",
                                                skip_existing=True, progress_key=story_key)
                        if result.get("skipped"):
                            skipped += 1
                        downloaded += 1
                        _set_task_state(downloaded_count=downloaded, current_title=result["title"])
                    except Exception as e:
                        failed += 1
                        _set_task_state(failed_count=failed)
                        _add_log(f"❌ 第 {idx} 项日常下载失败: {e}")
                    time.sleep(random.uniform(0.5, 1.5))
                _add_log(f"🎉 博主日常下载结束! 成功: {downloaded - skipped}，跳过已下载: {skipped}，失败: {failed}")
                add_history_item(f"{nickname}的日常", "批量", media_directory(target_dir, nickname, grouped_directory=target_dir / f"{nickname}的日常"), downloaded)
            else:
                _add_log("该博主日常列表为空或获取失败。")

        # 5. 下载收藏 (Collect)
        if "collect" in types:
            if _task_cancel_event.is_set():
                _add_log("⚠️ 用户取消了任务")
                _set_task_state(status="cancelled")
                return

            _add_log(f"🚀 开始抓取您的个人收藏列表...")
            all_items = []
            cursor = 0
            page = 0
            while page < max_pages if max_pages > 0 else True:
                if _task_cancel_event.is_set():
                    _add_log("⚠️ 用户取消了任务")
                    _set_task_state(status="cancelled")
                    return
                page += 1
                _add_log(f"正在获取收藏第 {page} 页 (cursor={cursor})...")
                try:
                    res = client.get_collected_videos(cursor)
                    aweme_list = res.get("aweme_list") or []
                    next_cursor = res.get("cursor") if res.get("cursor") is not None else res.get("max_cursor", 0)
                    has_more = res.get("has_more", False)
                except Exception as e:
                    _add_log(f"⚠️ 获取收藏第 {page} 页失败: {e}")
                    break
                if not aweme_list:
                    break
                all_items.extend(aweme_list)
                if not has_more:
                    break
                cursor = next_cursor
                time.sleep(random.uniform(1.0, 2.5))

            if all_items:
                collect_key = f"collect:{sec_uid}"
                _log_resume_status("收藏批量任务", all_items, collect_key)
                _add_log(f"收藏列表获取完成！共 {len(all_items)} 个作品待下载。")
                _reset_task_state(total=len(all_items))
                downloaded = 0
                skipped = 0
                failed = 0
                collect_dir = media_directory(target_dir, nickname, grouped_directory=target_dir / f"{nickname}的收藏")
                collect_dir.mkdir(parents=True, exist_ok=True)
                for idx, item in enumerate(all_items, 1):
                    if _task_cancel_event.is_set():
                        _add_log("⚠️ 用户取消了任务")
                        _set_task_state(status="cancelled")
                        return
                    _set_task_state(current_index=idx)
                    try:
                        media_info = DouyinClient.parse_media_info(item)
                        _add_log(f"[{idx}/{len(all_items)}] 正在下载收藏: {media_info['title'][:30]}")
                        result = download_media(media_info, target_dir, custom_dir=collect_dir,
                                                skip_existing=True, progress_key=collect_key)
                        if result.get("skipped"):
                            skipped += 1
                        downloaded += 1
                        _set_task_state(downloaded_count=downloaded, current_title=result["title"])
                    except Exception as e:
                        failed += 1
                        _set_task_state(failed_count=failed)
                        _add_log(f"❌ 第 {idx} 项收藏下载失败: {e}")
                    time.sleep(random.uniform(0.5, 1.5))
                _add_log(f"🎉 个人收藏下载结束! 成功: {downloaded - skipped}，跳过已下载: {skipped}，失败: {failed}")
                add_history_item(f"{nickname}的收藏", "批量", collect_dir, downloaded)
                _set_task_state(last_saved_path=str(collect_dir))
            else:
                _add_log("您的收藏列表为空。")

        # 6. 下载直播回放 (Replay)
        if "replay" in types:
            if _task_cancel_event.is_set():
                _add_log("⚠️ 用户取消了任务")
                _set_task_state(status="cancelled")
                return

            _add_log(f"🚀 开始抓取博主直播回放列表...")
            all_items = []
            cursor = 0
            page = 0
            while page < max_pages if max_pages > 0 else True:
                if _task_cancel_event.is_set():
                    _add_log("⚠️ 用户取消了任务")
                    _set_task_state(status="cancelled")
                    return
                page += 1
                _add_log(f"正在获取直播回放第 {page} 页 (cursor={cursor})...")
                try:
                    aweme_list, next_cursor, has_more = client.get_user_replays(sec_uid, cursor)
                except Exception as e:
                    _add_log(f"⚠️ 获取直播回放第 {page} 页失败: {e}")
                    break
                if not aweme_list:
                    break
                all_items.extend(aweme_list)
                if not has_more:
                    break
                cursor = next_cursor
                time.sleep(random.uniform(1.0, 2.5))

            if all_items:
                replay_key = f"replay:{sec_uid}"
                _log_resume_status("直播回放批量任务", all_items, replay_key)
                _add_log(f"直播回放列表获取完成！共 {len(all_items)} 个回放待下载。")
                _reset_task_state(total=len(all_items))
                downloaded = 0
                skipped = 0
                failed = 0
                replay_dir = media_directory(target_dir, nickname, grouped_directory=target_dir / f"{nickname}的直播回放")
                replay_dir.mkdir(parents=True, exist_ok=True)
                for idx, item in enumerate(all_items, 1):
                    if _task_cancel_event.is_set():
                        _add_log("⚠️ 用户取消了任务")
                        _set_task_state(status="cancelled")
                        return
                    _set_task_state(current_index=idx)
                    try:
                        media_info = DouyinClient.parse_media_info(item)
                        media_info["is_replay"] = True
                        _add_log(f"[{idx}/{len(all_items)}] 正在下载直播回放: {media_info['title'][:30]}")
                        result = download_media(media_info, target_dir, custom_dir=replay_dir,
                                                skip_existing=True, progress_key=replay_key)
                        if result.get("skipped"):
                            skipped += 1
                        downloaded += 1
                        _set_task_state(downloaded_count=downloaded, current_title=result["title"], last_saved_path=str(replay_dir))
                    except Exception as e:
                        failed += 1
                        _set_task_state(failed_count=failed)
                        _add_log(f"❌ 第 {idx} 项直播回放下载失败: {e}")
                    time.sleep(random.uniform(0.5, 1.5))
                _add_log(f"🎉 博主直播回放下载结束! 成功: {downloaded - skipped}，跳过已下载: {skipped}，失败: {failed}")
                add_history_item(f"{nickname}的直播回放", "批量", replay_dir, downloaded)
                _set_task_state(last_saved_path=str(replay_dir))
            else:
                _add_log("该博主暂无公开直播回放记录。")

        _add_log(f"🎉 博主 「{nickname}」 的所有抓取下载任务已全部完成！")
        _set_task_state(status="completed")

    except Exception as outer_err:
        _add_log(f"💥 批量下载任务发生错误: {str(outer_err)}")
        _set_task_state(status="failed")


@snapshot_media_layout
def _run_liked_download_task(sec_uid: str, max_pages: int, target_dir: Path):
    """后台线程：使用 API 获取用户所有点赞作品并下载"""
    _add_log(f"正在准备抓取点赞资源，目标 sec_uid: {sec_uid[:20] if sec_uid else '当前登录用户'}...")

    client = DouyinClient()

    try:
        # 优化：如果是空，先获取一次自己的 sec_uid
        if not sec_uid:
            _add_log("未提供 sec_uid，正在获取登录用户自己的 sec_uid...")
            sec_uid = client.get_self_sec_uid()
            if not sec_uid:
                raise Exception("未登录或获取个人信息失败，请先扫码登录获取 Cookie")
            _add_log(f"成功获取当前登录用户 sec_uid: {sec_uid[:20]}...")

        # 解析昵称
        _add_log("正在获取点赞用户资料...")
        nickname = "未知用户"
        try:
            user_res = client.get_user_detail(sec_uid)
            if user_res and user_res.get("user"):
                nickname = user_res["user"].get("nickname", "未知用户")
        except Exception:
            pass
        nickname = clean_filename(nickname)
        liked_dir = media_directory(target_dir, nickname, grouped_directory=target_dir / f"{nickname}的喜欢")
        liked_dir.mkdir(parents=True, exist_ok=True)

        # 第一步：收集所有作品列表
        _add_log("正在通过 API 获取用户点赞作品列表...")
        all_items = []
        cursor = 0
        page = 0

        while page < max_pages:
            # 检查是否取消
            if _task_cancel_event.is_set():
                _add_log("⚠️ 用户取消了任务")
                _set_task_state(status="cancelled")
                return

            page += 1
            _add_log(f"正在获取第 {page} 页点赞数据 (cursor={cursor})...")

            try:
                res = client.get_liked_videos(sec_uid, cursor)
                if res.get("status_code") != 0:
                    msg = res.get("status_msg", "未知错误")
                    raise Exception(f"获取失败: {msg}")
                aweme_list = res.get("aweme_list") or []
                next_cursor = res.get("max_cursor", 0)
                has_more = res.get("has_more", 0)
                if isinstance(has_more, bool):
                    has_more_bool = has_more
                else:
                    has_more_bool = int(has_more) == 1
            except Exception as e:
                _add_log(f"⚠️ 获取第 {page} 页点赞数据失败: {str(e)}，尝试继续...")
                break

            if not aweme_list:
                _add_log(f"第 {page} 页返回空数据，已到达最后一页")
                break

            all_items.extend(aweme_list)
            _add_log(f"第 {page} 页获取到 {len(aweme_list)} 个作品，累计 {len(all_items)} 个")

            if not has_more_bool:
                _add_log("已获取全部点赞作品数据")
                break

            cursor = next_cursor
            # 随机延迟避免风控
            delay = random.uniform(1.5, 4.0)
            _add_log(f"休眠 {delay:.1f} 秒规避频率风控...")
            time.sleep(delay)

        if not all_items:
            _set_task_state(status="failed")
            _add_log("❌ 未能获取到任何点赞作品数据，请确认登录状态或链接")
            return

        liked_key = f"like:{sec_uid}" if sec_uid else "like:self"
        _log_resume_status("点赞批量任务", all_items, liked_key)
        _add_log(f"🚀 点赞作品列表获取完成！共 {len(all_items)} 个作品待处理")
        _reset_task_state(total=len(all_items))

        # 第二步：逐个下载
        downloaded = 0
        skipped = 0
        failed = 0

        for idx, item in enumerate(all_items, 1):
            # 检查是否取消
            if _task_cancel_event.is_set():
                _add_log("⚠️ 用户取消了任务")
                _set_task_state(status="cancelled")
                return

            _set_task_state(current_index=idx)

            try:
                media_info = DouyinClient.parse_media_info(item)
                if not media_info["urls"]:
                    _add_log(f"⚠️ 第 {idx} 项无可用资源链接，跳过")
                    failed += 1
                    _set_task_state(failed_count=failed)
                    continue

                _add_log(f"[{idx}/{len(all_items)}] 正在下载: {media_info['title'][:30]}...")
                result = download_media(media_info, target_dir, custom_dir=liked_dir,
                                        skip_existing=True, progress_key=liked_key)
                if result.get("skipped"):
                    skipped += 1
                downloaded += 1
                _set_task_state(downloaded_count=downloaded, current_title=result["title"])
            except Exception as e:
                failed += 1
                _set_task_state(failed_count=failed)
                _add_log(f"❌ 第 {idx} 项下载失败: {str(e)}")

            # 每个作品之间的间隔
            if idx < len(all_items):
                delay = random.uniform(1.0, 3.0)
                time.sleep(delay)

        _add_log(f"🎉 批量下载点赞任务结束! 成功: {downloaded - skipped}，跳过已下载: {skipped}，失败: {failed}")
        add_history_item(f"{nickname}的喜欢", "批量", liked_dir, downloaded)
        _set_task_state(status="completed")

    except Exception as outer_err:
        _add_log(f"💥 批量下载点赞任务发生错误: {str(outer_err)}")
        _set_task_state(status="failed")


@snapshot_media_layout
def _run_batch_items_download_task(items: list, target_dir: Path, source_name: str = ""):
    """后台线程：下载指定的作品列表"""
    _add_log(f"正在准备批量下载选中的 {len(items)} 个作品...")
    progress_key = f"batch:{source_name}" if source_name else ""
    _log_resume_status("批量下载任务", items, progress_key)
    _reset_task_state(total=len(items))

    downloaded = 0
    skipped = 0
    failed = 0

    for idx, item in enumerate(items, 1):
        # 检查是否取消
        if _task_cancel_event.is_set():
            _add_log("⚠️ 用户取消了任务")
            _set_task_state(status="cancelled")
            return

        _set_task_state(current_index=idx)

        try:
            media_info = DouyinClient.parse_media_info(item)
            if not media_info["urls"]:
                _add_log(f"⚠️ 第 {idx} 项无可用资源链接，跳过")
                failed += 1
                _set_task_state(failed_count=failed)
                continue

            _add_log(f"[{idx}/{len(items)}] 正在下载: {media_info['title'][:30]}...")
            custom_dir = target_dir / source_name if source_name else None
            result = download_media(media_info, target_dir, custom_dir=custom_dir,
                                    skip_existing=True, progress_key=progress_key)
            if result.get("skipped"):
                skipped += 1
            downloaded += 1
            _set_task_state(downloaded_count=downloaded, current_title=result["title"])
        except Exception as e:
            failed += 1
            _set_task_state(failed_count=failed)
            _add_log(f"❌ 第 {idx} 项下载失败: {str(e)}")

        # 每个作品之间的间隔
        if idx < len(items):
            delay = random.uniform(1.0, 3.0)
            time.sleep(delay)

    _add_log(f"🎉 批量下载任务结束! 成功: {downloaded - skipped}，跳过已下载: {skipped}，失败: {failed}")
    if source_name and len(items) > 1 and downloaded > 0:
        add_history_item(f"{source_name} (批量下载)", "批量", media_directory(target_dir, source_name, grouped_directory=target_dir / source_name), 0)
    _set_task_state(status="completed")


@snapshot_media_layout
def _run_live_download_task(room_info: dict, target_dir: Path, quality: str = ""):
    """后台线程：实时录制直播流"""
    try:
        download_live_stream(room_info, target_dir, quality=quality)
        if _task_cancel_event.is_set():
            _set_task_state(status="cancelled", task_type="live")
        else:
            _set_task_state(status="completed", task_type="live")
    except Exception as e:
        _add_log(f"💥 直播录制任务异常: {e}")
        _set_task_state(status="failed", task_type="live")



# ── Blueprint API 路由 ────────────────────────────────────

def get_download_queue():
    global _queue_instance
    from backend.douyin_queue import DownloadQueue, ProfileRunner, stream_transfer
    with _queue_init_lock:
        if _queue_instance is None:
            def transfer(url, path, context):
                return stream_transfer(url, path, context, get=http_requests.get,
                                       proxies=get_proxies_dict(), headers={"User-Agent": USER_AGENT, "Referer": REFERER})
            def bind_logger(logger):
                _task_local.logger = logger
            runner = ProfileRunner(DOUYIN_DIR, DouyinClient, DouyinClient.parse_media_info,
                                   clean_filename, transfer, history=add_history_item, bind_logger=bind_logger,
                                   text_enabled=media_text_enabled, folders_enabled=media_folders_enabled,
                                   bgm_enabled=lambda: get_settings().get("save_douyin_bgm", True) is not False)
            _queue_instance = DownloadQueue(DATA_DIR / "douyin_queue", runner,
                                           activity_lock=_download_activity_lock,
                                           external_busy=lambda: _task_state["status"] == "running")
        return _queue_instance


@douyin_bp.before_request
def _guard_legacy_download():
    # Hold a reservation until the handler has either completed its synchronous
    # transfer or published its legacy running state. Queue scheduling uses this
    # same lock, eliminating the check/start race.
    legacy = {"douyin.download_single", "douyin.download_user", "douyin.download_liked", "douyin.download_batch", "douyin.clear_history"}
    if request.endpoint not in legacy:
        return None
    if request.endpoint == "douyin.download_user":
        data = request.get_json(silent=True)
        if isinstance(data, dict) and data.get("types") == ["post"]:
            return None
    _download_activity_lock.acquire()
    if request.endpoint == "douyin.clear_history" and _task_state["status"] == "running":
        _download_activity_lock.release()
        return jsonify({"error": "下载任务进行中，请停止后再清空下载目录"}), 409
    if _queue_instance is not None and _queue_instance.has_active():
        _download_activity_lock.release()
        return jsonify({"error": "主页队列正在下载。可继续添加博主；使用单条、合集或直播功能前请暂停主页队列"}), 409
    g.douyin_legacy_reserved = True


@douyin_bp.teardown_request
def _release_legacy_download(_error=None):
    if getattr(g, "douyin_legacy_reserved", False):
        g.douyin_legacy_reserved = False
        _download_activity_lock.release()


def _enqueue_profiles(authors, rules=None, mode=None):
    from backend.douyin_rules import RuleError
    try:
        result = get_download_queue().enqueue(authors, rules, mode)
        return jsonify({**result, "task_started": True, "queued": True, "message": "已加入主页下载队列"})
    except RuleError as exc:
        return jsonify({"error": str(exc)}), 400


@douyin_bp.route("/queue", methods=["GET", "POST"])
def profile_queue():
    if request.method == "POST":
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "请求格式错误"}), 400
        return _enqueue_profiles(data.get("authors"), data.get("rules"), data.get("mode"))
    try:
        since = max(0, int(request.args.get("since", "0")))
    except ValueError:
        return jsonify({"error": "进度游标格式错误"}), 400
    return jsonify(get_download_queue().snapshot(since))


@douyin_bp.route("/queue/mode", methods=["POST"])
def profile_queue_mode():
    from backend.douyin_rules import RuleError
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "请求格式错误"}), 400
    try:
        get_download_queue().set_mode(data.get("mode"))
        return jsonify({"ok": True})
    except RuleError as exc:
        return jsonify({"error": str(exc)}), 400


@douyin_bp.route("/queue/<job_id>/<action>", methods=["POST"])
def profile_queue_control(job_id, action):
    from backend.douyin_rules import RuleError
    try:
        get_download_queue().control(job_id, action)
        return jsonify({"ok": True})
    except KeyError:
        return jsonify({"error": "任务不存在"}), 404
    except RuleError as exc:
        return jsonify({"error": str(exc)}), 400


@douyin_bp.route("/queue/<job_id>/logs", methods=["GET"])
def profile_queue_logs(job_id):
    try:
        since = max(0, int(request.args.get("since", "0")))
        return jsonify(get_download_queue().logs(job_id, since))
    except KeyError:
        return jsonify({"error": "任务不存在"}), 404
    except ValueError:
        return jsonify({"error": "日志游标格式错误"}), 400


@douyin_bp.route("/download-single", methods=["POST"])
def download_single():
    """解析并下载单条抖音视频/图文/直播回放/实时直播"""
    data = request.get_json() or {}
    raw_url = data.get("url", "").strip()
    quality = data.get("quality", "").strip()

    if not raw_url:
        return jsonify({"error": "请输入有效的链接"}), 400

    ensure_douyin_dirs()

    try:
        client = DouyinClient()

        # 1. 链接预解析
        final_url = client.resolve_share_url(raw_url)
        _add_log(f"链接解析完成: {final_url}")

        # Check if it is a mix/collection
        mix_match = re.search(r"(?:collection|mix)/(\d+)", final_url)
        if not mix_match:
            mix_match = re.search(r"mix_id=(\d+)", final_url)

        # Check if it is a music track
        music_match = re.search(r"music/(\d+)", final_url)
        if not music_match:
            music_match = re.search(r"music_id=(\d+)", final_url)

        # Check if it is a live replay (vsdetail / reflow episode)
        replay_match = re.search(r"vsdetail/(\d+)", final_url)
        if not replay_match:
            replay_match = re.search(r"(?:reflow/)?episode/(\d+)", final_url)
        if not replay_match:
            replay_match = re.search(r"episode_id=(\d+)", final_url)

        # Check if it is a live room
        live_match = re.search(r"live\.douyin\.com/(\d+)", final_url)
        if not live_match:
            live_match = re.search(r"/follow/live/(\d+)", final_url)
        if not live_match:
            live_match = re.search(r"webcast/reflow/(\d+)", final_url)

        if mix_match:
            mix_id = mix_match.group(1)
            # Check if there is already a running task
            if _task_state["status"] == "running":
                return jsonify({"error": "当前已有正在运行的批量下载任务，请等待完成"}), 400

            global _task_cancel_event
            _task_cancel_event.clear()
            _set_task_state(status="running")

            # Asynchronously start background task
            thread = threading.Thread(
                target=_run_mix_download_task,
                args=(mix_id, DOUYIN_DIR)
            )
            thread.daemon = True
            thread.start()

            return jsonify({
                "message": "已启动合集批量下载",
                "task_started": True
            })

        elif music_match:
            music_id = music_match.group(1)
            # Fetch music details
            music_info = client.get_music_detail(music_id)
            # Download music
            result = download_music_file(music_info, DOUYIN_DIR)
            return jsonify({
                "message": "下载成功",
                "data": result,
                "title": result["title"]
            })

        elif replay_match:
            replay_id = replay_match.group(1)
            _add_log(f"提取到直播回放 ID: {replay_id}")
            detail = client.get_replay_detail(replay_id)
            _add_log("成功获取直播回放详情")
            media_info = DouyinClient.parse_media_info(detail)
            media_info["is_replay"] = True
            if not media_info["urls"]:
                return jsonify({"error": "无法获取回放视频下载链接，可能需要有效 Cookie 或回放已过期/删除"}), 400
            result = download_media(media_info, DOUYIN_DIR)
            return jsonify({
                "message": "回放下载成功",
                "data": result,
                "title": media_info["title"]
            })

        elif live_match:
            room_id = live_match.group(1)
            sec_user_match = re.search(r"sec_user_id=([A-Za-z0-9_\-]+)", final_url)
            sec_uid = sec_user_match.group(1) if sec_user_match else ""
            _add_log(f"提取到直播间 ID: {room_id}")
            room_info = client.get_live_room_info(room_id, sec_uid)
            if not room_info:
                return jsonify({"error": f"无法获取直播间 {room_id} 的信息，可能主播尚未开播或链接已失效"}), 400

            room = room_info.get("room") or room_info
            user = room_info.get("user") or room.get("owner") or room.get("ownerUser") or {}
            live_title = room.get("title") or f"直播_{room_id}"
            anchor_name = user.get("nickname") or "未知主播"

            if _task_state["status"] == "running":
                return jsonify({"error": "当前已有正在运行的任务，请等待完成或先取消"}), 400

            _task_cancel_event.clear()
            _reset_task_state(total=1, task_type="live")
            _set_task_state(
                status="running",
                task_type="live",
                current_title=f"正在录制直播: {anchor_name} - {live_title}",
                duration_seconds=0,
                recorded_size=0
            )

            thread = threading.Thread(
                target=_run_live_download_task,
                args=(room_info, DOUYIN_DIR, quality)
            )
            thread.daemon = True
            thread.start()

            return jsonify({
                "message": f"已启动直播间「{anchor_name}」的实时录制，可在下方实时查看并随时停止",
                "task_started": True,
                "title": live_title
            })

        # 2. 提取 aweme_id
        aweme_id = DouyinClient.extract_aweme_id(final_url)
        if not aweme_id:
            return jsonify({"error": "无法从链接中提取作品 ID"}), 400
        _add_log(f"提取到作品 ID: {aweme_id}")

        # 3. 调用 API 获取详情
        detail = client.get_video_detail(aweme_id, share_url=final_url)
        _add_log("成功获取作品详情")

        # 4. 解析资源信息
        media_info = DouyinClient.parse_media_info(detail)
        if not media_info["urls"]:
            return jsonify({"error": "无法获取资源下载链接，可能需要有效的 Cookie"}), 400

        # 5. 下载
        result = download_media(media_info, DOUYIN_DIR)

        return jsonify({
            "message": "下载成功",
            "data": result,
            "title": media_info["title"]
        })

    except Exception as e:
        return jsonify({"error": f"下载失败: {str(e)}"}), 500


@douyin_bp.route("/detect-url", methods=["POST"])
def detect_url():
    """检测并解析抖音链接类型"""
    data = request.get_json() or {}
    raw_url = data.get("url", "").strip()

    if not raw_url:
        return jsonify({"error": "请输入有效的链接"}), 400

    ensure_douyin_dirs()

    try:
        client = DouyinClient()

        # 1. 链接预解析
        final_url = client.resolve_share_url(raw_url)

        # 2. 类型识别
        # Check Live Replay (https://www.douyin.com/vsdetail/{id} or /reflow/episode/{id})
        replay_match = re.search(r"vsdetail/(\d+)", final_url)
        if not replay_match:
            replay_match = re.search(r"(?:reflow/)?episode/(\d+)", final_url)
        if not replay_match:
            replay_match = re.search(r"episode_id=(\d+)", final_url)

        if replay_match:
            replay_id = replay_match.group(1)
            replay_title = ""
            author_name = "未知主播"
            cover = ""
            try:
                detail = client.get_replay_detail(replay_id)
                media_info = DouyinClient.parse_media_info(detail)
                replay_title = media_info.get("title", "")
                author_name = media_info.get("nickname", "未知主播")
                cover = media_info.get("cover", "")
            except Exception:
                pass
            name_str = f"「{replay_title}」" if replay_title else ""
            return jsonify({
                "type": "replay",
                "id": replay_id,
                "title": replay_title,
                "nickname": author_name,
                "cover": cover,
                "item_type": "video",
                "resolved_url": final_url,
                "message": f"直播回放 {name_str}"
            })

        # Check Live Room (https://live.douyin.com/{room_id} or webcast/reflow/{room_id})
        live_match = re.search(r"live\.douyin\.com/(\d+)", final_url)
        if not live_match:
            live_match = re.search(r"/follow/live/(\d+)", final_url)
        if not live_match:
            live_match = re.search(r"webcast/reflow/(\d+)", final_url)

        if live_match:
            room_id = live_match.group(1)
            sec_user_match = re.search(r"sec_user_id=([A-Za-z0-9_\-]+)", final_url)
            sec_uid = sec_user_match.group(1) if sec_user_match else ""
            room_title = ""
            anchor_name = "未知主播"
            is_live = False
            avatar = ""
            cover = ""
            signature = ""
            unique_id = ""
            follower_count = 0
            total_favorited = 0
            aweme_count = 0

            # 1. 尝试获取博主完整主页信息
            if sec_uid:
                try:
                    user_res = client.get_user_detail(sec_uid)
                    if user_res and user_res.get("user"):
                        u = user_res["user"]
                        anchor_name = u.get("nickname", "未知主播")
                        signature = u.get("signature", "")
                        unique_id = u.get("unique_id") or u.get("short_id") or ""
                        follower_count = u.get("follower_count") or u.get("mplatform_followers_count") or 0
                        total_favorited = u.get("total_favorited", 0)
                        aweme_count = u.get("aweme_count", 0)
                        avatar_thumb = u.get("avatar_thumb", {})
                        avatar_urls = avatar_thumb.get("url_list", []) if isinstance(avatar_thumb, dict) else []
                        if avatar_urls:
                            avatar = avatar_urls[0]
                except Exception:
                    pass

            # 2. 获取直播间状态和流信息
            live_qualities = []
            try:
                room_info = client.get_live_room_info(room_id, sec_uid)
                room = room_info.get("room") or room_info
                user = room_info.get("user") or room.get("owner") or room.get("ownerUser") or {}
                room_title = room.get("title", "")
                if not anchor_name or anchor_name == "未知主播":
                    anchor_name = user.get("nickname", "未知主播")
                status = room.get("status")
                is_live = (status == 2)
                if not avatar:
                    avatar_thumb = user.get("avatar_thumb") or user.get("avatarThumb") or {}
                    avatar_urls = avatar_thumb.get("url_list") or avatar_thumb.get("urlList") or []
                    avatar = avatar_urls[0] if avatar_urls else ""
                cover_dict = room.get("cover") or {}
                cover_urls = cover_dict.get("url_list") or cover_dict.get("urlList") or []
                cover = cover_urls[0] if cover_urls else ""

                # 解析多码率清晰度
                stream_dict = room.get("stream_url") or room.get("streamUrl") or {}
                flv_map = stream_dict.get("flv_pull_url") or stream_dict.get("flvPullUrl") or {}
                hls_map = stream_dict.get("hls_pull_url_map") or stream_dict.get("hlsPullUrlMap") or {}
                avail_keys = list(flv_map.keys()) if flv_map else list(hls_map.keys())

                quality_labels = {
                    "FULL_HD1": "1080P 蓝光 / 原画 (最高画质 / 文件较大)",
                    "FULL_HD": "1080P 超清 (最高画质 / 文件较大)",
                    "ORIGIN": "1080P 原画 (最高画质 / 占用极大)",
                    "HD1": "720P 超清 60帧 (中高画质)",
                    "HD": "720P 高清 (推荐 / 体积画质平衡)",
                    "SD2": "720P 高清 30帧 (推荐 / 节省内存与磁盘空间)",
                    "SD1": "540P 标清 (极小体积 / 最省内存与磁盘)",
                    "SD": "480P 标清 (极小体积 / 最省空间)",
                    "LD": "360P 流畅 (极低码率)"
                }
                for qk in ["SD2", "HD", "SD1", "HD1", "FULL_HD1", "FULL_HD", "ORIGIN", "SD", "LD"]:
                    if qk in avail_keys:
                        live_qualities.append({
                            "key": qk,
                            "name": quality_labels.get(qk, qk),
                            "is_default": (qk in ["SD2", "HD", "SD1"])
                        })
            except Exception:
                pass

            if not live_qualities:
                live_qualities = [
                    {"key": "SD2", "name": "720P 高清 (推荐 / 节省内存与体积)", "is_default": True},
                    {"key": "FULL_HD1", "name": "1080P 蓝光 / 原画 (最高画质 / 文件较大)", "is_default": False},
                    {"key": "SD1", "name": "540P 标清 (极小体积 / 最省空间)", "is_default": False},
                    {"key": "auto", "name": "自动选择最高清晰度", "is_default": False}
                ]

            name_str = f"「{anchor_name}」- {room_title}" if room_title else f"「{anchor_name}」"
            live_status = "(正在直播)" if is_live else "(已下播/待开播)"
            has_replays = False
            if sec_uid:
                try:
                    sample_replays, _, _ = client.get_user_replays(sec_uid, count=18)
                    has_replays = bool(sample_replays)
                except Exception:
                    has_replays = False

            return jsonify({
                "type": "live",
                "id": room_id,
                "sec_uid": sec_uid,
                "title": room_title,
                "nickname": anchor_name,
                "signature": signature,
                "unique_id": unique_id,
                "follower_count": follower_count,
                "total_favorited": total_favorited,
                "aweme_count": aweme_count,
                "avatar": avatar,
                "cover": cover,
                "is_live": is_live,
                "has_replays": has_replays,
                "live_qualities": live_qualities,
                "resolved_url": final_url,
                "message": f"抖音直播间 {name_str} {live_status}"
            })

        # Check Mix/Collection
        mix_match = re.search(r"(?:collection|mix)/(\d+)", final_url)
        if not mix_match:
            mix_match = re.search(r"mix_id=(\d+)", final_url)

        if mix_match:
            mix_id = mix_match.group(1)
            mix_name = ""
            try:
                aweme_list, _, _ = client.get_mix_videos(mix_id, cursor=0, count=1)
                if aweme_list and aweme_list[0].get("mix_info"):
                    mix_name = aweme_list[0]["mix_info"].get("mix_name", "")
            except Exception:
                pass
            name_str = f"「{mix_name}」" if mix_name else ""
            return jsonify({
                "type": "mix",
                "id": mix_id,
                "title": mix_name,
                "resolved_url": final_url,
                "message": f"视频合集 {name_str}"
            })

        # Check Music
        music_match = re.search(r"music/(\d+)", final_url)
        if not music_match:
            music_match = re.search(r"music_id=(\d+)", final_url)

        if music_match:
            music_id = music_match.group(1)
            music_title = ""
            try:
                music_info = client.get_music_detail(music_id)
                music_title = music_info.get("title", "")
            except Exception:
                pass
            name_str = f"「{music_title}」" if music_title else ""
            return jsonify({
                "type": "music",
                "id": music_id,
                "title": music_title,
                "resolved_url": final_url,
                "message": f"音乐原声 {name_str}"
            })

        # Check Single Video/Note
        aweme_id = DouyinClient.extract_aweme_id(final_url)
        if aweme_id:
            title = ""
            item_type = "video"
            nickname = "未知作者"
            cover = ""
            try:
                detail = client.get_video_detail(aweme_id, share_url=final_url)
                media_info = DouyinClient.parse_media_info(detail)
                title = media_info.get("title", "")
                item_type = media_info.get("type", "video")
                nickname = media_info.get("nickname", "未知作者")
                cover = media_info.get("cover", "")
            except Exception:
                pass
            type_name = "图文" if item_type == "image" else "视频"
            name_str = f"「{title}」" if title else ""
            return jsonify({
                "type": "single",
                "id": aweme_id,
                "title": title,
                "nickname": nickname,
                "cover": cover,
                "item_type": item_type,
                "resolved_url": final_url,
                "message": f"单个{type_name} {name_str}"
            })

        # Check User Profile
        user_match = re.search(r"(?:/user/|/share/user/)([A-Za-z0-9_\-]+)", final_url)
        if not user_match:
            user_match = re.search(r"sec_user_id=([A-Za-z0-9_\-]+)", final_url)

        if user_match:
            sec_uid = user_match.group(1)
            nickname = "未知用户"
            avatar = ""
            signature = ""
            unique_id = ""
            follower_count = 0
            total_favorited = 0
            aweme_count = 0
            try:
                user_res = client.get_user_detail(sec_uid)
                if user_res and user_res.get("user"):
                    u = user_res["user"]
                    nickname = u.get("nickname", "未知用户")
                    signature = u.get("signature", "")
                    unique_id = u.get("unique_id") or u.get("short_id") or ""
                    follower_count = u.get("follower_count") or u.get("mplatform_followers_count") or 0
                    total_favorited = u.get("total_favorited", 0)
                    aweme_count = u.get("aweme_count", 0)
                    avatar_thumb = u.get("avatar_thumb", {})
                    avatar_urls = avatar_thumb.get("url_list", []) if isinstance(avatar_thumb, dict) else []
                    avatar = avatar_urls[0] if avatar_urls else ""
            except Exception:
                pass
            has_replays = False
            try:
                sample_replays, _, _ = client.get_user_replays(sec_uid, count=18)
                has_replays = bool(sample_replays)
            except Exception:
                has_replays = False

            return jsonify({
                "type": "user",
                "id": sec_uid,
                "nickname": nickname,
                "signature": signature,
                "unique_id": unique_id,
                "follower_count": follower_count,
                "total_favorited": total_favorited,
                "aweme_count": aweme_count,
                "avatar": avatar,
                "has_replays": has_replays,
                "resolved_url": final_url,
                "message": f"博主 「{nickname}」 的主页"
            })

        return jsonify({"error": "无法识别此链接类型，请检查输入"}), 400

    except Exception as e:
        return jsonify({"error": f"链接检测失败: {str(e)}"}), 500


@douyin_bp.route("/download-user", methods=["POST"])
def download_user():
    """解析并批量下载博主的主页内容 (作品/喜欢/合集)"""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "请求格式错误"}), 400
    if data.get("types") == ["post"]:
        return _enqueue_profiles([{"sec_uid": data.get("sec_uid", ""), "nickname": data.get("nickname", "")}], data.get("rules"), data.get("mode"))
    if _task_state["status"] == "running":
        return jsonify({"error": "当前已有正在运行的批量下载任务，请等待完成"}), 400

    sec_uid = data.get("sec_uid", "").strip()
    types = data.get("types", []) # ["post", "like", "mix"]
    max_pages = int(data.get("max_pages", 10))

    if not sec_uid:
        return jsonify({"error": "参数错误，缺失博主 ID"}), 400
    if not types:
        return jsonify({"error": "请至少选择一项要下载的内容"}), 400

    ensure_douyin_dirs()

    global _task_cancel_event
    _task_cancel_event.clear()
    _set_task_state(status="running")

    # Asynchronously start background task
    thread = threading.Thread(
        target=_run_user_download_task,
        args=(sec_uid, types, max_pages, DOUYIN_DIR)
    )
    thread.daemon = True
    thread.start()

    return jsonify({
        "message": "已启动博主主页批量下载任务",
        "task_started": True
    })


@douyin_bp.route("/download-profile", methods=["POST"])
def download_profile():
    """Resolve a homepage and enqueue it without blocking other authors."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "请求格式错误"}), 400
    profile_url = str(data.get("url", "")).strip()
    if not profile_url:
        return jsonify({"error": "请输入有效的主页链接"}), 400
    try:
        client = DouyinClient()
        try:
            resolved = client.resolve_share_url(profile_url)
        finally:
            client.session.close()
        match = re.search(r"/user/([A-Za-z0-9_-]+)", resolved)
        if not match:
            return jsonify({"error": "未能识别博主主页"}), 400
        return _enqueue_profiles([{"sec_uid": match.group(1)}], data.get("rules"), data.get("mode"))
    except Exception:
        return jsonify({"error": "主页链接解析失败，请检查链接与网络"}), 400


@douyin_bp.route("/download-liked", methods=["POST"])
def download_liked():
    """批量下载抖音点赞视频"""
    if _task_state["status"] == "running":
        return jsonify({"error": "当前已有正在运行的批量下载任务，请等待完成"}), 400

    data = request.get_json() or {}
    sec_uid = data.get("sec_uid", "").strip()
    max_pages = int(data.get("max_pages", 10))

    ensure_douyin_dirs()

    # 启动异步后台批量下载任务
    _set_task_state(status="running")
    _task_cancel_event.clear()  # 清除取消标志
    thread = threading.Thread(
        target=_run_liked_download_task,
        args=(sec_uid, max_pages, DOUYIN_DIR),
        daemon=True
    )
    thread.start()

    return jsonify({
        "message": "已在后台启动点赞视频批量解析下载任务",
        "sec_uid": sec_uid
    })


@douyin_bp.route("/download-batch", methods=["POST"])
def download_batch():
    """批量下载选中的抖音视频"""
    if _task_state["status"] == "running":
        return jsonify({"error": "当前已有正在运行的批量下载任务，请等待完成"}), 400

    data = request.get_json() or {}
    items = data.get("items", [])
    source_name = data.get("source_name", "")

    if not items:
        return jsonify({"error": "没有选中任何视频"}), 400

    ensure_douyin_dirs()

    _set_task_state(status="running")
    _task_cancel_event.clear()
    thread = threading.Thread(
        target=_run_batch_items_download_task,
        args=(items, DOUYIN_DIR, source_name),
        daemon=True
    )
    thread.start()

    return jsonify({
        "message": "已在后台启动批量下载任务",
        "count": len(items)
    })


@douyin_bp.route("/cancel-download", methods=["POST"])
def cancel_download():
    """取消正在进行的批量下载任务"""
    if _task_state["status"] != "running":
        return jsonify({"error": "当前没有正在运行的下载任务"}), 400

    _task_cancel_event.set()  # 设置取消标志
    _add_log("⚠️ 收到取消请求，正在停止任务...")

    return jsonify({"message": "已发送取消信号，任务将在当前项完成后停止"})


@douyin_bp.route("/progress", methods=["GET"])
def get_progress():
    """获取当前批量下载的实时进度和日志"""
    with _task_lock:
        return jsonify(_task_state)


@douyin_bp.route("/history", methods=["GET"])
def get_history():
    with _history_lock:
        """获取抖音下载历史记录"""
        history = load_json(HISTORY_FILE, [])
        # 自动过滤并清理 0.00 MB 或无效的虚假批量记录
        valid_history = []
        cleaned = False
        for item in history:
            if item.get("type") == "批量" and (item.get("size") in ["0.00 MB", "0.00 B", "0 MB", "0 B", "未知"] or not item.get("path") or not Path(item.get("path", "")).exists()):
                cleaned = True
                continue
            valid_history.append(item)
        if cleaned:
            _save_douyin_history(valid_history)
        return jsonify(valid_history)


@douyin_bp.route("/download-locations", methods=["POST"])
def get_download_locations():
    from backend.douyin_locations import valid_post_id
    data = request.get_json(silent=True)
    ids = data.get("aweme_ids") if isinstance(data, dict) else None
    if not isinstance(ids, list) or len(ids) > 100 or not all(valid_post_id(value) for value in ids):
        return jsonify({"error": "作品 ID 列表格式错误"}), 400
    locations, _ = _download_locations(list(dict.fromkeys(ids)))
    return jsonify({"locations": locations})


@douyin_bp.route("/reveal-download", methods=["POST"])
def reveal_download():
    from backend.douyin_locations import safe_download_path, show_in_file_manager, valid_post_id
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or set(data) != {"aweme_id"} or not valid_post_id(data.get("aweme_id")):
        return jsonify({"error": "请选择已下载的作品"}), 400
    post_id = data["aweme_id"]
    locations, paths = _download_locations([post_id])
    path = paths.get(post_id)
    if path is None or not path.exists():
        return jsonify({"error": "本地文件不存在或已移动，请重新下载", "location": locations[post_id]}), 404
    # Recheck the resolved path immediately before invoking the file manager.
    if safe_download_path(str(path), DOUYIN_DIR) != path:
        return jsonify({"error": "下载位置不可用"}), 400
    try:
        show_in_file_manager(path)
        return jsonify({"message": "已打开图集文件夹" if path.is_dir() else "已在文件管理器中显示", "location": locations[post_id]})
    except (OSError, subprocess.SubprocessError) as exc:
        return jsonify({"error": "无法打开文件管理器，请确认本机桌面环境可用"}), 500


@douyin_bp.route("/history", methods=["DELETE"])
def clear_history():
    with _history_lock:
        """清除抖音下载历史记录及下载的文件"""
        import shutil
        _save_douyin_history([])
        # 清空下载文件夹中的所有文件和文件夹
        if DOUYIN_DIR.exists():
            for item in DOUYIN_DIR.iterdir():
                try:
                    if item.is_file():
                        item.unlink()
                    elif item.is_dir():
                        shutil.rmtree(item)
                except Exception as e:
                    _add_log(f"⚠️ 清理文件 {item.name} 失败: {e}")
        return jsonify({"message": "历史记录和已下载的文件已清空"})

@douyin_bp.route("/history/delete-item", methods=["POST"])
def delete_history_item():
    with _history_lock:
        """从下载历史中删除单条记录"""
        data = request.get_json() or {}
        idx = data.get("index")
        history = load_json(HISTORY_FILE, [])
        if isinstance(idx, int) and 0 <= idx < len(history):
            removed = history.pop(idx)
            _save_douyin_history(history)
            return jsonify({"message": "记录已删除", "item": removed})
        return jsonify({"error": "记录索引无效"}), 400

@douyin_bp.route("/open-folder", methods=["POST"])
def open_folder():
    """在系统文件管理器中打开抖音下载目录或定位指定文件"""
    import subprocess
    import sys

    data = request.get_json() or {}
    custom_path = data.get("path", "").strip()

    target_path = Path(custom_path) if custom_path else DOUYIN_DIR
    if not target_path.exists():
        if target_path.parent.exists():
            target_path = target_path.parent
        else:
            target_path = DOUYIN_DIR
    target_path.mkdir(parents=True, exist_ok=True)

    path_str = str(target_path)
    try:
        if sys.platform == "darwin":
            if target_path.is_file():
                subprocess.run(["open", "-R", path_str])
            else:
                subprocess.run(["open", path_str])
        elif sys.platform == "win32":
            if target_path.is_file():
                subprocess.run(["explorer", f"/select,{path_str}"])
            else:
                subprocess.run(["explorer", path_str])
        else:
            subprocess.run(["xdg-open", path_str if target_path.is_dir() else str(target_path.parent)])
        return jsonify({"message": "已打开对应目录"})
    except Exception as e:
        return jsonify({"error": f"打开文件夹失败: {str(e)}"}), 500


@douyin_bp.route("/open-file", methods=["POST"])
def open_file():
    """在系统默认程序中打开特定的文件或文件夹"""
    import subprocess
    import sys

    data = request.get_json() or {}
    path_str = data.get("path", "")
    if not path_str:
        return jsonify({"error": "路径不能为空"}), 400

    try:
        path = Path(path_str)
        if not path.exists():
            return jsonify({"error": "文件或文件夹不存在"}), 404

        if sys.platform == "darwin":
            subprocess.run(["open", str(path)])
        elif sys.platform == "win32":
            subprocess.run(["explorer", str(path)])
        else:
            subprocess.run(["xdg-open", str(path)])
        return jsonify({"message": "已打开"})
    except Exception as e:
        return jsonify({"error": f"打开失败: {str(e)}"}), 500


@douyin_bp.route("/search", methods=["GET"])
def api_search():
    keyword = request.args.get("keyword", "")
    offset = int(request.args.get("offset", 0))
    if not keyword:
        return jsonify({"error": "关键字不能为空"}), 400
    try:
        api = DouyinClient()
        
        # 1. 自动检测是否为 raw sec_uid 或分享/主页链接
        sec_uid = None
        is_direct = False
        kw_strip = keyword.strip()
        
        if kw_strip.startswith("MS4wLjAB") and len(kw_strip) > 40:
            sec_uid = kw_strip
            is_direct = True
        elif kw_strip.startswith("http://") or kw_strip.startswith("https://") or "douyin.com" in kw_strip:
            try:
                final_url = api.resolve_share_url(kw_strip)
                user_match = re.search(r"user/([A-Za-z0-9_\-]+)", final_url)
                if not user_match:
                    user_match = re.search(r"sec_user_id=([A-Za-z0-9_\-]+)", final_url)
                if user_match:
                    sec_uid = user_match.group(1)
                    is_direct = True
            except Exception as e:
                _add_log(f"⚠️ 解析搜索链接失败: {e}")

        if is_direct and sec_uid:
            try:
                detail = api.get_user_detail(sec_uid)
                if detail and detail.get("user"):
                    return jsonify({
                        "status_code": 0,
                        "user_list": [{
                            "user_info": detail["user"]
                        }],
                        "has_more": 0
                    })
            except Exception as e:
                return jsonify({"error": f"直接获取博主详情失败: {str(e)}"}), 500

        # 2. 模糊搜索并处理验证拦截 fallback
        res = api.search_user(keyword, offset)
        if isinstance(res, dict) and res.get("search_nil_info", {}).get("search_nil_type") == "verify_check":
            return jsonify({
                "error": "由于抖音安全验证拦截，无法进行模糊搜索。请直接复制该博主的「主页链接」或「sec_uid」在此搜索，我们将自动解析并跳转！"
            }), 400

        # 3. 补全搜索结果中的博主作品数、粉丝数等数据 (抖音搜索接口默认不返回 aweme_count)
        user_list = res.get("user_list") if isinstance(res, dict) else []
        if isinstance(user_list, list) and user_list:
            from concurrent.futures import ThreadPoolExecutor

            def _enrich_user(item):
                if not isinstance(item, dict):
                    return
                user_info = item.get("user_info") if isinstance(item.get("user_info"), dict) else item
                sec_uid = user_info.get("sec_uid")
                # 如果 aweme_count 为 0 或未提供，通过详情接口补全
                if sec_uid and not user_info.get("aweme_count"):
                    try:
                        u_res = api.get_user_detail(sec_uid)
                        if u_res and isinstance(u_res.get("user"), dict):
                            real_user = u_res["user"]
                            if "aweme_count" in real_user:
                                user_info["aweme_count"] = real_user["aweme_count"]
                            if "follower_count" in real_user and not user_info.get("follower_count"):
                                user_info["follower_count"] = real_user["follower_count"]
                            if "total_favorited" in real_user and not user_info.get("total_favorited"):
                                user_info["total_favorited"] = real_user["total_favorited"]
                            if "following_count" in real_user and not user_info.get("following_count"):
                                user_info["following_count"] = real_user["following_count"]
                    except Exception:
                        pass

            with ThreadPoolExecutor(max_workers=min(len(user_list), 6)) as executor:
                list(executor.map(_enrich_user, user_list))

        return jsonify(res)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@douyin_bp.route("/user-detail", methods=["GET"])
def api_user_detail():
    sec_uid = request.args.get("sec_uid", "")
    if not sec_uid:
        return jsonify({"error": "sec_uid不能为空"}), 400
    try:
        api = DouyinClient()
        res = api.get_user_detail(sec_uid)
        if isinstance(res, dict) and "user" in res:
            self_sec_uid = api.get_self_sec_uid()
            res["user"]["is_self"] = (sec_uid == self_sec_uid)
        return jsonify(res)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@douyin_bp.route("/feed", methods=["GET"])
def api_feed():
    count = int(request.args.get("count", 10))
    cursor = int(request.args.get("cursor", 0))
    try:
        api = DouyinClient()
        res = api.get_recommended_feed(count, cursor)
        if isinstance(res, dict):
            if res.get("aweme_list") is None:
                res["aweme_list"] = []
            if res.get("has_more") is not None:
                res["has_more"] = res["has_more"] if isinstance(res["has_more"], bool) else int(res["has_more"]) == 1
            else:
                res["has_more"] = False
            if res.get("max_cursor") is None:
                res["max_cursor"] = res.get("cursor") or 0
        return jsonify(res)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@douyin_bp.route("/liked", methods=["GET"])
def api_liked():
    sec_uid = request.args.get("sec_uid", "").strip()
    max_cursor = int(request.args.get("max_cursor", 0))
    count = int(request.args.get("count", 18))
    try:
        api = DouyinClient()
        res = api.get_liked_videos(sec_uid, max_cursor, count)
        if isinstance(res, dict):
            if res.get("aweme_list") is None:
                res["aweme_list"] = []
            if res.get("has_more") is not None:
                res["has_more"] = res["has_more"] if isinstance(res["has_more"], bool) else int(res["has_more"]) == 1
            else:
                res["has_more"] = False
            if res.get("max_cursor") is None:
                res["max_cursor"] = res.get("cursor") or 0
        return jsonify(res)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@douyin_bp.route("/user-videos", methods=["GET"])
def api_user_videos():
    sec_uid = request.args.get("sec_uid", "")
    max_cursor = int(request.args.get("max_cursor", 0))
    count = int(request.args.get("count", 18))
    if not sec_uid:
        return jsonify({"error": "sec_uid不能为空"}), 400
    try:
        api = DouyinClient()
        aweme_list, next_cursor, has_more = api.get_user_videos(sec_uid, max_cursor, count)
        return jsonify({
            "aweme_list": aweme_list,
            "max_cursor": next_cursor,
            "has_more": has_more
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@douyin_bp.route("/user-stories", methods=["GET"])
def api_user_stories():
    sec_uid = request.args.get("sec_uid", "")
    max_cursor = int(request.args.get("max_cursor", 0))
    count = int(request.args.get("count", 18))
    if not sec_uid:
        return jsonify({"error": "sec_uid不能为空"}), 400
    try:
        api = DouyinClient()
        aweme_list, next_cursor, has_more = api.get_user_stories(sec_uid, max_cursor, count)
        return jsonify({
            "aweme_list": aweme_list,
            "max_cursor": next_cursor,
            "has_more": has_more
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500



@douyin_bp.route("/user-mixes", methods=["GET"])
def api_user_mixes():
    sec_uid = request.args.get("sec_uid", "")
    cursor = int(request.args.get("cursor", 0))
    count = int(request.args.get("count", 20))
    if not sec_uid:
        return jsonify({"error": "sec_uid不能为空"}), 400
    try:
        api = DouyinClient()
        mix_infos, next_cursor, has_more = api.get_user_mixes(sec_uid, cursor, count)
        return jsonify({
            "mix_infos": mix_infos,
            "max_cursor": next_cursor,
            "has_more": has_more
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@douyin_bp.route("/collected", methods=["GET"])
def api_collected():
    cursor = int(request.args.get("cursor", 0))
    count = int(request.args.get("count", 18))
    try:
        api = DouyinClient()
        res = api.get_collected_videos(cursor, count)
        if isinstance(res, dict):
            # 兼容前端的 max_cursor 字段
            next_cursor = res.get("cursor") if res.get("cursor") is not None else res.get("max_cursor", 0)
            res["max_cursor"] = next_cursor
            if res.get("has_more") is not None:
                res["has_more"] = res["has_more"] if isinstance(res["has_more"], bool) else int(res["has_more"]) == 1
            else:
                res["has_more"] = False
        return jsonify(res)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@douyin_bp.route("/collects/list", methods=["GET"])
def api_collects_list():
    cursor = int(request.args.get("cursor", 0))
    count = int(request.args.get("count", 20))
    try:
        api = DouyinClient()
        res = api.get_collect_folders(cursor, count)
        if isinstance(res, dict):
            next_cursor = res.get("cursor") if res.get("cursor") is not None else res.get("max_cursor", 0)
            res["max_cursor"] = next_cursor
            if res.get("has_more") is not None:
                res["has_more"] = res["has_more"] if isinstance(res["has_more"], bool) else int(res["has_more"]) == 1
            else:
                res["has_more"] = False
        return jsonify(res)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@douyin_bp.route("/collects/video/list", methods=["GET"])
def api_collects_video_list():
    collect_id = request.args.get("collect_id", "")
    cursor = int(request.args.get("cursor", 0))
    count = int(request.args.get("count", 18))
    if not collect_id:
        return jsonify({"error": "collect_id 不能为空"}), 400
    try:
        api = DouyinClient()
        res = api.get_collect_folder_videos(collect_id, cursor, count)
        if isinstance(res, dict):
            next_cursor = res.get("cursor") if res.get("cursor") is not None else res.get("max_cursor", 0)
            res["max_cursor"] = next_cursor
            if res.get("has_more") is not None:
                res["has_more"] = res["has_more"] if isinstance(res["has_more"], bool) else int(res["has_more"]) == 1
            else:
                res["has_more"] = False
        return jsonify(res)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@douyin_bp.route("/collects/mixes", methods=["GET"])
def api_collects_mixes():
    cursor = int(request.args.get("cursor", 0))
    count = int(request.args.get("count", 18))
    try:
        api = DouyinClient()
        res = api.get_collected_mixes(cursor, count)
        if isinstance(res, dict):
            next_cursor = res.get("cursor") if res.get("cursor") is not None else res.get("max_cursor", 0)
            res["max_cursor"] = next_cursor
            if res.get("has_more") is not None:
                res["has_more"] = res["has_more"] if isinstance(res["has_more"], bool) else int(res["has_more"]) == 1
            else:
                res["has_more"] = False
        return jsonify(res)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@douyin_bp.route("/open-parent", methods=["POST"])
def open_parent():
    """打开文件或文件夹所在的父目录并选中当前文件"""
    import subprocess
    import sys

    data = request.get_json() or {}
    path_str = data.get("path", "")
    if not path_str:
        return jsonify({"error": "路径不能为空"}), 400

    try:
        path = Path(path_str)
        if not path.exists():
            return jsonify({"error": "文件或文件夹不存在"}), 404
            
        if path.is_file():
            if sys.platform == "darwin":
                subprocess.run(["open", "-R", str(path)])
            elif sys.platform == "win32":
                subprocess.run(f'explorer /select,"{path.resolve()}"', shell=True)
            else:
                subprocess.run(["xdg-open", str(path.parent)])
        else:
            if sys.platform == "darwin":
                subprocess.run(["open", str(path)])
            elif sys.platform == "win32":
                subprocess.run(f'explorer "{path.resolve()}"', shell=True)
            else:
                subprocess.run(["xdg-open", str(path)])
        return jsonify({"message": "已打开"})
    except Exception as e:
        return jsonify({"error": f"打开失败: {str(e)}"}), 500


@douyin_bp.route("/comments", methods=["GET"])
def api_comments():
    """获取视频评论列表（单页）"""
    aweme_id = request.args.get("aweme_id", "").strip()
    if not aweme_id:
        return jsonify({"error": "aweme_id 不能为空"}), 400
    cursor = int(request.args.get("cursor", 0))
    count = int(request.args.get("count", 20))
    include_replies = request.args.get("include_replies", "false").lower() in ("true", "1")

    try:
        client = DouyinClient()
        data = client.get_aweme_comments(aweme_id, cursor=cursor, count=count, include_replies=include_replies)
        return jsonify(data)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@douyin_bp.route("/comments/download", methods=["POST"])
def api_download_comments():
    """下载并导出作品的全部评论为 JSON 文件（与视频保存在同一作者目录下）"""
    data = request.get_json() or {}
    aweme_id = str(data.get("aweme_id", "")).strip()
    if not aweme_id:
        return jsonify({"error": "aweme_id 不能为空"}), 400

    title = data.get("title", f"aweme_{aweme_id}")
    nickname = str(data.get("nickname", "")).strip()
    source_name = str(data.get("source_name", "")).strip()
    max_comments = int(data.get("max_comments", 0))
    include_replies = bool(data.get("include_replies", False))
    save_dir_str = data.get("save_dir", "").strip()

    try:
        client = DouyinClient()
        if not nickname and not source_name:
            try:
                detail = client.get_aweme_detail(aweme_id)
                if detail and detail.get("author"):
                    nickname = detail["author"].get("nickname", "")
            except Exception:
                pass

        comments = client.get_all_comments(aweme_id, max_comments=max_comments, include_replies=include_replies)

        # 确定保存目录：与视频保存在同一作者目录下
        if save_dir_str:
            target_dir = Path(save_dir_str)
        elif source_name:
            target_dir = DOUYIN_DIR / clean_filename(source_name)
        elif nickname:
            target_dir = DOUYIN_DIR / clean_filename(nickname)
        else:
            # 尝试在已有下载目录中寻找此 aweme_id 的视频文件所在目录
            found_dir = None
            if DOUYIN_DIR.exists():
                for sub in DOUYIN_DIR.iterdir():
                    if sub.is_dir() and sub.name != "comments":
                        for f in sub.iterdir():
                            if aweme_id in f.name:
                                found_dir = sub
                                break
                    if found_dir:
                        break
            target_dir = found_dir if found_dir else (DOUYIN_DIR / clean_filename(title))

        target_dir.mkdir(parents=True, exist_ok=True)

        clean_stem = clean_filename(title)
        title_with_id = f"{aweme_id}_{clean_stem}"
        file_path = target_dir / f"{title_with_id}_comments.json"

        output_payload = {
            "aweme_id": aweme_id,
            "title": title,
            "count": len(comments),
            "include_replies": include_replies,
            "collected_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "comments": comments,
        }

        with open(file_path, "w", encoding="utf-8") as f:
            json.dump(output_payload, f, ensure_ascii=False, indent=2)

        _add_log(f"✅ 评论抓取完成！共抓取 {len(comments)} 条评论，已保存至: {file_path.name}")
        record_source = source_name or nickname or (target_dir.name if target_dir != DOUYIN_DIR else "单条解析")
        add_history_item(f"{title} (评论)", "评论", file_path, file_path.stat().st_size, source=record_source)

        return jsonify({
            "message": "评论导出成功",
            "file_path": str(file_path),
            "count": len(comments),
        })
    except Exception as e:
        return jsonify({"error": f"导出评论失败: {str(e)}"}), 500

