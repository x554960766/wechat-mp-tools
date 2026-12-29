# -*- coding: utf-8 -*-
"""
微信视频号视频在线解析与下载模块
"""

import csv
import hashlib
import io
import json
import os
import plistlib
import re
import secrets
import shutil
import socket
import stat
import sys
import time
import random
import threading
import subprocess
import urllib.parse
import zipfile
from email.utils import formatdate
from xml.sax.saxutils import escape as xml_escape
import requests
import struct
import urllib3
from pathlib import Path
from flask import Blueprint, Response, jsonify, request

from backend.media_output import (
    write_caption,
    allocate_media_path,
    named_media_stem,
    media_item_lock,
    media_folders_enabled,
    finish_media,
    known_media_paths,
    publication_datetime,
    clean_component,
    caption_keywords,
)
from backend.config import DATA_DIR, OUTPUT_DIR, get_settings, load_json, save_json, save_settings
from backend.runtime import launch_chromium

channels_bp = Blueprint("channels", __name__, url_prefix="/api/channels")
CHANNELS_HISTORY_FILE = DATA_DIR / "channels_history.json"
CHANNELS_FAVORITES_FILE = DATA_DIR / "channels_favorites.json"
CHANNELS_FEEDS_FILE = DATA_DIR / "channels_parsed_feeds.json"
CHANNELS_BROWSE_FILE = DATA_DIR / "channels_browse_history.json"
CHANNELS_COLLECTIONS_FILE = DATA_DIR / "channels_collections.json"
CHANNELS_HEARTBEAT_FILE = DATA_DIR / "channels_heartbeat.json"
CHANNELS_QUEUE_FILE = DATA_DIR / "channels_queue.json"
FEEDS_LOCK = threading.RLock()
_HISTORY_LOCK = threading.RLock()
_BROWSE_LOCK = threading.RLock()
_COLLECTIONS_LOCK = threading.RLock()
_HEARTBEAT_LOCK = threading.RLock()


class ISAAC64:
    def __init__(self, key_uint64: int):
        self.rand_cnt = 255
        self.aa = 0
        self.bb = 0
        self.cc = 0
        self.seed = [0] * 256
        self.mm = [0] * 256
        self.seed[0] = key_uint64
        self.rand64_init()

    def mix(self, a, b, c, d, e, f, g, h):
        mask = 0xFFFFFFFFFFFFFFFF
        a = (a - e) & mask
        f = (f ^ (h >> 9)) & mask
        h = (h + a) & mask
        b = (b - f) & mask
        g = (g ^ ((a << 9) & mask)) & mask
        a = (a + b) & mask
        c = (c - g) & mask
        h = (h ^ (b >> 23)) & mask
        b = (b + c) & mask
        d = (d - h) & mask
        a = (a ^ ((c << 15) & mask)) & mask
        c = (c + d) & mask
        e = (e - a) & mask
        b = (b ^ (d >> 14)) & mask
        d = (d + e) & mask
        f = (f - b) & mask
        c = (c ^ ((e << 20) & mask)) & mask
        e = (e + f) & mask
        g = (g - c) & mask
        d = (d ^ (f >> 17)) & mask
        f = (f + g) & mask
        h = (h - d) & mask
        e = (e ^ ((g << 14) & mask)) & mask
        g = (g + h) & mask
        return a, b, c, d, e, f, g, h

    def rand64_init(self):
        golden = 0x9e3779b97f4a7c13
        a = b = c = d = e = f = g = h = golden
        for _ in range(4):
            a, b, c, d, e, f, g, h = self.mix(a, b, c, d, e, f, g, h)
        for i in range(0, 256, 8):
            a = (a + self.seed[i]) & 0xFFFFFFFFFFFFFFFF
            b = (b + self.seed[i+1]) & 0xFFFFFFFFFFFFFFFF
            c = (c + self.seed[i+2]) & 0xFFFFFFFFFFFFFFFF
            d = (d + self.seed[i+3]) & 0xFFFFFFFFFFFFFFFF
            e = (e + self.seed[i+4]) & 0xFFFFFFFFFFFFFFFF
            f = (f + self.seed[i+5]) & 0xFFFFFFFFFFFFFFFF
            g = (g + self.seed[i+6]) & 0xFFFFFFFFFFFFFFFF
            h = (h + self.seed[i+7]) & 0xFFFFFFFFFFFFFFFF
            a, b, c, d, e, f, g, h = self.mix(a, b, c, d, e, f, g, h)
            self.mm[i] = a; self.mm[i+1] = b; self.mm[i+2] = c; self.mm[i+3] = d
            self.mm[i+4] = e; self.mm[i+5] = f; self.mm[i+6] = g; self.mm[i+7] = h
        for i in range(0, 256, 8):
            a = (a + self.mm[i]) & 0xFFFFFFFFFFFFFFFF
            b = (b + self.mm[i+1]) & 0xFFFFFFFFFFFFFFFF
            c = (c + self.mm[i+2]) & 0xFFFFFFFFFFFFFFFF
            d = (d + self.mm[i+3]) & 0xFFFFFFFFFFFFFFFF
            e = (e + self.mm[i+4]) & 0xFFFFFFFFFFFFFFFF
            f = (f + self.mm[i+5]) & 0xFFFFFFFFFFFFFFFF
            g = (g + self.mm[i+6]) & 0xFFFFFFFFFFFFFFFF
            h = (h + self.mm[i+7]) & 0xFFFFFFFFFFFFFFFF
            a, b, c, d, e, f, g, h = self.mix(a, b, c, d, e, f, g, h)
            self.mm[i] = a; self.mm[i+1] = b; self.mm[i+2] = c; self.mm[i+3] = d
            self.mm[i+4] = e; self.mm[i+5] = f; self.mm[i+6] = g; self.mm[i+7] = h
        self.isaac64()

    def isaac64(self):
        self.cc = (self.cc + 1) & 0xFFFFFFFFFFFFFFFF
        self.bb = (self.bb + self.cc) & 0xFFFFFFFFFFFFFFFF
        for i in range(256):
            rem = i % 4
            if rem == 0:
                self.aa = (~(self.aa ^ (self.aa << 21))) & 0xFFFFFFFFFFFFFFFF
            elif rem == 1:
                self.aa = (self.aa ^ (self.aa >> 5)) & 0xFFFFFFFFFFFFFFFF
            elif rem == 2:
                self.aa = (self.aa ^ (self.aa << 12)) & 0xFFFFFFFFFFFFFFFF
            elif rem == 3:
                self.aa = (self.aa ^ (self.aa >> 33)) & 0xFFFFFFFFFFFFFFFF
            self.aa = (self.aa + self.mm[(i + 128) % 256]) & 0xFFFFFFFFFFFFFFFF
            x = self.mm[i]
            y = (self.mm[(x >> 3) % 256] + self.aa + self.bb) & 0xFFFFFFFFFFFFFFFF
            self.mm[i] = y
            self.bb = (self.mm[(y >> 11) % 256] + x) & 0xFFFFFFFFFFFFFFFF
            self.seed[i] = self.bb

    def isaac_random(self) -> int:
        result = self.seed[self.rand_cnt]
        if self.rand_cnt == 0:
            self.isaac64()
            self.rand_cnt = 255
        else:
            self.rand_cnt -= 1
        return result


def decrypt_channels_data(data: bytearray, key: int, enc_len: int = 131072):
    if len(data) == 0:
        return
    actual_enc_len = min(len(data), enc_len)
    aa_inst = ISAAC64(key)
    for i in range(0, actual_enc_len, 8):
        rand_num = aa_inst.isaac_random()
        temp_bytes = struct.pack(">Q", rand_num)
        for j in range(8):
            idx = i + j
            if idx >= actual_enc_len:
                return
            data[idx] ^= temp_bytes[j]



def add_channels_history_item(
    title: str,
    item_type: str,
    file_path: str,
    size_bytes: int,
    *,
    work_id: str = "",
    author: str = "",
    cover_url: str = "",
    duration: int = 0,
    resolution: str = "",
    status: str = "success",
):
    """保存下载记录到视频号历史记录文件"""
    from backend.config import load_json, save_json
    entry = {
        "title": title,
        "type": item_type,
        "path": str(file_path),
        "size": f"{size_bytes / (1024 * 1024):.2f} MB" if size_bytes else "未知",
        "size_bytes": int(size_bytes or 0),
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "status": status or "success",
    }
    if work_id:
        entry["work_id"] = str(work_id)
    if author:
        entry["author"] = str(author)
    if cover_url:
        entry["cover_url"] = str(cover_url)
    if duration:
        try:
            entry["duration"] = int(duration)
        except Exception:
            pass
    if resolution:
        entry["resolution"] = str(resolution)
    with _HISTORY_LOCK:
        history = load_json(CHANNELS_HISTORY_FILE, [])
        history.insert(0, entry)
        save_json(CHANNELS_HISTORY_FILE, history[:2000])


def render_channels_stem(
    author: str,
    createtime: str,
    description: str,
    *,
    work_id: str = "",
    resolution: str = "",
    duration: int = 0,
    template: str = "",
) -> str:
    """根据用户配置的命名模板渲染文件名 stem；模板为空时返回空串以走默认命名。"""
    tmpl = str(template or "").strip()
    if not tmpl:
        return ""
    dt = publication_datetime(createtime)
    date_str = dt.strftime("%Y%m%d") if dt else "日期未知"
    datetime_str = dt.strftime("%Y%m%d_%H%M%S") if dt else "时间未知"
    author_str = clean_component(author or "未知博主", limit=48, fallback="未知博主")
    title_str = caption_keywords(description or "")
    vid_raw = re.sub(r"[^A-Za-z0-9_-]", "", str(work_id or ""))
    vid_str = vid_raw[-12:] if vid_raw else ""
    res_str = re.sub(r"[^0-9xX]", "", str(resolution or ""))
    dur_val = 0
    try:
        dur_val = int(duration or 0)
    except Exception:
        dur_val = 0
    if dur_val >= 1000 and dur_val > 36000:
        dur_val = dur_val // 1000
    if dur_val >= 60:
        dur_str = f"{dur_val // 60}m{dur_val % 60:02d}s"
    elif dur_val > 0:
        dur_str = f"{dur_val}s"
    else:
        dur_str = ""

    mapping = {
        "date": date_str,
        "datetime": datetime_str,
        "author": author_str,
        "title": title_str,
        "video_id": vid_str,
        "resolution": res_str,
        "duration": dur_str,
    }

    def _sub(m):
        return mapping.get(m.group(1), "")

    rendered = re.sub(r"\{(date|datetime|author|title|video_id|resolution|duration)\}", _sub, tmpl)
    rendered = re.sub(r"[_\-\s]{2,}", "_", rendered).strip(" _-.")
    cleaned = clean_component(rendered, limit=120, fallback="") if rendered else ""
    if not cleaned:
        return named_media_stem(author, createtime, description)
    return cleaned


def sanitize_filename(desc: str, createtime: str, suffix: str = ".mp4", author: str = "未知博主") -> str:
    """清理并生成统一格式的合法文件名"""
    if not suffix:
        suffix = ".mp4"
    elif not suffix.startswith("."):
        suffix = "." + suffix
    return named_media_stem(author, createtime, desc) + suffix


def _media_identity(video_url, work_id="", files=None):
    if work_id:
        return str(work_id)
    # Tokens can be missing; hash the full URL rather than merging different
    # videos whose CDN URLs share /stodownload and differ only by query.
    import hashlib
    raw = str(video_url or "").strip()
    if not raw and isinstance(files, list):
        raw = "|".join(str(u).strip() for u in files if isinstance(u, str) and u.strip())
    return hashlib.sha256(raw.encode()).hexdigest()


def _unique_filepath(directory: Path, filename: str) -> Path:
    """若目标文件已存在，自动追加 _1/_2 序号避免覆盖。"""
    filepath = directory / filename
    if not filepath.exists():
        return filepath
    base_name = filepath.stem
    ext = filepath.suffix
    counter = 1
    while filepath.exists():
        filepath = directory / f"{base_name}_{counter}{ext}"
        counter += 1
    return filepath


class _IPv4ConnMixin:
    """强制通过 AF_INET 建立 TCP 连接，同时保留原 hostname 用于 TLS SNI 与证书校验。"""

    def _new_conn(self) -> socket.socket:
        try:
            ipv4_infos = socket.getaddrinfo(
                self._dns_host, self.port, socket.AF_INET, socket.SOCK_STREAM
            )
        except socket.gaierror as e:
            raise urllib3.exceptions.NameResolutionError(self.host, self, e) from e

        err = None
        for af, socktype, proto, _, sa in ipv4_infos:
            sock = None
            try:
                sock = socket.socket(af, socktype, proto)
                if self.socket_options:
                    for opt in self.socket_options:
                        sock.setsockopt(*opt)
                if self.timeout is not None and self.timeout is not urllib3.util.connection._DEFAULT_TIMEOUT:
                    sock.settimeout(self.timeout)
                if self.source_address:
                    sock.bind(self.source_address)
                sock.connect(sa)
                return sock
            except socket.timeout as e:
                if sock is not None:
                    sock.close()
                raise urllib3.exceptions.ConnectTimeoutError(
                    self, f"Connection to {self.host} timed out. (connect timeout={self.timeout})"
                ) from e
            except OSError as e:
                err = e
                if sock is not None:
                    sock.close()
        raise urllib3.exceptions.NewConnectionError(
            self, f"Failed to establish IPv4 connection to {self.host}: {err}"
        )


class _IPv4HTTPConnection(_IPv4ConnMixin, urllib3.connection.HTTPConnection):
    pass


class _IPv4HTTPSConnection(_IPv4ConnMixin, urllib3.connection.HTTPSConnection):
    pass


class _IPv4HTTPConnectionPool(urllib3.HTTPConnectionPool):
    ConnectionCls = _IPv4HTTPConnection


class _IPv4HTTPSConnectionPool(urllib3.HTTPSConnectionPool):
    ConnectionCls = _IPv4HTTPSConnection


class _IPv4HTTPAdapter(requests.adapters.HTTPAdapter):
    """仅限当前 Session 的 IPv4 适配器，无全局 socket monkeypatch 副作用。"""

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)
        self.poolmanager.pool_classes_by_scheme = {
            "http": _IPv4HTTPConnectionPool,
            "https": _IPv4HTTPSConnectionPool,
        }


def _close_session(sess):
    if sess is not None and hasattr(sess, "close"):
        sess.close()


def open_cdn_response(url: str, headers=None, stream: bool = True, timeout: int = 60, extra_headers=None):
    """直连 CDN 发起 GET 请求；遇 IPv6 TLS 证书/握手异常时自动回退 IPv4 重试。"""
    req_headers = dict(headers) if headers else {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept-Encoding": "identity",
        "Connection": "keep-alive",
    }
    if isinstance(extra_headers, dict):
        req_headers.update(extra_headers)

    def _do_get(ipv4_only: bool):
        sess = requests.Session()
        sess.trust_env = False
        if ipv4_only and hasattr(sess, "mount"):
            adapter = _IPv4HTTPAdapter()
            sess.mount("https://", adapter)
            sess.mount("http://", adapter)
        try:
            resp = sess.get(
                url,
                headers=req_headers,
                proxies={"http": None, "https": None},
                stream=stream,
                timeout=timeout,
            )
            resp.raise_for_status()
            return sess, resp
        except Exception:
            _close_session(sess)
            raise

    try:
        return _do_get(ipv4_only=False)
    except requests.exceptions.SSLError as ssl_err:
        print(f"[Channels CDN] SSL error on default stack ({ssl_err}), retrying via IPv4...", flush=True)
        return _do_get(ipv4_only=True)


def generate_rid() -> str:
    """生成微信视频号 API 所需的 _rid 参数"""
    timestamp_hex = hex(int(time.time()))[2:]
    random_hex = "".join(random.choices("0123456789abcdef", k=8))
    return f"{timestamp_hex}-{random_hex}"


def local_parse_with_yuanbao(share_url: str, cookie: str) -> dict:
    """100% 软件内部本地解析（调用腾讯元宝 + 微信视频号协议接口）"""
    # ---- 步骤 1: 调用腾讯元宝解析分享链接以获取 exportId 和 generalToken ----
    parse_url = "https://yuanbao.tencent.com/api/weixin/get_parse_result"
    parse_headers = {
        "accept": "application/json, text/plain, */*",
        "accept-language": "zh-CN,zh;q=0.9,en;q=0.8",
        "content-type": "application/json",
        "origin": "https://yuanbao.tencent.com",
        "referer": "https://yuanbao.tencent.com/chat",
        "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "cookie": cookie,
        "x-source": "web"
    }
    payload1 = {
        "type": "video_channel_url",
        "url": share_url,
        "scene": 1
    }
    
    r1 = requests.post(parse_url, json=payload1, headers=parse_headers, timeout=15)
    if r1.status_code != 200:
        raise RuntimeError(f"腾讯元宝接口返回异常 (HTTP {r1.status_code})")
        
    res1 = r1.json()
    
    # ── 写入深度诊断日志 ──
    import json
    from backend.config import DATA_DIR
    log_file = DATA_DIR / "parse_debug.log"
    try:
        with open(log_file, "a", encoding="utf-8") as f_log:
            f_log.write(f"\n=== [{time.strftime('%Y-%m-%d %H:%M:%S')}] 元宝 API 请求与响应 ===\n")
            f_log.write(f"请求 URL: {share_url}\n")
            f_log.write(f"元宝响应 JSON: {json.dumps(res1, ensure_ascii=False)}\n")
    except Exception:
        pass
        
    data = res1.get("data")
    if res1.get("code") != 0 or not data or not data.get("playable_url"):
        err_msg = res1.get("msg") or res1.get("error") or "元宝登录 Cookie 可能已失效，请重新登录获取"
        raise RuntimeError(f"腾讯元宝接口返回异常: {err_msg}")
        
    playable_url = data.get("playable_url")
    
    # 从元宝返回的直链参数中提取 eid 和 token
    parsed_query = urllib.parse.parse_qs(urllib.parse.urlparse(playable_url).query)
    general_token = parsed_query.get("token", [""])[0]
    export_id = parsed_query.get("eid", [""])[0]
    
    if not general_token or not export_id:
        raise RuntimeError("未能从元宝响应中获取有效的 Token 或 ExportId")

    # ---- 步骤 2: 使用提取出的凭证直接向微信视频号预览服务器获取视频详细数据 ----
    feed_info_url = "https://channels.weixin.qq.com/finder-preview/api/feed/get_feed_info"
    rid = generate_rid()
    api_url = f"{feed_info_url}?_rid={rid}&_pageUrl=https:%2F%2Fchannels.weixin.qq.com%2Ffinder-preview%2Fpages%2Ffeed"
    
    referer = (
        f"https://channels.weixin.qq.com/finder-preview/pages/feed"
        f"?entry_card_type=48&comment_scene=39&appid=0"
        f"&token={urllib.parse.quote(general_token)}"
        f"&entry_scene=0&eid={urllib.parse.quote(export_id)}"
    )
    
    feed_headers = {
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Content-Type": "application/json",
        "Origin": "https://channels.weixin.qq.com",
        "Referer": referer,
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }
    
    payload2 = {
        "baseReq": {"generalToken": general_token},
        "exportId": export_id
    }
    
    r2 = requests.post(api_url, json=payload2, headers=feed_headers, timeout=15)
    if r2.status_code not in (200, 201):
        raise RuntimeError(f"微信视频号接口请求异常 (HTTP {r2.status_code})")

    res2 = r2.json()
    if isinstance(res2, dict) and res2.get("errCode", 0) != 0:
        raw_err = str(res2.get("errMsg") or (res2.get("data") or {}).get("errMsg") or "")
        clean_err = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw_err)).strip()
        raise RuntimeError(clean_err or f"视频号接口返回错误 (errCode={res2.get('errCode')})")
    return res2


