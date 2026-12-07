"""Network status, public IP, ports, ping, Wi-Fi (nmcli), and Bluetooth (bluetoothctl)."""

from __future__ import annotations

import asyncio
import socket

import httpx
import psutil

from pc_remote.config import AppConfig
from pc_remote.utils import IS_WINDOWS, escape_html, format_bytes, run_cmd, which_any


async def get_public_ip() -> str:
    """Fetch public IP address via HTTPS lookup."""
    urls = ["https://api.ipify.org", "https://ifconfig.me/ip"]
    async with httpx.AsyncClient(timeout=5.0) as client:
        for url in urls:
            try:
                resp = await client.get(url)
                if resp.status_code == 200 and resp.text.strip():
                    return resp.text.strip()
            except Exception:
                continue
    return "Unknown"


async def get_network_overview() -> str:
    """Collect local interfaces, live Rx/Tx speed, total traffic, and public IP."""
    c1 = psutil.net_io_counters()
    await asyncio.sleep(1.0)
    c2 = psutil.net_io_counters()

    rx_speed = max(0, c2.bytes_recv - c1.bytes_recv)
    tx_speed = max(0, c2.bytes_sent - c1.bytes_sent)
    public_ip = await get_public_ip()

    lines = [
        "🌐 <b>Network Status</b>",
        f"🌍 Public IP: <code>{escape_html(public_ip)}</code>",
        f"⬇️ Download Speed: <b>{format_bytes(rx_speed)}/s</b> | Total Rx: {format_bytes(c2.bytes_recv)}",
        f"⬆️ Upload Speed: <b>{format_bytes(tx_speed)}/s</b> | Total Tx: {format_bytes(c2.bytes_sent)}",
        "",
        "🔌 <b>Interfaces:</b>",
    ]

    addrs = psutil.net_if_addrs()
    stats = psutil.net_if_stats()
    for iface, addr_list in addrs.items():
        if iface == "lo":
            continue
        is_up = stats.get(iface).isup if iface in stats else False
        ips = [
            a.address
            for a in addr_list
            if a.family == socket.AF_INET and not a.address.startswith("127.")
        ]
        if not ips and not is_up:
            continue
        state_icon = "🟢" if is_up else "🔴"
        ip_str = ", ".join(ips) if ips else "No IPv4"
        lines.append(f"{state_icon} <b>{escape_html(iface)}</b>: <code>{escape_html(ip_str)}</code>")

    return "\n".join(lines)


async def get_listening_ports(limit: int = 20) -> str:
    """List listening TCP/UDP ports."""
    entries: list[str] = []
    try:
        conns = psutil.net_connections(kind="inet")
        seen: set[tuple[str, int, str]] = set()
        for c in conns:
            if c.status == "LISTEN" and c.laddr:
                key = (c.laddr.ip, c.laddr.port, "TCP")
                if key in seen:
                    continue
                seen.add(key)
                proc_name = "?"
                if c.pid:
                    try:
                        proc_name = psutil.Process(c.pid).name()
                    except Exception:
                        pass
                entries.append(
                    f"• <code>{escape_html(c.laddr.ip)}:{c.laddr.port}</code> — {escape_html(proc_name)} (PID {c.pid or '?'})"
                )
    except psutil.AccessDenied:
        pass

    if not entries and which_any(["ss"]):
        rc, out, _ = await run_cmd(["ss", "-tulnp"])
        if rc == 0 and out:
            lines = out.splitlines()[: limit + 1]
            return "🛰 <b>Listening Ports (ss):</b>\n<pre>" + escape_html("\n".join(lines)) + "</pre>"

    if not entries:
        return "No visible listening ports found."

    return f"🛰 <b>Listening Ports ({len(entries[:limit])}):</b>\n\n" + "\n".join(entries[:limit])


async def ping_hosts(config: AppConfig, custom_host: str | None = None) -> str:
    """Run ping checks against configured hosts or a custom host."""
    hosts = [custom_host.strip()] if custom_host else list(config.system.get("ping_hosts", ["1.1.1.1", "8.8.8.8"]))
    lines = ["📡 <b>Ping Test</b>", ""]
    for host in hosts[:5]:
        cmd = ["ping", "-n", "3", "-w", "2000", host] if IS_WINDOWS else ["ping", "-c", "3", "-W", "2", host]
        rc, out, err = await run_cmd(cmd, timeout=10.0)
        if rc == 0:
            summary = [
                ln
                for ln in out.splitlines()
                if any(tok in ln.lower() for tok in ("rtt", "round-trip", "packet loss", "average", "lost"))
            ]
            info = " | ".join(summary[-2:]) if summary else "Reply received"
            lines.append(f"🟢 <code>{escape_html(host)}</code>: {escape_html(info)}")
        else:
            lines.append(f"🔴 <code>{escape_html(host)}</code>: Failed ({escape_html(err or 'timeout')})")
    return "\n".join(lines)


