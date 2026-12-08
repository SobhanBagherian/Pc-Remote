"""Entry point for PC-Remote Telegram Bot with connection preflight & desktop alerts."""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
import time
from pathlib import Path
from typing import Any

from telegram.error import InvalidToken, NetworkError, TimedOut

from pc_remote.bot import PcRemoteBot
from pc_remote.config import AppConfig, ConfigError, resolve_config_path
from pc_remote.modules import desktop
from pc_remote.proxy import ProxyFallbackManager, build_httpx_client
from pc_remote.utils import setup_logging
from pc_remote.wizard import is_interactive_tty, needs_setup, run_first_run_wizard


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="PC-Remote Telegram Bot")
    parser.add_argument(
        "-c",
        "--config",
        default=None,
        help="Path to config.json (defaults to ./config.json or $PC_REMOTE_CONFIG)",
    )
    parser.add_argument(
        "-s",
        "--setup",
        action="store_true",
        help="Run the interactive setup wizard to create/update config.json",
    )
    parser.add_argument(
        "--setup-only",
        action="store_true",
        help="Run the interactive setup wizard and exit without starting the bot",
    )
    return parser.parse_args()


async def check_telegram_connectivity(
    config: AppConfig,
    proxy_override: str | None = None,
) -> tuple[bool, str | None, bool]:
    """
    Verify connectivity to Telegram Bot API (respecting config.proxy_url or proxy_override).
    Returns (is_connected, error_detail, is_fatal_token_error).
    """
    conn_cfg = config.connection
    timeout = float(conn_cfg.get("connect_timeout_seconds", 10))
    proxy = (proxy_override if proxy_override is not None else config.proxy_url) or None
    url = f"https://api.telegram.org/bot{config.bot_token}/getMe"

    client = build_httpx_client(proxy_url=proxy, timeout=timeout)
    try:
        resp = await asyncio.wait_for(client.get(url), timeout=timeout + 2.0)
        if resp.status_code == 200:
            return True, None, False
        if resp.status_code == 401:
            return False, "Telegram rejected bot_token (HTTP 401 Unauthorized).", True
        return False, f"Unexpected Telegram API status: HTTP {resp.status_code}", False
    except asyncio.TimeoutError:
        return False, "Connection timed out", False
    except Exception as exc:
        return False, str(exc) or exc.__class__.__name__, False
    finally:
        try:
            await asyncio.wait_for(client.aclose(), timeout=1.0)
        except Exception:
            pass