# ── 自动获取元宝 Cookie (Playwright 联动) ─────────────────────────
import threading

_cookie_task = {
    "status": "idle",
    "cookie": None,
    "error": None
}
_cookie_lock = threading.Lock()
_cookie_thread = None
_cookie_task_started_at = 0.0


def _do_cookie_acquisition():
    global _cookie_task
    from playwright.sync_api import sync_playwright
    import time
    from backend.config import save_settings
    
    with _cookie_lock:
        _cookie_task = {
            "status": "running",
            "cookie": None,
            "error": None
        }
        
    try:
        print("[元宝扫码] 正在启动 Playwright Chromium 浏览器...", flush=True)
        with sync_playwright() as p:
            browser = launch_chromium(p.chromium, headless=False)
            print("[元宝扫码] 浏览器启动成功，正在打开腾讯元宝页面...", flush=True)
            try:
                context = browser.new_context(
                    user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
                )
                page = context.new_page()
                try:
                    page.goto("https://yuanbao.tencent.com/", wait_until="domcontentloaded", timeout=30000)
                except Exception as ep:
                    print(f"[元宝扫码] 页面加载提示: {ep}", flush=True)
                
                cookie_captured = None
                start_time = time.time()
                
                # 最大等待 5 分钟 (300秒)
                while time.time() - start_time < 300:
                    if page.is_closed():
                        break
                        
                    cookies = context.cookies()
                    # 检查元宝核心登录凭证 Cookie 'hy_token'
                    has_token = any(c['name'] == 'hy_token' for c in cookies)
                    
                    if has_token:
                        cookie_str = "; ".join([f"{c['name']}={c['value']}" for c in cookies])
                        cookie_captured = cookie_str
                        print("[元宝扫码] 成功检测到 hy_token 登录态！", flush=True)
                        break
                        
                    time.sleep(1.5)
                    
                # 冗余读取：如果窗口被关掉，做最后一次检查
                if not cookie_captured:
                    cookies = context.cookies()
                    has_token = any(c['name'] == 'hy_token' for c in cookies)
                    if has_token or len(cookies) > 5:
                        cookie_captured = "; ".join([f"{c['name']}={c['value']}" for c in cookies])
            finally:
                try:
                    browser.close()
                except Exception:
                    pass
            
            if cookie_captured:
                # 抓取成功，直接保存到配置文件中
                settings = get_settings()
                settings["yuanbao_cookie"] = cookie_captured
                save_settings(settings)
                print("[元宝扫码] Cookie 已成功保存到系统设置中！", flush=True)
                
                with _cookie_lock:
                    _cookie_task = {
                        "status": "success",
                        "cookie": cookie_captured,
                        "error": None
                    }
            else:
                with _cookie_lock:
                    _cookie_task = {
                        "status": "failed",
                        "cookie": None,
                        "error": "未检测到微信扫码登录状态，请确保成功登录并进入腾讯元宝对话页"
                    }
                    
    except Exception as e:
        err_str = str(e)
        if "closed" in err_str.lower() or "target page" in err_str.lower():
            err_str = "浏览器窗口已被关闭，自动获取已取消。"
        print(f"[元宝扫码] 异常: {err_str}", flush=True)
        with _cookie_lock:
            _cookie_task = {
                "status": "failed",
                "cookie": None,
                "error": err_str
            }


@channels_bp.route("/start_cookie_acquisition", methods=["POST"])
def start_cookie_acquisition():
    """启动本地 Playwright 浏览器，引导用户登录腾讯元宝并自动截获 Cookie"""
    global _cookie_task, _cookie_thread, _cookie_task_started_at
    data = request.get_json(silent=True) or {}
    force = bool(data.get("force"))

    with _cookie_lock:
        is_alive = _cookie_thread and _cookie_thread.is_alive()
        is_timeout = (time.time() - _cookie_task_started_at) > 300
        if _cookie_task["status"] == "running" and is_alive and not is_timeout and not force:
            return jsonify({"message": "抓取任务已在运行中，请在已打开的浏览器窗口中扫码..."}), 200

        _cookie_task = {
            "status": "running",
            "cookie": None,
            "error": None
        }
        _cookie_task_started_at = time.time()
        _cookie_thread = threading.Thread(target=_do_cookie_acquisition, daemon=True)
        _cookie_thread.start()
    return jsonify({"message": "已成功唤起本地浏览器，请在弹出的窗口中完成微信扫码登录..."})


@channels_bp.route("/cookie_acquisition_status", methods=["GET"])
def cookie_acquisition_status():
    """查询本地 Cookie 抓取任务的状态"""
    with _cookie_lock:
        return jsonify(_cookie_task)


def save_parsed_video_to_db(result):
    """把解析成功的视频和作者信息自动保存到本地作者库和收藏列表"""
    if not result or result.get("errCode") != 0:
        return
    data = result.get("data") or {}
    fi = data.get("feedInfo")
    ai = data.get("authorInfo")
    if not fi or not ai:
        return
        
    username = ai.get("username") or ai.get("nickname")
    nickname = ai.get("nickname") or "未命名作者"
    head_img_url = ai.get("headImgUrl") or ""
    
    if not username:
        return
        
    username = urllib.parse.unquote(username)
        
    # 1. 持锁把作者与作品写入本地收藏和作者库
    with FEEDS_LOCK:
        try:
            favorites = load_json(CHANNELS_FAVORITES_FILE, [])
            found_fav = False
            for fav in favorites:
                if fav.get("username") == username:
                    if head_img_url:
                        fav["head_img_url"] = head_img_url
                    if nickname and nickname != "未命名作者":
                        fav["nickname"] = nickname
                    found_fav = True
                    break
            if not found_fav:
                favorites.append({
                    "username": username,
                    "nickname": nickname,
                    "head_img_url": head_img_url,
                    "added_time": int(time.time())
                })
            save_json(CHANNELS_FAVORITES_FILE, favorites)
        except Exception as ef:
            print(f"自动保存作者到收藏失败: {ef}")

        try:
            feeds_db = load_json(CHANNELS_FEEDS_FILE, {})
            if username not in feeds_db:
                feeds_db[username] = []

            feed_id = fi.get("id")
            if feed_id:
                description = fi.get("description") or ""
                cover_url = fi.get("coverUrl") or ""
                video_url = fi.get("videoUrl") or ""

                video_url_h264 = fi.get("h264VideoInfo", {}).get("videoUrl", "")
                video_url_h265 = fi.get("h265VideoInfo", {}).get("videoUrl", "")
                if not video_url_h264:
                    video_url_h264 = video_url
                if not video_url_h265:
                    video_url_h265 = video_url

                createtime = str(fi.get("createtime", 0))
                decode_key = fi.get("decodeKey") or ""

                item = {
                    "id": feed_id,
                    "description": description,
                    "cover_url": cover_url,
                    "video_url": video_url,
                    "video_url_h264": video_url_h264,
                    "video_url_h265": video_url_h265,
                    "createtime": createtime,
                    "decode_key": decode_key
                }

                exists = False
                for ex_item in feeds_db[username]:
                    if ex_item.get("id") == feed_id:
                        ex_item.update(item)
                        exists = True
                        break

                if not exists:
                    feeds_db[username].append(item)

                save_json(CHANNELS_FEEDS_FILE, feeds_db)
        except Exception as ev:
            print(f"自动保存视频到作者库失败: {ev}")


def _extract_channels_share_url(raw_text: str) -> str:
    """从分享文案或链接中提取微信视频号合法链接。"""
    for pat in (
        r'(https?://weixin\.qq\.com/sph/[a-zA-Z0-9]+)',
        r'(https?://channels\.weixin\.qq\.com/mobile/sf/[a-zA-Z0-9_]+)',
        r'(https?://channels\.weixin\.qq\.com/finder-preview/pages/sph\?[^\s"\'<>]+)',
        r'(https?://channels\.weixin\.qq\.com/web/pages/feed\?[^\s"\'<>]+)',
        r'(https?://[^\s"\'<>]+)',
    ):
        m = re.search(pat, raw_text)
        if m:
            return m.group(1)
    return raw_text


def _resolve_channels_share_profile(url: str) -> tuple[dict | None, str | None]:
    """解析单条视频号分享链接，返回 (result_dict, error_message)。"""
    share_url = _extract_channels_share_url(url)
    settings = get_settings()
    yuanbao_cookie = settings.get("yuanbao_cookie", "").strip()
    custom_worker = settings.get("custom_channels_worker", "").strip()

    local_err = None
    if yuanbao_cookie:
        try:
            result = local_parse_with_yuanbao(share_url, yuanbao_cookie)
            save_parsed_video_to_db(result)
            return result, None
        except Exception as e:
            local_err = str(e)
            import traceback
            from backend.config import DATA_DIR as _CFG_DATA_DIR
            log_file = _CFG_DATA_DIR / "parse_debug.log"
            try:
                with open(log_file, "a", encoding="utf-8") as f_log:
                    f_log.write(f"\n--- [{time.strftime('%Y-%m-%d %H:%M:%S')}] 本地元宝解析发生错误 ---\n")
                    f_log.write(f"异常消息: {str(e)}\n")
                    f_log.write("详细调用栈:\n")
                    traceback.print_exc(file=f_log)
            except Exception:
                pass
            print(f"本地元宝解析失败，正在尝试云端方案... 错误: {str(e)}")

    if custom_worker:
        target_api = f"{custom_worker.rstrip('/')}/api/fetch_video_profile"
    else:
        target_api = "https://sph.litao.workers.dev/api/fetch_video_profile"

    from backend.config import get_proxies_dict, report_proxy_status
    proxies = get_proxies_dict()
    proxy_url = proxies.get("http") if proxies else None

    try:
        resp = requests.post(
            target_api,
            json={"url": share_url},
            headers={"Content-Type": "application/json"},
            proxies=proxies,
            timeout=8,
        )
        if resp.status_code == 200:
            if proxy_url:
                report_proxy_status(proxy_url, success=True)
            result = resp.json()
            save_parsed_video_to_db(result)
            return result, None
    except Exception:
        if proxy_url:
            report_proxy_status(proxy_url, success=False)

    if not custom_worker:
        from backend.config import get_random_subdomain
        backup_hosts = [
            "worker-proxy.asia",
            "net-proxy.asia",
            "1235566.space",
            "worker-proxy.shop",
            "worker-proxys.cyou",
            "worker-proxy.cyou",
        ]
        random.shuffle(backup_hosts)
        for host in backup_hosts:
            actual_host = f"node-{get_random_subdomain()}.{host}"
            tunnel_proxy_url = f"https://{actual_host}:443"
            tunnel_proxies = {"http": tunnel_proxy_url, "https": tunnel_proxy_url}
            try:
                resp = requests.post(
                    target_api,
                    json={"url": share_url},
                    headers={"Content-Type": "application/json"},
                    proxies=tunnel_proxies,
                    timeout=12,
                )
                if resp.status_code == 200:
                    result = resp.json()
                    save_parsed_video_to_db(result)
                    return result, None
            except Exception:
                continue

    if local_err:
        return None, f"解析失败：{local_err}。云端备用通道亦无法连通，请在设置中更新元宝 Cookie 凭证或检查网络代理设置"
    return None, "解析服务暂时不可用（本地未配置元宝凭证且云端中继不可达），请在设置中配置腾讯元宝凭证或开启代理后重试"


@channels_bp.route("/fetch_video_profile", methods=["POST"])
def fetch_video_profile():
    """解析视频号分享链接，提取视频 CDN 地址和元数据（支持本地解析、私有Worker以及免翻墙智能穿透）"""
    data = request.get_json() or {}
    url = str(data.get("url") if data.get("url") is not None else "").strip()
    if not url:
        return jsonify({"error": "请输入有效的视频号链接"}), 400

    result, err = _resolve_channels_share_profile(url)
    if result is not None:
        return jsonify(result)
    return jsonify({"error": err}), 502


def _format_size(b: float) -> str:
    if b >= 1024 * 1024 * 1024:
        return f"{b / (1024 * 1024 * 1024):.1f} GB"
    if b >= 1024 * 1024:
        return f"{b / (1024 * 1024):.1f} MB"
    if b >= 1024:
        return f"{b / 1024:.1f} KB"
    return f"{int(b)} B"


class _DownloadCancelled(Exception):
    pass


class _DownloadPaused(Exception):
    pass


def _parse_content_range_total(header_val: str) -> int:
    m = re.search(r"/(\d+)\s*$", str(header_val or "").strip())
    if m:
        try:
            return int(m.group(1))
        except Exception:
            return 0
    return 0


def _sleep_interruptible(seconds: float, cancel_event=None, pause_event=None):
    deadline = time.monotonic() + max(0.0, seconds)
    while time.monotonic() < deadline:
        if cancel_event and cancel_event.is_set():
            raise _DownloadCancelled()
        if pause_event and pause_event.is_set():
            raise _DownloadPaused()
        time.sleep(min(0.2, max(0.01, deadline - time.monotonic())))


def _stream_to_file_atomic(
    url: str,
    dest_path: Path,
    decrypt_key=None,
    cancel_event=None,
    progress_cb=None,
    pause_event=None,
    max_retries=None,
    allow_resume: bool = True,
):
    """通过 .part 临时文件支持 HTTP Range 断点续传与指数退避重试，完成后解密前 128KB 并原子重命名。"""
    part_path = dest_path.with_name(dest_path.name + ".part")
    if max_retries is None:
        try:
            max_retries = max(0, int(get_settings().get("channels_download_retries", 3)))
        except Exception:
            max_retries = 3

    total_size = 0
    downloaded_bytes = 0
    last_err = None

    try:
        for attempt in range(max_retries + 1):
            if cancel_event and cancel_event.is_set():
                raise _DownloadCancelled()
            if pause_event and pause_event.is_set():
                raise _DownloadPaused()

            sess = None
            try:
                existing_size = part_path.stat().st_size if (allow_resume and part_path.exists()) else 0
                extra_headers = {"Range": f"bytes={existing_size}-"} if existing_size > 0 else None
                sess, resp = open_cdn_response(url, stream=True, timeout=60, extra_headers=extra_headers)

                if getattr(resp, "status_code", 200) == 206 and existing_size > 0:
                    cr_total = _parse_content_range_total(resp.headers.get("content-range", ""))
                    cl = int(resp.headers.get("content-length", 0) or 0)
                    total_size = cr_total or (existing_size + cl if cl > 0 else 0)
                    downloaded_bytes = existing_size
                    file_mode = "ab"
                else:
                    cl = int(resp.headers.get("content-length", 0) or 0)
                    total_size = cl
                    downloaded_bytes = 0
                    file_mode = "wb"

                total_str = _format_size(total_size) if total_size > 0 else ""
                last_speed_time = time.time()
                last_speed_bytes = downloaded_bytes
                speed_str = ""

                with open(part_path, file_mode) as f:
                    for chunk in resp.iter_content(chunk_size=131072):
                        if cancel_event and cancel_event.is_set():
                            raise _DownloadCancelled()
                        if pause_event and pause_event.is_set():
                            raise _DownloadPaused()
                        if not chunk:
                            continue
                        f.write(chunk)
                        downloaded_bytes += len(chunk)
                        if progress_cb:
                            now = time.time()
                            if now - last_speed_time >= 0.5:
                                spd = (downloaded_bytes - last_speed_bytes) / max(0.01, now - last_speed_time)
                                speed_str = f"{_format_size(spd)}/s"
                                last_speed_time = now
                                last_speed_bytes = downloaded_bytes
                            pct = min(99, max(0, int(downloaded_bytes / total_size * 100))) if total_size > 0 else 0
                            progress_cb(pct, _format_size(downloaded_bytes), total_str, speed_str)

                if total_size > 0 and downloaded_bytes < total_size:
                    raise requests.exceptions.ChunkedEncodingError(
                        f"下载流提前结束 ({downloaded_bytes}/{total_size})"
                    )
                last_err = None
                break
            except (_DownloadCancelled, _DownloadPaused):
                raise
            except requests.exceptions.HTTPError as http_err:
                status_code = getattr(getattr(http_err, "response", None), "status_code", None)
                if status_code == 416 and part_path.exists():
                    try:
                        part_path.unlink()
                    except OSError:
                        pass
                last_err = http_err
                if attempt >= max_retries:
                    raise
                backoff = min(15.0, (2 ** attempt) + random.uniform(0, 0.8))
                _sleep_interruptible(backoff, cancel_event=cancel_event, pause_event=pause_event)
            except (requests.RequestException, OSError, ValueError) as trans_err:
                last_err = trans_err
                if attempt >= max_retries:
                    raise
                backoff = min(15.0, (2 ** attempt) + random.uniform(0, 0.8))
                _sleep_interruptible(backoff, cancel_event=cancel_event, pause_event=pause_event)
            finally:
                _close_session(sess)

        if last_err is not None:
            raise last_err

        if downloaded_bytes <= 0 or not part_path.exists() or part_path.stat().st_size <= 0:
            raise ValueError("未生成有效媒体文件")

        if decrypt_key:
            try:
                key_val = int(decrypt_key)
                if key_val > 0:
                    with open(part_path, "r+b") as f:
                        file_data = bytearray(f.read(131072))
                        decrypt_channels_data(file_data, key_val)
                        f.seek(0)
                        f.write(file_data)
            except Exception as ed:
                print(f"解密视频文件失败: {ed}")

        os.replace(part_path, dest_path)
    except _DownloadPaused:
        # 暂停时故意保留 .part 分片以便下次从断点续传
        raise
    except Exception:
        if part_path.exists():
            try:
                part_path.unlink()
            except OSError:
                pass
        raise


