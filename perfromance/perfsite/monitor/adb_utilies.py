import subprocess
import time
import os
import platform
from typing import Optional, List
import re

ADB_TIMEOUT = int(os.environ.get("ADB_TIMEOUT", "5"))
ADB_RETRIES = int(os.environ.get("ADB_RETRIES", "3"))

def run_adb(cmd: str, retries: int = ADB_RETRIES) -> Optional[str]:
    for _ in range(retries):
        try:
            res = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=ADB_TIMEOUT)
            if res.returncode == 0:
                return res.stdout.strip()
        except subprocess.TimeoutExpired:
            pass
        time.sleep(1)
    return None

def list_devices() -> List[str]:
    out = run_adb("adb devices")
    if not out:
        return []
    lines = out.splitlines()[1:]
    ids = []
    for l in lines:
        parts = l.split()
        if len(parts) >= 2 and parts[1] == "device":
            ids.append(parts[0])
    return ids

def is_app_running(package: str, udid: str) -> bool:
    return bool(run_adb(f"adb -s {udid} shell pidof {package}"))

def clear_logcat(udid: str):
    run_adb(f"adb -s {udid} logcat -c")

def dumpsys_gfxinfo_framestats(package: str, udid: str) -> Optional[str]:
    return run_adb(f"adb -s {udid} shell dumpsys gfxinfo {package} framestats")

def read_logcat_events(udid: str, package: Optional[str] = None) -> Optional[str]:
    if package and platform.system() != "Windows":
        cmd = f"adb -s {udid} logcat -d -b events | grep am_anr | grep {package}"
        return run_adb(cmd)
        
    out = run_adb(f"adb -s {udid} logcat -d -b events")
    if not out:
        return None
    if package:
        filtered = [l for l in out.splitlines() if ("am_anr" in l and package in l)]
        return "\n".join(filtered)
    return out

def get_app_version(udid: str, package: str) -> Optional[str]:
    out = run_adb(f"adb -s {udid} shell dumpsys package {package}")
    if not out:
        return None
    m = re.search(r"versionName[=:]\s*([^\s]+)", out)
    if m:
        return m.group(1)
    return None

def take_screenshot_to(udid: str, local_path: str) -> Optional[str]:
    try:
        os.makedirs(os.path.dirname(local_path), exist_ok=True)
    except Exception:
        pass
    remote = f"/sdcard/{os.path.basename(local_path)}"
    run_adb(f"adb -s {udid} shell screencap -p {remote}")
    run_adb(f"adb -s {udid} pull {remote} {local_path}")
    run_adb(f"adb -s {udid} shell rm {remote}")
    return local_path if os.path.exists(local_path) else None

