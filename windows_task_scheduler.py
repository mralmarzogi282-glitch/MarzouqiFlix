"""Per-user Windows Task Scheduler integration using built-in Windows tools.

A single stable task name is always updated in place. Registration uses the
current user's interactive token and least privilege; this module never elevates
or stores passwords. Windows-only operations are injectable for Linux tests.
"""
from __future__ import annotations

import getpass
import json
import os
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

TASK_NAME = "MarzouqiFlix-AutoStart"
TASK_PATH = "\\"
CONFIG_NAME = "windows-task-scheduler.json"
TASK_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"
ET.register_namespace("", TASK_NS)
WEEKDAYS = {"monday": "Monday", "tuesday": "Tuesday", "wednesday": "Wednesday",
            "thursday": "Thursday", "friday": "Friday", "saturday": "Saturday", "sunday": "Sunday"}


def _tag(name: str) -> str:
    return f"{{{TASK_NS}}}{name}"


def _child(parent, name: str, text: str | None = None):
    element = ET.SubElement(parent, _tag(name))
    if text is not None:
        element.text = str(text)
    return element


def default_settings() -> dict:
    return {"enabled": False, "mode": "logon", "time": "09:00", "days": ["monday", "tuesday", "wednesday", "thursday", "friday"]}


def _validate(settings: dict) -> dict:
    if not isinstance(settings, dict):
        raise ValueError("إعدادات الجدولة غير صالحة")
    mode = str(settings.get("mode") or "logon").strip().lower()
    if mode not in {"logon", "startup", "daily", "weekly"}:
        raise ValueError("اختر نمط جدولة صالحاً")
    enabled = bool(settings.get("enabled"))
    time_value = str(settings.get("time") or "09:00").strip()
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", time_value):
        raise ValueError("صيغة الوقت المطلوبة HH:MM مثل 08:30")
    raw_days = settings.get("days") or []
    if not isinstance(raw_days, (list, tuple, set)):
        raise ValueError("قائمة أيام الأسبوع غير صالحة")
    days = list(dict.fromkeys(str(day).strip().lower() for day in raw_days))
    if any(day not in WEEKDAYS for day in days):
        raise ValueError("اختر أياماً صحيحة من الأسبوع")
    if mode == "weekly" and not days:
        raise ValueError("حدد يوماً واحداً على الأقل للجدولة الأسبوعية")
    return {"enabled": enabled, "mode": mode, "time": time_value, "days": days}


def build_task_xml(settings: dict, *, username: str, command: str, arguments: str = "", working_directory: str = "") -> bytes:
    config = _validate(settings)
    if not config["enabled"]:
        raise ValueError("لا يمكن إنشاء مهمة معطّلة")
    if not username or not command:
        raise ValueError("تعذر تحديد حساب Windows أو أمر التشغيل")
    root = ET.Element(_tag("Task"), {"version": "1.4"})
    registration = _child(root, "RegistrationInfo")
    _child(registration, "Author", "MarzouqiFlix")
    _child(registration, "Description", "تشغيل MarzouqiFlix للمستخدم الحالي؛ يتم تحديث هذه المهمة نفسها عند تعديل الجدول.")
    triggers = _child(root, "Triggers")
    if config["mode"] == "startup":
        trigger = _child(triggers, "BootTrigger")
        _child(trigger, "Enabled", "true")
        _child(trigger, "Delay", "PT15S")
    elif config["mode"] == "logon":
        trigger = _child(triggers, "LogonTrigger")
        _child(trigger, "Enabled", "true")
        _child(trigger, "UserId", username)
    else:
        date_time = f"{datetime.now().astimezone().strftime('%Y-%m-%d')}T{config['time']}:00"
        trigger = _child(triggers, "CalendarTrigger")
        _child(trigger, "StartBoundary", date_time)
        _child(trigger, "Enabled", "true")
        schedule = _child(trigger, "ScheduleByDay" if config["mode"] == "daily" else "ScheduleByWeek")
        if config["mode"] == "daily":
            _child(schedule, "DaysInterval", "1")
        else:
            _child(schedule, "WeeksInterval", "1")
            days_node = _child(schedule, "DaysOfWeek")
            for day in config["days"]:
                _child(days_node, WEEKDAYS[day])
    principals = _child(root, "Principals")
    principal = ET.SubElement(principals, _tag("Principal"), {"id": "Author"})
    _child(principal, "UserId", username)
    _child(principal, "LogonType", "InteractiveToken")
    _child(principal, "RunLevel", "LeastPrivilege")
    settings_node = _child(root, "Settings")
    _child(settings_node, "MultipleInstancesPolicy", "IgnoreNew")
    _child(settings_node, "DisallowStartIfOnBatteries", "false")
    _child(settings_node, "StopIfGoingOnBatteries", "false")
    _child(settings_node, "StartWhenAvailable", "true")
    _child(settings_node, "RunOnlyIfNetworkAvailable", "false")
    _child(settings_node, "Enabled", "true")
    _child(settings_node, "Hidden", "false")
    _child(settings_node, "WakeToRun", "false")
    _child(settings_node, "ExecutionTimeLimit", "PT0S")
    _child(settings_node, "Priority", "7")
    actions = ET.SubElement(root, _tag("Actions"), {"Context": "Author"})
    action = _child(actions, "Exec")
    _child(action, "Command", command)
    _child(action, "Arguments", arguments)
    if working_directory:
        _child(action, "WorkingDirectory", working_directory)
    return ET.tostring(root, encoding="utf-16", xml_declaration=True)


