from django.urls import path
from .views import index, list_metrics, list_devices, start_monitor, stop_monitor, stream, list_active_monitors, report_monitor, report_page, screenshot, history_api, history_page

urlpatterns = [
    path("", index, name="index"),
    path("api/metrics/", list_metrics, name="list_metrics"),
    path("api/devices/", list_devices, name="list_devices"),
    path("api/monitor/start/", start_monitor, name="start_monitor"),
    path("api/monitor/stop/", stop_monitor, name="stop_monitor"),
    path("api/stream/", stream, name="stream"),
    path("api/monitor/active/", list_active_monitors, name="list_active_monitors"),
    path("api/monitor/report/", report_monitor, name="report_monitor"),
    path("report/", report_page, name="report_page"),
    path("screenshot/", screenshot, name="screenshot"),
    path("api/reports/history/", history_api, name="history_api"),
    path("history/", history_page, name="history_page"),
]
