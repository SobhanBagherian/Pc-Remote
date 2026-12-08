"""System monitoring, processes, sensors, and resource alerts."""

from __future__ import annotations

import asyncio
import datetime
import os
import platform
import time
from pathlib import Path
from typing import Any

import psutil

from pc_remote.config import AppConfig
from pc_remote.utils import escape_html, format_bytes, format_duration, make_progress_bar


def _get_battery_line() -> str | None:
    battery = psutil.sensors_battery()
    if battery is None:
        return None
    status = "🔌 Charging" if battery.power_plugged else "🔋 On Battery"
    extra = ""
    if not battery.power_plugged and battery.secsleft not in (psutil.POWER_TIME_UNLIMITED, psutil.POWER_TIME_UNKNOWN):
        extra = f" (~{format_duration(battery.secsleft)})"
    return f"{status}: <b>{battery.percent:.0f}%</b>{extra}"


async def get_system_overview(config: AppConfig) -> str:
    """Collect a comprehensive system status report."""
    cpu_total = await asyncio.to_thread(psutil.cpu_percent, 0.4)
    cpu_per_core = psutil.cpu_percent(interval=None, percpu=True)
    cpu_freq = psutil.cpu_freq()

    vm = psutil.virtual_memory()
    swap = psutil.swap_memory()
    boot_ts = psutil.boot_time()
    uptime = time.time() - boot_ts
    boot_dt = datetime.datetime.fromtimestamp(boot_ts).strftime("%Y-%m-%d %H:%M:%S")
    load_str = "N/A"
    if hasattr(os, "getloadavg"):
        load1, load5, load15 = os.getloadavg()
        load_str = f"{load1:.2f} / {load5:.2f} / {load15:.2f}"

    label = escape_html(config.system.get("hostname_label", platform.node()))
    lines = [
        f"🖥 <b>System Status — {label}</b>",
        f"🏷 Host: <code>{escape_html(platform.node())}</code> | OS: <code>{escape_html(platform.system())} {escape_html(platform.release())}</code>",
        f"⏱ Uptime: <b>{format_duration(uptime)}</b> (Boot: <code>{boot_dt}</code>)",
        "",
        f"⚙️ <b>CPU:</b> <code>{make_progress_bar(cpu_total)}</code> <b>{cpu_total:.1f}%</b>"
        + (f" ({cpu_freq.current:.0f} MHz)" if cpu_freq else ""),
        f"📈 Load Avg: <code>{load_str}</code> | Cores: {len(cpu_per_core)}",
    ]

    if cpu_per_core:
        cores_str = " ".join(f"C{idx}:{val:.0f}%" for idx, val in enumerate(cpu_per_core[:8]))
        if len(cpu_per_core) > 8:
            cores_str += f" (+{len(cpu_per_core) - 8})"
        lines.append(f"🔹 Per Core: <code>{cores_str}</code>")

    lines.extend(
        [
            "",
            f"🧠 <b>RAM:</b> <code>{make_progress_bar(vm.percent)}</code> <b>{vm.percent:.1f}%</b>",
            f"   Used: {format_bytes(vm.used)} / {format_bytes(vm.total)} (Free: {format_bytes(vm.available)})",
        ]
    )

    if swap.total > 0:
        lines.append(
            f"💾 <b>Swap:</b> <code>{make_progress_bar(swap.percent)}</code> <b>{swap.percent:.1f}%</b> "
            f"({format_bytes(swap.used)} / {format_bytes(swap.total)})"
        )

    lines.append("")
    lines.append("💿 <b>Disks:</b>")
    seen_devices: set[str] = set()
    for part in psutil.disk_partitions(all=False):
        if (
            part.device in seen_devices
            or part.fstype in ("squashfs", "tmpfs", "devtmpfs")
            or "cdrom" in (part.opts or "").lower()
        ):
            continue
        seen_devices.add(part.device)
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except (PermissionError, OSError):
            continue
        lines.append(
            f"• <code>{escape_html(part.mountpoint)}</code>: "
            f"<code>{make_progress_bar(usage.percent, 8)}</code> <b>{usage.percent:.0f}%</b> "
            f"({format_bytes(usage.used)} / {format_bytes(usage.total)})"
        )

    battery_line = _get_battery_line()
    if battery_line:
        lines.extend(["", battery_line])

    return "\n".join(lines)


def get_temperatures_and_fans() -> str:
    """Return hardware temperature sensors, fan speeds, and battery info."""
    lines = ["🌡 <b>Sensors &amp; Temperatures</b>", ""]

    temps = psutil.sensors_temperatures() if hasattr(psutil, "sensors_temperatures") else {}
    if temps:
        for chip, entries in temps.items():
            lines.append(f"<b>{escape_html(chip)}</b>:")
            for entry in entries[:6]:
                label = entry.label or "Sensor"
                high = f" (Max: {entry.high:.0f}°C)" if entry.high else ""
                lines.append(f"  • {escape_html(label)}: <b>{entry.current:.1f}°C</b>{high}")
    else:
        lines.append("• No temperature sensors available.")

    fans = psutil.sensors_fans() if hasattr(psutil, "sensors_fans") else {}
    if fans:
        lines.append("")
        lines.append("🌀 <b>Fans:</b>")
        for chip, entries in fans.items():
            for entry in entries:
                label = entry.label or chip
                lines.append(f"  • {escape_html(label)}: <b>{entry.current} RPM</b>")

    battery_line = _get_battery_line()
    if battery_line:
        lines.extend(["", battery_line])

    return "\n".join(lines)


