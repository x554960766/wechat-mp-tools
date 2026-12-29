"""
文章下载核心模块
将微信公众号文章离线下载为 HTML + 图片/视频
从 wechat_mp_batch_downloader.py 重构而来
"""

import sys
import os
import re
import json
import time
import signal
import threading
import shutil
import subprocess
import logging
import importlib.util
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import urlparse, parse_qs, quote, unquote
from html import escape, unescape
from html.parser import HTMLParser

from backend.config import (
    DEFAULT_HEADERS, get_proxies_dict, get_settings, report_proxy_status
)
from backend.media_output import SHANGHAI, finalize_filename_component
from backend.wechat_url import normalize_wechat_short_url, short_id_from_review_id
from backend.avatar_cache import extract_account_avatar, extract_avatar_account_id
from backend.request_profile import (
    SIGNATURE_WINDOW,
    get_cdn_client,
    get_data_client,
    resolve_suffix_path,
)

logger = logging.getLogger(__name__)

# 正文配图下载参数：并发 4 路、单张 15s 超时、最多重试 2 次并附带微信 Referer
IMAGE_CONCURRENCY = 4
IMAGE_TIMEOUT = 15.0
IMAGE_RETRIES = 2
IMAGE_REFERER = "https://mp.weixin.qq.com/"
DOWNLOAD_IMAGE_FILTER = "WX_DOWNLOAD_IMAGE_FILTER"


def _download_filter_enabled() -> bool:
    """下载落盘筛选开关，默认开；显式设为 0/false/off/no 时关闭。"""
    value = os.environ.get(DOWNLOAD_IMAGE_FILTER, "1").strip().lower()
    return value not in {"0", "false", "off", "no"}


def _judge_saved_image(path: Path, seen: list) -> str:
    """判定一张已落盘的正文配图是否应保留。

    返回空串表示保留，否则返回原因码（broken/tiny/strip/flat/transparent/dup）。
    ``seen`` 是同篇已保留图的指标，用于按内容 SHA-256 去重。
    过滤链路出错（如缺少 Pillow）时按保留处理，避免影响下载主链路。
    """
    if not _download_filter_enabled():
        return ""
    try:
        from backend import image_filter

        info = image_filter.inspect(path)
        reason = image_filter.judge(info, seen)
    except Exception as exc:  # noqa: BLE001 - 过滤失败不该让整篇下载失败
        logger.debug("图片判定失败，按保留处理: %s", exc)
        return ""
    if not reason:
        seen.append(info)
    return reason


MPVIDEO_RE = re.compile(r'(?:https?:)?//mpvideo\.qpic\.cn/[^"\'\s<>]+?\.mp4(?:\?[^"\'\s<>]+)?', re.I)


def sanitize(name: str, mx: int = 60) -> str:
    """清理文件名（移除非法/控制字符、NFC 规范化、UTF-8 字节上限保护 macOS、去首尾点号/空格及 Windows 保留名）"""
    cleaned = re.sub(r'[\\/*?:"<>|\x00-\x1f\x7f]', "_", str(name or "").strip())
    return finalize_filename_component(cleaned, max_chars=mx, max_bytes=180, fallback="article")


def _valid_publish_timestamp(value) -> int:
    """校验并规范化 Unix 秒级发布时间戳；拒绝 0 或明显占位值。"""
    if value is None or isinstance(value, bool):
        return 0
    try:
        ts = float(str(value).strip())
        if ts >= 100_000_000_000:
            ts /= 1000.0
        ts_int = int(ts)
        return ts_int if 946684800 <= ts_int <= 4102444800 else 0
    except (ValueError, TypeError, OverflowError):
        return 0


def _format_publish_time(value, fmt: str = "%Y-%m-%d %H:%M") -> str:
    """按 Asia/Shanghai 格式化文章发布时间；无有效时间时返回空串。"""
    ts = _valid_publish_timestamp(value)
    if ts:
        return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(SHANGHAI).strftime(fmt)
    if isinstance(value, str):
        text = value.strip()
        if text and text != "0":
            return text
    return ""


def _build_article_file_base(safe_title: str, publish_time, include_time: bool) -> str:
    """根据配置决定目录与文档基名：关闭保持原样，开启为 标题_YYYY-MM-DD_HHMM。"""
    base = finalize_filename_component(safe_title, max_bytes=180, fallback="article")
    if not include_time:
        return base
    stamp = _format_publish_time(publish_time, "%Y-%m-%d_%H%M")
    if stamp and re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{4}", stamp):
        return f"{base}_{stamp}"
    return base


class HTMLToMarkdownParser(HTMLParser):
    """将 HTML 解析转换为符合 GitHub Flavored Markdown 规范的文本"""
    def __init__(self, media_map=None, title_to_skip=None):
        super().__init__()
        self.media_map = media_map or {}
        self.title_to_skip = (title_to_skip or "").strip().lower()
        self.pieces = []
        self.list_stack = []
        self.in_pre = False
        self.in_code = False
        self.in_blockquote = False
        self.blockquote_depth = 0
        self.in_table = False
        self.table_data = []
        self.current_row = []
        self.current_cell = []
        self.link_stack = []
        self.bold_depth = 0
        self.italic_depth = 0
        self.strike_depth = 0
        self.heading_level = 0
        self.heading_text = []

    def handle_starttag(self, tag, attrs):
        attr_dict = dict(attrs)
        tag = tag.lower()

        if tag in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            self.heading_level = int(tag[1])
            self.heading_text = []
        elif tag == 'p':
            self._ensure_newline(2)
        elif tag == 'br':
            self.pieces.append('\n')
        elif tag == 'hr':
            self._ensure_newline(2)
            self.pieces.append('---\n\n')
        elif tag in ('strong', 'b'):
            if self.bold_depth == 0:
                self.pieces.append('**')
            self.bold_depth += 1
        elif tag in ('em', 'i'):
            if self.italic_depth == 0:
                self.pieces.append('*')
            self.italic_depth += 1
        elif tag in ('del', 's', 'strike'):
            if self.strike_depth == 0:
                self.pieces.append('~~')
            self.strike_depth += 1
        elif tag == 'code':
            if not self.in_pre:
                self.in_code = True
                self.pieces.append('`')
        elif tag == 'pre':
            self._ensure_newline(2)
            self.in_pre = True
            lang = attr_dict.get('data-lang', '') or attr_dict.get('lang', '')
            self.pieces.append(f'```{lang}\n')
        elif tag == 'blockquote':
            self._ensure_newline(2)
            self.blockquote_depth += 1
            self.in_blockquote = True
            self.pieces.append('> ')
        elif tag == 'ul':
            self._ensure_newline(2 if not self.list_stack else 1)
            self.list_stack.append(('ul', 0))
        elif tag == 'ol':
            self._ensure_newline(2 if not self.list_stack else 1)
            self.list_stack.append(('ol', 0))
        elif tag == 'li':
            self._ensure_newline(1)
            indent = '  ' * (len(self.list_stack) - 1) if self.list_stack else ''
            if self.list_stack:
                ltype, count = self.list_stack[-1]
                if ltype == 'ol':
                    count += 1
                    self.list_stack[-1] = (ltype, count)
                    prefix = f'{indent}{count}. '
                else:
                    prefix = f'{indent}- '
            else:
                prefix = '- '
            self.pieces.append(prefix)
        elif tag == 'a':
            href = attr_dict.get('href', '').strip()
            if href and not href.startswith('javascript:') and href != '#':
                self.link_stack.append(href)
                self.pieces.append('[')
            else:
                self.link_stack.append(None)
        elif tag == 'img':
            src = attr_dict.get('src') or attr_dict.get('data-src') or ''
            if src:
                src = src.strip()
                local_src = self.media_map.get(src, src)
                alt = attr_dict.get('alt', '').strip() or attr_dict.get('data-title', '').strip()
                self._ensure_newline(2)
                self.pieces.append(f'![{alt}]({local_src})\n\n')
        elif tag == 'table':
            self._ensure_newline(2)
            self.in_table = True
            self.table_data = []
        elif tag == 'tr':
            if self.in_table:
                self.current_row = []
        elif tag in ('th', 'td'):
            if self.in_table:
                self.current_cell = []

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            level = self.heading_level or 1
            text = ''.join(self.heading_text).strip()
            if self.title_to_skip and text.lower() == self.title_to_skip and len(self.pieces) < 5:
                pass
            elif text:
                self._ensure_newline(2)
                self.pieces.append(f"{'#' * level} {text}\n\n")
            self.heading_level = 0
            self.heading_text = []
        elif tag == 'p':
            self._ensure_newline(2)
        elif tag in ('strong', 'b'):
            self.bold_depth = max(0, self.bold_depth - 1)
            if self.bold_depth == 0:
                self.pieces.append('**')
        elif tag in ('em', 'i'):
            self.italic_depth = max(0, self.italic_depth - 1)
            if self.italic_depth == 0:
                self.pieces.append('*')
        elif tag in ('del', 's', 'strike'):
            self.strike_depth = max(0, self.strike_depth - 1)
            if self.strike_depth == 0:
                self.pieces.append('~~')
        elif tag == 'code':
            if not self.in_pre:
                self.pieces.append('`')
                self.in_code = False
        elif tag == 'pre':
            self.pieces.append('\n```\n\n')
            self.in_pre = False
        elif tag == 'blockquote':
            self.blockquote_depth = max(0, self.blockquote_depth - 1)
            if self.blockquote_depth == 0:
                self.in_blockquote = False
            self._ensure_newline(2)
        elif tag in ('ul', 'ol'):
            if self.list_stack:
                self.list_stack.pop()
            self._ensure_newline(2)
        elif tag == 'li':
            self._ensure_newline(1)
        elif tag == 'a':
            if self.link_stack:
                href = self.link_stack.pop()
                if href:
                    self.pieces.append(f']({href})')
        elif tag == 'table':
            if self.in_table:
                self.in_table = False
                self._render_table()
                self._ensure_newline(2)
        elif tag == 'tr':
            if self.in_table and self.current_row is not None:
                self.table_data.append(self.current_row)
                self.current_row = []
        elif tag in ('th', 'td'):
            if self.in_table:
                cell_text = ''.join(self.current_cell).strip().replace('|', '\\|').replace('\n', ' ')
                self.current_row.append(cell_text)
                self.current_cell = []

    def handle_data(self, data):
        if self.in_table and self.current_cell is not None:
            self.current_cell.append(data)
            return
        if self.heading_level > 0:
            self.heading_text.append(data)
            return
        if self.in_pre:
            self.pieces.append(data)
            return

        clean_data = data
        if not self.in_code:
            clean_data = re.sub(r'[ \t]+', ' ', data)

        if self.in_blockquote:
            lines = clean_data.split('\n')
            clean_data = '\n> '.join(lines)

        self.pieces.append(clean_data)

    def _ensure_newline(self, count=1):
        trailing_newlines = 0
        idx = len(self.pieces) - 1
        while idx >= 0:
            text = self.pieces[idx]
            for ch in reversed(text):
                if ch == '\n':
                    trailing_newlines += 1
                elif ch in (' ', '\t', '\r'):
                    continue
                else:
                    idx = -1
                    break
            idx -= 1
        needed = count - trailing_newlines
        if needed > 0:
            self.pieces.append('\n' * needed)

    def _render_table(self):
        if not self.table_data:
            return
        col_count = max(len(row) for row in self.table_data)
        if col_count == 0:
            return
        for row in self.table_data:
            while len(row) < col_count:
                row.append('')

        header = self.table_data[0]
        rows = self.table_data[1:] if len(self.table_data) > 1 else []

        lines = []
        lines.append('| ' + ' | '.join(header) + ' |')
        lines.append('| ' + ' | '.join(['---'] * col_count) + ' |')
        for r in rows:
            lines.append('| ' + ' | '.join(r) + ' |')
        self.pieces.append('\n' + '\n'.join(lines) + '\n\n')

    def get_markdown(self):
        md = ''.join(self.pieces)
        md = unescape(md)
        raw_lines = md.split('\n')
        clean_lines = []
        in_code_block = False
        for line in raw_lines:
            if line.strip().startswith('```'):
                in_code_block = not in_code_block
                clean_lines.append(line.strip())
                continue
            if in_code_block:
                clean_lines.append(line)
            else:
                stripped = line.strip()
                if stripped:
                    if stripped.startswith('>'):
                        quote_content = stripped.lstrip('>').strip()
                        if quote_content:
                            clean_lines.append(f"> {quote_content}")
                    else:
                        leading_spaces = len(line) - len(line.lstrip(' '))
                        indent = ' ' * (leading_spaces if leading_spaces > 1 and stripped.startswith(('-', '*', '1.', '2.', '3.', '4.', '5.', '6.', '7.', '8.', '9.')) else 0)
                        clean_lines.append(indent + stripped)
                elif not clean_lines or clean_lines[-1] != "":
                    clean_lines.append("")
        return '\n'.join(clean_lines).strip()


