"""Entry point for PC-Remote Telegram Bot with connection preflight & desktop alerts."""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
import time
from pathlib import Path

import httpx
from telegram.error import InvalidToken, NetworkError, TimedOut

from pc_remote.bot import PcRemoteBot
from pc_remote.config import AppConfig, ConfigError
from pc_remote.modules import desktop
from pc_remote.utils import setup_logging


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="PC-Remote Telegram Bot")
    parser.add_argument(
        "-c",
        "--config",
        default=None,
        help="Path to config.json (defaults to ./config.json or $PC_REMOTE_CONFIG)",
    )
    return parser.parse_args()


async def check_telegram_connectivity(config: AppConfig) -> tuple[bool, str | None, bool]:
    """
    Verify connectivity to Telegram Bot API (respecting config.proxy_url).
    Returns (is_connected, error_detail, is_fatal_token_error).
    """
    conn_cfg = config.connection
    timeout = float(conn_cfg.get("connect_timeout_seconds", 10))
    proxy = config.proxy_url or None
    url = f"https://api.telegram.org/bot{config.bot_token}/getMe"

    try:
        async with httpx.AsyncClient(proxy=proxy, timeout=timeout) as client:
            resp = await client.get(url)
        if resp.status_code == 200:
            return True, None, False
        if resp.status_code == 401:
            return False, "Telegram rejected bot_token (HTTP 401 Unauthorized).", True
        return False, f"Unexpected Telegram API status: HTTP {resp.status_code}", False
    except Exception as exc:
        return False, str(exc) or exc.__class__.__name__, False


async def wait_for_telegram_connection(config: AppConfig, logger: logging.Logger) -> bool:
    """
    Wait until Telegram API is reachable, showing a top-of-screen alert banner on failure.
    Returns True when connected, False if fatal token error occurs.
    """
    had_failure = False
    last_banner_ts = 0.0

    while True:
        # Allow live config.json edits (e.g. adding proxy_url) while offline
        try:
            config.reload()
        except ConfigError as exc:
            logger.debug("Config reload skipped during retry: %s", exc)

        ok, err_detail, fatal = await check_telegram_connectivity(config)
        if ok:
            if had_failure and config.connection.get("notify_desktop_on_reconnect", True):
                await desktop.send_desktop_notification(
                    "PC-Remote: Connected",
                    "Connection to Telegram has been restored.",
                    urgency="normal",
                )
            return True

        if fatal:
            logger.error("Fatal Telegram configuration error: %s", err_detail)
            await desktop.show_top_screen_banner(
                "PC-Remote: Invalid Bot Token",
                err_detail or "Check telegram.bot_token in config.json.",
            )
            return False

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
            if now - last_banner_ts >= cooldown_sec:
                shown = await desktop.show_top_screen_banner(
                    "PC-Remote: Telegram Connection Failed",
                    "Could not reach Telegram. Enable your VPN or set proxy_url in config.json. Retrying in background...",
                )
                # Only start cooldown once the desktop session was actually ready to display the banner
                if shown:
                    last_banner_ts = now

        await asyncio.sleep(retry_sec)


def main() -> int:
    args = parse_args()
    base_dir = Path(__file__).resolve().parent

    try:
        config = AppConfig.load(args.config)
    except ConfigError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    logger = setup_logging(config, base_dir)
    logger.info("Loaded configuration from %s", config.path)

    stop_requested = False

    def _handle_wait_stop_signal(signum: int, _frame: object) -> None:
        nonlocal stop_requested
        stop_requested = True
        logger.info("Received signal %s while waiting for connection; exiting...", signum)
        raise KeyboardInterrupt

    try:
        while not stop_requested:
            prev_sigterm = signal.signal(signal.SIGTERM, _handle_wait_stop_signal)
            connected = asyncio.run(wait_for_telegram_connection(config, logger))
            signal.signal(signal.SIGTERM, prev_sigterm)
            if not connected or stop_requested:
                return 1 if not connected else 0

            try:
                bot = PcRemoteBot(config=config, base_dir=base_dir)
                app = bot.build_application()
                # Let python-telegram-bot handle SIGINT/SIGTERM to run _on_shutdown cleanly
                app.run_polling(drop_pending_updates=False, bootstrap_retries=2)
                return 0
            except InvalidToken:
                logger.error("Telegram rejected bot_token as invalid.")
                asyncio.run(
                    desktop.show_top_screen_banner(
                        "PC-Remote: Invalid Bot Token",
                        "Telegram rejected bot_token in config.json.",
                    )
                )
                return 1
            except (NetworkError, TimedOut) as exc:
                logger.warning("Telegram connection lost during polling (%s). Re-entering wait loop...", exc)
                continue
    except KeyboardInterrupt:
        logger.info("Shutting down cleanly.")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