def _download_channel_asset(
    channels_dir: Path,
    video_url: str,
    description: str,
    createtime: str,
    decrypt_key=None,
    suffix: str = ".mp4",
    item_kind: str = "",
    files=None,
    bgm_url: str = "",
    cancel_event=None,
    progress_cb=None,
    author: str = "",
    work_id: str = "",
    use_folders=None,
    force: bool = False,
    pause_event=None,
    cover_url: str = "",
    duration: int = 0,
    resolution: str = "",
    filename_template=None,
):
    """统一执行视频/封面/音频(MP3)/图文打包(.zip)下载、统一命名与历史落盘。"""
    if cancel_event and cancel_event.is_set():
        raise _DownloadCancelled()
    if pause_event and pause_event.is_set():
        raise _DownloadPaused()

    kind = (item_kind or "").strip().lower()
    req_suffix = (suffix or "").strip().lower()
    if req_suffix and not req_suffix.startswith("."):
        req_suffix = "." + req_suffix

    if kind == "picture" or (isinstance(files, list) and len(files) > 0):
        mode = "picture"
        ext = ".zip"
        history_type = "图文"
    elif kind == "cover" or req_suffix in (".jpg", ".jpeg", ".png", ".webp"):
        mode = "cover"
        ext = req_suffix if req_suffix in (".jpg", ".jpeg", ".png", ".webp") else ".jpg"
        history_type = "封面"
    elif kind == "mp3" or req_suffix == ".mp3":
        mode = "mp3"
        ext = ".mp3"
        history_type = "音频"
    else:
        mode = "video"
        ext = req_suffix or ".mp4"
        history_type = "视频"

    identity = _media_identity(video_url, work_id, files=files)
    with media_item_lock(channels_dir, "channels", identity):
        if cancel_event and cancel_event.is_set():
            raise _DownloadCancelled()
        if pause_event and pause_event.is_set():
            raise _DownloadPaused()

        channels_dir.mkdir(parents=True, exist_ok=True)
        tmpl = filename_template if filename_template is not None else (get_settings().get("channels_filename_template") or "")
        stem_override = render_channels_stem(
            author,
            createtime,
            description,
            work_id=work_id or identity,
            resolution=resolution,
            duration=duration,
            template=tmpl,
        )
        filepath = allocate_media_path(
            channels_dir,
            "channels",
            identity,
            author,
            createtime,
            description,
            suffix=ext,
            use_folders=use_folders,
            stem_override=stem_override or None,
        )
        if not force and filepath in known_media_paths(channels_dir, "channels", identity, completed=True):
            return filepath, history_type, True

        try:
            # 1. 图文合集打包下载（支持图片列表 + 可选 BGM）
            if mode == "picture":
                img_urls = [u for u in (files or []) if isinstance(u, str) and u.strip()]
                if not img_urls and video_url:
                    img_urls = [video_url]
                part_zip = filepath.with_name(filepath.name + ".part")
                try:
                    with zipfile.ZipFile(part_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                        total_items = len(img_urls) + (1 if bgm_url else 0)
                        for idx, img_u in enumerate(img_urls, 1):
                            if cancel_event and cancel_event.is_set():
                                raise _DownloadCancelled()
                            if pause_event and pause_event.is_set():
                                raise _DownloadPaused()
                            sess, resp = open_cdn_response(img_u, stream=False, timeout=30)
                            try:
                                ct = (resp.headers.get("content-type") or "").lower()
                                img_ext = ".png" if "png" in ct else (".webp" if "webp" in ct else ".jpg")
                                zf.writestr(f"{idx:02d}{img_ext}", resp.content)
                            finally:
                                _close_session(sess)
                            if progress_cb and total_items:
                                progress_cb(min(95, int(idx / total_items * 100)), f"{idx}/{total_items}", "", "")
                        if bgm_url:
                            sess, resp = open_cdn_response(bgm_url, stream=False, timeout=30)
                            try:
                                zf.writestr("bgm.mp3", resp.content)
                            finally:
                                _close_session(sess)
                    os.replace(part_zip, filepath)
                except Exception:
                    if part_zip.exists():
                        try:
                            part_zip.unlink()
                        except OSError:
                            pass
                    raise
            # 2. 封面图片下载（禁用 ISAAC-64 XOR 解密）
            elif mode == "cover":
                _stream_to_file_atomic(
                    video_url,
                    filepath,
                    decrypt_key=None,
                    cancel_event=cancel_event,
                    progress_cb=progress_cb,
                    pause_event=pause_event,
                )
            # 3. 音频 MP3 提取（下载视频后由 ffmpeg 转码并删除临时 MP4）
            elif mode == "mp3":
                ffmpeg_bin = shutil.which("ffmpeg")
                if not ffmpeg_bin:
                    raise RuntimeError("提取 MP3 音频需要系统安装 ffmpeg")
                tmp_mp4 = filepath.with_suffix(".tmp.mp4")
                part_mp3 = filepath.with_name(filepath.name + ".part")
                try:
                    _stream_to_file_atomic(
                        video_url,
                        tmp_mp4,
                        decrypt_key=decrypt_key,
                        cancel_event=cancel_event,
                        progress_cb=progress_cb,
                        pause_event=pause_event,
                    )
                    subprocess.run(
                        [ffmpeg_bin, "-y", "-i", str(tmp_mp4), "-vn", "-acodec", "libmp3lame", "-q:a", "2", str(part_mp3)],
                        check=True,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE,
                        timeout=120,
                    )
                    os.replace(part_mp3, filepath)
                finally:
                    for p in (tmp_mp4, part_mp3):
                        if p.exists():
                            try:
                                p.unlink()
                            except OSError:
                                pass
            # 4. 默认视频下载
            else:
                _stream_to_file_atomic(
                    video_url,
                    filepath,
                    decrypt_key=decrypt_key,
                    cancel_event=cancel_event,
                    progress_cb=progress_cb,
                    pause_event=pause_event,
                )

            size_bytes = filepath.stat().st_size if filepath.exists() else 0
            if size_bytes <= 0:
                raise ValueError("未生成有效媒体文件")
        except Exception:
            if filepath.exists():
                try:
                    if filepath.stat().st_size == 0:
                        filepath.unlink()
                except OSError:
                    pass
            raise

        finish_media(channels_dir, "channels", identity, filepath)
        try:
            add_channels_history_item(
                description or filepath.name,
                history_type,
                str(filepath),
                size_bytes,
                work_id=str(work_id or identity),
                author=author,
                cover_url=cover_url,
                duration=duration,
                resolution=resolution,
            )
            write_caption(filepath.with_suffix(".txt"), description)
        except Exception as eh:
            print(f"写入视频号专属下载历史记录失败: {eh}")

        return filepath, history_type, False


@channels_bp.route("/download", methods=["POST"])
def download_video():
    """在后端下载并自动解密视频/封面/音频/图文到本地下载目录（与异步接口共享命名与保存语义）"""
    data = request.get_json() or {}
    video_url = str(data.get("url") if data.get("url") is not None else "").strip()
    description = str(data.get("description") or data.get("filename") or "").strip()
    createtime = str(data.get("createtime") if data.get("createtime") is not None else "").strip()
    decrypt_key = data.get("decrypt_key") or data.get("key")
    suffix = str(data.get("suffix") or "").strip()
    item_kind = str(data.get("type") or "").strip()
    files = data.get("files") if isinstance(data.get("files"), list) else None
    bgm_url = str(data.get("bgm_url") or data.get("bgmUrl") or "").strip()
    author = str(data.get("author") or data.get("nickname") or "")
    work_id = data.get("work_id") or data.get("id") or ""
    use_folders = data["use_folders"] if isinstance(data.get("use_folders"), bool) else media_folders_enabled()

    if not video_url and not files:
        return jsonify({"error": "下载链接不能为空"}), 400

    settings = get_settings()
    base_download_dir = Path(settings.get("download_dir") or str(OUTPUT_DIR))
    channels_dir = base_download_dir / "channels"

    try:
        filepath, history_type, skipped = _download_channel_asset(
            channels_dir=channels_dir,
            video_url=video_url,
            description=description,
            createtime=createtime,
            decrypt_key=decrypt_key,
            suffix=suffix,
            item_kind=item_kind,
            files=files,
            bgm_url=bgm_url,
            author=author,
            work_id=work_id,
            use_folders=use_folders,
        )
        payload = {
            "success": True,
            "message": f"{history_type}下载成功",
            "path": str(filepath),
            "filename": filepath.name,
            "directory": str(filepath.parent),
        }
        if skipped:
            payload["skipped"] = True
        return jsonify(payload)
    except Exception as e:
        return jsonify({"error": f"下载失败: {str(e)}"}), 500


@channels_bp.route("/open-folder", methods=["POST"])
def open_folder():
    """在文件管理器中打开视频号下载文件夹"""
    settings = get_settings()
    base_download_dir = Path(settings.get("download_dir") or str(OUTPUT_DIR))
    channels_dir = base_download_dir / "channels"
    
    try:
        channels_dir.mkdir(parents=True, exist_ok=True)
        if sys.platform == "darwin":
            subprocess.run(["open", str(channels_dir)])
        elif sys.platform == "win32":
            subprocess.run(["explorer", str(channels_dir)])
        else:
            subprocess.run(["xdg-open", str(channels_dir)])
        return jsonify({"message": "文件夹已打开"})
    except Exception as e:
        return jsonify({"error": f"打开文件夹失败: {str(e)}"}), 500


@channels_bp.route("/history", methods=["GET"])
def get_history():
    """获取视频号下载历史记录 (自动同步磁盘已下载视频)"""
    import os
    from backend.config import load_json, save_json
    history = load_json(CHANNELS_HISTORY_FILE, [])

    # 自动扫描本地 channels 下载目录，补充未记录或历史文件丢失的记录
    settings = get_settings()
    base_download_dir = Path(settings.get("download_dir") or str(OUTPUT_DIR))
    channels_dirs = [base_download_dir / "channels"]
    if OUTPUT_DIR.exists() and (OUTPUT_DIR / "channels") != channels_dirs[0]:
        channels_dirs.append(OUTPUT_DIR / "channels")

    existing_paths = {str(Path(item.get("path", "")).resolve()) for item in history if isinstance(item, dict) and item.get("path")}
    new_items = []

    for c_dir in channels_dirs:
        if c_dir.exists():
            for root, _, files in os.walk(str(c_dir)):
                for f in files:
                    if f.lower().endswith((".mp4", ".mov", ".mkv", ".avi", ".webm", ".flv", ".ts")):
                        f_path = Path(root) / f
                        resolved_str = str(f_path.resolve())
                        if resolved_str not in existing_paths:
                            existing_paths.add(resolved_str)
                            try:
                                st = f_path.stat()
                                new_items.append({
                                    "title": f_path.stem,
                                    "type": "视频",
                                    "path": resolved_str,
                                    "size": f"{st.st_size / (1024 * 1024):.2f} MB",
                                    "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
                                    "_mtime": st.st_mtime
                                })
                            except Exception:
                                pass

    if new_items:
        new_items.sort(key=lambda x: x.get("_mtime", 0), reverse=True)
        for item in new_items:
            item.pop("_mtime", None)
            history.append(item)
        save_json(CHANNELS_HISTORY_FILE, history[:2000])

    return jsonify(history)


@channels_bp.route("/history", methods=["DELETE"])
def clear_history():
    """清除视频号下载历史记录"""
    from backend.config import save_json
    with _HISTORY_LOCK:
        save_json(CHANNELS_HISTORY_FILE, [])
    return jsonify({"message": "历史记录已清空"})


@channels_bp.route("/open-file", methods=["POST"])
def open_file():
    """在系统默认程序中打开特定的视频文件"""
    import subprocess
    import sys
    data = request.get_json() or {}
    path_str = data.get("path", "")
    if not path_str:
        return jsonify({"error": "路径不能为空"}), 400
    try:
        path = Path(path_str)
        if not path.exists():
            return jsonify({"error": "文件不存在"}), 404
        if sys.platform == "darwin":
            subprocess.run(["open", str(path)])
        elif sys.platform == "win32":
            subprocess.run(["explorer", str(path)])
        else:
            subprocess.run(["xdg-open", str(path)])
        return jsonify({"message": "已打开"})
    except Exception as e:
        return jsonify({"error": f"打开失败: {str(e)}"}), 500


@channels_bp.route("/open-parent", methods=["POST"])
def open_parent():
    """打开文件所在的父目录并选中当前文件"""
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


@channels_bp.route("/favorites", methods=["GET"])
def get_favorites():
    """获取收藏的视频号作者列表"""
    favorites = load_json(CHANNELS_FAVORITES_FILE, [])
    return jsonify(favorites)


@channels_bp.route("/favorites", methods=["POST"])
def add_favorite():
    """添加视频号作者到收藏列表"""
    data = request.get_json() or {}
    username = str(data.get("username") if data.get("username") is not None else "").strip()
    nickname = str(data.get("nickname") if data.get("nickname") is not None else "").strip()
    head_img_url = str(data.get("head_img_url") if data.get("head_img_url") is not None else "").strip()
    video_url = str(data.get("video_url") if data.get("video_url") is not None else "").strip()

    if not username:
        return jsonify({"error": "作者 ID 不能为空"}), 400

    with FEEDS_LOCK:
        favorites = load_json(CHANNELS_FAVORITES_FILE, [])
        # 检查是否已存在
        for fav in favorites:
            if fav.get("username") == username:
                if nickname and nickname != "已同步作者":
                    fav["nickname"] = nickname
                if head_img_url:
                    fav["head_img_url"] = head_img_url
                if video_url:
                    fav["video_url"] = video_url
                save_json(CHANNELS_FAVORITES_FILE, favorites)
                return jsonify({"message": "作者已在收藏列表中", "favorites": favorites})

        favorites.append({
            "username": username,
            "nickname": nickname or "未命名",
            "head_img_url": head_img_url,
            "video_url": video_url,
            "added_time": int(time.time())
        })
        save_json(CHANNELS_FAVORITES_FILE, favorites)
        return jsonify({"message": "收藏成功", "favorites": favorites})


@channels_bp.route("/favorites/<username>", methods=["DELETE"])
def remove_favorite(username):
    """从收藏列表删除视频号作者及其同步的数据"""
    if not username:
        return jsonify({"error": "作者 ID 不能为空"}), 400

    username = urllib.parse.unquote(username)
    with FEEDS_LOCK:
        favorites = load_json(CHANNELS_FAVORITES_FILE, [])

        # 查找作者的 nickname，用于清理任何以 nickname 为键的数据
        nickname = None
        for fav in favorites:
            if fav.get("username") == username:
                nickname = fav.get("nickname")
                break

        new_favorites = [fav for fav in favorites if fav.get("username") != username]
        save_json(CHANNELS_FAVORITES_FILE, new_favorites)

        # 从 Feeds 数据库移除该作者的所有视频/同步数据
        feeds_db = load_json(CHANNELS_FEEDS_FILE, {})
        if username in feeds_db:
            feeds_db.pop(username, None)
        if nickname and nickname in feeds_db:
            feeds_db.pop(nickname, None)
        save_json(CHANNELS_FEEDS_FILE, feeds_db)

    return jsonify({"message": "已删除作者及同步数据", "favorites": new_favorites})


@channels_bp.route("/author-videos/<username>", methods=["GET"])
def get_author_videos(username):
    """获取指定作者已解析的视频列表"""
    if not username:
        return jsonify([])
    username = urllib.parse.unquote(username)
    feeds_db = load_json(CHANNELS_FEEDS_FILE, {})
    author_videos = feeds_db.get(username, [])
    return jsonify(author_videos)


@channels_bp.route("/author-videos/<username>", methods=["POST"])
def add_author_video(username):
    """为指定作者添加/保存一条解析成功的视频信息"""
    if not username:
        return jsonify({"error": "作者 ID 不能为空"}), 400
    username = urllib.parse.unquote(username)
    feed = request.get_json() or {}
    feed_id = feed.get("id")
    if not feed_id:
        return jsonify({"error": "视频 ID 不能为空"}), 400

    with FEEDS_LOCK:
        feeds_db = load_json(CHANNELS_FEEDS_FILE, {})
        if username not in feeds_db:
            feeds_db[username] = []

        # 检查是否已存在该视频
        exists = False
        for item in feeds_db[username]:
            if item.get("id") == feed_id:
                # 存在则更新数据（如更新可能失效的 URL）
                item.update(feed)
                exists = True
                break

        if not exists:
            feeds_db[username].append(feed)

        save_json(CHANNELS_FEEDS_FILE, feeds_db)
        return jsonify({"message": "视频已保存到作者作品列表", "videos": feeds_db[username]})


# ── Interceptor Proxy Admin Endpoints ──────────────────────────

def _get_configured_proxy_mode() -> str:
    raw = str(get_settings().get("channels_proxy_mode", "system") or "").strip().lower()
    return "manual" if raw == "manual" else "system"


def _effective_proxy_mode(manager) -> str:
    cfg_mode = _get_configured_proxy_mode()
    if getattr(manager, "running", False):
        raw_mgr = getattr(manager, "proxy_mode", None)
        if isinstance(raw_mgr, str) and raw_mgr in ("system", "manual"):
            return raw_mgr
    return cfg_mode


@channels_bp.route("/proxy/status", methods=["GET"])
def get_proxy_status():
    """获取代理服务运行状态与证书信任状态"""
    from backend.mitm_proxy import CA_CERT_PATH, ProxyManager, check_cert_trusted
    manager = ProxyManager.get_instance()
    up_proxy = getattr(manager, "upstream_proxy", None)
    cfg_mode = _get_configured_proxy_mode()
    payload = {
        "proxy_running": manager.running,
        "cert_installed": check_cert_trusted(),
        "proxy_port": manager.port,
        "cert_path": str(CA_CERT_PATH),
        "upstream_proxy": up_proxy if isinstance(up_proxy, str) else "",
        "proxy_mode": _effective_proxy_mode(manager),
        "configured_proxy_mode": cfg_mode,
    }
    cache_info = getattr(manager, "last_cache_cleanup", None)
    if isinstance(cache_info, dict):
        payload["cache_cleanup"] = cache_info
    try:
        payload["liteapp_config"] = inspect_channels_liteapp_config()
    except Exception:
        pass
    try:
        payload["heartbeat"] = load_channels_heartbeat()
    except Exception:
        pass
    return jsonify(payload)


@channels_bp.route("/proxy/mode", methods=["POST"])
def set_proxy_mode():
    """保存视频号代理模式（system=自动系统代理，manual=仅监听配合微信内置代理）"""
    from backend.mitm_proxy import ProxyManager
    data = request.get_json(silent=True) or {}
    mode = str(data.get("mode", "")).strip().lower()
    if mode not in ("system", "manual"):
        return jsonify({"error": "不支持的代理模式，可选 system 或 manual"}), 400
    settings = get_settings()
    settings["channels_proxy_mode"] = mode
    save_settings(settings)
    manager = ProxyManager.get_instance()
    running_mode = _effective_proxy_mode(manager) if manager.running else mode
    restart_required = bool(manager.running and running_mode != mode)
    return jsonify({
        "success": True,
        "proxy_mode": running_mode,
        "configured_proxy_mode": mode,
        "restart_required": restart_required,
        "message": (
            "代理模式已保存，请重启同步助手使新模式生效。"
            if restart_required
            else ("已切换为「微信内置代理」模式（不修改系统代理）" if mode == "manual" else "已切换为「系统代理」自动模式")
        ),
    })


@channels_bp.route("/proxy/start", methods=["POST"])
def start_proxy_server():
    """启动本地拦截代理服务"""
    from backend.mitm_proxy import CA_CERT_PATH, ProxyManager, check_cert_trusted, get_last_cert_install_error
    manager = ProxyManager.get_instance()
    data = request.get_json(silent=True) or {}
    req_mode = data.get("mode")
    try:
        if isinstance(req_mode, str) and req_mode.strip().lower() in ("system", "manual"):
            mode_to_use = req_mode.strip().lower()
            success = manager.start(proxy_mode=mode_to_use)
        else:
            mode_to_use = _get_configured_proxy_mode()
            success = manager.start()
        if success:
            cert_ok = check_cert_trusted()
            raw_mgr_mode = getattr(manager, "proxy_mode", None)
            active_mode = raw_mgr_mode if isinstance(raw_mgr_mode, str) and raw_mgr_mode in ("system", "manual") else mode_to_use
            raw_port = getattr(manager, "port", 5202)
            port_val = int(raw_port) if isinstance(raw_port, (int, float)) and not isinstance(raw_port, bool) else 5202
            msg = (
                f"同步代理服务已启动（微信内置代理模式，未修改系统代理），请在微信设置中配置 127.0.0.1:{port_val}"
                if active_mode == "manual"
                else "同步代理服务已成功启动，系统代理已设置"
            )
            payload = {
                "message": msg,
                "running": True,
                "proxy_mode": active_mode,
                "proxy_port": port_val,
                "cert_installed": cert_ok,
                "cert_path": str(CA_CERT_PATH),
                "download_url": "/api/channels/proxy/download-cert",
            }
            cache_info = getattr(manager, "last_cache_cleanup", None)
            if isinstance(cache_info, dict):
                payload["cache_cleanup"] = cache_info
            liteapp_info = getattr(manager, "last_liteapp_config", None)
            if isinstance(liteapp_info, dict):
                payload["liteapp_config"] = liteapp_info
            if not cert_ok:
                payload["warning"] = (
                    get_last_cert_install_error()
                    or f"CA 证书尚未被系统信任，请手动下载或双击 {CA_CERT_PATH} 安装到「受信任的根证书颁发机构」。"
                )
            return jsonify(payload)
        else:
            return jsonify({"error": "启动同步代理服务失败，端口 5202 可能被占用（可能已有另一个实例在运行，请先退出旧实例后重试）"}), 500
    except Exception as ex:
        return jsonify({"error": str(ex)}), 500


@channels_bp.route("/proxy/stop", methods=["POST"])
def stop_proxy_server():
    """停止本地拦截代理服务"""
    from backend.mitm_proxy import ProxyManager
    manager = ProxyManager.get_instance()
    raw_mgr_mode = getattr(manager, "proxy_mode", None)
    was_manual = isinstance(raw_mgr_mode, str) and raw_mgr_mode == "manual"
    manager.stop()
    msg = "同步代理服务已关闭（未改动系统代理）" if was_manual else "同步代理服务已关闭，系统代理已还原"
    return jsonify({"message": msg, "running": False, "proxy_mode": _get_configured_proxy_mode()})


@channels_bp.route("/proxy/install-cert", methods=["POST"])
def force_install_cert():
    """生成并安装/信任 CA 证书"""
    from backend.mitm_proxy import install_system_cert, ensure_ca_certificates, get_last_cert_install_error
    _, ca_cert_path = ensure_ca_certificates()
    success = install_system_cert(ca_cert_path)
    if success:
        return jsonify({"message": "证书安装/信任成功"})
    else:
        detail = (
            get_last_cert_install_error()
            or f"证书安装失败，请检查系统权限，或手动下载/双击 {ca_cert_path} 安装到「受信任的根证书颁发机构」。"
        )
        return jsonify({
            "error": detail,
            "cert_path": str(ca_cert_path),
            "download_url": "/api/channels/proxy/download-cert",
        }), 500


@channels_bp.route("/proxy/uninstall-cert", methods=["POST"])
def force_uninstall_cert():
    """卸载 CA 证书"""
    from backend.mitm_proxy import uninstall_system_cert, check_cert_trusted
    if not check_cert_trusted():
        return jsonify({"message": "证书已卸载"})
    success = uninstall_system_cert()
    if success:
        return jsonify({"message": "证书卸载成功"})
    else:
        return jsonify({"error": "证书卸载失败，请检查系统权限后重试"}), 500


@channels_bp.route("/proxy/download-cert", methods=["GET"])
def download_proxy_cert():
    """下载 CA 根证书文件以供手动安装"""
    from backend.mitm_proxy import CA_CERT_PATH, ensure_ca_certificates
    from flask import send_file
    ensure_ca_certificates()
    if not CA_CERT_PATH.exists():
        return jsonify({"error": "CA 证书生成失败"}), 500
    return send_file(
        str(CA_CERT_PATH),
        mimetype="application/x-x509-ca-cert",
        as_attachment=True,
        download_name="Channels_CA.crt"
    )


_WIN_WECHAT_PROCS = {
    "wechat.exe", "weixin.exe", "wechatapp.exe", "wechatappex.exe",
    "weixinappex.exe", "wechatplayer.exe", "weixinplayer.exe",
}


def is_wechat_running() -> bool:
    """跨平台检测微信主程序及内置 Chromium 渲染子进程是否仍在运行。"""
    if sys.platform == "darwin":
        try:
            chk = subprocess.run(
                ["pgrep", "-f", r"(WeChat|微信)\.app/Contents/MacOS/(WeChat|WeChatAppEx|WeApp)"],
                capture_output=True,
                timeout=3,
            )
            return chk.returncode == 0
        except Exception:
            return False
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            TH32CS_SNAPPROCESS = 0x00000002
            INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

            class PROCESSENTRY32W(ctypes.Structure):
                _fields_ = [
                    ("dwSize", wintypes.DWORD),
                    ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_void_p),
                    ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", wintypes.LONG),
                    ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260),
                ]

            k32 = ctypes.windll.kernel32
            snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
            if snap == INVALID_HANDLE_VALUE:
                return False
            try:
                entry = PROCESSENTRY32W()
                entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
                if k32.Process32FirstW(snap, ctypes.byref(entry)):
                    while True:
                        if str(entry.szExeFile).lower() in _WIN_WECHAT_PROCS:
                            return True
                        if not k32.Process32NextW(snap, ctypes.byref(entry)):
                            break
            finally:
                k32.CloseHandle(snap)
        except Exception:
            return False
    return False


