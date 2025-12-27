import subprocess
import time
import re
import os
import logging
import threading
from datetime import datetime
from typing import Optional, Dict, Tuple
from collections import Counter
import json
import sys
import requests
from dotenv import load_dotenv

# =====================
# PATHS & LOGGING
# =====================

load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REPORT_DIR = os.path.join(BASE_DIR, "performance_report")
LOG_DIR = os.path.join(REPORT_DIR, "logs")
SCREENSHOT_DIR = os.path.join(REPORT_DIR, "screenshots")

os.makedirs(LOG_DIR, exist_ok=True)
os.makedirs(SCREENSHOT_DIR, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.FileHandler(os.path.join(LOG_DIR, "monitor.log")),
        logging.StreamHandler()
    ]
)

# =====================
# UTILS
# =====================

def generate_run_id() -> str:
    return datetime.now().strftime("%Y-%m-%d_%H-%M-%S_%f")

# =====================
# CONFIG
# =====================

ADB_TIMEOUT = 5
ADB_RETRIES = 3

issue_counter = Counter()

MATTERMOST_BASE = "https://mattermost.tapsi.tech/api/v4"
MATTERMOST_CHANNEL = os.getenv("MATTERMOST_CHANNEL", "o4ckb3jdotrszjc4sc11wg7iwr")
MATTERMOST_TOKEN = os.getenv("MATTERMOST_TOKEN", "fjefk6muhfnumyntwio6qbheyy")

MATTERMOST_ENABLED = bool(MATTERMOST_CHANNEL and MATTERMOST_TOKEN)

# =====================
# ADB UTILS
# =====================

def run_adb(cmd: str, retries: int = ADB_RETRIES) -> Optional[str]:
    for _ in range(retries):
        try:
            res = subprocess.run(
                cmd,
                shell=True,
                capture_output=True,
                text=True,
                timeout=ADB_TIMEOUT
            )
            if res.returncode == 0:
                return res.stdout.strip()
        except subprocess.TimeoutExpired:
            pass
        time.sleep(1)
    return None

# =====================
# DEVICE / APP
# =====================

def is_app_running(package: str, udid: str) -> bool:
    return bool(run_adb(f"adb -s {udid} shell pidof {package}"))

def clear_logcat(udid: str):
    run_adb(f"adb -s {udid} logcat -c")

# =====================
# FPS / FRAME DATA
# =====================

def get_fps(package: str, udid: str) -> Optional[Dict[str, float]]:
    out = run_adb(f"adb -s {udid} shell dumpsys gfxinfo {package} framestats")
    if not out:
        return None

    m = re.search(
        r"Total frames rendered:\s*(\d+).*?"
        r"Janky frames:\s*(\d+)\s*\(([\d.]+)%\).*?"
        r"50th percentile:\s*(\d+)ms.*?"
        r"90th percentile:\s*(\d+)ms.*?"
        r"95th percentile:\s*(\d+)ms.*?"
        r"99th percentile:\s*(\d+)ms",
        out,
        re.DOTALL
    )

    if not m:
        return None

    return {
        "total_frames": int(m.group(1)),
        "janky_frames": int(m.group(2)),
        "janky_percentage": float(m.group(3)),
        "p50": int(m.group(4)),
        "p90": int(m.group(5)),
        "p95": int(m.group(6)),
        "p99": int(m.group(7))
    }

# =====================
# DETECTORS
# =====================

def detect_anr_for_package(udid: str, package: str) -> bool:
    cmd = f"adb -s {udid} logcat -d -b events | grep am_anr | grep {package}"
    return bool(run_adb(cmd))

def detect_hang(p50: int, p95: int) -> bool:
    return p50 < 100 and p95 > 700

def detect_stutter(fps: dict) -> Optional[str]:
    ratio = fps["janky_frames"] / max(fps["total_frames"], 1)
    if ratio > 0.25:
        return "Stutter"
    if 0.10 < ratio <= 0.25:
        return "Minor_Stutter"
    return None

# =====================
# SCREENSHOT
# =====================

def take_screenshot(issue: str, udid: str) -> Optional[str]:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    name = f"{issue}_{udid}_{ts}.png"
    local = os.path.join(SCREENSHOT_DIR, name)
    remote = f"/sdcard/{name}"

    run_adb(f"adb -s {udid} shell screencap -p {remote}")
    run_adb(f"adb -s {udid} pull {remote} {local}")
    run_adb(f"adb -s {udid} shell rm {remote}")

    return local if os.path.exists(local) else None

# =====================
# MATTERMOST
# =====================

