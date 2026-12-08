import asyncio
import json
import logging
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import main as app_main
from pc_remote.config import AppConfig


def _no_gui_banner_cls() -> MagicMock:
    inst = MagicMock()
    inst.start = AsyncMock(return_value=False)
    inst.update = AsyncMock()
    inst.finish = AsyncMock()
    return MagicMock(return_value=inst)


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
    fallback_mock = AsyncMock(return_value=(False, "No fallback proxy", False, None))

    async def _run() -> bool:
        with (
            patch.object(app_main, "check_telegram_connectivity", side_effect=fake_check),
            patch.object(app_main.ProxyFallbackManager, "find_working_proxy", fallback_mock),
            patch.object(app_main.desktop, "ProxyCheckBanner", _no_gui_banner_cls()),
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


def test_wait_for_telegram_uses_fallback_proxy_on_primary_failure(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    logger = logging.getLogger("test_conn_fallback")
    banner_mock = AsyncMock(return_value=True)

    async def _run() -> bool:
        with (
            patch.object(
                app_main,
                "check_telegram_connectivity",
                AsyncMock(return_value=(False, "Timed out", False)),
            ),
            patch.object(
                app_main.ProxyFallbackManager,
                "find_working_proxy",
                AsyncMock(return_value=(True, None, False, "socks5://1.2.3.4:1080")),
            ),
            patch.object(app_main.desktop, "ProxyCheckBanner", _no_gui_banner_cls()),
            patch.object(app_main.desktop, "show_top_screen_banner", banner_mock),
        ):
            return await app_main.wait_for_telegram_connection(cfg, logger)

    ok = asyncio.run(_run())
    assert ok is True
    assert cfg.runtime_proxy_url == "socks5://1.2.3.4:1080"
    assert cfg.effective_proxy_url == "socks5://1.2.3.4:1080"
    banner_mock.assert_not_awaited()


def test_wait_for_telegram_stops_on_fatal_token_from_fallback(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    logger = logging.getLogger("test_conn_fallback_fatal")
    banner_mock = AsyncMock(return_value=True)

    async def _run() -> bool:
        with (
            patch.object(
                app_main,
                "check_telegram_connectivity",
                AsyncMock(return_value=(False, "Timed out", False)),
            ),
            patch.object(
                app_main.ProxyFallbackManager,
                "find_working_proxy",
                AsyncMock(return_value=(False, "HTTP 401 Unauthorized", True, None)),
            ),
            patch.object(app_main.desktop, "ProxyCheckBanner", _no_gui_banner_cls()),
            patch.object(app_main.desktop, "show_top_screen_banner", banner_mock),
        ):
            return await app_main.wait_for_telegram_connection(cfg, logger)

    ok = asyncio.run(_run())
    assert ok is False
    assert cfg.runtime_proxy_url == ""
    banner_mock.assert_awaited_once()
    assert "Invalid Bot Token" in banner_mock.call_args.args[0]


def test_wait_for_telegram_cancel_banner_stops_probe_and_uses_vpn_if_up(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    logger = logging.getLogger("test_conn_cancel")

    banner_inst = MagicMock()

    async def fake_start(_title, _body, cancel_event: asyncio.Event) -> bool:
        cancel_event.set()
        return True

    banner_inst.start = AsyncMock(side_effect=fake_start)
    banner_inst.update = AsyncMock()
    banner_inst.finish = AsyncMock()

    calls = 0

    async def fake_check(_cfg: AppConfig):
        nonlocal calls
        calls += 1
        # Call 1 (initial): fail; Call 2 (after cancel): VPN connected!
        if calls == 1:
            return False, "Timed out", False
        return True, None, False

    async def _run() -> bool:
        with (
            patch.object(app_main, "check_telegram_connectivity", side_effect=fake_check),
            patch.object(app_main.desktop, "ProxyCheckBanner", return_value=banner_inst),
        ):
            return await app_main.wait_for_telegram_connection(cfg, logger)

    ok = asyncio.run(_run())
    assert ok is True
    assert cfg.runtime_proxy_url == ""
    banner_inst.finish.assert_awaited_once()
    assert "Connected" in banner_inst.finish.call_args.args[0]


def test_wait_for_telegram_recovers_mid_scan_when_vpn_connects(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    logger = logging.getLogger("test_conn_vpn_mid")

    banner_inst = MagicMock()
    banner_inst.start = AsyncMock(return_value=True)
    banner_inst.update = AsyncMock()
    banner_inst.finish = AsyncMock()

    async def _run() -> bool:
        with (
            patch.object(
                app_main,
                "check_telegram_connectivity",
                AsyncMock(return_value=(False, "Timed out", False)),
            ),
            patch.object(
                app_main.ProxyFallbackManager,
                "find_working_proxy",
                AsyncMock(return_value=(True, None, False, None)),
            ),
            patch.object(app_main.desktop, "ProxyCheckBanner", return_value=banner_inst),
        ):
            return await app_main.wait_for_telegram_connection(cfg, logger)

    ok = asyncio.run(_run())
    assert ok is True
    assert cfg.runtime_proxy_url == ""
    banner_inst.finish.assert_awaited_once()
    assert "Connected" in banner_inst.finish.call_args.args[0]