_SIMPLE_CACHE_MAGIC = 0xFCFB6D1BA7725C30
_BLOCKFILE_INDEX_MAGIC = 0xC103CAC3
_BLOCKFILE_DATA_MAGIC = 0xC104CAC3
_BLOCKFILE_INDEX_HEADER_SIZE = 368
_LITEAPP_CACHE_BACKUP_DIR = "wxchannels-liteapp-sdk-backup"
_LITEAPP_CACHE_VERSION_FILE = ".wxchannels-liteapp-sdk-version"
_CACHE_KEY_TARGETS = (
    "res.wx.qq.com/t/wx_fed/cdn_libs/res/libpag/",
    "channels.weixin.qq.com/web/pages/",
    "virtual_svg-icons-register.publish",
    "applymic.publish",
    "connect.publish",
)


def detect_wechat_version() -> str:
    """只读检测本机安装的微信版本号，检测失败返回空字符串。"""
    if sys.platform == "darwin":
        bundles = [
            Path("/Applications/WeChat.app"),
            Path("/Applications/微信.app"),
            Path.home() / "Applications" / "WeChat.app",
            Path.home() / "Applications" / "微信.app",
        ]
        for bundle in bundles:
            plist_path = bundle / "Contents" / "Info.plist"
            try:
                if not plist_path.is_file():
                    continue
                with open(plist_path, "rb") as f:
                    info = plistlib.load(f)
                for key in ("WeChatBundleVersion", "CFBundleShortVersionString"):
                    val = str(info.get(key) or "").strip()
                    if val:
                        return val
            except Exception:
                continue
        return ""

    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            import winreg

            install_dirs = []
            reg_keys = (
                (winreg.HKEY_CURRENT_USER, r"Software\Tencent\Weixin"),
                (winreg.HKEY_CURRENT_USER, r"Software\Tencent\WeChat"),
                (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Tencent\Weixin"),
                (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Tencent\WeChat"),
                (winreg.HKEY_LOCAL_MACHINE, r"Software\Tencent\Weixin"),
                (winreg.HKEY_LOCAL_MACHINE, r"Software\Tencent\WeChat"),
            )
            for root_key, subkey in reg_keys:
                try:
                    with winreg.OpenKey(root_key, subkey) as k:
                        val, _ = winreg.QueryValueEx(k, "InstallPath")
                        if val:
                            install_dirs.append(Path(str(val).strip()))
                except Exception:
                    continue
            for env_var in ("ProgramFiles", "ProgramFiles(x86)"):
                base = os.environ.get(env_var)
                if base:
                    install_dirs.append(Path(base) / "Tencent" / "Weixin")
                    install_dirs.append(Path(base) / "Tencent" / "WeChat")

            class _VS_FIXEDFILEINFO(ctypes.Structure):
                _fields_ = [
                    ("dwSignature", wintypes.DWORD),
                    ("dwStrucVersion", wintypes.DWORD),
                    ("dwFileVersionMS", wintypes.DWORD),
                    ("dwFileVersionLS", wintypes.DWORD),
                    ("dwProductVersionMS", wintypes.DWORD),
                    ("dwProductVersionLS", wintypes.DWORD),
                    ("dwFileFlagsMask", wintypes.DWORD),
                    ("dwFileFlags", wintypes.DWORD),
                    ("dwFileOS", wintypes.DWORD),
                    ("dwFileType", wintypes.DWORD),
                    ("dwFileSubtype", wintypes.DWORD),
                    ("dwFileDateMS", wintypes.DWORD),
                    ("dwFileDateLS", wintypes.DWORD),
                ]

            ver_dll = ctypes.windll.version
            for d in install_dirs:
                for exe in ("Weixin.exe", "WeChat.exe"):
                    exe_path = d / exe
                    try:
                        if not exe_path.is_file():
                            continue
                        handle = wintypes.DWORD(0)
                        size = ver_dll.GetFileVersionInfoSizeW(str(exe_path), ctypes.byref(handle))
                        if not size:
                            continue
                        buf = ctypes.create_string_buffer(size)
                        if not ver_dll.GetFileVersionInfoW(str(exe_path), 0, size, buf):
                            continue
                        ptr = ctypes.c_void_p()
                        length = wintypes.UINT(0)
                        if ver_dll.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)):
                            if ptr.value and length.value >= ctypes.sizeof(_VS_FIXEDFILEINFO):
                                ffi = ctypes.cast(ptr, ctypes.POINTER(_VS_FIXEDFILEINFO)).contents
                                ms, ls = ffi.dwFileVersionMS, ffi.dwFileVersionLS
                                return f"{ms >> 16}.{ms & 0xffff}.{ls >> 16}.{ls & 0xffff}"
                    except Exception:
                        continue
        except Exception:
            pass
    return ""


def _match_cache_key_bytes(key_bytes: bytes) -> bool:
    key_str = key_bytes.decode("utf-8", errors="ignore").lower()
    return any(t in key_str for t in _CACHE_KEY_TARGETS)


def _is_real_dir(path: Path) -> bool:
    try:
        st = os.lstat(path)
        return stat.S_ISDIR(st.st_mode)
    except FileNotFoundError:
        return False


def _open_regular_cache_file(path: Path):
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"refusing non-regular cache file: {path}")
    return open(path, "rb")


def _match_simple_cache_target(cache_file: Path) -> bool:
    """按 Chromium Simple Cache v5 格式解析缓存键，仅精准识别视频号脚本/页面缓存。"""
    try:
        with _open_regular_cache_file(cache_file) as f:
            header = f.read(24)
            if len(header) < 24:
                return False
            magic, version, key_len = struct.unpack("<QII", header[:16])
            if magic != _SIMPLE_CACHE_MAGIC or version != 5 or key_len == 0 or key_len > 16384:
                return False
            key_bytes = f.read(key_len)
        return _match_cache_key_bytes(key_bytes)
    except PermissionError:
        raise
    except Exception:
        return False


def _match_blockfile_cache_target(cache_dir: Path) -> bool:
    """按 Chromium Blockfile 磁盘缓存格式只读扫描是否包含视频号/LiteApp 脚本缓存键。"""
    index_path = cache_dir / "index"
    if not index_path.exists():
        return False
    open_files = {}
    try:
        with _open_regular_cache_file(index_path) as idx_f:
            header = idx_f.read(_BLOCKFILE_INDEX_HEADER_SIZE)
            if len(header) < _BLOCKFILE_INDEX_HEADER_SIZE:
                return False
            magic, version = struct.unpack("<II", header[:8])
            if magic != _BLOCKFILE_INDEX_MAGIC or version not in (0x20000, 0x20001, 0x30000):
                return False
            table_len = struct.unpack("<I", header[28:32])[0]
            if table_len == 0:
                table_len = 0x10000
            if table_len > (1 << 20):
                return False
            table = idx_f.read(table_len * 4)
            if len(table) < table_len * 4:
                return False

        def _read_block(addr: int, length: int) -> bytes:
            if (addr & 0x80000000) == 0:
                raise ValueError("invalid blockfile addr")
            file_type = (addr >> 28) & 7
            if file_type != 0 and (addr & 0x0C000000) != 0:
                raise ValueError("invalid blockfile flags")
            if file_type == 0:
                file_number = addr & 0x0FFFFFFF
                name = f"f_{file_number:06x}"
                offset = 0
                block_size = 0
            else:
                file_number = (addr >> 16) & 255
                block_size = {2: 256, 3: 1024, 4: 4096}.get(file_type, 0)
                if not block_size:
                    raise ValueError("unsupported blockfile type")
                if length > block_size * (1 + ((addr >> 24) & 3)):
                    raise ValueError("blockfile read exceeds blocks")
                name = f"data_{file_number}"
                offset = 8192 + (addr & 0xFFFF) * block_size

            file_id = (file_type << 28) | file_number
            fobj = open_files.get(file_id)
            if fobj is None:
                fobj = _open_regular_cache_file(cache_dir / name)
                open_files[file_id] = fobj
                if file_type != 0:
                    hdr16 = fobj.read(16)
                    if len(hdr16) < 16:
                        raise ValueError("short blockfile header")
                    d_magic, d_ver, d_fnum, _, d_bsize = struct.unpack("<IIHHI", hdr16)
                    if (
                        d_magic != _BLOCKFILE_DATA_MAGIC
                        or d_ver != 0x20000
                        or d_fnum != file_number
                        or d_bsize != block_size
                    ):
                        raise ValueError("invalid blockfile data header")
            fobj.seek(offset)
            data = fobj.read(length)
            if len(data) < length:
                raise ValueError("truncated blockfile read")
            return data

        visited = set()
        for off in range(0, len(table), 4):
            addr = struct.unpack("<I", table[off : off + 4])[0]
            while addr != 0:
                if addr in visited or len(visited) >= (1 << 20):
                    break
                visited.add(addr)
                if ((addr >> 28) & 7) != 2:
                    break
                entry = _read_block(addr, 256 * (1 + ((addr >> 24) & 3)))
                state = struct.unpack("<I", entry[20:24])[0]
                if state == 0:
                    key_len = struct.unpack("<I", entry[32:36])[0]
                    long_key = struct.unpack("<I", entry[36:40])[0]
                    if 0 < key_len <= 16384:
                        if long_key != 0:
                            raw_key = _read_block(long_key, key_len + 1)
                        elif key_len < len(entry) - 96:
                            raw_key = entry[96 : 96 + key_len + 1]
                        else:
                            raw_key = b""
                        if len(raw_key) == key_len + 1 and raw_key[key_len] == 0:
                            if _match_cache_key_bytes(raw_key[:key_len]):
                                return True
                addr = struct.unpack("<I", entry[4:8])[0]
        return False
    except PermissionError:
        raise
    except Exception:
        return False
    finally:
        for fobj in open_files.values():
            try:
                fobj.close()
            except Exception:
                pass


