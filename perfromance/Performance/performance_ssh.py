import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import subprocess
import time
import re
import os
import logging
import threading
from datetime import datetime
from typing import Optional, Dict
from collections import Counter
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
import sys
import pandas as pd
import json
from random import randint

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCREENSHOTS_DIR = os.path.join(PROJECT_DIR, "features", "Performance_smoke", "performance_report", "FPS_screenshots")
LOGS_DIR = os.path.join(PROJECT_DIR, "features", "Performance_smoke", "performance_report", "Logs_Reports")

os.makedirs(SCREENSHOTS_DIR, exist_ok=True)
os.makedirs(LOGS_DIR, exist_ok=True)

LOG_FILE = os.path.join(LOGS_DIR, "performance_monitor.log")
logging.basicConfig(
    format="{asctime} - {levelname} - {message}",
    style="{",
    datefmt="%Y-%m-%d %H:%M",
    level=logging.INFO,
    handlers=[
        logging.FileHandler(LOG_FILE),
        logging.StreamHandler()
    ]
)

# === SSH Setup ===
ssh_command = "sshpass -p '123456' ssh test-team@10.100.10.32 /Users/test-team/Library/Android/sdk/platform-tools/"

ADB_RETRIES = 3
ADB_TIMEOUT = 10

stop_event = threading.Event()
issue_counter = Counter()


SLACK_TOKEN =  os.getenv('SLACK_TOKEN')
SLACK_CHANNEL = "C08UMLHKJR1"

def run_adb_command(command: str, retries: int = ADB_RETRIES) -> Optional[str]:
    for attempt in range(retries):
        try:
            result = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=ADB_TIMEOUT)
            if result.returncode == 0:
                return result.stdout.strip()
            logging.warning(f"ADB command failed (attempt {attempt + 1}): {result.stderr}")
        except subprocess.TimeoutExpired:
            logging.warning(f"ADB command timed out (attempt {attempt + 1}): {command}")
        except Exception as e:
            logging.error(f"Unexpected error running ADB command: {e}")
        time.sleep(1)
    return None

def is_app_running(package_name: str, udid: str) -> bool:
    return bool(run_adb_command(f"{ssh_command}adb -s {udid} shell pidof {package_name}"))

def get_android_version(udid: str) -> str:
    return run_adb_command(f"{ssh_command}adb -s {udid} shell getprop ro.build.version.release") or "Unknown"

def get_device_model(udid: str) -> str:
    return run_adb_command(f"{ssh_command}adb -s {udid} shell getprop ro.product.model") or "Unknown"

def get_app_version(package_name: str, udid: str) -> str:
    output = run_adb_command(f"{ssh_command}adb -s {udid} shell dumpsys package {package_name}")
    match = re.search(r'versionName=([\w.]+)', output or '')
    return match.group(1) if match else "Unknown"

def get_fps(package_name: str, udid: str) -> Optional[Dict[str, float]]:
    result = run_adb_command(f"{ssh_command}adb -s {udid} shell dumpsys gfxinfo {package_name} framestats")
    if not result:
        return None

    match = re.search(
        r"Total frames rendered:\s*(\d+).*?"
        r"Janky frames:\s*(\d+)\s*\(([\d.]+)%\).*?"
        r"50th percentile:\s*(\d+)ms.*?"
        r"90th percentile:\s*(\d+)ms.*?"
        r"95th percentile:\s*(\d+)ms",
        result, re.DOTALL)

    if match:
        try:
            total_frames = int(match.group(1))
            janky_frames = int(match.group(2))
            janky_percentage = float(match.group(3))
            p50 = int(match.group(4))
            p90 = int(match.group(5))
            p95 = int(match.group(6))

            return {
                "total_frames": total_frames,
                "total_frames_desc": f"{total_frames} Number of frames rendered during the measurement period",
                "janky_frames": janky_frames,
                "janky_frames_desc": f"{janky_frames} Frames that took longer than the threshold to render (considered laggy or 'janky')",
                "janky_percentage": janky_percentage,
                "janky_percentage_desc": f"{janky_percentage} %",
                "percentile_50th": f"{p50} ms",
                "percentile_90th": f"{p90} ms",
                "percentile_95th": f"{p95} ms",
            }
        except (ValueError, IndexError) as e:
            logging.error(f"Error parsing FPS metrics: {e}")
    else:
        logging.error("Could not extract metrics. Output might not match expected format.")
    return None

