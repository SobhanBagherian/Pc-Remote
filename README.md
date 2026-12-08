<div align="center">

  <a href="#-quick-overview"><img src="assets/banner.png" alt="PC-Remote Banner" width="100%"/></a>

  <br/>
  <br/>

  <p align="center">
    <a href="https://github.com/SobhanBagherian/Pc-Remote"><img src="assets/badges/repo.png" height="20" alt="SobhanBagherian/Pc-Remote"/></a>
    <a href="https://github.com/SobhanBagherian/Pc-Remote/stargazers"><img src="assets/badges/stars.png" height="20" alt="Stars"/></a>
    <a href="https://github.com/SobhanBagherian/Pc-Remote/network/members"><img src="assets/badges/forks.png" height="20" alt="Forks"/></a>
    <a href="https://github.com/SobhanBagherian/Pc-Remote/releases/tag/v1.2.0"><img src="assets/badges/version.png" height="20" alt="Version v1.2.0"/></a>
    <a href="https://www.python.org/"><img src="assets/badges/python.png" height="20" alt="Python 3.x"/></a>
    <a href="https://core.telegram.org/bots/api"><img src="assets/badges/telegram.png" height="20" alt="Telegram Bot API"/></a>
    <a href="#gear-installation-from-scratch"><img src="assets/badges/platform.png" height="20" alt="Platform Linux | Windows | macOS"/></a>
    <a href="LICENSE"><img src="assets/badges/license.png" height="20" alt="License MIT"/></a>
  </p>

  <p align="center">
    <a href="https://github.com/SobhanBagherian"><img src="assets/badges/github.png" height="20" alt="GitHub"/></a>
    <a href="mailto:sobhanbagherian01@gmail.com"><img src="assets/badges/email.png" height="20" alt="Email"/></a>
  </p>

</div>

## 📖 Quick Overview

A clean, modular, and security-first **Cross-Platform Telegram PC Remote Controller** built with Python, `python-telegram-bot`, and `psutil`. Monitor live CPU/RAM/Disk/Temperature telemetry, manage processes and services, transfer files two-way, run shell commands, control audio/media/Wi-Fi/Bluetooth/power, and receive automatic boot/shutdown alerts — backed by a first-run setup wizard, `config.json`, and built-in **HTTP/SOCKS5 proxy + top-of-screen offline alert banner** for restricted networks.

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
      <td><strong>First-Run Setup Wizard</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Prompts on first launch for Bot Token, User ID(s), Proxy, PIN, paths, and thresholds; saves to <code>config.json</code> with <code>0600</code> permissions.</td>
    </tr>
    <tr>
      <td><strong>Resilient Startup &amp; Offline Banner</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Starts on boot, retries silently when Telegram is filtered/offline, hot-reloads <code>proxy_url</code>, and pops a top-of-screen alert banner.</td>
    </tr>
    <tr>
      <td><strong>System &amp; Hardware Monitor</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Displays CPU (overall &amp; per-core), RAM, Swap, Disks, Uptime, Load Avg, Temperature sensors, Fan RPM, and Battery status.</td>
    </tr>
    <tr>
      <td><strong>Process Manager &amp; Resource Alerts</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Top 15 processes by CPU/RAM, live process search (<code>/ps</code>), confirmed kill (<code>/kill</code>), and cooldown-limited threshold alerts.</td>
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
      <td>Speaker volume (+/-10% &amp; custom %), Speaker/Mic mute, MPRIS2/<code>playerctl</code> Now Playing metadata, and media playback keys.</td>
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
      <td>Paginated inline directory browser, file download, auto-zipped folder download, direct Telegram upload, search, and guarded delete.</td>
    </tr>
    <tr>
      <td><strong>Terminal, Services &amp; Launcher</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Interactive shell mode with persistent <code>cd</code> CWD, blocked-pattern guard, <code>systemd</code>/Windows service controls, and Quick Apps.</td>
    </tr>
    <tr>
      <td><strong>Desktop Tools</strong></td>
      <td>Stable</td>
      <td>Medium-High</td>
      <td>Desktop notifications, clipboard read/write, screenshot capture, webcam snapshot (<code>ffmpeg</code>), and Text-to-Speech.</td>
    </tr>
    <tr>
      <td><strong>Security &amp; Portable Config</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Strict <code>allowed_user_ids</code> whitelist, expiring PIN lock, two-step confirmation tokens, and Git-ignored <code>config.json</code>.</td>
    </tr>
  </tbody>