def _new_liteapp_cache_backup_dir(profile_dir: Path) -> Path:
    backup_root = profile_dir / _LITEAPP_CACHE_BACKUP_DIR
    backup_root.mkdir(parents=True, exist_ok=True)
    if not _is_real_dir(backup_root):
        raise ValueError(f"invalid cache backup root: {backup_root}")
    backup_dir = backup_root / f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    backup_dir.mkdir(parents=True, exist_ok=False)
    return backup_dir


def _backup_simple_cache_entry(entry_0: Path, profile_dir: Path) -> tuple[int, str | None]:
    prefix = entry_0.name[:-2]
    cache_data = entry_0.parent
    sources = []
    for suffix in ("_0", "_1", "_s"):
        target = cache_data / f"{prefix}{suffix}"
        try:
            st = os.lstat(target)
            if stat.S_ISREG(st.st_mode):
                sources.append(target)
        except FileNotFoundError:
            continue
    if not sources:
        return 0, None
    backup_dir = _new_liteapp_cache_backup_dir(profile_dir)
    moved = []
    try:
        for src in sources:
            dst = backup_dir / src.name
            os.rename(src, dst)
            moved.append((src, dst))
    except Exception:
        for src, dst in reversed(moved):
            try:
                if not src.exists():
                    os.rename(dst, src)
            except Exception:
                pass
        raise
    return len(moved), str(backup_dir)


def _backup_blockfile_cache_dir(cache_data: Path, profile_dir: Path) -> str:
    backup_dir = _new_liteapp_cache_backup_dir(profile_dir)
    os.rename(cache_data, backup_dir / "Cache_Data")
    return str(backup_dir)


def _get_wechat_profile_roots() -> list[Path]:
    roots = []
    if sys.platform == "darwin":
        roots.append(
            Path.home()
            / "Library"
            / "Containers"
            / "com.tencent.xinWeChat"
            / "Data"
            / "Documents"
            / "app_data"
            / "radium"
            / "web"
            / "profiles"
        )
    elif sys.platform == "win32":
        for env_key in ("APPDATA", "LOCALAPPDATA"):
            base = os.environ.get(env_key)
            if not base:
                continue
            roots.append(Path(base) / "Tencent" / "xwechat" / "radium" / "web" / "profiles")
            roots.append(Path(base) / "Tencent" / "WeChat" / "radium" / "web" / "profiles")
    deduped = []
    seen = set()
    for r in roots:
        key = str(r)
        if key not in seen:
            seen.add(key)
            deduped.append(r)
    return deduped


def prepare_channels_liteapp_cache(profile_roots=None) -> dict:
    """跨平台扫描并备份移走阻断注入的微信 LiteApp/视频号磁盘缓存，保留登录态与 Cookie。"""
    wechat_version = detect_wechat_version()
    roots = [Path(r) for r in profile_roots] if profile_roots is not None else _get_wechat_profile_roots()
    running = is_wechat_running()

    evicted = 0
    backup_dirs = []
    tcc_blocked = False
    errors = []

    if sys.platform == "win32" and running:
        has_existing_root = False
        for root in roots:
            try:
                if _is_real_dir(root):
                    has_existing_root = True
                    break
            except PermissionError:
                tcc_blocked = True
        if has_existing_root:
            return {
                "status": "deferred",
                "evicted": 0,
                "backup_dirs": [],
                "wechat_version": wechat_version,
                "message": "检测到微信正在运行，请先彻底退出微信（含托盘/后台进程），助手将在退出后自动清理旧版 LiteApp 缓存。",
            }

    for root in roots:
        try:
            if not _is_real_dir(root):
                continue
            profiles = list(root.iterdir())
        except PermissionError:
            tcc_blocked = True
            continue
        except Exception as ex:
            errors.append(str(ex))
            continue

        for prof in profiles:
            if prof.name == _LITEAPP_CACHE_BACKUP_DIR:
                continue
            try:
                if not _is_real_dir(prof):
                    continue
                cache_root = prof / "Cache"
                cache_data = cache_root / "Cache_Data"
                if not (_is_real_dir(cache_root) and _is_real_dir(cache_data)):
                    continue

                if _match_blockfile_cache_target(cache_data):
                    if running:
                        return {
                            "status": "deferred",
                            "evicted": evicted,
                            "backup_dirs": backup_dirs,
                            "wechat_version": wechat_version,
                            "message": "检测到微信正在运行且存在旧版 LiteApp 缓存，请先彻底退出微信（macOS 使用 Command+Q），助手将自动完成清理。",
                        }
                    bdir = _backup_blockfile_cache_dir(cache_data, prof)
                    backup_dirs.append(bdir)
                    evicted += 1
                    continue

                entries = list(cache_data.iterdir())
                for entry in entries:
                    if not (re.fullmatch(r"[0-9a-f]{16}_0", entry.name)):
                        continue
                    try:
                        st = os.lstat(entry)
                        if not stat.S_ISREG(st.st_mode):
                            continue
                    except FileNotFoundError:
                        continue
                    if _match_simple_cache_target(entry):
                        if running:
                            return {
                                "status": "deferred",
                                "evicted": evicted,
                                "backup_dirs": backup_dirs,
                                "wechat_version": wechat_version,
                                "message": "检测到微信正在运行且存在旧版 LiteApp 缓存，请先彻底退出微信（macOS 使用 Command+Q），助手将自动完成清理。",
                            }
                        cnt, bdir = _backup_simple_cache_entry(entry, prof)
                        if cnt:
                            evicted += cnt
                            if bdir:
                                backup_dirs.append(bdir)
            except PermissionError:
                tcc_blocked = True
            except Exception as ex:
                errors.append(str(ex))

        if not running and wechat_version and not tcc_blocked:
            try:
                marker_path = root / _LITEAPP_CACHE_VERSION_FILE
                marker_path.write_text(f"{wechat_version}\n", encoding="utf-8")
            except Exception:
                pass

    if evicted > 0:
        return {
            "status": "evicted",
            "evicted": evicted,
            "backup_dirs": backup_dirs,
            "wechat_version": wechat_version,
            "message": f"已自动备份移走 {evicted} 个旧版视频号/LiteApp 缓存条目，重新打开微信即可生效。",
        }
    if tcc_blocked:
        return {
            "status": "tcc_blocked",
            "evicted": 0,
            "backup_dirs": backup_dirs,
            "wechat_version": wechat_version,
            "message": (
                "macOS 系统沙盒保护（TCC）拦截了自动读取微信缓存目录。"
                "请先使用 Command+Q 退出微信，然后通过访达 (Finder) 按 Command+Shift+G 前往 "
                "~/Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data/radium 手动移走 cache 与 web/profiles。"
            ),
        }
    if errors:
        return {
            "status": "error",
            "evicted": 0,
            "backup_dirs": backup_dirs,
            "wechat_version": wechat_version,
            "message": "；".join(errors),
        }
    return {
        "status": "clean",
        "evicted": 0,
        "backup_dirs": backup_dirs,
        "wechat_version": wechat_version,
        "message": "未发现阻断注入的旧版 LiteApp 缓存。",
    }


def evict_windows_channels_cache_if_idle() -> int:
    """Windows 下若微信未运行，精准清理 Chromium Blockfile / Simple Cache 中过期的视频号/LiteApp 脚本缓存，保留登录凭证与 Cookie。"""
    if sys.platform != "win32" or is_wechat_running():
        return 0
    res = prepare_channels_liteapp_cache()
    return int(res.get("evicted", 0))


def _get_wechat_radium_roots() -> list[Path]:
    roots = []
    if sys.platform == "darwin":
        roots.append(
            Path.home()
            / "Library"
            / "Containers"
            / "com.tencent.xinWeChat"
            / "Data"
            / "Documents"
            / "app_data"
            / "radium"
        )
    elif sys.platform == "win32":
        for env_key in ("APPDATA", "LOCALAPPDATA"):
            base = os.environ.get(env_key)
            if not base:
                continue
            roots.append(Path(base) / "Tencent" / "xwechat" / "radium")
            roots.append(Path(base) / "Tencent" / "WeChat" / "radium")
    deduped = []
    seen = set()
    for r in roots:
        key = str(r)
        if key not in seen:
            seen.add(key)
            deduped.append(r)
    return deduped


def _engine_config_version_key(ver_name: str, cfg_path: Path):
    try:
        mtime = os.lstat(cfg_path).st_mtime
    except Exception:
        mtime = 0.0
    parts = [p for p in str(ver_name).strip().split(".") if p != ""]
    if parts and all(p.isdigit() for p in parts):
        return (1, tuple(int(p) for p in parts), mtime)
    return (0, (), mtime)


def _liteapp_config_backup_dir() -> Path:
    return Path(DATA_DIR) / "liteapp_config_backups"


def _liteapp_config_backup_path(cfg_path: Path) -> Path:
    digest = hashlib.sha256(str(cfg_path).encode("utf-8")).hexdigest()[:24]
    return _liteapp_config_backup_dir() / f"{digest}.json"


