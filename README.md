<div align="center">

  <h1>🎛 PC-Remote</h1>
  <p><strong>Cross-Platform Telegram Remote Control &amp; System Monitor for Linux, Windows &amp; macOS</strong></p>

  <p align="center">
    <a href="https://github.com/SobhanBagherian/Pc-Remote"><img src="https://img.shields.io/badge/SobhanBagherian-Pc--Remote-00bcd4?style=flat-square&logo=github" height="20" alt="SobhanBagherian/Pc-Remote"/></a>
    <a href="https://github.com/SobhanBagherian/Pc-Remote/releases/tag/v1.1.0"><img src="https://img.shields.io/badge/Version-v1.1.0-00bcd4?style=flat-square" height="20" alt="Version v1.1.0"/></a>
    <a href="https://github.com/SobhanBagherian/Pc-Remote/stargazers"><img src="https://badgen.net/github/stars/SobhanBagherian/Pc-Remote?icon=github&color=00bcd4" height="20" alt="Stars"/></a>
    <a href="https://github.com/SobhanBagherian/Pc-Remote/network/members"><img src="https://badgen.net/github/forks/SobhanBagherian/Pc-Remote?icon=github&color=00bcd4" height="20" alt="Forks"/></a>
    <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.10%2B-3776ab?style=flat-square&logo=python&logoColor=white" height="20" alt="Python 3.10+"/></a>
    <a href="#gear-installation-from-scratch"><img src="https://img.shields.io/badge/Platform-Linux%20%7C%20Windows%20%7C%20macOS-4caf50?style=flat-square" height="20" alt="Platform Linux | Windows | macOS"/></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue?style=flat-square" height="20" alt="License MIT"/></a>
  </p>

  <p align="center">
    <a href="https://github.com/SobhanBagherian"><img src="https://img.shields.io/badge/GitHub-SobhanBagherian-181717?style=flat-square&logo=github" height="20" alt="GitHub"/></a>
    <a href="mailto:sobhanbagherian01@gmail.com"><img src="https://img.shields.io/badge/Email-sobhanbagherian01%40gmail.com-ea4335?style=flat-square&logo=gmail&logoColor=white" height="20" alt="Email"/></a>
  </p>

</div>

## 📖 Quick Overview

A modular, resilient, and security-first **Telegram PC Remote Controller** built with Python, `python-telegram-bot`, and `psutil`. Monitor hardware telemetry, manage processes and services, transfer files two-way, run shell commands, control audio/media/Wi-Fi/Bluetooth/power, and receive automatic boot/shutdown and resource alerts — all backed by a single `config.json` and built-in **HTTP/SOCKS5 proxy + top-of-screen offline alert banner** for restricted networks.

<div>&nbsp;</div>

<h2>🛠 Functionality Status and Reliability</h2>