async def wifi_status() -> str:
    """Get Wi-Fi radio state and current connection."""
    if IS_WINDOWS:
        rc, out, err = await run_cmd(["netsh", "wlan", "show", "interfaces"])
        if rc == 0 and out:
            return f"📶 <b>Wi-Fi Status:</b>\n<pre>{escape_html(out[:3400])}</pre>"
        return f"Wi-Fi info unavailable: {escape_html(err or out)}"

    if not which_any(["nmcli"]):
        return "<code>nmcli</code> is not installed."
    _, radio, _ = await run_cmd(["nmcli", "radio", "wifi"])
    rc, active, _ = await run_cmd(["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL,SECURITY", "dev", "wifi"])
    lines = [f"📶 <b>Wi-Fi Radio:</b> <code>{escape_html(radio or '?')}</code>", ""]
    if rc == 0 and active:
        shown = 0
        for row in active.splitlines():
            parts = row.split(":")
            if len(parts) >= 3:
                is_act, ssid, sig = parts[0], parts[1] or "(hidden)", parts[2]
                prefix = "✅ Connected: " if is_act == "yes" else "• "
                lines.append(f"{prefix}<b>{escape_html(ssid)}</b> (Signal: {escape_html(sig)}%)")
                shown += 1
                if shown >= 12:
                    break
    return "\n".join(lines)


async def wifi_toggle(enable: bool) -> tuple[bool, str]:
    if IS_WINDOWS:
        action = "enable" if enable else "disable"
        rc, out, err = await run_cmd(["netsh", "interface", "set", "interface", "Wi-Fi", action])
        if rc == 0:
            return True, f"📶 Wi-Fi turned {'on' if enable else 'off'}."
        return False, f"Failed to toggle Wi-Fi (may require Administrator): {escape_html(err or out)}"

    if not which_any(["nmcli"]):
        return False, "nmcli is not installed."
    state = "on" if enable else "off"
    rc, _, err = await run_cmd(["nmcli", "radio", "wifi", state])
    if rc == 0:
        return True, f"📶 Wi-Fi turned {'on' if enable else 'off'}."
    return False, f"Failed to toggle Wi-Fi: {escape_html(err)}"


async def bluetooth_status() -> str:
    """Get Bluetooth controller power state and paired devices."""
    if IS_WINDOWS:
        rc, out, err = await run_cmd(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-PnpDevice -Class Bluetooth | Select-Object Status,FriendlyName | Format-Table -AutoSize",
            ]
        )
        if rc == 0 and out:
            return f"🔵 <b>Bluetooth Devices:</b>\n<pre>{escape_html(out[:3400])}</pre>"
        return f"Bluetooth info unavailable: {escape_html(err or out)}"

    if not which_any(["bluetoothctl"]):
        return "<code>bluetoothctl</code> is not installed."
    rc, show_out, err = await run_cmd(["bluetoothctl", "show"])
    if rc != 0:
        return f"Failed to inspect Bluetooth: {escape_html(err or show_out)}"
    powered = "Powered: yes" in show_out
    _, dev_out, _ = await run_cmd(["bluetoothctl", "devices"])
    lines = [f"🔵 <b>Bluetooth:</b> {'🟢 On' if powered else '🔴 Off'}", ""]
    if dev_out:
        lines.append("<b>Paired Devices:</b>")
        for row in dev_out.splitlines()[:12]:
            lines.append(f"• <code>{escape_html(row)}</code>")
    else:
        lines.append("No paired Bluetooth devices found.")
    return "\n".join(lines)


async def bluetooth_toggle(enable: bool) -> tuple[bool, str]:
    if IS_WINDOWS:
        return False, "Toggling Bluetooth radio on Windows via CLI requires WinRT permissions; use Settings."
    if not which_any(["bluetoothctl"]):
        return False, "bluetoothctl is not installed."
    cmd = "on" if enable else "off"
    rc, out, err = await run_cmd(["bluetoothctl", "power", cmd])
    if rc == 0:
        return True, f"🔵 Bluetooth turned {'on' if enable else 'off'}."
    return False, f"Failed to toggle Bluetooth: {escape_html(err or out)}"
