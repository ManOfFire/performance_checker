import threading
import time
import queue
import os
import json
from datetime import datetime
from typing import Dict, Tuple, List, Optional
from .adb_utilies import is_app_running, clear_logcat, get_app_version, take_screenshot_to
from .perf_metrics import get_fps, classify

class MonitorThread(threading.Thread):
    def __init__(self, package: str, udid: str, metrics: List[str], out_queue: queue.Queue, interval: float = 2.0, max_duration_seconds: float = 1800.0):
        super().__init__(daemon=True)
        self.package = package
        self.udid = udid
        self.metrics = metrics
        self.out_queue = out_queue
        self.interval = interval
        self.max_duration_seconds = max_duration_seconds
        self._stop_event = threading.Event()
        self._start_time = time.time()
        self.issue_counts = {"ANR": 0, "Hang": 0, "Stutter": 0, "Minor_Stutter": 0}
        self.fps_sum = {"p50": 0.0, "p90": 0.0, "p95": 0.0, "p99": 0.0, "janky_percentage": 0.0, "total_frames": 0.0, "janky_frames": 0.0}
        self.fps_count = 0
        self.last_fps = None
        self.events: List[Dict[str, object]] = []
        self.app_version: Optional[str] = None
        self.run_id: str = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        self._report_written = False
        self.screenshots: Dict[str, List[str]] = {}
        self.issue_events: Dict[str, List[Dict[str, object]]] = {"ANR": [], "Hang": [], "Stutter": [], "Minor_Stutter": []}

    def stop(self):
        self._stop_event.set()

    def run(self):
        start_time = time.time()
        clear_logcat(self.udid)
        self.app_version = get_app_version(self.udid, self.package)
        while not self._stop_event.is_set():
            if self.max_duration_seconds and (time.time() - start_time) >= self.max_duration_seconds:
                break
            if not is_app_running(self.package, self.udid):
                time.sleep(self.interval)
                continue
            payload = {"package": self.package, "udid": self.udid, "ts": time.time(), "data": {}}
            fps = None
            if "fps" in self.metrics or "hang" in self.metrics or "anr" in self.metrics:
                fps = get_fps(self.package, self.udid)
                if fps:
                    payload["data"]["fps"] = fps
                    c = classify(self.package, self.udid, fps)
                    if c:
                        payload["data"]["classification"] = c
                        issue = c.get("issue")
                        if issue in self.issue_counts:
                            self.issue_counts[issue] += 1
                            try:
                                root = os.path.join(os.path.dirname(__file__), "reports", "screenshots", self.package, (self.app_version or "unknown"), self.udid, issue)
                                os.makedirs(root, exist_ok=True)
                                name = f"{self.run_id}_{int(time.time())}.png"
                                local_path = os.path.join(root, name)
                                p = take_screenshot_to(self.udid, local_path)
                                if p:
                                    self.screenshots.setdefault(issue, []).append(p)
                                    payload["data"]["screenshot"] = p
                            except Exception:
                                pass
                        if issue:
                            try:
                                self.issue_events.setdefault(issue, []).append({
                                    "ts": time.time(),
                                    "fps": fps,
                                    "udid": self.udid,
                                    "package": self.package,
                                    "screenshot": payload["data"].get("screenshot"),
                                })
                            except Exception:
                                pass
                    self.last_fps = fps
                    self.fps_sum["p50"] += float(fps.get("p50", 0))
                    self.fps_sum["p90"] += float(fps.get("p90", 0))
                    self.fps_sum["p95"] += float(fps.get("p95", 0))
                    self.fps_sum["p99"] += float(fps.get("p99", 0))
                    self.fps_sum["janky_percentage"] += float(fps.get("janky_percentage", 0))
                    self.fps_sum["total_frames"] += float(fps.get("total_frames", 0))
                    self.fps_sum["janky_frames"] += float(fps.get("janky_frames", 0))
                    self.fps_count += 1
            self.out_queue.put(payload)
            if len(self.events) < 1000:
                self.events.append(payload)
            time.sleep(self.interval)
        self._write_report()
    
    def _write_report(self):
        if getattr(self, "_report_written", False):
            return
        count = max(1, int(self.fps_count or 0))
        avg = {
            "p50": round(float(self.fps_sum.get("p50", 0.0)) / count, 2),
            "p90": round(float(self.fps_sum.get("p90", 0.0)) / count, 2),
            "p95": round(float(self.fps_sum.get("p95", 0.0)) / count, 2),
            "p99": round(float(self.fps_sum.get("p99", 0.0)) / count, 2),
            "janky_percentage": round(float(self.fps_sum.get("janky_percentage", 0.0)) / count, 2),
            "total_frames": int(float(self.fps_sum.get("total_frames", 0.0))),
            "janky_frames": int(float(self.fps_sum.get("janky_frames", 0.0))),
            "samples": int(self.fps_count or 0),
        }
        data = {
            "package": self.package,
            "udid": self.udid,
            "app_version": self.app_version,
            "run_id": self.run_id,
            "started_at": self._start_time,
            "ended_at": time.time(),
            "duration_sec": round(time.time() - self._start_time, 2),
            "interval_sec": self.interval,
            "max_duration_sec": self.max_duration_seconds,
            "issue_counts": self.issue_counts,
            "fps_avg": avg,
            "last_fps": self.last_fps,
            "screenshots": self.screenshots,
            "issue_events": self.issue_events,
            "events": self.events[-300:],
            "metrics_selected": self.metrics,
        }
        root = os.path.join(os.path.dirname(__file__), "reports", self.package, (self.app_version or "unknown"))
        os.makedirs(root, exist_ok=True)
        path = os.path.join(root, f"{self.run_id}.json")
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            self._report_written = True
        except Exception:
            pass

