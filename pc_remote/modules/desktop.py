"""Cross-platform desktop interaction: notifications, alerts, screenshot, clipboard, webcam, TTS."""

from __future__ import annotations

import asyncio
import glob
import os
import tempfile
from pathlib import Path

from pc_remote.utils import IS_MACOS, IS_WINDOWS, escape_html, run_cmd, which_any


def _session_env() -> dict[str, str]:
    env = os.environ.copy()
    if not IS_WINDOWS and not IS_MACOS and hasattr(os, "getuid"):
        uid = os.getuid()
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
        env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{uid}/bus")
        env.setdefault("DISPLAY", ":0")
        env.setdefault("WAYLAND_DISPLAY", "wayland-0")
    return env


def _ps_escape(text: str) -> str:
    return text.replace("'", "''").replace("\n", " ").replace("\r", "")


async def send_desktop_notification(title: str, body: str, urgency: str = "normal") -> tuple[bool, str]:
    """Display a desktop notification on the user's screen (Linux, Windows, macOS)."""
    if IS_WINDOWS:
        t_esc = _ps_escape(title)
        b_esc = _ps_escape(body)
        # Try native Windows 10/11 Toast notification, fallback to BaloonTip via System.Windows.Forms
        ps_script = (
            "try { "
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; "
            "$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
            "$texts = $template.GetElementsByTagName('text'); "
            f"$texts.Item(0).AppendChild($template.CreateTextNode('{t_esc}')) | Out-Null; "
            f"$texts.Item(1).AppendChild($template.CreateTextNode('{b_esc}')) | Out-Null; "
            "$toast = [Windows.UI.Notifications.ToastNotification]::new($template); "
            "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('PC-Remote').Show($toast); "
            "} catch { "
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$n = New-Object System.Windows.Forms.NotifyIcon; "
            "$n.Icon = [System.Drawing.SystemIcons]::Warning; "
            "$n.Visible = $true; "
            f"$n.ShowBalloonTip(8000, '{t_esc}', '{b_esc}', [System.Windows.Forms.ToolTipIcon]::Warning); "
            "Start-Sleep -Seconds 2; $n.Dispose() "
            "}"
        )
        rc, _, err = await run_cmd(["powershell", "-NoProfile", "-Command", ps_script], timeout=10.0)
        if rc == 0:
            return True, "🔔 Desktop notification sent."
        return False, f"Failed to send Windows notification: {escape_html(err)}"

    if IS_MACOS:
        t_esc = title.replace('"', '\\"')
        b_esc = body.replace('"', '\\"')
        rc, _, err = await run_cmd(
            ["osascript", "-e", f'display notification "{b_esc}" with title "{t_esc}"'],
            timeout=5.0,
        )
        return (True, "🔔 Desktop notification sent.") if rc == 0 else (False, escape_html(err))

    env = _session_env()
    if which_any(["notify-send"]):
        cmd = ["notify-send", "-u", urgency, "-a", "PC-Remote"]
        if urgency == "critical":
            cmd.extend(["-i", "network-error"])
        cmd.extend([title, body])
        rc, _, err = await run_cmd(cmd, env=env, timeout=5.0)
        if rc == 0:
            return True, "🔔 Desktop notification sent."
        return False, f"Failed to send notification: {escape_html(err)}"
    return False, "<code>notify-send</code> is not installed."


async def show_top_screen_banner(title: str, body: str) -> bool:
    """
    Display a prominent top-of-screen alert banner when Telegram is unreachable.
    - On Ubuntu/GNOME: uses `notify-send -u critical` (appears at top-center of screen)
      and falls back to zenity if notify-send is unavailable.
    - On Windows/macOS: uses native desktop notification / toast.
    """
    ok, _ = await send_desktop_notification(title, body, urgency="critical")
    if ok:
        return True

    if not IS_WINDOWS and not IS_MACOS and which_any(["zenity"]):
        env = _session_env()
        rc, _, _ = await run_cmd(
            ["zenity", "--warning", "--no-wrap", f"--title={title}", f"--text={body}", "--timeout=10"],
            env=env,
            timeout=12.0,
        )
        return rc == 0
    return False