def _atomic_write_text(path: Path, text: str):
    tmp_path = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        tmp_path.write_text(text, encoding="utf-8")
        os.replace(tmp_path, path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def _discover_active_engine_configs(radium_roots=None) -> tuple[list[dict], bool, list[str]]:
    roots = [Path(r) for r in radium_roots] if radium_roots is not None else _get_wechat_radium_roots()
    active_entries = []
    seen_paths = set()
    tcc_blocked = False
    errors = []

    def _scan_packages_dir(packages_dir: Path):
        nonlocal tcc_blocked
        try:
            if not _is_real_dir(packages_dir):
                return
            pkg_dirs = list(packages_dir.iterdir())
        except PermissionError:
            tcc_blocked = True
            return
        except Exception as ex:
            errors.append(str(ex))
            return

        for pkg_dir in pkg_dirs:
            try:
                if not _is_real_dir(pkg_dir):
                    continue
                ec_dir = pkg_dir / "engineConfig"
                if not _is_real_dir(ec_dir):
                    continue
                candidates = []
                for ver_dir in ec_dir.iterdir():
                    if not _is_real_dir(ver_dir):
                        continue
                    for cfg_path in (ver_dir / "dist" / "engineConfig.json", ver_dir / "engineConfig.json"):
                        try:
                            st = os.lstat(cfg_path)
                        except FileNotFoundError:
                            continue
                        except PermissionError:
                            tcc_blocked = True
                            continue
                        if stat.S_ISREG(st.st_mode):
                            candidates.append((_engine_config_version_key(ver_dir.name, cfg_path), ver_dir.name, cfg_path))
                            break
                if not candidates:
                    continue
                candidates.sort(key=lambda item: item[0], reverse=True)
                _, best_ver, best_cfg = candidates[0]
                norm_key = str(best_cfg.resolve())
                if norm_key not in seen_paths:
                    seen_paths.add(norm_key)
                    active_entries.append({"path": best_cfg, "version": best_ver})
            except PermissionError:
                tcc_blocked = True
            except Exception as ex:
                errors.append(str(ex))

    for root in roots:
        try:
            if not _is_real_dir(root):
                continue
        except PermissionError:
            tcc_blocked = True
            continue
        except Exception as ex:
            errors.append(str(ex))
            continue

        users_dir = root / "users"
        try:
            if _is_real_dir(users_dir):
                for user_dir in users_dir.iterdir():
                    if not _is_real_dir(user_dir):
                        continue
                    _scan_packages_dir(user_dir / "xworker" / "liteapp" / "local" / "packages")
        except PermissionError:
            tcc_blocked = True
        except Exception as ex:
            errors.append(str(ex))

        _scan_packages_dir(root / "xworker" / "liteapp" / "local" / "packages")

    return active_entries, tcc_blocked, errors


def inspect_channels_liteapp_config(radium_roots=None) -> dict:
    """只读检测微信视频号 LiteApp engineConfig.json 灰度开关状态。"""
    wechat_running = is_wechat_running()
    wechat_version = detect_wechat_version()
    entries, tcc_blocked, errors = _discover_active_engine_configs(radium_roots=radium_roots)

    active_files = []
    enabled_count = 0
    has_backup = False

    for entry in entries:
        cfg_path = entry["path"]
        ver = entry["version"]
        hf = None
        hfl = None
        try:
            raw_text = cfg_path.read_text(encoding="utf-8-sig")
            parsed = json.loads(raw_text)
            if isinstance(parsed, dict):
                fs = parsed.get("featureSwitch")
                if isinstance(fs, dict):
                    if isinstance(fs.get("handleFinder"), bool):
                        hf = fs.get("handleFinder")
                    if isinstance(fs.get("handleFinderLive"), bool):
                        hfl = fs.get("handleFinderLive")
        except PermissionError:
            tcc_blocked = True
            continue
        except Exception as ex:
            errors.append(f"读取 {cfg_path} 失败: {ex}")
            continue

        bkp_exists = _liteapp_config_backup_path(cfg_path).is_file()
        if bkp_exists:
            has_backup = True
        if hf is True or hfl is True:
            enabled_count += 1
        active_files.append({
            "path": str(cfg_path),
            "version": ver,
            "handle_finder": hf,
            "handle_finder_live": hfl,
            "has_backup": bkp_exists,
        })

    if enabled_count > 0:
        status = "enabled"
        message = (
            f"检测到微信已启用视频号 LiteApp 灰度渲染（{enabled_count} 份生效配置中 handleFinder=true），"
            "页面流量将绕过代理导致无法注入下载/同步按钮。请先彻底退出微信，再点击「关闭 LiteApp 灰度」。"
        )
    elif active_files and all(f.get("handle_finder") is False for f in active_files):
        status = "disabled"
        message = "视频号 LiteApp 灰度渲染已关闭（handleFinder=false），可正常使用网页注入。"
    elif active_files:
        status = "unknown"
        message = (
            "检测到微信 engineConfig.json，但未显式设置布尔值 featureSwitch.handleFinder；"
            "无法确认 Web 兼容模式已生效。如打开视频号后仍无同步/下载按钮，请彻底退出微信后点击「关闭 LiteApp 灰度」。"
        )
    elif tcc_blocked:
        status = "tcc_blocked"
        message = (
            "macOS 系统沙盒保护（TCC）拦截了自动读取微信 engineConfig.json。"
            "请先使用 Command+Q 退出微信，然后通过访达 (Finder) 按 Command+Shift+G 前往 "
            "~/Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data/radium "
            "手动备份并将最新 engineConfig.json 中的 featureSwitch.handleFinder 改为 false。"
        )
    elif errors:
        status = "error"
        message = "；".join(errors)
    else:
        status = "not_found"
        message = "未检测到微信 LiteApp engineConfig.json（可能为旧版微信或尚未打开过视频号）。"

    return {
        "status": status,
        "wechat_running": wechat_running,
        "wechat_version": wechat_version,
        "active_files": active_files,
        "enabled_count": enabled_count,
        "has_backup": has_backup,
        "message": message,
    }


def patch_channels_liteapp_config(radium_roots=None, only_if_enabled: bool = False) -> dict:
    """将生效的微信 LiteApp engineConfig.json 中 handleFinder / handleFinderLive 设为 false，并备份原文件。"""
    info = inspect_channels_liteapp_config(radium_roots=radium_roots)
    status = info["status"]
    if status in ("not_found", "tcc_blocked", "error"):
        return {
            **info,
            "patched": 0,
            "backup_files": [],
        }

    targets = []
    for item in info["active_files"]:
        hf = item.get("handle_finder")
        hfl = item.get("handle_finder_live")
        if only_if_enabled:
            if hf is True or hfl is True:
                targets.append(item)
        else:
            if hf is not False or hfl is not False:
                targets.append(item)

    if not targets:
        if status == "unknown":
            return {
                **info,
                "patched": 0,
                "backup_files": [],
            }
        return {
            **info,
            "status": "already_disabled",
            "patched": 0,
            "backup_files": [],
            "message": "生效的 engineConfig.json 已处于关闭状态（handleFinder=false），无需重复修改。",
        }

    if is_wechat_running():
        hint = (
            "请先使用 Command+Q 彻底退出微信后再执行"
            if sys.platform == "darwin"
            else "请先在系统托盘右键彻底退出微信（含后台 WeChatAppEx / Weixin 进程）后再执行"
        )
        return {
            **info,
            "status": "deferred",
            "wechat_running": True,
            "patched": 0,
            "backup_files": [],
            "message": f"检测到微信正在运行，且视频号 LiteApp 灰度已开启（handleFinder=true）。{hint}。",
        }

    backup_dir = _liteapp_config_backup_dir()
    backup_dir.mkdir(parents=True, exist_ok=True)
    patched_paths = []
    backup_files = []
    tcc_blocked = False
    errors = []

    for item in targets:
        cfg_path = Path(item["path"])
        try:
            st = os.lstat(cfg_path)
            if not stat.S_ISREG(st.st_mode):
                continue
            raw_text = cfg_path.read_text(encoding="utf-8-sig")
            parsed = json.loads(raw_text)
            if not isinstance(parsed, dict):
                errors.append(f"配置文件格式异常: {cfg_path}")
                continue
            bkp_path = _liteapp_config_backup_path(cfg_path)
            if not bkp_path.exists():
                bkp_payload = {
                    "original_path": str(cfg_path),
                    "backup_time": time.time(),
                    "raw_content": raw_text,
                }
                _atomic_write_text(bkp_path, json.dumps(bkp_payload, ensure_ascii=False, indent=2) + "\n")
            fs = parsed.get("featureSwitch")
            if not isinstance(fs, dict):
                fs = {}
                parsed["featureSwitch"] = fs
            fs["handleFinder"] = False
            fs["handleFinderLive"] = False
            _atomic_write_text(cfg_path, json.dumps(parsed, ensure_ascii=False, indent=2) + "\n")
            patched_paths.append(str(cfg_path))
            backup_files.append(str(bkp_path))
        except PermissionError:
            tcc_blocked = True
        except Exception as ex:
            errors.append(f"修改 {cfg_path} 失败: {ex}")

    if tcc_blocked and not patched_paths:
        return {
            **info,
            "status": "tcc_blocked",
            "patched": 0,
            "backup_files": backup_files,
            "message": (
                "macOS 系统沙盒保护（TCC）拦截了修改微信 engineConfig.json。"
                "请先使用 Command+Q 退出微信，然后通过访达手动修改 featureSwitch.handleFinder 为 false。"
            ),
        }

    if errors and not patched_paths:
        return {
            **info,
            "status": "error",
            "patched": 0,
            "backup_files": backup_files,
            "message": "；".join(errors),
        }

    refreshed = inspect_channels_liteapp_config(radium_roots=radium_roots)
    return {
        **refreshed,
        "status": "patched",
        "patched": len(patched_paths),
        "patched_files": patched_paths,
        "backup_files": backup_files,
        "has_backup": True,
        "message": f"已关闭 {len(patched_paths)} 份微信 LiteApp 视频号灰度配置（handleFinder=false），原配置已备份。重新打开微信即可生效。",
    }


def restore_channels_liteapp_config(radium_roots=None) -> dict:
    """从独立备份目录恢复微信 LiteApp engineConfig.json 原始配置。"""
    if is_wechat_running():
        hint = (
            "请先使用 Command+Q 彻底退出微信后再恢复"
            if sys.platform == "darwin"
            else "请先彻底退出微信（含后台进程）后再恢复"
        )
        return {
            "status": "deferred",
            "wechat_running": True,
            "restored": 0,
            "message": f"检测到微信正在运行，{hint}。",
        }

    backup_dir = _liteapp_config_backup_dir()
    if not backup_dir.is_dir():
        return {
            "status": "no_backup",
            "wechat_running": False,
            "restored": 0,
            "has_backup": False,
            "message": "未找到可恢复的 engineConfig.json 备份。",
        }

    resolved_roots = [Path(r).resolve() for r in radium_roots] if radium_roots is not None else None
    restored_count = 0
    matched_backups = 0
    tcc_blocked = False
    errors = []

    for bkp_file in sorted(backup_dir.glob("*.json")):
        try:
            data = json.loads(bkp_file.read_text(encoding="utf-8"))
            orig_str = data.get("original_path")
            raw_content = data.get("raw_content")
            if not orig_str or raw_content is None:
                continue
            orig_path = Path(orig_str)
            if resolved_roots is not None:
                try:
                    orig_resolved = orig_path.resolve()
                except Exception:
                    orig_resolved = orig_path
                if not any(orig_resolved == rr or rr in orig_resolved.parents for rr in resolved_roots):
                    continue
            matched_backups += 1
            if not orig_path.parent.is_dir():
                continue
            if orig_path.exists():
                st = os.lstat(orig_path)
                if not stat.S_ISREG(st.st_mode):
                    continue
            _atomic_write_text(orig_path, raw_content)
            bkp_file.unlink()
            restored_count += 1
        except PermissionError:
            tcc_blocked = True
        except Exception as ex:
            errors.append(f"恢复失败: {ex}")

    if matched_backups == 0:
        return {
            "status": "no_backup",
            "wechat_running": False,
            "restored": 0,
            "has_backup": False,
            "message": "未找到可恢复的 engineConfig.json 备份。",
        }
    if tcc_blocked and restored_count == 0:
        return {
            "status": "tcc_blocked",
            "wechat_running": False,
            "restored": 0,
            "message": "macOS 系统沙盒保护（TCC）拦截了恢复 engineConfig.json，请手动还原。",
        }
    if errors and restored_count == 0:
        return {
            "status": "error",
            "wechat_running": False,
            "restored": 0,
            "message": "；".join(errors),
        }

    refreshed = inspect_channels_liteapp_config(radium_roots=radium_roots)
    return {
        **refreshed,
        "status": "restored",
        "restored": restored_count,
        "message": f"已恢复 {restored_count} 份微信 LiteApp engineConfig.json 原始配置。",
    }


@channels_bp.route("/liteapp-config", methods=["GET"])
def get_liteapp_config_status():
    """查询微信 LiteApp engineConfig.json 灰度开关状态"""
    return jsonify(inspect_channels_liteapp_config())


@channels_bp.route("/liteapp-config/disable", methods=["POST"])
def disable_liteapp_config():
    """关闭微信 LiteApp 视频号灰度开关（handleFinder=false）"""
    res = patch_channels_liteapp_config(only_if_enabled=False)
    if res.get("status") in ("patched", "already_disabled"):
        return jsonify(res)
    return jsonify({**res, "error": res.get("message") or "关闭 LiteApp 灰度失败"}), 400


@channels_bp.route("/liteapp-config/restore", methods=["POST"])
def restore_liteapp_config_route():
    """恢复微信 LiteApp engineConfig.json 原始备份"""
    res = restore_channels_liteapp_config()
    if res.get("status") == "restored":
        return jsonify(res)
    return jsonify({**res, "error": res.get("message") or "恢复 LiteApp 配置失败"}), 400


@channels_bp.route("/clear-cache", methods=["POST"])
def clear_wechat_cache():
    """清除微信视频号内置浏览器缓存（兼容 macOS 与 Windows 微信 3.x / 4.x）"""
    import shutil

    paths_to_delete = [
        # macOS paths
        os.path.expanduser("~/Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data/radium/web/profiles"),
        os.path.expanduser("~/Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data/radium/web/profiles_to_delete"),
        os.path.expanduser("~/Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data/radium/cache"),
        os.path.expanduser("~/Library/Containers/com.tencent.xinWeChat/Data/Library/Caches/profiles"),
        # Windows WeChat 3.x & 4.x (xwechat) paths
        os.path.expandvars(r"%APPDATA%\Tencent\WeChat\radium\web\profiles"),
        os.path.expandvars(r"%APPDATA%\Tencent\WeChat\radium\web\profiles_to_delete"),
        os.path.expandvars(r"%APPDATA%\Tencent\WeChat\radium\cache"),
        os.path.expandvars(r"%APPDATA%\Tencent\xwechat\radium\web\profiles"),
        os.path.expandvars(r"%APPDATA%\Tencent\xwechat\radium\web\profiles_to_delete"),
        os.path.expandvars(r"%APPDATA%\Tencent\xwechat\radium\cache"),
        os.path.expandvars(r"%LOCALAPPDATA%\Tencent\WeChat\radium\web\profiles"),
        os.path.expandvars(r"%LOCALAPPDATA%\Tencent\xwechat\radium\web\profiles"),
    ]

    if is_wechat_running():
        hint = "请使用 Command+Q 彻底退出微信后再重试！" if sys.platform == "darwin" else "请在系统托盘右键彻底退出微信（含 WeChatAppEx / Weixin 后台进程）后再重试！"
        return jsonify({
            "error": f"检测到微信桌面端（或内置浏览器进程）仍在运行，{hint}"
        }), 400

    deleted_count = 0
    tcc_blocked_paths = []
    errors = []

    for path in paths_to_delete:
        if not os.path.exists(path):
            continue
        try:
            try:
                os.listdir(path)
            except PermissionError:
                tcc_blocked_paths.append(path)
                continue

            shutil.rmtree(path, ignore_errors=True)
            if os.path.exists(path):
                for root, dirs, files in os.walk(path, topdown=False):
                    for name in files:
                        try:
                            os.remove(os.path.join(root, name))
                        except Exception:
                            pass
                    for name in dirs:
                        try:
                            os.rmdir(os.path.join(root, name))
                        except Exception:
                            pass
                try:
                    os.rmdir(path)
                except Exception:
                    pass

            if not os.path.exists(path):
                deleted_count += 1
            else:
                errors.append(f"部分文件可能被微信占用，无法完全删除: {path}")
        except PermissionError:
            tcc_blocked_paths.append(path)
        except Exception as e:
            errors.append(f"删除 {path} 失败: {str(e)}")

    if tcc_blocked_paths and sys.platform == "darwin":
        radium_dir = os.path.expanduser(
            "~/Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data/radium"
        )
        return jsonify({
            "error": (
                "macOS 系统沙盒保护（TCC）拦截了程序直接删除微信容器目录（Operation not permitted）。"
                "请先用 Command+Q 退出微信，然后通过访达 (Finder) 按 Command+Shift+G 前往 "
                "~/Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data/radium 手动移走 cache 与 web/profiles。"
            ),
            "status": "tcc_blocked",
            "code": "TCC_BLOCKED",
            "radium_dir": radium_dir,
        }), 400

    if errors:
        return jsonify({
            "error": "，".join(errors) + "。请先在电脑上【彻底退出微信】，然后再试一次！"
        }), 400

    return jsonify({
        "success": True,
        "message": f"已成功清除微信视频号浏览器缓存（清理 {deleted_count} 个目录）！请重启微信后再打开视频号页面。"
    })


@channels_bp.route("/open-radium-dir", methods=["POST"])
def open_wechat_radium_dir():
    """在访达 / 文件管理器中打开微信 radium 缓存与配置目录（绕过 TCC 手动操作用）。"""
    if sys.platform == "darwin":
        candidates = [
            os.path.expanduser("~/Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data/radium"),
            os.path.expanduser("~/Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data"),
            os.path.expanduser("~/Library/Containers/com.tencent.xinWeChat/Data"),
            os.path.expanduser("~/Library/Containers/com.tencent.xinWeChat"),
            os.path.expanduser("~/Library/Containers"),
        ]
        target = next((p for p in candidates if os.path.isdir(p)), "")
        if not target:
            return jsonify({"error": "未找到微信容器目录，请确认电脑已安装并登录过微信。"}), 404
        res = subprocess.run(["open", target], capture_output=True, text=True, check=False)
        if res.returncode != 0:
            detail = (res.stderr or res.stdout or "").strip()
            return jsonify({"error": f"无法打开访达目录: {detail or 'open 命令执行失败'}"}), 500
        return jsonify({
            "success": True,
            "path": target,
            "message": f"已在访达中打开目录：{target}",
        })

    if sys.platform == "win32":
        candidates = [
            os.path.expandvars(r"%APPDATA%\Tencent\xwechat\radium"),
            os.path.expandvars(r"%APPDATA%\Tencent\WeChat\radium"),
            os.path.expandvars(r"%LOCALAPPDATA%\Tencent\xwechat\radium"),
            os.path.expandvars(r"%LOCALAPPDATA%\Tencent\WeChat\radium"),
        ]
        target = next((p for p in candidates if os.path.isdir(p)), "")
        if not target:
            return jsonify({"error": "未找到微信 radium 目录。"}), 404
        subprocess.run(["explorer", target], check=False)
        return jsonify({
            "success": True,
            "path": target,
            "message": f"已在资源管理器中打开目录：{target}",
        })

    return jsonify({"error": "当前操作系统不支持自动打开微信缓存目录。"}), 400


@channels_bp.route("/open-privacy-settings", methods=["POST"])
def open_macos_privacy_settings():
    """打开 macOS「系统设置 → 隐私与安全性 → 完全磁盘访问权限」。"""
    if sys.platform != "darwin":
        return jsonify({"error": "仅 macOS 支持打开系统隐私与安全性设置"}), 400
    res = subprocess.run(
        ["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        return jsonify({
            "error": "打开系统设置失败，请手动前往「系统设置 → 隐私与安全性 → 完全磁盘访问权限」"
        }), 500
    return jsonify({
        "success": True,
        "message": "已打开「系统设置 → 隐私与安全性 → 完全磁盘访问权限」",
    })


import uuid
import threading

_download_tasks = {}
_download_tasks_lock = threading.Lock()


def _do_async_download_video(
    task_id,
    video_url,
    description,
    createtime,
    decrypt_key,
    author="",
    work_id="",
    use_folders=None,
    suffix="",
    item_kind="",
    files=None,
    bgm_url="",
):
    global _download_tasks

    settings = get_settings()
    base_download_dir = Path(settings.get("download_dir") or str(OUTPUT_DIR))
    channels_dir = base_download_dir / "channels"

    with _download_tasks_lock:
        task = _download_tasks.get(task_id)
        if not task:
            return
        cancel_event = task["cancel_event"]
        if cancel_event.is_set():
            task["status"] = "cancelled"
            return

    def _on_progress(pct, downloaded, total, speed):
        with _download_tasks_lock:
            if task_id in _download_tasks:
                _download_tasks[task_id]["progress"] = pct
                _download_tasks[task_id]["downloaded"] = downloaded
                _download_tasks[task_id]["total"] = total
                _download_tasks[task_id]["speed"] = speed

    try:
        filepath, _, skipped = _download_channel_asset(
            channels_dir=channels_dir,
            video_url=video_url,
            description=description,
            createtime=createtime,
            decrypt_key=decrypt_key,
            suffix=suffix,
            item_kind=item_kind,
            files=files,
            bgm_url=bgm_url,
            cancel_event=cancel_event,
            progress_cb=_on_progress,
            author=author,
            work_id=work_id,
            use_folders=use_folders,
        )
        result = {
            "path": str(filepath),
            "filename": filepath.name,
            "directory": str(filepath.parent),
        }
        if skipped:
            result["skipped"] = True
        with _download_tasks_lock:
            if task_id in _download_tasks:
                _download_tasks[task_id]["status"] = "success"
                _download_tasks[task_id]["progress"] = 100
                _download_tasks[task_id]["result"] = result
    except _DownloadCancelled:
        with _download_tasks_lock:
            if task_id in _download_tasks:
                _download_tasks[task_id]["status"] = "cancelled"
    except Exception as e:
        with _download_tasks_lock:
            if task_id in _download_tasks:
                _download_tasks[task_id]["status"] = "failed"
                _download_tasks[task_id]["error"] = str(e)


@channels_bp.route("/download/start", methods=["POST"])
def start_download_video_async():
    """开始异步下载视频/封面/音频/图文"""
    global _download_tasks
    data = request.get_json() or {}
    video_url = str(data.get("url") if data.get("url") is not None else "").strip()
    description = str(data.get("description") or data.get("filename") or "").strip()
    createtime = str(data.get("createtime") if data.get("createtime") is not None else "").strip()
    decrypt_key = data.get("decrypt_key") or data.get("key")
    suffix = str(data.get("suffix") or "").strip()
    item_kind = str(data.get("type") or "").strip()
    files = data.get("files") if isinstance(data.get("files"), list) else None
    bgm_url = str(data.get("bgm_url") or data.get("bgmUrl") or "").strip()
    author = str(data.get("author") or data.get("nickname") or "")
    work_id = data.get("work_id") or data.get("id") or ""
    use_folders = data["use_folders"] if isinstance(data.get("use_folders"), bool) else media_folders_enabled()

    if not video_url and not files:
        return jsonify({"error": "下载链接不能为空"}), 400

    task_id = str(uuid.uuid4())

    with _download_tasks_lock:
        if len(_download_tasks) > 200:
            keys_to_remove = [k for k, t in _download_tasks.items() if t["status"] in ("success", "failed", "cancelled")]
            for k in keys_to_remove[:50]:
                _download_tasks.pop(k, None)

        _download_tasks[task_id] = {
            "status": "downloading",
            "progress": 0,
            "cancel_event": threading.Event(),
            "error": None,
            "result": None
        }

    thread = threading.Thread(
        target=_do_async_download_video,
        args=(
            task_id,
            video_url,
            description,
            createtime,
            decrypt_key,
            author,
            work_id,
            use_folders,
            suffix,
            item_kind,
            files,
            bgm_url,
        ),
        daemon=True
    )
    thread.start()

    return jsonify({"success": True, "task_id": task_id})


@channels_bp.route("/download/status/<task_id>", methods=["GET"])
def get_async_download_status(task_id):
    """获取异步下载状态"""
    with _download_tasks_lock:
        task = _download_tasks.get(task_id)
        if not task:
            return jsonify({"error": "未找到指定的下载任务"}), 404
        
        return jsonify({
            "status": task["status"],
            "progress": task["progress"],
            "downloaded": task.get("downloaded", ""),
            "total": task.get("total", ""),
            "speed": task.get("speed", ""),
            "error": task["error"],
            "result": task["result"]
        })


@channels_bp.route("/download/cancel/<task_id>", methods=["POST"])
def cancel_async_download(task_id):
    """取消异步下载"""
    with _download_tasks_lock:
        task = _download_tasks.get(task_id)
        if not task:
            return jsonify({"error": "未找到指定的下载任务"}), 404
        
        task["cancel_event"].set()
        task["status"] = "cancelled"
        return jsonify({"success": True, "message": "下载已请求取消"})


@channels_bp.route("/sync-feed", methods=["POST"])
def sync_feed_endpoint():
    """在 Flask 主进程内持锁接收注入脚本同步的作者作品（避免跨进程并发写冲突）。"""
    payload = request.get_json() or {}
    username = payload.get("username")
    feeds = payload.get("feeds", [])
    try:
        from backend.mitm_proxy import save_synced_feeds
        save_synced_feeds(username, feeds)
        return jsonify({"code": 0, "success": True, "message": "Feeds synced successfully"})
    except Exception as ex:
        return jsonify({"success": False, "error": str(ex)}), 500


@channels_bp.route("/rss/<username>", methods=["GET"])
def get_author_rss(username):
    """按作者输出视频号 RSS 2.0 订阅源。"""
    username = urllib.parse.unquote(username or "")
    if not username:
        return jsonify({"error": "作者 ID 不能为空"}), 400

    with FEEDS_LOCK:
        favs = load_json(CHANNELS_FAVORITES_FILE, [])
        feeds_db = load_json(CHANNELS_FEEDS_FILE, {})
        items = list(feeds_db.get(username, []))
        author_meta = next((f for f in favs if isinstance(f, dict) and f.get("username") == username), {})

    nickname = (author_meta or {}).get("nickname") or (items[0].get("nickname") if items else "") or username
    items.sort(key=lambda x: int(x.get("createtime") or 0), reverse=True)

    xml_items = []
    for it in items[:50]:
        fid = str(it.get("id") or "")
        desc = it.get("description") or fid or "未命名作品"
        title_line = desc.splitlines()[0][:80]
        video_link = it.get("video_url_h265") or it.get("video_url_h264") or it.get("video_url") or ""
        cover = it.get("cover_url") or ""
        try:
            pub_ts = int(it.get("createtime") or 0)
        except Exception:
            pub_ts = 0
        pub_date = formatdate(pub_ts, usegmt=True) if pub_ts > 0 else formatdate(usegmt=True)
        body_html = ""
        if cover:
            body_html += f'<p><img src="{xml_escape(cover)}" alt="cover"/></p>'
        if video_link:
            body_html += f'<p><a href="{xml_escape(video_link)}">观看/下载视频</a></p>'
        body_html += f"<p>{xml_escape(desc)}</p>"
        body_html_safe = body_html.replace("]]>", "]]]]><![CDATA[>")
        xml_items.append(
            f"<item>"
            f"<title>{xml_escape(title_line)}</title>"
            f"<link>{xml_escape(video_link)}</link>"
            f"<guid isPermaLink=\"false\">{xml_escape(username)}:{xml_escape(fid)}</guid>"
            f"<pubDate>{xml_escape(pub_date)}</pubDate>"
            f"<description><![CDATA[{body_html_safe}]]></description>"
            f"</item>"
        )

    channel_link = f"https://channels.weixin.qq.com/web/pages/profile?username={urllib.parse.quote(username)}"
    rss_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0"><channel>'
        f"<title>{xml_escape(nickname)} - 微信视频号</title>"
        f"<link>{xml_escape(channel_link)}</link>"
        f"<description>{xml_escape(nickname)} 的视频号订阅源</description>"
        + "".join(xml_items)
        + "</channel></rss>"
    )
    return Response(rss_xml, mimetype="application/rss+xml; charset=utf-8")