<table>
  <thead>
    <tr>
      <th>Feature</th>
      <th>Status</th>
      <th>Reliability</th>
      <th>Notes</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td><strong>System &amp; Hardware Monitor</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Live CPU (overall &amp; per-core), RAM, Swap, Disks, Uptime, Load Avg, Temperature sensors, Fan RPM, and Battery status.</td>
    </tr>
    <tr>
      <td><strong>Process Manager</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Top processes sorted by CPU or RAM, live process search (<code>/ps</code>), and confirmed termination (<code>/kill PID</code>).</td>
    </tr>
    <tr>
      <td><strong>Resource Alert Watcher</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Background job emitting cooldown-rate-limited Telegram alerts for CPU, RAM, Disk, and low Battery thresholds.</td>
    </tr>
    <tr>
      <td><strong>Power, Session &amp; Timers</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Shutdown, Reboot, Suspend, Hibernate, Lock/Unlock screen, Power Profiles, and cancellable shutdown/reboot timers.</td>
    </tr>
    <tr>
      <td><strong>Audio &amp; Media Controls</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Volume +/-10% &amp; custom %, Speaker/Mic mute (<code>wpctl</code>/<code>pactl</code>/WinAPI/<code>osascript</code>), MPRIS2/<code>playerctl</code> Now Playing &amp; playback keys.</td>
    </tr>
    <tr>
      <td><strong>Network, Wi-Fi &amp; Bluetooth</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Public IP, LAN interfaces, live Rx/Tx speeds, listening ports, ping tests, and Wi-Fi/Bluetooth status &amp; toggles.</td>
    </tr>
    <tr>
      <td><strong>Interactive File Manager</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Paginated inline directory browser, file download, auto-zipped folder download, direct Telegram upload, file search, and guarded delete.</td>
    </tr>
    <tr>
      <td><strong>Terminal, Services &amp; Launcher</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Interactive shell mode with persistent <code>cd</code> CWD, blocked-pattern guard, <code>systemd</code>/Windows service controls, and Quick Apps launcher.</td>
    </tr>
    <tr>
      <td><strong>Desktop Tools</strong></td>
      <td>Stable</td>
      <td>Medium-High</td>
      <td>Desktop notifications, clipboard read/write, screenshot capture, webcam snapshot (<code>ffmpeg</code>), and Text-to-Speech.</td>
    </tr>
    <tr>
      <td><strong>Resilient Startup &amp; Offline Banner</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Starts on boot, retries silently when Telegram is filtered/offline, reloads <code>proxy_url</code> live, and pops a top-of-screen alert banner.</td>
    </tr>
    <tr>
      <td><strong>First-Run Setup Wizard</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Interactive first-launch CLI prompts for Bot Token, User ID(s), Proxy, PIN, paths, and thresholds; saves to <code>config.json</code>.</td>
    </tr>
    <tr>
      <td><strong>Security &amp; Portable Config</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Strict <code>allowed_user_ids</code> whitelist, optional expiring PIN lock, two-step confirmation tokens, and Git-ignored <code>config.json</code>.</td>
    </tr>
  </tbody>
</table>

> [!NOTE]
> - **Filtered Networks / Iran**: If Telegram is blocked or your VPN is not active at boot, PC-Remote stays alive, shows a critical top-of-screen alert banner (`notify-send -u critical` on Ubuntu GNOME, Toast on Windows, Notification Center on macOS), and keeps retrying automatically. You can also set `telegram.proxy_url` (e.g. `socks5://127.0.0.1:10808` or `http://127.0.0.1:10809`) in `config.json` — it hot-reloads on the next retry cycle!
> - **Ubuntu GNOME Wayland**: Silent screenshots via GNOME Shell D-Bus are restricted by default on Wayland; install `gnome-screenshot` (or `grim` on wlroots) and `wl-clipboard` for clipboard tools.
> - **Webcam Capture**: Requires a connected camera (`/dev/video*` on Linux, DirectShow on Windows) and `ffmpeg`.

<div>&nbsp;</div>

<!-- About the Project -->
## :star2: About the Project
**PC-Remote** (`v1.1.0`) eliminates the need to maintain separate Linux and Windows remote bots or expose SSH/RDP ports to the internet. On first launch, an interactive **First-Run Setup Wizard** asks for your Telegram Bot Token, numeric User ID, and optional variables, writing everything cleanly to `config.json` (excluded from Git via `.gitignore`), while `config.example.json` serves as a safe GitHub template.

<!-- Features -->
### 🎯 Complete Feature List

- **Interactive First-Run Setup Wizard**
  - Automatically launches on first run (or via `python main.py --setup`) when `config.json` is missing or unconfigured.
  - Prompts for Telegram Bot Token, authorized User ID(s), Admin Chat ID, optional Proxy URL, Device Name, PIN code, shell/power/delete permissions, upload path, startup/shutdown alerts, and CPU/RAM thresholds, saving `config.json` with `0600` permissions.