async def get_clipboard() -> tuple[bool, str]:
    """Read text from the system clipboard (Linux, Windows, macOS)."""
    if IS_WINDOWS:
        rc, out, err = await run_cmd(["powershell", "-NoProfile", "-Command", "Get-Clipboard"])
        if rc == 0:
            return True, out or "(Clipboard is empty)"
        return False, f"Clipboard read failed: {escape_html(err)}"

    if IS_MACOS:
        rc, out, err = await run_cmd(["pbpaste"])
        return (True, out or "(Clipboard is empty)") if rc == 0 else (False, escape_html(err))

    env = _session_env()
    if which_any(["wl-paste"]):
        rc, out, _ = await run_cmd(["wl-paste", "--no-newline"], env=env)
        if rc == 0:
            return True, out or "(Clipboard is empty)"
    if which_any(["xclip"]):
        rc, out, _ = await run_cmd(["xclip", "-o", "-selection", "clipboard"], env=env)
        if rc == 0:
            return True, out or "(Clipboard is empty)"
    if which_any(["xsel"]):
        rc, out, _ = await run_cmd(["xsel", "--clipboard", "--output"], env=env)
        if rc == 0:
            return True, out or "(Clipboard is empty)"

    return False, (
        "No clipboard utility (<code>wl-clipboard</code> for Wayland or <code>xclip</code>) is installed.\n"
        "Install on Ubuntu: <code>sudo apt install wl-clipboard</code>"
    )


