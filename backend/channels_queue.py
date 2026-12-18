# -*- coding: utf-8 -*-
"""
微信视频号持久化并发下载队列（支持断点续传、暂停/恢复、失败重试、精确去重与失败导出）。
"""
from __future__ import annotations

import threading
import time
import urllib.parse
import uuid
from pathlib import Path

from backend.config import OUTPUT_DIR, get_settings, load_json, save_json, save_settings
from backend.media_output import media_folders_enabled

_ACTIVE_STATUSES = {"pending", "downloading"}
_TERMINAL_STATUSES = {"completed", "skipped", "failed", "cancelled"}


def _strip_snsvideoflag(url: str) -> str:
    if not url:
        return ""
    try:
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        qs.pop("X-snsvideoflag", None)
        new_q = urllib.parse.urlencode(qs, doseq=True)
        return urllib.parse.urlunparse(parsed._replace(query=new_q))
    except Exception:
        return url


def _pick_quality_url(item: dict) -> str:
    quality = str(item.get("quality") or "default").strip().lower()
    raw_base = str(item.get("url") or item.get("video_url") or "").strip()
    h265 = str(item.get("video_url_h265") or "").strip()
    h264 = str(item.get("video_url_h264") or "").strip()
    if quality == "raw":
        base = raw_base or h265 or h264
        return _strip_snsvideoflag(base)
    if quality == "h265":
        return h265 or raw_base or h264
    if quality == "h264":
        return h264 or raw_base or h265
    return raw_base or h265 or h264