def html_to_markdown(html_content: str, meta: dict = None, media_map: dict = None) -> str:
    """参考 qiye45/wechatDownload 风格，将文章 HTML 转换为标准美化 Markdown"""
    cleaned = re.sub(r'<script\b[^>]*>([\s\S]*?)</script>', '', html_content, flags=re.I)
    cleaned = re.sub(r'<style\b[^>]*>([\s\S]*?)</style>', '', cleaned, flags=re.I)
    cleaned = re.sub(r'<noscript\b[^>]*>([\s\S]*?)</noscript>', '', cleaned, flags=re.I)
    cleaned = re.sub(r'<svg\b[^>]*>([\s\S]*?)</svg>', '', cleaned, flags=re.I)
    cleaned = re.sub(r'<div\b[^>]*id="(?:js_pc_qr_code|js_profile_qrcode|js_tags_preview_toast)"[^>]*>[\s\S]*?</div>', '', cleaned, flags=re.I)

    title = (meta.get('title') if meta else '') or ''
    parser = HTMLToMarkdownParser(media_map=media_map, title_to_skip=title)
    parser.feed(cleaned)
    body_md = parser.get_markdown()

    header_parts = []
    if meta:
        cover = meta.get('cover_url') or meta.get('cover')
        if cover:
            local_cover = (media_map or {}).get(cover, cover)
            header_parts.append(f'![cover_image]({local_cover})\n\n')

        if title:
            header_parts.append(f'# {title}\n\n')

        author_info = []
        author = meta.get('author')
        account = meta.get('source') or meta.get('account')
        if author:
            author_info.append(f'作者：{author}')
        if account:
            author_info.append(f'公众号：{account}')
        if author_info:
            header_parts.append('  '.join(author_info) + '\n\n')

        date_info = []
        publish_time_str = _format_publish_time(meta.get('publish_time'), '%Y年%m月%d日 %H:%M')
        if publish_time_str:
            date_info.append(f"_{publish_time_str}_")
        if date_info:
            header_parts.append(' '.join(date_info) + '\n\n')

        if header_parts:
            header_parts.append('---\n\n')

    return ''.join(header_parts) + body_md


def find_chromium_executable() -> str | None:
    """查找系统中可用的 Chrome / Edge / Chromium 可执行文件路径"""
    custom_path = os.environ.get("CHROME_PATH") or os.environ.get("CHROMIUM_PATH")
    if custom_path and Path(custom_path).exists():
        return custom_path

    candidates = []
    if sys.platform == "darwin":
        candidates = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
            os.path.expanduser("~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            os.path.expanduser("~/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
        ]
    elif sys.platform == "win32":
        for base in [os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"), os.environ.get("LOCALAPPDATA")]:
            if base:
                candidates.append(str(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"))
                candidates.append(str(Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"))
    else:
        for name in ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "edge"]:
            found = shutil.which(name)
            if found:
                candidates.append(found)

    for p in candidates:
        if p and Path(p).exists() and (os.access(p, os.X_OK) if sys.platform != "win32" else True):
            return p
    return None


def _kill_process_group(proc: subprocess.Popen) -> None:
    """确保进程及其所属进程组的所有后代进程全部被强制清理"""
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=1)
            except Exception:
                pass
    except Exception:
        pass

    if sys.platform != "win32" and hasattr(os, "killpg"):
        try:
            # 当启用 start_new_session=True 时，PGID 即为 proc.pid
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, OSError):
            pass


def _reap_zombies() -> None:
    """非阻塞回收已退出的子进程/孤儿后代，防止僵尸进程 (<defunct>) 在容器内持续积累"""
    if sys.platform != "win32" and hasattr(os, "waitpid") and hasattr(os, "WNOHANG"):
        # 仅当 Python 自身作为容器内 PID 1 运行且未配置 init 时，孤儿进程才会重定向到自身，此时需主动回收；
        # 若已有 init (如 docker-compose 的 init: true 或 tini)，则由 init 自动收割，避免影响其它并发线程的子进程
        if hasattr(os, "getpid") and os.getpid() == 1:
            try:
                while True:
                    wpid, _ = os.waitpid(-1, os.WNOHANG)
                    if wpid <= 0:
                        break
            except (ChildProcessError, OSError):
                pass


def export_html_to_pdf(html_path: Path, pdf_path: Path, title: str = "") -> bool:
    """使用 Headless Chrome 将 HTML 文件转换为 PDF，并确保完整回收进程树与孤儿后代"""
    chrome_exe = find_chromium_executable()
    if not chrome_exe:
        return False

    html_path = html_path.resolve()
    pdf_path = pdf_path.resolve()
    pdf_path.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        chrome_exe,
        "--headless",
        "--disable-gpu",
        "--no-pdf-header-footer",
        "--run-all-compositor-stages-before-draw",
        # 彻底关闭崩溃报告与后台服务，防止派生脱离父进程的 Crashpad / 守护进程
        "--disable-crash-reporter",
        "--disable-breakpad",
        "--disable-dev-shm-usage",
        "--no-zygote",
        "--no-first-run",
        "--disable-background-networking",
        "--mute-audio",
        f"--print-to-pdf={str(pdf_path)}",
        str(html_path)
    ]

    # 容器内通常以 root 运行，Chrome 的沙箱在这种环境下起不来，会直接退出导致导出静默失败
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        cmd.insert(1, "--no-sandbox")

    proc = None
    try:
        # 使用独立的进程组 (start_new_session=True)，防止子进程脱离后遗留为无法回收的孤儿
        is_posix = sys.platform != "win32"
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=is_posix
        )
        proc.communicate(timeout=60)
        return pdf_path.exists() and pdf_path.stat().st_size > 0
    except subprocess.TimeoutExpired:
        if proc:
            _kill_process_group(proc)
        return False
    except Exception:
        if proc:
            _kill_process_group(proc)
        return False
    finally:
        if proc:
            _kill_process_group(proc)
        _reap_zombies()


