"""Power, session, scheduled shutdown/reboot, and power profile controls (Linux, Windows, macOS)."""

from __future__ import annotations

import asyncio
import ctypes
import datetime
import re
from typing import Awaitable, Callable

from pc_remote.utils import IS_MACOS, IS_WINDOWS, escape_html, run_cmd, which_any


class PowerManager:
    """Manages system power actions, screen lock, profiles, and scheduled timers."""

    def __init__(self) -> None:
        self._timer_task: asyncio.Task[None] | None = None
        self._scheduled_action: str | None = None
        self._scheduled_at: datetime.datetime | None = None

    async def shutdown(self) -> tuple[bool, str]:
        if IS_WINDOWS:
            rc, out, err = await run_cmd(["shutdown", "/s", "/t", "0"])
        elif IS_MACOS:
            rc, out, err = await run_cmd(["osascript", "-e", 'tell app "System Events" to shut down'])
        else:
            rc, out, err = await run_cmd(["systemctl", "poweroff"])
        if rc == 0:
            return True, "🔌 Shutdown command sent."
        return False, f"Failed to shut down system: {escape_html(err or out)}"

    async def reboot(self) -> tuple[bool, str]:
        if IS_WINDOWS:
            rc, out, err = await run_cmd(["shutdown", "/r", "/t", "0"])
        elif IS_MACOS:
            rc, out, err = await run_cmd(["osascript", "-e", 'tell app "System Events" to restart'])
        else:
            rc, out, err = await run_cmd(["systemctl", "reboot"])
        if rc == 0:
            return True, "🔄 Reboot command sent."
        return False, f"Failed to reboot system: {escape_html(err or out)}"

    async def suspend(self) -> tuple[bool, str]:
        if IS_WINDOWS:
            rc, out, err = await run_cmd(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])
        elif IS_MACOS:
            rc, out, err = await run_cmd(["pmset", "sleepnow"])
        else:
            rc, out, err = await run_cmd(["systemctl", "suspend"])
        if rc == 0:
            return True, "💤 System is entering Sleep mode."
        return False, f"Failed to suspend system: {escape_html(err or out)}"

    async def hibernate(self) -> tuple[bool, str]:
        if IS_WINDOWS:
            rc, out, err = await run_cmd(["shutdown", "/h"])
        elif IS_MACOS:
            return False, "Hibernate is not supported directly via CLI on macOS."
        else:
            rc, out, err = await run_cmd(["systemctl", "hibernate"])
        if rc == 0:
            return True, "❄️ System is entering Hibernate mode."
        return False, f"Failed to hibernate system: {escape_html(err or out)}"

    async def _linux_session_id(self) -> str | None:
        rc, out, _ = await run_cmd(["loginctl", "list-sessions", "--no-legend"])
        if rc != 0 or not out:
            return None
        fallback_id: str | None = None
        for line in out.splitlines():
            parts = line.split()
            if len(parts) < 3:
                continue
            sid = parts[0]
            if "tty" in line or "seat" in line:
                return sid
            if fallback_id is None:
                fallback_id = sid
        return fallback_id

    async def lock_screen(self) -> tuple[bool, str]:
        if IS_WINDOWS:
            try:
                ok = bool(ctypes.windll.user32.LockWorkStation())  # type: ignore[attr-defined]
                return (True, "🔒 Screen locked.") if ok else (False, "Failed to lock Windows workstation.")
            except Exception as exc:
                return False, f"Failed to lock screen: {escape_html(exc)}"
        if IS_MACOS:
            rc, out, err = await run_cmd(["pmset", "displaysleepnow"])
            return (True, "🔒 Display put to sleep / locked.") if rc == 0 else (False, escape_html(err or out))

        sid = await self._linux_session_id()
        cmd = ["loginctl", "lock-session", sid] if sid else ["loginctl", "lock-sessions"]
        rc, out, err = await run_cmd(cmd)
        if rc == 0:
            return True, "🔒 Screen locked."
        return False, f"Failed to lock screen: {escape_html(err or out)}"

    async def unlock_screen(self) -> tuple[bool, str]:
        if IS_WINDOWS or IS_MACOS:
            return False, "Remote screen unlock is not supported on this OS for security reasons."
        sid = await self._linux_session_id()
        cmd = ["loginctl", "unlock-session", sid] if sid else ["loginctl", "unlock-sessions"]
        rc, out, err = await run_cmd(cmd)
        if rc == 0:
            return True, "🔓 Screen unlocked."
        return False, f"Failed to unlock screen: {escape_html(err or out)}"

    async def get_power_profile(self) -> str:
        if IS_WINDOWS:
            rc, out, err = await run_cmd(["powercfg", "/getactivescheme"])
            if rc == 0:
                m = re.search(r"\(([^)]+)\)", out)
                name = m.group(1) if m else out
                return f"⚡ Current Power Scheme: <b>{escape_html(name)}</b>"
            return f"Failed to read Windows power scheme: {escape_html(err or out)}"
        if IS_MACOS:
            return "Power profiles are managed automatically on macOS."
        if not which_any(["powerprofilesctl"]):
            return "<code>powerprofilesctl</code> is not installed on this system."
        rc, out, err = await run_cmd(["powerprofilesctl", "get"])
        if rc == 0:
            return f"⚡ Current Power Profile: <b>{escape_html(out)}</b>"
        return f"Failed to read power profile: {escape_html(err or out)}"

    async def set_power_profile(self, profile: str) -> tuple[bool, str]:
        if profile not in ("performance", "balanced", "power-saver"):
            return False, "Invalid power profile."
        if IS_WINDOWS:
            guid_map = {
                "performance": "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c",
                "balanced": "381b4222-f694-41f0-9685-ff5bb260df2e",
                "power-saver": "a1841308-3541-4fab-bc81-f71556f20b4a",
            }
            rc, out, err = await run_cmd(["powercfg", "/setactive", guid_map[profile]])
            if rc == 0:
                return True, f"⚡ Windows power scheme switched to <b>{profile}</b>."
            return False, f"Failed to change Windows power scheme: {escape_html(err or out)}"
        if IS_MACOS:
            return False, "Power profile switching is not supported on macOS."
        if not which_any(["powerprofilesctl"]):
            return False, "powerprofilesctl is not installed."
        rc, out, err = await run_cmd(["powerprofilesctl", "set", profile])
        if rc == 0:
            return True, f"⚡ Power profile set to <b>{profile}</b>."
        return False, f"Failed to change power profile: {escape_html(err or out)}"

    def schedule_action(
        self,
        action: str,
        delay_minutes: int,
        notify_cb: Callable[[str], Awaitable[None]],
    ) -> str:
        """Schedule shutdown or reboot after delay_minutes."""
        self.cancel_schedule()
        if action not in ("shutdown", "reboot"):
            return "Invalid scheduled action."
        if delay_minutes < 1:
            return "Delay must be at least 1 minute."

        target_dt = datetime.datetime.now() + datetime.timedelta(minutes=delay_minutes)
        self._scheduled_action = action
        self._scheduled_at = target_dt

        async def _runner() -> None:
            try:
                total_seconds = delay_minutes * 60
                if total_seconds > 60:
                    await asyncio.sleep(total_seconds - 60)
                    await notify_cb(
                        f"⏳ Reminder: System will <b>{action}</b> in <b>1 minute</b>."
                    )
                    await asyncio.sleep(60)
                else:
                    await asyncio.sleep(total_seconds)

                self._scheduled_action = None
                self._scheduled_at = None
                if action == "shutdown":
                    await notify_cb("🔌 Scheduled timer triggered: Shutting down now...")
                    await self.shutdown()
                else:
                    await notify_cb("🔄 Scheduled timer triggered: Rebooting now...")
                    await self.reboot()
            except asyncio.CancelledError:
                return

        self._timer_task = asyncio.create_task(_runner())
        return (
            f"⏰ Scheduled <b>{action}</b> in <b>{delay_minutes} minute(s)</b> "
            f"(at <code>{target_dt.strftime('%H:%M:%S')}</code>)."
        )

    def cancel_schedule(self) -> bool:
        if self._timer_task and not self._timer_task.done():
            self._timer_task.cancel()
            self._timer_task = None
            self._scheduled_action = None
            self._scheduled_at = None
            return True
        self._timer_task = None
        self._scheduled_action = None
        self._scheduled_at = None
        return False

    def get_schedule_status(self) -> str:
        if self._timer_task and not self._timer_task.done() and self._scheduled_at and self._scheduled_action:
            remaining = max(0, int((self._scheduled_at - datetime.datetime.now()).total_seconds()))
            mins, secs = divmod(remaining, 60)
            return (
                f"⏰ Active Timer: <b>{self._scheduled_action}</b> at "
                f"<code>{self._scheduled_at.strftime('%H:%M:%S')}</code> (remaining: {mins}m {secs}s)"
            )
        return "No shutdown/reboot timer is currently active."