# ── P0/P1: 精确去重、浏览捕获池、互动采集库、心跳诊断、批量导入与多格式导出 ──


def _pick_best_spec_url(base_url: str, spec_list, coding_format=None) -> str:
    if not base_url or not spec_list:
        return ""
    candidates = [s for s in spec_list if isinstance(s, dict) and s.get("fileFormat")]
    if coding_format is not None:
        candidates = [s for s in candidates if s.get("codingFormat") == coding_format]
    if not candidates:
        return ""
    best = max(
        candidates,
        key=lambda s: (
            int(s.get("levelOrder") or 0),
            int(s.get("videoBitrate") or s.get("bitrate") or 0),
            int(s.get("width") or 0) * int(s.get("height") or 0),
        ),
    )
    sep = "&" if "?" in base_url else "?"
    return f"{base_url}{sep}X-snsvideoflag={best['fileFormat']}"


def normalize_channel_feed_record(feed: dict, *, source: str = "browse") -> dict | None:
    """将原生微信视频号对象、WXU.format_feed 结果或同步条目统一规范为标准作品记录。"""
    if not isinstance(feed, dict):
        return None
    if feed.get("liveInfo") or feed.get("type") == "live":
        return None

    fid = str(feed.get("id") or feed.get("work_id") or "").strip()
    if not fid:
        return None

    obj_desc = feed.get("objectDesc") if isinstance(feed.get("objectDesc"), dict) else {}
    media_list = obj_desc.get("media") if isinstance(obj_desc.get("media"), list) else []
    media0 = media_list[0] if media_list and isinstance(media_list[0], dict) else {}
    contact = feed.get("contact") if isinstance(feed.get("contact"), dict) else {}

    media_type_code = obj_desc.get("mediaType")
    raw_type = str(feed.get("media_type") or feed.get("type") or "").lower()
    if raw_type == "picture" or media_type_code == 2:
        media_type = "picture"
    else:
        media_type = "video"

    description = (
        obj_desc.get("description")
        or feed.get("description")
        or feed.get("title")
        or ((obj_desc.get("flowCardDesc") or {}).get("cardDesc"))
        or ((obj_desc.get("finderNewlifeDesc") or {}).get("desc"))
        or ""
    )

    author = str(
        feed.get("author")
        or feed.get("nickname")
        or contact.get("nickname")
        or ""
    ).strip()
    username = str(
        feed.get("username")
        or contact.get("username")
        or contact.get("id")
        or ""
    ).strip()
    avatar_url = str(
        feed.get("avatar_url")
        or contact.get("headUrl")
        or contact.get("avatar_url")
        or ""
    ).strip()

    video_url = ""
    cover_url = str(feed.get("cover_url") or feed.get("coverUrl") or "").strip()
    decode_key = str(feed.get("decode_key") or feed.get("key") or "").strip()
    files = []
    bgm_url = str(feed.get("bgm_url") or "").strip()
    specs = feed.get("specs") if isinstance(feed.get("specs"), list) else []

    if media_type == "picture":
        raw_files = feed.get("files") if isinstance(feed.get("files"), list) else media_list
        for item in raw_files or []:
            if isinstance(item, str) and item.strip():
                files.append(item.strip())
            elif isinstance(item, dict) and item.get("url"):
                files.append(str(item.get("url") or "") + str(item.get("urlToken") or ""))
                if not cover_url:
                    cover_url = str(item.get("coverUrl") or item.get("thumbUrl") or item.get("url") or "").strip()
        if not bgm_url:
            if isinstance(feed.get("bgm"), dict):
                bgm_url = str(feed["bgm"].get("url") or "").strip()
            elif isinstance(obj_desc.get("musicInfo"), dict):
                bgm_url = str(obj_desc["musicInfo"].get("musicPlayUrl") or "").strip()
        if not files and not feed.get("video_url") and not feed.get("url"):
            return None
    else:
        if media0:
            video_url = str(media0.get("url") or "") + str(media0.get("urlToken") or "")
            if not cover_url:
                cover_url = str(media0.get("coverUrl") or media0.get("thumbUrl") or "").strip()
            if not decode_key:
                decode_key = str(media0.get("decodeKey") or "").strip()
        if not video_url:
            video_url = str(feed.get("video_url") or feed.get("url") or "").strip()

    raw_specs = media0.get("spec") if isinstance(media0.get("spec"), list) else (feed.get("spec") if isinstance(feed.get("spec"), list) else [])
    if not specs and raw_specs:
        specs = [
            {
                "file_format": s.get("fileFormat"),
                "width": s.get("width", 0),
                "height": s.get("height", 0),
                "bitrate": s.get("videoBitrate") or s.get("bitrate") or 0,
                "coding_format": s.get("codingFormat", 0),
                "level_order": s.get("levelOrder", 0),
            }
            for s in raw_specs
            if isinstance(s, dict) and s.get("fileFormat")
        ]

    video_url_h264 = str(feed.get("video_url_h264") or "").strip()
    video_url_h265 = str(feed.get("video_url_h265") or "").strip()
    if media_type == "video" and video_url and not (video_url_h264 and video_url_h265):
        if raw_specs:
            video_url_h265 = video_url_h265 or _pick_best_spec_url(video_url, raw_specs, coding_format=2) or _pick_best_spec_url(video_url, raw_specs) or video_url
            video_url_h264 = video_url_h264 or _pick_best_spec_url(video_url, raw_specs, coding_format=1) or _pick_best_spec_url(video_url, raw_specs) or video_url
        else:
            video_url_h264 = video_url_h264 or video_url
            video_url_h265 = video_url_h265 or video_url

    width = int(feed.get("width") or media0.get("width") or (specs[0].get("width") if specs else 0) or 0)
    height = int(feed.get("height") or media0.get("height") or (specs[0].get("height") if specs else 0) or 0)
    resolution = str(feed.get("resolution") or (f"{width}x{height}" if width > 0 and height > 0 else "")).strip()
    duration_ms = int(feed.get("duration_ms") or feed.get("duration") or media0.get("videoPlayLen") or 0)
    file_size = int(feed.get("file_size") or feed.get("size") or media0.get("fileSize") or 0)
    loc_obj = obj_desc.get("location") if isinstance(obj_desc.get("location"), dict) else {}
    location = str(feed.get("location") or loc_obj.get("poiName") or loc_obj.get("city") or "").strip()

    return {
        "id": fid,
        "media_type": media_type,
        "description": description,
        "author": author or username or "未知作者",
        "username": username,
        "avatar_url": avatar_url,
        "cover_url": cover_url,
        "video_url": video_url,
        "video_url_h264": video_url_h264,
        "video_url_h265": video_url_h265,
        "decode_key": decode_key,
        "createtime": str(feed.get("createtime") or "0"),
        "duration_ms": duration_ms,
        "width": width,
        "height": height,
        "resolution": resolution,
        "file_size": file_size,
        "location": location,
        "files": files,
        "bgm_url": bgm_url,
        "like_count": int(feed.get("like_count") or feed.get("likeCount") or 0),
        "comment_count": int(feed.get("comment_count") or feed.get("commentCount") or 0),
        "forward_count": int(feed.get("forward_count") or feed.get("forwardCount") or 0),
        "fav_count": int(feed.get("fav_count") or feed.get("favCount") or 0),
        "specs": specs,
        "source": str(feed.get("source") or source),
    }


def get_downloaded_work_ids() -> dict:
    """汇总已成功下载的视频号 work_id -> 本地文件路径映射，供前后端精确去重。"""
    from backend.media_output import _load_index, _path_index, _safe_recorded_path

    by_id = {}
    settings = get_settings()
    base_dir = Path(settings.get("download_dir") or str(OUTPUT_DIR))
    channels_dir = base_dir / "channels"
    try:
        idx = _load_index(_path_index(channels_dir, "channels"))
        for rec in idx.values():
            if not isinstance(rec, dict) or not rec.get("completed"):
                continue
            wid = str(rec.get("work_id") or "").strip()
            p = _safe_recorded_path(channels_dir, rec.get("path"))
            if wid and p is not None and p.exists():
                by_id[wid] = str(p)
    except Exception:
        pass

    with _HISTORY_LOCK:
        history = load_json(CHANNELS_HISTORY_FILE, [])
    for item in history if isinstance(history, list) else []:
        if not isinstance(item, dict):
            continue
        wid = str(item.get("work_id") or "").strip()
        p_str = str(item.get("path") or "").strip()
        if wid and p_str and wid not in by_id:
            if item.get("status", "success") == "success" and Path(p_str).exists():
                by_id[wid] = p_str

    return {"ids": list(by_id.keys()), "by_id": by_id}


@channels_bp.route("/downloaded-ids", methods=["GET"])
def get_downloaded_ids_route():
    """获取已下载的视频号 work_id 集合，用于精确去重"""
    return jsonify(get_downloaded_work_ids())


def record_browse_feed(feed_or_list, *, source: str = "browse", force: bool = False) -> int:
    """将微信侧浏览到的视频/图文记录到无感浏览捕获池（按 id 去重）。"""
    settings = get_settings()
    if not force and settings.get("channels_browse_capture") is False:
        return 0
    max_items = max(50, int(settings.get("channels_browse_max_items") or 500))
    items_in = feed_or_list if isinstance(feed_or_list, list) else [feed_or_list]

    normalized = []
    for raw in items_in:
        rec = normalize_channel_feed_record(raw, source=source)
        if rec:
            normalized.append(rec)
    if not normalized:
        return 0

    now_ts = int(time.time())
    with _BROWSE_LOCK:
        pool = load_json(CHANNELS_BROWSE_FILE, [])
        if not isinstance(pool, list):
            pool = []
        by_id = {str(x.get("id")): x for x in pool if isinstance(x, dict) and x.get("id")}
        for rec in normalized:
            fid = rec["id"]
            existing = by_id.get(fid)
            if existing:
                seen_count = int(existing.get("seen_count") or 1) + 1
                existing.update(rec)
                existing["seen_count"] = seen_count
                existing["seen_at"] = now_ts
            else:
                rec["seen_count"] = 1
                rec["seen_at"] = now_ts
                by_id[fid] = rec
        merged = sorted(by_id.values(), key=lambda x: int(x.get("seen_at") or 0), reverse=True)[:max_items]
        save_json(CHANNELS_BROWSE_FILE, merged)
    return len(normalized)


def _filter_feed_items(items: list, *, q: str = "", author: str = "", media_type: str = "") -> list:
    q_low = str(q or "").strip().lower()
    a_low = str(author or "").strip().lower()
    t_low = str(media_type or "").strip().lower()
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        if t_low and t_low != "all" and str(it.get("media_type") or "video").lower() != t_low:
            continue
        if a_low and a_low not in str(it.get("author") or "").lower() and a_low != str(it.get("username") or "").lower():
            continue
        if q_low:
            hay = f"{it.get('description', '')} {it.get('author', '')} {it.get('username', '')} {it.get('id', '')}".lower()
            if q_low not in hay:
                continue
        out.append(it)
    return out


@channels_bp.route("/browse-history", methods=["GET"])
def get_browse_history_route():
    """查询浏览捕获池记录"""
    q = request.args.get("q", "")
    author = request.args.get("author", "")
    media_type = request.args.get("media_type", "")
    limit = int(request.args.get("limit", 200) or 200)
    with _BROWSE_LOCK:
        pool = load_json(CHANNELS_BROWSE_FILE, [])
    filtered = _filter_feed_items(pool if isinstance(pool, list) else [], q=q, author=author, media_type=media_type)
    return jsonify({"total": len(pool) if isinstance(pool, list) else 0, "items": filtered[: max(1, limit)]})


@channels_bp.route("/browse-history", methods=["POST"])
def add_browse_history_route():
    """接收注入脚本上报的浏览记录"""
    payload = request.get_json() or {}
    feeds = payload.get("feeds") if isinstance(payload, dict) and isinstance(payload.get("feeds"), list) else payload
    count = record_browse_feed(feeds, source=str(payload.get("source") or "browse") if isinstance(payload, dict) else "browse")
    return jsonify({"code": 0, "success": True, "recorded": count})


@channels_bp.route("/browse-history", methods=["DELETE"])
def delete_browse_history_route():
    """删除单条/多条或清空浏览捕获池"""
    data = request.get_json(silent=True) or {}
    ids = set(str(x) for x in (data.get("ids") or []))
    single_id = request.args.get("id")
    if single_id:
        ids.add(str(single_id))
    with _BROWSE_LOCK:
        if not ids:
            save_json(CHANNELS_BROWSE_FILE, [])
            return jsonify({"success": True, "remaining": 0})
        pool = load_json(CHANNELS_BROWSE_FILE, [])
        kept = [x for x in (pool if isinstance(pool, list) else []) if str(x.get("id")) not in ids]
        save_json(CHANNELS_BROWSE_FILE, kept)
    return jsonify({"success": True, "remaining": len(kept)})


_VALID_COLLECTION_BUCKETS = ("liked", "collected", "play_history")


def sync_collection_feeds(bucket: str, feeds: list) -> dict:
    """将个人点赞/收藏/观看历史同步写入 channels_collections.json。"""
    if bucket not in _VALID_COLLECTION_BUCKETS:
        raise ValueError(f"不支持的采集分组: {bucket}")
    now_ts = int(time.time())
    normalized = []
    for raw in feeds or []:
        rec = normalize_channel_feed_record(raw, source=bucket)
        if rec:
            normalized.append(rec)

    added = 0
    with _COLLECTIONS_LOCK:
        db = load_json(CHANNELS_COLLECTIONS_FILE, {})
        if not isinstance(db, dict):
            db = {}
        cur = db.get(bucket)
        if not isinstance(cur, list):
            cur = []
        by_id = {str(x.get("id")): x for x in cur if isinstance(x, dict) and x.get("id")}
        for rec in normalized:
            fid = rec["id"]
            if fid in by_id:
                by_id[fid].update(rec)
                by_id[fid]["collected_at"] = by_id[fid].get("collected_at") or now_ts
            else:
                rec["collected_at"] = now_ts
                by_id[fid] = rec
                added += 1
        merged = sorted(by_id.values(), key=lambda x: int(x.get("createtime") or x.get("collected_at") or 0), reverse=True)
        db[bucket] = merged[:2000]
        save_json(CHANNELS_COLLECTIONS_FILE, db)
        counts = {b: len(db.get(b) or []) for b in _VALID_COLLECTION_BUCKETS}
    return {"bucket": bucket, "added": added, "total": len(merged), "counts": counts}


@channels_bp.route("/collections", methods=["GET"])
def get_collections_route():
    """查询我的点赞/收藏/观看历史采集库"""
    bucket = request.args.get("bucket", "liked")
    if bucket not in _VALID_COLLECTION_BUCKETS:
        return jsonify({"error": f"无效分组: {bucket}"}), 400
    q = request.args.get("q", "")
    media_type = request.args.get("media_type", "")
    with _COLLECTIONS_LOCK:
        db = load_json(CHANNELS_COLLECTIONS_FILE, {})
        if not isinstance(db, dict):
            db = {}
        counts = {b: len(db.get(b) or []) for b in _VALID_COLLECTION_BUCKETS}
        items = list(db.get(bucket) or [])
    filtered = _filter_feed_items(items, q=q, media_type=media_type)
    return jsonify({"bucket": bucket, "counts": counts, "items": filtered})