class MonitorManager:
    _monitors: Dict[Tuple[str, str], MonitorThread] = {}
    _queues: Dict[Tuple[str, str], queue.Queue] = {}

    @classmethod
    def start(cls, package: str, udid: str, metrics: List[str], interval: float = 2.0, max_duration_seconds: float = 1800.0):
        key = (package, udid)
        if key in cls._monitors and cls._monitors[key].is_alive():
            return
        q = cls._queues.get(key) or queue.Queue(maxsize=1024)
        cls._queues[key] = q
        t = MonitorThread(package, udid, metrics, q, interval, max_duration_seconds)
        cls._monitors[key] = t
        t.start()

    @classmethod
    def stop(cls, package: str, udid: str):
        key = (package, udid)
        t = cls._monitors.pop(key, None)
        if t:
            t.stop()
            t.join(timeout=10)
            t._write_report()

    @classmethod
    def get_queue(cls, package: str, udid: str) -> Optional[queue.Queue]:
        return cls._queues.get((package, udid))

    @classmethod
    def list_active(cls) -> List[Dict[str, object]]:
        items: List[Dict[str, object]] = []
        for (package, udid), t in cls._monitors.items():
            if not t.is_alive():
                continue
            items.append({
                "package": package,
                "udid": udid,
                "metrics": getattr(t, "metrics", []),
                "interval": getattr(t, "interval", 2.0),
                "duration_min": round(getattr(t, "max_duration_seconds", 1800.0) / 60.0, 2),
            })
        return items

    @classmethod
    def get_report(cls, package: str, udid: str) -> Optional[Dict[str, object]]:
        t = cls._monitors.get((package, udid))
        if not t:
            return None
        try:
            t._write_report()
        except Exception:
            pass
        count = max(1, int(getattr(t, "fps_count", 0)) or 0)
        sums = getattr(t, "fps_sum", {})
        avg = {
            "p50": round(float(sums.get("p50", 0.0)) / count, 2),
            "p90": round(float(sums.get("p90", 0.0)) / count, 2),
            "p95": round(float(sums.get("p95", 0.0)) / count, 2),
            "p99": round(float(sums.get("p99", 0.0)) / count, 2),
            "janky_percentage": round(float(sums.get("janky_percentage", 0.0)) / count, 2),
            "total_frames": int(float(sums.get("total_frames", 0.0))),
            "janky_frames": int(float(sums.get("janky_frames", 0.0))),
            "samples": int(getattr(t, "fps_count", 0)),
        }
        return {
            "package": getattr(t, "package", package),
            "udid": getattr(t, "udid", udid),
            "app_version": getattr(t, "app_version", None),
            "run_id": getattr(t, "run_id", None),
            "started_at": getattr(t, "_start_time", time.time()),
            "duration_sec": round(time.time() - getattr(t, "_start_time", time.time()), 2),
            "interval_sec": getattr(t, "interval", 2.0),
            "max_duration_sec": getattr(t, "max_duration_seconds", 1800.0),
            "issue_counts": getattr(t, "issue_counts", {}),
            "fps_avg": avg,
            "last_fps": getattr(t, "last_fps", None),
            "alive": t.is_alive(),
            "events_samples": len(getattr(t, "events", [])),
        }
    
    @classmethod
    def force_write_report(cls, package: str, udid: str) -> bool:
        t = cls._monitors.get((package, udid))
        if not t:
            return False
        try:
            t._write_report()
            return True
        except Exception:
            return False
