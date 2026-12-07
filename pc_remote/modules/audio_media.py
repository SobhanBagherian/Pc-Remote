"""Cross-platform audio volume/mute & media playback controls."""

from __future__ import annotations

import ctypes
import os
import re

from pc_remote.utils import IS_MACOS, IS_WINDOWS, escape_html, run_cmd, which_any


def _session_env() -> dict[str, str]:
    env = os.environ.copy()
    if not IS_WINDOWS and hasattr(os, "getuid"):
        uid = os.getuid()
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
        env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{uid}/bus")
    return env


def _win_send_key(vk_code: int, repeat: int = 1) -> None:
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    for _ in range(repeat):
        user32.keybd_event(vk_code, 0, 0, 0)
        user32.keybd_event(vk_code, 0, 2, 0)


async def get_audio_status() -> str:
    """Return speaker volume, speaker mute state, and mic mute state."""
    if IS_WINDOWS:
        return (
            "🔊 <b>Windows Audio Controls</b>\n"
            "Use the buttons below (➕/➖/Mute) or media keys to adjust volume."
        )
    if IS_MACOS:
        rc, out, err = await run_cmd(["osascript", "-e", "output volume of (get volume settings)"])
        _, muted, _ = await run_cmd(["osascript", "-e", "output muted of (get volume settings)"])
        if rc == 0:
            return f"🔊 Volume: <b>{escape_html(out)}%</b> ({'🔇 Muted' if muted == 'true' else '🔉 Active'})"
        return f"Failed to read audio status: {escape_html(err or out)}"

    env = _session_env()
    if which_any(["wpctl"]):
        rc, out, err = await run_cmd(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], env=env)
        _, mic_out, _ = await run_cmd(["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"], env=env)
        if rc == 0:
            vol_match = re.search(r"Volume:\s*([0-9.]+)", out)
            pct = int(round(float(vol_match.group(1)) * 100)) if vol_match else 0
            muted = "[MUTED]" in out
            mic_muted = "[MUTED]" in mic_out
            return (
                f"🔊 <b>Audio Status</b>\n"
                f"• Speaker Volume: <b>{pct}%</b> ({'🔇 Muted' if muted else '🔉 Active'})\n"
                f"• Microphone: <b>{'🔇 Muted' if mic_muted else '🎙 Active'}</b>"
            )
        return f"Failed to read audio status: {escape_html(err or out)}"

    if which_any(["pactl"]):
        rc, out, err = await run_cmd(["pactl", "get-sink-volume", "@DEFAULT_SINK@"], env=env)
        _, mute_out, _ = await run_cmd(["pactl", "get-sink-mute", "@DEFAULT_SINK@"], env=env)
        if rc == 0:
            pct_match = re.search(r"(\d+)%", out)
            pct = pct_match.group(1) if pct_match else "?"
            muted = "yes" in mute_out.lower()
            return f"🔊 Volume: <b>{pct}%</b> ({'🔇 Muted' if muted else '🔉 Active'})"
        return f"Failed to read audio status: {escape_html(err or out)}"

    return "No supported audio control tool (wpctl or pactl) was found."