async def wait_for_telegram_connection(
    config: AppConfig,
    logger: logging.Logger,
    proxy_manager: ProxyFallbackManager | None = None,
) -> bool:
    """
    Wait until Telegram API is reachable, showing a top-of-screen alert banner on failure.
    Falls back to public proxy lists when primary connection fails, with a cancellable banner.
    Returns True when connected, False if fatal token error occurs.
    """
    had_failure = False
    last_banner_ts: float | None = None
    fallback_paused_until = 0.0
    manager = proxy_manager or ProxyFallbackManager()

    while True:
        # Allow live config.json edits (e.g. adding proxy_url) while offline
        try:
            config.reload()
        except ConfigError as exc:
            logger.debug("Config reload skipped during retry: %s", exc)

        ok, err_detail, fatal = await check_telegram_connectivity(config)
        if ok:
            config.runtime_proxy_url = ""
            if had_failure and config.connection.get("notify_desktop_on_reconnect", True):
                await desktop.send_desktop_notification(
                    "PC-Remote: Connected",
                    "Connection to Telegram has been restored.",
                    urgency="normal",
                )
            return True

        if fatal:
            config.runtime_proxy_url = ""
            logger.error("Fatal Telegram configuration error: %s", err_detail)
            await desktop.show_top_screen_banner(
                "PC-Remote: Invalid Bot Token",
                err_detail or "Check telegram.bot_token in config.json.",
            )
            return False

        # Try fallback proxy lists when direct / configured proxy connection fails
        now = time.monotonic()
        if config.connection.get("fallback_proxy_enabled", True) and now >= fallback_paused_until:
            logger.warning(
                "Primary Telegram connection failed (%s). Checking fallback proxy lists...",
                err_detail,
            )
            cancel_event = asyncio.Event()
            banner = desktop.ProxyCheckBanner()
            banner_shown = False
            if config.connection.get("notify_desktop_on_connection_error", True):
                banner_shown = await banner.start(
                    "PC-Remote: Checking Proxies...",
                    "Testing fallback proxies to reach Telegram. Click Cancel to stop.",
                    cancel_event,
                )

            async def _on_probe_progress(tested: int, total: int) -> None:
                if banner_shown:
                    await banner.update(
                        "PC-Remote: Checking Proxies...",
                        f"Tested {tested}/{total} proxies. Click Cancel to stop.",
                    )

            fb_ok, fb_err, fb_fatal, fb_proxy = await manager.find_working_proxy(
                config,
                logger=logger,
                cancel_event=cancel_event,
                progress_cb=_on_probe_progress,
                primary_check_cb=lambda: check_telegram_connectivity(config),
            )

            if cancel_event.is_set():
                fallback_paused_until = time.monotonic() + 120.0
                logger.info("Fallback proxy check cancelled by user; pausing proxy scan for 120s.")
                p_ok, _, p_fatal = await check_telegram_connectivity(config)
                if p_ok:
                    config.runtime_proxy_url = ""
                    if banner_shown:
                        await banner.finish(
                            "PC-Remote: Connected",
                            "Connected to Telegram directly / via VPN.",
                            urgency="normal",
                        )
                    return True
                if banner_shown:
                    await banner.finish(
                        "PC-Remote: Proxy Check Cancelled",
                        "Stopped checking proxies. Retrying direct/VPN connection in background...",
                        urgency="normal",
                    )
                    last_banner_ts = time.monotonic()
            elif fb_ok and fb_proxy is None:
                # Primary / VPN recovered mid-scan
                config.runtime_proxy_url = ""
                logger.info("Connected to Telegram directly / via VPN.")
                if banner_shown:
                    await banner.finish(
                        "PC-Remote: Connected",
                        "Connected to Telegram directly / via VPN.",
                        urgency="normal",
                    )
                elif had_failure and config.connection.get("notify_desktop_on_reconnect", True):
                    await desktop.send_desktop_notification(
                        "PC-Remote: Connected",
                        "Connection to Telegram has been restored.",
                        urgency="normal",
                    )
                return True
            elif fb_ok and fb_proxy:
                config.runtime_proxy_url = fb_proxy
                logger.info("Connected to Telegram via fallback proxy: %s", fb_proxy)
                if banner_shown:
                    await banner.finish(
                        "PC-Remote: Connected",
                        f"Connected to Telegram via proxy ({fb_proxy}).",
                        urgency="normal",
                    )
                elif had_failure and config.connection.get("notify_desktop_on_reconnect", True):
                    await desktop.send_desktop_notification(
                        "PC-Remote: Connected",
                        f"Connection to Telegram restored via fallback proxy ({fb_proxy}).",
                        urgency="normal",
                    )
                return True
            elif fb_fatal:
                config.runtime_proxy_url = ""
                logger.error("Fatal Telegram configuration error: %s", fb_err)
                if banner_shown:
                    await banner.finish(
                        "PC-Remote: Invalid Bot Token",
                        fb_err or "Check telegram.bot_token in config.json.",
                        urgency="critical",
                    )
                else:
                    await desktop.show_top_screen_banner(
                        "PC-Remote: Invalid Bot Token",
                        fb_err or "Check telegram.bot_token in config.json.",
                    )
                return False
            else:
                if banner_shown:
                    await banner.finish(
                        "PC-Remote: Telegram Connection Failed",
                        "No working proxy found yet. Enable your VPN or wait for background retry...",
                        urgency="critical",
                    )
                    last_banner_ts = time.monotonic()
                if fb_err:
                    err_detail = f"{err_detail}; fallback: {fb_err}"

        config.runtime_proxy_url = ""
        had_failure = True
        conn_cfg = config.connection
        retry_sec = max(5, int(conn_cfg.get("retry_interval_seconds", 15)))
        cooldown_sec = max(30.0, float(conn_cfg.get("error_alert_cooldown_minutes", 5)) * 60.0)

        logger.warning(
            "Cannot connect to Telegram (%s). Retrying in %ss...",
            err_detail,
            retry_sec,
        )

        if conn_cfg.get("notify_desktop_on_connection_error", True):
            now = time.monotonic()
            if last_banner_ts is None or (now - last_banner_ts) >= cooldown_sec:
                shown = await desktop.show_top_screen_banner(
                    "PC-Remote: Telegram Connection Failed",
                    "Could not reach Telegram (direct/proxy and fallback lists failed). Enable your VPN or set proxy_url in config.json. Retrying in background...",
                )
                # Only start cooldown once the desktop session was actually ready to display the banner
                if shown:
                    last_banner_ts = now

        await asyncio.sleep(retry_sec)


