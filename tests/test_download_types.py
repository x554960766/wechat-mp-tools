import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from flask import Flask

from backend import articles, config, content_filter, downloader, rss_feed
from backend.rss_scheduler import rss_scheduler


ARTICLE_HTML = """<!DOCTYPE html>
<html>
<head>
  <meta property="og:title" content="可配置下载类型测试" />
  <meta property="og:description" content="文章摘要" />
  <meta property="og:image" content="https://mmbiz.qpic.cn/cover.png" />
</head>
<body>
  <div id="js_content">
    <p>第一段正文内容。</p>
    <img data-src="https://mmbiz.qpic.cn/body_1.png" />
    <iframe class="video_iframe" data-vidtype="2" data-mpvid="vid_abc" data-src="https://mp.weixin.qq.com/mp/readtemplate?t=pages/video_player_tmpl&vid=vid_abc"></iframe>
  </div>
</body>
</html>
"""

# 320x320 非纯色 PNG（通过 image_filter 的 min_side=200 / min_area=80000 检查）
def _png_bytes(rgb=(30, 120, 200)):
    import io
    from PIL import Image

    img = Image.new("RGB", (320, 320), rgb)
    for x in range(0, 320, 4):
        for y in range(0, 320, 4):
            img.putpixel((x, y), (240, 80, 40))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _mock_downloader_env(monkeypatch, settings_dict):
    monkeypatch.setattr(downloader, "get_settings", lambda: dict(settings_dict))
    monkeypatch.setattr(downloader, "get_proxies_dict", lambda: None)
    monkeypatch.setattr(downloader, "report_proxy_status", lambda *a, **kw: None)
    monkeypatch.setattr(
        downloader,
        "fetch_wechat_article_html",
        lambda url, review_id="": (ARTICLE_HTML, url, ""),
    )
    monkeypatch.setattr(
        downloader,
        "_extract_video_urls",
        lambda html: ["https://mpvideo.qpic.cn/0b2e_video.mp4"],
    )

    cover_png = _png_bytes((30, 120, 200))
    body_png = _png_bytes((120, 200, 50))

    def fake_download_resource(url, path, **kwargs):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if url.endswith(".mp4"):
            path.write_bytes(b"mock-video-bytes")
        elif "cover" in url:
            path.write_bytes(cover_png)
        else:
            path.write_bytes(body_png)
        return path.name

    monkeypatch.setattr(downloader, "download_resource", fake_download_resource)


def test_default_settings_slimmer_download_types():
    assert config.DEFAULT_SETTINGS["save_html"] is True
    assert config.DEFAULT_SETTINGS["auto_save_images"] is True
    assert config.DEFAULT_SETTINGS["save_markdown"] is True
    assert config.DEFAULT_SETTINGS["save_pdf"] is False
    assert config.DEFAULT_SETTINGS["auto_save_videos"] is False
    assert config.DEFAULT_SETTINGS["save_text"] is False
    assert config.DEFAULT_SETTINGS["save_raw_html"] is False
    assert config.DEFAULT_SETTINGS["save_data_json"] is True


def test_download_with_default_settings_creates_only_html_images_md_and_metadata(tmp_path, monkeypatch):
    defaults = {
        k: config.DEFAULT_SETTINGS[k]
        for k in (
            "save_html",
            "auto_save_images",
            "save_markdown",
            "save_pdf",
            "auto_save_videos",
            "save_text",
            "save_raw_html",
            "save_data_json",
        )
    }
    _mock_downloader_env(monkeypatch, defaults)

    out_dir = tmp_path / "公众号A"
    res = downloader.download_single_article("https://mp.weixin.qq.com/s/test1", out_dir, "可配置下载类型测试")
    assert res["success"] is True
    assert res["has_html"] is True
    assert res["has_markdown"] is True
    assert res["has_pdf"] is False
    assert res["has_raw_html"] is False
    assert res["has_text"] is False
    assert res["has_data_json"] is True

    art_dir = Path(res["path"])
    assert (art_dir / f"{res['title']}.html").is_file()
    assert (art_dir / f"{res['title']}.md").is_file()
    assert (art_dir / "data.json").is_file()
    assert (art_dir / "metadata.json").is_file()
    assert (art_dir / "media").is_dir()
    assert any((art_dir / "media").glob("img_*.png"))
    assert not any((art_dir / "media").glob("video_*"))
    assert not (art_dir / f"{res['title']}_raw.html").exists()
    assert not (art_dir / "content.txt").exists()
    assert not (art_dir / f"{res['title']}.pdf").exists()

    meta = json.loads((art_dir / "metadata.json").read_text(encoding="utf-8"))
    assert meta["has_html"] is True
    assert meta["has_markdown"] is True
    assert meta["has_pdf"] is False
    assert meta["has_raw_html"] is False
    assert meta["has_clean_text"] is False
    assert meta["clean_text_file"] == ""
    assert meta["has_data_json"] is True