</table>

> [!NOTE]
> - **Filtered Networks / Iran**: If Telegram is blocked or your VPN is not active at boot, PC-Remote stays running, displays a critical top-of-screen alert banner (`notify-send -u critical` on Ubuntu GNOME, Toast on Windows, Notification Center on macOS), and keeps retrying automatically. Set `telegram.proxy_url` (e.g. `socks5://127.0.0.1:10808` or `http://127.0.0.1:10809`) in `config.json` — it reloads automatically on each retry cycle.
> - **Ubuntu GNOME Wayland**: Silent screenshots via GNOME Shell D-Bus are restricted by default on Wayland; install `gnome-screenshot` (or `grim` on wlroots) and `wl-clipboard` for clipboard tools.
> - **Webcam Capture**: Requires a connected camera (`/dev/video*` on Linux, DirectShow on Windows) and `ffmpeg`.

<div>&nbsp;</div>

<!-- About the Project -->
## :star2: About the Project
**PC-Remote** (`v1.2.0`) is built for developers, homelab owners, and power users who want complete remote control over **Linux**, **Windows**, and **macOS** machines directly from Telegram without exposing SSH or RDP ports. Every credential, user ID, threshold, and variable setting lives in `config.json` (excluded from Git via `.gitignore`), while `config.example.json` serves as a clean GitHub template.

<!-- Features -->
### 🎯 Features

- **Interactive First-Run Setup Wizard** - Automatically prompts on first launch (or via `python main.py --setup`) for your Telegram Bot Token, numeric User ID(s), Admin Chat ID, optional Proxy URL, Device Name, PIN code, and variable thresholds, saving everything to `config.json`.
- **Boot &amp; Shutdown Lifecycle Notifications** - Automatically starts when the system powers on, sends **🟢 System Online** on startup and **🔴 PC-Remote Stopped** on shutdown/reboot (`SIGTERM`) to `admin_chat_id`.
- **Resilient Proxy Fallback &amp; VPN Auto-Optimizer** - Supports HTTP/HTTPS/SOCKS5/SOCKS4 proxies, automatically falls back to public proxy lists (`socks5`, `socks4`, `https`, `http`) with a top-of-screen **Checking Proxies (Cancel)** banner, connects immediately to the first working proxy, and benchmarks faster proxies in the background like VPN Fastest mode.
- **Full System Telemetry &amp; Process Control** - Real-time CPU (overall &amp; per-core), frequency, load average, RAM, Swap, Disk partitions, uptime, temperature sensors, fan RPM, battery level, top processes, `/ps` search, and `/kill PID`.
- **Background Resource Alerts** - Periodic watcher sending cooldown-rate-limited Telegram alerts when CPU, RAM, disk usage, or low battery crosses your configured thresholds.
- **Power, Session &amp; Scheduled Timers** - Shutdown, Reboot, Suspend, Hibernate, Lock/Unlock screen, Power Profile switching (`performance` / `balanced` / `power-saver`), and scheduled timers (`/timer 30`) with a 1-minute warning.
- **Audio &amp; Media Playback** - Volume status, exact `/vol 0-150`, +/-10% stepping, speaker/mic mute, Now Playing track info, and `PlayPause` / `Next` / `Previous` / `Stop` controls.
- **Network, Ports, Wi-Fi &amp; Bluetooth** - Public IP, interface IPv4 addresses, live Rx/Tx speeds, total traffic, listening TCP/UDP ports, ping tests, and Wi-Fi/Bluetooth toggles.
- **Mobile-Friendly File Manager &amp; Progress Downloads** - Paginated browser (`/ls`) with **Remote** shortcut, Move, Copy, Rename/Format, New Folder, Archive Extract, URL downloader (`/dl`), and Telegram upload cards with folder picker, rename/format editor, and live progress bar + speed + ETA.
- **Terminal / CMD &amp; App Launcher/Killer** - Interactive `/sh` &amp; `/cmd` (`bash`/`sh`/`cmd`/`powershell`) returning `Terminal` copyable code blocks, installed app launcher (`/apps`), running app manager/closer (`/running`), `systemd`/Windows service controls (`/svc`), and Quick App launcher (`/open`).
- **Desktop Interaction** - Desktop notifications (`/notify`), clipboard read/write (`/clip`, `/setclip`), screenshots (`/shot`), webcam snapshots (`/cam`), keyboard hotkeys, and Text-to-Speech (`/say`).
- **Multi-Layer Security** - User ID whitelist with unauthorized access notifications, optional expiring PIN session lock (`/pin`, `/lockbot`), two-step confirmation buttons, and live config reload (`/reload`).