class ChannelsDownloadQueue:
    """视频号持久化并发下载队列管理器。"""

    def __init__(self, queue_file: Path | None = None, *, autostart: bool = True):
        self._explicit_queue_file = Path(queue_file) if queue_file is not None else None
        self._autostart = autostart
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.stop_event = threading.Event()
        self.tasks: list[dict] = []
        self.paused_all = False
        self._active_events: dict[str, tuple[threading.Event, threading.Event]] = {}
        self._workers: dict[str, threading.Thread] = {}
        self._dispatcher: threading.Thread | None = None
        self._dirty_persist = False
        self._last_persist = 0.0
        self._load_state()
        if self._autostart and any(t.get("status") == "pending" for t in self.tasks):
            self._ensure_dispatcher()

    @property
    def queue_file(self) -> Path:
        if self._explicit_queue_file is not None:
            return self._explicit_queue_file
        from backend import channels as ch
        return Path(ch.CHANNELS_QUEUE_FILE)

    def _get_concurrency(self) -> int:
        try:
            val = int(get_settings().get("channels_download_concurrency", 2))
        except Exception:
            val = 2
        return max(1, min(4, val))

    def set_concurrency(self, n: int) -> int:
        val = max(1, min(4, int(n)))
        settings = get_settings()
        settings["channels_download_concurrency"] = val
        save_settings(settings)
        self.wake.set()
        return val

    def _load_state(self):
        data = load_json(self.queue_file, {})
        if not isinstance(data, dict):
            data = {}
        raw_tasks = data.get("tasks") if isinstance(data.get("tasks"), list) else []
        changed = False
        loaded = []
        for t in raw_tasks:
            if not isinstance(t, dict) or not t.get("id"):
                continue
            item = dict(t)
            # 上次异常退出时仍在下载中的任务回到 pending，借助 .part 断点续传自动恢复
            if item.get("status") == "downloading":
                item["status"] = "pending"
                item["speed"] = ""
                changed = True
            loaded.append(item)
        with self.lock:
            self.tasks = loaded
            self.paused_all = bool(data.get("paused_all", False))
            if changed:
                self._save_locked()

    def _save_locked(self):
        payload = {
            "paused_all": self.paused_all,
            "tasks": self.tasks[-1000:],
        }
        save_json(self.queue_file, payload)
        self._last_persist = time.monotonic()
        self._dirty_persist = False

    def _ensure_dispatcher(self):
        with self.lock:
            if not self._autostart or self.stop_event.is_set():
                return
            if self._dispatcher and self._dispatcher.is_alive():
                return
            self._dispatcher = threading.Thread(
                target=self._dispatch_loop,
                name="channels-queue-dispatcher",
                daemon=True,
            )
            self._dispatcher.start()

    def stop(self, timeout: float = 2.0):
        self.stop_event.set()
        with self.lock:
            for cancel_ev, _ in self._active_events.values():
                cancel_ev.set()
            workers = list(self._workers.values())
            disp = self._dispatcher
        self.wake.set()
        if disp and disp.is_alive():
            disp.join(timeout=timeout)
        for w in workers:
            if w.is_alive():
                w.join(timeout=timeout)

    def enqueue(self, items: list[dict], *, force: bool = False) -> dict:
        if not isinstance(items, list):
            items = [items]
        added = []
        dedup_skipped = 0
        now_ts = int(time.time())

        with self.lock:
            active_work_ids = {
                str(t.get("work_id"))
                for t in self.tasks
                if t.get("status") in _ACTIVE_STATUSES and t.get("work_id")
            }
            active_urls = {
                str(t.get("url"))
                for t in self.tasks
                if t.get("status") in _ACTIVE_STATUSES and t.get("url")
            }
            default_folders = media_folders_enabled()

            for raw in items:
                if not isinstance(raw, dict):
                    continue
                files = raw.get("files") if isinstance(raw.get("files"), list) else None
                dl_url = _pick_quality_url(raw)
                if not dl_url and not files:
                    continue

                work_id = str(raw.get("work_id") or raw.get("id") or "").strip()
                item_force = bool(raw.get("force")) or force
                if not item_force:
                    if (work_id and work_id in active_work_ids) or (dl_url and dl_url in active_urls):
                        dedup_skipped += 1
                        continue

                task_id = str(uuid.uuid4())
                task = {
                    "id": task_id,
                    "work_id": work_id,
                    "url": dl_url,
                    "title": str(raw.get("description") or raw.get("title") or raw.get("filename") or "未命名作品").strip(),
                    "author": str(raw.get("author") or raw.get("authorName") or raw.get("nickname") or "").strip(),
                    "createtime": str(raw.get("createtime") if raw.get("createtime") is not None else "").strip(),
                    "decrypt_key": raw.get("decrypt_key") or raw.get("key") or "",
                    "quality": str(raw.get("quality") or "default").strip().lower(),
                    "suffix": str(raw.get("suffix") or "").strip(),
                    "type": str(raw.get("type") or raw.get("media_type") or "").strip(),
                    "files": files,
                    "bgm_url": str(raw.get("bgm_url") or raw.get("bgmUrl") or "").strip(),
                    "cover_url": str(raw.get("cover_url") or raw.get("coverUrl") or "").strip(),
                    "duration": int(raw.get("duration") or raw.get("duration_ms") or 0),
                    "resolution": str(raw.get("resolution") or "").strip(),
                    "use_folders": raw["use_folders"] if isinstance(raw.get("use_folders"), bool) else default_folders,
                    "force": item_force,
                    "status": "paused" if self.paused_all else "pending",
                    "progress": 0,
                    "downloaded": "",
                    "total": "",
                    "speed": "",
                    "error": None,
                    "result": None,
                    "created_at": now_ts,
                    "updated_at": now_ts,
                }
                self.tasks.insert(0, task)
                added.append(task)
                if work_id:
                    active_work_ids.add(work_id)
                if dl_url:
                    active_urls.add(dl_url)

            if added:
                self._save_locked()
                if not self.paused_all:
                    self._ensure_dispatcher()

        self.wake.set()
        return {
            "added": len(added),
            "dedup_skipped": dedup_skipped,
            "task_ids": [t["id"] for t in added],
        }

    def list_state(self, status: str | None = None) -> dict:
        with self.lock:
            summary = {
                "total": len(self.tasks),
                "pending": 0,
                "downloading": 0,
                "paused": 0,
                "completed": 0,
                "skipped": 0,
                "failed": 0,
                "cancelled": 0,
            }
            for t in self.tasks:
                st = t.get("status")
                if st in summary:
                    summary[st] += 1
            if not status or status == "all":
                tasks_out = [dict(t) for t in self.tasks]
            elif status == "completed":
                tasks_out = [dict(t) for t in self.tasks if t.get("status") in ("completed", "skipped")]
            else:
                tasks_out = [dict(t) for t in self.tasks if t.get("status") == status]
            return {
                "summary": summary,
                "concurrency": self._get_concurrency(),
                "paused_all": self.paused_all,
                "tasks": tasks_out,
            }

    def _find_task_locked(self, task_id: str) -> dict | None:
        for t in self.tasks:
            if t.get("id") == task_id:
                return t
        return None

    def pause_task(self, task_id: str) -> bool:
        with self.lock:
            t = self._find_task_locked(task_id)
            if not t:
                return False
            st = t.get("status")
            if st == "pending":
                t["status"] = "paused"
                t["speed"] = ""
                t["updated_at"] = int(time.time())
                self._save_locked()
                return True
            if st == "downloading":
                evs = self._active_events.get(task_id)
                if evs:
                    evs[1].set()
                t["status"] = "paused"
                t["speed"] = ""
                t["updated_at"] = int(time.time())
                self._save_locked()
                return True
            return True

    def resume_task(self, task_id: str) -> bool:
        with self.lock:
            t = self._find_task_locked(task_id)
            if not t:
                return False
            if t.get("status") in ("paused", "failed", "cancelled"):
                t["status"] = "pending"
                t["error"] = None
                t["speed"] = ""
                t["updated_at"] = int(time.time())
                self.paused_all = False
                self._save_locked()
                self._ensure_dispatcher()
        self.wake.set()
        return True

    def cancel_task(self, task_id: str) -> bool:
        with self.lock:
            t = self._find_task_locked(task_id)
            if not t:
                return False
            evs = self._active_events.get(task_id)
            if evs:
                evs[0].set()
            if t.get("status") in ("pending", "paused", "downloading"):
                t["status"] = "cancelled"
                t["speed"] = ""
                t["updated_at"] = int(time.time())
                self._save_locked()
            return True

    def retry_task(self, task_id: str) -> bool:
        with self.lock:
            t = self._find_task_locked(task_id)
            if not t:
                return False
            if t.get("status") in ("failed", "cancelled", "paused"):
                t["status"] = "pending"
                t["error"] = None
                t["speed"] = ""
                t["updated_at"] = int(time.time())
                self.paused_all = False
                self._save_locked()
                self._ensure_dispatcher()
        self.wake.set()
        return True

    def delete_task(self, task_id: str) -> bool:
        with self.lock:
            t = self._find_task_locked(task_id)
            if not t:
                return False
            evs = self._active_events.get(task_id)
            if evs:
                evs[0].set()
            self.tasks = [x for x in self.tasks if x.get("id") != task_id]
            self._save_locked()
            return True

    def pause_all(self) -> dict:
        changed = 0
        with self.lock:
            self.paused_all = True
            for t in self.tasks:
                if t.get("status") in ("pending", "downloading"):
                    evs = self._active_events.get(t["id"])
                    if evs:
                        evs[1].set()
                    t["status"] = "paused"
                    t["speed"] = ""
                    t["updated_at"] = int(time.time())
                    changed += 1
            self._save_locked()
        return {"paused": changed}

    def resume_all(self) -> dict:
        changed = 0
        with self.lock:
            self.paused_all = False
            for t in self.tasks:
                if t.get("status") == "paused":
                    t["status"] = "pending"
                    t["updated_at"] = int(time.time())
                    changed += 1
            self._save_locked()
            if changed:
                self._ensure_dispatcher()
        self.wake.set()
        return {"resumed": changed}

    def retry_all_failed(self) -> dict:
        changed = 0
        with self.lock:
            for t in self.tasks:
                if t.get("status") == "failed":
                    t["status"] = "pending"
                    t["error"] = None
                    t["speed"] = ""
                    t["updated_at"] = int(time.time())
                    changed += 1
            if changed:
                self.paused_all = False
                self._save_locked()
                self._ensure_dispatcher()
        self.wake.set()
        return {"retried": changed}

    def clear_finished(self) -> dict:
        with self.lock:
            before = len(self.tasks)
            self.tasks = [t for t in self.tasks if t.get("status") not in ("completed", "skipped", "cancelled")]
            removed = before - len(self.tasks)
            if removed:
                self._save_locked()
        return {"removed": removed}

    def export_failed(self) -> list[dict]:
        with self.lock:
            out = []
            for t in self.tasks:
                if t.get("status") != "failed":
                    continue
                out.append({
                    "id": t.get("work_id") or t.get("id"),
                    "url": t.get("url") or "",
                    "title": t.get("title") or "",
                    "authorName": t.get("author") or "",
                    "key": t.get("decrypt_key") or "",
                    "createtime": t.get("createtime") or "",
                    "coverUrl": t.get("cover_url") or "",
                    "error": t.get("error") or "",
                })
            return out

    def _dispatch_loop(self):
        while not self.stop_event.is_set():
            started_any = False
            with self.lock:
                # Reap finished threads
                for tid, th in list(self._workers.items()):
                    if not th.is_alive():
                        self._workers.pop(tid, None)

                if not self.paused_all:
                    limit = self._get_concurrency()
                    running_cnt = len(self._workers)
                    if running_cnt < limit:
                        # Process oldest pending tasks first (bottom of list since new tasks insert at 0)
                        pending = [t for t in reversed(self.tasks) if t.get("status") == "pending"]
                        for t in pending[: max(0, limit - running_cnt)]:
                            tid = t["id"]
                            t["status"] = "downloading"
                            t["error"] = None
                            t["updated_at"] = int(time.time())
                            cancel_ev = threading.Event()
                            pause_ev = threading.Event()
                            self._active_events[tid] = (cancel_ev, pause_ev)
                            th = threading.Thread(
                                target=self._run_task,
                                args=(tid, cancel_ev, pause_ev),
                                name=f"channels-dl-{tid[:8]}",
                                daemon=True,
                            )
                            self._workers[tid] = th
                            th.start()
                            started_any = True
                        if started_any:
                            self._save_locked()

            if not started_any:
                self.wake.wait(timeout=0.5)
                self.wake.clear()

    def _run_task(self, task_id: str, cancel_ev: threading.Event, pause_ev: threading.Event):
        from backend import channels as ch

        with self.lock:
            task = self._find_task_locked(task_id)
            if not task:
                self._active_events.pop(task_id, None)
                return
            snapshot = dict(task)

        settings = get_settings()
        base_download_dir = Path(settings.get("download_dir") or str(OUTPUT_DIR))
        channels_dir = base_download_dir / "channels"

        def _on_progress(pct, downloaded, total, speed):
            with self.lock:
                cur = self._find_task_locked(task_id)
                if not cur or cur.get("status") != "downloading":
                    return
                cur["progress"] = pct
                cur["downloaded"] = downloaded
                cur["total"] = total
                cur["speed"] = speed
                cur["updated_at"] = int(time.time())

        try:
            filepath, _, skipped = ch._download_channel_asset(
                channels_dir=channels_dir,
                video_url=snapshot.get("url") or "",
                description=snapshot.get("title") or "",
                createtime=snapshot.get("createtime") or "",
                decrypt_key=snapshot.get("decrypt_key"),
                suffix=snapshot.get("suffix") or "",
                item_kind=snapshot.get("type") or "",
                files=snapshot.get("files"),
                bgm_url=snapshot.get("bgm_url") or "",
                cancel_event=cancel_ev,
                pause_event=pause_ev,
                progress_cb=_on_progress,
                author=snapshot.get("author") or "",
                work_id=snapshot.get("work_id") or "",
                use_folders=snapshot.get("use_folders"),
                force=bool(snapshot.get("force")),
                cover_url=snapshot.get("cover_url") or "",
                duration=int(snapshot.get("duration") or 0),
                resolution=snapshot.get("resolution") or "",
            )
            result = {
                "path": str(filepath),
                "filename": filepath.name,
                "directory": str(filepath.parent),
            }
            if skipped:
                result["skipped"] = True
            with self.lock:
                cur = self._find_task_locked(task_id)
                if cur:
                    cur["status"] = "skipped" if skipped else "completed"
                    cur["progress"] = 100
                    cur["speed"] = ""
                    cur["result"] = result
                    cur["updated_at"] = int(time.time())
                    self._save_locked()
        except ch._DownloadPaused:
            with self.lock:
                cur = self._find_task_locked(task_id)
                if cur:
                    cur["status"] = "paused"
                    cur["speed"] = ""
                    cur["updated_at"] = int(time.time())
                    self._save_locked()
        except ch._DownloadCancelled:
            with self.lock:
                cur = self._find_task_locked(task_id)
                if cur:
                    cur["status"] = "cancelled"
                    cur["speed"] = ""
                    cur["updated_at"] = int(time.time())
                    self._save_locked()
        except Exception as ex:
            with self.lock:
                cur = self._find_task_locked(task_id)
                if cur:
                    cur["status"] = "failed"
                    cur["speed"] = ""
                    cur["error"] = str(ex)
                    cur["updated_at"] = int(time.time())
                    self._save_locked()
        finally:
            with self.lock:
                self._active_events.pop(task_id, None)
                self._workers.pop(task_id, None)
            self.wake.set()


_QUEUE_INSTANCE: ChannelsDownloadQueue | None = None
_QUEUE_LOCK = threading.Lock()


def get_channels_queue() -> ChannelsDownloadQueue:
    global _QUEUE_INSTANCE
    with _QUEUE_LOCK:
        if _QUEUE_INSTANCE is None:
            _QUEUE_INSTANCE = ChannelsDownloadQueue()
        return _QUEUE_INSTANCE
