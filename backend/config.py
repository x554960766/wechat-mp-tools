"""
全局配置管理模块
管理应用设置、数据目录路径、下载参数等
"""

import sys
import json
import os
import re
import tempfile
import time
import random
import string
import threading
from pathlib import Path

from backend.runtime import app_dir

# ── 版本号 ────────────────────────────────────────────────
APP_VERSION = "2.5.0"

# ── 路径配置 ──────────────────────────────────────────────
SCRIPT_DIR = app_dir()
DATA_DIR = SCRIPT_DIR / "data"
OUTPUT_DIR = DATA_DIR / "articles_full"
CONFIG_FILE = DATA_DIR / "wechat_mp_config.json"
ACCOUNTS_FILE = DATA_DIR / "accounts.json"
PROXY_CONFIG_FILE = DATA_DIR / "proxy_config.json"
ACCOUNT_POOL_FILE = DATA_DIR / "account_pool.json"
APP_SETTINGS_FILE = DATA_DIR / "app_settings.json"
DOWNLOAD_HISTORY_FILE = DATA_DIR / "download_history.json"

# ── 微信 API 配置 ─────────────────────────────────────────
BASE_URL = "https://mp.weixin.qq.com"
WEREAD_PLATFORM_URL = "https://weread.111965.xyz"
DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/120.0.0.0 Safari/537.36",
    "Referer": f"{BASE_URL}/",
    "Origin": BASE_URL,
    "Accept": "application/json, text/plain, */*",
}

# ── 默认应用设置 ──────────────────────────────────────────
DEFAULT_SETTINGS = {
    "save_media_text": False,
    "media_use_folders": False,
    "media_bili_subtitle": False,
    "media_bili_danmaku": False,
    "media_bili_poster": False,
    "save_xhs_html": False,
    "save_douyin_bgm": True,
    "channels_filename_template": "",
    "channels_download_concurrency": 2,
    "channels_download_retries": 3,
    "channels_browse_capture": True,
    "channels_browse_max_items": 500,
    "download_dir": str(OUTPUT_DIR),
    "page_size": 10,
    "max_articles": 50,
    "max_retries": 3,
    "request_delay": 0.8,
    "concurrent_downloads": 1,
    "auto_save_images": True,
    "auto_save_videos": True,
    "save_markdown": True,
    "save_pdf": True,
    "device_id": "公众号_caiji100",
    "rss_start_hour": 0,
    "rss_start_minute": 0,
    "rss_end_hour": 24,
    "rss_end_minute": 0,
    "rss_interval_schedules_enabled": False,
    "rss_interval_schedules": [],
    "rss_upload_enabled": False,
    "rss_upload_url": "",
    # RSS 输出：单次条数上限（0 = 不限制，保持桌面版原有行为）、缓存秒数、
    # 访问令牌（留空不鉴权）、对外地址
    "rss_max_items": 0,
    "rss_cache_ttl": 300,
    "rss_token": "",
    "rss_base_url": "",
    "rss_local_avatar": True,
    "rss_avatar_from_article": True,
    "admin_password": os.environ.get("ADMIN_PASSWORD", ""),
    "weread_platform_url": WEREAD_PLATFORM_URL,
    # ── 数据库配置 ──────────────────────────────────────────
    "db_type": os.environ.get("DB_TYPE", "sqlite"),  # "sqlite", "mysql", "json"
    "db_sqlite_path": os.environ.get("DB_SQLITE_PATH", str(DATA_DIR / "wechat_tools.db")),
    "db_host": os.environ.get("DB_HOST", "127.0.0.1"),
    "db_port": int(os.environ.get("DB_PORT", 3306)),
    "db_user": os.environ.get("DB_USER", "root"),
    "db_password": os.environ.get("DB_PASSWORD", ""),
    "db_name": os.environ.get("DB_NAME", "wechat_tools"),
}