def _run(args: list[str], **kwargs):
    kwargs.setdefault("capture_output", True)
    kwargs.setdefault("text", True)
    kwargs.setdefault("timeout", 25)
    kwargs.setdefault("check", False)
    return subprocess.run(args, **kwargs)


def _task_cli() -> str:
    if os.name == "nt":
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        candidate = Path(system_root) / "System32" / "schtasks.exe"
        if candidate.is_file():
            return str(candidate)
    return "schtasks.exe"


def _username() -> str:
    username = os.environ.get("USERNAME") or getpass.getuser()
    domain = os.environ.get("USERDOMAIN")
    return f"{domain}\\{username}" if domain and domain not in {".", ""} else username


def _write_local_config(config: dict, app_home: str | os.PathLike) -> None:
    folder = Path(app_home) / "config"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / CONFIG_NAME
    temp = folder / f".{CONFIG_NAME}.{os.getpid()}.tmp"
    temp.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


def load_settings(app_home: str | os.PathLike) -> dict:
    path = Path(app_home) / "config" / CONFIG_NAME
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
        return _validate(config)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return default_settings()


def save_settings(settings: dict, *, app_home: str | os.PathLike, command: str, arguments: str = "",
                  working_directory: str = "", username: str | None = None, runner=None,
                  platform_name: str | None = None) -> dict:
    """Create/update or disable the one task. runner/platform_name enable mock tests."""
    config = _validate(settings)
    if (platform_name or os.name) != "nt":
        return {"ok": False, "error": "جدولة Windows متاحة على Windows فقط."}
    run = runner or _run
    cli = _task_cli()
    if config["enabled"]:
        xml_bytes = build_task_xml(config, username=username or _username(), command=command,
                                   arguments=arguments, working_directory=working_directory)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(prefix="marzouqiflix-task-", suffix=".xml", delete=False) as handle:
                temp_path = handle.name
                handle.write(xml_bytes)
            result = run([cli, "/Create", "/TN", TASK_NAME, "/XML", temp_path, "/F"])
        finally:
            if temp_path:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass
        if result.returncode != 0:
            detail = (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
            return {"ok": False, "error": detail or "رفض Windows تسجيل المهمة."}
    else:
        query = run([cli, "/Query", "/TN", TASK_NAME])
        if query.returncode == 0:
            result = run([cli, "/Change", "/TN", TASK_NAME, "/DISABLE"])
            if result.returncode != 0:
                detail = (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
                return {"ok": False, "error": detail or "تعذر تعطيل المهمة."}
    _write_local_config(config, app_home)
    return {"ok": True, "settings": config, "task_name": TASK_NAME}


def cancel_task(*, app_home: str | os.PathLike, runner=None, platform_name: str | None = None) -> dict:
    if (platform_name or os.name) != "nt":
        return {"ok": False, "error": "إلغاء مهام Windows متاح على Windows فقط."}
    run = runner or _run
    cli = _task_cli()
    query = run([cli, "/Query", "/TN", TASK_NAME])
    if query.returncode == 0:
        result = run([cli, "/Delete", "/TN", TASK_NAME, "/F"])
        if result.returncode != 0:
            detail = (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
            return {"ok": False, "error": detail or "تعذر إلغاء المهمة."}
    config = default_settings()
    config["enabled"] = False
    _write_local_config(config, app_home)
    return {"ok": True, "settings": config, "task_name": TASK_NAME}


def get_status(*, runner=None, platform_name: str | None = None) -> dict:
    if (platform_name or os.name) != "nt":
        return {"supported": False, "exists": False, "enabled": False, "state": "unsupported", "next_run": None}
    run = runner or _run
    script = (
        "$ErrorActionPreference='SilentlyContinue'; "
        f"$t=Get-ScheduledTask -TaskName '{TASK_NAME}' -TaskPath '\\' -ErrorAction SilentlyContinue; "
        "if($null -eq $t){ @{exists=$false;enabled=$false;state='missing';next_run=$null} | ConvertTo-Json -Compress; exit 0 }; "
        "$i=Get-ScheduledTaskInfo -InputObject $t; "
        "$n=$null; if($i.NextRunTime -and $i.NextRunTime.Year -gt 1){$n=$i.NextRunTime.ToString('o')}; "
        "@{exists=$true;enabled=[bool]$t.Settings.Enabled;state=[string]$t.State;next_run=$n} | ConvertTo-Json -Compress"
    )
    shell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    exe = str(shell) if shell.is_file() else "powershell.exe"
    result = run([exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script])
    if result.returncode != 0:
        detail = (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
        return {"supported": True, "exists": False, "enabled": False, "state": "error", "next_run": None, "error": detail}
    try:
        data = json.loads((result.stdout or "").strip())
        data["supported"] = True
        return data
    except (ValueError, TypeError, json.JSONDecodeError):
        return {"supported": True, "exists": False, "enabled": False, "state": "error", "next_run": None,
                "error": "تعذر قراءة حالة Task Scheduler."}