<div>&nbsp;</div>

<!-- Installation -->
## :gear: Installation (From Scratch)

PC-Remote uses **Python 3.10+**, `python-telegram-bot`, `psutil`, and `httpx[socks]`.

### 1. Install System Dependencies (Optional Desktop Utilities)

- **Ubuntu / Debian:**
  ```bash
  sudo apt update
  sudo apt install -y git python3 python3-pip python3-venv wl-clipboard gnome-screenshot playerctl espeak-ng ffmpeg
  ```

- **Windows:**
  Ensure **Python 3.10+** is installed and added to `PATH`.

### 2. Clone &amp; Run Setup

```bash
git clone https://github.com/SobhanBagherian/Pc-Remote.git
cd Pc-Remote
```

- **Ubuntu / Linux (Recommended):**
  ```bash
  chmod +x install.sh uninstall.sh
  ./install.sh
  ```
- **Windows:**
  Double-click **`install_windows.bat`** or run:
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\windows\install_windows.ps1
  ```
- **Manual / macOS:**
  ```bash
  python3 -m venv .venv
  source .venv/bin/activate
  pip install -r requirements.txt
  python main.py
  ```

On the **first launch**, the Setup Wizard asks for your Telegram Bot Token (from `@BotFather`), your numeric User ID (from `@userinfobot`), optional proxy URL, and variable settings, then writes `config.json` automatically. To re-run it anytime:

```bash
python main.py --setup
```

<div>&nbsp;</div>

<!-- Autostart -->
## :arrows_counterclockwise: Autostart on Boot

### Linux (`systemd` User Service)

`./install.sh` automatically installs and enables `~/.config/systemd/user/pc-remote.service`. To make it launch immediately at **system boot** (even before desktop login) and exit cleanly on shutdown:

```bash
sudo loginctl enable-linger $USER
```

Useful service commands:

```bash
systemctl --user status pc-remote.service    # Check service status
systemctl --user restart pc-remote.service   # Restart after config edits
journalctl --user -u pc-remote.service -f    # Follow live logs
./uninstall.sh                               # Remove autostart service
```

### Windows (Task Scheduler)

`install_windows.bat` registers a hidden **Task Scheduler** task (`PC-Remote`) triggered at user logon. To remove it, run **`uninstall_windows.bat`**.

<div>&nbsp;</div>

<!-- Commands -->
## :keyboard: Telegram Commands

<table>
  <thead>
    <tr>
      <th>Command</th>
      <th>Description</th>
    </tr>
  </thead>
  <tbody>
    <tr><td><code>/start</code>, <code>/menu</code></td><td>Open the main inline control panel</td></tr>
    <tr><td><code>/help</code></td><td>Show full command reference</td></tr>
    <tr><td><code>/status</code>, <code>/temps</code></td><td>System overview (CPU, RAM, Disk, Uptime) &amp; hardware sensors</td></tr>
    <tr><td><code>/top</code>, <code>/ps &lt;query&gt;</code>, <code>/kill &lt;PID&gt;</code></td><td>Top processes, process search, and confirmed PID termination</td></tr>
    <tr><td><code>/sh &lt;cmd&gt;</code>, <code>/cancel</code></td><td>Run shell command or enter/exit interactive shell mode</td></tr>
    <tr><td><code>/open &lt;app_or_url&gt;</code>, <code>/svc &lt;name&gt; [action]</code></td><td>Launch app/URL or control systemd/Windows services</td></tr>
    <tr><td><code>/ls [path]</code>, <code>/get &lt;path&gt;</code>, <code>/find &lt;pattern&gt;</code></td><td>Browse directories, download file/zipped folder, or search files</td></tr>
    <tr><td><code>/vol &lt;0-150&gt;</code>, <code>/mute</code></td><td>Set speaker volume or toggle mute</td></tr>
    <tr><td><code>/playpause</code>, <code>/next</code>, <code>/prev</code></td><td>Control active media playback</td></tr>
    <tr><td><code>/net</code>, <code>/ping [host]</code>, <code>/wifi [on|off]</code>, <code>/bt [on|off]</code></td><td>Network stats, ping test, Wi-Fi &amp; Bluetooth controls</td></tr>
    <tr><td><code>/shot</code>, <code>/cam</code></td><td>Capture desktop screenshot or webcam photo</td></tr>
    <tr><td><code>/notify &lt;text&gt;</code>, <code>/say &lt;text&gt;</code></td><td>Display desktop notification or speak text via TTS</td></tr>
    <tr><td><code>/clip</code>, <code>/setclip &lt;text&gt;</code></td><td>Read or write the system clipboard</td></tr>
    <tr><td><code>/lock</code>, <code>/unlock</code>, <code>/suspend</code>, <code>/reboot</code>, <code>/shutdown</code></td><td>Power &amp; lock-screen controls</td></tr>
    <tr><td><code>/timer &lt;mins&gt; [shutdown|reboot]</code>, <code>/cancel_timer</code></td><td>Schedule or cancel automatic shutdown/reboot</td></tr>
    <tr><td><code>/pin &lt;code&gt;</code>, <code>/lockbot</code></td><td>Unlock or lock PIN-protected bot session</td></tr>
    <tr><td><code>/logs</code>, <code>/reload</code></td><td>View recent bot logs or hot-reload <code>config.json</code></td></tr>
  </tbody>
</table>

<div>&nbsp;</div>

<!-- Configuration -->
## :page_facing_up: Configuration (`config.json`)

All variable parameters are stored in `config.json` (excluded from Git via `.gitignore`; template provided in `config.example.json`):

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
    <tr><td><code>telegram.admin_chat_id</code></td><td><code>null</code></td><td>Target chat ID for boot/shutdown notifications &amp; resource alerts</td></tr>
    <tr><td><code>telegram.proxy_url</code></td><td><code>""</code></td><td>Optional HTTP/SOCKS5 proxy URL (e.g. <code>socks5://127.0.0.1:10808</code>)</td></tr>
    <tr><td><code>connection.connect_timeout_seconds</code></td><td><code>10</code></td><td>Telegram connectivity preflight timeout in seconds</td></tr>
    <tr><td><code>connection.retry_interval_seconds</code></td><td><code>15</code></td><td>Delay between connection retries when offline/filtered</td></tr>
    <tr><td><code>connection.notify_desktop_on_connection_error</code></td><td><code>true</code></td><td>Show top-of-screen alert banner when Telegram is unreachable</td></tr>
    <tr><td><code>connection.error_alert_cooldown_minutes</code></td><td><code>5</code></td><td>Cooldown (minutes) between repeated offline desktop alerts</td></tr>
    <tr><td><code>connection.notify_desktop_on_reconnect</code></td><td><code>true</code></td><td>Show desktop notification once connection is restored</td></tr>
    <tr><td><code>security.pin_code</code></td><td><code>""</code></td><td>Optional PIN code required to unlock bot commands</td></tr>
    <tr><td><code>security.pin_session_minutes</code></td><td><code>15</code></td><td>Duration (minutes) before PIN session re-locks</td></tr>
    <tr><td><code>security.confirm_dangerous_actions</code></td><td><code>true</code></td><td>Require inline button confirmation for shutdown/reboot/kill/delete</td></tr>
    <tr><td><code>security.allow_shell</code></td><td><code>true</code></td><td>Enable or disable <code>/sh</code> shell command execution</td></tr>
    <tr><td><code>security.shell_timeout_seconds</code></td><td><code>30</code></td><td>Maximum timeout (seconds) for shell commands</td></tr>
    <tr><td><code>security.blocked_shell_patterns</code></td><td><code>[...]</code></td><td>Blocked command substrings rejected before shell execution</td></tr>
    <tr><td><code>security.allow_power_actions</code></td><td><code>true</code></td><td>Enable or disable shutdown, reboot, suspend, and timers</td></tr>
    <tr><td><code>security.allow_file_download</code></td><td><code>true</code></td><td>Enable or disable downloading files/folders via Telegram</td></tr>
    <tr><td><code>security.allow_file_upload</code></td><td><code>true</code></td><td>Enable or disable saving files sent in Telegram to disk</td></tr>
    <tr><td><code>security.allow_file_delete</code></td><td><code>false</code></td><td>Enable or disable deleting files from File Manager</td></tr>
    <tr><td><code>security.allowed_paths</code></td><td><code>["~"]</code></td><td>Filesystem root directories accessible to File Manager</td></tr>
    <tr><td><code>files.default_browse_dir</code></td><td><code>"~"</code></td><td>Starting directory for <code>/ls</code> and File Manager</td></tr>
    <tr><td><code>files.upload_dir</code></td><td><code>"~/Downloads/TelegramRemote"</code></td><td>Default upload folder when no directory is open</td></tr>
    <tr><td><code>files.max_download_size_mb</code></td><td><code>48</code></td><td>Max download/archive size in MB (<code>1</code>–<code>50</code>)</td></tr>
    <tr><td><code>notifications.notify_on_startup</code></td><td><code>true</code></td><td>Send Telegram alert when PC boots / bot starts</td></tr>
    <tr><td><code>notifications.notify_on_shutdown</code></td><td><code>true</code></td><td>Send Telegram alert when PC shuts down / service stops</td></tr>
    <tr><td><code>notifications.notify_unauthorized_access</code></td><td><code>true</code></td><td>Notify admin on unauthorized access attempts</td></tr>
    <tr><td><code>monitoring.enable_resource_alerts</code></td><td><code>true</code></td><td>Enable background CPU/RAM/Disk/Battery threshold alerts</td></tr>
    <tr><td><code>monitoring.check_interval_seconds</code></td><td><code>60</code></td><td>Resource check interval in seconds</td></tr>
    <tr><td><code>monitoring.alert_cooldown_minutes</code></td><td><code>15</code></td><td>Cooldown (minutes) between duplicate resource alerts</td></tr>
    <tr><td><code>monitoring.cpu_threshold_percent</code></td><td><code>90</code></td><td>CPU usage alert threshold (%)</td></tr>
    <tr><td><code>monitoring.ram_threshold_percent</code></td><td><code>90</code></td><td>RAM usage alert threshold (%)</td></tr>
    <tr><td><code>monitoring.disk_threshold_percent</code></td><td><code>90</code></td><td>Root disk usage alert threshold (%)</td></tr>
    <tr><td><code>monitoring.battery_low_percent</code></td><td><code>15</code></td><td>Low battery alert threshold (%) when unplugged</td></tr>
    <tr><td><code>system.hostname_label</code></td><td><code>"My Linux PC"</code></td><td>Friendly device label shown in menus &amp; alerts</td></tr>
    <tr><td><code>system.quick_apps</code></td><td><code>{...}</code></td><td>Label-to-command map for Quick Apps launcher</td></tr>
    <tr><td><code>system.managed_services</code></td><td><code>[...]</code></td><td>List of <code>systemd</code> or Windows services shown in Services menu</td></tr>
    <tr><td><code>system.ping_hosts</code></td><td><code>["1.1.1.1", "8.8.8.8"]</code></td><td>Default hosts tested by Ping tool</td></tr>
    <tr><td><code>logging.level</code></td><td><code>"INFO"</code></td><td>Log verbosity (<code>DEBUG</code>, <code>INFO</code>, <code>WARNING</code>, <code>ERROR</code>)</td></tr>
    <tr><td><code>logging.file</code></td><td><code>"logs/pc_remote.log"</code></td><td>Rotating log file path</td></tr>
  </tbody>
</table>

<div>&nbsp;</div>

<!-- License -->
## :warning: License

Distributed under the MIT License. See [LICENSE](LICENSE) for more information.

<!-- Contact -->
## :handshake: Contact

Sobhan Bagherian - `sobhanbagherian01@gmail.com`

Project Link: [https://github.com/SobhanBagherian/Pc-Remote](https://github.com/SobhanBagherian/Pc-Remote)

<!-- Acknowledgments -->
## :gem: Acknowledgements

**Libraries and APIs used in PC-Remote:**
- [python-telegram-bot](https://python-telegram-bot.org/) - Async Python wrapper for the Telegram Bot API
- [psutil](https://github.com/giampaolo/psutil) - Cross-platform system &amp; process monitoring
- [httpx](https://www.python-httpx.org/) - Async HTTP/HTTPS &amp; SOCKS5 client for Telegram connectivity checks
- [systemd](https://systemd.io/) &amp; Windows Task Scheduler - Native boot autostart &amp; clean shutdown lifecycle