def clean_html_to_text(html: str) -> str:
    """清理 HTML 并提取出纯文本，排除标签与非必要元素，用于 AI 快速转写"""
    # 先剥离 script 和 style 标签及其内部的内容，避免污染提取出的文本
    html = re.sub(r'<script\b[^>]*>([\s\S]*?)</script>', '', html, flags=re.I)
    html = re.sub(r'<style\b[^>]*>([\s\S]*?)</style>', '', html, flags=re.I)

    # 替换常见换行与段落标签为换行符
    text = re.sub(r'<(p|br|div|h1|h2|h3|h4|h5|h6|li|tr)[^>]*>', '\n', html)
    # 去除所有其他 HTML 标签
    text = re.sub(r'<[^>]+>', '', text)
    # 解码 HTML 实体
    text = unescape(text)
    # 按行拆分，过滤多余空白字符
    lines = [line.strip() for line in text.split('\n')]
    clean_lines = []
    for line in lines:
        if line:
            clean_lines.append(line)
        elif not clean_lines or clean_lines[-1] != "":
            clean_lines.append("")
    return '\n'.join(clean_lines).strip()


def try_extract_gallery_article(raw_html: str) -> str:
    """对于没有 js_content 但有 picture_page_info_list 的画廊/贴图文章，从 JS 变量中提取图片和文字重建 HTML"""
    pos = raw_html.find("picture_page_info_list")
    if pos == -1:
        return None

    # 提取 picture_page_info_list 数组的 JS 源码
    content = raw_html[pos:]
    brackets = 0
    list_str = ""
    started = False
    for char in content:
        if char == '[':
            brackets += 1
            started = True
        elif char == ']':
            brackets -= 1
            if started and brackets == 0:
                list_str += char
                break
        if started:
            list_str += char

    if not list_str:
        return None

    # 从数组中提取每个对象 block {}
    items = []
    item_brackets = 0
    current_item = ""
    item_started = False
    for char in list_str:
        if char == '{':
            if item_brackets == 0:
                item_started = True
            item_brackets += 1
        if item_started:
            current_item += char
        if char == '}':
            item_brackets -= 1
            if item_brackets == 0 and item_started:
                items.append(current_item)
                current_item = ""
                item_started = False

    img_urls = []
    for item in items:
        # 兼容单引号和双引号
        cdn_url_match = re.search(r'cdn_url\s*:\s*["\']([^"\']+)["\']', item)
        if cdn_url_match:
            url = cdn_url_match.group(1)
            # 解密可能存在的 JS 十六进制转义符与特殊编码
            url = re.sub(r'\\x([0-9a-fA-F]{2})', lambda m: chr(int(m.group(1), 16)), url)
            url = url.replace('&amp;', '&')
            img_urls.append(url)

    # 提取描述文字 window.desc，使用支持转义引号的安全模式匹配 JS 字符串字面量
    desc_match = re.search(r'window\.desc\s*=\s*"((?:[^"\\]|\\.)*)"', raw_html, re.DOTALL)
    if not desc_match:
        desc_match = re.search(r'window\.desc\s*=\s*\'((?:[^\'\\]|\\.)*)\'', raw_html, re.DOTALL)

    desc_text = ""
    if desc_match:
        raw_desc = desc_match.group(1)
        # 解开转义字符，包含 \xXX, \uXXXX, 常见 JS 控制符
        desc_text = re.sub(r'\\x([0-9a-fA-F]{2})', lambda m: chr(int(m.group(1), 16)), raw_desc)
        desc_text = re.sub(r'\\u([0-9a-fA-F]{4})', lambda m: chr(int(m.group(1), 16)), desc_text)
        replacements = {
            '\\n': '\n',
            '\\t': '\t',
            '\\r': '\r',
            '\\"': '"',
            "\\'": "'",
            '\\\\': '\\'
        }
        for k, v in replacements.items():
            desc_text = desc_text.replace(k, v)

    if not img_urls and not desc_text:
        return None

    # 重建具有精美外观的画廊/贴图 HTML 正文
    html_parts = []
    html_parts.append('<div class="gallery-images" style="text-align: center; margin-bottom: 20px;">')
    for u in img_urls:
        html_parts.append(f'  <img src="{u}" style="max-width: 100%; height: auto; display: block; margin: 10px auto; border-radius: 8px; box-shadow: 0 4px 12px rgba(0,0,0,0.1);" />')
    html_parts.append('</div>')

    if desc_text:
        html_parts.append('<div class="gallery-desc" style="font-size: 16px; color: #333; line-height: 1.6; background: #f9f9f9; padding: 15px; border-radius: 8px; border-left: 4px solid #07c160; margin-top: 20px;">')
        paragraphs = [p.strip() for p in desc_text.split('\n') if p.strip()]
        for p in paragraphs:
            html_parts.append(f'  <p style="margin: 0 0 10px 0;">{p}</p>')
        html_parts.append('</div>')

    return '\n'.join(html_parts)



def get_ext(url: str) -> str:
    """从 URL 猜测文件扩展名"""
    qs = parse_qs(urlparse(url).query)
    if "wx_fmt" in qs:
        return qs["wx_fmt"][0][:10]
    fn = urlparse(url).path.rsplit("/", 1)[-1].split("?")[0]
    ext = fn.rsplit(".", 1)[-1] if "." in fn else ""
    return ext if 1 <= len(ext) <= 5 else "jpg"


def get_video_ext(url: str) -> str:
    path = urlparse(url).path
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    return ext if ext in {"mp4", "m3u8", "mov"} else "mp4"


def normalize_url(url: str) -> str:
    url = (
        unescape(url)
        .replace("\\x26amp;", "&")
        .replace("\\u0026amp;", "&")
        .replace("\\u0026", "&")
        .replace("&amp;", "&")
        .strip()
    )
    if url.startswith("//"):
        return "https:" + url
    return url


def download_resource(
    url: str,
    path: Path,
    *,
    timeout: float = 60,
    retries: int = 0,
    referer: str = "",
) -> str | None:
    """下载单个资源文件，返回实际落盘的文件名；失败返回 None。

    三个约束：
    1. 走独立 CDN 客户端 —— 不携带 Cookie，与数据会话完全隔离；图片类请求
       可以显式传 ``referer``（微信 CDN 对无 Referer 的抓取更严），默认不带；
    2. 先写 .part 临时文件，按文件头魔数确定后缀后原子改名，避免半截文件被当成成品；
    3. 后缀以真实字节为准，不信任 Content-Type 与 URL 里的 wx_fmt 参数
       （微信同一地址可能返回 jpg/png/webp，两者经常对不上）。
    """
    headers = {"Referer": referer} if referer else None
    attempts = max(0, int(retries)) + 1
    for attempt in range(attempts):
        result = _download_resource_once(url, path, timeout=timeout, headers=headers)
        if result:
            return result
        if attempt + 1 < attempts:
            time.sleep(0.5 * (attempt + 1))
    return None


def _download_resource_once(url: str, path: Path, *, timeout: float, headers: dict | None) -> str | None:
    proxy_url = None
    part = path.with_name(path.name + ".part")
    try:
        proxies = get_proxies_dict()
        proxy_url = proxies.get("http") if proxies else None
        r = get_cdn_client().get(
            url,
            proxies=proxies,
            timeout=timeout,
            stream=True,
            headers=headers,
        )
        r.raise_for_status()
        path.parent.mkdir(parents=True, exist_ok=True)
        head = b""
        with open(part, "wb") as f:
            for chunk in r.iter_content(65536):
                if len(head) < SIGNATURE_WINDOW:
                    head += chunk[: SIGNATURE_WINDOW - len(head)]
                f.write(chunk)
        if not head:
            raise RuntimeError("响应内容为空")
        final = resolve_suffix_path(path, head)
        os.replace(part, final)
        report_proxy_status(proxy_url, success=True)
        return final.name
    except Exception:
        try:
            if part.exists():
                part.unlink()
        except OSError:
            pass
        report_proxy_status(proxy_url, success=False)
        return None