def ensure_dirs():
    """确保必要的目录存在并初始化底层数据库"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    try:
        from backend.db import init_db
        init_db()
    except Exception:
        pass


def load_json(filepath: Path, default=None):
    """安全地加载 JSON 文件（兼容 Windows BOM 头部与非法字符）"""
    if default is None:
        default = {}
    try:
        if filepath.exists():
            content = filepath.read_bytes().decode("utf-8-sig", errors="replace")
            return json.loads(content)
    except Exception:
        pass
    return default


def save_json(filepath: Path, data):
    """安全地原子保存 JSON 文件（防止并发读写损坏或断电截断）"""
    filepath.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(data, ensure_ascii=False, indent=2)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            errors="replace",
            dir=str(filepath.parent),
            prefix=f".{filepath.name}.",
            suffix=".tmp",
            delete=False,
        ) as f:
            tmp_path = f.name
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, filepath)
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def get_settings() -> dict:
    """获取应用设置"""
    settings = load_json(APP_SETTINGS_FILE, DEFAULT_SETTINGS.copy())
    # 兼容老版本 B 站弹幕/字幕配置键，防止升级后静默失效
    if "media_bili_danmaku" not in settings and "bili_download_danmaku" in settings:
        settings["media_bili_danmaku"] = bool(settings["bili_download_danmaku"])
    if "media_bili_subtitle" not in settings and "bili_download_subtitle" in settings:
        settings["media_bili_subtitle"] = bool(settings["bili_download_subtitle"])
    # 合并默认值（防止缺少新增的配置项）
    for key, val in DEFAULT_SETTINGS.items():
        if key not in settings:
            settings[key] = val

    # 容器/环境变量支持：若设置文件中为空，自动回退到环境变量
    for s_key, env_key in [
        ("rss_base_url", "RSS_BASE_URL"),
        ("rss_token", "RSS_TOKEN"),
        ("admin_password", "ADMIN_PASSWORD"),
    ]:
        if not settings.get(s_key) and os.environ.get(env_key):
            settings[s_key] = os.environ.get(env_key, "").strip()

    # 容器/迁移场景：设置里记的是另一台机器的绝对路径（比如桌面版的
    # /Users/xxx/data/articles_full 或 Windows 的 D:\...），在当前环境根本不存在，会导致下载失败。
    # 这种情况下回落到环境变量 DOWNLOAD_DIR 或容器默认 OUTPUT_DIR，不改写用户的设置文件。
    env_dir = os.environ.get("DOWNLOAD_DIR", "").strip()
    in_docker = os.path.exists("/.dockerenv")
    if env_dir or in_docker:
        current = str(settings.get("download_dir") or "")
        is_windows_drive = os.name != "nt" and bool(re.match(r"^[A-Za-z]:[\\/]", current))
        try:
            current_ok = bool(current) and not is_windows_drive and Path(current).exists()
        except OSError:
            current_ok = False
        if not current_ok:
            settings["download_dir"] = env_dir or str(OUTPUT_DIR)
    return settings


def save_settings(settings: dict):
    """保存应用设置"""
    save_json(APP_SETTINGS_FILE, settings)


# ── 代理管理器全局状态管理 ────────────────────────────────────
_proxy_states = {}                  # 代理节点状态, key: raw_host, val: {"failures": 0, "last_used": 0.0, "cooldown_until": 0.0}
_resolved_to_template_map = {}      # 动态子域名映射回模板, key: resolved_url, val: raw_host
_wildcard_host_cache = {}           # 通配符子域名短时复用缓存 (30s)，key: raw_host, val: (expire_at, actual_host)
_proxy_lock = threading.Lock()


def get_random_subdomain() -> str:
    """生成 8 位随机字符作为 Cloudflare 等通配符代理的子域名"""
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=8))


def get_proxy_config() -> dict:
    """获取代理配置 (如果为空则自动添加用户提供的 6 个优质代理)"""
    default = {
        "enabled": False,
        "type": "http",        # http / https / socks5
        "host": "",
        "port": "",
        "username": "",
        "password": "",
        "proxy_list": [],      # 代理池列表
        "rotation": False,     # 是否启用轮换
    }
    
    # 默认种子代理池 (用户提供的 6 个 CDN 代理)
    default_proxies = [
        {"type": "http", "host": "*.worker-proxy.asia", "port": "443", "username": "", "password": "", "label": "Worker Proxy Asia"},
        {"type": "http", "host": "*.net-proxy.asia", "port": "443", "username": "", "password": "", "label": "Net Proxy Asia"},
        {"type": "http", "host": "*.1235566.space", "port": "443", "username": "", "password": "", "label": "Space Proxy"},
        {"type": "http", "host": "*.worker-proxy.shop", "port": "443", "username": "", "password": "", "label": "Worker Proxy Shop"},
        {"type": "http", "host": "*.worker-proxys.cyou", "port": "443", "username": "", "password": "", "label": "Worker Proxys Cyou"},
        {"type": "http", "host": "*.worker-proxy.cyou", "port": "443", "username": "", "password": "", "label": "Worker Proxy Cyou"},
    ]
    
    config = load_json(PROXY_CONFIG_FILE, default)
    for key, val in default.items():
        if key not in config:
            config[key] = val
            
    # 如果代理池列表为空，自动写入用户代理节点并开启轮换
    if not config.get("proxy_list"):
        config["proxy_list"] = default_proxies
        config["rotation"] = True
        config["enabled"] = False  # 默认关闭代理功能，避免没有正确配置前导致网络请求失败
        save_proxy_config(config)
        
    return config


def save_proxy_config(config: dict):
    """保存代理配置"""
    save_json(PROXY_CONFIG_FILE, config)


def get_proxy_url(config: dict = None) -> str | None:
    """根据代理配置生成代理 URL (支持智能多代理池轮换及自动负载均衡与故障转移)"""
    if config is None:
        config = get_proxy_config()
    if not config.get("enabled"):
        return None

    current_time = time.time()

    # 1. 启用代理池轮换模式
    if config.get("rotation") and config.get("proxy_list"):
        pool = config["proxy_list"]
        valid_nodes = [node for node in pool if node.get("host")]
        
        if not valid_nodes:
            return None

        with _proxy_lock:
            active_nodes = []
            cooldown_nodes = []
            
            for node in valid_nodes:
                host = node["host"]
                state = _proxy_states.get(host)
                if not state:
                    state = {"failures": 0, "last_used": 0.0, "cooldown_until": 0.0}
                    _proxy_states[host] = state
                
                # 检查连续失败 5 次进入 10 分钟冷却期 (600秒)
                if state["cooldown_until"] > current_time:
                    cooldown_nodes.append((node, state))
                else:
                    active_nodes.append((node, state))
            
            if active_nodes:
                # 自动轮询选择最优节点：按最少失败次数 + 最久未使用的策略选择
                active_nodes.sort(key=lambda x: (x[1]["failures"], x[1]["last_used"]))
                selected_node, state = active_nodes[0]
            else:
                # 故障转移：若所有节点都在冷却中，则选择最快结束冷却的那个
                cooldown_nodes.sort(key=lambda x: x[1]["cooldown_until"])
                selected_node, state = cooldown_nodes[0]
                
            state["last_used"] = current_time
            
        proxy_type = selected_node.get("type", "http")
        raw_host = selected_node["host"]
        
        # 负载均衡：节点中带通配符 * 时，短时间（30秒）内复用子域名，
        # 既保证单篇各资源复用连接池提升吞吐与防止大量创建连接池泄露，又兼顾定时轮换
        if "*" in raw_host:
            cached_host = _wildcard_host_cache.get(raw_host)
            if cached_host and cached_host[0] > current_time:
                actual_host = cached_host[1]
            else:
                actual_host = raw_host.replace("*", f"node-{get_random_subdomain()}")
                _wildcard_host_cache[raw_host] = (current_time + 30.0, actual_host)
        else:
            actual_host = raw_host
            
        port = selected_node.get("port", "")
        username = selected_node.get("username", "")
        password = selected_node.get("password", "")
        
        auth = f"{username}:{password}@" if username and password else ""
        port_str = f":{port}" if port else ""
        
        if proxy_type == "socks5":
            actual_url = f"socks5://{auth}{actual_host}{port_str}"
        elif port == "443" or proxy_type == "https":
            actual_url = f"https://{auth}{actual_host}{port_str}"
        else:
            actual_url = f"http://{auth}{actual_host}{port_str}"
            
        with _proxy_lock:
            if len(_resolved_to_template_map) > 200:
                for old_k in list(_resolved_to_template_map.keys())[:100]:
                    _resolved_to_template_map.pop(old_k, None)
            _resolved_to_template_map[actual_url] = raw_host
            
        return actual_url

    # 2. 未启用轮换，使用单个代理配置
    host = config.get("host")
    if not host:
        return None
        
    proxy_type = config.get("type", "http")
    
    if "*" in host:
        cached_host = _wildcard_host_cache.get(host)
        if cached_host and cached_host[0] > current_time:
            actual_host = cached_host[1]
        else:
            actual_host = host.replace("*", f"node-{get_random_subdomain()}")
            _wildcard_host_cache[host] = (current_time + 30.0, actual_host)
    else:
        actual_host = host
        
    port = config.get("port", "")
    username = config.get("username", "")
    password = config.get("password", "")
    
    auth = f"{username}:{password}@" if username and password else ""
    port_str = f":{port}" if port else ""
    
    if proxy_type == "socks5":
        actual_url = f"socks5://{auth}{actual_host}{port_str}"
    elif port == "443" or proxy_type == "https":
        actual_url = f"https://{auth}{actual_host}{port_str}"
    else:
        actual_url = f"http://{auth}{actual_host}{port_str}"
        
    with _proxy_lock:
        if len(_resolved_to_template_map) > 200:
            for old_k in list(_resolved_to_template_map.keys())[:100]:
                _resolved_to_template_map.pop(old_k, None)
        _resolved_to_template_map[actual_url] = host
        
    return actual_url


def get_proxies_dict(config: dict = None) -> dict | None:
    """获取 requests 库使用的 proxies 字典"""
    url = get_proxy_url(config)
    if not url:
        return None
    return {"http": url, "https": url}


def report_proxy_status(proxy_url: str, success: bool):
    """反馈代理的使用状态，用于智能调度与 10 分钟冷却期故障转移"""
    if not proxy_url:
        return
    current_time = time.time()
    with _proxy_lock:
        raw_host = _resolved_to_template_map.get(proxy_url)
        if not raw_host:
            # 备用从 URL 直接提取并重写为通配符
            try:
                from urllib.parse import urlparse
                raw_host = urlparse(proxy_url).hostname or ""
                for domain in ["worker-proxy.asia", "net-proxy.asia", "1235566.space", "worker-proxy.shop", "worker-proxys.cyou", "worker-proxy.cyou"]:
                    if domain in raw_host:
                        raw_host = f"*.{domain}"
                        break
            except Exception:
                raw_host = proxy_url

        # 请求失败时立即清除通配符短时复用缓存，确保重试时立即换用新节点/子域名
        if not success and raw_host in _wildcard_host_cache:
            _wildcard_host_cache.pop(raw_host, None)
                
        state = _proxy_states.get(raw_host)
        if not state:
            state = {"failures": 0, "last_used": current_time, "cooldown_until": 0.0}
            _proxy_states[raw_host] = state
            
        state["last_used"] = current_time
        
        if success:
            state["failures"] = 0
            state["cooldown_until"] = 0.0
        else:
            state["failures"] += 1
            if state["failures"] >= 5:
                state["cooldown_until"] = current_time + 600  # 连续失败 5 次，进入 10 分钟冷却期


def normalize_wechat_url(url: str) -> str:
    """归一化微信文章链接，消除 HTML 转义实体(&amp;)与动态追踪参数（如 chksm, scene, pass_ticket 等），提取规范 URL"""
    if not url or not isinstance(url, str):
        return ""

    import html
    from urllib.parse import urlparse, parse_qs, urlencode, urlunparse
    from backend.wechat_url import normalize_wechat_short_url

    url = normalize_wechat_short_url(html.unescape(url).strip())
    if url.startswith("//"):
        url = "https:" + url
    elif not url.startswith("http://") and not url.startswith("https://"):
        url = "https://" + url

    try:
        parsed = urlparse(url)
        if "mp.weixin.qq.com" in parsed.netloc:
            query = parse_qs(parsed.query)
            biz = query.get("__biz", [""])[0]
            mid = query.get("mid", [""])[0]
            idx = query.get("idx", [""])[0]
            sn = query.get("sn", [""])[0]

            if biz and mid and idx and sn:
                return f"https://mp.weixin.qq.com/s?__biz={biz}&mid={mid}&idx={idx}&sn={sn}"
            elif biz and mid and idx:
                return f"https://mp.weixin.qq.com/s?__biz={biz}&mid={mid}&idx={idx}"
            elif sn:
                return f"https://mp.weixin.qq.com/s?sn={sn}"

            ignore_keys = {
                "chksm", "scene", "subscene", "sessionid", "key", "pass_ticket",
                "uin", "devicetype", "version", "x5", "src", "asc", "clicktime",
                "enterid", "rd2exitd", "sharer_sharetime", "sharer_shareid", "item_show_type"
            }
            clean_query = {k: v for k, v in query.items() if k not in ignore_keys}
            new_qs = urlencode(clean_query, doseq=True)
            return urlunparse((parsed.scheme or "https", parsed.netloc, parsed.path, "", new_qs, ""))
    except Exception:
        pass
    return url


def init_admin_auth(app):
    """可选的 Web 管理后台访问安全防护中间件。
    当配置了 ADMIN_PASSWORD 环境变量或设置项时：
    - 公开放行：/healthz 探针、/api/articles/rss（由 RSS_TOKEN 独立保护）、/api/articles/avatars/、/api/articles/serve-file/
    - 其余所有管理路由和接口：必须通过 HTTP Basic Auth 或 Token 校验，否则返回 401 触发浏览器密码弹窗。
    - 未配置 ADMIN_PASSWORD 时：保持原样，局域网/本机直接免密访问。
    """
    import hmac
    from flask import request, Response

    @app.before_request
    def _check_admin_auth():
        settings = get_settings()
        admin_pass = str(settings.get("admin_password") or os.environ.get("ADMIN_PASSWORD", "")).strip()
        if not admin_pass:
            return None

        if request.method == "OPTIONS":
            return None

        path = request.path

        # 白名单放行路由
        if (
            path == "/healthz"
            or path.startswith("/api/articles/rss")
            or path.startswith("/api/articles/avatars/")
            or path.startswith("/api/articles/serve-file/")
        ):
            return None

        # 1. 优先校验 HTTP Basic Auth（用户名随意，密码等于 admin_password）
        auth = request.authorization
        if auth and auth.password and hmac.compare_digest(auth.password, admin_pass):
            return None

        # 2. 兼容 Bearer Token、URL 参数 ?auth=xxx 或 Cookie admin_auth=xxx
        supplied = ""
        auth_hdr = request.headers.get("Authorization", "")
        if auth_hdr.lower().startswith("bearer "):
            supplied = auth_hdr[7:].strip()
        elif request.args.get("auth"):
            supplied = request.args.get("auth", "").strip()
        elif request.cookies.get("admin_auth"):
            supplied = request.cookies.get("admin_auth", "").strip()

        if supplied and hmac.compare_digest(supplied, admin_pass):
            return None

        return Response(
            "需要管理员权限，请输入管理密码",
            status=401,
            headers={"WWW-Authenticate": 'Basic realm="Wechat Tools Admin", charset="UTF-8"'},
            mimetype="text/plain; charset=utf-8",
        )



def get_default_wechat_ua() -> str:
    """根据操作系统自动匹配对应平台的 微信客户端 User-Agent (避免 Windows 用 Mac UA 导致微信判定登录失效)"""
    if sys.platform == "win32":
        return "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/107.0.5304.110 Safari/537.36 NetType/WIFI MicroMessenger/7.0.20.1781(0x6700143B) WindowsWechat ClientCanvas/1.0.0"
    return "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/107.0.5304.110 Safari/537.36 NetType/WIFI MicroMessenger/6.8.0(0x16080000) MacWechat/store ClientCanvas/1.0.0"