async def set_clipboard(text: str) -> tuple[bool, str]:
    """Copy text into the system clipboard (Linux, Windows, macOS)."""
    if IS_WINDOWS:
        proc = await asyncio.create_subprocess_exec(
            "clip",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr_b = await asyncio.wait_for(proc.communicate(input=text.encode("utf-16le")), timeout=5.0)
        if proc.returncode == 0:
            return True, "📋 Text copied to system clipboard."
        return False, f"Clipboard copy failed: {escape_html(stderr_b.decode('utf-8', errors='replace'))}"

    if IS_MACOS:
        proc = await asyncio.create_subprocess_exec("pbcopy", stdin=asyncio.subprocess.PIPE)
        await asyncio.wait_for(proc.communicate(input=text.encode("utf-8")), timeout=5.0)
        return (True, "📋 Text copied to system clipboard.") if proc.returncode == 0 else (False, "pbcopy failed")

    env = _session_env()
    tool: list[str] | None = None
    if which_any(["wl-copy"]):
        tool = ["wl-copy"]
    elif which_any(["xclip"]):
        tool = ["xclip", "-selection", "clipboard"]
    elif which_any(["xsel"]):
        tool = ["xsel", "--clipboard", "--input"]

    if not tool:
        return False, (
            "No clipboard utility is installed. Install on Wayland:\n"
            "<code>sudo apt install wl-clipboard</code>"
        )

    proc = await asyncio.create_subprocess_exec(
        *tool,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    _, stderr_b = await asyncio.wait_for(proc.communicate(input=text.encode("utf-8")), timeout=5.0)
    if proc.returncode == 0:
        return True, "📋 Text copied to system clipboard."
    return False, f"Clipboard copy failed: {escape_html(stderr_b.decode('utf-8', errors='replace'))}"


async def take_screenshot() -> tuple[Path | None, str | None]:
    """
    Capture desktop screenshot across Linux (Wayland/X11), Windows, and macOS.
    Returns (temp_image_path, error_message).
    """
    tmp_file = Path(tempfile.gettempdir()) / f"pc_remote_shot_{os.getpid()}.png"
    if tmp_file.exists():
        tmp_file.unlink()

    if IS_WINDOWS:
        out_esc = _ps_escape(str(tmp_file))
        ps_script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "Add-Type -AssemblyName System.Drawing; "
            "$b = [System.Windows.Forms.SystemInformation]::VirtualScreen; "
            "$bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height; "
            "$g = [System.Drawing.Graphics]::FromImage($bmp); "
            "$g.CopyFromScreen($b.Left, $b.Top, 0, 0, $bmp.Size); "
            f"$bmp.Save('{out_esc}', [System.Drawing.Imaging.ImageFormat]::Png); "
            "$g.Dispose(); $bmp.Dispose()"
        )
        rc, _, err = await run_cmd(["powershell", "-NoProfile", "-Command", ps_script], timeout=10.0)
        if rc == 0 and tmp_file.exists() and tmp_file.stat().st_size > 0:
            return tmp_file, None
        return None, f"Windows screenshot failed: {escape_html(err)}"

    if IS_MACOS:
        rc, _, err = await run_cmd(["screencapture", "-x", str(tmp_file)], timeout=10.0)
        if rc == 0 and tmp_file.exists() and tmp_file.stat().st_size > 0:
            return tmp_file, None
        return None, f"macOS screenshot failed: {escape_html(err)}"

    env = _session_env()
    candidates: list[list[str]] = []
    if which_any(["gnome-screenshot"]):
        candidates.append(["gnome-screenshot", "-f", str(tmp_file)])
    if which_any(["grim"]):
        candidates.append(["grim", str(tmp_file)])
    if which_any(["spectacle"]):
        candidates.append(["spectacle", "-b", "-n", "-o", str(tmp_file)])
    if which_any(["scrot"]):
        candidates.append(["scrot", str(tmp_file)])
    if which_any(["import"]):
        candidates.append(["import", "-window", "root", str(tmp_file)])

    for cmd in candidates:
        rc, _, _ = await run_cmd(cmd, env=env, timeout=10.0)
        if rc == 0 and tmp_file.exists() and tmp_file.stat().st_size > 0:
            return tmp_file, None

    if which_any(["gdbus"]):
        rc, _, _ = await run_cmd(
            [
                "gdbus",
                "call",
                "--session",
                "--dest",
                "org.gnome.Shell.Screenshot",
                "--object-path",
                "/org/gnome/Shell/Screenshot",
                "--method",
                "org.gnome.Shell.Screenshot.Screenshot",
                "true",
                "false",
                str(tmp_file),
            ],
            env=env,
            timeout=8.0,
        )
        if rc == 0 and tmp_file.exists() and tmp_file.stat().st_size > 0:
            return tmp_file, None

    return None, (
        "Automatic screenshot capture is unavailable in this Wayland/GNOME session.\n"
        "• GNOME Wayland restricts silent D-Bus screenshots by default.\n"
        "• Install <code>gnome-screenshot</code> or <code>grim</code> (on wlroots), or enable GNOME Shell screenshot permissions."
    )


async def capture_webcam() -> tuple[Path | None, str | None]:
    """Snap a single webcam photo via ffmpeg if a camera is available."""
    if not which_any(["ffmpeg"]):
        return None, "<code>ffmpeg</code> is required for webcam capture but is not installed."

    tmp_file = Path(tempfile.gettempdir()) / f"pc_remote_cam_{os.getpid()}.jpg"
    if tmp_file.exists():
        tmp_file.unlink()

    if IS_WINDOWS:
        rc, out, _ = await run_cmd(["ffmpeg", "-list_devices", "true", "-f", "dshow", "-i", "dummy"], timeout=5.0)
        # Fallback to video="Integrated Camera" or first dshow video device
        import re as _re
        m = _re.search(r'"([^"]+)"\s*\(video\)', out)
        if not m:
            return None, "📷 No DirectShow webcam device found on Windows."
        cmd = ["ffmpeg", "-y", "-f", "dshow", "-i", f"video={m.group(1)}", "-frames:v", "1", str(tmp_file)]
    else:
        devices = sorted(glob.glob("/dev/video*"))
        if not devices:
            return None, "📷 No webcam device (/dev/video*) is connected."
        cmd = ["ffmpeg", "-y", "-f", "video4linux2", "-i", devices[0], "-frames:v", "1", str(tmp_file)]

    rc, _, err = await run_cmd(cmd, timeout=10.0)
    if rc == 0 and tmp_file.exists() and tmp_file.stat().st_size > 0:
        return tmp_file, None
    return None, f"Webcam capture failed: {escape_html(err)}"


async def speak_text(text: str) -> tuple[bool, str]:
    """Speak text aloud on PC speakers across Linux, Windows, and macOS."""
    if IS_WINDOWS:
        t_esc = _ps_escape(text)
        ps_script = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            f"$s.Speak('{t_esc}')"
        )
        rc, _, err = await run_cmd(["powershell", "-NoProfile", "-Command", ps_script], timeout=15.0)
        return (True, "🗣 Text spoken on system speakers.") if rc == 0 else (False, escape_html(err))

    if IS_MACOS:
        rc, _, err = await run_cmd(["say", text], timeout=15.0)
        return (True, "🗣 Text spoken on system speakers.") if rc == 0 else (False, escape_html(err))

    env = _session_env()
    for engine in ("spd-say", "espeak-ng", "espeak"):
        if which_any([engine]):
            rc, _, err = await run_cmd([engine, text], env=env, timeout=15.0)
            if rc == 0:
                return True, "🗣 Text spoken on system speakers."
            return False, f"TTS error: {escape_html(err)}"
    return False, "No TTS engine (<code>spd-say</code> or <code>espeak-ng</code>) is installed."