- **Boot Autostart &amp; Graceful Shutdown Lifecycle**
  - **Linux (`systemd`)**: Installs as a user service (`pc-remote.service`) with optional `loginctl enable-linger` so it launches immediately on system boot (even before GUI login) and shuts down cleanly on `SIGTERM`.
  - **Windows (Task Scheduler)**: Registers a hidden `PC-Remote` logon task via `install_windows.bat` / PowerShell.
  - Sends automatic **🟢 System Online** startup and **🔴 PC-Remote Stopped** shutdown notifications to `admin_chat_id` on Telegram.
- **Connection Preflight &amp; Top-of-Screen Offline Alert**
  - Verifies Telegram API reachability through `proxy_url` (`http://`, `https://`, `socks5://`) before polling.
  - Displays a prominent top-of-screen alert banner with configurable cooldown (`error_alert_cooldown_minutes`) if Telegram cannot be reached, waits cleanly until VPN/proxy connects, and notifies again once restored.
- **System &amp; Hardware Telemetry**
  - CPU usage (overall &amp; per-core bars), frequency, load average, RAM &amp; Swap usage, mounted disk partitions, boot timestamp, and uptime.
  - Hardware temperature sensors, fan RPMs, and battery charge/plugged state.
  - Top 15 processes sorted by CPU or RAM, process search (`/ps`), and PID termination (`/kill`) with confirmation.
  - Automatic background resource alerts for high CPU, high RAM, full disk, and low battery.
- **Power, Session &amp; Scheduled Timers**
  - Shutdown, Reboot, Suspend/Sleep, Hibernate, Lock Screen, and Unlock Screen (Linux `loginctl`).
  - Scheduled shutdown/reboot timer (`/timer 30`) with a 1-minute warning notification and `/cancel_timer`.
  - Power profile switching (`performance`, `balanced`, `power-saver`).
- **Audio &amp; Media Playback**
  - Speaker volume status, exact percentage (`/vol 70`), +/-10% stepping, speaker mute (`/mute`), and microphone mute.
  - Media playback controls (`PlayPause`, `Next`, `Previous`, `Stop`) and Now Playing track metadata (`playerctl` / MPRIS2 D-Bus / Windows media keys).
- **Network, Ports, Wi-Fi &amp; Bluetooth**
  - Public IP lookup, active network interfaces with IPv4 addresses, live 1-second Rx/Tx speeds, and total bandwidth counters.
  - Listening TCP/UDP ports (`/net` menu / `ss`), configurable ping tests (`/ping`), Wi-Fi status/toggle, and Bluetooth device list/toggle.
- **File Manager &amp; Two-Way Transfer**
  - Inline-keyboard directory browser (`/ls`) with pagination, `Up`/`Home` navigation, and `allowed_paths` sandboxing.
  - Download any file or auto-zipped folder up to Telegram's bot limit (`/get`), or send any document/photo/video/audio in chat to upload directly to the PC.
  - Filename search (`/find`) and optional confirmed deletion (`allow_file_delete`).
- **Terminal, System Services &amp; Quick Apps**
  - One-shot `/sh <cmd>` and persistent interactive shell mode (tracks `cd` directory changes) with timeout and dangerous command filtering (`blocked_shell_patterns`).
  - Start, stop, restart, and inspect `systemd` or Windows services listed in `managed_services`.
  - Launch GUI apps or URLs (`/open`) or customizable `quick_apps` buttons from `config.json`.
- **Desktop Interaction**
  - Desktop notifications (`/notify`), clipboard read/write (`/clip`, `/setclip`), desktop screenshots (`/shot`), webcam snapshots (`/cam`), and Text-to-Speech (`/say`).
- **Multi-Layer Security**
  - Strict `allowed_user_ids` enforcement with unauthorized access alerts sent to `admin_chat_id`.
  - Optional expiring PIN lock (`/pin`, `/lockbot`) and two-step inline confirmation buttons for destructive actions.
  - Live configuration reload (`/reload`) and recent log viewer (`/logs`) directly inside Telegram.

<div>&nbsp;</div>