def ms_to_int(value: str) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        return float(value.replace('ms', '').strip())
    return float('inf')  

def upload_file_to_slack(file_path: str) -> Optional[str]:
    if not os.path.isfile(file_path):
        logging.error(f"File not found: {file_path}")
        return None

    client = WebClient(token=SLACK_TOKEN)

    try:
        response = client.files_upload(
            channels=SLACK_CHANNEL,
            file=file_path,
            title=os.path.basename(file_path)
        )
        permalink = response['file']['permalink']
        logging.info(f"Uploaded {file_path} -> {permalink}")
        return permalink
    except SlackApiError as e:
        logging.error(f"Failed to upload {file_path}: {e.response['error']}")
        return None

def post_performance_report_slack(client: WebClient, channel_id: str, package_name: str, fps_data: dict, issue: str, screenshot_url: str = None):
    blocks = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"Performance Report for {package_name}"}
        },
        {"type": "divider"},
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Issue:* {issue}"},
                {"type": "mrkdwn", "text": f"*Timestamp:* {fps_data.get('timestamp', 'N/A')}"}
            ]
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Total Frames:* {fps_data.get('total_frames', 'N/A')} Number of frames rendered during the measurement period"},
                {"type": "mrkdwn", "text": f"*Janky Frames:* {fps_data.get('janky_frames', 'N/A')} Frames that took longer than the threshold to render (considered laggy or 'janky')"},
                {"type": "mrkdwn", "text": f"*Janky %:* {fps_data.get('janky_percentage', 'N/A')}%"},
                {"type": "mrkdwn", "text": f"*50th Percentile:* {fps_data.get('percentile_50th', 'N/A')}"},
                {"type": "mrkdwn", "text": f"*90th Percentile:* {fps_data.get('percentile_90th', 'N/A')}"},
                {"type": "mrkdwn", "text": f"*95th Percentile:* {fps_data.get('percentile_95th', 'N/A')}"}
            ]
        }
    ]

    if screenshot_url:
        blocks.append(
            {
                "type": "image",
                "image_url": screenshot_url,
                "alt_text": "Screenshot of performance issue"
            }
        )

    try:
        response = client.chat_postMessage(
            channel=channel_id,
            blocks=blocks,
            text=f"Performance report for {package_name} - {issue}"
        )
        logging.info("Report posted successfully")
    except SlackApiError as e:
        logging.error(f"Failed to post report: {e.response['error']}")

