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
_previous_frames: Dict[str, int] = {}

MATTERMOST_ENABLED = False

# Mattermost from env (secure)
MATTERMOST_URL = "https://mattermost.tapsi.tech/api/v4/posts"
MATTERMOST_CHANNEL = "o4ckb3jdotrszjc4sc11wg7iwr" 
MATTERMOST_TOKEN = "fjefk6muhfnumyntwio6qbheyy"

if MATTERMOST_CHANNEL and MATTERMOST_TOKEN:
    MATTERMOST_ENABLED = True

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
# ANR (PER PACKAGE, SYSTEM EVENT)
# =====================

def detect_anr_for_package(udid: str, package: str) -> bool:
    cmd = (
        f"adb -s {udid} logcat -d -b events | "
        f"grep am_anr | grep {package}"
    )
    return bool(run_adb(cmd))

# =====================
# OTHER DETECTORS
# =====================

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
# METRICS WITH UNITS
# =====================

def build_metrics_with_units(fps: dict) -> dict:
    return {
        "total_frames": {"value": fps["total_frames"], "unit": "frames"},
        "janky_frames": {"value": fps["janky_frames"], "unit": "frames"},
        "janky_percentage": {"value": fps["janky_percentage"], "unit": "percent"},
        "p50": {"value": fps["p50"], "unit": "ms"},
        "p90": {"value": fps["p90"], "unit": "ms"},
        "p95": {"value": fps["p95"], "unit": "ms"},
        "p99": {"value": fps["p99"], "unit": "ms"}
    }

# =====================
# CLASSIFICATION
# =====================

def classify(package: str, udid: str, fps: dict):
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
    logging.warning(f"{issue} detected | {package} | {fps}")

    screenshot = None
    if issue in {"ANR", "Hang", "Stutter", "Minor_Stutter"}:
        screenshot = take_screenshot(issue, udid)

    record = {
        "timestamp": datetime.now().isoformat(),
        "package": package,
        "udid": udid,
        "issue": issue,
        "metrics": build_metrics_with_units(fps),
        "screenshot": screenshot
    }

    send_to_mattermost(issue, package, udid, fps, screenshot)

    report_filename = f"{package}_{udid}_{run_id}_report.json"
    path = os.path.join(LOG_DIR, report_filename)

    data = []
    if os.path.exists(path):
        with open(path) as f:
            data = json.load(f)

    data.append(record)

    with open(path, "w") as f:
        json.dump(data, f, indent=2)

# =====================
# Mattermost - File Upload
# =====================

def upload_file_to_mattermost(file_path: str, channel_id: str) -> str | None:
    """
    Upload a file to Mattermost and return the file ID.
    """
    url = "https://mattermost.tapsi.tech/api/v4/files"

    headers = {
        "Authorization": f"Bearer {MATTERMOST_TOKEN}"
    }

    with open(file_path, "rb") as f:
        files = {
            "files": (os.path.basename(file_path), f)
        }
        data = {
            "channel_id": channel_id
        }

        response = requests.post(
            url,
            headers=headers,
            files=files,
            data=data,
            timeout=15
        )

    if response.status_code == 201:
        file_id = response.json()[0]["id"]
        return file_id

    logging.error(
        "Mattermost upload failed | status=%s | body=%s",
        response.status_code,
        response.text
    )
    return None

# =====================
# Updated send_to_mattermost
# =====================

def send_to_mattermost(issue: str, package: str, udid: str, fps: dict, screenshot: Optional[str] = None):
    message = f"""
    *Issue:* {issue}
    *Package:* {package}
    *UDID:* {udid}
    *p50:* {fps['p50']}ms
    *p90:* {fps['p90']}ms
    *p95:* {fps['p95']}ms
    *p99:* {fps['p99']}ms
    """

    screenshot_url = None
    if screenshot:
        file_id = upload_file_to_mattermost(screenshot,MATTERMOST_CHANNEL)
        if file_id:
            screenshot_url = f"https://mattermost.tapsi.tech/api/v4/files/{file_id}"

    if screenshot_url:
        message += f"\n*Screenshot:* {screenshot_url}"
    else:
        message += "\n*Screenshot:* No screenshot taken"

    payload = {
        "channel_id": MATTERMOST_CHANNEL,
        "message": message
    }

    headers = {
        "Authorization": f"Bearer {MATTERMOST_TOKEN}"
    }

    response = requests.post(MATTERMOST_URL, json=payload, headers=headers)

    if response.status_code == 201:
        logging.info("Report successfully sent to Mattermost!")
    else:
        logging.error(f"Failed to send report to Mattermost: {response.text}")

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
        logging.info(f"Monitoring started | {self.package} @ {self.udid}")
        clear_logcat(self.udid)

        while not self._stop_event.is_set():
            if not is_app_running(self.package, self.udid):
                time.sleep(self.interval)
                continue

            fps = get_fps(self.package, self.udid)
            if fps:
                classify(self.package, self.udid, fps)

            time.sleep(self.interval)

        logging.info(f"Monitoring stopped | {self.package} @ {self.udid}")

# =====================
# MONITOR MANAGER (REAL START / STOP)
# =====================

class MonitorManager:
    _monitors: Dict[Tuple[str, str], PerformanceMonitorThread] = {}

    @classmethod
    def start_check_performance(cls, package: str, udid: str, interval: int = 2):
        key = (package, udid)
        monitor = cls._monitors.get(key)

        if monitor and monitor.is_alive():
            logging.info(f"Monitor already running for {package} @ {udid}")
            return

        monitor = PerformanceMonitorThread(package, udid, interval)
        cls._monitors[key] = monitor
        monitor.start()

    @classmethod
    def stop_check_performance(cls, package: str, udid: str):
        key = (package, udid)
        monitor = cls._monitors.get(key)

        if not monitor:
            logging.info(f"No active monitor for {package} @ {udid}")
            return

        monitor.stop()
        monitor.join(timeout=10)
        cls._monitors.pop(key, None)

# =====================
# SAMPLE EXECUTION
# =====================

if __name__ == "__main__":
    run_id = generate_run_id()
    if len(sys.argv) < 3:
        print("Usage: python monitor.py <package> <udid> [duration_sec]")
        sys.exit(1)

    package = sys.argv[1]
    udid = sys.argv[2]
    duration = int(sys.argv[3]) if len(sys.argv) > 3 else 30

    MonitorManager.start_check_performance(package, udid)

    time.sleep(duration)

    MonitorManager.stop_check_performance(package, udid)

    if issue_counter.get("ANR", 0) > 0:
        logging.error("ANR detected – failing CI")
        sys.exit(1)

    sys.exit(0)
