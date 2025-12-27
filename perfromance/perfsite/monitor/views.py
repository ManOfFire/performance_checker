import os
import json
from django.http import JsonResponse, StreamingHttpResponse, HttpResponseBadRequest
from django.views.decorators.csrf import csrf_exempt
from django.shortcuts import render
from .adb_utilies import list_devices as adb_list_devices
from .perf_metrics import AVAILABLE_PERFORMANCE_METRICS
from .ui_tests import AVAILABLE_UI_METRICS
from .threads import MonitorManager
from datetime import datetime
import urllib.parse
import mimetypes

def index(request):
    return render(request, "monitor/index.html")

def list_metrics(request):
    perf_obj = {}
    if isinstance(AVAILABLE_PERFORMANCE_METRICS, dict):
        perf_obj = AVAILABLE_PERFORMANCE_METRICS.get("performance", {})
    elif isinstance(AVAILABLE_PERFORMANCE_METRICS, list):
        perf_obj = {"general": AVAILABLE_PERFORMANCE_METRICS}
    else:
        perf_obj = {}
    ui_obj = {}
    if isinstance(AVAILABLE_UI_METRICS, dict):
        ui_obj = AVAILABLE_UI_METRICS
    elif isinstance(AVAILABLE_UI_METRICS, list):
        for item in AVAILABLE_UI_METRICS:
            if isinstance(item, dict):
                for k, v in item.items():
                    ui_obj[k] = v
    else:
        ui_obj = {}
    return JsonResponse({"performance": perf_obj, "ui": ui_obj})

def list_devices(request):
    return JsonResponse({"devices": adb_list_devices()})

@csrf_exempt
def start_monitor(request):
    if request.method != "POST":
        return HttpResponseBadRequest("invalid")
    try:
        data = json.loads(request.body.decode("utf-8"))
    except Exception:
        return HttpResponseBadRequest("invalid")
    package = data.get("package")
    udid = data.get("udid")
    metrics = data.get("metrics") or []
    interval = data.get("interval")
    duration_min = data.get("duration_min")
    if not package or not udid or not isinstance(metrics, list):
        return HttpResponseBadRequest("invalid")
    try:
        interval = float(interval) if interval is not None else 2.0
    except Exception:
        interval = 2.0
    try:
        duration_min = float(duration_min) if duration_min is not None else 30.0
    except Exception:
        duration_min = 30.0
    max_duration_seconds = max(0.0, duration_min * 60.0)
    MonitorManager.start(package, udid, metrics, interval, max_duration_seconds)
    return JsonResponse({"status": "started"})

@csrf_exempt
def stop_monitor(request):
    if request.method != "POST":
        return HttpResponseBadRequest("invalid")
    try:
        data = json.loads(request.body.decode("utf-8"))
    except Exception:
        return HttpResponseBadRequest("invalid")
    package = data.get("package")
    udid = data.get("udid")
    if not package or not udid:
        return HttpResponseBadRequest("invalid")
    MonitorManager.stop(package, udid)
    return JsonResponse({"status": "stopped"})

def stream(request):
    package = request.GET.get("package")
    udid = request.GET.get("udid")
    if not package or not udid:
        return HttpResponseBadRequest("invalid")
    q = MonitorManager.get_queue(package, udid)
    if not q:
        return HttpResponseBadRequest("not_started")
    def event_stream():
        while True:
            item = q.get()
            yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
    return StreamingHttpResponse(event_stream(), content_type="text/event-stream")

def list_active_monitors(request):
    return JsonResponse({"active": MonitorManager.list_active()})

