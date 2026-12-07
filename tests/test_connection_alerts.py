import asyncio
import json
import logging
from pathlib import Path
from unittest.mock import AsyncMock, patch

import main as app_main
from pc_remote.config import AppConfig


def _make_cfg(tmp_path: Path, proxy_url: str = "") -> AppConfig:
    p = tmp_path / "config.json"
    p.write_text(
        json.dumps(
            {
                "telegram": {
                    "bot_token": "123456:TEST",
                    "allowed_user_ids": [1],
                    "proxy_url": proxy_url,
                },
                "connection": {
                    "connect_timeout_seconds": 2,
                    "retry_interval_seconds": 1,
                    "notify_desktop_on_connection_error": True,
                    "error_alert_cooldown_minutes": 5,
                    "notify_desktop_on_reconnect": True,
                },
            }
        ),
        encoding="utf-8",
    )
    return AppConfig.load(p)


def test_wait_for_telegram_shows_banner_then_recovers(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    logger = logging.getLogger("test_conn")

    calls = 0

    async def fake_check(_cfg: AppConfig):
        nonlocal calls
        calls += 1
        if calls == 1:
            return False, "Connection timed out", False
        return True, None, False

    banner_mock = AsyncMock(return_value=True)
    notify_mock = AsyncMock(return_value=(True, "ok"))

    async def _run() -> bool:
        with (
            patch.object(app_main, "check_telegram_connectivity", side_effect=fake_check),
            patch.object(app_main.desktop, "show_top_screen_banner", banner_mock),
            patch.object(app_main.desktop, "send_desktop_notification", notify_mock),
            patch.object(app_main.asyncio, "sleep", AsyncMock()),
        ):
            return await app_main.wait_for_telegram_connection(cfg, logger)

    ok = asyncio.run(_run())
    assert ok is True
    assert calls == 2
    banner_mock.assert_awaited_once()
    assert "Connection Failed" in banner_mock.call_args.args[0]
    notify_mock.assert_awaited_once()
    assert "Connected" in notify_mock.call_args.args[0]


def test_wait_for_telegram_stops_on_fatal_token_error(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    logger = logging.getLogger("test_conn_fatal")
    banner_mock = AsyncMock(return_value=True)

    async def fake_check(_cfg: AppConfig):
        return False, "HTTP 401 Unauthorized", True

    async def _run() -> bool:
        with (
            patch.object(app_main, "check_telegram_connectivity", side_effect=fake_check),
            patch.object(app_main.desktop, "show_top_screen_banner", banner_mock),
        ):
            return await app_main.wait_for_telegram_connection(cfg, logger)

    ok = asyncio.run(_run())
    assert ok is False
    banner_mock.assert_awaited_once()
    assert "Invalid Bot Token" in banner_mock.call_args.args[0]
