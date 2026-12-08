"""Cross-platform shell execution, OS service manager, and quick app launcher."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from pathlib import Path

from pc_remote.config import AppConfig
from pc_remote.utils import IS_MACOS, IS_WINDOWS, escape_html, get_session_env, run_cmd, which_any


_LINUX_TERMINALS = (
    "gnome-terminal",
    "ptyxis",
    "x-terminal-emulator",
    "kgx",
    "konsole",
    "xfce4-terminal",
    "kitty",
    "alacritty",
    "xterm",
)


def default_shell_type() -> str:
    """Return the default shell dialect for the current OS."""
    if IS_WINDOWS:
        return "cmd"
    return "bash" if which_any(["bash"]) else "sh"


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
    *,
    shell_type: str = "auto",
    prev_cwd: Path | None = None,
) -> tuple[int, str, Path]:
    """
    Execute a shell/CMD/PowerShell command safely with cwd tracking for `cd` commands.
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

    # Handle Windows bare drive switch like `D:` or `D:\`
    if IS_WINDOWS and re.fullmatch(r"[A-Za-z]:[/\\]?", stripped):
        drive_path = Path(stripped if stripped.endswith(("/", "\\")) else f"{stripped}\\").resolve()
        if drive_path.exists() and drive_path.is_dir():
            return 0, f"📂 Current directory: {drive_path}", drive_path
        return 1, f"❌ Drive not found: {drive_path}", cwd

    # Handle standalone `cd` / `cd /d` / `cd -` / `cd ~` so interactive shell state persists
    if stripped.lower() == "cd" or re.match(r"^cd\s+", stripped, flags=re.IGNORECASE):
        target_arg = stripped[2:].strip()
        if IS_WINDOWS and target_arg.lower().startswith("/d "):
            target_arg = target_arg[3:].strip()
        target_arg = target_arg.strip('"').strip("'")

        if target_arg == "-":
            target_path = (prev_cwd or cwd).resolve()
        else:
            target_path = Path(target_arg).expanduser() if target_arg else Path.home()
            if not target_path.is_absolute():
                target_path = (cwd / target_path).resolve()
            else:
                target_path = target_path.resolve()

        if target_path.exists() and target_path.is_dir():
            return 0, f"📂 Current directory: {target_path}", target_path
        return 1, f"❌ Directory not found: {target_path}", cwd

    timeout = float(config.security.get("shell_timeout_seconds", 30))
    chosen = default_shell_type() if shell_type == "auto" else shell_type.lower()
    env = get_session_env()

    if IS_WINDOWS:
        if chosen == "powershell":
            rc, out, err = await run_cmd(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", stripped],
                shell=False,
                timeout=timeout,
                cwd=cwd,
                env=env,
            )
        else:
            rc, out, err = await run_cmd(
                ["cmd", "/d", "/c", stripped],
                shell=False,
                timeout=timeout,
                cwd=cwd,
                env=env,
            )
    else:
        executable = None
        if chosen == "bash":
            executable = which_any(["bash"])
        elif chosen == "sh":
            executable = which_any(["sh"]) or "/bin/sh"
        rc, out, err = await run_cmd(
            stripped,
            shell=True,
            executable=executable,
            timeout=timeout,
            cwd=cwd,
            env=env,
        )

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
            target_path = Path(os.path.expanduser(stripped.strip('"')))
            if target_path.exists() and hasattr(os, "startfile"):
                os.startfile(str(target_path))  # type: ignore[attr-defined]
                return True, f"🚀 Opened: <code>{escape_html(target_path)}</code>"
            args = [os.path.expandvars(os.path.expanduser(a)) for a in shlex.split(stripped, posix=False)]
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            try:
                subprocess.Popen(
                    args,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags,
                )
            except FileNotFoundError:
                subprocess.Popen(
                    ["cmd", "/c", "start", "", *args],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags,
                )
            return True, f"🚀 Launched: <code>{escape_html(stripped)}</code>"

        if IS_MACOS and stripped.startswith(("http://", "https://")):
            subprocess.Popen(["open", stripped], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, f"🚀 Opened URL: <code>{escape_html(stripped)}</code>"

        env = get_session_env()
        if any(op in stripped for op in ("&&", "||", "|", ";", ">")):
            subprocess.Popen(
                stripped,
                shell=True,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True, f"🚀 Launched: <code>{escape_html(stripped)}</code>"

        args = [os.path.expanduser(a) for a in shlex.split(stripped)]
        if args and args[0] == "gnome-terminal" and not which_any(["gnome-terminal"]):
            fallback_term = which_any(_LINUX_TERMINALS[1:])
            if fallback_term:
                args[0] = fallback_term

        if args and not Path(args[0]).is_absolute() and not which_any([args[0]]):
            # Support opening bare URLs or existing files directly
            if stripped.startswith(("http://", "https://")) or Path(os.path.expanduser(stripped)).exists():
                opener = "open" if IS_MACOS else "xdg-open"
                args = [opener, os.path.expanduser(stripped)]

        subprocess.Popen(
            args,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True, f"🚀 Launched: <code>{escape_html(stripped)}</code>"
    except FileNotFoundError:
        return False, f"❌ Executable not found: <code>{escape_html(command_str)}</code>"
    except Exception as exc:
        return False, f"❌ Failed to launch: {escape_html(exc)}"