@channels_bp.route("/collections/sync", methods=["POST"])
def sync_collections_route():
    """接收注入脚本同步的点赞/收藏/观看历史"""
    payload = request.get_json() or {}
    bucket = str(payload.get("bucket") or "liked").strip()
    feeds = payload.get("feeds") or []
    try:
        res = sync_collection_feeds(bucket, feeds)
        return jsonify({"code": 0, "success": True, **res})
    except ValueError as ve:
        return jsonify({"error": str(ve)}), 400
    except Exception as ex:
        return jsonify({"error": str(ex)}), 500


@channels_bp.route("/collections", methods=["DELETE"])
def delete_collections_route():
    """删除或清空指定采集分组"""
    bucket = request.args.get("bucket") or (request.get_json(silent=True) or {}).get("bucket") or "liked"
    if bucket not in _VALID_COLLECTION_BUCKETS:
        return jsonify({"error": f"无效分组: {bucket}"}), 400
    data = request.get_json(silent=True) or {}
    ids = set(str(x) for x in (data.get("ids") or []))
    with _COLLECTIONS_LOCK:
        db = load_json(CHANNELS_COLLECTIONS_FILE, {})
        if not isinstance(db, dict):
            db = {}
        if not ids:
            db[bucket] = []
        else:
            db[bucket] = [x for x in (db.get(bucket) or []) if str(x.get("id")) not in ids]
        save_json(CHANNELS_COLLECTIONS_FILE, db)
        counts = {b: len(db.get(b) or []) for b in _VALID_COLLECTION_BUCKETS}
    return jsonify({"success": True, "bucket": bucket, "counts": counts})


def save_channels_heartbeat(payload: dict) -> dict:
    """持久化微信视频号注入页面发来的实时连接心跳。"""
    entry = {
        "ts": time.time(),
        "mode": str(payload.get("mode") or "web"),
        "page": str(payload.get("page") or ""),
        "url": str(payload.get("url") or "")[:300],
        "api_ready": bool(payload.get("api_ready")),
        "ready_apis": int(payload.get("ready_apis") or 0),
        "username": str(payload.get("username") or ""),
        "nickname": str(payload.get("nickname") or ""),
    }
    with _HEARTBEAT_LOCK:
        save_json(CHANNELS_HEARTBEAT_FILE, entry)
    return entry


def load_channels_heartbeat() -> dict:
    """读取最近一次微信视频号页面心跳，并计算连通状态。"""
    with _HEARTBEAT_LOCK:
        data = load_json(CHANNELS_HEARTBEAT_FILE, {})
    if not isinstance(data, dict) or not data.get("ts"):
        return {"connected": False, "age_sec": None, "mode": "", "page": "", "api_ready": False, "ready_apis": 0}
    age_sec = max(0, int(time.time() - float(data["ts"])))
    return {
        **data,
        "age_sec": age_sec,
        "connected": age_sec <= 45,
    }


@channels_bp.route("/heartbeat", methods=["POST"])
def post_channels_heartbeat():
    """接收注入脚本心跳上报"""
    payload = request.get_json(silent=True) or {}
    entry = save_channels_heartbeat(payload)
    return jsonify({"code": 0, "success": True, "heartbeat": entry})


@channels_bp.route("/diagnostics", methods=["GET"])
def get_channels_diagnostics():
    """返回视频号端到端链路诊断状态（代理/证书/VPN链/微信进程/LiteApp灰度/页面心跳/队列概览）"""
    from backend.mitm_proxy import CA_CERT_PATH, ProxyManager, check_cert_trusted
    from backend.channels_queue import get_channels_queue

    manager = ProxyManager.get_instance()
    up_proxy = getattr(manager, "upstream_proxy", None)
    payload = {
        "proxy_running": manager.running,
        "proxy_port": manager.port,
        "proxy_mode": _effective_proxy_mode(manager),
        "configured_proxy_mode": _get_configured_proxy_mode(),
        "upstream_proxy": up_proxy if isinstance(up_proxy, str) else "",
        "cert_installed": check_cert_trusted(),
        "cert_path": str(CA_CERT_PATH),
        "wechat_running": is_wechat_running(),
        "wechat_version": detect_wechat_version(),
        "cache_cleanup": getattr(manager, "last_cache_cleanup", None),
        "heartbeat": load_channels_heartbeat(),
        "queue_summary": get_channels_queue().list_state().get("summary", {}),
    }
    try:
        payload["liteapp_config"] = inspect_channels_liteapp_config()
    except Exception as ex:
        payload["liteapp_config"] = {"status": "error", "message": str(ex)}
    return jsonify(payload)


def _extract_all_channels_urls(text: str) -> list[str]:
    found = re.findall(
        r"https?://(?:weixin\.qq\.com/sph/[A-Za-z0-9_-]+|channels\.weixin\.qq\.com/[^\s\"'<>，。！？]+)",
        str(text or ""),
    )
    deduped = []
    seen = set()
    for u in found:
        clean_u = u.rstrip(".,;:!?，。；：！？")
        if clean_u not in seen:
            seen.add(clean_u)
            deduped.append(clean_u)
    return deduped


@channels_bp.route("/batch-parse", methods=["POST"])
def batch_parse_channels():
    """批量解析视频号分享链接，或直接解析标准/nobiyou JSON 视频导入清单。"""
    data = request.get_json() or {}
    # 1. 支持直接 JSON 清单导入（标准数组或 {"videos": [...]}）
    raw_items = data.get("items")
    if isinstance(raw_items, dict) and isinstance(raw_items.get("videos"), list):
        raw_items = raw_items["videos"]
    if isinstance(raw_items, list):
        normalized = []
        for it in raw_items:
            if not isinstance(it, dict):
                continue
            url = str(it.get("url") or it.get("video_url") or "").strip()
            if not url:
                continue
            normalized.append({
                "work_id": str(it.get("id") or it.get("work_id") or ""),
                "url": url,
                "title": str(it.get("title") or it.get("description") or "未命名视频"),
                "author": str(it.get("authorName") or it.get("author") or it.get("nickname") or ""),
                "decrypt_key": str(it.get("key") or it.get("decrypt_key") or ""),
                "createtime": str(it.get("createtime") or ""),
                "cover_url": str(it.get("coverUrl") or it.get("cover_url") or ""),
            })
        return jsonify({"mode": "json", "results": [{"ok": True, "item": it} for it in normalized], "ok_count": len(normalized), "fail_count": 0})

    # 2. 批量分享链接解析
    urls = []
    if isinstance(data.get("links"), list):
        for l in data["links"]:
            urls.extend(_extract_all_channels_urls(str(l)))
    if data.get("text"):
        urls.extend(_extract_all_channels_urls(str(data["text"])))

    deduped = []
    seen = set()
    for u in urls:
        if u not in seen:
            seen.add(u)
            deduped.append(u)

    if not deduped:
        return jsonify({"error": "未在输入中检测到有效的视频号分享链接"}), 400

    results = []
    ok_count = 0
    fail_count = 0
    for u in deduped[:30]:
        res, err = _resolve_channels_share_profile(u)
        if res and isinstance(res.get("data"), dict) and res["data"].get("feedInfo"):
            fi = res["data"]["feedInfo"]
            ai = res["data"].get("authorInfo") or {}
            best_url = fi.get("videoUrl") or (fi.get("h265VideoInfo") or {}).get("videoUrl") or (fi.get("h264VideoInfo") or {}).get("videoUrl") or ""
            ok_count += 1
            results.append({
                "ok": True,
                "share_url": u,
                "item": {
                    "work_id": str(fi.get("id") or ""),
                    "url": best_url,
                    "video_url": fi.get("videoUrl") or "",
                    "video_url_h264": (fi.get("h264VideoInfo") or {}).get("videoUrl") or "",
                    "video_url_h265": (fi.get("h265VideoInfo") or {}).get("videoUrl") or "",
                    "title": fi.get("description") or "未命名视频",
                    "author": ai.get("nickname") or "",
                    "createtime": str(fi.get("createtime") or ""),
                    "cover_url": fi.get("coverUrl") or "",
                    "decrypt_key": str(fi.get("decodeKey") or (fi.get("media") or {}).get("decodeKey") or ""),
                },
            })
        else:
            fail_count += 1
            results.append({"ok": False, "share_url": u, "error": err or "解析失败"})

    return jsonify({"mode": "links", "results": results, "ok_count": ok_count, "fail_count": fail_count})


@channels_bp.route("/export", methods=["POST"])
def export_channels_data():
    """多格式导出（CSV/JSON/TXT/Markdown），支持作者作品、浏览捕获、下载历史、互动采集库及失败队列。"""
    data = request.get_json() or {}
    scope = str(data.get("scope") or "author").strip()
    fmt = str(data.get("format") or "csv").strip().lower()
    username = str(data.get("username") or "").strip()
    bucket = str(data.get("bucket") or "liked").strip()
    filter_ids = set(str(x) for x in (data.get("ids") or []))

    rows = []
    filename_prefix = f"channels_{scope}"

    if scope == "author":
        with FEEDS_LOCK:
            feeds_db = load_json(CHANNELS_FEEDS_FILE, {})
        items = list(feeds_db.get(username, [])) if username else []
        for it in items:
            if filter_ids and str(it.get("id")) not in filter_ids:
                continue
            rows.append({
                "id": it.get("id", ""),
                "author": it.get("nickname") or username,
                "title": it.get("description") or "",
                "media_type": it.get("media_type") or "video",
                "createtime": it.get("createtime") or "",
                "resolution": it.get("resolution") or "",
                "duration_ms": it.get("duration_ms") or 0,
                "like_count": it.get("like_count") or 0,
                "comment_count": it.get("comment_count") or 0,
                "fav_count": it.get("fav_count") or 0,
                "url": it.get("video_url_h265") or it.get("video_url_h264") or it.get("video_url") or "",
                "cover_url": it.get("cover_url") or "",
                "key": it.get("decode_key") or "",
            })
    elif scope == "browse":
        with _BROWSE_LOCK:
            pool = load_json(CHANNELS_BROWSE_FILE, [])
        for it in pool if isinstance(pool, list) else []:
            if filter_ids and str(it.get("id")) not in filter_ids:
                continue
            rows.append({
                "id": it.get("id", ""),
                "author": it.get("author") or "",
                "title": it.get("description") or "",
                "media_type": it.get("media_type") or "video",
                "createtime": it.get("createtime") or "",
                "resolution": it.get("resolution") or "",
                "duration_ms": it.get("duration_ms") or 0,
                "like_count": it.get("like_count") or 0,
                "comment_count": it.get("comment_count") or 0,
                "fav_count": it.get("fav_count") or 0,
                "url": it.get("video_url_h265") or it.get("video_url_h264") or it.get("video_url") or "",
                "cover_url": it.get("cover_url") or "",
                "key": it.get("decode_key") or "",
            })
    elif scope == "collections":
        with _COLLECTIONS_LOCK:
            db = load_json(CHANNELS_COLLECTIONS_FILE, {})
        for it in (db.get(bucket) or []) if isinstance(db, dict) else []:
            if filter_ids and str(it.get("id")) not in filter_ids:
                continue
            rows.append({
                "id": it.get("id", ""),
                "author": it.get("author") or "",
                "title": it.get("description") or "",
                "media_type": it.get("media_type") or "video",
                "createtime": it.get("createtime") or "",
                "resolution": it.get("resolution") or "",
                "duration_ms": it.get("duration_ms") or 0,
                "like_count": it.get("like_count") or 0,
                "comment_count": it.get("comment_count") or 0,
                "fav_count": it.get("fav_count") or 0,
                "url": it.get("video_url_h265") or it.get("video_url_h264") or it.get("video_url") or "",
                "cover_url": it.get("cover_url") or "",
                "key": it.get("decode_key") or "",
            })
    elif scope == "history":
        with _HISTORY_LOCK:
            hist = load_json(CHANNELS_HISTORY_FILE, [])
        for it in hist if isinstance(hist, list) else []:
            rows.append({
                "id": it.get("work_id") or "",
                "author": it.get("author") or "",
                "title": it.get("title") or "",
                "media_type": it.get("type") or "",
                "size": it.get("size") or "",
                "time": it.get("time") or "",
                "path": it.get("path") or "",
                "resolution": it.get("resolution") or "",
            })
    elif scope == "queue_failed":
        from backend.channels_queue import get_channels_queue
        rows = get_channels_queue().export_failed()
    else:
        return jsonify({"error": f"不支持的导出范围: {scope}"}), 400

    if fmt == "json":
        body = json.dumps(rows, ensure_ascii=False, indent=2)
        mime = "application/json; charset=utf-8"
        ext = "json"
    elif fmt == "txt":
        lines = []
        for r in rows:
            u = r.get("url") or r.get("path") or ""
            if u:
                lines.append(u)
        body = "\n".join(lines) + ("\n" if lines else "")
        mime = "text/plain; charset=utf-8"
        ext = "txt"
    elif fmt == "md":
        md_lines = [f"# 视频号导出 ({scope})", ""]
        for i, r in enumerate(rows, 1):
            title = str(r.get("title") or r.get("id") or f"作品 {i}").replace("\n", " ")
            author = r.get("author") or ""
            url = r.get("url") or r.get("path") or ""
            md_lines.append(f"{i}. **{title}**" + (f" — {author}" if author else ""))
            if url:
                md_lines.append(f"   - 链接/路径: `{url}`")
        body = "\n".join(md_lines) + "\n"
        mime = "text/markdown; charset=utf-8"
        ext = "md"
    else:
        # CSV with UTF-8 BOM for seamless Excel open on Windows/macOS
        buf = io.StringIO()
        buf.write("\ufeff")
        fieldnames = list(rows[0].keys()) if rows else ["id", "author", "title", "url"]
        writer = csv.DictWriter(buf, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r.get(k, "") for k in fieldnames})
        body = buf.getvalue()
        mime = "text/csv; charset=utf-8"
        ext = "csv"

    return Response(
        body.encode("utf-8"),
        mimetype=mime,
        headers={"Content-Disposition": f'attachment; filename="{filename_prefix}.{ext}"'},
    )


# ── Persistent Concurrent Download Queue Endpoints ───────────────────────


@channels_bp.route("/queue", methods=["GET"])
def get_channels_queue_route():
    from backend.channels_queue import get_channels_queue
    status_filter = request.args.get("status")
    return jsonify(get_channels_queue().list_state(status=status_filter))


@channels_bp.route("/queue/enqueue", methods=["POST"])
def enqueue_channels_queue_route():
    from backend.channels_queue import get_channels_queue
    payload = request.get_json() or {}
    items = payload.get("items") if isinstance(payload, dict) and isinstance(payload.get("items"), list) else (
        payload if isinstance(payload, list) else ([payload] if isinstance(payload, dict) and (payload.get("url") or payload.get("files")) else [])
    )
    force = bool(payload.get("force")) if isinstance(payload, dict) else False
    if not items:
        return jsonify({"error": "队列任务不能为空"}), 400
    res = get_channels_queue().enqueue(items, force=force)
    return jsonify({"code": 0, "success": True, **res})


@channels_bp.route("/queue/concurrency", methods=["POST"])
def set_channels_queue_concurrency_route():
    from backend.channels_queue import get_channels_queue
    payload = request.get_json() or {}
    try:
        val = int(payload.get("concurrency", 2))
    except Exception:
        val = 2
    applied = get_channels_queue().set_concurrency(val)
    return jsonify({"success": True, "concurrency": applied})


@channels_bp.route("/queue/pause/<task_id>", methods=["POST"])
def pause_channels_queue_task_route(task_id):
    from backend.channels_queue import get_channels_queue
    if not get_channels_queue().pause_task(task_id):
        return jsonify({"error": "未找到任务"}), 404
    return jsonify({"success": True})


@channels_bp.route("/queue/resume/<task_id>", methods=["POST"])
def resume_channels_queue_task_route(task_id):
    from backend.channels_queue import get_channels_queue
    if not get_channels_queue().resume_task(task_id):
        return jsonify({"error": "未找到任务"}), 404
    return jsonify({"success": True})


@channels_bp.route("/queue/cancel/<task_id>", methods=["POST"])
def cancel_channels_queue_task_route(task_id):
    from backend.channels_queue import get_channels_queue
    if not get_channels_queue().cancel_task(task_id):
        return jsonify({"error": "未找到任务"}), 404
    return jsonify({"success": True})


@channels_bp.route("/queue/retry/<task_id>", methods=["POST"])
def retry_channels_queue_task_route(task_id):
    from backend.channels_queue import get_channels_queue
    if not get_channels_queue().retry_task(task_id):
        return jsonify({"error": "未找到任务"}), 404
    return jsonify({"success": True})


@channels_bp.route("/queue/<task_id>", methods=["DELETE"])
def delete_channels_queue_task_route(task_id):
    from backend.channels_queue import get_channels_queue
    if not get_channels_queue().delete_task(task_id):
        return jsonify({"error": "未找到任务"}), 404
    return jsonify({"success": True})


@channels_bp.route("/queue/pause-all", methods=["POST"])
def pause_all_channels_queue_route():
    from backend.channels_queue import get_channels_queue
    return jsonify({"success": True, **get_channels_queue().pause_all()})


@channels_bp.route("/queue/resume-all", methods=["POST"])
def resume_all_channels_queue_route():
    from backend.channels_queue import get_channels_queue
    return jsonify({"success": True, **get_channels_queue().resume_all()})


@channels_bp.route("/queue/retry-failed", methods=["POST"])
def retry_failed_channels_queue_route():
    from backend.channels_queue import get_channels_queue
    return jsonify({"success": True, **get_channels_queue().retry_all_failed()})


@channels_bp.route("/queue/clear-finished", methods=["POST"])
def clear_finished_channels_queue_route():
    from backend.channels_queue import get_channels_queue
    return jsonify({"success": True, **get_channels_queue().clear_finished()})


@channels_bp.route("/queue/export-failed", methods=["GET"])
def export_failed_channels_queue_route():
    from backend.channels_queue import get_channels_queue
    return jsonify({"items": get_channels_queue().export_failed()})

