"""Independent, persistent per-author queue. Never shares legacy task cancellation."""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
import uuid

from backend.douyin_rules import RuleError, content_kind, normalize_rules, select_items
from backend.media_output import (receipt_path, allocate_media_path, media_item_lock,
                                  known_media_paths, finish_media, publication_stamp)

TERMINAL = {"completed", "partial_failed", "failed", "needs_attention", "cancelled"}
ACTIVE = {"collecting", "ranking", "downloading", "pausing", "cancelling"}


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".writing")
    with open(temporary, "w", encoding="utf-8") as stream:
        os.chmod(temporary, 0o600)
        json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def safe_message(error):
    if isinstance(error, RuleError):
        return str(error)
    text = str(error)
    code = re.search(r"\b(?:HTTP |status[=: ]*)(401|403|404|408|429|5\d\d)\b", text, re.I)
    return f"请求失败（{code.group(1) if code else type(error).__name__}），请检查网络、登录状态或资源可用性后重试"


class Interrupted(Exception):
    def __init__(self, action):
        self.action = action


class JobContext:
    def __init__(self, manager, job_id):
        self.manager, self.id = manager, job_id

    @property
    def job(self):
        with self.manager.lock:
            return copy.deepcopy(self.manager.jobs[self.id])

    def checkpoint(self):
        with self.manager.lock:
            job = self.manager.jobs[self.id]
            if job.get("cancel_requested"):
                raise Interrupted("cancelled")
            if job.get("pause_requested"):
                raise Interrupted("paused")
            if job.get("yield_requested") or self.manager.stopping:
                raise Interrupted("queued")

    def update(self, **changes):
        with self.manager.lock:
            job = self.manager.jobs[self.id]
            # A late progress callback must not hide a requested pause/cancel.
            if job.get("cancel_requested"):
                changes.pop("status", None)
            elif job.get("pause_requested") or job.get("yield_requested"):
                changes.pop("status", None)
            job.update(changes)
            self.manager._changed(job)

    def log(self, message):
        # Client diagnostics can include signed CDN URLs. Keep only readable text.
        message = re.sub(r"https?://\S+", "[资源地址]", str(message))
        message = re.sub(r"(?i)(cookie|authorization|sessionid|token)[=:][^\s,;]+", r"\1=[已隐藏]", message)
        with self.manager.lock:
            job = self.manager.jobs[self.id]
            sequence = job.get("log_seq", 0) + 1
            job["log_seq"] = sequence
            job.setdefault("logs", []).append({"seq": sequence, "time": time.strftime("%H:%M:%S"), "text": message[:500]})
            job["logs"] = job["logs"][-150:]
            self.manager._changed(job)

    def wait(self, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.checkpoint()
            self.manager.wake.wait(min(.15, max(0, deadline - time.monotonic())))
            self.manager.wake.clear()
        self.checkpoint()

    @property
    def manifest_path(self):
        return self.manager.directory / "manifests" / (self.id + ".json")

    def load_manifest(self):
        if self.manifest_path.exists():
            return json.loads(self.manifest_path.read_text(encoding="utf-8"))
        return None

    def save_manifest(self, manifest):
        atomic_json(self.manifest_path, manifest)


class DownloadQueue:
    def __init__(self, directory, runner, *, external_busy=lambda: False, activity_lock=None, autostart=True):
        self.directory = Path(directory)
        self.path = self.directory / "queue.json"
        self.runner = runner
        self.external_busy = external_busy
        self.activity_lock = activity_lock or threading.RLock()
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.jobs = {}
        self.running = {}
        self.mode = "parallel"
        self.revision = 0
        self.stopping = False
        self.load_error = None
        self.thread = None
        self._load()
        if autostart:
            self.start()

    def _load(self):
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("schema") != 1 or not isinstance(data.get("jobs"), list):
                raise ValueError("unsupported queue file")
            self.mode = data.get("mode", "parallel") if data.get("mode") in ("parallel", "serial") else "parallel"
            self.revision = int(data.get("revision", 0))
            for job in data["jobs"]:
                if not isinstance(job, dict) or not re.fullmatch(r"[a-f0-9]{32}", job.get("id", "")):
                    raise ValueError("invalid job")
                job["pause_requested"] = job["cancel_requested"] = job["yield_requested"] = False
                if job["status"] not in TERMINAL:
                    job["status"] = "paused"
                    job["message"] = "应用已重启，点击继续以恢复未完成任务"
                self.jobs[job["id"]] = job
        except Exception:
            self.jobs = {}
            self.load_error = "下载队列记录无法读取，原文件已保留。请先备份并修复队列记录"

    def start(self):
        with self.lock:
            if self.thread and self.thread.is_alive():
                return
            self.thread = threading.Thread(target=self._schedule, name="douyin-queue", daemon=True)
            self.thread.start()

    def _save(self):
        if self.load_error:
            raise RuleError(self.load_error)
        self.directory.mkdir(parents=True, exist_ok=True)
        os.chmod(self.directory, 0o700)
        atomic_json(self.path, {"schema": 1, "revision": self.revision, "mode": self.mode, "jobs": list(self.jobs.values())})

    def _changed(self, job=None):
        self.revision += 1
        if job is not None:
            job["revision"] = self.revision
            job["updated_at"] = time.time()
        self._save()
        self.wake.set()

    def enqueue(self, authors, rules=None, mode=None):
        if not isinstance(authors, list) or not 1 <= len(authors) <= 100:
            raise RuleError("请一次选择 1 至 100 位博主")
        validated = normalize_rules(rules)
        clean = []
        for author in authors:
            if not isinstance(author, dict):
                raise RuleError("博主资料格式错误")
            uid = str(author.get("sec_uid", ""))
            if not re.fullmatch(r"[A-Za-z0-9_-]{3,256}", uid):
                raise RuleError("博主 ID 无效")
            clean.append({"sec_uid": uid, "nickname": str(author.get("nickname") or "读取博主信息中")[:120]})
        if mode is not None and mode not in ("parallel", "serial"):
            raise RuleError("未知下载方式")
        with self.lock:
            if self.load_error:
                raise RuleError(self.load_error)
            pending = sum(j["status"] not in TERMINAL for j in self.jobs.values())
            if pending + len(clean) > 500:
                raise RuleError("待处理博主已达到 500 位，请先完成部分任务")
            # Relative ranges are frozen per task, but do not let a changed current
            # second bypass double-click deduplication of otherwise identical rules.
            fingerprint_rules = {k: v for k, v in validated.items() if k not in ("snapshot_at", "after", "before")}
            signature = hashlib.sha256(json.dumps(fingerprint_rules, sort_keys=True).encode()).hexdigest()
            added, existing = [], []
            for author in clean:
                duplicate = next((j for j in self.jobs.values() if j["sec_uid"] == author["sec_uid"] and j["signature"] == signature and j["status"] not in TERMINAL), None)
                if duplicate:
                    existing.append(duplicate["id"])
                    continue
                job_id = uuid.uuid4().hex
                job = {"id": job_id, **author, "rules": validated.copy(), "signature": signature,
                       "status": "queued", "created_at": time.time(), "total": None, "completed": 0,
                       "downloaded": 0, "skipped": 0, "failed": 0, "scanned": 0, "pages": 0,
                       "message": "等待下载位置", "current_title": "", "save_path": "", "coverage": {},
                       "logs": [], "log_seq": 0, "pause_requested": False, "cancel_requested": False,
                       "yield_requested": False}
                self.jobs[job_id] = job
                added.append(job_id)
                self._changed(job)
            if mode:
                self._set_mode(mode)
            return {"added": added, "existing": existing}

    def _set_mode(self, mode):
        self.mode = mode
        if mode == "serial":
            for job_id in list(self.running)[1:]:
                job = self.jobs[job_id]
                if not job.get("pause_requested") and not job.get("cancel_requested"):
                    job.update(yield_requested=True, status="pausing", message="正在切换为依次排队")
                    self._changed(job)
        self._changed()

    def set_mode(self, mode):
        if mode not in ("serial", "parallel"):
            raise RuleError("未知下载方式")
        with self.lock:
            self._set_mode(mode)

    def has_active(self):
        with self.lock:
            return bool(self.running)

    def control(self, job_id, action):
        if action not in ("pause", "resume", "cancel", "retry"):
            raise RuleError("未知操作")
        with self.lock:
            job = self.jobs.get(job_id)
            if not job:
                raise KeyError(job_id)
            active = job_id in self.running
            if action == "pause" and job["status"] not in TERMINAL:
                job["pause_requested"] = True
                job["status"] = "pausing" if active else "paused"
                job["message"] = "正在安全停止当前资源" if active else "已暂停"
            elif action == "cancel" and job["status"] not in TERMINAL:
                job["cancel_requested"] = True
                job["status"] = "cancelling" if active else "cancelled"
                job["message"] = "正在取消，已完成文件保留" if active else "已取消，已完成文件保留"
            elif action in ("resume", "retry"):
                if active:
                    raise RuleError("任务正在停止，请稍后继续")
                allowed = ("paused",) if action == "resume" else ("failed", "partial_failed", "needs_attention", "cancelled")
                if job["status"] not in allowed:
                    raise RuleError("当前任务无需此操作")
                job.update(status="queued", pause_requested=False, cancel_requested=False, yield_requested=False,
                           message="等待恢复下载", failed=0)
            self._changed(job)

    def snapshot(self, since=0):
        with self.lock:
            jobs = []
            for job in self.jobs.values():
                if job.get("revision", 0) <= since and since:
                    continue
                public = {key: copy.deepcopy(value) for key, value in job.items()
                          if key not in ("logs", "signature", "pause_requested", "cancel_requested", "yield_requested")}
                jobs.append(public)
            return {"revision": self.revision, "mode": self.mode, "jobs": jobs,
                    "order": list(self.jobs), "running": len(self.running), "error": self.load_error,
                    "legacy_busy": bool(self.external_busy())}

    def logs(self, job_id, since=0):
        with self.lock:
            if job_id not in self.jobs:
                raise KeyError(job_id)
            job = self.jobs[job_id]
            return {"logs": copy.deepcopy([line for line in job["logs"] if line["seq"] > since]), "cursor": job["log_seq"]}

    def _schedule(self):
        while not self.stopping:
            with self.activity_lock:
                with self.lock:
                    if not self.load_error and not self.external_busy():
                        limit = 5 if self.mode == "parallel" else 1
                        busy_authors = {self.jobs[job_id]["sec_uid"] for job_id in self.running}
                        for job in list(self.jobs.values()):
                            if len(self.running) >= limit:
                                break
                            if job["status"] != "queued" or job["sec_uid"] in busy_authors:
                                continue
                            job.update(status="collecting", message="正在读取作品列表", yield_requested=False)
                            self._changed(job)
                            worker = threading.Thread(target=self._run, args=(job["id"],), name="douyin-author-" + job["id"][:6], daemon=True)
                            self.running[job["id"]] = worker
                            busy_authors.add(job["sec_uid"])
                            worker.start()
            self.wake.wait(.3)
            self.wake.clear()

    def _run(self, job_id):
        ctx = JobContext(self, job_id)
        try:
            ctx.checkpoint()
            self.runner(ctx)
            ctx.checkpoint()
            job = ctx.job
            ctx.update(status="partial_failed" if job["failed"] else "completed",
                       message=f"完成 {job['completed']} 条，失败 {job['failed']} 条" if job["total"] else "没有符合条件的作品")
        except Interrupted as exc:
            with self.lock:
                job = self.jobs[job_id]
                job.update(status=exc.action, yield_requested=False,
                           message={"paused": "已暂停，可继续", "cancelled": "已取消，已完成文件保留", "queued": "等待下载位置"}[exc.action])
                self._changed(job)
        except RuleError as exc:
            ctx.update(status="needs_attention", message=str(exc), coverage=getattr(exc, "coverage", ctx.job.get("coverage", {})))
            ctx.log(str(exc))
        except Exception as exc:
            ctx.update(status="failed", message=safe_message(exc))
            ctx.log(safe_message(exc))
        finally:
            with self.lock:
                self.running.pop(job_id, None)
                job = self.jobs[job_id]
                # User control wins over a late network failure. Never leave a
                # non-running worker in a transitional "pausing" state.
                if job.get("cancel_requested"):
                    job.update(status="cancelled", message="已取消，已完成文件保留")
                    self._changed(job)
                elif job.get("pause_requested"):
                    job.update(status="paused", message="已暂停，可继续")
                    self._changed(job)
                elif job.get("yield_requested"):
                    job.update(status="queued", yield_requested=False, message="等待下载位置")
                    self._changed(job)
                self.wake.set()

    def close(self, timeout=5):
        self.stopping = True
        self.wake.set()
        if self.thread:
            self.thread.join(timeout)
        for thread in list(self.running.values()):
            thread.join(timeout)


class ProfileRunner:
    """Application adapter. Injected client/transfer support hermetic testing."""
    def __init__(self, target, client_factory, parse_media, clean_filename, transfer, *, history=None,
                 rate_seconds=1.2, bind_logger=None, text_enabled=None, folders_enabled=None, bgm_enabled=None):
        self.target = Path(target)
        self.client_factory, self.parse_media = client_factory, parse_media
        self.clean_filename, self.transfer = clean_filename, transfer
        self.history, self.rate_seconds, self.bind_logger = history, rate_seconds, bind_logger
        self.text_enabled = text_enabled or (lambda: False)
        self.folders_enabled = folders_enabled or (lambda: False)
        self.bgm_enabled = bgm_enabled or (lambda: True)
        self.api_lock = threading.Lock()
        self.next_request = 0.0

    def _request(self, ctx, function, *args):
        for attempt in range(3):
            ctx.checkpoint()
            # Rate-limit API call starts globally; do not serialize their latency.
            with self.api_lock:
                delay = max(0, self.next_request - time.monotonic())
                self.next_request = max(self.next_request, time.monotonic()) + self.rate_seconds
            ctx.wait(delay)
            try:
                result = function(*args)
                ctx.checkpoint()
                return result
            except (Interrupted, RuleError):
                raise
            except Exception:
                if attempt == 2:
                    raise
                ctx.log(f"请求暂时失败，正在重试（{attempt + 1}/2）")
                ctx.wait(2 ** (attempt + 1))

    def __call__(self, ctx):
        if self.bind_logger:
            self.bind_logger(ctx.log)
        client = None
        try:
            client = self.client_factory()
            manifest = ctx.load_manifest()
            if manifest is None:
                manifest = self._collect(ctx, client)
                ctx.save_manifest(manifest)
            ctx.checkpoint()
            directory = self.target / manifest["directory"]
            directory.mkdir(parents=True, exist_ok=True)
            if directory.resolve() != self.target.resolve():
                atomic_json(receipt_path(self.target, directory, "identity"), {"directory": str(directory), "sec_uid": ctx.job["sec_uid"], "nickname": manifest["profile"]["nickname"]})
            rules = dict(ctx.job["rules"])
            rules["text"] = rules["text"] and self.text_enabled()
            if rules["text"]:
                self._write_text(directory / ("博主资料_" + hashlib.sha256(ctx.job["sec_uid"].encode()).hexdigest()[:8] + ".txt"), f"昵称：{manifest['profile']['nickname']}\n简介：{manifest['profile']['signature']}\n主页：https://www.douyin.com/user/{ctx.job['sec_uid']}\n")
            ctx.update(status="downloading", nickname=manifest["profile"]["nickname"], total=len(manifest["items"]),
                       coverage=manifest["coverage"], save_path=str(directory), message="正在下载作品")
            complete = downloaded = skipped = failures = 0
            for entry in manifest["items"]:
                ctx.checkpoint()
                ctx.update(current_title=entry["description"][:120], message="正在下载作品")
                try:
                    try:
                        did_download = self._save_item(ctx, entry, directory, rules, manifest["profile"]["nickname"])
                    except Interrupted:
                        raise
                    except Exception:
                        # Resume preserves the chosen IDs and ranking snapshot,
                        # but CDN signatures may have expired while paused.
                        if not (rules["videos"] or rules["images"]) or not hasattr(client, "get_video_detail"):
                            raise
                        ctx.log("资源地址不完整或已失效，正在刷新当前作品详情后重试")
                        refreshed = self._request(ctx, client.get_video_detail, entry["id"])
                        refreshed_id = str(refreshed.get("aweme_id") or refreshed.get("awemeId") or "")
                        if refreshed_id != entry["id"]:
                            raise RuleError("刷新资源返回的作品 ID 不一致，未继续写入")
                        self._refresh_media(entry, refreshed)
                        ctx.save_manifest(manifest)
                        did_download = self._save_item(ctx, entry, directory, rules, manifest["profile"]["nickname"])
                    complete += 1
                    downloaded += int(did_download)
                    skipped += int(not did_download)
                    ctx.log(f"{'已保存' if did_download else '已有完整资源，跳过'}：{entry['description'][:70] or entry['id']}")
                except Interrupted:
                    raise
                except Exception as exc:
                    failures += 1
                    ctx.log(f"作品 {entry['id']} 保存失败：{safe_message(exc)}")
                ctx.update(completed=complete, downloaded=downloaded, skipped=skipped, failed=failures)
                ctx.wait(.25 if self.rate_seconds else 0)
            if self.history and complete:
                self.history(manifest["profile"]["nickname"] + "的主页作品", "主页队列", directory, 0)
        finally:
            if client is not None and hasattr(client, "session"):
                client.session.close()
            if self.bind_logger:
                self.bind_logger(None)

    def _collect(self, ctx, client):
        job, collected, seen, cursors = ctx.job, [], set(), set()
        detail = self._request(ctx, client.get_user_detail, job["sec_uid"])
        profile = detail.get("user") if isinstance(detail, dict) else None
        if not isinstance(profile, dict):
            raise RuleError("无法读取博主资料，请检查登录状态后重试；未开始下载")
        expected_posts = profile.get("aweme_count")
        name = str(profile.get("nickname") or job["nickname"])
        profile = {"nickname": name, "signature": str(profile.get("signature") or "")}
        ctx.update(nickname=name)
        cursor = 0
        for page in range(1, 10001):
            ctx.checkpoint()
            if str(cursor) in cursors:
                raise RuleError("接口返回重复分页游标，主页列表未完整获取；未开始下载")
            cursors.add(str(cursor))
            items, next_cursor, has_more = self._request(ctx, client.get_user_videos, job["sec_uid"], cursor)
            if not isinstance(items, list):
                raise RuleError("作品列表格式异常，无法确认排名范围")
            fresh = 0
            for item in items:
                if not isinstance(item, dict):
                    raise RuleError("作品列表格式异常，无法确认排名范围")
                item_id = str(item.get("aweme_id") or item.get("awemeId") or "")
                if not item_id:
                    raise RuleError("部分作品缺少 ID，列表不完整；未开始下载")
                if item_id not in seen:
                    seen.add(item_id)
                    collected.append(item)
                    fresh += 1
            ctx.update(scanned=len(collected), pages=page, message=f"已读取 {page} 页，{len(collected)} 条作品；正在确认完整范围")
            if not has_more:
                break
            if not items or not fresh or str(next_cursor) == str(cursor):
                raise RuleError("分页返回空白或重复内容但仍标记有下一页，统计未完成；未开始下载")
            cursor = next_cursor
        else:
            raise RuleError("作品分页超过安全上限，统计未完成；未开始下载")
        if not collected and isinstance(expected_posts, (int, float)) and expected_posts > 0:
            raise RuleError("主页显示有作品但接口未返回列表，可能存在访问限制；请检查登录状态后重试")
        ctx.update(status="ranking", message="正在按时间、类型和热门规则筛选")
        selected, coverage = select_items(collected, job["rules"])
        ctx.update(coverage=coverage)
        manifest_items = []
        for item in selected:
            item_id = str(item.get("aweme_id") or item.get("awemeId"))
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", item_id):
                raise RuleError("作品 ID 格式异常，未写入文件")
            entry = {"id": item_id, "description": str(item.get("desc") or item.get("item_title") or item.get("itemTitle") or ""),
                     "published": item.get("create_time", item.get("createTime")), "media": {},
                     "requirements": self._media_requirements(item)}
            if job["rules"]["videos"] or job["rules"]["images"]:
                # A malformed feed resource should be refreshed at the per-item
                # stage, without blocking text-only work or unrelated posts.
                try:
                    entry["media"] = self.parse_media(item)
                except Exception:
                    pass
            manifest_items.append(entry)
        # Stable identity avoids two authors with the same display name writing the same directory.
        use_folders = job["rules"].get("use_folders", self.folders_enabled()) is True
        directory = self._author_directory(job["sec_uid"], name) if use_folders else ""
        return {"schema": 2, "use_folders": use_folders, "directory": directory, "profile": profile, "items": manifest_items,
                "coverage": coverage, "snapshot_at": job["rules"]["snapshot_at"]}

    @staticmethod
    def _media_requirements(item):
        images = item.get("images") or item.get("imagesList") or item.get("imgList")
        if not images:
            post = item.get("image_post_info") or item.get("imagePostInfo") or {}
            if isinstance(post, dict):
                images = post.get("images") or post.get("imagesList")
        images = images if isinstance(images, list) else []
        live = []
        for index, image in enumerate(images):
            if not isinstance(image, dict):
                continue
            if (image.get("video") is not None or image.get("is_live_photo") or
                    image.get("isLivePhoto") or image.get("live_photo") or image.get("livePhoto")):
                live.append(index)
        return {"kind": content_kind(item), "image_count": len(images), "live_indices": live}

    def _refresh_media(self, entry, detail):
        requirements = self._media_requirements(detail)
        previous = entry.get("requirements")
        if previous:
            if previous["kind"] != requirements["kind"]:
                raise RuleError("刷新详情返回的作品类型不一致，未继续写入")
            requirements["image_count"] = max(previous["image_count"], requirements["image_count"])
            requirements["live_indices"] = sorted(set(previous["live_indices"]) | set(requirements["live_indices"]))
        entry["requirements"] = requirements
        entry["media"] = self.parse_media(detail)

    @staticmethod
    def _validate_media(entry, rules):
        if not (rules["videos"] or rules["images"]):
            return
        media = entry.get("media") or {}
        expected = entry.get("requirements") or {"kind": media.get("type"), "image_count": len(media.get("urls") or []), "live_indices": []}
        kind = expected["kind"]
        if kind not in ("video", "image") or media.get("type") != kind:
            raise RuleError("作品媒体类型或资源缺失，未标记为完成")
        urls = media.get("urls") or []
        if not isinstance(urls, list) or not urls or any(not isinstance(url, str) or not url.strip() for url in urls):
            raise RuleError("作品媒体地址不完整，未标记为完成")
        if kind == "image":
            if not expected["image_count"] or len(urls) != expected["image_count"]:
                raise RuleError(f"图片资源不完整（需要 {expected['image_count']} 张，实际 {len(urls)} 张），未标记为完成")
            live = media.get("live_photo_urls") or []
            if not isinstance(live, list) or len(live) > expected["image_count"]:
                raise RuleError("实况图片资源数量异常，未标记为完成")
            if any(index >= len(live) or not isinstance(live[index], str) or not live[index].strip() for index in expected["live_indices"]):
                raise RuleError("实况图片的视频部分缺失，未标记为完成")

    def _author_directory(self, sec_uid, nickname):
        identity = hashlib.sha256(sec_uid.encode()).hexdigest()
        suffix = "_" + identity[:10]
        if self.target.is_dir():
            for candidate in sorted(self.target.iterdir()):
                if not candidate.is_dir() or candidate.is_symlink() or not candidate.name.endswith((suffix, "_" + identity)):
                    continue
                marker = receipt_path(self.target, candidate, "identity")
                if not marker.exists():
                    marker = candidate / ".博主身份.json"
                if marker.exists():
                    try:
                        if json.loads(marker.read_text(encoding="utf-8")).get("sec_uid") != sec_uid:
                            continue
                    except (ValueError, OSError, AttributeError):
                        continue
                return candidate.name
        name = self.clean_filename(nickname, max_length=60) + suffix
        if (self.target / name).exists():
            # A mismatching identity marker must never merge two authors.
            name = self.clean_filename(nickname, max_length=60) + "_" + identity
        return name

    @staticmethod
    def _write_text(path, text):
        encoded = text.encode("utf-8")
        if path.exists() and path.read_bytes() == encoded:
            return False
        temp = path.with_name(path.name + ".writing")
        temp.write_bytes(encoded)
        os.replace(temp, path)
        return True

    def _save_item(self, ctx, entry, directory, rules, nickname):
        with media_item_lock(self.target, "douyin", entry["id"]):
            return self._save_item_locked(ctx, entry, directory, rules, nickname)

    def _save_item_locked(self, ctx, entry, directory, rules, nickname):
        self._validate_media(entry, rules)
        media = entry.get("media") or {}
        album = media.get("type") == "image"
        target_root = self.target.resolve()
        completed = known_media_paths(target_root, "douyin", entry["id"], album=album, completed=True)
        legacy = [p for p in target_root.rglob(entry["id"] + "_*")
                  if not p.is_symlink() and p.resolve().is_relative_to(target_root)
                  and (p.is_dir() if album else p.is_file() and p.suffix == ".mp4")]
        destination = allocate_media_path(target_root, "douyin", entry["id"], nickname,
                                          entry.get("published"), entry.get("description"),
                                          album=album, directory=directory, legacy_paths=completed + legacy)
        # Per-work receipts avoid lost updates when five authors share the root.
        index_path = receipt_path(target_root, target_root, entry["id"] + "-resources")
        index = {}
        old_directory = destination.parent
        for source, base in [(old_directory / ".下载资源记录.json", old_directory),
                             (receipt_path(target_root, old_directory), old_directory),
                             (index_path, target_root)]:
            try:
                loaded = json.loads(source.read_text(encoding="utf-8"))
                if source.name != ".下载资源记录.json":
                    loaded = loaded.get("entries", {})
                if isinstance(loaded, dict):
                    for key, value in loaded.items():
                        path = (base / key).resolve()
                        if path.is_relative_to(target_root):
                            index[str(path.relative_to(target_root))] = value
            except (ValueError, OSError, AttributeError):
                pass
        resources = []
        if media.get("type") == "video" and rules["videos"]:
            resources.append((destination, media["urls"][0], "video"))
        if album and rules["images"]:
            resources.extend((destination / f"{i}.jpeg", url, f"image:{i}") for i, url in enumerate(media["urls"], 1))
            resources.extend((destination / f"{i}_live.mp4", url, f"live:{i}") for i, url in enumerate(media.get("live_photo_urls") or [], 1) if url)
            if media.get("music_url") and self.bgm_enabled():
                resources.append((destination / "bgm.mp3", media["music_url"], "music"))
        changed = False
        reused_destination = destination in completed or destination in legacy
        for path, url, resource_id in resources:
            ctx.checkpoint()
            key = str(path.resolve().relative_to(target_root))
            recorded = index.get(key) or {}
            recorded = recorded if isinstance(recorded, dict) else {}
            valid = path.is_file() and path.stat().st_size > 0
            if valid and path.stat().st_size == recorded.get("size"):
                continue
            reused = (reused_destination and valid and not recorded and
                      not path.with_name(path.name + ".part").exists() and
                      not path.with_suffix(path.suffix + ".tmp").exists())
            if not reused:
                self.transfer(url, path, ctx)
            if not path.exists() or path.stat().st_size <= 0:
                raise RuleError("下载结果为空，未标记为完成")
            index[key] = {"size": path.stat().st_size, "post_id": entry["id"], "resource_id": resource_id, "legacy_reused": reused}
            atomic_json(index_path, {"directory": str(target_root), "entries": index})
            changed = changed or not reused
        if resources:
            finish_media(target_root, "douyin", entry["id"], destination)
        if rules["text"] and self.text_enabled():
            ctx.checkpoint()
            text_path = destination / "文案.txt" if album else destination.with_suffix(".txt")
            changed = self._write_text(text_path, f"发布时间：{publication_stamp(entry.get('published'))}\n作品链接：https://www.douyin.com/video/{entry['id']}\n\n{entry['description']}\n") or changed
        # Text-only selection must not leave an empty reserved video behind.
        if not resources and destination.is_file() and destination.stat().st_size == 0:
            destination.unlink()
        return changed


def stream_transfer(url, path, ctx, *, get, proxies, headers):
    """Atomic completed files; paused/cancelled .part files are safely resumable."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".part")
    for attempt in range(3):
        ctx.checkpoint()
        start = partial.stat().st_size if partial.exists() else 0
        request_headers = {**headers, "Accept-Encoding": "identity"}
        if start:
            request_headers["Range"] = f"bytes={start}-"
        try:
            with get(url, headers=request_headers, proxies=proxies, stream=True, timeout=(15, 30)) as response:
                if response.status_code == 416 and start:
                    partial.unlink(missing_ok=True)
                    raise OSError("HTTP 416")
                response.raise_for_status()
                if response.status_code not in (200, 206):
                    raise OSError(f"HTTP {response.status_code}")
                if response.status_code == 206:
                    content_range = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                    if not content_range or int(content_range[1]) != start:
                        partial.unlink(missing_ok=True)
                        raise OSError("invalid Content-Range")
                    expected_total = int(content_range[3])
                    open_mode = "ab" if start else "wb"
                else:
                    start = 0
                    expected_total = None
                    open_mode = "wb"
                length = response.headers.get("Content-Length")
                expected = int(length) if length is not None else None
                received = 0
                with open(partial, open_mode) as stream:
                    for chunk in response.iter_content(chunk_size=256 * 1024):
                        ctx.checkpoint()
                        if chunk:
                            stream.write(chunk)
                            received += len(chunk)
                ctx.checkpoint()
                size = partial.stat().st_size
                if not size or (expected is not None and received != expected) or (expected_total is not None and size != expected_total):
                    raise OSError("incomplete HTTP response")
                os.replace(partial, path)
                return size
        except Interrupted:
            raise
        except Exception:
            if attempt == 2:
                raise
            ctx.wait(2 ** attempt)