def take_screenshot(name: str, frame_time: float, udid: str) -> str:
    if not os.path.exists(SCREENSHOTS_DIR):
        try:
            os.makedirs(SCREENSHOTS_DIR, exist_ok=True)
            logging.info(f"Created screenshots directory: {SCREENSHOTS_DIR}")
        except Exception as e_mkdir:
            logging.error(f"Failed to create screenshots directory {SCREENSHOTS_DIR}: {e_mkdir}")
            return ""

    if not os.access(SCREENSHOTS_DIR, os.W_OK):
        logging.error(f"Screenshots directory {SCREENSHOTS_DIR} is not writable.")
        return ""

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    model = get_device_model(udid) or "device"
    model_safe = model.replace(" ", "_")
    filename = f"{model_safe}_{name}_{frame_time}ms_{timestamp}.png"
    local_path = os.path.join(SCREENSHOTS_DIR, filename)
    remote_temp_path = f"/opt/{filename}"

    try:
        logging.info(f"Capturing screenshot on device {udid}")
        cap_result = run_adb_command(f"{ssh_command}adb -s {udid} shell screencap -p /sdcard/screenshot.png")
        if cap_result is None:
            logging.error(f"Failed to capture screenshot on device {udid}")
            return ""

        logging.info(f"Pulling screenshot from device {udid} to remote path {remote_temp_path}")
        pull_result = run_adb_command(f"{ssh_command}adb -s {udid} pull /sdcard/screenshot.png \"{remote_temp_path}\"")
        if pull_result is None:
            logging.error(f"Failed to pull screenshot to remote Mac mini")
            return ""

        logging.info(f"SCPing screenshot from remote Mac to local machine at {local_path}")
        scp_result = subprocess.run(
            f"sshpass -p '123456' scp test-team@10.100.10.32:{remote_temp_path} \"{local_path}\"",
            shell=True, capture_output=True, text=True
        )

        if scp_result.returncode != 0:
            logging.error(f"Failed to SCP screenshot from Mac mini: {scp_result.stderr}")
            return ""

        # Clean up temp screenshot file from remote Mac and Android device
        run_adb_command(f"{ssh_command}adb -s {udid} shell rm /sdcard/screenshot.png")
        subprocess.run(f"sshpass -p '123456' ssh test-team@10.100.10.32 rm \"{remote_temp_path}\"",
                       shell=True, capture_output=True)

        logging.info(f"Screenshot saved at {local_path}")
        return local_path

    except Exception as e:
        logging.error(f"Unexpected error during screenshot: {e}", exc_info=True)
        return ""
def save_issue_report(package_name: str, fps_data: Dict[str, float], screenshot_path: str, issue: str, udid: str):
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    report_name = f"{issue.replace(' ', '_')}_Report_{timestamp}.txt"

    report_path = os.path.join(LOGS_DIR, report_name)

    try:
        with open(report_path, "w") as report_file:
            report_file.write(f"{issue} Report - {timestamp}\n")
            report_file.write("=" * 40 + "\n")
            report_file.write(f"Package: {package_name}\n")
            report_file.write(f"App Version: {get_app_version(package_name, udid)}\n")
            report_file.write(f"Device: {get_device_model(udid)}\n")
            report_file.write(f"Android Version: {get_android_version(udid)}\n\n")
            report_file.write("Performance Metrics:\n")
            for key, value in fps_data.items():
                report_file.write(f"{key.replace('_', ' ').capitalize()}: {value}\n")
            report_file.write("\nScreenshot Path: " + screenshot_path + "\n")
            report_file.write(f"\nDetected Issue: {issue}\n")
        logging.info(f"{issue} report saved at {report_path}")
    except Exception as e:
        logging.error(f"Error creating {issue} report: {e}")

def save_json_report(package_name: str, fps_data: dict, screenshot_path: str, issue: str, udid: str, test_status: str = 'pass'):
    timestamp = datetime.now().strftime("%Y-%m-%d")
    json_path = os.path.join(LOGS_DIR, f"{package_name}_{udid}_{timestamp}_{str(randint(0, 1000))}_issues.json")
    if  test_status == 'pass':
        report_entry = {}
    report_entry = {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "metrics": fps_data,
        "issue": issue,
        "screenshot_path": screenshot_path
    }
    
    try:
        if os.path.exists(json_path):
            with open(json_path, 'r') as f:
                data = json.load(f)
            if "issues" not in data or not isinstance(data["issues"], list):
                data["issues"] = []
        else:
            data = {
                "package": package_name,
                "app_version": get_app_version(package_name, udid),
                "device_model": get_device_model(udid),
                "android_version": get_android_version(udid),
                "test_status": test_status,
                "issues": []
            }
        
        data["issues"].append(report_entry)
        with open(json_path, 'w') as f:
            json.dump(data, f, indent=4)
        
        logging.info(f"Appended issue to JSON report at {json_path}")
    
    except Exception as e:
        logging.error(f"Error updating JSON report: {e}")