def upload_file_to_mattermost(file_path: str, channel_id: str) -> Optional[str]:
    url = f"{MATTERMOST_BASE}/files"
    headers = {"Authorization": f"Bearer {MATTERMOST_TOKEN}"}

    with open(file_path, "rb") as f:
        response = requests.post(
            url,
            headers=headers,
            files={"files": (os.path.basename(file_path), f)},
            data={"channel_id": channel_id},
            timeout=15
        )

    if response.status_code != 201:
        logging.error("Mattermost upload failed: %s", response.text)
        return None

    payload = response.json()

    if isinstance(payload, list):
        return payload[0]["id"]

    if isinstance(payload, dict) and "file_infos" in payload:
        return payload["file_infos"][0]["id"]

    logging.error("Unexpected Mattermost response: %s", payload)
    return None

def send_to_mattermost(issue, package, udid, fps, screenshot):
    if not MATTERMOST_ENABLED:
        return

    file_ids = []
    if screenshot:
        fid = upload_file_to_mattermost(screenshot, MATTERMOST_CHANNEL)
        if fid:
            file_ids.append(fid)

    message = (
        f"**Issue:** {issue}\n"
        f"**Package:** `{package}`\n"
        f"**UDID:** `{udid}`\n"
        f"p50={fps['p50']}ms | p90={fps['p90']}ms | "
        f"p95={fps['p95']}ms | p99={fps['p99']}ms"
    )

    response = requests.post(
        f"{MATTERMOST_BASE}/posts",
        headers={"Authorization": f"Bearer {MATTERMOST_TOKEN}"},
        json={
            "channel_id": MATTERMOST_CHANNEL,
            "message": message,
            "file_ids": file_ids
        },
        timeout=10
    )

    if response.status_code != 201:
        logging.error("Mattermost post failed: %s", response.text)

# =====================
# CLASSIFICATION
# =====================

def classify(package: str, udid: str, fps: dict, run_id: str):
    issue = None

    if detect_anr_for_package(udid, package):
        issue = "ANR"
    elif detect_hang(fps["p50"], fps["p95"]):
        issue = "Hang"
    else:
        issue = detect_stutter(fps)

    if not issue:
        logging.info(f"Smooth | {package} p50={fps['p50']}ms p95={fps['p95']}ms p99={fps['p99']}ms")
        return

    issue_counter[issue] += 1
    logging.warning("%s detected | %s | %s", issue, package, fps)

    screenshot = take_screenshot(issue, udid)
    send_to_mattermost(issue, package, udid, fps, screenshot)

    record = {
        "timestamp": datetime.now().isoformat(),
        "package": package,
        "udid": udid,
        "issue": issue,
        "metrics": fps,
        "screenshot": screenshot
    }

    report_path = os.path.join(
        LOG_DIR,
        f"{package}_{udid}_{run_id}_report.json"
    )

    data = []
    if os.path.exists(report_path):
        with open(report_path) as f:
            data = json.load(f)

    data.append(record)

    with open(report_path, "w") as f:
        json.dump(data, f, indent=2)

# =====================
# THREAD
# =====================

class PerformanceMonitorThread(threading.Thread):
    def __init__(self, package, udid, run_id, interval=2):
        super().__init__(daemon=True)
        self.package = package
        self.udid = udid
        self.run_id = run_id
        self.interval = interval
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()

    def run(self):
        logging.info("Monitoring started | %s @ %s", self.package, self.udid)
        clear_logcat(self.udid)

        while not self._stop_event.is_set():
            try:
                if is_app_running(self.package, self.udid):
                    fps = get_fps(self.package, self.udid)
                    if fps:
                        classify(self.package, self.udid, fps, self.run_id)
            except Exception:
                logging.exception("Monitor loop error")

            time.sleep(self.interval)

        logging.info("Monitoring stopped | %s @ %s", self.package, self.udid)

# =====================
# MANAGER
# =====================

class MonitorManager:
    _monitors: Dict[Tuple[str, str], PerformanceMonitorThread] = {}

    @classmethod
    def start_check_performance(cls, package, udid, run_id, interval=2):
        key = (package, udid)
        if key in cls._monitors:
            return

        t = PerformanceMonitorThread(package, udid, run_id, interval)
        cls._monitors[key] = t
        t.start()

    @classmethod
    def stop_check_performance(cls, package, udid):
        t = cls._monitors.pop((package, udid), None)
        if t:
            t.stop()
            t.join(timeout=10)

# =====================
# MAIN
# =====================

if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python monitor.py <package> <udid> [duration_sec]")
        sys.exit(1)

    run_id = generate_run_id()

    package = sys.argv[1]
    udid = sys.argv[2]
    duration = int(sys.argv[3]) if len(sys.argv) > 3 else 100

    MonitorManager.start_check_performance(package, udid, run_id)
    time.sleep(duration)
    MonitorManager.stop_check_performance(package, udid)

    if issue_counter.get("ANR", 0) > 0:
        logging.error("ANR detected – failing CI")
        sys.exit(1)

    sys.exit(0)
