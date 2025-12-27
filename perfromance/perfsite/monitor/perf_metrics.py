import os
import re
from typing import Optional, Dict
from .adb_utilies import dumpsys_gfxinfo_framestats, read_logcat_events

def get_fps(package: str, udid: str) -> Optional[Dict[str, float]]:
    out = dumpsys_gfxinfo_framestats(package, udid)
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

def detect_anr_for_package(udid: str, package: str) -> bool:
    out = read_logcat_events(udid, package)
    if not out:
        return False
    return "am_anr" in out

def detect_hang(p50: int, p95: int) -> bool:
    return p50 < 100 and p95 > 700

def detect_stutter(fps: dict) -> Optional[str]:
    ratio = fps["janky_frames"] / max(fps["total_frames"], 1)
    if ratio > 0.25:
        return "Stutter"
    if 0.10 < ratio <= 0.25:
        return "Minor_Stutter"
    return None

def classify(package: str, udid: str, fps: dict) -> Optional[Dict[str, object]]:
    issue = None
    if detect_anr_for_package(udid, package):
        issue = "ANR"
    elif detect_hang(fps["p50"], fps["p95"]):
        issue = "Hang"
    else:
        issue = detect_stutter(fps)
    if not issue:
        return None
    return {
        "issue": issue,
        "metrics": fps,
    }

AVAILABLE_PERFORMANCE_METRICS = {
    "performance": {
        "stability": [
            {"key": "anr", "name": "ANR"},
            {"key": "hang", "name": "Hang"},
            {"key": "jank", "name": "Jank"},
            {"key": "stutter", "name": "Stutter"},
            {"key": "minor_stutter", "name": "Minor Stutter"},
        ],
        # "resource_usage": [
        #     {"key": "cpu_usage", "name": "CPU Usage"},
        #     {"key": "memory_usage", "name": "Memory Usage"},
        #     {"key": "network_usage", "name": "Network Usage"},
        # ],
    }
}