<!-- Installation -->
## :gear: Installation (From Scratch)

### 1. Clone the Repository

```bash
git clone https://github.com/SobhanBagherian/Pc-Remote.git
cd Pc-Remote
```

*(You can either let the **First-Run Setup Wizard** create `config.json` automatically during `./install.sh` / `python main.py`, or copy `cp config.example.json config.json` manually beforehand.)*

### 2A. Linux / Ubuntu Setup (Autostart on Boot)

Optional desktop utilities on Ubuntu:

```bash
sudo apt update
sudo apt install -y python3 python3-venv wl-clipboard gnome-screenshot playerctl espeak-ng
```

Run the installer:

```bash
chmod +x install.sh uninstall.sh
./install.sh
sudo loginctl enable-linger $USER
```

Manage the `systemd` service:

```bash
systemctl --user status pc-remote.service    # Check service status
systemctl --user restart pc-remote.service   # Restart after edits
journalctl --user -u pc-remote.service -f    # Follow live logs
./uninstall.sh                               # Remove autostart service
```

### 2B. Windows Setup (Autostart via Task Scheduler)

Double-click **`install_windows.bat`** or run in PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File .\windows\install_windows.ps1
```

To remove the Windows autostart task, run **`uninstall_windows.bat`**.

### 2C. Manual / macOS Run

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

On the first run, the interactive setup wizard will ask for your Telegram Bot Token, numeric User ID, and optional variables. To re-run the wizard anytime:

```bash
python main.py --setup
```

<div>&nbsp;</div>

<!-- Telegram Setup -->
## :robot: Telegram Bot &amp; Proxy Setup

1. Open Telegram and message **`@BotFather`**, run `/newbot`, and copy your **Bot Token**.
2. Message **`@userinfobot`** (or `@raw_data_bot`) to get your numeric **User ID**.
3. Put both values into `config.json`.
4. If Telegram is filtered in your region, either start your system VPN or set `telegram.proxy_url` in `config.json`:
   ```json
   "proxy_url": "socks5://127.0.0.1:10808"
   ```
   *(HTTP proxies like `http://127.0.0.1:10809` are also supported.)*

<div>&nbsp;</div>

<!-- Telegram Commands -->
## :keyboard: Telegram Commands

| Command | Description |
| --- | --- |
| `/start` / `/menu` | Open the main inline control panel |
| `/help` | Show full command reference |
| `/status` / `/temps` | System overview (CPU, RAM, Disk, Uptime) &amp; hardware sensors |
| `/top` / `/ps <query>` / `/kill <PID>` | View top processes, search processes, or terminate by PID |
| `/sh <cmd>` / `/cancel` | Execute shell command or enter/exit interactive shell mode |
| `/open <app_or_url>` / `/svc <name> [action]` | Launch app/URL or manage systemd/Windows services |
| `/ls [path]` / `/get <path>` / `/find <pattern>` | Browse directories, download file/zipped folder, or search files |
| `/vol <0-150>` / `/mute` | Adjust speaker volume or toggle mute |
| `/playpause` / `/next` / `/prev` | Control active media playback |
| `/net` / `/ping [host]` / `/wifi [on\|off]` / `/bt [on\|off]` | Network stats, ping test, Wi-Fi &amp; Bluetooth controls |
| `/shot` / `/cam` | Capture desktop screenshot or webcam snapshot |
| `/notify <text>` / `/say <text>` | Show desktop notification or speak text via TTS |
| `/clip` / `/setclip <text>` | Read or write the system clipboard |
| `/lock` / `/unlock` / `/suspend` / `/reboot` / `/shutdown` | Power &amp; lock-screen controls |
| `/timer <mins> [shutdown\|reboot]` / `/cancel_timer` | Schedule or cancel automatic shutdown/reboot |
| `/pin <code>` / `/lockbot` | Unlock or lock PIN-protected session |
| `/logs` / `/reload` | View recent bot logs or hot-reload `config.json` |

<div>&nbsp;</div>