def report_monitor(request):
    package = request.GET.get("package")
    udid = request.GET.get("udid")
    if not package or not udid:
        return HttpResponseBadRequest("invalid")
    try:
        MonitorManager.force_write_report(package, udid)
    except Exception:
        pass
    rep = MonitorManager.get_report(package, udid)
    if not rep:
        base = os.path.join(os.path.dirname(__file__), "reports", package)
        best = None
        files = []
        for root, _, fnames in os.walk(base) if os.path.isdir(base) else []:
            for f in fnames:
                if f.endswith(".json"):
                    files.append(os.path.join(root, f))
        files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        for fp in files:
            try:
                with open(fp, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if str(data.get("udid", "")) == str(udid):
                    best = data
                    break
            except Exception:
                continue
        if not best:
            return HttpResponseBadRequest("not_found")
        return JsonResponse(best)
    return JsonResponse(rep)

def report_page(request):
    package = request.GET.get("package")
    udid = request.GET.get("udid")
    run_id = request.GET.get("run_id")
    if not package or not udid:
        return HttpResponseBadRequest("invalid")
    try:
        MonitorManager.force_write_report(package, udid)
    except Exception:
        pass
    rep = None
    if run_id:
        try:
            base = os.path.join(os.path.dirname(__file__), "reports", package)
            target = None
            for root, _, fnames in os.walk(base) if os.path.isdir(base) else []:
                for f in fnames:
                    if f == f"{run_id}.json":
                        target = os.path.join(root, f)
                        break
                if target:
                    break
            if target:
                with open(target, "r", encoding="utf-8") as f:
                    cand = json.load(f)
                if str(cand.get("udid","")) == str(udid):
                    rep = cand
        except Exception:
            rep = None
    if not rep:
        rep = MonitorManager.get_report(package, udid)
        if not rep:
            base = os.path.join(os.path.dirname(__file__), "reports", package)
            best = None
            files = []
            for root, _, fnames in os.walk(base) if os.path.isdir(base) else []:
                for f in fnames:
                    if f.endswith(".json"):
                        files.append(os.path.join(root, f))
            files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
            for fp in files:
                try:
                    with open(fp, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if str(data.get("udid", "")) == str(udid):
                        best = data
                        break
                except Exception:
                    continue
            rep = best
    if not rep:
        return HttpResponseBadRequest("not_found")
    html = "<!doctype html><html><head><meta charset='utf-8'><title>Monitor Report</title><style>body{font-family:Segoe UI,Roboto,system-ui;background:#0b1220;color:#f8fafc;padding:16px;} .panel{background:#111827;border:1px solid #1f2937;border-radius:12px;padding:14px;margin-bottom:12px;} .grid{display:grid;grid-template-columns: repeat(3, 1fr);gap:8px;} .card{background:#0b1220;border:1px solid #1f2937;border-radius:10px;padding:10px;} .k{color:#94a3b8;font-size:12px;} .v{font-size:16px;font-weight:600;} table{width:100%;border-collapse:collapse;} th,td{border:1px solid #1f2937;padding:8px;text-align:left;} th{background:#0b1220;color:#94a3b8;} a.link{color:#3b82f6;text-decoration:none;} .issue{display:inline-block;padding:4px 8px;border-radius:8px;font-size:12px;border:1px solid #1f2937;} .issue.ANR{background:rgba(239,68,68,.15);color:#fecaca;border-color:rgba(239,68,68,.5);} .issue.Hang{background:rgba(245,158,11,.15);color:#fde68a;border-color:rgba(245,158,11,.5);} .issue.Stutter{background:rgba(59,130,246,.15);color:#bfdbfe;border-color:rgba(59,130,246,.5);} .issue.Minor_Stutter{background:rgba(34,197,94,.15);color:#bbf7d0;border-color:rgba(34,197,94,.5);} h3{margin:0 0 8px 0;}</style></head><body>"
    html += "<div class='panel'><h3>خلاصه</h3><div class='grid'>"
    html += "<div class='card'><div class='k'>Package</div><div class='v'>" + str(rep.get("package","")) + "</div></div>"
    html += "<div class='card'><div class='k'>UDID</div><div class='v'>" + str(rep.get("udid","")) + "</div></div>"
    html += "<div class='card'><div class='k'>Version</div><div class='v'>" + str(rep.get("app_version","")) + "</div></div>"
    html += "<div class='card'><div class='k'>Duration (sec)</div><div class='v'>" + str(rep.get("duration_sec","")) + "</div></div>"
    html += "<div class='card'><div class='k'>Interval (sec)</div><div class='v'>" + str(rep.get("interval_sec","")) + "</div></div>"
    html += "<div class='card'><div class='k'>Samples</div><div class='v'>" + str(rep.get("fps_avg",{}).get("samples","")) + "</div></div>"
    html += "</div></div>"
    ic = rep.get("issue_counts", {}) or {}
    html += "<div class='panel'><h3>شمارش Issues</h3><div class='grid'>"
    for k in ["ANR","Hang","Stutter","Minor_Stutter"]:
        html += "<div class='card'><div class='k'>" + k + "</div><div class='v'>" + str(ic.get(k,0)) + "</div></div>"
    html += "</div></div>"
    html += "<div class='panel'><h3>جزییات هر تست</h3>"
    issues = rep.get("issue_events", {}) or {}
    if not any((issues.get("ANR"), issues.get("Hang"), issues.get("Stutter"), issues.get("Minor_Stutter"))):
        html += "<div class='card'><div class='k'>بدون رخداد قابل‌نمایش</div></div>"
    else:
        for k in ["ANR","Hang","Stutter","Minor_Stutter"]:
            evs = issues.get(k) or []
            if not evs:
                continue
            html += "<div class='card'><div class='k'>نوع تست</div><div class='v issue " + k + "'>" + k + "</div></div>"
            html += "<table><thead><tr><th>زمان</th><th>p50</th><th>p90</th><th>p95</th><th>p99</th><th>Janky%</th><th>Total</th><th>Janky</th><th>اسکرین‌شات</th></tr></thead><tbody>"
            for e in evs:
                fps = e.get("fps") or {}
                ts = e.get("ts")
                ts_disp = ""
                try:
                    ts_disp = datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S")
                except Exception:
                    ts_disp = str(ts)
                shot = e.get("screenshot")
                link = ""
                if shot:
                    try:
                        base_shots = os.path.join(os.path.dirname(__file__), "reports", "screenshots")
                        rel = os.path.relpath(shot, base_shots)
                        rel_url = urllib.parse.quote(str(rel).replace("\\","/"))
                        link = "/screenshot/?p=" + rel_url
                    except Exception:
                        link = ""
                html += "<tr><td>" + ts_disp + "</td><td>" + str(fps.get("p50","")) + "</td><td>" + str(fps.get("p90","")) + "</td><td>" + str(fps.get("p95","")) + "</td><td>" + str(fps.get("p99","")) + "</td><td>" + str(fps.get("janky_percentage","")) + "</td><td>" + str(fps.get("total_frames","")) + "</td><td>" + str(fps.get("janky_frames","")) + "</td><td>" + (("<a class='link' href='" + link + "' target='_blank'>مشاهده</a>") if link else "-") + "</td></tr>"
            html += "</tbody></table>"
    html += "</div>"
    events = rep.get("events") or []
    html += "<div class='panel'><h3>رویدادها</h3>"
    if not events:
        html += "<div class='card'><div class='k'>رویدادی ثبت نشده است</div></div>"
    else:
        html += "<table><thead><tr><th>زمان</th><th>Issue</th><th>p50</th><th>p90</th><th>p95</th><th>p99</th><th>Janky%</th><th>Total</th><th>Janky</th><th>اسکرین‌شات</th></tr></thead><tbody>"
        for it in events:
            ts = it.get("ts")
            ts_disp = ""
            try:
                ts_disp = datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                ts_disp = str(ts)
            data = it.get("data") or {}
            fps = data.get("fps") or {}
            cl = data.get("classification") or {}
            issue = cl.get("issue") or "-"
            shot = data.get("screenshot")
            link = ""
            if shot:
                try:
                    base_shots = os.path.join(os.path.dirname(__file__), "reports", "screenshots")
                    rel = os.path.relpath(shot, base_shots)
                    rel_url = urllib.parse.quote(str(rel).replace("\\","/"))
                    link = "/screenshot/?p=" + rel_url
                except Exception:
                    link = ""
            html += "<tr><td>" + ts_disp + "</td><td><span class='issue " + str(issue) + "'>" + str(issue) + "</span></td><td>" + str(fps.get("p50","")) + "</td><td>" + str(fps.get("p90","")) + "</td><td>" + str(fps.get("p95","")) + "</td><td>" + str(fps.get("p99","")) + "</td><td>" + str(fps.get("janky_percentage","")) + "</td><td>" + str(fps.get("total_frames","")) + "</td><td>" + str(fps.get("janky_frames","")) + "</td><td>" + (("<a class='link' href='" + link + "' target='_blank'>مشاهده</a>") if link else "-") + "</td></tr>"
    html += "</div>"
    html += "</body></html>"
    return StreamingHttpResponse(html, content_type="text/html; charset=utf-8")

def history_api(request):
    udid = request.GET.get("udid")
    package = request.GET.get("package")
    limit = request.GET.get("limit")
    if not udid:
        return HttpResponseBadRequest("invalid")
    try:
        maxn = int(limit) if limit else 50
    except Exception:
        maxn = 50
    base = os.path.join(os.path.dirname(__file__), "reports")
    items = []
    targets = []
    if package:
        pkg_base = os.path.join(base, package)
        if os.path.isdir(pkg_base):
            targets.append(pkg_base)
    else:
        for name in os.listdir(base) if os.path.isdir(base) else []:
            d = os.path.join(base, name)
            if os.path.isdir(d):
                targets.append(d)
    files = []
    for t in targets:
        for root, _, fnames in os.walk(t):
            for f in fnames:
                if f.endswith(".json"):
                    files.append(os.path.join(root, f))
    files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    for fp in files[:500]:
        try:
            with open(fp, "r", encoding="utf-8") as f:
                data = json.load(f)
            if str(data.get("udid","")) != str(udid):
                continue
            items.append({
                "package": data.get("package"),
                "app_version": data.get("app_version"),
                "udid": data.get("udid"),
                "run_id": data.get("run_id"),
                "started_at": data.get("started_at"),
                "ended_at": data.get("ended_at"),
                "duration_sec": data.get("duration_sec"),
                "interval_sec": data.get("interval_sec"),
                "issue_counts": data.get("issue_counts", {}),
                "url": f"/report/?udid={urllib.parse.quote(str(data.get('udid')))}&package={urllib.parse.quote(str(data.get('package')))}&run_id={urllib.parse.quote(str(data.get('run_id')))}",
            })
            if len(items) >= maxn:
                break
        except Exception:
            continue
    return JsonResponse({"items": items})

def history_page(request):
    udid = request.GET.get("udid")
    package = request.GET.get("package")
    if not udid:
        return HttpResponseBadRequest("invalid")
    data = history_api(request).content.decode("utf-8")
    try:
        payload = json.loads(data)
    except Exception:
        payload = {"items": []}
    html = "<!doctype html><html><head><meta charset='utf-8'><title>History</title><style>body{font-family:Segoe UI,Roboto,system-ui;background:#0b1220;color:#f8fafc;padding:16px;} .panel{background:#111827;border:1px solid #1f2937;border-radius:12px;padding:14px;margin-bottom:12px;} table{width:100%;border-collapse:collapse;} th,td{border:1px solid #1f2937;padding:8px;text-align:left;} th{background:#0b1220;color:#94a3b8;} a.link{color:#3b82f6;text-decoration:none;} .muted{color:#94a3b8;}</style></head><body>"
    html += "<div class='panel'><h3>تاریخچه تست‌ها</h3><div class='muted'>UDID: " + str(udid) + (" | Package: " + str(package) if package else "") + "</div>"
    items = payload.get("items") or []
    if not items:
        html += "<div class='muted'>آیتمی یافت نشد</div></div></body></html>"
        return StreamingHttpResponse(html, content_type="text/html; charset=utf-8")
    html += "<table><thead><tr><th>زمان پایان</th><th>Package</th><th>Version</th><th>Duration</th><th>ANR</th><th>Hang</th><th>Stutter</th><th>Minor</th><th>گزارش</th></tr></thead><tbody>"
    for it in items:
        try:
            ts = it.get("ended_at")
            ts_disp = datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S") if ts else "-"
        except Exception:
            ts_disp = str(it.get("ended_at"))
        ic = it.get("issue_counts") or {}
        url = it.get("url") or "#"
        html += "<tr><td>" + ts_disp + "</td><td>" + str(it.get("package","")) + "</td><td>" + str(it.get("app_version","")) + "</td><td>" + str(it.get("duration_sec","")) + "</td><td>" + str(ic.get("ANR",0)) + "</td><td>" + str(ic.get("Hang",0)) + "</td><td>" + str(ic.get("Stutter",0)) + "</td><td>" + str(ic.get("Minor_Stutter",0)) + "</td><td><a class='link' href='" + url + "' target='_blank'>باز کردن</a></td></tr>"
    html += "</tbody></table></div></body></html>"
    return StreamingHttpResponse(html, content_type="text/html; charset=utf-8")
def screenshot(request):
    p = request.GET.get("p")
    if not p:
        return HttpResponseBadRequest("invalid")
    base = os.path.join(os.path.dirname(__file__), "reports", "screenshots")
    safe = p.replace("/", os.sep)
    target = os.path.normpath(os.path.join(base, safe))
    base_norm = os.path.normpath(base)
    if not target.startswith(base_norm):
        return HttpResponseBadRequest("invalid")
    if not os.path.exists(target) or not os.path.isfile(target):
        return HttpResponseBadRequest("not_found")
    mime, _ = mimetypes.guess_type(target)
    ct = mime or "application/octet-stream"
    try:
        with open(target, "rb") as f:
            data = f.read()
        return StreamingHttpResponse(data, content_type=ct)
    except Exception:
        return HttpResponseBadRequest("error")