def log_fps_data_to_json(package_name: str, udid: str, fps_data: Dict[str, float]):
    json_log_path = os.path.join(LOGS_DIR, f"{package_name}_{udid}_fps_log.json")
    
    log_entry = {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "p50": fps_data.get("percentile_50th"),
        "p90": fps_data.get("percentile_90th"),
        "p95": fps_data.get("percentile_95th"),
        "total_frames": fps_data.get("total_frames"),
        "janky_frames": fps_data.get("janky_frames"),
        "janky_percentage": fps_data.get("janky_percentage")
    }

    try:
        if os.path.exists(json_log_path):
            with open(json_log_path, 'r') as f:
                data = json.load(f)
        else:
            data = []

        data.append(log_entry)

        with open(json_log_path, 'w') as f:
            json.dump(data, f, indent=4)

        logging.info(f"Appended FPS data to JSON log at {json_log_path}") 
    except Exception as e:
        logging.error(f"Error updating FPS JSON log: {e}")

def categorize_fps(fps_data: Dict[str, float], package_name: str, udid: str):
    if not fps_data:
        return

    p50 = ms_to_int(fps_data.get("percentile_50th", float('inf')))
    p90 = ms_to_int(fps_data.get("percentile_90th", float('inf')))
    p95 = ms_to_int(fps_data.get("percentile_95th", float('inf')))

    thresholds = [
        (p95 > 5000, "ANR"),
        (1000 < p95 <= 5000, "Freeze"),
        (300 < p95 <= 1000, "Hang"),
        (100 < p95 <= 300, "Stutter"),
        (50 < p95 <= 100, "Minor Stutter"),
        (p90 > 300, "Frequent Stutter (p90)"),
        (p50 > 100, "General Lag (p50)")
    ]

    issue = next((label for condition, label in thresholds if condition), None)

    if issue:
        issue_counter[issue] += 1
        log_method = logging.error if issue == "ANR" else logging.warning
        log_method(f"{issue} detected. p50={p50}ms, p90={p90}ms, p95={p95}ms")

        logging.info(f"Taking screenshot for issue {issue} on device {udid}")
        screenshot_path = take_screenshot(issue.replace(' ', '_'), p95, udid)

        screenshot_url = None
        if screenshot_path:
            screenshot_url = upload_file_to_slack(screenshot_path)

        save_issue_report(package_name, fps_data, screenshot_path or "Screenshot_Failed", issue, udid)
        save_json_report(package_name, fps_data, screenshot_path or "Screenshot_Failed", issue, udid, test_status='failed')

        client = WebClient(token=SLACK_TOKEN)
        fps_data_for_slack = fps_data.copy()
        fps_data_for_slack['timestamp'] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        post_performance_report_slack(client, SLACK_CHANNEL, package_name, fps_data_for_slack, issue, screenshot_url)

    else:
        logging.info(f"Smooth performance. p50={p50}ms, p90={p90}ms, p95={p95}ms")

def monitor_performance(package_name: str, udid: str, duration: Optional[int] = None):
    logging.info(f"Monitoring started for: {package_name}")
    logging.info(f"Android version: {get_android_version(udid)}")
    logging.info(f"Device model: {get_device_model(udid)}")

    start_time = time.time()
    while not stop_event.is_set():
        if duration and (time.time() - start_time) > duration:
            logging.info("Monitoring duration reached.")
            break

        if not is_app_running(package_name, udid):
            logging.warning(f"The app '{package_name}' is not running.")
            time.sleep(2)
            continue

        fps_data = get_fps(package_name, udid)
        if fps_data:
            log_fps_data_to_json(package_name, udid, fps_data)
            categorize_fps(fps_data, package_name, udid)
        time.sleep(2)

    logging.info("Monitoring stopped.")
    logging.info("Summary of issues:")
    for k, v in issue_counter.items():
        logging.info(f"{k}: {v}")
    generate_visual_report(package_name, udid)

