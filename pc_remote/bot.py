"""Telegram Bot application, inline keyboard menus, command handlers, and lifecycle."""

from __future__ import annotations

import asyncio
import datetime
import logging
import platform
import shutil
import time
from pathlib import Path
from typing import Awaitable, Callable

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from pc_remote import __version__
from pc_remote.auth import AuthManager
from pc_remote.config import AppConfig
from pc_remote.modules import audio_media, desktop, files, network, system, terminal
from pc_remote.modules.power import PowerManager
from pc_remote.utils import escape_html, format_bytes, is_path_allowed, read_tail_lines

logger = logging.getLogger("pc_remote.bot")

TELEGRAM_TEXT_LIMIT = 3900


class PcRemoteBot:
    """Main controller wiring Telegram handlers to PC-Remote modules."""

    def __init__(self, config: AppConfig, base_dir: Path) -> None:
        self.config = config
        self.base_dir = base_dir
        self.auth = AuthManager(config)
        self.power = PowerManager()
        self.alert_monitor = system.ResourceAlertMonitor()

        # Per-user session state
        self.user_cwd: dict[int, Path] = {}
        self.user_browse_dir: dict[int, Path] = {}
        self.user_browse_entries: dict[int, list[files.DirEntryInfo]] = {}
        self.user_input_mode: dict[int, str] = {}

    def _get_cwd(self, user_id: int) -> Path:
        return self.user_cwd.setdefault(user_id, Path.home())

    def _get_browse_dir(self, user_id: int) -> Path:
        return self.user_browse_dir.setdefault(user_id, self.config.default_browse_dir)

    def build_application(self) -> Application:
        """Construct and configure the python-telegram-bot Application."""
        builder = ApplicationBuilder().token(self.config.bot_token)
        if self.config.proxy_url:
            builder = builder.proxy(self.config.proxy_url).get_updates_proxy(self.config.proxy_url)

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

        app.add_handler(CommandHandler(["sh", "shell"], self.cmd_shell))
        app.add_handler(CommandHandler("open", self.cmd_open))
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
                filters.Document.ALL | filters.PHOTO | filters.AUDIO | filters.VIDEO,
                self.on_file_upload,
            )
        )
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.on_text_input))
        app.add_error_handler(self.on_error)

        return app

    # ------------------------------------------------------------------
    # Lifecycle Hooks
    # ------------------------------------------------------------------
    async def _on_startup(self, app: Application) -> None:
        logger.info("PC-Remote bot started (version %s)", __version__)
        commands = [
            BotCommand("start", "Open main control panel"),
            BotCommand("status", "CPU, RAM, disk & uptime overview"),
            BotCommand("top", "Top resource-consuming processes"),
            BotCommand("sh", "Run a shell command"),
            BotCommand("ls", "Interactive file browser"),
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

        if app.job_queue and self.config.monitoring.get("enable_resource_alerts", True):
            interval = max(15, int(self.config.monitoring.get("check_interval_seconds", 60)))
            app.job_queue.run_repeating(self._resource_alert_job, interval=interval, first=20)

        if self.config.notifications.get("notify_on_startup", True):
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

    async def _on_shutdown(self, app: Application) -> None:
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
                    InlineKeyboardButton("⚡ Power & Session", callback_data="menu:pwr"),
                ],
                [
                    InlineKeyboardButton("🔊 Audio & Media", callback_data="menu:aud"),
                    InlineKeyboardButton("🌐 Network & Wireless", callback_data="menu:net"),
                ],
                [
                    InlineKeyboardButton("📁 File Manager", callback_data="menu:fil"),
                    InlineKeyboardButton("💻 Terminal & Apps", callback_data="menu:trm"),
                ],
                [
                    InlineKeyboardButton("🖥 Desktop Tools", callback_data="menu:dsk"),
                    InlineKeyboardButton("⚙️ Config & Logs", callback_data="menu:cfg"),
                ],
            ]
        )

    @staticmethod
    def _back_main_kb(section_cb: str | None = None) -> InlineKeyboardMarkup:
        row: list[InlineKeyboardButton] = []
        if section_cb:
            row.append(InlineKeyboardButton("🔙 Back", callback_data=section_cb))
        row.append(InlineKeyboardButton("🏠 Main Menu", callback_data="menu:main"))
        return InlineKeyboardMarkup([row])

    @staticmethod
    def _sys_kb() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("📈 System Overview", callback_data="sys:overview"),
                    InlineKeyboardButton("🌡 Temps & Battery", callback_data="sys:temps"),
                ],
                [
                    InlineKeyboardButton("🔥 Top CPU", callback_data="sys:top_cpu"),
                    InlineKeyboardButton("🧠 Top RAM", callback_data="sys:top_mem"),
                ],
                [
                    InlineKeyboardButton("🔎 Search Process", callback_data="sys:search"),
                    InlineKeyboardButton("🏠 Main Menu", callback_data="menu:main"),
                ],
            ]
        )

    @staticmethod
    def _pwr_kb() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🔒 Lock Screen", callback_data="pwr:lock"),
                    InlineKeyboardButton("🔓 Unlock Screen", callback_data="pwr:unlock"),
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
                    InlineKeyboardButton("⏰ Timer 15m", callback_data="pwr:t_15"),
                    InlineKeyboardButton("⏰ Timer 30m", callback_data="pwr:t_30"),
                    InlineKeyboardButton("⏰ Custom", callback_data="pwr:t_custom"),
                ],
                [
                    InlineKeyboardButton("🛑 Cancel Timer", callback_data="pwr:t_cancel"),
                    InlineKeyboardButton("🔋 Power Profile", callback_data="pwr:profile"),
                ],
                [InlineKeyboardButton("🏠 Main Menu", callback_data="menu:main")],
            ]
        )

    @staticmethod
    def _aud_kb() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🔉 Audio Status", callback_data="aud:status"),
                    InlineKeyboardButton("🔇 Mute / Unmute", callback_data="aud:mute"),
                    InlineKeyboardButton("🎙 Mic Mute", callback_data="aud:mic_mute"),
                ],
                [
                    InlineKeyboardButton("➖ 10%", callback_data="aud:down"),
                    InlineKeyboardButton("➕ 10%", callback_data="aud:up"),
                    InlineKeyboardButton("🎚 Custom %", callback_data="aud:custom"),
                ],
                [
                    InlineKeyboardButton("⏮ Prev", callback_data="med:Previous"),
                    InlineKeyboardButton("⏯ Play/Pause", callback_data="med:PlayPause"),
                    InlineKeyboardButton("⏭ Next", callback_data="med:Next"),
                ],
                [
                    InlineKeyboardButton("⏹ Stop Media", callback_data="med:Stop"),
                    InlineKeyboardButton("🎶 Now Playing", callback_data="med:now"),
                ],
                [InlineKeyboardButton("🏠 Main Menu", callback_data="menu:main")],
            ]
        )

    @staticmethod
    def _net_kb() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🌐 Network & IP", callback_data="net:overview"),
                    InlineKeyboardButton("🛰 Listening Ports", callback_data="net:ports"),
                ],
                [
                    InlineKeyboardButton("📡 Ping Test", callback_data="net:ping"),
                    InlineKeyboardButton("🔎 Custom Ping", callback_data="net:ping_custom"),
                ],
                [
                    InlineKeyboardButton("📶 Wi-Fi Status", callback_data="net:wifi"),
                    InlineKeyboardButton("📶 Wi-Fi On", callback_data="net:wifi_on"),
                    InlineKeyboardButton("📶 Wi-Fi Off", callback_data="net:wifi_off"),
                ],
                [
                    InlineKeyboardButton("🔵 BT Status", callback_data="net:bt"),
                    InlineKeyboardButton("🔵 BT On", callback_data="net:bt_on"),
                    InlineKeyboardButton("🔵 BT Off", callback_data="net:bt_off"),
                ],
                [InlineKeyboardButton("🏠 Main Menu", callback_data="menu:main")],
            ]
        )

    def _trm_kb(self) -> InlineKeyboardMarkup:
        rows: list[list[InlineKeyboardButton]] = [
            [
                InlineKeyboardButton("⌨️ Interactive Shell", callback_data="trm:shell_mode"),
                InlineKeyboardButton("🚀 Launch App / URL", callback_data="trm:open_custom"),
            ],
            [InlineKeyboardButton("🛠 Manage Services (systemd)", callback_data="trm:services")],
        ]
        quick_apps = self.config.system.get("quick_apps", {})
        app_row: list[InlineKeyboardButton] = []
        for idx, app_name in enumerate(quick_apps.keys()):
            app_row.append(InlineKeyboardButton(f"▶️ {app_name}", callback_data=f"trm:app:{idx}"))
            if len(app_row) == 2:
                rows.append(app_row)
                app_row = []
        if app_row:
            rows.append(app_row)
        rows.append([InlineKeyboardButton("🏠 Main Menu", callback_data="menu:main")])
        return InlineKeyboardMarkup(rows)

    @staticmethod
    def _dsk_kb() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("📸 Screenshot", callback_data="dsk:shot"),
                    InlineKeyboardButton("📷 Webcam Photo", callback_data="dsk:cam"),
                ],
                [
                    InlineKeyboardButton("🔔 Send Notification", callback_data="dsk:notify"),
                    InlineKeyboardButton("🗣 Speak Text (TTS)", callback_data="dsk:say"),
                ],
                [
                    InlineKeyboardButton("📋 Get Clipboard", callback_data="dsk:clip_get"),
                    InlineKeyboardButton("📝 Set Clipboard", callback_data="dsk:clip_set"),
                ],
                [InlineKeyboardButton("🏠 Main Menu", callback_data="menu:main")],
            ]
        )

    def _cfg_kb(self) -> InlineKeyboardMarkup:
        rows = [
            [
                InlineKeyboardButton("📜 View Recent Logs", callback_data="cfg:logs"),
                InlineKeyboardButton("♻️ Reload config.json", callback_data="cfg:reload"),
            ],
            [
                InlineKeyboardButton("ℹ️ Config Summary", callback_data="cfg:info"),
            ],
        ]
        if self.auth.has_pin():
            rows[1].append(InlineKeyboardButton("🔐 Lock Bot Session", callback_data="cfg:lock_pin"))
        rows.append([InlineKeyboardButton("🏠 Main Menu", callback_data="menu:main")])
        return InlineKeyboardMarkup(rows)

    # ------------------------------------------------------------------
    # File Browser Renderer
    # ------------------------------------------------------------------
    def _render_file_browser(self, user_id: int, page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
        cwd = self._get_browse_dir(user_id)
        entries, total, total_pages, err = files.list_directory(cwd, self.config.allowed_paths, page=page, page_size=8)
        self.user_browse_entries[user_id] = entries

        if err:
            kb = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("🏠 Home", callback_data="fil:home"),
                        InlineKeyboardButton("🔙 Main Menu", callback_data="menu:main"),
                    ]
                ]
            )
            return f"❌ {escape_html(err)}", kb

        text_lines = [
            "📁 <b>File Manager</b>",
            f"📍 Path: <code>{escape_html(cwd)}</code>",
            f"Items: {total} (Page {page + 1}/{total_pages})",
            "",
            "💡 Send any file/photo/video/audio in this chat to upload it directly.",
        ]

        rows: list[list[InlineKeyboardButton]] = []
        for idx, item in enumerate(entries):
            if item.is_dir:
                rows.append(
                    [
                        InlineKeyboardButton(f"📁 {item.name[:32]}", callback_data=f"fil:open:{idx}"),
                        InlineKeyboardButton("📦 Zip & Download", callback_data=f"fil:get:{idx}"),
                    ]
                )
            else:
                size_lbl = format_bytes(item.size)
                row = [InlineKeyboardButton(f"📄 {item.name[:26]} ({size_lbl})", callback_data=f"fil:get:{idx}")]
                if self.config.security.get("allow_file_delete", False):
                    row.append(InlineKeyboardButton("🗑", callback_data=f"fil:del:{idx}"))
                rows.append(row)

        nav_row: list[InlineKeyboardButton] = []
        if page > 0:
            nav_row.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"fil:pg:{page - 1}"))
        nav_row.append(InlineKeyboardButton("⬆️ Up", callback_data="fil:up"))
        nav_row.append(InlineKeyboardButton("🏠 Home", callback_data="fil:home"))
        if page + 1 < total_pages:
            nav_row.append(InlineKeyboardButton("Next ➡️", callback_data=f"fil:pg:{page + 1}"))
        rows.append(nav_row)

        rows.append(
            [
                InlineKeyboardButton("🔎 Search Files", callback_data="fil:search"),
                InlineKeyboardButton("🏠 Main Menu", callback_data="menu:main"),
            ]
        )
        return "\n".join(text_lines), InlineKeyboardMarkup(rows)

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
            "<b>Files &amp; Terminal:</b>\n"
            "• /ls [path] — Browse directory\n"
            "• /get &lt;path&gt; — Download file or zipped directory\n"
            "• /find &lt;pattern&gt; — Search files\n"
            "• /sh &lt;cmd&gt; — Run shell command (or enter interactive mode)\n"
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
            await self._reply_long(
                update,
                f"💻 <b>Interactive Shell Enabled</b> (CWD: <code>{escape_html(cwd)}</code>)\n"
                "Send any command to execute. Send /cancel to exit.",
            )
            return
        await self._run_and_send_shell(update, user_id, cmd_str)

    async def _run_and_send_shell(self, update: Update, user_id: int, cmd_str: str) -> None:
        cwd = self._get_cwd(user_id)
        rc, output, new_cwd = await terminal.execute_shell(cmd_str, cwd, self.config)
        self.user_cwd[user_id] = new_cwd
        header = f"💻 <code>{escape_html(cmd_str)}</code>\n📌 Exit: <code>{rc}</code> | CWD: <code>{escape_html(new_cwd)}</code>\n"
        body = f"<pre>{escape_html(output[:3400])}</pre>"
        await self._reply_long(update, header + body)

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
        await self._reply_long(update, msg, reply_markup=self._trm_kb())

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
            await self._reply_long(update, "💻 <b>Terminal, Services &amp; Quick Apps</b>", reply_markup=self._trm_kb(), edit=True)
            return
        if data == "menu:dsk":
            await self._reply_long(update, "🖥 <b>Desktop Interaction Tools</b>", reply_markup=self._dsk_kb(), edit=True)
            return
        if data == "menu:cfg":
            await self._reply_long(update, "⚙️ <b>Configuration &amp; Logs</b>", reply_markup=self._cfg_kb(), edit=True)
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
            elif act in ("open", "get", "del"):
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
                elif act == "get":
                    await self._send_path_to_user(update, entry.path)
                elif act == "del":
                    if not self.config.security.get("allow_file_delete", False):
                        await self._reply_long(update, "⛔ File deletion is disabled in config.json.")
                        return

                    async def _do_del() -> tuple[bool, str]:
                        return files.delete_path(entry.path, self.config.allowed_paths)

                    await self._request_confirmation(update, user_id, f"Delete {entry.path.name}", _do_del)
            return

        # Terminal & Apps & Services
        if data == "trm:shell_mode":
            self.user_input_mode[user_id] = "shell"
            cwd = self._get_cwd(user_id)
            await self._reply_long(
                update,
                f"💻 <b>Interactive Shell Enabled</b>\nCWD: <code>{escape_html(cwd)}</code>\nSend any command (or /cancel to exit):",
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
            apps = list(self.config.system.get("quick_apps", {}).items())
            if 0 <= idx < len(apps):
                _, cmd_str = apps[idx]
                _, msg = terminal.launch_app(cmd_str)
                await self._reply_long(update, msg, reply_markup=self._trm_kb(), edit=True)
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
        elif mode == "search_file":
            res = files.search_files(self._get_browse_dir(user_id), text, self.config.allowed_paths)
            await self._reply_long(update, res, reply_markup=self._back_main_kb("menu:fil"))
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
            await self._reply_long(update, msg, reply_markup=self._trm_kb())
        elif mode == "notify":
            _, msg = await desktop.send_desktop_notification("PC-Remote", text)
            await self._reply_long(update, msg, reply_markup=self._dsk_kb())
        elif mode == "say":
            _, msg = await desktop.speak_text(text)
            await self._reply_long(update, msg, reply_markup=self._dsk_kb())
        elif mode == "clip_set":
            _, msg = await desktop.set_clipboard(text)
            await self._reply_long(update, msg, reply_markup=self._dsk_kb())

    async def on_file_upload(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = await self._authorize(update, context)
        if user_id is None or not update.effective_message:
            return
        if not self.config.security.get("allow_file_upload", True):
            await self._reply_long(update, "⛔ File upload is disabled in config.json.")
            return

        msg = update.effective_message
        tg_file = None
        filename = f"upload_{int(time.time())}"

        if msg.document:
            tg_file = await msg.document.get_file()
            filename = msg.document.file_name or filename
        elif msg.photo:
            tg_file = await msg.photo[-1].get_file()
            filename = f"photo_{int(time.time())}.jpg"
        elif msg.video:
            tg_file = await msg.video.get_file()
            filename = msg.video.file_name or f"video_{int(time.time())}.mp4"
        elif msg.audio:
            tg_file = await msg.audio.get_file()
            filename = msg.audio.file_name or f"audio_{int(time.time())}.mp3"

        if tg_file is None:
            return

        safe_name = Path(filename).name
        dest_dir = self.user_browse_dir.get(user_id) or self.config.upload_dir
        if not is_path_allowed(dest_dir, self.config.allowed_paths):
            dest_dir = self.config.upload_dir
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_path = dest_dir / safe_name

        await tg_file.download_to_drive(custom_path=str(dest_path))
        size = dest_path.stat().st_size if dest_path.exists() else 0
        await self._reply_long(
            update,
            f"✅ <b>File received and saved:</b>\n"
            f"📍 Path: <code>{escape_html(dest_path)}</code>\n"
            f"📦 Size: {format_bytes(size)}",
        )

    async def on_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        logger.exception("Unhandled error while handling update %s", update, exc_info=context.error)