def find_mmbiz_urls(html: str) -> set:
    """查找微信图片 URL"""
    urls = set()
    dec = html.replace("&amp;", "&")
    for m in re.finditer(r'(?:https?:)?//(?:mmbiz|mpvideo)\.qpic\.cn/[^"\'\s<>]+', dec):
        u = m.group()
        if u.startswith("//"):
            u = "https:" + u
        elif not u.startswith("http"):
            u = "https://" + u
        urls.add(u)
    for m in re.finditer(r'%3A%2F%2Fmmbiz\.qpic\.cn%2F[^\'"\\s&%]+', html, re.I):
        d = unquote(m.group()).replace("&amp;", "&")
        if d.startswith("//"):
            d = "https:" + d
        elif not d.startswith("http"):
            d = "https://" + d
        urls.add(d)
    return urls


def replace_variants(html: str, orig: str, local: str) -> str:
    """替换 HTML 中的远程 URL 为本地路径"""
    out = html
    for v in {orig, orig.replace("&", "&amp;")}:
        out = out.replace(f'"{v}"', f'"{local}"')
        out = out.replace(f"'{v}'", f"'{local}'")
        out = out.replace(f"url({v})", f"url({local})")
        out = out.replace(f"url('{v}')", f"url('{local}')")
        out = out.replace(f'url("{v}")', f'url("{local}")')
    if orig.startswith("https:"):
        rel = orig.replace("https:", "", 1)
        out = out.replace(f'"{rel}"', f'"{local}"')
    enc_o = quote(orig, safe="")
    enc_l = quote(local, safe="")
    if enc_o != orig:
        out = out.replace(enc_o, enc_l)
    return out


def _extract_video_iframes(html: str) -> list:
    videos = []
    for match in re.finditer(r'<iframe\b[^>]*class="[^"]*video_iframe[^"]*"[^>]*>', html, re.I):
        iframe = match.group(0)
        vid_match = re.search(r'data-mpvid="([^"]+)"', iframe)
        src_match = re.search(r'data-src="([^"]+)"', iframe)
        cover_match = re.search(r'data-cover="([^"]+)"', iframe)
        if not vid_match and not src_match:
            continue
        vid = vid_match.group(1) if vid_match else ""
        videos.append({
            "vid": vid,
            "iframe": iframe,
            "src": normalize_url(src_match.group(1)) if src_match else "",
            "cover": unquote(cover_match.group(1)).replace("&amp;", "&") if cover_match else "",
            "start": match.start(),
            "end": match.end(),
        })
    return videos


def _extract_video_urls(html: str) -> list:
    decoded = unescape(html).replace("\\/", "/")
    urls = []
    for url in MPVIDEO_RE.findall(decoded):
        url = normalize_url(url).rstrip("\\")
        if url not in urls:
            urls.append(url)
    return urls


def _group_video_urls(urls: list) -> list:
    groups = []
    seen = {}
    for url in urls:
        path = urlparse(url).path
        key = re.sub(r'\.f\d+\.mp4$', '', path, flags=re.I)
        if key not in seen:
            seen[key] = []
            groups.append(seen[key])
        seen[key].append(url)
    return groups


def _choose_video_url(candidates: list) -> str:
    if not candidates:
        return ""
    for marker in (".f10004.", ".f10002.", ".f10104.", ".f10102."):
        for url in candidates:
            if marker in url:
                return url
    return candidates[0]


def extract_article_content(raw_html: str) -> str:
    marker = 'id="js_content"'
    marker_pos = raw_html.find(marker)
    if marker_pos < 0:
        gallery_html = try_extract_gallery_article(raw_html)
        return gallery_html or raw_html

    start_tag_begin = raw_html.rfind("<div", 0, marker_pos)
    start_tag_end = raw_html.find(">", marker_pos)
    if start_tag_begin < 0 or start_tag_end < 0:
        gallery_html = try_extract_gallery_article(raw_html)
        return gallery_html or raw_html

    end_candidates = [
        raw_html.find('id="js_tags_preview_toast"', start_tag_end),
        raw_html.find('id="js_article_bottom_bar"', start_tag_end),
        raw_html.find('id="js_pc_qr_code"', start_tag_end),
    ]
    end_candidates = [pos for pos in end_candidates if pos > start_tag_end]
    end = min(end_candidates) if end_candidates else len(raw_html)

    content = raw_html[start_tag_end + 1:end]
    last_close = content.rfind("</div>")
    if last_close >= 0:
        content = content[:last_close]
    if content.strip():
        return content

    gallery_html = try_extract_gallery_article(raw_html)
    return gallery_html or raw_html


def replace_video_iframe(html: str, video: dict, local: str) -> str:
    vid = video.get("vid", "")
    if video.get("iframe") and video["iframe"] in html:
        return html.replace(video["iframe"], local)
    if not vid:
        return html
    pattern = re.compile(
        r'<iframe\b(?=[^>]*class="[^"]*video_iframe[^"]*")(?=[^>]*data-mpvid="' + re.escape(vid) + r'")[^>]*>',
        re.I,
    )
    return pattern.sub(local, html)


_canonical_url_cache = {}
_canonical_url_cache_lock = threading.Lock()


def _cache_canonical_url(cache_key: str, value: str):
    """带容量上限的短链解析缓存，防止长时间运行内存泄露"""
    with _canonical_url_cache_lock:
        if len(_canonical_url_cache) >= 1000:
            for old_k in list(_canonical_url_cache.keys())[:250]:
                _canonical_url_cache.pop(old_k, None)
        _canonical_url_cache[cache_key] = value


def clean_wechat_article_url(url: str) -> str:
    """清理公众号推文链接，去除引起风控识别的跟踪与环境参数 (参考 we-mp-rss 规范化清洗)"""
    if not url:
        return ""
    url = normalize_wechat_short_url(url)
    try:
        from urllib.parse import urlparse, parse_qs, urlencode, urlunparse
        parsed = urlparse(url)
        if "mp.weixin.qq.com" not in parsed.netloc:
            return url
        query = parse_qs(parsed.query)
        # 移除容易触发风控检查或重定向验证码的冗余参数
        drop_keys = {
            "scene", "subscene", "sessionid", "chksm", "sharer_shareid",
            "sharer_sharetime", "key", "pass_ticket", "uin", "devicetype",
            "version", "x5", "src", "asc", "clicktime", "enterid", "rd2exitd",
            "item_show_type", "exportkey"
        }
        clean_q = {k: v for k, v in query.items() if k not in drop_keys}
        fragment = "" if parsed.fragment == "wechat_redirect" else parsed.fragment
        return urlunparse((
            parsed.scheme or "https",
            parsed.netloc,
            parsed.path,
            "",
            urlencode(clean_q, doseq=True, safe="=:/%"),
            fragment
        ))
    except Exception:
        return url


def resolve_canonical_short_url(url: str, review_id: str = "") -> str:
    """将微信长链接或 review_id 解析为免验证码风控的标准短链 (https://mp.weixin.qq.com/s/{short_id})"""
    if not url:
        return ""
    url = normalize_wechat_short_url(url)
    if "/s/" in url and "__biz=" not in url:
        return url

    cache_key = f"{url}::{review_id}"
    with _canonical_url_cache_lock:
        if cache_key in _canonical_url_cache:
            return _canonical_url_cache[cache_key]

    # 1. 从 review_id 的完整账号前缀后提取 short_id，保留下划线
    sid = short_id_from_review_id(review_id)
    if sid:
        res = f"https://mp.weixin.qq.com/s/{sid}"
        _cache_canonical_url(cache_key, res)
        return res

    # 2. 调用微信读书接口通过 URL 查询 reviewId
    try:
        from backend.account_pool import account_pool, borrow_weread_session, get_weread_session
        acc_id, vid, tok, h = borrow_weread_session()
        s = get_weread_session()
        resp = s.post("https://i.weread.qq.com/mp/getreviewid", json={"urls": [url]}, headers=h, timeout=6)
        if getattr(resp, "status_code", None) == 401:
            account_pool.report(acc_id, status_code=401, expected_access_token=tok)
            acc_id, vid, tok, h = borrow_weread_session()
            resp = s.post("https://i.weread.qq.com/mp/getreviewid", json={"urls": [url]}, headers=h, timeout=6)
        if getattr(resp, "status_code", 200) == 200:
            res = resp.json()
            for item in res.get("reviewIds", []):
                rid = item.get("reviewId", "")
                sid = short_id_from_review_id(rid)
                if sid:
                    resolved = f"https://mp.weixin.qq.com/s/{sid}"
                    _cache_canonical_url(cache_key, resolved)
                    return resolved
    except Exception as e:
        logger.debug(f"[ShortURL] 解析推文短链异常: {e}")

    if "__biz=" not in url:
        _cache_canonical_url(cache_key, url)
    return url