async def get_top_processes(sort_by: str = "cpu", limit: int = 15) -> str:
    """List top processes sorted by CPU or memory usage."""
    def _collect() -> list[dict[str, Any]]:
        procs: list[dict[str, Any]] = []
        for proc in psutil.process_iter(["pid", "name", "username", "memory_percent", "cpu_percent"]):
            try:
                info = proc.info
                procs.append(
                    {
                        "pid": info["pid"],
                        "name": info["name"] or "?",
                        "user": info["username"] or "?",
                        "cpu": info["cpu_percent"] or 0.0,
                        "mem": info["memory_percent"] or 0.0,
                    }
                )
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        key = "mem" if sort_by == "memory" else "cpu"
        procs.sort(key=lambda item: item[key], reverse=True)
        return procs[:limit]

    for p in psutil.process_iter([]):
        try:
            p.cpu_percent(None)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    await asyncio.sleep(0.35)
    top = await asyncio.to_thread(_collect)

    title = "RAM" if sort_by == "memory" else "CPU"
    lines = [f"📋 <b>Top Processes (by {title})</b>", ""]
    lines.append("<pre>")
    lines.append(f"{'PID':>7} {'CPU%':>6} {'RAM%':>6}  NAME")
    for item in top:
        name = str(item["name"])[:22]
        lines.append(f"{item['pid']:>7} {item['cpu']:>5.1f}% {item['mem']:>5.1f}%  {escape_html(name)}")
    lines.append("</pre>")
    lines.append("\nTo terminate a process: <code>/kill PID</code>")
    return "\n".join(lines)


def search_processes(query: str, limit: int = 20) -> str:
    """Search running processes matching query in name or cmdline."""
    q = query.strip().lower()
    if not q:
        return "Please provide a search query."

    matches: list[str] = []
    for proc in psutil.process_iter(["pid", "name", "memory_percent", "cmdline"]):
        try:
            info = proc.info
            name = (info.get("name") or "").lower()
            cmdline = " ".join(info.get("cmdline") or []).lower()
            if q in name or q in cmdline:
                mem = info.get("memory_percent") or 0.0
                matches.append(f"• PID <code>{info['pid']}</code> | <b>{escape_html(info.get('name'))}</b> (RAM: {mem:.1f}%)")
                if len(matches) >= limit:
                    break
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if not matches:
        return f"No processes found matching <code>{escape_html(query)}</code>."
    return f"🔎 <b>Matching Processes ({len(matches)}):</b>\n\n" + "\n".join(matches)


def kill_process(pid: int, force: bool = False) -> tuple[bool, str]:
    """Terminate or kill a process by PID."""
    if pid == os.getpid():
        return False, "Cannot terminate the bot process itself!"
    try:
        proc = psutil.Process(pid)
        name = proc.name()
        if force:
            proc.kill()
        else:
            proc.terminate()
        return True, f"Process <b>{escape_html(name)}</b> (PID: <code>{pid}</code>) terminated."
    except psutil.NoSuchProcess:
        return False, f"Process with PID <code>{pid}</code> was not found."
    except psutil.AccessDenied:
        return False, f"Permission denied to terminate PID <code>{pid}</code>."
    except Exception as exc:
        return False, f"Error terminating process: {escape_html(exc)}"


class ResourceAlertMonitor:
    """Tracks resource thresholds and emits cooldown-rate-limited alerts."""

    def __init__(self) -> None:
        self._last_alert: dict[str, float] = {}

    def _can_alert(self, key: str, cooldown_minutes: float) -> bool:
        now = time.monotonic()
        last = self._last_alert.get(key)
        if last is None or (now - last) >= cooldown_minutes * 60.0:
            self._last_alert[key] = now
            return True
        return False

    async def check(self, config: AppConfig) -> list[str]:
        """Return any threshold alert messages triggered right now."""
        mon = config.monitoring
        if not mon.get("enable_resource_alerts", True):
            return []

        cooldown = float(mon.get("alert_cooldown_minutes", 15))
        alerts: list[str] = []

        cpu = await asyncio.to_thread(psutil.cpu_percent, 0.5)
        cpu_thresh = float(mon.get("cpu_threshold_percent", 90))
        if cpu >= cpu_thresh and self._can_alert("cpu", cooldown):
            alerts.append(f"⚠️ <b>CPU Alert:</b> CPU usage reached <b>{cpu:.1f}%</b> (threshold: {cpu_thresh:.0f}%).")

        ram = psutil.virtual_memory().percent
        ram_thresh = float(mon.get("ram_threshold_percent", 90))
        if ram >= ram_thresh and self._can_alert("ram", cooldown):
            alerts.append(f"⚠️ <b>RAM Alert:</b> Memory usage reached <b>{ram:.1f}%</b> (threshold: {ram_thresh:.0f}%).")

        disk_thresh = float(mon.get("disk_threshold_percent", 90))
        root_mount = Path.home().anchor or "/"
        root_disk = psutil.disk_usage(root_mount).percent
        if root_disk >= disk_thresh and self._can_alert("disk_root", cooldown):
            alerts.append(f"⚠️ <b>Disk Alert ({escape_html(root_mount)}):</b> Disk usage reached <b>{root_disk:.1f}%</b>.")

        battery = psutil.sensors_battery()
        bat_thresh = float(mon.get("battery_low_percent", 15))
        if battery and not battery.power_plugged and battery.percent <= bat_thresh:
            if self._can_alert("battery", cooldown):
                alerts.append(f"🪫 <b>Low Battery Alert:</b> Battery level is at <b>{battery.percent:.0f}%</b>!")

        return alerts