<!-- Config Reference -->
## :page_facing_up: `config.json` Reference

All variable parameters live in `config.json` (ignored by Git via `.gitignore`; template provided in `config.example.json`):

<table>
  <thead>
    <tr>
      <th>Key</th>
      <th>Default</th>
      <th>Description</th>
    </tr>
  </thead>
  <tbody>
    <tr><td><code>telegram.bot_token</code></td><td><code>""</code></td><td>Telegram Bot API token from <code>@BotFather</code></td></tr>
    <tr><td><code>telegram.allowed_user_ids</code></td><td><code>[]</code></td><td>List of authorized numeric Telegram user IDs</td></tr>
    <tr><td><code>telegram.admin_chat_id</code></td><td><code>null</code></td><td>Target chat ID for boot/shutdown notifications and resource alerts</td></tr>
    <tr><td><code>telegram.proxy_url</code></td><td><code>""</code></td><td>Optional HTTP or SOCKS5 proxy URL (e.g. <code>socks5://127.0.0.1:10808</code>)</td></tr>
    <tr><td><code>connection.connect_timeout_seconds</code></td><td><code>10</code></td><td>Telegram preflight check timeout in seconds</td></tr>
    <tr><td><code>connection.retry_interval_seconds</code></td><td><code>15</code></td><td>Delay between connection retries when offline/filtered</td></tr>
    <tr><td><code>connection.notify_desktop_on_connection_error</code></td><td><code>true</code></td><td>Show top-of-screen alert banner when Telegram is unreachable</td></tr>
    <tr><td><code>connection.error_alert_cooldown_minutes</code></td><td><code>5</code></td><td>Cooldown (minutes) between repeated offline desktop alerts</td></tr>
    <tr><td><code>connection.notify_desktop_on_reconnect</code></td><td><code>true</code></td><td>Show desktop notification once connection is restored</td></tr>
    <tr><td><code>security.pin_code</code></td><td><code>""</code></td><td>Optional PIN code required to unlock bot commands (blank disables)</td></tr>
    <tr><td><code>security.pin_session_minutes</code></td><td><code>15</code></td><td>Duration (minutes) before PIN session re-locks</td></tr>
    <tr><td><code>security.confirm_dangerous_actions</code></td><td><code>true</code></td><td>Require inline button confirmation before shutdown/reboot/kill/delete</td></tr>
    <tr><td><code>security.allow_shell</code></td><td><code>true</code></td><td>Enable or disable <code>/sh</code> shell command execution</td></tr>
    <tr><td><code>security.shell_timeout_seconds</code></td><td><code>30</code></td><td>Maximum execution timeout for shell commands</td></tr>
    <tr><td><code>security.blocked_shell_patterns</code></td><td><code>[...]</code></td><td>Blocked command substrings rejected before shell execution</td></tr>
    <tr><td><code>security.allow_power_actions</code></td><td><code>true</code></td><td>Enable or disable shutdown, reboot, suspend, and power timers</td></tr>
    <tr><td><code>security.allow_file_download</code></td><td><code>true</code></td><td>Enable or disable downloading files/folders via Telegram</td></tr>
    <tr><td><code>security.allow_file_upload</code></td><td><code>true</code></td><td>Enable or disable saving files sent in Telegram to disk</td></tr>
    <tr><td><code>security.allow_file_delete</code></td><td><code>false</code></td><td>Enable or disable deleting files from the File Manager</td></tr>
    <tr><td><code>security.allowed_paths</code></td><td><code>["~"]</code></td><td>Filesystem root directories accessible to the File Manager</td></tr>
    <tr><td><code>files.default_browse_dir</code></td><td><code>"~"</code></td><td>Starting directory for <code>/ls</code> and File Manager</td></tr>
    <tr><td><code>files.upload_dir</code></td><td><code>"~/Downloads/TelegramRemote"</code></td><td>Default upload folder when no directory is currently open</td></tr>
    <tr><td><code>files.max_download_size_mb</code></td><td><code>48</code></td><td>Max download/archive size in MB (<code>1</code>–<code>50</code> Telegram bot limit)</td></tr>
    <tr><td><code>notifications.notify_on_startup</code></td><td><code>true</code></td><td>Send Telegram alert when the PC boots / bot starts</td></tr>
    <tr><td><code>notifications.notify_on_shutdown</code></td><td><code>true</code></td><td>Send Telegram alert when the PC shuts down / service stops</td></tr>
    <tr><td><code>notifications.notify_unauthorized_access</code></td><td><code>true</code></td><td>Notify admin when an unauthorized user messages the bot</td></tr>
    <tr><td><code>monitoring.enable_resource_alerts</code></td><td><code>true</code></td><td>Enable background CPU/RAM/Disk/Battery threshold alerts</td></tr>
    <tr><td><code>monitoring.check_interval_seconds</code></td><td><code>60</code></td><td>Resource check interval in seconds</td></tr>
    <tr><td><code>monitoring.alert_cooldown_minutes</code></td><td><code>15</code></td><td>Cooldown between duplicate resource alerts</td></tr>
    <tr><td><code>monitoring.cpu_threshold_percent</code></td><td><code>90</code></td><td>CPU usage alert threshold (%)</td></tr>
    <tr><td><code>monitoring.ram_threshold_percent</code></td><td><code>90</code></td><td>RAM usage alert threshold (%)</td></tr>
    <tr><td><code>monitoring.disk_threshold_percent</code></td><td><code>90</code></td><td>Root disk usage alert threshold (%)</td></tr>
    <tr><td><code>monitoring.battery_low_percent</code></td><td><code>15</code></td><td>Low battery alert threshold (%) when unplugged</td></tr>
    <tr><td><code>system.hostname_label</code></td><td><code>"My Linux PC"</code></td><td>Friendly device display name shown in menus &amp; alerts</td></tr>
    <tr><td><code>system.quick_apps</code></td><td><code>{...}</code></td><td>Button label → command/URL mapping for Quick Apps launcher</td></tr>
    <tr><td><code>system.managed_services</code></td><td><code>[...]</code></td><td>List of <code>systemd</code> or Windows services shown in Services menu</td></tr>
    <tr><td><code>system.ping_hosts</code></td><td><code>["1.1.1.1", "8.8.8.8"]</code></td><td>Default hosts tested by the Ping tool</td></tr>
    <tr><td><code>logging.level</code></td><td><code>"INFO"</code></td><td>Log verbosity (<code>DEBUG</code>, <code>INFO</code>, <code>WARNING</code>, <code>ERROR</code>)</td></tr>
    <tr><td><code>logging.file</code></td><td><code>"logs/pc_remote.log"</code></td><td>Rotating log file path</td></tr>
  </tbody>
</table>

<div>&nbsp;</div>

<!-- Tests -->
## :test_tube: Running Tests

```bash
./.venv/bin/pytest -v
```

<div>&nbsp;</div>

<!-- License -->
## :warning: License

Distributed under the MIT License. See [LICENSE](LICENSE) for more information.

<!-- Contact -->
## :handshake: Contact

SobhanBagherian - `sobhanbagherian01@gmail.com`

Project Link: [https://github.com/SobhanBagherian/Pc-Remote](https://github.com/SobhanBagherian/Pc-Remote)

<!-- Acknowledgments -->
## :gem: Acknowledgements

**Libraries and APIs powering PC-Remote:**
- [python-telegram-bot](https://python-telegram-bot.org/) - Async Telegram Bot API framework
- [psutil](https://github.com/giampaolo/psutil) - Cross-platform system &amp; process monitoring
- [httpx](https://www.python-httpx.org/) - Async HTTP/HTTPS &amp; SOCKS5 client for Telegram connectivity checks
- [systemd](https://systemd.io/) &amp; Windows Task Scheduler - Native boot autostart &amp; clean shutdown lifecycle