async def set_volume(percent: int) -> tuple[bool, str]:
    """Set master output volume between 0 and 150 percent."""
    clamped = max(0, min(150, percent))
    if IS_WINDOWS:
        # Windows steps are 2% each via VK_VOLUME_DOWN/UP; reset to 0 then step up
        target_100 = min(100, clamped)
        _win_send_key(0xAE, repeat=50)
        _win_send_key(0xAF, repeat=target_100 // 2)
        return True, f"🔊 Windows volume set to approximately <b>{target_100}%</b>."
    if IS_MACOS:
        target_100 = min(100, clamped)
        rc, _, err = await run_cmd(["osascript", "-e", f"set volume output volume {target_100}"])
        return (True, f"🔊 Volume set to <b>{target_100}%</b>.") if rc == 0 else (False, escape_html(err))

    env = _session_env()
    if which_any(["wpctl"]):
        rc, _, err = await run_cmd(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{clamped}%"], env=env)
        if rc == 0:
            return True, f"🔊 Volume set to <b>{clamped}%</b>."
        return False, f"Error: {escape_html(err)}"
    if which_any(["pactl"]):
        rc, _, err = await run_cmd(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{clamped}%"], env=env)
        if rc == 0:
            return True, f"🔊 Volume set to <b>{clamped}%</b>."
        return False, f"Error: {escape_html(err)}"
    return False, "No audio control tool found."


async def adjust_volume(delta: int) -> tuple[bool, str]:
    """Increase or decrease master output volume by delta percent."""
    if IS_WINDOWS:
        vk = 0xAF if delta >= 0 else 0xAE
        steps = max(1, abs(delta) // 2)
        _win_send_key(vk, repeat=steps)
        return True, f"🔊 Volume {'increased' if delta >= 0 else 'decreased'}."
    if IS_MACOS:
        op = "+" if delta >= 0 else "-"
        rc, _, err = await run_cmd(
            ["osascript", "-e", f"set volume output volume ((output volume of (get volume settings)) {op} {abs(delta)})"]
        )
        return (True, await get_audio_status()) if rc == 0 else (False, escape_html(err))

    env = _session_env()
    if which_any(["wpctl"]):
        sign = "+" if delta >= 0 else "-"
        arg = f"{abs(delta)}%{sign}"
        rc, _, err = await run_cmd(["wpctl", "set-volume", "-l", "1.5", "@DEFAULT_AUDIO_SINK@", arg], env=env)
        if rc == 0:
            return True, await get_audio_status()
        return False, f"Error: {escape_html(err)}"
    if which_any(["pactl"]):
        sign = "+" if delta >= 0 else "-"
        arg = f"{sign}{abs(delta)}%"
        rc, _, err = await run_cmd(["pactl", "set-sink-volume", "@DEFAULT_SINK@", arg], env=env)
        if rc == 0:
            return True, await get_audio_status()
        return False, f"Error: {escape_html(err)}"
    return False, "No audio control tool found."


async def toggle_mute() -> tuple[bool, str]:
    """Toggle speaker mute state."""
    if IS_WINDOWS:
        _win_send_key(0xAD)
        return True, "🔇 Toggled Windows speaker mute."
    if IS_MACOS:
        rc, _, err = await run_cmd(
            ["osascript", "-e", "set volume output muted (not (output muted of (get volume settings)))"]
        )
        return (True, await get_audio_status()) if rc == 0 else (False, escape_html(err))

    env = _session_env()
    if which_any(["wpctl"]):
        rc, _, err = await run_cmd(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"], env=env)
        if rc == 0:
            return True, await get_audio_status()
        return False, f"Error: {escape_html(err)}"
    if which_any(["pactl"]):
        rc, _, err = await run_cmd(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"], env=env)
        if rc == 0:
            return True, await get_audio_status()
        return False, f"Error: {escape_html(err)}"
    return False, "No audio control tool found."


async def toggle_mic_mute() -> tuple[bool, str]:
    """Toggle microphone mute state."""
    if IS_WINDOWS or IS_MACOS:
        return False, "Microphone mute toggle via CLI is currently supported on Linux (PipeWire/PulseAudio)."

    env = _session_env()
    if which_any(["wpctl"]):
        rc, _, err = await run_cmd(["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "toggle"], env=env)
        if rc == 0:
            return True, await get_audio_status()
        return False, f"Error: {escape_html(err)}"
    if which_any(["pactl"]):
        rc, _, err = await run_cmd(["pactl", "set-source-mute", "@DEFAULT_SOURCE@", "toggle"], env=env)
        if rc == 0:
            return True, await get_audio_status()
        return False, f"Error: {escape_html(err)}"
    return False, "No microphone control tool found."


async def _find_mpris_players() -> list[str]:
    """List active MPRIS2 D-Bus media player bus names."""
    env = _session_env()
    if not which_any(["gdbus"]):
        return []
    rc, out, _ = await run_cmd(
        [
            "gdbus",
            "call",
            "--session",
            "--dest",
            "org.freedesktop.DBus",
            "--object-path",
            "/org/freedesktop/DBus",
            "--method",
            "org.freedesktop.DBus.ListNames",
        ],
        env=env,
    )
    if rc != 0:
        return []
    return re.findall(r"org\.mpris\.MediaPlayer2\.[A-Za-z0-9_.-]+", out)


async def media_control(action: str) -> tuple[bool, str]:
    """Control media playback: PlayPause, Next, Previous, Stop."""
    valid = {"PlayPause", "Next", "Previous", "Stop"}
    if action not in valid:
        return False, "Invalid media action."

    if IS_WINDOWS:
        vk_map = {"PlayPause": 0xB3, "Next": 0xB0, "Previous": 0xB1, "Stop": 0xB2}
        _win_send_key(vk_map[action])
        return True, f"🎵 Media key <b>{action}</b> sent."

    if IS_MACOS:
        return False, "Media playback keys require an app-specific AppleScript on macOS."

    env = _session_env()
    if which_any(["playerctl"]):
        cmd_map = {"PlayPause": "play-pause", "Next": "next", "Previous": "previous", "Stop": "stop"}
        rc, _, err = await run_cmd(["playerctl", cmd_map[action]], env=env)
        if rc == 0:
            return True, f"🎵 Media command <b>{action}</b> executed."
        return False, f"No active media player found: {escape_html(err)}"

    players = await _find_mpris_players()
    if not players:
        return False, "No active MPRIS media player found."

    rc, _, err = await run_cmd(
        [
            "gdbus",
            "call",
            "--session",
            "--dest",
            players[0],
            "--object-path",
            "/org/mpris/MediaPlayer2",
            "--method",
            f"org.mpris.MediaPlayer2.Player.{action}",
        ],
        env=env,
    )
    if rc == 0:
        player_name = players[0].split("org.mpris.MediaPlayer2.")[-1]
        return True, f"🎵 Sent <b>{action}</b> to <code>{escape_html(player_name)}</code>."
    return False, f"Media control error: {escape_html(err)}"


async def get_now_playing() -> str:
    """Fetch currently playing media info via playerctl or MPRIS D-Bus."""
    if IS_WINDOWS or IS_MACOS:
        return "🎶 Now Playing metadata inspection is currently supported on Linux (MPRIS2/playerctl)."

    env = _session_env()
    if which_any(["playerctl"]):
        rc, out, _ = await run_cmd(
            ["playerctl", "metadata", "--format", "{{status}} | {{artist}} - {{title}} ({{playerName}})"],
            env=env,
        )
        if rc == 0 and out:
            return f"🎶 <b>Now Playing:</b>\n<code>{escape_html(out)}</code>"

    players = await _find_mpris_players()
    if not players:
        return "🎶 No active media player found."

    player = players[0]
    rc, status_out, _ = await run_cmd(
        [
            "gdbus",
            "call",
            "--session",
            "--dest",
            player,
            "--object-path",
            "/org/mpris/MediaPlayer2",
            "--method",
            "org.freedesktop.DBus.Properties.Get",
            "org.mpris.MediaPlayer2.Player",
            "PlaybackStatus",
        ],
        env=env,
    )
    _, meta_out, _ = await run_cmd(
        [
            "gdbus",
            "call",
            "--session",
            "--dest",
            player,
            "--object-path",
            "/org/mpris/MediaPlayer2",
            "--method",
            "org.freedesktop.DBus.Properties.Get",
            "org.mpris.MediaPlayer2.Player",
            "Metadata",
        ],
        env=env,
    )
    title_m = re.search(r"'xesam:title':\s*<'([^']+)'>", meta_out)
    artist_m = re.search(r"'xesam:artist':\s*<\[?'([^']+)'\]?>", meta_out)
    status_m = re.search(r"<'([^']+)'>", status_out)

    player_short = player.split("org.mpris.MediaPlayer2.")[-1]
    title = title_m.group(1) if title_m else "Unknown"
    artist = artist_m.group(1) if artist_m else "Unknown"
    status = status_m.group(1) if status_m else "?"

    return (
        f"🎶 <b>Now Playing ({escape_html(player_short)})</b>\n"
        f"• Status: <b>{escape_html(status)}</b>\n"
        f"• Title: <b>{escape_html(title)}</b>\n"
        f"• Artist: {escape_html(artist)}"
    )