def _supports_brotli() -> bool:
    """检查当前运行环境是否安装了 brotli / brotlicffi 解码库。"""
    return (
        importlib.util.find_spec("brotli") is not None
        or importlib.util.find_spec("brotlicffi") is not None
    )


def get_wechat_mobile_headers() -> dict:
    """生成真实的移动端微信客户端 (XWEB / MMWEBSDK) 请求头，避免触发桌面端反爬策略 (参考 we-mp-rss)"""
    import random
    versions = [
        ("8.0.48.2580", "122.0.6261.119", "XWEB/1220133 MMWEBSDK/20240404"),
        ("8.0.49.2600", "126.0.6478.122", "XWEB/1260079 MMWEBSDK/20240501"),
        ("8.0.50.2620", "126.0.6478.182", "XWEB/1260121 MMWEBSDK/20240601"),
    ]
    ver, chrome_ver, mmweb = random.choice(versions)
    ua = (
        f"Mozilla/5.0 (Linux; Android 14; Mobile; SM-S9280 Build/UP1A.231005.007; wv) "
        f"AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/{chrome_ver} Mobile Safari/537.36 "
        f"{mmweb} MMWEBID/1000 MicroMessenger/{ver} NetType/WIFI Language/zh_CN ABI/arm64"
    )
    accept_encoding = "gzip, deflate, br" if _supports_brotli() else "gzip, deflate"
    return {
        "User-Agent": ua,
        "X-Requested-With": "com.tencent.mm",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7",
        "Accept-Encoding": accept_encoding,
        "Referer": "https://mp.weixin.qq.com/",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin",
        "Upgrade-Insecure-Requests": "1",
    }


def check_wechat_risk_control(html: str, final_url: str = "") -> tuple[bool, str]:
    """检测页面是否为微信风控页、验证码或异常拦截页 (参考 we-mp-rss 异常特征)"""
    if not html:
        return True, "页面内容为空"
    if 'wappoc_appmsgcaptcha' in (final_url or "") or 'wappoc_appmsgcaptcha' in html:
        return True, "微信验证码拦截 (wappoc_appmsgcaptcha)"
    if 'secitptpage/verify' in (final_url or "") or 'secitptpage/verify' in html:
        return True, "微信安全验证拦截 (secitptpage/verify)"
    if "当前环境异常，完成验证后即可继续访问" in html or "当前环境异常" in html or "完成验证后即可继续访问" in html:
        return True, "当前环境异常，需完成安全验证"
    if "未知错误，请稍后再试" in html:
        return True, "未知错误，请稍后再试"
    if "你暂无权限查看此页面内容" in html:
        return True, "你暂无权限查看此页面内容"
    if "操作频繁，请稍后再试" in html or "访问过于频繁" in html:
        return True, "操作频繁，请稍后再试"
    return False, ""


def _is_permanent_article_error_html(raw_html: str) -> bool:
    """判断页面是否为作者删除、违规屏蔽或链接过期等永久性不可见状态。"""
    if not raw_html:
        return False
    return any(
        kw in raw_html
        for kw in (
            "内容已被作者删除",
            "已被作者删除",
            "该内容暂时无法查看",
            "此内容因违规无法查看",
            "此内容无法查看",
            "链接已过期",
            'id="app"',
        )
    )


def fetch_via_weread_content(review_id: str) -> tuple[str, bool]:
    """【优先通道】通过微信读书官方接口获取文章全文 HTML (腾讯内网，完全规避公众号风控网关)"""
    if not review_id:
        return "", False
    try:
        from backend.account_pool import account_pool, borrow_weread_session, get_weread_session
        s = get_weread_session()
        for attempt in range(2):
            acc_id, vid, tok, h = borrow_weread_session()
            cookie_str = h.get("Cookie") or (f"wr_vid={vid}; wr_skey={tok}" if vid and tok else "")
            web_h = {
                "Cookie": cookie_str,
                "User-Agent": DEFAULT_HEADERS.get("User-Agent", ""),
                "Referer": "https://weread.qq.com/",
                "Origin": "https://weread.qq.com",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            }
            s.cookies.clear()
            resp = s.get(
                "https://weread.qq.com/web/mp/content",
                params={"reviewId": review_id},
                headers=web_h,
                timeout=15,
            )
            if resp.status_code == 401 and attempt == 0:
                account_pool.report(acc_id, status_code=401, expected_access_token=tok)
                continue
            if resp.status_code == 200:
                html = resp.text
                if 'id="js_content"' in html or 'class="rich_media_content"' in html:
                    return html, True
            logger.warning("[WeRead Content] review_id=%s 返回 status=%s 或缺少正文", review_id, resp.status_code)
            break
    except Exception as e:
        logger.warning("[WeRead Content] 通过 review_id=%s 拉取全文失败: %s", review_id, e)
    return "", False


def fetch_via_headless_browser(url: str, proxy_url: str = None) -> tuple[str, str]:
    """【兜底通道】当直接 HTTP 请求遭遇风控时，启动无头 Chromium 模拟微信环境加载完整渲染页面 (参考 we-mp-rss Playwright 驱动)"""
    try:
        from playwright.sync_api import sync_playwright
        from backend.runtime import launch_chromium
        headers = get_wechat_mobile_headers()
        ua = headers["User-Agent"]

        launch_args = [
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
        ]
        proxy_config = None
        if proxy_url:
            proxy_config = {"server": proxy_url}

        with sync_playwright() as p:
            browser = launch_chromium(
                p.chromium,
                headless=True,
                args=launch_args,
                proxy=proxy_config,
            )
            try:
                context = browser.new_context(
                    user_agent=ua,
                    viewport={"width": 414, "height": 896},
                    extra_http_headers={"X-Requested-With": "com.tencent.mm"},
                )
                context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=25000)

                # 等待正文元素渲染
                try:
                    page.wait_for_selector("#js_content, #js_article, .rich_media_content", timeout=8000)
                except Exception:
                    pass

                # 模拟轻度滚动以触发图片懒加载
                try:
                    page.evaluate("() => window.scrollTo(0, document.body.scrollHeight / 3)")
                    page.wait_for_timeout(600)
                except Exception:
                    pass

                html = page.content()
                is_risk, reason = check_wechat_risk_control(html, page.url)
                if is_risk:
                    return "", f"浏览器渲染仍被风控拦截: {reason}"
                return html, ""
            finally:
                browser.close()
    except Exception as exc:
        return "", f"浏览器兜底抓取异常: {str(exc)}"


