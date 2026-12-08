"""Installed application discovery and running application manager (Linux, Windows, macOS)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

import psutil

from pc_remote.config import AppConfig
from pc_remote.utils import IS_MACOS, IS_WINDOWS, escape_html

_DESKTOP_EXEC_PLACEHOLDERS = re.compile(r"\s+%[fFuUdDnNickvm]")

_SYSTEM_PROCESS_NOISE = frozenset(
    {
        "systemd",
        "kthreadd",
        "init",
        "dbus-daemon",
        "dbus-broker",
        "udevd",
        "systemd-journald",
        "systemd-udevd",
        "systemd-logind",
        "systemd-resolved",
        "polkitd",
        "accounts-daemon",
        "avahi-daemon",
        "cron",
        "rsyslogd",
        "snapd",
        "networkmanager",
        "wpa_supplicant",
        "bluetoothd",
        "pipewire",
        "wireplumber",
        "pulseaudio",
        "xdg-document-portal",
        "xdg-permission-store",
        "gvfsd",
        "at-spi-bus-launcher",
        "svchost.exe",
        "csrss.exe",
        "wininit.exe",
        "services.exe",
        "lsass.exe",
        "smss.exe",
        "system",
        "registry",
        "idle",
    }
)


@dataclass
class InstalledApp:
    name: str
    command: str
    source: str = "system"


@dataclass
class RunningApp:
    name: str
    pids: list[int]
    memory_mb: float
    cpu_percent: float


def _parse_desktop_file(path: Path) -> InstalledApp | None:
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    in_entry = False
    name = ""
    exec_cmd = ""
    hidden = False
    no_display = False
    entry_type = ""

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            in_entry = line == "[Desktop Entry]"
            continue
        if not in_entry or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if key == "Name" and not name:
            name = val
        elif key == "Exec" and not exec_cmd:
            exec_cmd = _DESKTOP_EXEC_PLACEHOLDERS.sub("", val).strip()
        elif key == "Hidden" and val.lower() == "true":
            hidden = True
        elif key == "NoDisplay" and val.lower() == "true":
            no_display = True
        elif key == "Type":
            entry_type = val

    if hidden or no_display or not name or not exec_cmd:
        return None
    if entry_type and entry_type != "Application":
        return None
    return InstalledApp(name=name, command=exec_cmd, source="desktop")


def discover_installed_apps(config: AppConfig, query: str = "") -> list[InstalledApp]:
    """Discover launchable applications on Linux, Windows, or macOS plus quick_apps."""
    apps_by_key: dict[str, InstalledApp] = {}

    # Include configured quick_apps first
    for app_name, cmd_str in (config.system.get("quick_apps") or {}).items():
        clean_name = str(app_name).strip()
        clean_cmd = str(cmd_str).strip()
        if clean_name and clean_cmd:
            apps_by_key[clean_name.lower()] = InstalledApp(name=clean_name, command=clean_cmd, source="quick")

    if IS_WINDOWS:
        builtin_win = [
            ("Notepad", "notepad.exe"),
            ("Calculator", "calc.exe"),
            ("Command Prompt (CMD)", "cmd.exe"),
            ("PowerShell", "powershell.exe"),
            ("File Explorer", "explorer.exe"),
            ("Task Manager", "taskmgr.exe"),
            ("Paint", "mspaint.exe"),
        ]
        for app_name, cmd_str in builtin_win:
            apps_by_key.setdefault(app_name.lower(), InstalledApp(name=app_name, command=cmd_str, source="builtin"))

        start_dirs = [
            Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        ]
        for sdir in start_dirs:
            if not sdir.exists():
                continue
            for item in sdir.rglob("*.lnk"):
                key = item.stem.lower()
                if "uninstall" in key:
                    continue
                apps_by_key.setdefault(key, InstalledApp(name=item.stem, command=str(item), source="start_menu"))
    elif IS_MACOS:
        for app_dir in (Path("/Applications"), Path.home() / "Applications"):
            if not app_dir.exists():
                continue
            for item in app_dir.glob("*.app"):
                apps_by_key.setdefault(
                    item.stem.lower(),
                    InstalledApp(name=item.stem, command=f"open -a '{item}'", source="applications"),
                )
    else:
        desktop_dirs = [
            Path.home() / ".local" / "share" / "applications",
            Path("/usr/local/share/applications"),
            Path("/usr/share/applications"),
            Path("/var/lib/snapd/desktop/applications"),
            Path.home() / ".local" / "share" / "flatpak" / "exports" / "share" / "applications",
            Path("/var/lib/flatpak/exports/share/applications"),
        ]
        for ddir in desktop_dirs:
            if not ddir.exists():
                continue
            try:
                entries = list(ddir.glob("*.desktop"))
            except OSError:
                continue
            for desktop_file in entries:
                parsed = _parse_desktop_file(desktop_file)
                if parsed:
                    apps_by_key.setdefault(parsed.name.lower(), parsed)

    apps = sorted(apps_by_key.values(), key=lambda a: (0 if a.source == "quick" else 1, a.name.lower()))
    needle = query.strip().lower()
    if needle:
        apps = [a for a in apps if needle in a.name.lower() or needle in a.command.lower()]
    return apps


def list_running_apps(include_system: bool = False) -> list[RunningApp]:
    """Group running processes by app name, sorted by RAM usage."""
    self_pid = os.getpid()
    current_user = ""
    try:
        current_user = psutil.Process(self_pid).username()
    except Exception:
        pass

    grouped: dict[str, dict[str, object]] = {}
    for proc in psutil.process_iter(["pid", "name", "username", "memory_info", "cpu_percent"]):
        try:
            info = proc.info
            pid = int(info["pid"])
            if pid <= 1 or pid == self_pid:
                continue
            name = (info.get("name") or "").strip()
            if not name:
                continue
            lname = name.lower()
            if not include_system:
                if current_user and info.get("username") and info.get("username") != current_user:
                    continue
                if lname in _SYSTEM_PROCESS_NOISE or lname.startswith(("kworker", "migration/", "rcu_", "irq/")):
                    continue

            mem_info = info.get("memory_info")
            mem_mb = (mem_info.rss / (1024 * 1024)) if mem_info else 0.0
            cpu = float(info.get("cpu_percent") or 0.0)

            bucket = grouped.get(name)
            if bucket is None:
                grouped[name] = {"pids": [pid], "mem": mem_mb, "cpu": cpu}
            else:
                bucket["pids"].append(pid)  # type: ignore[union-attr]
                bucket["mem"] = float(bucket["mem"]) + mem_mb  # type: ignore[arg-type]
                bucket["cpu"] = float(bucket["cpu"]) + cpu  # type: ignore[arg-type]
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    apps = [
        RunningApp(
            name=name,
            pids=list(data["pids"]),  # type: ignore[arg-type]
            memory_mb=float(data["mem"]),  # type: ignore[arg-type]
            cpu_percent=float(data["cpu"]),  # type: ignore[arg-type]
        )
        for name, data in grouped.items()
    ]
    apps.sort(key=lambda a: a.memory_mb, reverse=True)
    return apps


def close_running_app(app_name: str, pids: list[int], *, force: bool = False) -> tuple[bool, str]:
    """Terminate or kill all matching PIDs for a running application."""
    self_pid = os.getpid()
    closed = 0
    errors: list[str] = []
    for pid in pids:
        if pid == self_pid:
            continue
        try:
            proc = psutil.Process(pid)
            if force:
                proc.kill()
            else:
                proc.terminate()
            closed += 1
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            errors.append(f"PID {pid}: permission denied")
        except Exception as exc:
            errors.append(f"PID {pid}: {exc}")

    if closed > 0:
        verb = "Force-killed" if force else "Sent close signal to"
        suffix = f" ({len(errors)} skipped)" if errors else ""
        return True, f"🛑 {verb} <b>{escape_html(app_name)}</b> ({closed} process(es)){suffix}."
    if errors:
        return False, f"❌ Could not close <b>{escape_html(app_name)}</b>: {escape_html('; '.join(errors[:3]))}"
    return False, f"⚠️ <b>{escape_html(app_name)}</b> is no longer running."