def check_performance(package_name: str = None, udid: str = None, duration: Optional[int] = None):
    monitor_performance(package_name, udid, duration)

def shutdown():
    stop_event.set()
    logging.info("Shutdown signal sent to performance monitor.")

def generate_visual_report(package_name: str, udid: str):
    json_log_file = os.path.join(LOGS_DIR, f"{package_name}_{udid}_fps_log.json")
    if not os.path.exists(json_log_file):
        logging.warning(f"JSON log file not found for visual report: {json_log_file}")
        return

    try:
        with open(json_log_file, 'r') as f:
            data = json.load(f)
        
        if not data:
            logging.warning(f"JSON log file {json_log_file} is empty. Cannot generate visual report.")
            return

        df = pd.DataFrame(data)
        if 'timestamp' not in df.columns:
            logging.error(f"'timestamp' column not found in JSON data from {json_log_file}. Cannot generate visual report.")
            return
            
        df['timestamp'] = pd.to_datetime(df['timestamp'])
    except json.JSONDecodeError as e:
        logging.error(f"Error decoding JSON from {json_log_file}: {e}. Cannot generate visual report.")
        return
    except Exception as e:
        logging.error(f"Error processing JSON data for visual report from {json_log_file}: {e}")
        return

    required_numeric_cols = ['p50', 'p90', 'p95']
    for col in required_numeric_cols:
        if col not in df.columns:
            logging.warning(f"Column '{col}' not found in data. It will be skipped in the report.")
            df[col] = float('nan')
        else:
            df[col] = pd.to_numeric(df[col], errors='coerce') 


    if df['p50'].notna().any():
        df['p50_smooth'] = df['p50'].rolling(window=5, min_periods=1).mean()
    else:
        df['p50_smooth'] = float('nan')
        
    if df['p95'].notna().any():
        df['p95_smooth'] = df['p95'].rolling(window=5, min_periods=1).mean()
    else:
        df['p95_smooth'] = float('nan')

    plt.figure(figsize=(14, 7))
    
    if 'p50_smooth' in df.columns and df['p50_smooth'].notna().any():
        plt.plot(df['timestamp'], df['p50_smooth'], label='p50 (Smoothed)')
    if 'p90' in df.columns and df['p90'].notna().any():
        plt.plot(df['timestamp'], df['p90'], label='p90')
    if 'p95_smooth' in df.columns and df['p95_smooth'].notna().any():
        plt.plot(df['timestamp'], df['p95_smooth'], label='p95 (Smoothed)', linestyle='--')

    if 'p95' in df.columns and df['p95'].notna().any():
        anomalies = df[df['p95'] > 300] 
        for ts_anomaly in anomalies['timestamp']:
            plt.axvline(ts_anomaly, color='red', linestyle=':', alpha=0.3)

    plt.title(f"Performance Timeline for {package_name} ({udid})")
    plt.xlabel("Timestamp")
    plt.ylabel("Frame Time (ms)")
    if plt.gca().has_data(): 
        plt.legend()
    plt.grid(True)
    graph_path = os.path.join(LOGS_DIR, f"{package_name}_{udid}_performance_chart.png")
    plt.tight_layout()
    try:
        plt.savefig(graph_path)
        logging.info(f"Visual performance chart saved at {graph_path}")
    except Exception as e_save:
        logging.error(f"Failed to save visual report chart: {e_save}")
    finally:
        plt.close()

if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python performance_monitor.py <package_name> <udid> [duration_seconds]")
        sys.exit(1)
    package = sys.argv[1]
    device = sys.argv[2]
    dur = int(sys.argv[3]) if len(sys.argv) > 3 else None
    check_performance(package, device, duration=10)