def fetch_wechat_article_html(url: str, review_id: str = "") -> tuple[str, str, str]:
    """多级抗风控综合抓取策略 (参考 rachelos/we-mp-rss 规范化与短链映射机制)：
    1. 短链规范化转换 (通过 reviewId 或 WeRead 接口将长 __biz 链接映射为免验证码风控的标准短链)
    2. 高仿真移动端微信 HTTP 请求 (携带 X-Requested-With、现代移动端 UA、清洗追踪参数)
    3. WeRead Web 官方接口 (若有 reviewId，尝试拉取全文)
    4. 无头 Chromium 渲染兜底 (当且仅当命中验证码或环境异常时自动接管)

    返回: (raw_html, final_url, error_message)
    """
    clean_orig_url = clean_wechat_article_url(url)
    canonical_short_url = resolve_canonical_short_url(url, review_id=review_id)
    clean_short_url = clean_wechat_article_url(canonical_short_url)

    urls_to_try = []
    if clean_short_url:
        urls_to_try.append(clean_short_url)
    if clean_orig_url and clean_orig_url not in urls_to_try:
        urls_to_try.append(clean_orig_url)

    proxies = get_proxies_dict()
    proxy_url = proxies.get("http") if proxies else None
    http_error = ""
    headers = get_wechat_mobile_headers()
    # 数据客户端只复用连接池；公众号页面本身不需要登录态，
    # 每次请求前清空 CookieJar，避免会话在多次抓取之间被服务端种下的 Cookie 污染
    client = get_data_client()

    for target_url in urls_to_try:
        try:
            client.cookies.clear()
            resp = client.get(
                target_url,
                headers=headers,
                proxies=proxies,
                timeout=25,
                allow_redirects=True,
            )
            if resp.status_code == 200:
                try:
                    raw_html = resp.content.decode("utf-8")
                except UnicodeDecodeError:
                    try:
                        raw_html = resp.content.decode("gb18030", errors="replace")
                    except Exception:
                        raw_html = resp.content.decode("utf-8", errors="replace")

                final_url = resp.url if hasattr(resp, "url") else target_url
                is_risk, reason = check_wechat_risk_control(raw_html, final_url)
                if not is_risk:
                    has_content = (
                        'id="js_content"' in raw_html
                        or 'id="js_article"' in raw_html
                        or 'picture_page_info_list' in raw_html
                    )
                    if has_content or _is_permanent_article_error_html(raw_html):
                        report_proxy_status(proxy_url, success=True)
                        return raw_html, final_url, ""
                    http_error = "页面缺少正文或未能完整解析"
                    report_proxy_status(proxy_url, success=False)
                    logger.warning("[Fetcher] HTTP 抓取失败 url=%s error=%s", target_url, http_error)
                else:
                    http_error = reason
                    report_proxy_status(proxy_url, success=False)
                    logger.warning("[Fetcher] HTTP 抓取失败 url=%s error=%s", target_url, http_error)
            else:
                http_error = f"HTTP {resp.status_code}"
                report_proxy_status(proxy_url, success=False)
                logger.warning("[Fetcher] HTTP 抓取失败 url=%s error=%s", target_url, http_error)
        except Exception as e:
            http_error = str(e)
            report_proxy_status(proxy_url, success=False)
            logger.warning("[Fetcher] HTTP 抓取失败 url=%s error=%s", target_url, http_error)

    # 微信读书官方正文通道
    if review_id:
        html, ok = fetch_via_weread_content(review_id)
        if ok:
            return html, clean_orig_url, ""

    # 无头浏览器渲染兜底
    chosen_url = clean_short_url or clean_orig_url
    logger.info(f"[Fetcher] HTTP 请求受限 ({http_error})，启用无头浏览器仿真兜底: {chosen_url}")
    browser_html, browser_error = fetch_via_headless_browser(chosen_url, proxy_url=proxy_url)
    if browser_html:
        return browser_html, chosen_url, ""

    if browser_error:
        logger.warning("[Fetcher] 无头浏览器兜底失败 url=%s error=%s", chosen_url, browser_error)

    if http_error and browser_error and "playwright" in browser_error.lower():
        return (
            "",
            clean_orig_url,
            f"{http_error}（无头浏览器兜底不可用：精简镜像未安装 Chromium，可配置代理或使用 INSTALL_BROWSERS=1 重建镜像）",
        )
    return "", clean_orig_url, http_error or browser_error or "抓取文章失败"


def _dir_has_downloaded_article(art_dir: Path) -> bool:
    """判断文章目录是否已包含有效下载产物，用于重名文章目录去重。"""
    if not art_dir.exists() or not art_dir.is_dir():
        return False
    return (
        (art_dir / "metadata.json").is_file()
        or (art_dir / "content.txt").is_file()
        or (art_dir / "data.json").is_file()
        or any(art_dir.glob("*.html"))
        or any(art_dir.glob("*.md"))
        or any(art_dir.glob("*.pdf"))
    )


def _wrap_article_html(title: str, body_html: str, meta: dict = None) -> str:
    meta_html = ""
    if isinstance(meta, dict):
        parts = []
        source = str(meta.get("source") or "").strip()
        author = str(meta.get("author") or "").strip()
        pub_str = _format_publish_time(meta.get("publish_time"), "%Y-%m-%d %H:%M")
        if source:
            parts.append(f"公众号：{escape(source)}")
        if author and author != source:
            parts.append(f"作者：{escape(author)}")
        if pub_str:
            parts.append(f"发布时间：{escape(pub_str)}")
        if parts:
            meta_html = f'<div class="article-meta">{" &nbsp;·&nbsp; ".join(parts)}</div>\n'
    return (
        '<!DOCTYPE html>\n<html lang="zh-CN">\n<head>\n'
        '  <meta charset="UTF-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        f'  <title>{escape(title)}</title>\n'
        '  <style>\n'
        '    @page { margin: 15mm 12mm; size: A4; }\n'
        '    body { max-width: 720px; margin: 0 auto; padding: 20px;\n'
        "           font-family: -apple-system, 'PingFang SC', 'Microsoft YaHei', 'Noto Sans CJK SC', 'Hiragino Sans GB', 'Helvetica Neue', sans-serif;\n"
        '           line-height: 1.8; color: #333; word-break: break-word; }\n'
        '    img, video { max-width: 100%; height: auto; display: block; margin: 14px auto;\n'
        '                 page-break-inside: avoid; break-inside: avoid; border-radius: 4px; }\n'
        '    h1, h2, h3, h4, h5, h6 { page-break-after: avoid; break-after: avoid; color: #111; }\n'
        '    h1 { font-size: 24px; margin-bottom: 16px; }\n'
        '    .article-meta { color: #666; font-size: 13px; margin: -6px 0 20px; padding-bottom: 12px; border-bottom: 1px solid #eee; }\n'
        '    blockquote { margin: 14px 0; padding: 10px 16px; background: #f8f9fa; border-left: 4px solid #07c160; color: #555; }\n'
        '    table { width: 100%; border-collapse: collapse; margin: 15px 0; }\n'
        '    th, td { border: 1px solid #ddd; padding: 8px 12px; text-align: left; }\n'
        '    th { background-color: #f2f2f2; font-weight: 600; }\n'
        '    code, pre { font-family: "SFMono-Regular", Consolas, "Liberation Mono", Menlo, monospace; background-color: #f6f8fa; border-radius: 4px; }\n'
        '    pre { padding: 12px; overflow-x: auto; line-height: 1.5; }\n'
        '    #js_content, .rich_media_content { visibility: visible !important; }\n'
        '  </style>\n</head>\n<body>\n'
        f'<h1>{escape(title)}</h1>\n'
        f'{meta_html}'
        '<div id="js_content">\n' + body_html + '\n</div>\n'
        '</body>\n</html>'
    )