def test_download_with_all_types_enabled(tmp_path, monkeypatch):
    all_on = {
        "save_html": True,
        "auto_save_images": True,
        "save_markdown": True,
        "save_pdf": True,
        "auto_save_videos": True,
        "save_text": True,
        "save_raw_html": True,
        "save_data_json": True,
    }
    _mock_downloader_env(monkeypatch, all_on)

    def fake_pdf(html_path, pdf_path, title=""):
        assert Path(html_path).is_file()
        Path(pdf_path).write_bytes(b"%PDF-1.4 mock")
        return True

    monkeypatch.setattr(downloader, "export_html_to_pdf", fake_pdf)

    out_dir = tmp_path / "公众号A"
    res = downloader.download_single_article("https://mp.weixin.qq.com/s/test_all", out_dir, "全类型测试")
    assert res["success"] is True
    assert res["has_html"] is True
    assert res["has_markdown"] is True
    assert res["has_pdf"] is True
    assert res["has_raw_html"] is True
    assert res["has_text"] is True
    assert res["has_data_json"] is True

    art_dir = Path(res["path"])
    assert (art_dir / f"{res['title']}.html").is_file()
    assert (art_dir / f"{res['title']}_raw.html").is_file()
    assert (art_dir / "data.json").is_file()
    assert (art_dir / "content.txt").is_file()
    assert (art_dir / f"{res['title']}.md").is_file()
    assert (art_dir / f"{res['title']}.pdf").is_file()
    assert any((art_dir / "media").glob("img_*.png"))
    assert any((art_dir / "media").glob("video_*.mp4"))


def test_pdf_only_without_save_html_cleans_up_temp_html(tmp_path, monkeypatch):
    cfg = {
        "save_html": False,
        "auto_save_images": False,
        "save_markdown": False,
        "save_pdf": True,
        "auto_save_videos": False,
        "save_text": False,
        "save_raw_html": False,
        "save_data_json": False,
    }
    _mock_downloader_env(monkeypatch, cfg)

    seen_sources = []

    def fake_pdf(html_path, pdf_path, title=""):
        p = Path(html_path)
        seen_sources.append((p, p.is_file()))
        Path(pdf_path).write_bytes(b"%PDF-1.4 mock")
        return True

    monkeypatch.setattr(downloader, "export_html_to_pdf", fake_pdf)

    out_dir = tmp_path / "公众号A"
    res = downloader.download_single_article("https://mp.weixin.qq.com/s/pdf_only", out_dir, "仅PDF")
    assert res["success"] is True
    assert res["has_html"] is False
    assert res["has_pdf"] is True
    assert len(seen_sources) == 1
    assert seen_sources[0][1] is True

    art_dir = Path(res["path"])
    assert (art_dir / f"{res['title']}.pdf").is_file()
    assert list(art_dir.glob("*.html")) == []
    assert list(art_dir.glob(".*.html")) == []
    assert not (art_dir / "media").exists()


def test_markdown_only_dedup_history_scan_rss_and_scheduler_fallbacks(tmp_path, monkeypatch):
    cfg = {
        "save_html": False,
        "auto_save_images": False,
        "save_markdown": True,
        "save_pdf": False,
        "auto_save_videos": False,
        "save_text": False,
        "save_raw_html": False,
        "save_data_json": False,
    }
    _mock_downloader_env(monkeypatch, cfg)

    out_dir = tmp_path / "公众号A"
    res1 = downloader.download_single_article("https://mp.weixin.qq.com/s/md_1", out_dir, "仅MD文章")
    res2 = downloader.download_single_article("https://mp.weixin.qq.com/s/md_2", out_dir, "仅MD文章")
    dir1 = Path(res1["path"])
    dir2 = Path(res2["path"])
    assert dir1.name == "可配置下载类型测试"
    assert dir2.name == "可配置下载类型测试_1"
    assert not (dir1 / "media").exists()
    assert (dir1 / "可配置下载类型测试.md").is_file()

    # 1. 历史扫描可识别无 .html 的目录
    monkeypatch.setattr(articles, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(articles, "get_settings", lambda: {"download_dir": str(tmp_path)})
    history = []
    changed = articles._sync_history_from_disk(history)
    assert changed is True
    assert len(history) == 2
    by_path = {item["path"]: item for item in history}
    assert by_path[str(dir1)]["has_html"] is False
    assert by_path[str(dir1)]["has_markdown"] is True
    assert by_path[str(dir1)]["has_pdf"] is False

    # 2. RSS Feed 回落读取 .md
    body = rss_feed._read_content({"path": str(dir1)}, "http://localhost/")
    assert "第一段正文内容" in body

    # 3. RSS Scheduler 上传回落读取 metadata + .md
    upload_data = rss_scheduler._read_downloaded_article_data(str(dir1), {"account": "公众号A"})
    assert upload_data is not None
    assert upload_data["title"] == "可配置下载类型测试"
    assert upload_data["url"] == "https://mp.weixin.qq.com/s/md_1"
    assert "第一段正文内容" in upload_data["content"]

    # 4. serve-file 白名单支持 .txt（并可用于文本文件访问）
    (dir1 / "note.txt").write_text("hello", encoding="utf-8")
    app = Flask(__name__)
    app.register_blueprint(articles.articles_bp)
    client = app.test_client()
    resp = client.get(f"/api/articles/serve-file?path={dir1 / 'note.txt'}")
    assert resp.status_code == 200
    assert resp.get_data(as_text=True) == "hello"


def test_content_filter_refilter_does_not_create_content_txt_when_disabled(tmp_path, monkeypatch):
    art_dir = tmp_path / "公众号A" / "文章1"
    art_dir.mkdir(parents=True)
    html_file = art_dir / "文章1.html"
    html_file.write_text(
        '<html><body><div id="js_content"><p>正文</p><div id="js_pc_qr_code">扫码</div></div></body></html>',
        encoding="utf-8",
    )

    monkeypatch.setattr(content_filter, "filter_article_html", lambda s: s.replace('<div id="js_pc_qr_code">扫码</div>', ""))
    monkeypatch.setattr(config, "get_settings", lambda: {"save_text": False})

    res = content_filter.refilter_existing(tmp_path, dry_run=False, force=True)
    assert res["changed"] == 1
    assert res["content_updated"] == 0
    assert not (art_dir / "content.txt").exists()