def main() -> int:
    args = parse_args()
    base_dir = Path(__file__).resolve().parent
    cfg_path = resolve_config_path(args.config)

    if args.setup or args.setup_only or needs_setup(cfg_path):
        if not is_interactive_tty():
            print(
                f"[ERROR] Configuration file {cfg_path} is missing or incomplete, "
                "and stdin is not interactive.\n"
                "Run `python main.py --setup` in a terminal once to configure your Bot Token and User ID.",
                file=sys.stderr,
            )
            return 1
        try:
            run_first_run_wizard(cfg_path)
        except KeyboardInterrupt:
            print("\nSetup cancelled.", file=sys.stderr)
            return 1
        if args.setup_only:
            return 0

    try:
        config = AppConfig.load(cfg_path)
    except ConfigError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    logger = setup_logging(config, base_dir)
    logger.info("Loaded configuration from %s", config.path)

    stop_requested = False
    proxy_manager = ProxyFallbackManager()
    suppress_startup_notification = False
    saved_state: dict[str, Any] | None = None

    def _handle_wait_stop_signal(signum: int, _frame: object) -> None:
        nonlocal stop_requested
        stop_requested = True
        logger.info("Received signal %s while waiting for connection; exiting...", signum)
        raise KeyboardInterrupt

    try:
        while not stop_requested:
            if not config.runtime_proxy_url:
                prev_sigterm = signal.signal(signal.SIGTERM, _handle_wait_stop_signal)
                connected = asyncio.run(
                    wait_for_telegram_connection(config, logger, proxy_manager=proxy_manager)
                )
                signal.signal(signal.SIGTERM, prev_sigterm)
                if not connected or stop_requested:
                    return 1 if not connected else 0

            try:
                bot = PcRemoteBot(
                    config=config,
                    base_dir=base_dir,
                    proxy_manager=proxy_manager,
                    suppress_startup_notification=suppress_startup_notification,
                )
                if saved_state is not None:
                    bot.import_session_state(saved_state)

                app = bot.build_application()
                # Let python-telegram-bot handle SIGINT/SIGTERM to run _on_shutdown cleanly
                app.run_polling(drop_pending_updates=False, bootstrap_retries=2)
                asyncio.set_event_loop(None)

                if bot.next_proxy_url:
                    saved_state = bot.export_session_state()
                    config.runtime_proxy_url = bot.next_proxy_url
                    suppress_startup_notification = True
                    continue

                if bot.connection_lost:
                    saved_state = bot.export_session_state()
                    if config.runtime_proxy_url:
                        proxy_manager.mark_failed(config.runtime_proxy_url)
                        config.runtime_proxy_url = ""
                    suppress_startup_notification = True
                    continue

                return 0
            except InvalidToken:
                asyncio.set_event_loop(None)
                logger.error("Telegram rejected bot_token as invalid.")
                asyncio.run(
                    desktop.show_top_screen_banner(
                        "PC-Remote: Invalid Bot Token",
                        "Telegram rejected bot_token in config.json.",
                    )
                )
                return 1
            except (NetworkError, TimedOut) as exc:
                asyncio.set_event_loop(None)
                if config.runtime_proxy_url:
                    logger.warning(
                        "Telegram connection lost while using fallback proxy %s (%s). Re-entering wait loop...",
                        config.runtime_proxy_url,
                        exc,
                    )
                    proxy_manager.mark_failed(config.runtime_proxy_url)
                    config.runtime_proxy_url = ""
                else:
                    logger.warning("Telegram connection lost during polling (%s). Re-entering wait loop...", exc)
                suppress_startup_notification = True
                continue
    except KeyboardInterrupt:
        logger.info("Shutting down cleanly.")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
