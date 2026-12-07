"""Cross-platform shell execution, OS service manager, and quick app launcher."""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

from pc_remote.config import AppConfig
from pc_remote.utils import IS_MACOS, IS_WINDOWS, escape_html, run_cmd


def _session_env() -> dict[str, str]:
    env = os.environ.copy()
    if not IS_WINDOWS and not IS_MACOS and hasattr(os, "getuid"):
        uid = os.getuid()
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
        env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{uid}/bus")
        env.setdefault("DISPLAY", ":0")
        env.setdefault("WAYLAND_DISPLAY", "wayland-0")
    return env


def is_shell_command_blocked(command: str, config: AppConfig) -> str | None:
    """Check command against blocked_shell_patterns in config.json."""
    normalized = " ".join(command.lower().split())
    for pat in config.security.get("blocked_shell_patterns", []):
        p_norm = " ".join(str(pat).lower().split())
        if p_norm and p_norm in normalized:
            return str(pat)
    return None


async def execute_shell(
    command: str,
    cwd: Path,
    config: AppConfig,
) -> tuple[int, str, Path]:
    """
    Execute a shell command safely with cwd tracking for `cd` commands.
    Returns (returncode, combined_output, new_cwd).
    """
    if not config.security.get("allow_shell", True):
        return -1, "⛔ Shell execution is disabled in config.json.", cwd

    stripped = command.strip()
    if not stripped:
        return 0, "", cwd

    blocked = is_shell_command_blocked(stripped, config)
    if blocked:
        return -1, f"⛔ Command blocked (matched dangerous pattern: {blocked}).", cwd

    # Handle standalone `cd <path>` so interactive shell state persists
    if stripped == "cd" or stripped.startswith("cd "):
        target_arg = stripped[2:].strip().strip('"').strip("'")
        target_path = Path(target_arg).expanduser() if target_arg else Path.home()
        if not target_path.is_absolute():
            target_path = (cwd / target_path).resolve()
        else:
            target_path = target_path.resolve()
        if target_path.exists() and target_path.is_dir():
            return 0, f"📂 Current directory: {target_path}", target_path
        return 1, f"❌ Directory not found: {target_path}", cwd

    timeout = float(config.security.get("shell_timeout_seconds", 30))
    rc, out, err = await run_cmd(stripped, shell=True, timeout=timeout, cwd=cwd, env=_session_env())
    parts = [p for p in (out, err) if p]
    combined = "\n".join(parts) if parts else "(no output)"
    return rc, combined, cwd


async def get_services_status(service_names: list[str]) -> list[tuple[str, str]]:
    """Return list of (service_name, state) across Linux (systemd) or Windows (sc/PowerShell)."""
    results: list[tuple[str, str]] = []
    for svc in service_names:
        if IS_WINDOWS:
            rc, out, _ = await run_cmd(
                ["powershell", "-NoProfile", "-Command", f"(Get-Service -Name '{svc}' -ErrorAction SilentlyContinue).Status"]
            )
            state = out.strip().lower() if rc == 0 and out.strip() else "unknown"
            results.append((svc, "active" if state == "running" else state))
        elif IS_MACOS:
            rc, _, _ = await run_cmd(["launchctl", "list", svc])
            results.append((svc, "active" if rc == 0 else "inactive"))
        else:
            rc, out, _ = await run_cmd(["systemctl", "is-active", svc])
            state = out.strip() or ("active" if rc == 0 else "inactive")
            results.append((svc, state))
    return results


async def control_service(service_name: str, action: str) -> tuple[bool, str]:
    """Perform start/stop/restart/status on a system service."""
    if action not in ("start", "stop", "restart", "status"):
        return False, "Invalid service action."

    if IS_WINDOWS:
        ps_map = {
            "status": f"Get-Service -Name '{service_name}' | Format-List Name,Status,DisplayName",
            "start": f"Start-Service -Name '{service_name}'",
            "stop": f"Stop-Service -Name '{service_name}'",
            "restart": f"Restart-Service -Name '{service_name}'",
        }
        rc, out, err = await run_cmd(["powershell", "-NoProfile", "-Command", ps_map[action]])
        if action == "status":
            text = out or err or "No output received."
            return rc == 0, f"🔧 <b>Status of {escape_html(service_name)}:</b>\n<pre>{escape_html(text[:3500])}</pre>"
        if rc == 0:
            return True, f"✅ Windows service <code>{escape_html(service_name)}</code> executed <b>{action}</b>."
        return False, f"❌ Failed to {action} service (may require Administrator):\n<pre>{escape_html(err or out)}</pre>"

    if IS_MACOS:
        return False, "Service management via this menu is supported on Linux (systemd) and Windows."

    if action == "status":
        rc, out, err = await run_cmd(["systemctl", "status", service_name, "--no-pager", "-n", "12"])
        text = out or err or "No output received."
        return rc == 0, f"🔧 <b>Status of {escape_html(service_name)}:</b>\n<pre>{escape_html(text[:3500])}</pre>"

    rc, out, err = await run_cmd(["systemctl", action, service_name])
    if rc == 0:
        return True, f"✅ Service <code>{escape_html(service_name)}</code> executed <b>{action}</b>."
    return False, (
        f"❌ Failed to {action} service <code>{escape_html(service_name)}</code>:\n"
        f"<pre>{escape_html(err or out)}</pre>"
    )


def launch_app(command_str: str) -> tuple[bool, str]:
    """Launch an application or URL in a detached background process."""
    try:
        stripped = command_str.strip()
        if not stripped:
            return False, "Command cannot be empty."

        if IS_WINDOWS:
            if stripped.startswith(("http://", "https://")) and hasattr(os, "startfile"):
                os.startfile(stripped)  # type: ignore[attr-defined]
                return True, f"🚀 Opened URL: <code>{escape_html(stripped)}</code>"
            args = shlex.split(stripped, posix=False)
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen(
                args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
            return True, f"🚀 Launched: <code>{escape_html(stripped)}</code>"

        if IS_MACOS and stripped.startswith(("http://", "https://")):
            subprocess.Popen(["open", stripped], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, f"🚀 Opened URL: <code>{escape_html(stripped)}</code>"

        args = shlex.split(stripped)
        subprocess.Popen(
            args,
            env=_session_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True, f"🚀 Launched: <code>{escape_html(stripped)}</code>"
    except FileNotFoundError:
        return False, f"❌ Executable not found: <code>{escape_html(command_str)}</code>"
    except Exception as exc:
        return False, f"❌ Failed to launch: {escape_html(exc)}"