def download_single_article(
    url: str,
    out_dir: Path,
    title_hint: str = "",
    _redirect_depth: int = 0,
    review_id: str = "",
    publish_time_hint=0,
) -> dict:
    """
    下载单篇文章 (具备三级抗风控抓取能力)

    Args:
        url: 文章 URL
        out_dir: 输出目录
        title_hint: 标题提示（可选）
        _redirect_depth: 内部参数，用于防止"阅读全文"跳转无限递归
        review_id: 微信读书文章 reviewId（可选，优先走免风控接口）

    Returns:
        dict: {"success": bool, "title": str, "path": str, "error": str}
    """
    MAX_REDIRECT_DEPTH = 3
    settings = get_settings()
    save_html = bool(settings.get("save_html", True))
    save_images = bool(settings.get("auto_save_images", True))
    save_markdown = bool(settings.get("save_markdown", True))
    save_pdf = bool(settings.get("save_pdf", False))
    save_videos = bool(settings.get("auto_save_videos", False))
    save_text = bool(settings.get("save_text", False))
    save_raw_html = bool(settings.get("save_raw_html", False))
    save_data_json = bool(settings.get("save_data_json", True))
    include_time_in_name = bool(settings.get("mp_filename_include_time", False))

    safe_title = sanitize(title_hint) if title_hint else "article"
    art_dir = out_dir / safe_title

    clean_url = clean_wechat_article_url(url)
    proxies = get_proxies_dict()
    proxy_url = proxies.get("http") if proxies else None

    raw_html, final_url, fetch_error = fetch_wechat_article_html(clean_url, review_id=review_id)
    if not raw_html:
        if art_dir.exists():
            shutil.rmtree(art_dir, ignore_errors=True)
        return {"success": False, "title": safe_title, "error": fetch_error or "获取页面失败", "is_permanent": False}

    # 检测是否为微信屏蔽、删除或出错页面（贴图画廊类型可能不含 js_content/js_article，但含有 picture_page_info_list）
    has_js_content = 'id="js_content"' in raw_html or 'id="js_article"' in raw_html or 'picture_page_info_list' in raw_html

    # 提取标题辅助判断
    title_tag_match = re.search(r'<title>([^<]*)</title>', raw_html, re.I)
    page_title_tag = title_tag_match.group(1).strip() if title_tag_match else ""

    is_error = False
    error_msg = ""
    is_permanent = False

    if not has_js_content:
        if any(kw in raw_html for kw in ["内容已被作者删除", "已被作者删除"]):
            is_error = True
            error_msg = "作者已删除"
            is_permanent = True
        elif any(kw in raw_html for kw in ["该内容暂时无法查看", "此内容因违规无法查看", "此内容无法查看"]):
            is_error = True
            error_msg = "内容已被微信屏蔽"
            is_permanent = True
        elif "链接已过期" in raw_html:
            is_error = True
            error_msg = "链接已过期"
            is_permanent = True
        elif "系统出错" in raw_html:
            is_error = True
            error_msg = "系统出错"
            is_permanent = False
        elif 'id="app"' in raw_html:
            is_error = True
            error_msg = "隐私保护，仅内部分享可见"
            is_permanent = True
        else:
            is_error = True
            error_msg = "页面缺少正文或未能完整解析"
            is_permanent = False

    if not is_error and any(kw in page_title_tag for kw in ["该内容暂时无法查看", "系统出错"]):
        is_error = True
        if "该内容暂时无法查看" in page_title_tag:
            error_msg = "内容已被微信屏蔽"
            is_permanent = True
        else:
            error_msg = "系统出错"
            is_permanent = False

    if is_error:
        if art_dir.exists():
            shutil.rmtree(art_dir, ignore_errors=True)
        report_proxy_status(proxy_url, success=False)
        return {"success": False, "title": safe_title, "error": error_msg, "is_permanent": is_permanent}

    # 检测"阅读全文"跳转类型文章（转载/分享文章，js_content 为空，原文 URL 在 js_share_source 的 data-url 中）
    share_source_match = re.search(r'data-url="([^"]+)"[^>]*id="js_share_source"', raw_html)
    if not share_source_match:
        share_source_match = re.search(r'id="js_share_source"[^>]*data-url="([^"]+)"', raw_html)
    if share_source_match:
        content_check = re.search(r'id="js_content"[^>]*>([\s\S]*?)</div>', raw_html)
        content_is_empty = not content_check or not content_check.group(1).strip()
        if content_is_empty and _redirect_depth < MAX_REDIRECT_DEPTH:
            original_url = unescape(share_source_match.group(1))
            original_url = clean_wechat_article_url(original_url)
            if art_dir.exists():
                shutil.rmtree(art_dir, ignore_errors=True)
            return download_single_article(
                original_url, out_dir, title_hint,
                _redirect_depth=_redirect_depth + 1,
                publish_time_hint=publish_time_hint,
            )

    # 提取封面 URL、描述和发布时间
    cover_url = ""
    cover_match = re.search(r'<meta\b[^>]*property="og:image"[^>]*content="([^"]*)"', raw_html)
    if not cover_match:
        cover_match = re.search(r'<meta\b[^>]*content="([^"]*)"[^>]*property="og:image"', raw_html)
    if cover_match:
        cover_url = normalize_url(cover_match.group(1))

    digest = ""
    digest_match = re.search(r'<meta\b[^>]*property="og:description"[^>]*content="([^"]*)"', raw_html)
    if not digest_match:
        digest_match = re.search(r'<meta\b[^>]*content="([^"]*)"[^>]*property="og:description"', raw_html)
    if digest_match:
        digest = unescape(digest_match.group(1)).strip()
        # 解开可能含有的 JS 十六进制转义符和 unicode 转义符，并替换控制字符
        digest = re.sub(r'\\x([0-9a-fA-F]{2})', lambda m: chr(int(m.group(1), 16)), digest)
        digest = re.sub(r'\\u([0-9a-fA-F]{4})', lambda m: chr(int(m.group(1), 16)), digest)
        replacements = {
            '\\n': '\n',
            '\\t': '\t',
            '\\r': '\r',
            '\\"': '"',
            "\\'": "'",
            '\\\\': '\\'
        }
        for k, v in replacements.items():
            digest = digest.replace(k, v)

    # 提取微信文章中的发布时间戳 ct；拒绝 "0"/占位值覆盖有效兜底时间戳
    publish_time = 0
    ct_match = re.search(r'\bct\s*=\s*["\']?(\d+)["\']?', raw_html)
    if ct_match:
        publish_time = _valid_publish_timestamp(ct_match.group(1))
    if not publish_time:
        pt_match = re.search(r'\bpublish_time\s*=\s*["\']?(\d+)["\']?', raw_html)
        if pt_match:
            publish_time = _valid_publish_timestamp(pt_match.group(1))
    if not publish_time:
        publish_time = _valid_publish_timestamp(publish_time_hint)
    if not publish_time:
        publish_time = int(datetime.now(timezone.utc).timestamp())

    # 从 HTML 提取标题，增加多路 Fallback 兜底（属性顺序无关）
    page_title = ""
    title_match = re.search(r'<meta\b[^>]*property="og:title"[^>]*content="([^"]*)"', raw_html)
    if not title_match:
        title_match = re.search(r'<meta\b[^>]*content="([^"]*)"[^>]*property="og:title"', raw_html)
    if title_match:
        page_title = title_match.group(1).strip()
    if not page_title:
        title_match = re.search(r'window\.title\s*=\s*["\'](.*?)["\']', raw_html)
        if title_match:
            page_title = title_match.group(1).strip()
    if not page_title:
        title_match = re.search(r'<title>([^<]*)</title>', raw_html, re.I)
        if title_match:
            page_title = title_match.group(1).strip()

    if page_title:
        safe_title = sanitize(page_title)

    # 提取公众号 source 与作者名字（提前提取以便 HTML/PDF/TXT 均包含发布时间与来源）
    source = ""
    nickname_match = re.search(r'\bnickname\s*=\s*["\']([^"\']+)["\']', raw_html)
    if nickname_match:
        source = unescape(nickname_match.group(1)).strip()
    if not source:
        nickname_match = re.search(r'class="profile_nickname"[^>]*>([^<]+)<', raw_html)
        if nickname_match:
            source = unescape(nickname_match.group(1)).strip()
    if not source:
        nickname_match = re.search(r'id="js_name"[^>]*>([^<]+)<', raw_html)
        if nickname_match:
            source = unescape(nickname_match.group(1)).strip()
    if not source or out_dir.name != "url_download":
        source = out_dir.name

    author = ""
    author_match = re.search(r'\bauthor\s*=\s*["\']([^"\']+)["\']', raw_html)
    if author_match:
        author = unescape(author_match.group(1)).strip()
    if not author:
        author_match = re.search(r'class="rich_media_meta rich_media_meta_text"[^>]*>([^<]+)<', raw_html)
        if author_match:
            author = unescape(author_match.group(1)).strip()

    file_base = _build_article_file_base(safe_title, publish_time, include_time_in_name)
    art_dir = out_dir / file_base
    if _dir_has_downloaded_article(art_dir):
        counter = 1
        while _dir_has_downloaded_article(out_dir / f"{file_base}_{counter}"):
            counter += 1
        art_dir = out_dir / f"{file_base}_{counter}"

    art_dir.mkdir(parents=True, exist_ok=True)
    media_dir = art_dir / "media"
    if save_images or save_videos:
        media_dir.mkdir(parents=True, exist_ok=True)

    # 提取正文区域
    content_html = extract_article_content(raw_html)

    # 内容过滤：屏蔽广告块、二维码、以及被当作小节标题的横幅图片。
    # 只影响「清洗后」的产物（.html / content.txt / .md / PDF），
    # _raw.html 与 data.json 仍保留原始正文，方便回头重跑。
    try:
        from backend.content_filter import filter_article_html

        filtered_html = filter_article_html(content_html)
    except Exception as exc:  # noqa: BLE001
        logger.warning("内容过滤失败，使用原始正文: %s", exc)
        filtered_html = content_html

    video_iframes = _extract_video_iframes(raw_html)
    video_urls = _extract_video_urls(raw_html)

    # 下载图片
    url_map = {}
    image_stats = {
        "expected": 0,
        "saved": 0,
        "failed": 0,
        "skipped": 0,
        "filtered_reasons": {},
        "filtered_files": [],
    }
    if save_images:
        img_urls = set()
        kept_images: list = []

        # 优先下载封面图
        if cover_url:
            image_stats["expected"] += 1
            cover_ext = get_ext(cover_url) or "jpg"
            cover_filename = f"cover.{cover_ext}"
            real_cover = download_resource(
                cover_url,
                media_dir / cover_filename,
                timeout=IMAGE_TIMEOUT,
                retries=IMAGE_RETRIES,
                referer=IMAGE_REFERER,
            )
            if real_cover:
                url_map[cover_url] = f"media/{real_cover}"
                image_stats["saved"] += 1
            else:
                image_stats["failed"] += 1

        # 仅在文章正文 content_html 内提取图片，避免下载外部页眉、页脚、微信小图标等多余资源
        for m in re.finditer(r'data-src="([^"]*mmbiz[^"]*)"', content_html):
            img_urls.add(normalize_url(m.group(1)))
        for m in re.finditer(r'src="([^"]*mmbiz[^"]*)"', content_html):
            img_urls.add(normalize_url(m.group(1)))

        video_covers = {normalize_url(v["cover"]) for v in video_iframes if v.get("cover")}
        img_urls = {u for u in img_urls if u not in video_covers}

        # 排序后再编号：集合迭代顺序不稳定，落盘文件名需可复现。
        ordered = sorted(u for u in img_urls if u not in url_map)
        image_stats["expected"] += len(ordered)

        def _fetch(item):
            index, img_url = item
            real = download_resource(
                img_url,
                media_dir / f"img_{index:03d}.{get_ext(img_url)}",
                timeout=IMAGE_TIMEOUT,
                retries=IMAGE_RETRIES,
                referer=IMAGE_REFERER,
            )
            return img_url, real

        # 并发 4 路下载并逐张筛除坏图/小图标/长条/纯色/透明/同篇重复图
        if ordered:
            with ThreadPoolExecutor(
                max_workers=IMAGE_CONCURRENCY, thread_name_prefix="img-dl"
            ) as pool:
                for img_url, real_img in pool.map(_fetch, list(enumerate(ordered, 1))):
                    if not real_img:
                        image_stats["failed"] += 1
                        continue
                    reason = _judge_saved_image(media_dir / real_img, kept_images)
                    if reason:
                        try:
                            (media_dir / real_img).unlink()
                        except OSError:
                            pass
                        image_stats["skipped"] += 1
                        reasons = image_stats["filtered_reasons"]
                        reasons[reason] = reasons.get(reason, 0) + 1
                        image_stats["filtered_files"].append({"file": real_img, "reason": reason})
                        continue
                    url_map[img_url] = f"media/{real_img}"
                    image_stats["saved"] += 1

    # 下载视频
    if save_videos:
        video_items = []
        used_video_urls = set()
        grouped_urls = _group_video_urls(video_urls)
        for idx, video in enumerate(video_iframes):
            candidates = grouped_urls[idx] if idx < len(grouped_urls) else []
            vid_url = _choose_video_url(candidates)
            if vid_url and vid_url not in used_video_urls:
                video_items.append({**video, "url": vid_url})
                used_video_urls.add(vid_url)

        if not video_items:
            for group in grouped_urls:
                vid_url = _choose_video_url(group)
                if vid_url not in used_video_urls:
                    video_items.append({"vid": "", "iframe": "", "src": "", "cover": "", "url": vid_url})
                    used_video_urls.add(vid_url)

        for i, video in enumerate(video_items, 1):
            vid_url = video["url"]
            ext = get_ext(vid_url) or "mp4"
            ext = get_video_ext(vid_url) if ext == "jpg" else ext
            fname = f"video_{i}.{ext}"
            real_video = download_resource(vid_url, media_dir / fname)
            if real_video:
                fname = real_video
                url_map[vid_url] = f"media/{fname}"
                if video.get("src"):
                    url_map[video["src"]] = f"media/{fname}"
                poster_attr = ""
                if save_images and video.get("cover"):
                    cover_ext = get_ext(video["cover"])
                    cover_name = f"video_cover_{i}.{cover_ext}"
                    real_cover = download_resource(video["cover"], media_dir / cover_name)
                    if real_cover:
                        poster_attr = f' poster="media/{real_cover}"'
                        url_map[video["cover"]] = f"media/{real_cover}"
                url_map[f"__video_iframe__{video.get('vid', i)}"] = (
                    video,
                    f'<video controls src="media/{fname}"{poster_attr}></video>',
                )

    # 替换 URL
    localized = filtered_html
    for orig, local in url_map.items():
        if orig.startswith("__video_iframe__"):
            video, video_tag = local
            localized = replace_video_iframe(localized, video, video_tag)
        else:
            localized = replace_variants(localized, orig, local)
    # 同时处理 data-src -> src 替换
    localized = re.sub(r'data-src="([^"]*)"', r'src="\1"', localized)

    doc_meta = {
        "title": page_title or safe_title,
        "author": author,
        "source": source,
        "cover_url": cover_url,
        "publish_time": publish_time,
    }

    # 生成离线 HTML（开启离线 HTML 或需要导出 PDF 时构建）
    html_path = None
    full_html = ""
    if save_html or save_pdf:
        full_html = _wrap_article_html(page_title or safe_title, localized, meta=doc_meta)
    if save_html:
        html_path = art_dir / f"{file_base}.html"
        html_path.write_text(full_html, encoding="utf-8")

    # 生成并保存原始 HTML (保持外部资源链接不变)
    raw_html_path = None
    raw_localized = ""
    if save_raw_html or save_data_json:
        raw_localized = re.sub(r'data-src="([^"]*)"', r'src="\1"', content_html)
    if save_raw_html:
        raw_full_html = _wrap_article_html(page_title or safe_title, raw_localized, meta=doc_meta)
        raw_html_path = art_dir / f"{file_base}_raw.html"
        raw_html_path.write_text(raw_full_html, encoding="utf-8")

    data_json_path = None
    if save_data_json:
        new_json_data = {
            "source": source,
            "author": author,
            "title": page_title or safe_title,
            "url": url,
            "cover_url": cover_url,
            "publish_time": publish_time,
            "content": raw_localized,
        }
        data_json_path = art_dir / "data.json"
        data_json_path.write_text(json.dumps(new_json_data, ensure_ascii=False, indent=2), encoding="utf-8")

    # 保存纯文本内容（按需开启）
    text_file_path = None
    if save_text:
        clean_text = clean_html_to_text(filtered_html)
        header_lines = [f"标题：{page_title or safe_title}"]
        if source:
            header_lines.append(f"公众号：{source}")
        if author and author != source:
            header_lines.append(f"作者：{author}")
        pub_str = _format_publish_time(publish_time, "%Y-%m-%d %H:%M")
        if pub_str:
            header_lines.append(f"发布时间：{pub_str}")
        text_file_path = art_dir / "content.txt"
        text_file_path.write_text("\n".join(header_lines) + "\n\n" + clean_text, encoding="utf-8")

    # 1. 保存 Markdown (.md) 文件
    md_file_path = None
    if save_markdown:
        try:
            md_text = html_to_markdown(filtered_html, meta=doc_meta, media_map=url_map)
            md_file_path = art_dir / f"{file_base}.md"
            md_file_path.write_text(md_text, encoding="utf-8")
        except Exception:
            pass

    # 2. 导出 PDF (.pdf) 文件
    pdf_file_path = None
    if save_pdf:
        tmp_pdf_html = None
        try:
            target_pdf = art_dir / f"{file_base}.pdf"
            source_html = html_path
            if source_html is None:
                tmp_pdf_html = art_dir / f".{file_base}.pdf_tmp.html"
                tmp_pdf_html.write_text(full_html, encoding="utf-8")
                source_html = tmp_pdf_html
            if export_html_to_pdf(source_html, target_pdf, title=page_title or safe_title):
                pdf_file_path = target_pdf
        except Exception:
            pass
        finally:
            if tmp_pdf_html is not None:
                try:
                    tmp_pdf_html.unlink(missing_ok=True)
                except OSError:
                    pass

    has_html = bool(html_path and html_path.exists())
    has_raw_html = bool(raw_html_path and raw_html_path.exists())
    has_data_json = bool(data_json_path and data_json_path.exists())
    has_text = bool(text_file_path and text_file_path.exists())
    has_md = bool(md_file_path and md_file_path.exists())
    has_pdf = bool(pdf_file_path and pdf_file_path.exists())

    # 保存元数据
    meta = {
        "title": safe_title,
        "url": url,
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "publish_time": publish_time,
        "publish_time_str": _format_publish_time(publish_time, "%Y-%m-%d %H:%M"),
        "cover_url": cover_url,
        "round_head_img": extract_account_avatar(raw_html),
        "avatar_account_id": extract_avatar_account_id(raw_html),
        "digest": digest,
        "source": source,
        "author": author,
        "images": image_stats,
        "resources_count": len(url_map),
        "videos_count": len(video_iframes),
        "leftover_urls": len(find_mmbiz_urls(localized)),
        "has_html": has_html,
        "html_file": f"{file_base}.html" if has_html else "",
        "has_raw_html": has_raw_html,
        "raw_html_file": f"{file_base}_raw.html" if has_raw_html else "",
        "has_data_json": has_data_json,
        "has_clean_text": has_text,
        "clean_text_file": "content.txt" if has_text else "",
        "has_markdown": has_md,
        "markdown_file": f"{file_base}.md" if has_md else "",
        "has_pdf": has_pdf,
        "pdf_file": f"{file_base}.pdf" if has_pdf else "",
    }
    (art_dir / "metadata.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )

    return {
        "success": True,
        "title": safe_title,
        "source": source,
        "author": author or source,
        "path": str(art_dir),
        "images": image_stats,
        "resources": len(url_map),
        "cover_url": cover_url,
        "digest": digest,
        "publish_time": publish_time,
        "has_html": has_html,
        "html_path": str(html_path) if has_html else "",
        "has_raw_html": has_raw_html,
        "has_text": has_text,
        "has_data_json": has_data_json,
        "has_markdown": has_md,
        "markdown_path": str(md_file_path) if has_md else "",
        "has_pdf": has_pdf,
        "pdf_path": str(pdf_file_path) if has_pdf else "",
    }
