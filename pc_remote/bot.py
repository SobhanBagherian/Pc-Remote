"""Telegram Bot application, inline keyboard menus, command handlers, and lifecycle."""

from __future__ import annotations

import asyncio
import datetime
import io
import logging
import platform
import secrets
import shutil
import time
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, NetworkError, RetryAfter, TimedOut
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

from pc_remote import __version__
from pc_remote.auth import AuthManager
from pc_remote.config import AppConfig
from pc_remote.proxy import ProxyFallbackManager, apply_proxy_to_builder
from pc_remote.modules import apps, audio_media, desktop, files, network, system, terminal
from pc_remote.modules.power import PowerManager
from pc_remote.utils import (
    IS_WINDOWS,
    escape_html,
    format_bytes,
    format_duration,
    is_path_allowed,
    make_progress_bar,
    read_tail_lines,
)

logger = logging.getLogger("pc_remote.bot")

TELEGRAM_TEXT_LIMIT = 3900


class PcRemoteBot:
    """Main controller wiring Telegram handlers to PC-Remote modules."""

    def __init__(
        self,
        config: AppConfig,
        base_dir: Path,
        *,
        proxy_manager: ProxyFallbackManager | None = None,
        suppress_startup_notification: bool = False,
    ) -> None:
        self.config = config
        self.base_dir = base_dir
        self.proxy_manager = proxy_manager
        self.suppress_startup_notification = suppress_startup_notification
        self.auth = AuthManager(config)
        self.power = PowerManager()
        self.alert_monitor = system.ResourceAlertMonitor()

        # Per-user session state
        self.user_cwd: dict[int, Path] = {}
        self.user_prev_cwd: dict[int, Path] = {}
        self.user_shell_type: dict[int, str] = {}
        self.user_browse_dir: dict[int, Path] = {}
        self.user_browse_entries: dict[int, list[files.DirEntryInfo]] = {}
        self.user_upload_target: dict[int, Path] = {}
        self.user_input_mode: dict[int, str] = {}
        self.user_apps_cache: dict[int, list[apps.InstalledApp]] = {}
        self.user_running_cache: dict[int, list[apps.RunningApp]] = {}
        self.pending_file_action: dict[int, dict[str, Any]] = {}
        self.pending_uploads: dict[int, dict[str, Any]] = {}
        self.picker_state: dict[int, dict[str, Any]] = {}
        self.active_downloads: dict[str, asyncio.Event] = {}

        # Runtime proxy failover & background optimization state
        self.next_proxy_url: str | None = None
        self.connection_lost: bool = False
        self._proxy_switch_requested: bool = False
        self._app: Application | None = None
        self._optimizer_task: asyncio.Task[None] | None = None
        self._consecutive_network_errors: int = 0
        self._last_network_error_ts: float = 0.0

    def export_session_state(self) -> dict[str, Any]:
        """Export event-loop-independent session state across proxy restarts."""
        return {
            "auth": self.auth,
            "alert_monitor": self.alert_monitor,
            "user_cwd": self.user_cwd,
            "user_prev_cwd": self.user_prev_cwd,
            "user_shell_type": self.user_shell_type,
            "user_browse_dir": self.user_browse_dir,
            "user_browse_entries": self.user_browse_entries,
            "user_upload_target": self.user_upload_target,
            "user_input_mode": self.user_input_mode,
            "user_apps_cache": self.user_apps_cache,
            "user_running_cache": self.user_running_cache,
            "pending_file_action": self.pending_file_action,
            "pending_uploads": self.pending_uploads,
            "picker_state": self.picker_state,
        }

    def import_session_state(self, state: dict[str, Any]) -> None:
        """Restore exported session state into a new PcRemoteBot instance."""
        self.auth = state["auth"]
        self.alert_monitor = state["alert_monitor"]
        self.user_cwd = state["user_cwd"]
        self.user_prev_cwd = state.get("user_prev_cwd", {})
        self.user_shell_type = state.get("user_shell_type", {})
        self.user_browse_dir = state["user_browse_dir"]
        self.user_browse_entries = state["user_browse_entries"]
        self.user_upload_target = state.get("user_upload_target", {})
        self.user_input_mode = state["user_input_mode"]
        self.user_apps_cache = state.get("user_apps_cache", {})
        self.user_running_cache = state.get("user_running_cache", {})
        self.pending_file_action = state.get("pending_file_action", {})
        self.pending_uploads = state.get("pending_uploads", {})
        self.picker_state = state.get("picker_state", {})

    def _get_cwd(self, user_id: int) -> Path:
        return self.user_cwd.setdefault(user_id, Path.home())

    def _get_shell_type(self, user_id: int) -> str:
        return self.user_shell_type.setdefault(user_id, terminal.default_shell_type())

    def _get_browse_dir(self, user_id: int) -> Path:
        return self.user_browse_dir.setdefault(user_id, self.config.default_browse_dir)

    def _get_remote_dir(self) -> Path:
        remote_dir = self.config.upload_dir
        remote_dir.mkdir(parents=True, exist_ok=True)
        return remote_dir

    @staticmethod
    def _get_downloads_dir() -> Path:
        dl_dir = (Path.home() / "Downloads").expanduser().resolve()
        return dl_dir if dl_dir.exists() and dl_dir.is_dir() else Path.home().resolve()

    @staticmethod
    def _get_desktop_dir() -> Path:
        dsk_dir = (Path.home() / "Desktop").expanduser().resolve()
        return dsk_dir if dsk_dir.exists() and dsk_dir.is_dir() else Path.home().resolve()

    def _get_default_upload_dir(self, user_id: int) -> Path:
        chosen = self.user_upload_target.get(user_id)
        if chosen and is_path_allowed(chosen, self.config.allowed_paths) and chosen.exists():
            return chosen
        return self._get_remote_dir()

    def build_application(self) -> Application:
        """Construct and configure the python-telegram-bot Application."""
        builder = ApplicationBuilder().token(self.config.bot_token)
        builder = apply_proxy_to_builder(builder, self.config.effective_proxy_url)

        builder = builder.post_init(self._on_startup).post_shutdown(self._on_shutdown)
        app = builder.build()

        # Register handlers
        app.add_handler(CommandHandler(["start", "menu"], self.cmd_start))
        app.add_handler(CommandHandler("help", self.cmd_help))
        app.add_handler(CommandHandler("pin", self.cmd_pin))
        app.add_handler(CommandHandler("lockbot", self.cmd_lockbot))

        app.add_handler(CommandHandler("status", self.cmd_status))
        app.add_handler(CommandHandler("temps", self.cmd_temps))
        app.add_handler(CommandHandler("top", self.cmd_top))
        app.add_handler(CommandHandler("ps", self.cmd_ps))
        app.add_handler(CommandHandler("kill", self.cmd_kill))

        app.add_handler(CommandHandler(["sh", "shell", "cmd"], self.cmd_shell))
        app.add_handler(CommandHandler("open", self.cmd_open))
        app.add_handler(CommandHandler("apps", self.cmd_apps))
        app.add_handler(CommandHandler("running", self.cmd_running))
        app.add_handler(CommandHandler("svc", self.cmd_service))

        app.add_handler(CommandHandler("vol", self.cmd_vol))
        app.add_handler(CommandHandler("mute", self.cmd_mute))
        app.add_handler(CommandHandler("playpause", self.cmd_playpause))
        app.add_handler(CommandHandler("next", self.cmd_next))
        app.add_handler(CommandHandler("prev", self.cmd_prev))

        app.add_handler(CommandHandler("net", self.cmd_net))
        app.add_handler(CommandHandler("ping", self.cmd_ping))
        app.add_handler(CommandHandler("wifi", self.cmd_wifi))
        app.add_handler(CommandHandler("bt", self.cmd_bt))

        app.add_handler(CommandHandler("ls", self.cmd_ls))
        app.add_handler(CommandHandler("get", self.cmd_get))
        app.add_handler(CommandHandler("find", self.cmd_find))
        app.add_handler(CommandHandler("dl", self.cmd_dl))

        app.add_handler(CommandHandler("shot", self.cmd_shot))
        app.add_handler(CommandHandler("cam", self.cmd_cam))
        app.add_handler(CommandHandler("notify", self.cmd_notify))
        app.add_handler(CommandHandler("clip", self.cmd_clip))
        app.add_handler(CommandHandler("setclip", self.cmd_setclip))
        app.add_handler(CommandHandler("say", self.cmd_say))

        app.add_handler(CommandHandler("lock", self.cmd_lock))
        app.add_handler(CommandHandler("unlock", self.cmd_unlock))
        app.add_handler(CommandHandler("suspend", self.cmd_suspend))
        app.add_handler(CommandHandler("reboot", self.cmd_reboot))
        app.add_handler(CommandHandler("shutdown", self.cmd_shutdown))
        app.add_handler(CommandHandler("timer", self.cmd_timer))
        app.add_handler(CommandHandler("cancel_timer", self.cmd_cancel_timer))

        app.add_handler(CommandHandler("logs", self.cmd_logs))
        app.add_handler(CommandHandler("reload", self.cmd_reload))
        app.add_handler(CommandHandler("cancel", self.cmd_cancel_input))

        app.add_handler(CallbackQueryHandler(self.on_callback))
        app.add_handler(
            MessageHandler(
                filters.Document.ALL
                | filters.PHOTO
                | filters.AUDIO
                | filters.VIDEO
                | filters.VOICE
                | filters.VIDEO_NOTE
                | filters.ANIMATION,
                self.on_file_upload,
            )
        )
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.on_text_input))
        app.add_handler(TypeHandler(Update, self._reset_network_error_counter), group=-1)
        app.add_error_handler(self.on_error)
        self._app = app

        return app

    async def _reset_network_error_counter(self, _update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
        self._consecutive_network_errors = 0

    # ------------------------------------------------------------------
    # Lifecycle Hooks
    # ------------------------------------------------------------------
    async def _on_startup(self, app: Application) -> None:
        logger.info("PC-Remote bot started (version %s)", __version__)
        if not self.suppress_startup_notification:
            commands = [
                BotCommand("start", "Open main control panel"),
                BotCommand("status", "CPU, RAM, disk & uptime overview"),
                BotCommand("top", "Top resource-consuming processes"),
                BotCommand("sh", "Run terminal / shell command"),
                BotCommand("cmd", "Run CMD / terminal command"),
                BotCommand("apps", "Browse & launch installed apps"),
                BotCommand("running", "View & close running apps"),
                BotCommand("ls", "Interactive file browser"),
                BotCommand("dl", "Download URL to PC with progress"),
                BotCommand("vol", "Set audio volume (e.g. /vol 60)"),
                BotCommand("net", "Network interfaces & IP status"),
                BotCommand("shot", "Take a desktop screenshot"),
                BotCommand("lock", "Lock the desktop screen"),
                BotCommand("help", "Show all commands"),
            ]
            try:
                await app.bot.set_my_commands(commands)
            except Exception as exc:
                logger.warning("Failed to set bot commands: %s", exc)

        if getattr(app, "job_queue", None) and self.config.monitoring.get("enable_resource_alerts", True):
            interval = max(15, int(self.config.monitoring.get("check_interval_seconds", 60)))
            app.job_queue.run_repeating(self._resource_alert_job, interval=interval, first=20)

        if not self.suppress_startup_notification and self.config.notifications.get("notify_on_startup", True):
            label = escape_html(self.config.system.get("hostname_label", platform.node()))
            now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            msg = (
                f"🟢 <b>System is online and PC-Remote is ready!</b>\n"
                f"🖥 Host: <b>{label}</b> (<code>{escape_html(platform.node())}</code>)\n"
                f"🕒 Time: <code>{now_str}</code>\n"
                f"Send /start to open the control panel."
            )
            try:
                await app.bot.send_message(
                    chat_id=self.config.admin_chat_id,
                    text=msg,
                    parse_mode=ParseMode.HTML,
                )
            except Exception as exc:
                logger.warning("Failed to send startup notification: %s", exc)

        if (
            self.proxy_manager is not None
            and self.config.runtime_proxy_url
            and self.config.connection.get("fallback_proxy_auto_optimize", True)
        ):
            self._optimizer_task = asyncio.create_task(self._run_proxy_optimizer(app))

    async def _run_proxy_optimizer(self, app: Application) -> None:
        """Background VPN-style optimizer: benchmarks remaining proxies and switches to the fastest."""
        try:
            await asyncio.sleep(2.0)
            while not self._proxy_switch_requested:
                current_proxy = self.config.runtime_proxy_url
                if not current_proxy or self.proxy_manager is None:
                    return

                faster_proxy, faster_ms, current_ms = await self.proxy_manager.find_faster_proxy(
                    self.config,
                    current_proxy,
                    logger=logger,
                )
                if faster_proxy and not self._proxy_switch_requested:
                    if current_ms is not None and faster_ms is not None:
                        logger.info(
                            "Found faster fallback proxy %s (%.0fms vs current %.0fms). Switching...",
                            faster_proxy,
                            faster_ms,
                            current_ms,
                        )
                    else:
                        logger.info(
                            "Current fallback proxy %s unhealthy; switching to %s...",
                            current_proxy,
                            faster_proxy,
                        )
                    self.next_proxy_url = faster_proxy
                    self._proxy_switch_requested = True
                    app.stop_running()
                    return

                interval = int(self.config.connection.get("fallback_proxy_optimize_interval_seconds", 300))
                if interval <= 0:
                    return
                await asyncio.sleep(interval)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.debug("Background proxy optimizer stopped: %s", exc)

    async def _on_shutdown(self, app: Application) -> None:
        if self._optimizer_task is not None and not self._optimizer_task.done():
            self._optimizer_task.cancel()
            await asyncio.gather(self._optimizer_task, return_exceptions=True)

        if self._proxy_switch_requested:
            logger.info("Stopping bot loop for proxy switch/failover...")
            return

        logger.info("PC-Remote bot shutting down...")
        self.power.cancel_schedule()
        if self.config.notifications.get("notify_on_shutdown", True):
            label = escape_html(self.config.system.get("hostname_label", platform.node()))
            now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            msg = (
                f"🔴 <b>PC-Remote stopped</b> (System shutdown / reboot / service stop)\n"
                f"🖥 Host: <b>{label}</b>\n"
                f"🕒 Time: <code>{now_str}</code>"
            )
            try:
                await asyncio.wait_for(
                    app.bot.send_message(
                        chat_id=self.config.admin_chat_id,
                        text=msg,
                        parse_mode=ParseMode.HTML,
                    ),
                    timeout=5.0,
                )
            except Exception as exc:
                logger.warning("Failed to send shutdown notification: %s", exc)

    async def _resource_alert_job(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        alerts = await self.alert_monitor.check(self.config)
        for alert in alerts:
            try:
                await context.bot.send_message(
                    chat_id=self.config.admin_chat_id,
                    text=alert,
                    parse_mode=ParseMode.HTML,
                )
            except Exception as exc:
                logger.warning("Failed to send resource alert: %s", exc)

    # ------------------------------------------------------------------
    # Authorization Guard
    # ------------------------------------------------------------------
    async def _authorize(self, update: Update, context: ContextTypes.DEFAULT_TYPE, *, require_pin: bool = True) -> int | None:
        user = update.effective_user
        if user is None:
            return None

        if not self.auth.is_user_allowed(user.id):
            logger.warning("Unauthorized access attempt by user_id=%s username=%s", user.id, user.username)
            text = (
                f"⛔ <b>Unauthorized Access!</b>\n"
                f"Your Telegram User ID (<code>{user.id}</code>) is not in <code>allowed_user_ids</code> in <code>config.json</code>."
            )
            if update.callback_query:
                await update.callback_query.answer("⛔ Unauthorized access", show_alert=True)
            elif update.effective_message:
                await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)

            if self.auth.should_notify_unauthorized(user.id):
                try:
                    await context.bot.send_message(
                        chat_id=self.config.admin_chat_id,
                        text=(
                            f"🚨 <b>Unauthorized Access Attempt</b>\n"
                            f"• User ID: <code>{user.id}</code>\n"
                            f"• Username: @{escape_html(user.username or 'N/A')}\n"
                            f"• Name: {escape_html(user.full_name)}"
                        ),
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass
            return None

        if require_pin and not self.auth.is_pin_unlocked(user.id):
            self.user_input_mode[user.id] = "pin"
            prompt = "🔐 Bot session is locked. Please enter your PIN code (or use <code>/pin CODE</code>):"
            if update.callback_query:
                await update.callback_query.answer("🔐 Please enter your PIN first", show_alert=True)
                if update.effective_message:
                    await update.effective_message.reply_text(prompt, parse_mode=ParseMode.HTML)
            elif update.effective_message:
                await update.effective_message.reply_text(prompt, parse_mode=ParseMode.HTML)
            return None

        return user.id

    # ------------------------------------------------------------------
    # Sending / Editing Helpers
    # ------------------------------------------------------------------
    async def _reply_long(
        self,
        update: Update,
        text: str,
        reply_markup: InlineKeyboardMarkup | None = None,
        *,
        edit: bool = False,
    ) -> None:
        if len(text) > TELEGRAM_TEXT_LIMIT:
            text = text[: TELEGRAM_TEXT_LIMIT - 40] + "\n\n... (output truncated)"

        if edit and update.callback_query:
            try:
                await update.callback_query.edit_message_text(
                    text=text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                    disable_web_page_preview=True,
                )
                return
            except BadRequest as exc:
                if "Message is not modified" in str(exc):
                    return
                logger.debug("edit_message_text fallback: %s", exc)

        if update.effective_message:
            await update.effective_message.reply_text(
                text=text,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
                disable_web_page_preview=True,
            )

    async def _request_confirmation(
        self,
        update: Update,
        user_id: int,
        action_label: str,
        callback: Callable[[], Awaitable[tuple[bool, str]]],
    ) -> None:
        if not self.auth.needs_confirmation():
            _, msg = await callback()
            await self._reply_long(update, msg, reply_markup=self._back_main_kb())
            return

        token = self.auth.create_confirmation(user_id, action_label, callback)
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("✅ Yes, Confirm", callback_data=f"cfm:y:{token}"),
                    InlineKeyboardButton("❌ Cancel", callback_data=f"cfm:n:{token}"),
                ]
            ]
        )
        await self._reply_long(
            update,
            f"⚠️ <b>Confirm Sensitive Action</b>\n\nAre you sure you want to execute: <b>{escape_html(action_label)}</b>?",
            reply_markup=kb,
            edit=bool(update.callback_query),
        )

    # ------------------------------------------------------------------
    # Keyboards
    # ------------------------------------------------------------------
    def _main_menu_text(self) -> str:
        label = escape_html(self.config.system.get("hostname_label", platform.node()))
        return (
            f"🎛 <b>PC-Remote Control Panel — {label}</b>\n"
            f"Version <code>v{__version__}</code> | Host: <code>{escape_html(platform.node())}</code>\n\n"
            f"Choose a category below:"
        )

    def _main_menu_kb(self) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("📊 System", callback_data="menu:sys"),
                    InlineKeyboardButton("⚡ Power", callback_data="menu:pwr"),
                ],
                [
                    InlineKeyboardButton("🔊 Audio", callback_data="menu:aud"),
                    InlineKeyboardButton("🌐 Network", callback_data="menu:net"),
                ],
                [
                    InlineKeyboardButton("📁 Files", callback_data="menu:fil"),
                    InlineKeyboardButton("💻 Terminal", callback_data="menu:trm"),
                ],
                [
                    InlineKeyboardButton("🖥 Desktop", callback_data="menu:dsk"),
                    InlineKeyboardButton("⚙️ Settings", callback_data="menu:cfg"),
                ],
            ]
        )

    @staticmethod
    def _back_main_kb(section_cb: str | None = None) -> InlineKeyboardMarkup:
        row: list[InlineKeyboardButton] = []
        if section_cb:
            row.append(InlineKeyboardButton("🔙 Back", callback_data=section_cb))
        row.append(InlineKeyboardButton("🏠 Menu", callback_data="menu:main"))
        return InlineKeyboardMarkup([row])

    @staticmethod
    def _sys_kb() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("📈 Overview", callback_data="sys:overview"),
                    InlineKeyboardButton("🌡 Sensors", callback_data="sys:temps"),
                ],
                [
                    InlineKeyboardButton("🔥 Top CPU", callback_data="sys:top_cpu"),
                    InlineKeyboardButton("🧠 Top RAM", callback_data="sys:top_mem"),
                ],
                [
                    InlineKeyboardButton("🔎 Find Proc", callback_data="sys:search"),
                    InlineKeyboardButton("💀 Kill PID", callback_data="sys:kill_pid"),
                ],
                [
                    InlineKeyboardButton("🛑 Apps", callback_data="app:run:0"),
                    InlineKeyboardButton("🏠 Menu", callback_data="menu:main"),
                ],
            ]
        )

    @staticmethod
    def _pwr_kb() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🔒 Lock", callback_data="pwr:lock"),
                    InlineKeyboardButton("🔓 Unlock", callback_data="pwr:unlock"),
                ],
                [
                    InlineKeyboardButton("💤 Sleep", callback_data="pwr:suspend"),
                    InlineKeyboardButton("❄️ Hibernate", callback_data="pwr:hibernate"),
                ],
                [
                    InlineKeyboardButton("🔄 Reboot", callback_data="pwr:reboot"),
                    InlineKeyboardButton("🔌 Shutdown", callback_data="pwr:shutdown"),
                ],
                [
                    InlineKeyboardButton("⏰ 15m", callback_data="pwr:t_15"),
                    InlineKeyboardButton("⏰ 30m", callback_data="pwr:t_30"),
                    InlineKeyboardButton("⏰ Custom", callback_data="pwr:t_custom"),
                ],
                [
                    InlineKeyboardButton("🛑 Stop Timer", callback_data="pwr:t_cancel"),
                    InlineKeyboardButton("🔋 Profile", callback_data="pwr:profile"),
                ],
                [InlineKeyboardButton("🏠 Main Menu", callback_data="menu:main")],
            ]
        )

    @staticmethod
    def _aud_kb() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🔉 Status", callback_data="aud:status"),
                    InlineKeyboardButton("🔇 Mute", callback_data="aud:mute"),
                    InlineKeyboardButton("🎙 Mic", callback_data="aud:mic_mute"),
                ],
                [
                    InlineKeyboardButton("➖ 10%", callback_data="aud:down"),
                    InlineKeyboardButton("➕ 10%", callback_data="aud:up"),
                    InlineKeyboardButton("🎚 Set %", callback_data="aud:custom"),
                ],
                [
                    InlineKeyboardButton("⏮ Prev", callback_data="med:Previous"),
                    InlineKeyboardButton("⏯ Play", callback_data="med:PlayPause"),
                    InlineKeyboardButton("⏭ Next", callback_data="med:Next"),
                ],
                [
                    InlineKeyboardButton("⏹ Stop", callback_data="med:Stop"),
                    InlineKeyboardButton("🎶 Playing", callback_data="med:now"),
                ],
                [InlineKeyboardButton("🏠 Main Menu", callback_data="menu:main")],
            ]
        )

    @staticmethod
    def _net_kb() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🌐 Network", callback_data="net:overview"),
                    InlineKeyboardButton("🛰 Ports", callback_data="net:ports"),
                ],
                [
                    InlineKeyboardButton("📡 Ping", callback_data="net:ping"),
                    InlineKeyboardButton("🔎 Ping Host", callback_data="net:ping_custom"),
                ],
                [
                    InlineKeyboardButton("📶 Wi-Fi", callback_data="net:wifi"),
                    InlineKeyboardButton("📶 On", callback_data="net:wifi_on"),
                    InlineKeyboardButton("📶 Off", callback_data="net:wifi_off"),
                ],
                [
                    InlineKeyboardButton("🔵 BT", callback_data="net:bt"),
                    InlineKeyboardButton("🔵 On", callback_data="net:bt_on"),
                    InlineKeyboardButton("🔵 Off", callback_data="net:bt_off"),
                ],
                [
                    InlineKeyboardButton("🛡 Proxy", callback_data="cfg:proxy"),
                    InlineKeyboardButton("🏠 Menu", callback_data="menu:main"),
                ],
            ]
        )

    def _trm_kb(self, user_id: int | None = None) -> InlineKeyboardMarkup:
        shell_lbl = self._get_shell_type(user_id) if user_id is not None else terminal.default_shell_type()
        rows: list[list[InlineKeyboardButton]] = [
            [
                InlineKeyboardButton("⌨️ Terminal", callback_data="trm:shell_mode"),
                InlineKeyboardButton(f"🔀 {shell_lbl}", callback_data="trm:switch_shell"),
            ],
            [
                InlineKeyboardButton("📱 Launch App", callback_data="app:list:0"),
                InlineKeyboardButton("🛑 Close App", callback_data="app:run:0"),
            ],
            [
                InlineKeyboardButton("🚀 Run Cmd", callback_data="trm:open_custom"),
                InlineKeyboardButton("🛠 Services", callback_data="trm:services"),
            ],
        ]
        quick_apps = self.config.system.get("quick_apps", {})
        app_row: list[InlineKeyboardButton] = []
        for idx, app_name in enumerate(quick_apps.keys()):
            app_row.append(InlineKeyboardButton(f"▶️ {app_name[:16]}", callback_data=f"trm:app:{idx}"))
            if len(app_row) == 2:
                rows.append(app_row)
                app_row = []
        if app_row:
            rows.append(app_row)
        rows.append([InlineKeyboardButton("🏠 Main Menu", callback_data="menu:main")])
        return InlineKeyboardMarkup(rows)

    def _shell_kb(self, user_id: int) -> InlineKeyboardMarkup:
        shell_lbl = self._get_shell_type(user_id)
        list_lbl = "📂 dir" if IS_WINDOWS else "📂 ls"
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(list_lbl, callback_data="trm:pwd_ls"),
                    InlineKeyboardButton("🏠 cd ~", callback_data="trm:cd_home"),
                    InlineKeyboardButton(f"🔀 {shell_lbl}", callback_data="trm:switch_shell"),
                ],
                [
                    InlineKeyboardButton("❌ Exit", callback_data="trm:exit_shell"),
                    InlineKeyboardButton("🏠 Menu", callback_data="menu:main"),
                ],
            ]
        )

    @staticmethod
    def _dsk_kb() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("📸 Screenshot", callback_data="dsk:shot"),
                    InlineKeyboardButton("📷 Webcam", callback_data="dsk:cam"),
                ],
                [
                    InlineKeyboardButton("🔔 Notify", callback_data="dsk:notify"),
                    InlineKeyboardButton("🗣 Speak TTS", callback_data="dsk:say"),
                ],
                [
                    InlineKeyboardButton("📋 Get Clip", callback_data="dsk:clip_get"),
                    InlineKeyboardButton("📝 Set Clip", callback_data="dsk:clip_set"),
                ],
                [
                    InlineKeyboardButton("⌨️ Hotkeys", callback_data="dsk:hotkeys"),
                    InlineKeyboardButton("🏠 Menu", callback_data="menu:main"),
                ],
            ]
        )

    @staticmethod
    def _hotkeys_kb() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("⏯ Space", callback_data="hk:space"),
                    InlineKeyboardButton("↩️ Enter", callback_data="hk:enter"),
                    InlineKeyboardButton("⎋ Esc", callback_data="hk:escape"),
                ],
                [
                    InlineKeyboardButton("⬅️ Left", callback_data="hk:left"),
                    InlineKeyboardButton("➡️ Right", callback_data="hk:right"),
                    InlineKeyboardButton("🔄 Alt+Tab", callback_data="hk:alt+tab"),
                ],
                [
                    InlineKeyboardButton("❌ Alt+F4", callback_data="hk:alt+f4"),
                    InlineKeyboardButton("💾 Ctrl+S", callback_data="hk:ctrl+s"),
                    InlineKeyboardButton("⌨️ Custom", callback_data="hk:custom"),
                ],
                [
                    InlineKeyboardButton("🔙 Desktop", callback_data="menu:dsk"),
                    InlineKeyboardButton("🏠 Menu", callback_data="menu:main"),
                ],
            ]
        )

    def _cfg_kb(self) -> InlineKeyboardMarkup:
        rows = [
            [
                InlineKeyboardButton("📜 Logs", callback_data="cfg:logs"),
                InlineKeyboardButton("♻️ Reload", callback_data="cfg:reload"),
            ],
            [
                InlineKeyboardButton("🛡 Proxy", callback_data="cfg:proxy"),
                InlineKeyboardButton("ℹ️ Config", callback_data="cfg:info"),
            ],
        ]
        if self.auth.has_pin():
            rows.append([InlineKeyboardButton("🔐 Lock Session", callback_data="cfg:lock_pin")])
        rows.append([InlineKeyboardButton("🏠 Main Menu", callback_data="menu:main")])
        return InlineKeyboardMarkup(rows)

    # ------------------------------------------------------------------
    # File Browser, Item Actions, Picker & Upload Card Renderers
    # ------------------------------------------------------------------
    def _render_file_browser(self, user_id: int, page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
        cwd = self._get_browse_dir(user_id)
        entries, total, total_pages, err = files.list_directory(cwd, self.config.allowed_paths, page=page, page_size=8)
        self.user_browse_entries[user_id] = entries

        if err:
            kb = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("📥 Remote", callback_data="fil:remote"),
                        InlineKeyboardButton("🏠 Home", callback_data="fil:home"),
                    ],
                    [InlineKeyboardButton("🏠 Main Menu", callback_data="menu:main")],
                ]
            )
            return f"❌ {escape_html(err)}", kb

        up_target = self.user_upload_target.get(user_id) or self.config.upload_dir
        text_lines = [
            "📁 <b>File Manager</b>",
            f"📍 <code>{escape_html(cwd)}</code>",
            f"📥 Save target: <code>{escape_html(up_target)}</code>",
            f"Page {page + 1}/{total_pages} ({total} items)",
            "",
            "💡 Send any file or URL here to download with progress bar.",
        ]

        rows: list[list[InlineKeyboardButton]] = [
            [
                InlineKeyboardButton("📥 Remote", callback_data="fil:remote"),
                InlineKeyboardButton("⬇️ Downloads", callback_data="fil:downloads"),
            ],
            [
                InlineKeyboardButton("🖥 Desktop", callback_data="fil:desktop"),
                InlineKeyboardButton("🏠 Home", callback_data="fil:home"),
            ],
        ]

        for idx, item in enumerate(entries):
            if item.is_dir:
                rows.append(
                    [
                        InlineKeyboardButton(f"📁 {item.name[:22]}", callback_data=f"fil:open:{idx}"),
                        InlineKeyboardButton("⚙️", callback_data=f"fil:act:{idx}"),
                    ]
                )
            else:
                size_lbl = format_bytes(item.size)
                rows.append(
                    [
                        InlineKeyboardButton(f"📄 {item.name[:18]} ({size_lbl})", callback_data=f"fil:act:{idx}"),
                        InlineKeyboardButton("📤", callback_data=f"fil:get:{idx}"),
                    ]
                )

        nav_row: list[InlineKeyboardButton] = []
        if page > 0:
            nav_row.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"fil:pg:{page - 1}"))
        nav_row.append(InlineKeyboardButton("⬆️ Up", callback_data="fil:up"))
        nav_row.append(InlineKeyboardButton("➕ New", callback_data="fil:mkdir"))
        if page + 1 < total_pages:
            nav_row.append(InlineKeyboardButton("Next ➡️", callback_data=f"fil:pg:{page + 1}"))
        rows.append(nav_row)

        rows.append(
            [
                InlineKeyboardButton("📥 Save Here", callback_data="fil:set_up"),
                InlineKeyboardButton("🔗 Save URL", callback_data="fil:dl_url"),
            ]
        )
        rows.append(
            [
                InlineKeyboardButton("🔎 Search", callback_data="fil:search"),
                InlineKeyboardButton("🏠 Menu", callback_data="menu:main"),
            ]
        )
        return "\n".join(text_lines), InlineKeyboardMarkup(rows)

    def _render_item_actions(self, idx: int, entry: files.DirEntryInfo) -> tuple[str, InlineKeyboardMarkup]:
        info = files.describe_path(entry.path, self.config.allowed_paths)
        rows: list[list[InlineKeyboardButton]] = [
            [
                InlineKeyboardButton(
                    "📦 Zip & Send" if entry.is_dir else "📤 Send File",
                    callback_data=f"fil:get:{idx}",
                ),
                InlineKeyboardButton("📥 To Remote", callback_data=f"fil:mv_rem:{idx}"),
            ],
            [
                InlineKeyboardButton("✂️ Move...", callback_data=f"fil:mv:{idx}"),
                InlineKeyboardButton("📋 Copy...", callback_data=f"fil:cp:{idx}"),
            ],
            [
                InlineKeyboardButton("✏️ Rename", callback_data=f"fil:ren:{idx}"),
                InlineKeyboardButton("🚀 Open PC", callback_data=f"fil:run:{idx}"),
            ],
        ]
        lname = entry.name.lower()
        if not entry.is_dir and lname.endswith((".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")):
            rows.append([InlineKeyboardButton("📂 Extract Here", callback_data=f"fil:ext:{idx}")])
        if self.config.security.get("allow_file_delete", False):
            rows.append([InlineKeyboardButton("🗑 Delete", callback_data=f"fil:del:{idx}")])
        rows.append(
            [
                InlineKeyboardButton("🔙 Back", callback_data="menu:fil"),
                InlineKeyboardButton("🏠 Menu", callback_data="menu:main"),
            ]
        )
        return info, InlineKeyboardMarkup(rows)

    def _render_folder_picker(self, user_id: int, page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
        state = self.picker_state.get(user_id)
        if not state:
            return "⚠️ Folder selection expired.", self._back_main_kb("menu:fil")

        picker_dir: Path = state["dir"]
        mode = state["mode"]
        label = state.get("label", "Item")
        entries, _, total_pages, err = files.list_directory(picker_dir, self.config.allowed_paths, page=page, page_size=8)
        dir_entries = [e for e in entries if e.is_dir]
        state["entries"] = dir_entries

        action_word = {"move": "Move", "copy": "Copy", "upload": "Save"}.get(mode, "Select")
        if err:
            kb = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("📥 Remote", callback_data="pick:remote"),
                        InlineKeyboardButton("🏠 Home", callback_data="pick:home"),
                    ],
                    [InlineKeyboardButton("❌ Cancel", callback_data="pick:cancel")],
                ]
            )
            return f"❌ {escape_html(err)}", kb

        lines = [
            f"📂 <b>Destination ({action_word})</b>",
            f"📄 <b>{escape_html(label)}</b>",
            f"📍 <code>{escape_html(picker_dir)}</code>",
        ]
        rows: list[list[InlineKeyboardButton]] = [
            [InlineKeyboardButton(f"✅ {action_word} Here", callback_data="pick:confirm")],
            [
                InlineKeyboardButton("📥 Remote", callback_data="pick:remote"),
                InlineKeyboardButton("⬇️ Downloads", callback_data="pick:downloads"),
            ],
            [
                InlineKeyboardButton("🖥 Desktop", callback_data="pick:desktop"),
                InlineKeyboardButton("🏠 Home", callback_data="pick:home"),
            ],
        ]
        for idx, item in enumerate(dir_entries):
            rows.append([InlineKeyboardButton(f"📁 {item.name[:28]}", callback_data=f"pick:open:{idx}")])

        nav_row: list[InlineKeyboardButton] = []
        if page > 0:
            nav_row.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"pick:pg:{page - 1}"))
        nav_row.append(InlineKeyboardButton("⬆️ Up", callback_data="pick:up"))
        if page + 1 < total_pages:
            nav_row.append(InlineKeyboardButton("Next ➡️", callback_data=f"pick:pg:{page + 1}"))
        rows.append(nav_row)
        rows.append([InlineKeyboardButton("❌ Cancel", callback_data="pick:cancel")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    def _render_upload_card(self, user_id: int) -> tuple[str, InlineKeyboardMarkup]:
        pending = self.pending_uploads.get(user_id)
        if not pending:
            return "⚠️ Upload session expired.", self._back_main_kb("menu:fil")

        filename = str(pending["filename"])
        size = int(pending.get("file_size") or 0)
        dest_dir: Path = pending["dest_dir"]
        size_str = format_bytes(size) if size > 0 else "Unknown size"
        kind_lbl = "🔗 URL Download" if pending["kind"] == "url" else "📥 Incoming File"

        text = (
            f"<b>{kind_lbl}</b>\n\n"
            f"📄 <b>Name:</b> <code>{escape_html(filename)}</code>\n"
            f"📦 <b>Size:</b> {size_str}\n"
            f"📁 <b>Folder:</b> <code>{escape_html(dest_dir)}</code>\n\n"
            f"Choose rename/folder or tap Download Now."
        )
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("✅ Download", callback_data="upl:save"),
                    InlineKeyboardButton("✏️ Rename/Ext", callback_data="upl:rename"),
                ],
                [
                    InlineKeyboardButton("📥 Remote", callback_data="upl:dir:remote"),
                    InlineKeyboardButton("⬇️ Downloads", callback_data="upl:dir:downloads"),
                ],
                [
                    InlineKeyboardButton("📂 Current", callback_data="upl:dir:browse"),
                    InlineKeyboardButton("📁 Browse...", callback_data="upl:dir:pick"),
                ],
                [InlineKeyboardButton("❌ Cancel", callback_data="upl:cancel")],
            ]
        )
        return text, kb

    def _render_apps_launcher(
        self,
        user_id: int,
        page: int = 0,
        *,
        query: str = "",
        refresh: bool = False,
    ) -> tuple[str, InlineKeyboardMarkup]:
        if refresh or query or user_id not in self.user_apps_cache:
            self.user_apps_cache[user_id] = apps.discover_installed_apps(self.config, query=query)
        app_list = self.user_apps_cache[user_id]
        page_size = 8
        total = len(app_list)
        total_pages = max(1, (total + page_size - 1) // page_size)
        clamped_page = max(0, min(page, total_pages - 1))
        start = clamped_page * page_size
        slice_apps = app_list[start : start + page_size]

        title = "📱 <b>Installed Apps</b>" + (f" (<code>{escape_html(query)}</code>)" if query else "")
        lines = [title, f"Page {clamped_page + 1}/{total_pages} ({total} apps)", "Tap an app to launch:"]
        rows: list[list[InlineKeyboardButton]] = []
        row: list[InlineKeyboardButton] = []
        for offset, item in enumerate(slice_apps):
            global_idx = start + offset
            row.append(InlineKeyboardButton(f"▶️ {item.name[:16]}", callback_data=f"app:launch:{global_idx}"))
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)

        nav: list[InlineKeyboardButton] = []
        if clamped_page > 0:
            nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"app:list:{clamped_page - 1}"))
        nav.append(InlineKeyboardButton("🔎 Find", callback_data="app:search"))
        nav.append(InlineKeyboardButton("🔄", callback_data="app:refresh"))
        if clamped_page + 1 < total_pages:
            nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"app:list:{clamped_page + 1}"))
        rows.append(nav)
        rows.append(
            [
                InlineKeyboardButton("🛑 Running", callback_data="app:run:0"),
                InlineKeyboardButton("🔙 Back", callback_data="menu:trm"),
            ]
        )
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    def _render_running_apps(self, user_id: int, page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
        running = apps.list_running_apps()
        self.user_running_cache[user_id] = running
        page_size = 8
        total = len(running)
        total_pages = max(1, (total + page_size - 1) // page_size)
        clamped_page = max(0, min(page, total_pages - 1))
        start = clamped_page * page_size
        slice_apps = running[start : start + page_size]

        lines = [
            "🛑 <b>Running Apps</b>",
            f"Page {clamped_page + 1}/{total_pages} ({total} active)",
            "Tap ⚙️ for details or ❌ to close:",
        ]
        rows: list[list[InlineKeyboardButton]] = []
        for offset, item in enumerate(slice_apps):
            global_idx = start + offset
            label = f"{item.name[:18]} ({item.memory_mb:.0f}M)"
            rows.append(
                [
                    InlineKeyboardButton(f"⚙️ {label}", callback_data=f"app:inspect:{global_idx}"),
                    InlineKeyboardButton("❌", callback_data=f"app:close:{global_idx}"),
                ]
            )

        nav: list[InlineKeyboardButton] = []
        if clamped_page > 0:
            nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"app:run:{clamped_page - 1}"))
        nav.append(InlineKeyboardButton("🔄 Refresh", callback_data=f"app:run:{clamped_page}"))
        if clamped_page + 1 < total_pages:
            nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"app:run:{clamped_page + 1}"))
        rows.append(nav)
        rows.append(
            [
                InlineKeyboardButton("📱 Launch", callback_data="app:list:0"),
                InlineKeyboardButton("🔙 Back", callback_data="menu:trm"),
            ]
        )
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    def _render_proxy_status(self) -> tuple[str, InlineKeyboardMarkup]:
        if self.config.runtime_proxy_url:
            mode = f"🛡 Fallback (<code>{escape_html(self.config.runtime_proxy_url)}</code>)"
        elif self.config.proxy_url:
            mode = f"🔌 Proxy (<code>{escape_html(self.config.proxy_url)}</code>)"
        else:
            mode = "🌐 Direct / VPN"

        lines = ["🛡 <b>Proxy &amp; Connection</b>", "", f"• Mode: {mode}"]
        if self.proxy_manager is not None:
            lat = self.proxy_manager.last_working_latency_ms
            if lat is not None:
                lines.append(f"• Latency: <b>{lat:.0f} ms</b>")
            lines.append(f"• Verified Backups: <b>{len(self.proxy_manager._verified_pool)}</b>")
            lines.append(f"• Failed Skipped: <b>{len(self.proxy_manager._failed)}</b>")

        rows = [
            [InlineKeyboardButton("🔄 Switch Faster Proxy", callback_data="cfg:proxy_opt")],
            [
                InlineKeyboardButton("🔙 Back", callback_data="menu:cfg"),
                InlineKeyboardButton("🏠 Menu", callback_data="menu:main"),
            ],
        ]
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------
    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None:
            return
        self.user_input_mode.pop(user_id, None)
        await self._reply_long(update, self._main_menu_text(), reply_markup=self._main_menu_kb())

    async def cmd_help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None:
            return
        help_text = (
            "📖 <b>PC-Remote Command Reference</b>\n\n"
            "<b>System &amp; Monitoring:</b>\n"
            "• /start or /menu — Interactive control panel\n"
            "• /status — CPU, RAM, disk &amp; uptime overview\n"
            "• /temps — Temperatures, fans &amp; battery\n"
            "• /top — Top processes by CPU\n"
            "• /ps &lt;query&gt; — Search running processes\n"
            "• /kill &lt;PID&gt; — Terminate a process\n\n"
            "<b>Power &amp; Session:</b>\n"
            "• /lock | /unlock | /suspend | /reboot | /shutdown\n"
            "• /timer &lt;minutes&gt; — Schedule shutdown/reboot\n"
            "• /cancel_timer — Cancel active timer\n\n"
            "<b>Files, Downloads &amp; Terminal:</b>\n"
            "• /ls [path] — Browse directory (Move/Copy/Rename/Remote)\n"
            "• /get &lt;path&gt; — Download file or zipped directory\n"
            "• /dl &lt;url&gt; — Download URL to PC with live progress bar\n"
            "• /find &lt;pattern&gt; — Search files\n"
            "• /sh or /cmd &lt;cmd&gt; — Run terminal/CMD command\n"
            "• /apps | /running — Launch installed apps / close running apps\n"
            "• /open &lt;app_or_url&gt; — Launch app or URL on desktop\n"
            "• /svc &lt;name&gt; [start|stop|restart|status]\n\n"
            "<b>Audio, Network &amp; Desktop:</b>\n"
            "• /vol &lt;0-150&gt; | /mute | /playpause | /next | /prev\n"
            "• /net | /ping [host] | /wifi [on|off] | /bt [on|off]\n"
            "• /shot | /cam | /notify &lt;text&gt; | /clip | /setclip &lt;text&gt; | /say &lt;text&gt;\n"
            "• /logs | /reload | /pin &lt;code&gt; | /lockbot | /cancel"
        )
        await self._reply_long(update, help_text, reply_markup=self._back_main_kb())

    async def cmd_pin(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context, require_pin=False)
        if user_id is None:
            return
        if not self.auth.has_pin():
            await self._reply_long(update, "No PIN code is configured in config.json.")
            return
        code = " ".join(context.args).strip()
        if not code:
            self.user_input_mode[user_id] = "pin"
            await self._reply_long(update, "🔐 Please enter your PIN code:")
            return
        if self.auth.verify_pin(user_id, code):
            self.user_input_mode.pop(user_id, None)
            await self._reply_long(update, "✅ PIN verified!", reply_markup=self._main_menu_kb())
        else:
            await self._reply_long(update, "❌ Incorrect PIN.")

    async def cmd_lockbot(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None:
            return
        self.auth.lock_pin(user_id)
        await self._reply_long(update, "🔐 Bot session locked.")

    async def cmd_cancel_input(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context, require_pin=False)
        if user_id is None:
            return
        self.user_input_mode.pop(user_id, None)
        await self._reply_long(update, "✅ Input mode cancelled.", reply_markup=self._main_menu_kb())

    async def cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._authorize(update, context) is None:
            return
        report = await system.get_system_overview(self.config)
        await self._reply_long(update, report, reply_markup=self._sys_kb())

    async def cmd_temps(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._authorize(update, context) is None:
            return
        await self._reply_long(update, system.get_temperatures_and_fans(), reply_markup=self._sys_kb())

    async def cmd_top(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._authorize(update, context) is None:
            return
        report = await system.get_top_processes(sort_by="cpu")
        await self._reply_long(update, report, reply_markup=self._sys_kb())

    async def cmd_ps(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None:
            return
        query = " ".join(context.args).strip()
        if not query:
            self.user_input_mode[user_id] = "search_proc"
            await self._reply_long(update, "🔎 Enter the process name to search for:")
            return
        await self._reply_long(update, system.search_processes(query), reply_markup=self._sys_kb())

    async def cmd_kill(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None:
            return
        if not context.args or not context.args[0].isdigit():
            await self._reply_long(update, "Usage: <code>/kill PID</code>")
            return
        pid = int(context.args[0])
        force = len(context.args) > 1 and context.args[1] in ("-9", "force")

        async def _do_kill() -> tuple[bool, str]:
            return system.kill_process(pid, force=force)

        await self._request_confirmation(update, user_id, f"Terminate process PID {pid}", _do_kill)

    async def cmd_shell(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None:
            return
        cmd_str = " ".join(context.args).strip()
        if not cmd_str:
            self.user_input_mode[user_id] = "shell"
            cwd = self._get_cwd(user_id)
            shell_lbl = self._get_shell_type(user_id)
            await self._reply_long(
                update,
                f"💻 <b>Interactive Terminal Enabled</b> (<code>{escape_html(shell_lbl)}</code>)\n"
                f"📂 CWD: <code>{escape_html(cwd)}</code>\n\n"
                "Send any command to execute. Send /cancel or tap Exit below.",
                reply_markup=self._shell_kb(user_id),
            )
            return
        await self._run_and_send_shell(update, user_id, cmd_str)

    async def _run_and_send_shell(self, update: Update, user_id: int, cmd_str: str) -> None:
        cwd = self._get_cwd(user_id)
        prev_cwd = self.user_prev_cwd.get(user_id, cwd)
        shell_type = self._get_shell_type(user_id)
        rc, output, new_cwd = await terminal.execute_shell(
            cmd_str,
            cwd,
            self.config,
            shell_type=shell_type,
            prev_cwd=prev_cwd,
        )
        if new_cwd != cwd:
            self.user_prev_cwd[user_id] = cwd
        self.user_cwd[user_id] = new_cwd

        header = (
            f"💻 <b>Terminal</b> (<code>{escape_html(shell_type)}</code>) | Exit: <code>{rc}</code>\n"
            f"📂 <code>{escape_html(new_cwd)}</code>\n"
        )
        body = f'<pre><code class="language-Terminal">{escape_html(output[:3400])}</code></pre>'
        kb = self._shell_kb(user_id) if self.user_input_mode.get(user_id) == "shell" else None
        await self._reply_long(update, header + body, reply_markup=kb)

        if len(output) > 3400 and update.effective_message:
            bio = io.BytesIO(output.encode("utf-8", errors="replace"))
            bio.name = "terminal_output.txt"
            await update.effective_message.reply_document(
                document=bio,
                filename="terminal_output.txt",
                caption=f"📄 Full output ({len(output)} chars)",
            )

    async def cmd_open(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None:
            return
        target = " ".join(context.args).strip()
        if not target:
            self.user_input_mode[user_id] = "open_app"
            await self._reply_long(update, "🚀 Enter a command or URL (e.g. <code>xdg-open https://google.com</code>):")
            return
        _, msg = terminal.launch_app(target)
        await self._reply_long(update, msg, reply_markup=self._trm_kb(user_id))

    async def cmd_apps(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None:
            return
        query = " ".join(context.args).strip()
        text, kb = self._render_apps_launcher(user_id, page=0, query=query, refresh=True)
        await self._reply_long(update, text, reply_markup=kb)

    async def cmd_running(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None:
            return
        text, kb = self._render_running_apps(user_id, page=0)
        await self._reply_long(update, text, reply_markup=kb)

    async def cmd_service(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._authorize(update, context) is None:
            return
        if not context.args:
            await self._show_services_menu(update, edit=False)
            return
        svc = context.args[0]
        action = context.args[1] if len(context.args) > 1 else "status"
        _, msg = await terminal.control_service(svc, action)
        await self._reply_long(update, msg, reply_markup=self._back_main_kb("trm:services"))

    async def cmd_vol(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._authorize(update, context) is None:
            return
        if not context.args:
            await self._reply_long(update, await audio_media.get_audio_status(), reply_markup=self._aud_kb())
            return
        try:
            pct = int(context.args[0])
        except ValueError:
            await self._reply_long(update, "Please provide a valid integer between 0 and 150: <code>/vol 70</code>")
            return
        _, msg = await audio_media.set_volume(pct)
        await self._reply_long(update, msg, reply_markup=self._aud_kb())

    async def cmd_mute(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._authorize(update, context) is None:
            return
        _, msg = await audio_media.toggle_mute()
        await self._reply_long(update, msg, reply_markup=self._aud_kb())

    async def cmd_playpause(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._authorize(update, context) is None:
            return
        _, msg = await audio_media.media_control("PlayPause")
        await self._reply_long(update, msg, reply_markup=self._aud_kb())

    async def cmd_next(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._authorize(update, context) is None:
            return
        _, msg = await audio_media.media_control("Next")
        await self._reply_long(update, msg, reply_markup=self._aud_kb())

    async def cmd_prev(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._authorize(update, context) is None:
            return
        _, msg = await audio_media.media_control("Previous")
        await self._reply_long(update, msg, reply_markup=self._aud_kb())

    async def cmd_net(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._authorize(update, context) is None:
            return
        await self._reply_long(update, await network.get_network_overview(), reply_markup=self._net_kb())

    async def cmd_ping(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._authorize(update, context) is None:
            return
        host = " ".join(context.args).strip() or None
        await self._reply_long(update, await network.ping_hosts(self.config, host), reply_markup=self._net_kb())

    async def cmd_wifi(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._authorize(update, context) is None:
            return
        arg = context.args[0].lower() if context.args else ""
        if arg in ("on", "off"):
            _, msg = await network.wifi_toggle(arg == "on")
            await self._reply_long(update, msg, reply_markup=self._net_kb())
        else:
            await self._reply_long(update, await network.wifi_status(), reply_markup=self._net_kb())

    async def cmd_bt(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._authorize(update, context) is None:
            return
        arg = context.args[0].lower() if context.args else ""
        if arg in ("on", "off"):
            _, msg = await network.bluetooth_toggle(arg == "on")
            await self._reply_long(update, msg, reply_markup=self._net_kb())
        else:
            await self._reply_long(update, await network.bluetooth_status(), reply_markup=self._net_kb())

    async def cmd_ls(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None:
            return
        if context.args:
            target = Path(" ".join(context.args)).expanduser()
            if not target.is_absolute():
                target = (self._get_browse_dir(user_id) / target).resolve()
            if is_path_allowed(target, self.config.allowed_paths) and target.is_dir():
                self.user_browse_dir[user_id] = target
        text, kb = self._render_file_browser(user_id, page=0)
        await self._reply_long(update, text, reply_markup=kb)

    async def cmd_get(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None:
            return
        if not context.args:
            await self._reply_long(update, "Usage: <code>/get ~/file.txt</code>")
            return
        raw_path = Path(" ".join(context.args)).expanduser()
        if not raw_path.is_absolute():
            raw_path = (self._get_browse_dir(user_id) / raw_path).resolve()
        await self._send_path_to_user(update, raw_path)

    async def cmd_find(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None:
            return
        pattern = " ".join(context.args).strip()
        if not pattern:
            self.user_input_mode[user_id] = "search_file"
            await self._reply_long(update, "🔎 Enter the filename or search pattern:")
            return
        res = files.search_files(self._get_browse_dir(user_id), pattern, self.config.allowed_paths)
        await self._reply_long(update, res, reply_markup=self._back_main_kb("menu:fil"))

    async def cmd_dl(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None:
            return
        if not self.config.security.get("allow_file_upload", True):
            await self._reply_long(update, "⛔ File saving/upload is disabled in config.json.")
            return
        url = " ".join(context.args).strip()
        if not url:
            self.user_input_mode[user_id] = "dl_url"
            await self._reply_long(update, "🔗 Send a direct HTTP/HTTPS URL to download to the PC:")
            return
        self._prepare_url_upload(user_id, url)
        text, kb = self._render_upload_card(user_id)
        await self._reply_long(update, text, reply_markup=kb)

    async def cmd_shot(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._authorize(update, context) is None:
            return
        await self._handle_screenshot(update)

    async def cmd_cam(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._authorize(update, context) is None:
            return
        await self._handle_webcam(update)

    async def cmd_notify(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None:
            return
        text = " ".join(context.args).strip()
        if not text:
            self.user_input_mode[user_id] = "notify"
            await self._reply_long(update, "🔔 Enter notification text to display on desktop:")
            return
        _, msg = await desktop.send_desktop_notification("PC-Remote", text)
        await self._reply_long(update, msg, reply_markup=self._dsk_kb())

    async def cmd_clip(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._authorize(update, context) is None:
            return
        ok, content = await desktop.get_clipboard()
        msg = f"📋 <b>Clipboard Contents:</b>\n<pre>{escape_html(content[:3400])}</pre>" if ok else content
        await self._reply_long(update, msg, reply_markup=self._dsk_kb())

    async def cmd_setclip(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None:
            return
        text = " ".join(context.args).strip()
        if not text:
            self.user_input_mode[user_id] = "clip_set"
            await self._reply_long(update, "📝 Enter text to copy to system clipboard:")
            return
        _, msg = await desktop.set_clipboard(text)
        await self._reply_long(update, msg, reply_markup=self._dsk_kb())

    async def cmd_say(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None:
            return
        text = " ".join(context.args).strip()
        if not text:
            self.user_input_mode[user_id] = "say"
            await self._reply_long(update, "🗣 Enter text to speak aloud on system speakers:")
            return
        _, msg = await desktop.speak_text(text)
        await self._reply_long(update, msg, reply_markup=self._dsk_kb())

    async def cmd_lock(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._authorize(update, context) is None:
            return
        _, msg = await self.power.lock_screen()
        await self._reply_long(update, msg, reply_markup=self._pwr_kb())

    async def cmd_unlock(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._authorize(update, context) is None:
            return
        _, msg = await self.power.unlock_screen()
        await self._reply_long(update, msg, reply_markup=self._pwr_kb())

    async def cmd_suspend(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None:
            return
        if not self.config.security.get("allow_power_actions", True):
            await self._reply_long(update, "⛔ Power actions are disabled in config.json.")
            return
        await self._request_confirmation(update, user_id, "Sleep / Suspend system", self.power.suspend)

    async def cmd_reboot(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None:
            return
        if not self.config.security.get("allow_power_actions", True):
            await self._reply_long(update, "⛔ Power actions are disabled in config.json.")
            return
        await self._request_confirmation(update, user_id, "Reboot system", self.power.reboot)

    async def cmd_shutdown(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None:
            return
        if not self.config.security.get("allow_power_actions", True):
            await self._reply_long(update, "⛔ Power actions are disabled in config.json.")
            return
        await self._request_confirmation(update, user_id, "Shut down system", self.power.shutdown)

    async def cmd_timer(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None:
            return
        if not self.config.security.get("allow_power_actions", True):
            await self._reply_long(update, "⛔ Power actions are disabled in config.json.")
            return
        if not context.args or not context.args[0].isdigit():
            await self._reply_long(update, self.power.get_schedule_status() + "\n\nSchedule timer: <code>/timer 30</code>")
            return
        mins = int(context.args[0])
        action = context.args[1] if len(context.args) > 1 and context.args[1] in ("shutdown", "reboot") else "shutdown"
        msg = self.power.schedule_action(
            action,
            mins,
            lambda txt: context.bot.send_message(chat_id=self.config.admin_chat_id, text=txt, parse_mode=ParseMode.HTML),
        )
        await self._reply_long(update, msg, reply_markup=self._pwr_kb())

    async def cmd_cancel_timer(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._authorize(update, context) is None:
            return
        cancelled = self.power.cancel_schedule()
        msg = "✅ Power timer cancelled." if cancelled else "No active timer found."
        await self._reply_long(update, msg, reply_markup=self._pwr_kb())

    async def cmd_logs(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._authorize(update, context) is None:
            return
        log_file = Path(self.config.logging_cfg.get("file", "logs/pc_remote.log"))
        if not log_file.is_absolute():
            log_file = (self.base_dir / log_file).resolve()
        tail = read_tail_lines(log_file, lines=35)
        await self._reply_long(update, f"📜 <b>Recent Logs:</b>\n<pre>{escape_html(tail[-3400:])}</pre>", reply_markup=self._cfg_kb())

    async def cmd_reload(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._authorize(update, context) is None:
            return
        try:
            self.config.reload()
            await self._reply_long(update, "✅ <code>config.json</code> reloaded successfully.", reply_markup=self._cfg_kb())
        except Exception as exc:
            await self._reply_long(update, f"❌ Failed to reload config.json:\n<code>{escape_html(exc)}</code>", reply_markup=self._cfg_kb())

    # ------------------------------------------------------------------
    # Helper Flows (Media / File Transfer / Services)
    # ------------------------------------------------------------------
    async def _send_path_to_user(self, update: Update, target: Path) -> None:
        if not self.config.security.get("allow_file_download", True):
            await self._reply_long(update, "⛔ File download is disabled in config.json.")
            return

        max_mb = float(self.config.files.get("max_download_size_mb", 48))
        path_to_send, is_temp, err = await files.prepare_download(target, self.config.allowed_paths, max_mb)
        if err or path_to_send is None:
            await self._reply_long(update, f"❌ {escape_html(err or 'Error')}")
            return

        try:
            if update.effective_message:
                with path_to_send.open("rb") as fh:
                    await update.effective_message.reply_document(
                        document=fh,
                        filename=path_to_send.name,
                        caption=f"📄 <code>{escape_html(target)}</code>",
                        parse_mode=ParseMode.HTML,
                    )
        finally:
            if is_temp:
                shutil.rmtree(path_to_send.parent, ignore_errors=True)

    async def _handle_screenshot(self, update: Update) -> None:
        shot_path, err = await desktop.take_screenshot()
        if err or shot_path is None:
            await self._reply_long(update, f"❌ {err or 'Screenshot failed'}", reply_markup=self._dsk_kb())
            return
        try:
            if update.effective_message:
                with shot_path.open("rb") as fh:
                    await update.effective_message.reply_photo(
                        photo=fh,
                        caption=f"📸 Screenshot ({datetime.datetime.now().strftime('%H:%M:%S')})",
                    )
        finally:
            shot_path.unlink(missing_ok=True)

    async def _handle_webcam(self, update: Update) -> None:
        cam_path, err = await desktop.capture_webcam()
        if err or cam_path is None:
            await self._reply_long(update, f"{err or 'Webcam capture failed'}", reply_markup=self._dsk_kb())
            return
        try:
            if update.effective_message:
                with cam_path.open("rb") as fh:
                    await update.effective_message.reply_photo(
                        photo=fh,
                        caption=f"📷 Webcam Photo ({datetime.datetime.now().strftime('%H:%M:%S')})",
                    )
        finally:
            cam_path.unlink(missing_ok=True)

    async def _show_services_menu(self, update: Update, *, edit: bool) -> None:
        svcs = list(self.config.system.get("managed_services", []))
        statuses = await terminal.get_services_status(svcs)
        lines = ["🛠 <b>Systemd Services Manager</b>", ""]
        rows: list[list[InlineKeyboardButton]] = []
        for idx, (svc, state) in enumerate(statuses):
            icon = "🟢" if state == "active" else "🔴"
            lines.append(f"{icon} <code>{escape_html(svc)}</code>: <b>{escape_html(state)}</b>")
            rows.append(
                [
                    InlineKeyboardButton(f"ℹ️ {svc}", callback_data=f"svc:status:{idx}"),
                    InlineKeyboardButton("▶️", callback_data=f"svc:start:{idx}"),
                    InlineKeyboardButton("⏹", callback_data=f"svc:stop:{idx}"),
                    InlineKeyboardButton("🔄", callback_data=f"svc:restart:{idx}"),
                ]
            )
        rows.append([InlineKeyboardButton("🔙 Back", callback_data="menu:trm"), InlineKeyboardButton("🏠 Main Menu", callback_data="menu:main")])
        await self._reply_long(update, "\n".join(lines), reply_markup=InlineKeyboardMarkup(rows), edit=edit)

    def _prepare_url_upload(self, user_id: int, url: str) -> None:
        parsed_name = Path(urlsplit(url).path).name or f"download_{int(time.time())}"
        self.pending_uploads[user_id] = {
            "kind": "url",
            "url": url.strip(),
            "file_id": "",
            "filename": parsed_name,
            "file_size": 0,
            "dest_dir": self._get_default_upload_dir(user_id),
        }

    @staticmethod
    def _format_download_progress(
        filename: str,
        dest_dir: Path,
        downloaded: int,
        total: int,
        elapsed: float,
    ) -> str:
        speed = downloaded / max(0.001, elapsed)
        if total > 0:
            pct = min(100.0, (downloaded / total) * 100.0)
            bar = make_progress_bar(pct, width=12)
            rem_bytes = max(0, total - downloaded)
            eta_str = format_duration(rem_bytes / speed) if speed > 1 else "calculating..."
            pct_line = f"<code>[{bar}]</code> <b>{pct:.1f}%</b>"
            size_line = f"📦 <b>{format_bytes(downloaded)}</b> / {format_bytes(total)}"
            eta_line = f"⏳ Remaining: <b>~{eta_str}</b>"
        else:
            pct_line = "<code>[████░░░░░░░░]</code> Downloading..."
            size_line = f"📦 Downloaded: <b>{format_bytes(downloaded)}</b>"
            eta_line = "⏳ Remaining: <b>calculating...</b>"

        return (
            f"⬇️ <b>Downloading to PC...</b>\n"
            f"📄 File: <code>{escape_html(filename)}</code>\n"
            f"📁 Folder: <code>{escape_html(dest_dir)}</code>\n\n"
            f"{pct_line}\n"
            f"{size_line}\n"
            f"⚡ Speed: <b>{format_bytes(speed)}/s</b>\n"
            f"{eta_line}"
        )

    async def _start_download_with_progress(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
        user_id: int,
    ) -> None:
        pending = self.pending_uploads.pop(user_id, None)
        if not pending or not update.effective_message:
            await self._reply_long(update, "⚠️ Upload session expired.", reply_markup=self._back_main_kb("menu:fil"))
            return

        dest_dir: Path = pending["dest_dir"]
        if not is_path_allowed(dest_dir, self.config.allowed_paths):
            dest_dir = self._get_remote_dir()
        dest_dir.mkdir(parents=True, exist_ok=True)

        filename = str(pending["filename"])
        dest_path = files.unique_dest_path(dest_dir, filename)
        expected_size = int(pending.get("file_size") or 0)

        dl_token = secrets.token_hex(4)
        cancel_event = asyncio.Event()
        self.active_downloads[dl_token] = cancel_event
        cancel_kb = InlineKeyboardMarkup(
            [[InlineKeyboardButton("❌ Cancel Download", callback_data=f"dlcancel:{dl_token}")]]
        )

        status_msg = await update.effective_message.reply_text(
            self._format_download_progress(dest_path.name, dest_dir, 0, expected_size, 0.1),
            parse_mode=ParseMode.HTML,
            reply_markup=cancel_kb,
        )

        async def _safe_edit(text: str, reply_markup: InlineKeyboardMarkup | None = None) -> None:
            try:
                await status_msg.edit_text(
                    text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                    disable_web_page_preview=True,
                )
            except RetryAfter as exc:
                await asyncio.sleep(float(exc.retry_after) + 0.2)
            except BadRequest:
                pass

        async def _run_download() -> None:
            last_edit_ts = 0.0
            last_pct = -1.0
            started = time.monotonic()

            async def _on_progress(downloaded: int, total: int, elapsed: float) -> None:
                nonlocal last_edit_ts, last_pct
                now = time.monotonic()
                pct = (downloaded / total * 100.0) if total > 0 else 0.0
                if (now - last_edit_ts) < 1.2 and (pct - last_pct) < 10.0 and downloaded < total:
                    return
                last_edit_ts = now
                last_pct = pct
                await _safe_edit(
                    self._format_download_progress(dest_path.name, dest_dir, downloaded, total, elapsed),
                    reply_markup=cancel_kb,
                )

            try:
                if pending["kind"] == "tg":
                    tg_file = await context.bot.get_file(str(pending["file_id"]))
                    tg_path = getattr(tg_file, "file_path", None)
                    if tg_path:
                        dl_url = (
                            tg_path
                            if str(tg_path).startswith(("http://", "https://"))
                            else f"https://api.telegram.org/file/bot{self.config.bot_token}/{str(tg_path).lstrip('/')}"
                        )
                        proxy = self.config.effective_proxy_url or None
                        ok, written, err = await files.stream_download_url(
                            dl_url,
                            dest_path,
                            proxy_url=proxy,
                            expected_size=expected_size,
                            progress_cb=_on_progress,
                            cancel_event=cancel_event,
                        )
                    else:
                        await tg_file.download_to_drive(custom_path=str(dest_path))
                        ok = dest_path.exists()
                        written = dest_path.stat().st_size if ok else 0
                        err = None if ok else "Download failed"
                else:
                    ok, written, err = await files.stream_download_url(
                        str(pending["url"]),
                        dest_path,
                        proxy_url=self.config.effective_proxy_url or None,
                        expected_size=expected_size,
                        progress_cb=_on_progress,
                        cancel_event=cancel_event,
                    )

                elapsed_total = max(0.1, time.monotonic() - started)
                if ok:
                    self.user_browse_dir[user_id] = dest_dir
                    done_kb = InlineKeyboardMarkup(
                        [
                            [
                                InlineKeyboardButton("📁 Open Folder", callback_data="menu:fil"),
                                InlineKeyboardButton("🏠 Main Menu", callback_data="menu:main"),
                            ]
                        ]
                    )
                    await _safe_edit(
                        f"✅ <b>File saved successfully!</b>\n\n"
                        f"📄 Name: <code>{escape_html(dest_path.name)}</code>\n"
                        f"📦 Size: <b>{format_bytes(written)}</b>\n"
                        f"⏱ Time: <b>{format_duration(elapsed_total)}</b>\n"
                        f"📍 Path: <code>{escape_html(dest_path)}</code>",
                        reply_markup=done_kb,
                    )
                else:
                    await _safe_edit(
                        f"❌ <b>Download failed:</b>\n<code>{escape_html(err or 'Unknown error')}</code>",
                        reply_markup=self._back_main_kb("menu:fil"),
                    )
            except BadRequest as exc:
                msg_text = str(exc)
                if "File is too big" in msg_text:
                    msg_text = (
                        "Telegram Bot API limits direct file downloads to 20 MB.\n"
                        "Use /dl <direct_url> or File Manager -> 🔗 Download URL for larger files!"
                    )
                await _safe_edit(f"❌ {escape_html(msg_text)}", reply_markup=self._back_main_kb("menu:fil"))
            except Exception as exc:
                await _safe_edit(
                    f"❌ <b>Download error:</b>\n<code>{escape_html(exc)}</code>",
                    reply_markup=self._back_main_kb("menu:fil"),
                )
            finally:
                self.active_downloads.pop(dl_token, None)

        asyncio.create_task(_run_download())

    # ------------------------------------------------------------------
    # Callback Query Router
    # ------------------------------------------------------------------
    async def on_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None:
            return
        user_id = await self._authorize(update, context)
        if user_id is None:
            return

        data = query.data or ""
        await query.answer()

        # Confirmation buttons
        if data.startswith("cfm:"):
            _, choice, token = data.split(":", 2)
            if choice == "n":
                self.auth.cancel_confirmation(token, user_id)
                await self._reply_long(update, "❌ Action cancelled.", reply_markup=self._main_menu_kb(), edit=True)
                return
            pending = self.auth.pop_confirmation(token, user_id)
            if pending is None:
                await self._reply_long(update, "⏳ Confirmation token expired.", reply_markup=self._main_menu_kb(), edit=True)
                return
            _, msg = await pending.callback()
            await self._reply_long(update, msg, reply_markup=self._main_menu_kb(), edit=True)
            return

        # Menu navigation
        if data == "menu:main":
            self.user_input_mode.pop(user_id, None)
            await self._reply_long(update, self._main_menu_text(), reply_markup=self._main_menu_kb(), edit=True)
            return
        if data == "menu:sys":
            await self._reply_long(update, "📊 <b>System Monitoring &amp; Processes</b>", reply_markup=self._sys_kb(), edit=True)
            return
        if data == "menu:pwr":
            status = self.power.get_schedule_status()
            await self._reply_long(update, f"⚡ <b>Power &amp; Session Management</b>\n\n{status}", reply_markup=self._pwr_kb(), edit=True)
            return
        if data == "menu:aud":
            await self._reply_long(update, await audio_media.get_audio_status(), reply_markup=self._aud_kb(), edit=True)
            return
        if data == "menu:net":
            await self._reply_long(update, "🌐 <b>Network, Wi-Fi &amp; Bluetooth</b>", reply_markup=self._net_kb(), edit=True)
            return
        if data == "menu:fil":
            text, kb = self._render_file_browser(user_id, page=0)
            await self._reply_long(update, text, reply_markup=kb, edit=True)
            return
        if data == "menu:trm":
            await self._reply_long(
                update,
                "💻 <b>Terminal, Apps &amp; Services</b>",
                reply_markup=self._trm_kb(user_id),
                edit=True,
            )
            return
        if data == "menu:dsk":
            await self._reply_long(update, "🖥 <b>Desktop Interaction Tools</b>", reply_markup=self._dsk_kb(), edit=True)
            return
        if data == "menu:cfg":
            await self._reply_long(update, "⚙️ <b>Configuration &amp; Logs</b>", reply_markup=self._cfg_kb(), edit=True)
            return

        # Cancel active download
        if data.startswith("dlcancel:"):
            token = data.split(":", 1)[1]
            ev = self.active_downloads.get(token)
            if ev:
                ev.set()
            return

        # System section
        if data == "sys:overview":
            await self._reply_long(update, await system.get_system_overview(self.config), reply_markup=self._sys_kb(), edit=True)
            return
        if data == "sys:temps":
            await self._reply_long(update, system.get_temperatures_and_fans(), reply_markup=self._sys_kb(), edit=True)
            return
        if data == "sys:top_cpu":
            await self._reply_long(update, await system.get_top_processes("cpu"), reply_markup=self._sys_kb(), edit=True)
            return
        if data == "sys:top_mem":
            await self._reply_long(update, await system.get_top_processes("memory"), reply_markup=self._sys_kb(), edit=True)
            return
        if data == "sys:search":
            self.user_input_mode[user_id] = "search_proc"
            await self._reply_long(update, "🔎 Enter the process name to search for (or /cancel):", edit=True)
            return
        if data == "sys:kill_pid":
            self.user_input_mode[user_id] = "kill_pid"
            await self._reply_long(update, "💀 Enter the numeric PID to terminate (or /cancel):", edit=True)
            return

        # Power section
        if data.startswith("pwr:"):
            act = data.split(":", 1)[1]
            if act == "lock":
                _, msg = await self.power.lock_screen()
                await self._reply_long(update, msg, reply_markup=self._pwr_kb(), edit=True)
            elif act == "unlock":
                _, msg = await self.power.unlock_screen()
                await self._reply_long(update, msg, reply_markup=self._pwr_kb(), edit=True)
            elif act in ("suspend", "hibernate", "reboot", "shutdown"):
                if not self.config.security.get("allow_power_actions", True):
                    await self._reply_long(update, "⛔ Power actions are disabled in config.json.", reply_markup=self._pwr_kb(), edit=True)
                    return
                fn_map = {
                    "suspend": ("Sleep / Suspend system", self.power.suspend),
                    "hibernate": ("Hibernate system", self.power.hibernate),
                    "reboot": ("Reboot system", self.power.reboot),
                    "shutdown": ("Shut down system", self.power.shutdown),
                }
                lbl, fn = fn_map[act]
                await self._request_confirmation(update, user_id, lbl, fn)
            elif act in ("t_15", "t_30"):
                mins = 15 if act == "t_15" else 30
                msg = self.power.schedule_action(
                    "shutdown",
                    mins,
                    lambda txt: context.bot.send_message(chat_id=self.config.admin_chat_id, text=txt, parse_mode=ParseMode.HTML),
                )
                await self._reply_long(update, msg, reply_markup=self._pwr_kb(), edit=True)
            elif act == "t_custom":
                self.user_input_mode[user_id] = "power_timer"
                await self._reply_long(update, "⏰ Enter shutdown delay in minutes (e.g. <code>45</code>):", edit=True)
            elif act == "t_cancel":
                ok = self.power.cancel_schedule()
                await self._reply_long(update, "✅ Power timer cancelled." if ok else "No active timer found.", reply_markup=self._pwr_kb(), edit=True)
            elif act == "profile":
                txt = await self.power.get_power_profile()
                kb = InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton("🚀 Performance", callback_data="prof:performance"),
                            InlineKeyboardButton("⚖️ Balanced", callback_data="prof:balanced"),
                            InlineKeyboardButton("🍃 Power Saver", callback_data="prof:power-saver"),
                        ],
                        [InlineKeyboardButton("🔙 Back", callback_data="menu:pwr")],
                    ]
                )
                await self._reply_long(update, txt, reply_markup=kb, edit=True)
            return

        if data.startswith("prof:"):
            prof = data.split(":", 1)[1]
            _, msg = await self.power.set_power_profile(prof)
            await self._reply_long(update, msg, reply_markup=self._pwr_kb(), edit=True)
            return

        # Audio & Media
        if data.startswith("aud:"):
            act = data.split(":", 1)[1]
            if act == "status":
                msg = await audio_media.get_audio_status()
            elif act == "up":
                _, msg = await audio_media.adjust_volume(10)
            elif act == "down":
                _, msg = await audio_media.adjust_volume(-10)
            elif act == "mute":
                _, msg = await audio_media.toggle_mute()
            elif act == "mic_mute":
                _, msg = await audio_media.toggle_mic_mute()
            elif act == "custom":
                self.user_input_mode[user_id] = "custom_vol"
                await self._reply_long(update, "🎚 Enter volume percentage (0 to 150):", edit=True)
                return
            else:
                msg = "Invalid action"
            await self._reply_long(update, msg, reply_markup=self._aud_kb(), edit=True)
            return

        if data.startswith("med:"):
            act = data.split(":", 1)[1]
            if act == "now":
                msg = await audio_media.get_now_playing()
            else:
                _, msg = await audio_media.media_control(act)
            await self._reply_long(update, msg, reply_markup=self._aud_kb(), edit=True)
            return

        # Network
        if data.startswith("net:"):
            act = data.split(":", 1)[1]
            if act == "overview":
                msg = await network.get_network_overview()
            elif act == "ports":
                msg = await network.get_listening_ports()
            elif act == "ping":
                msg = await network.ping_hosts(self.config)
            elif act == "ping_custom":
                self.user_input_mode[user_id] = "ping_host"
                await self._reply_long(update, "📡 Enter an IP or hostname to ping (e.g. <code>google.com</code>):", edit=True)
                return
            elif act == "wifi":
                msg = await network.wifi_status()
            elif act == "wifi_on":
                _, msg = await network.wifi_toggle(True)
            elif act == "wifi_off":
                _, msg = await network.wifi_toggle(False)
            elif act == "bt":
                msg = await network.bluetooth_status()
            elif act == "bt_on":
                _, msg = await network.bluetooth_toggle(True)
            elif act == "bt_off":
                _, msg = await network.bluetooth_toggle(False)
            else:
                msg = "Invalid action"
            await self._reply_long(update, msg, reply_markup=self._net_kb(), edit=True)
            return

        # File Browser
        if data.startswith("fil:"):
            parts = data.split(":")
            act = parts[1]
            if act == "home":
                self.user_browse_dir[user_id] = self.config.default_browse_dir
                text, kb = self._render_file_browser(user_id, page=0)
                await self._reply_long(update, text, reply_markup=kb, edit=True)
            elif act == "remote":
                self.user_browse_dir[user_id] = self._get_remote_dir()
                text, kb = self._render_file_browser(user_id, page=0)
                await self._reply_long(update, text, reply_markup=kb, edit=True)
            elif act == "downloads":
                self.user_browse_dir[user_id] = self._get_downloads_dir()
                text, kb = self._render_file_browser(user_id, page=0)
                await self._reply_long(update, text, reply_markup=kb, edit=True)
            elif act == "desktop":
                self.user_browse_dir[user_id] = self._get_desktop_dir()
                text, kb = self._render_file_browser(user_id, page=0)
                await self._reply_long(update, text, reply_markup=kb, edit=True)
            elif act == "up":
                cur = self._get_browse_dir(user_id)
                parent = cur.parent
                if is_path_allowed(parent, self.config.allowed_paths):
                    self.user_browse_dir[user_id] = parent
                text, kb = self._render_file_browser(user_id, page=0)
                await self._reply_long(update, text, reply_markup=kb, edit=True)
            elif act == "pg":
                page = int(parts[2])
                text, kb = self._render_file_browser(user_id, page=page)
                await self._reply_long(update, text, reply_markup=kb, edit=True)
            elif act == "search":
                self.user_input_mode[user_id] = "search_file"
                await self._reply_long(update, "🔎 Enter filename or pattern to search:", edit=True)
            elif act == "mkdir":
                self.user_input_mode[user_id] = "mkdir"
                await self._reply_long(update, "➕ Enter new folder name (or /cancel):", edit=True)
            elif act == "set_up":
                cur = self._get_browse_dir(user_id)
                self.user_upload_target[user_id] = cur
                text, kb = self._render_file_browser(user_id, page=0)
                await self._reply_long(update, f"✅ Upload target updated.\n\n{text}", reply_markup=kb, edit=True)
            elif act == "dl_url":
                self.user_upload_target[user_id] = self._get_browse_dir(user_id)
                self.user_input_mode[user_id] = "dl_url"
                await self._reply_long(update, "🔗 Paste a direct HTTP/HTTPS file URL to download:", edit=True)
            elif act in ("open", "act", "get", "del", "mv_rem", "mv", "cp", "ren", "ext", "run"):
                idx = int(parts[2])
                entries = self.user_browse_entries.get(user_id, [])
                if idx < 0 or idx >= len(entries):
                    await self._reply_long(update, "⚠️ Directory listing expired. Please reopen File Manager.", reply_markup=self._back_main_kb("menu:fil"), edit=True)
                    return
                entry = entries[idx]
                if act == "open" and entry.is_dir:
                    self.user_browse_dir[user_id] = entry.path
                    text, kb = self._render_file_browser(user_id, page=0)
                    await self._reply_long(update, text, reply_markup=kb, edit=True)
                elif act == "act":
                    text, kb = self._render_item_actions(idx, entry)
                    await self._reply_long(update, text, reply_markup=kb, edit=True)
                elif act == "get":
                    await self._send_path_to_user(update, entry.path)
                elif act == "mv_rem":
                    remote_dir = self._get_remote_dir()
                    _, msg, _ = files.move_path(entry.path, remote_dir, self.config.allowed_paths)
                    await self._reply_long(update, msg, reply_markup=self._back_main_kb("menu:fil"), edit=True)
                elif act in ("mv", "cp"):
                    op = "move" if act == "mv" else "copy"
                    self.pending_file_action[user_id] = {"op": op, "path": entry.path}
                    self.picker_state[user_id] = {
                        "mode": op,
                        "dir": self._get_browse_dir(user_id),
                        "label": entry.name,
                        "entries": [],
                    }
                    text, kb = self._render_folder_picker(user_id, page=0)
                    await self._reply_long(update, text, reply_markup=kb, edit=True)
                elif act == "ren":
                    self.pending_file_action[user_id] = {"op": "rename", "path": entry.path}
                    self.user_input_mode[user_id] = "rename_item"
                    await self._reply_long(
                        update,
                        f"✏️ <b>Rename:</b> <code>{escape_html(entry.name)}</code>\n\n"
                        "Send the new name (e.g. <code>report.pdf</code> or <code>.mkv</code> to change format only):",
                        edit=True,
                    )
                elif act == "ext":
                    _, msg = await files.extract_archive(entry.path, self.config.allowed_paths)
                    await self._reply_long(update, msg, reply_markup=self._back_main_kb("menu:fil"), edit=True)
                elif act == "run":
                    _, msg = terminal.launch_app(str(entry.path))
                    await self._reply_long(update, msg, reply_markup=self._back_main_kb("menu:fil"), edit=True)
                elif act == "del":
                    if not self.config.security.get("allow_file_delete", False):
                        await self._reply_long(update, "⛔ File deletion is disabled in config.json.")
                        return

                    async def _do_del() -> tuple[bool, str]:
                        return files.delete_path(entry.path, self.config.allowed_paths)

                    await self._request_confirmation(update, user_id, f"Delete {entry.path.name}", _do_del)
            return

        # Destination Folder Picker (Move / Copy / Upload)
        if data.startswith("pick:"):
            state = self.picker_state.get(user_id)
            if not state:
                await self._reply_long(update, "⚠️ Selection expired.", reply_markup=self._back_main_kb("menu:fil"), edit=True)
                return
            parts = data.split(":")
            act = parts[1]
            if act == "remote":
                state["dir"] = self._get_remote_dir()
                text, kb = self._render_folder_picker(user_id, page=0)
                await self._reply_long(update, text, reply_markup=kb, edit=True)
            elif act == "downloads":
                state["dir"] = self._get_downloads_dir()
                text, kb = self._render_folder_picker(user_id, page=0)
                await self._reply_long(update, text, reply_markup=kb, edit=True)
            elif act == "desktop":
                state["dir"] = self._get_desktop_dir()
                text, kb = self._render_folder_picker(user_id, page=0)
                await self._reply_long(update, text, reply_markup=kb, edit=True)
            elif act == "home":
                state["dir"] = self.config.default_browse_dir
                text, kb = self._render_folder_picker(user_id, page=0)
                await self._reply_long(update, text, reply_markup=kb, edit=True)
            elif act == "up":
                parent = Path(state["dir"]).parent
                if is_path_allowed(parent, self.config.allowed_paths):
                    state["dir"] = parent
                text, kb = self._render_folder_picker(user_id, page=0)
                await self._reply_long(update, text, reply_markup=kb, edit=True)
            elif act == "pg":
                text, kb = self._render_folder_picker(user_id, page=int(parts[2]))
                await self._reply_long(update, text, reply_markup=kb, edit=True)
            elif act == "open":
                idx = int(parts[2])
                dir_entries = state.get("entries", [])
                if 0 <= idx < len(dir_entries):
                    state["dir"] = dir_entries[idx].path
                text, kb = self._render_folder_picker(user_id, page=0)
                await self._reply_long(update, text, reply_markup=kb, edit=True)
            elif act == "cancel":
                mode = state["mode"]
                self.picker_state.pop(user_id, None)
                if mode == "upload" and user_id in self.pending_uploads:
                    text, kb = self._render_upload_card(user_id)
                else:
                    text, kb = self._render_file_browser(user_id, page=0)
                await self._reply_long(update, text, reply_markup=kb, edit=True)
            elif act == "confirm":
                dest_dir: Path = state["dir"]
                mode = state["mode"]
                self.picker_state.pop(user_id, None)
                if mode == "upload":
                    pending = self.pending_uploads.get(user_id)
                    if pending:
                        pending["dest_dir"] = dest_dir
                        self.user_upload_target[user_id] = dest_dir
                        text, kb = self._render_upload_card(user_id)
                        await self._reply_long(update, text, reply_markup=kb, edit=True)
                    else:
                        await self._reply_long(update, "⚠️ Upload expired.", reply_markup=self._back_main_kb("menu:fil"), edit=True)
                else:
                    pending_op = self.pending_file_action.pop(user_id, None)
                    if not pending_op:
                        await self._reply_long(update, "⚠️ File action expired.", reply_markup=self._back_main_kb("menu:fil"), edit=True)
                        return
                    src_path: Path = pending_op["path"]
                    if mode == "move":
                        ok, msg, _ = files.move_path(src_path, dest_dir, self.config.allowed_paths)
                    else:
                        ok, msg, _ = files.copy_path(src_path, dest_dir, self.config.allowed_paths)
                    if ok:
                        self.user_browse_dir[user_id] = dest_dir
                    await self._reply_long(update, msg, reply_markup=self._back_main_kb("menu:fil"), edit=True)
            return

        # Incoming Upload / URL Download Options
        if data.startswith("upl:"):
            if user_id not in self.pending_uploads:
                await self._reply_long(update, "⚠️ Upload session expired.", reply_markup=self._back_main_kb("menu:fil"), edit=True)
                return
            if data == "upl:save":
                await self._reply_long(update, "🚀 Starting download...", edit=True)
                await self._start_download_with_progress(update, context, user_id)
            elif data == "upl:rename":
                cur_name = self.pending_uploads[user_id]["filename"]
                self.user_input_mode[user_id] = "rename_upload"
                await self._reply_long(
                    update,
                    f"✏️ <b>Rename / Change Format</b>\nCurrent: <code>{escape_html(cur_name)}</code>\n\n"
                    "Send:\n"
                    "• Full name &amp; format: <code>movie.mkv</code>\n"
                    "• Name only (keeps format): <code>movie</code>\n"
                    "• Format only (starts with dot): <code>.mp3</code>",
                    edit=True,
                )
            elif data == "upl:dir:remote":
                self.pending_uploads[user_id]["dest_dir"] = self._get_remote_dir()
                text, kb = self._render_upload_card(user_id)
                await self._reply_long(update, text, reply_markup=kb, edit=True)
            elif data == "upl:dir:downloads":
                self.pending_uploads[user_id]["dest_dir"] = self._get_downloads_dir()
                text, kb = self._render_upload_card(user_id)
                await self._reply_long(update, text, reply_markup=kb, edit=True)
            elif data == "upl:dir:browse":
                self.pending_uploads[user_id]["dest_dir"] = self._get_browse_dir(user_id)
                text, kb = self._render_upload_card(user_id)
                await self._reply_long(update, text, reply_markup=kb, edit=True)
            elif data == "upl:dir:pick":
                self.picker_state[user_id] = {
                    "mode": "upload",
                    "dir": self.pending_uploads[user_id]["dest_dir"],
                    "label": self.pending_uploads[user_id]["filename"],
                    "entries": [],
                }
                text, kb = self._render_folder_picker(user_id, page=0)
                await self._reply_long(update, text, reply_markup=kb, edit=True)
            elif data == "upl:cancel":
                self.pending_uploads.pop(user_id, None)
                self.user_input_mode.pop(user_id, None)
                await self._reply_long(update, "❌ Upload cancelled.", reply_markup=self._back_main_kb("menu:fil"), edit=True)
            return

        # Terminal, Apps & Services
        if data == "trm:shell_mode":
            self.user_input_mode[user_id] = "shell"
            cwd = self._get_cwd(user_id)
            shell_lbl = self._get_shell_type(user_id)
            await self._reply_long(
                update,
                f"💻 <b>Interactive Terminal Enabled</b> (<code>{escape_html(shell_lbl)}</code>)\n"
                f"📂 CWD: <code>{escape_html(cwd)}</code>\nSend any command (or tap Exit below):",
                reply_markup=self._shell_kb(user_id),
                edit=True,
            )
            return
        if data == "trm:switch_shell":
            cur = self._get_shell_type(user_id)
            if IS_WINDOWS:
                nxt = "powershell" if cur == "cmd" else "cmd"
            else:
                nxt = "sh" if cur == "bash" else "bash"
            self.user_shell_type[user_id] = nxt
            if self.user_input_mode.get(user_id) == "shell":
                cwd = self._get_cwd(user_id)
                await self._reply_long(
                    update,
                    f"🔀 Switched shell to <b>{escape_html(nxt)}</b>\n📂 CWD: <code>{escape_html(cwd)}</code>",
                    reply_markup=self._shell_kb(user_id),
                    edit=True,
                )
            else:
                await self._reply_long(
                    update,
                    f"🔀 Terminal shell switched to <b>{escape_html(nxt)}</b>.",
                    reply_markup=self._trm_kb(user_id),
                    edit=True,
                )
            return
        if data == "trm:pwd_ls":
            cmd_str = "dir" if IS_WINDOWS else "ls -la"
            await self._run_and_send_shell(update, user_id, cmd_str)
            return
        if data == "trm:cd_home":
            await self._run_and_send_shell(update, user_id, "cd ~")
            return
        if data == "trm:exit_shell":
            self.user_input_mode.pop(user_id, None)
            await self._reply_long(
                update,
                "💻 <b>Terminal, Apps &amp; Services</b>",
                reply_markup=self._trm_kb(user_id),
                edit=True,
            )
            return
        if data == "trm:open_custom":
            self.user_input_mode[user_id] = "open_app"
            await self._reply_long(update, "🚀 Enter a command or URL to launch:", edit=True)
            return
        if data == "trm:services":
            await self._show_services_menu(update, edit=True)
            return
        if data.startswith("trm:app:"):
            idx = int(data.split(":")[2])
            qapps = list(self.config.system.get("quick_apps", {}).items())
            if 0 <= idx < len(qapps):
                _, cmd_str = qapps[idx]
                _, msg = terminal.launch_app(cmd_str)
                await self._reply_long(update, msg, reply_markup=self._trm_kb(user_id), edit=True)
            return
        if data.startswith("app:"):
            parts = data.split(":")
            act = parts[1]
            if act == "list":
                text, kb = self._render_apps_launcher(user_id, page=int(parts[2]))
                await self._reply_long(update, text, reply_markup=kb, edit=True)
            elif act == "refresh":
                text, kb = self._render_apps_launcher(user_id, page=0, refresh=True)
                await self._reply_long(update, text, reply_markup=kb, edit=True)
            elif act == "search":
                self.user_input_mode[user_id] = "search_app"
                await self._reply_long(update, "🔎 Enter application name to search (or /cancel):", edit=True)
            elif act == "launch":
                idx = int(parts[2])
                app_list = self.user_apps_cache.get(user_id, [])
                if 0 <= idx < len(app_list):
                    item = app_list[idx]
                    _, msg = terminal.launch_app(item.command)
                    await self._reply_long(
                        update,
                        f"{msg}\n📱 App: <b>{escape_html(item.name)}</b>",
                        reply_markup=self._back_main_kb("app:list:0"),
                        edit=True,
                    )
                else:
                    await self._reply_long(update, "⚠️ App list expired.", reply_markup=self._back_main_kb("app:list:0"), edit=True)
            elif act == "run":
                text, kb = self._render_running_apps(user_id, page=int(parts[2]))
                await self._reply_long(update, text, reply_markup=kb, edit=True)
            elif act == "inspect":
                idx = int(parts[2])
                running = self.user_running_cache.get(user_id, [])
                if 0 <= idx < len(running):
                    item = running[idx]
                    info = (
                        f"🛑 <b>{escape_html(item.name)}</b>\n"
                        f"• Processes: <b>{len(item.pids)}</b> (PIDs: <code>{', '.join(map(str, item.pids[:8]))}</code>)\n"
                        f"• RAM Usage: <b>{item.memory_mb:.1f} MB</b>"
                    )
                    kb = InlineKeyboardMarkup(
                        [
                            [
                                InlineKeyboardButton("❌ Close Gracefully", callback_data=f"app:close:{idx}"),
                                InlineKeyboardButton("💀 Force Kill (-9)", callback_data=f"app:kill:{idx}"),
                            ],
                            [
                                InlineKeyboardButton("🔙 Running Apps", callback_data="app:run:0"),
                                InlineKeyboardButton("🏠 Main Menu", callback_data="menu:main"),
                            ],
                        ]
                    )
                    await self._reply_long(update, info, reply_markup=kb, edit=True)
            elif act in ("close", "kill"):
                idx = int(parts[2])
                force = act == "kill"
                running = self.user_running_cache.get(user_id, [])
                if 0 <= idx < len(running):
                    item = running[idx]

                    async def _do_close() -> tuple[bool, str]:
                        return apps.close_running_app(item.name, item.pids, force=force)

                    verb = "Force kill" if force else "Close"
                    await self._request_confirmation(update, user_id, f"{verb} {item.name}", _do_close)
                else:
                    await self._reply_long(update, "⚠️ Process list expired.", reply_markup=self._back_main_kb("app:run:0"), edit=True)
            return
        if data.startswith("svc:"):
            _, action, idx_str = data.split(":")
            idx = int(idx_str)
            svcs = list(self.config.system.get("managed_services", []))
            if 0 <= idx < len(svcs):
                _, msg = await terminal.control_service(svcs[idx], action)
                await self._reply_long(update, msg, reply_markup=self._back_main_kb("trm:services"), edit=True)
            return

        # Desktop
        if data == "dsk:shot":
            await self._handle_screenshot(update)
            return
        if data == "dsk:cam":
            await self._handle_webcam(update)
            return
        if data == "dsk:notify":
            self.user_input_mode[user_id] = "notify"
            await self._reply_long(update, "🔔 Enter desktop notification text:", edit=True)
            return
        if data == "dsk:say":
            self.user_input_mode[user_id] = "say"
            await self._reply_long(update, "🗣 Enter text to speak aloud:", edit=True)
            return
        if data == "dsk:clip_get":
            ok, content = await desktop.get_clipboard()
            msg = f"📋 <b>Clipboard:</b>\n<pre>{escape_html(content[:3400])}</pre>" if ok else content
            await self._reply_long(update, msg, reply_markup=self._dsk_kb(), edit=True)
            return
        if data == "dsk:clip_set":
            self.user_input_mode[user_id] = "clip_set"
            await self._reply_long(update, "📝 Enter text to copy to system clipboard:", edit=True)
            return
        if data == "dsk:hotkeys":
            await self._reply_long(update, "⌨️ <b>Send Desktop Hotkeys</b>", reply_markup=self._hotkeys_kb(), edit=True)
            return
        if data.startswith("hk:"):
            combo = data.split(":", 1)[1]
            if combo == "custom":
                self.user_input_mode[user_id] = "hotkey"
                await self._reply_long(update, "⌨️ Enter hotkey combo (e.g. <code>ctrl+c</code>, <code>alt+tab</code>, <code>space</code>):", edit=True)
                return
            _, msg = await desktop.send_hotkey(combo)
            await self._reply_long(update, msg, reply_markup=self._hotkeys_kb(), edit=True)
            return

        # Settings, Proxy & Logs
        if data == "cfg:proxy":
            text, kb = self._render_proxy_status()
            await self._reply_long(update, text, reply_markup=kb, edit=True)
            return
        if data == "cfg:proxy_opt":
            if self.proxy_manager is None:
                await self._reply_long(update, "ℹ️ Proxy fallback manager is not attached in this mode.", reply_markup=self._cfg_kb(), edit=True)
                return
            await self._reply_long(update, "🔄 Benchmarking fallback proxies for a faster connection...", edit=True)
            cur_proxy = self.config.runtime_proxy_url or self.config.proxy_url
            if cur_proxy:
                faster, faster_ms, cur_ms = await self.proxy_manager.find_faster_proxy(self.config, cur_proxy, logger=logger)
                if faster and self._app is not None:
                    self.next_proxy_url = faster
                    self._proxy_switch_requested = True
                    await self._reply_long(
                        update,
                        f"🚀 Switching to faster proxy <code>{escape_html(faster)}</code> "
                        f"(<b>{faster_ms:.0f}ms</b> vs {cur_ms:.0f}ms)...",
                        reply_markup=self._cfg_kb(),
                        edit=True,
                    )
                    self._app.stop_running()
                    return
                await self._reply_long(
                    update,
                    "✅ Current connection is already the fastest tested.",
                    reply_markup=self._render_proxy_status()[1],
                    edit=True,
                )
            else:
                ok, err, _, found = await self.proxy_manager.find_working_proxy(self.config, logger=logger)
                if ok and found and self._app is not None:
                    self.next_proxy_url = found
                    self._proxy_switch_requested = True
                    await self._reply_long(
                        update,
                        f"🛡 Switching to fallback proxy <code>{escape_html(found)}</code>...",
                        reply_markup=self._cfg_kb(),
                        edit=True,
                    )
                    self._app.stop_running()
                    return
                await self._reply_long(
                    update,
                    f"⚠️ Could not switch proxy: {escape_html(err or 'none found')}",
                    reply_markup=self._render_proxy_status()[1],
                    edit=True,
                )
            return

        # Settings & Logs
        if data == "cfg:logs":
            log_file = Path(self.config.logging_cfg.get("file", "logs/pc_remote.log"))
            if not log_file.is_absolute():
                log_file = (self.base_dir / log_file).resolve()
            tail = read_tail_lines(log_file, lines=35)
            await self._reply_long(update, f"📜 <b>Recent Logs:</b>\n<pre>{escape_html(tail[-3400:])}</pre>", reply_markup=self._cfg_kb(), edit=True)
            return
        if data == "cfg:reload":
            try:
                self.config.reload()
                msg = "✅ <code>config.json</code> reloaded."
            except Exception as exc:
                msg = f"❌ Reload failed:\n<code>{escape_html(exc)}</code>"
            await self._reply_long(update, msg, reply_markup=self._cfg_kb(), edit=True)
            return
        if data == "cfg:info":
            sec = self.config.security
            mon = self.config.monitoring
            info = (
                "⚙️ <b>Current Configuration (config.json)</b>\n\n"
                f"• Allowed User IDs: <code>{self.config.allowed_user_ids}</code>\n"
                f"• Confirm Dangerous Actions: <b>{bool(sec.get('confirm_dangerous_actions'))}</b>\n"
                f"• Allow Shell: <b>{bool(sec.get('allow_shell'))}</b>\n"
                f"• Download / Upload: <b>{sec.get('allow_file_download')} / {sec.get('allow_file_upload')}</b>\n"
                f"• Allow File Delete: <b>{sec.get('allow_file_delete')}</b>\n"
                f"• Resource Alerts: <b>{bool(mon.get('enable_resource_alerts'))}</b> "
                f"(CPU≥{mon.get('cpu_threshold_percent')}%, RAM≥{mon.get('ram_threshold_percent')}%)\n"
                f"• Config Path: <code>{escape_html(self.config.path)}</code>"
            )
            await self._reply_long(update, info, reply_markup=self._cfg_kb(), edit=True)
            return
        if data == "cfg:lock_pin":
            self.auth.lock_pin(user_id)
            await self._reply_long(update, "🔐 Bot session locked. Send /start to unlock.", edit=True)
            return

    # ------------------------------------------------------------------
    # Interactive Text & File Upload Handlers
    # ------------------------------------------------------------------
    async def on_text_input(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = update.effective_user
        if user is None or not update.effective_message:
            return

        mode = self.user_input_mode.get(user.id)
        if mode == "pin":
            uid = await self._authorize(update, context, require_pin=False)
            if uid is None:
                return
            entered = (update.effective_message.text or "").strip()
            if self.auth.verify_pin(uid, entered):
                self.user_input_mode.pop(uid, None)
                await self._reply_long(update, "✅ PIN verified!", reply_markup=self._main_menu_kb())
            else:
                await self._reply_long(update, "❌ Incorrect PIN. Please try again:")
            return

        user_id = await self._authorize(update, context)
        if user_id is None:
            return

        text = (update.effective_message.text or "").strip()
        if not mode:
            await self._reply_long(
                update,
                "💡 Use /start for the interactive control panel or /help for all commands.",
                reply_markup=self._main_menu_kb(),
            )
            return

        if mode == "shell":
            await self._run_and_send_shell(update, user_id, text)
            return

        self.user_input_mode.pop(user_id, None)

        if mode == "search_proc":
            await self._reply_long(update, system.search_processes(text), reply_markup=self._sys_kb())
        elif mode == "kill_pid":
            if not text.isdigit():
                await self._reply_long(update, "❌ Please enter a numeric PID.", reply_markup=self._sys_kb())
                return
            pid = int(text)

            async def _do_kill() -> tuple[bool, str]:
                return system.kill_process(pid)

            await self._request_confirmation(update, user_id, f"Terminate process PID {pid}", _do_kill)
        elif mode == "search_file":
            res = files.search_files(self._get_browse_dir(user_id), text, self.config.allowed_paths)
            await self._reply_long(update, res, reply_markup=self._back_main_kb("menu:fil"))
        elif mode == "search_app":
            out_text, kb = self._render_apps_launcher(user_id, page=0, query=text, refresh=True)
            await self._reply_long(update, out_text, reply_markup=kb)
        elif mode == "mkdir":
            _, msg, _ = files.create_directory(self._get_browse_dir(user_id), text, self.config.allowed_paths)
            out_text, kb = self._render_file_browser(user_id, page=0)
            await self._reply_long(update, f"{msg}\n\n{out_text}", reply_markup=kb)
        elif mode == "rename_item":
            pending_op = self.pending_file_action.pop(user_id, None)
            if not pending_op:
                await self._reply_long(update, "⚠️ Rename session expired.", reply_markup=self._back_main_kb("menu:fil"))
                return
            _, msg, _ = files.rename_path(pending_op["path"], text, self.config.allowed_paths)
            out_text, kb = self._render_file_browser(user_id, page=0)
            await self._reply_long(update, f"{msg}\n\n{out_text}", reply_markup=kb)
        elif mode == "rename_upload":
            pending = self.pending_uploads.get(user_id)
            if not pending:
                await self._reply_long(update, "⚠️ Upload session expired.", reply_markup=self._back_main_kb("menu:fil"))
                return
            pending["filename"] = files.resolve_upload_filename(str(pending["filename"]), text)
            out_text, kb = self._render_upload_card(user_id)
            await self._reply_long(update, out_text, reply_markup=kb)
        elif mode == "dl_url":
            if not text.lower().startswith(("http://", "https://")):
                await self._reply_long(update, "❌ Please enter a valid http:// or https:// URL.", reply_markup=self._back_main_kb("menu:fil"))
                return
            self._prepare_url_upload(user_id, text)
            out_text, kb = self._render_upload_card(user_id)
            await self._reply_long(update, out_text, reply_markup=kb)
        elif mode == "power_timer":
            if not text.isdigit() or int(text) < 1:
                await self._reply_long(update, "❌ Please enter a positive integer.", reply_markup=self._pwr_kb())
                return
            msg = self.power.schedule_action(
                "shutdown",
                int(text),
                lambda txt: context.bot.send_message(chat_id=self.config.admin_chat_id, text=txt, parse_mode=ParseMode.HTML),
            )
            await self._reply_long(update, msg, reply_markup=self._pwr_kb())
        elif mode == "custom_vol":
            try:
                pct = int(text)
            except ValueError:
                await self._reply_long(update, "❌ Please enter a valid integer.", reply_markup=self._aud_kb())
                return
            _, msg = await audio_media.set_volume(pct)
            await self._reply_long(update, msg, reply_markup=self._aud_kb())
        elif mode == "ping_host":
            await self._reply_long(update, await network.ping_hosts(self.config, text), reply_markup=self._net_kb())
        elif mode == "open_app":
            _, msg = terminal.launch_app(text)
            await self._reply_long(update, msg, reply_markup=self._trm_kb(user_id))
        elif mode == "notify":
            _, msg = await desktop.send_desktop_notification("PC-Remote", text)
            await self._reply_long(update, msg, reply_markup=self._dsk_kb())
        elif mode == "say":
            _, msg = await desktop.speak_text(text)
            await self._reply_long(update, msg, reply_markup=self._dsk_kb())
        elif mode == "clip_set":
            _, msg = await desktop.set_clipboard(text)
            await self._reply_long(update, msg, reply_markup=self._dsk_kb())
        elif mode == "hotkey":
            _, msg = await desktop.send_hotkey(text)
            await self._reply_long(update, msg, reply_markup=self._hotkeys_kb())

    async def on_file_upload(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None or not update.effective_message:
            return
        if not self.config.security.get("allow_file_upload", True):
            await self._reply_long(update, "⛔ File upload is disabled in config.json.")
            return

        msg = update.effective_message
        file_id = ""
        file_size = 0
        filename = f"upload_{int(time.time())}"

        if getattr(msg, "document", None):
            file_id = msg.document.file_id
            file_size = int(msg.document.file_size or 0)
            filename = msg.document.file_name or filename
        elif getattr(msg, "photo", None):
            photo = msg.photo[-1]
            file_id = photo.file_id
            file_size = int(photo.file_size or 0)
            filename = f"photo_{int(time.time())}.jpg"
        elif getattr(msg, "video", None):
            file_id = msg.video.file_id
            file_size = int(msg.video.file_size or 0)
            filename = msg.video.file_name or f"video_{int(time.time())}.mp4"
        elif getattr(msg, "audio", None):
            file_id = msg.audio.file_id
            file_size = int(msg.audio.file_size or 0)
            filename = msg.audio.file_name or f"audio_{int(time.time())}.mp3"
        elif getattr(msg, "voice", None):
            file_id = msg.voice.file_id
            file_size = int(msg.voice.file_size or 0)
            filename = f"voice_{int(time.time())}.ogg"
        elif getattr(msg, "video_note", None):
            file_id = msg.video_note.file_id
            file_size = int(msg.video_note.file_size or 0)
            filename = f"videonote_{int(time.time())}.mp4"
        elif getattr(msg, "animation", None):
            file_id = msg.animation.file_id
            file_size = int(msg.animation.file_size or 0)
            filename = msg.animation.file_name or f"animation_{int(time.time())}.mp4"

        if not file_id:
            return

        self.pending_uploads[user_id] = {
            "kind": "tg",
            "file_id": file_id,
            "url": "",
            "filename": Path(filename).name,
            "file_size": file_size,
            "dest_dir": self._get_default_upload_dir(user_id),
        }
        text, kb = self._render_upload_card(user_id)
        await self._reply_long(update, text, reply_markup=kb)

    async def on_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        logger.exception("Unhandled error while handling update %s", update, exc_info=context.error)
        if isinstance(context.error, (NetworkError, TimedOut)) and self.config.connection.get(
            "fallback_proxy_enabled", True
        ):
            now = time.monotonic()
            if now - self._last_network_error_ts > 60.0:
                self._consecutive_network_errors = 0
            self._consecutive_network_errors += 1
            self._last_network_error_ts = now

            if self._consecutive_network_errors >= 2 and not self._proxy_switch_requested:
                logger.warning(
                    "Repeated Telegram network errors (%s); triggering proxy failover...",
                    context.error,
                )
                self.connection_lost = True
                self._proxy_switch_requested = True
                if self._app is not None:
                    self._app.stop_running()
