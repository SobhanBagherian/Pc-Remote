import asyncio
import json
import struct
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpcore
import httpx
import pytest
from telegram.ext import ApplicationBuilder

from pc_remote.bot import PcRemoteBot
from pc_remote.config import AppConfig, DEFAULT_FALLBACK_PROXY_LISTS
from pc_remote.proxy import (
    ProxyFallbackManager,
    Socks4NetworkBackend,
    apply_proxy_to_builder,
    build_httpx_client,
    parse_proxy_list_payload,
    parse_proxy_url,
)


def _make_cfg(tmp_path: Path, **conn_overrides: object) -> AppConfig:
    p = tmp_path / "config.json"
    p.write_text(
        json.dumps(
            {
                "telegram": {
                    "bot_token": "123456:TEST_TOKEN",
                    "allowed_user_ids": [42],
                    "proxy_url": "",
                },
                "connection": conn_overrides,
            }
        ),
        encoding="utf-8",
    )
    return AppConfig.load(p)


def test_default_fallback_proxy_lists_configured(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    assert cfg.connection["fallback_proxy_enabled"] is True
    assert cfg.connection["fallback_proxy_lists"] == DEFAULT_FALLBACK_PROXY_LISTS
    assert len(DEFAULT_FALLBACK_PROXY_LISTS) == 4


def test_parse_proxy_url_and_payload() -> None:
    assert parse_proxy_url("socks5://1.2.3.4:1080") == ("socks5", "1.2.3.4", 1080)
    assert parse_proxy_url("socks4://5.6.7.8:4145") == ("socks4", "5.6.7.8", 4145)
    assert parse_proxy_url("https://9.9.9.9:8443") == ("https", "9.9.9.9", 8443)
    assert parse_proxy_url("http://8.8.8.8:8080") == ("http", "8.8.8.8", 8080)
    assert parse_proxy_url("ftp://1.2.3.4:21") is None
    assert parse_proxy_url("not-a-url") is None

    payload = [
        {"proxy": "socks5://10.0.0.1:1080", "protocol": "socks5", "ip": "10.0.0.1", "port": 1080},
        {"proxy": "socks5://10.0.0.1:1080"},  # duplicate
        {"protocol": "socks4", "ip": "10.0.0.2", "port": 4145},
        {"proxy": "invalid-entry"},
        "http://10.0.0.3:3128",
    ]
    parsed = parse_proxy_list_payload(payload)
    assert parsed == [
        "socks5://10.0.0.1:1080",
        "socks4://10.0.0.2:4145",
        "http://10.0.0.3:3128",
    ]


def test_build_httpx_client_and_builder_support_socks4(tmp_path: Path) -> None:
    async def _run() -> None:
        async with build_httpx_client("socks4://127.0.0.1:4145", timeout=2.0) as client:
            assert isinstance(client._transport, httpx.AsyncHTTPTransport)
            assert isinstance(client._transport._pool._network_backend, Socks4NetworkBackend)

    asyncio.run(_run())

    builder = ApplicationBuilder().token("123456:ABCDEF_valid_token")
    app = apply_proxy_to_builder(builder, "socks4://127.0.0.1:4145").build()
    assert app is not None

    cfg = _make_cfg(tmp_path)
    cfg.runtime_proxy_url = "socks4://127.0.0.1:4145"
    bot = PcRemoteBot(cfg, tmp_path)
    bot_app = bot.build_application()
    assert bot_app is not None


def test_socks4_handshake_success_and_rejection() -> None:
    class FakeStream:
        def __init__(self, reply: bytes) -> None:
            self.reply = reply
            self.sent = b""
            self.closed = False

        async def write(self, data: bytes, timeout: float | None = None) -> None:
            self.sent += data

        async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
            chunk = self.reply[:max_bytes]
            self.reply = self.reply[max_bytes:]
            return chunk

        async def aclose(self) -> None:
            self.closed = True

    async def _run() -> None:
        ok_stream = FakeStream(b"\x00\x5a" + struct.pack("!H", 443) + b"\x00\x00\x00\x00")
        backend = Socks4NetworkBackend("127.0.0.1", 4145)
        with patch("pc_remote.proxy.AnyIOBackend.connect_tcp", AsyncMock(return_value=ok_stream)):
            stream = await backend.connect_tcp("api.telegram.org", 443, timeout=2.0)
        assert stream is ok_stream
        assert ok_stream.sent.startswith(b"\x04\x01" + struct.pack("!H", 443) + b"\x00\x00\x00\x01\x00api.telegram.org\x00")

        bad_stream = FakeStream(b"\x00\x5b\x00\x00\x00\x00\x00\x00")
        with patch("pc_remote.proxy.AnyIOBackend.connect_tcp", AsyncMock(return_value=bad_stream)):
            with pytest.raises(httpcore.ConnectError):
                await backend.connect_tcp("149.154.167.220", 443, timeout=2.0)
        assert bad_stream.closed is True

    asyncio.run(_run())


def test_proxy_fallback_manager_finds_working_proxy_and_skips_failed(tmp_path: Path) -> None:
    cfg = _make_cfg(
        tmp_path,
        fallback_proxy_concurrency=2,
        fallback_proxy_max_candidates=6,
        fallback_proxy_timeout_seconds=1,
    )
    manager = ProxyFallbackManager()

    fake_buckets = [
        ["socks5://10.0.0.1:1080", "socks5://10.0.0.2:1080"],
        ["socks4://10.0.0.3:4145"],
        ["https://10.0.0.4:8443"],
        ["http://10.0.0.5:8080"],
    ]

    async def fake_probe(_token: str, proxy_url: str, _timeout: float):
        if proxy_url == "http://10.0.0.5:8080":
            return True, None, False
        return False, "timeout", False

    async def _run() -> None:
        with (
            patch.object(manager, "_fetch_buckets", AsyncMock(return_value=fake_buckets)),
            patch.object(manager, "probe_proxy", side_effect=fake_probe),
        ):
            ok, err, fatal, found = await manager.find_working_proxy(cfg)
            assert ok is True
            assert err is None
            assert fatal is False
            assert found == "http://10.0.0.5:8080"
            assert manager.last_working_proxy == "http://10.0.0.5:8080"

            # Calling again reuses last_working_proxy first
            ok2, _, _, found2 = await manager.find_working_proxy(cfg)
            assert ok2 is True
            assert found2 == "http://10.0.0.5:8080"

            # Marking it failed clears last_working_proxy
            manager.mark_failed("http://10.0.0.5:8080")
            assert manager.last_working_proxy is None

    asyncio.run(_run())


def test_find_faster_proxy_switches_only_on_meaningful_speedup(tmp_path: Path) -> None:
    cfg = _make_cfg(
        tmp_path,
        fallback_proxy_concurrency=2,
        fallback_proxy_benchmark_candidates=4,
        fallback_proxy_timeout_seconds=1,
    )
    manager = ProxyFallbackManager()
    manager._buckets = [
        ["socks5://10.0.0.2:1080", "socks5://10.0.0.3:1080", "socks5://10.0.0.4:1080"],
    ]
    manager._cached_urls = tuple(DEFAULT_FALLBACK_PROXY_LISTS)
    manager._last_fetch_ts = 10**12

    latencies = {
        "socks5://10.0.0.1:1080": 800.0,
        "socks5://10.0.0.2:1080": 750.0,  # too close (not >=25% and >=100ms faster)
        "socks5://10.0.0.3:1080": 200.0,  # significantly faster!
    }

    async def fake_timed(_token: str, proxy_url: str, _timeout: float):
        if proxy_url in latencies:
            return True, None, False, latencies[proxy_url]
        return False, "timeout", False, 1000.0

    async def _run() -> None:
        with patch.object(manager, "probe_proxy_timed", side_effect=fake_timed):
            best, best_ms, cur_ms = await manager.find_faster_proxy(cfg, "socks5://10.0.0.1:1080")
            assert best == "socks5://10.0.0.3:1080"
            assert best_ms == 200.0
            assert cur_ms == 800.0
            assert "socks5://10.0.0.2:1080" in manager._verified_pool

            # Now current is 200ms and only 750ms backup exists -> should NOT switch
            best2, _, _ = await manager.find_faster_proxy(cfg, "socks5://10.0.0.3:1080")
            assert best2 is None

    asyncio.run(_run())


def test_find_working_proxy_prefers_fastest_verified_backup(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path, fallback_proxy_timeout_seconds=1)
    manager = ProxyFallbackManager()
    manager._verified_pool = {
        "socks5://10.0.0.9:1080": 900.0,
        "socks5://10.0.0.8:1080": 150.0,
    }

    async def fake_timed(_token: str, proxy_url: str, _timeout: float):
        return True, None, False, manager._verified_pool[proxy_url]

    async def _run() -> None:
        with patch.object(manager, "probe_proxy_timed", side_effect=fake_timed):
            ok, _, fatal, picked = await manager.find_working_proxy(cfg)
            assert ok is True
            assert fatal is False
            assert picked == "socks5://10.0.0.8:1080"

    asyncio.run(_run())


def test_find_working_proxy_respects_cancel_and_primary_recovery(tmp_path: Path) -> None:
    cfg = _make_cfg(
        tmp_path,
        fallback_proxy_concurrency=1,
        fallback_proxy_max_candidates=4,
        fallback_proxy_timeout_seconds=1,
    )
    manager = ProxyFallbackManager()
    manager._buckets = [["socks5://10.0.0.1:1080", "socks5://10.0.0.2:1080"]]
    manager._cached_urls = tuple(DEFAULT_FALLBACK_PROXY_LISTS)
    manager._last_fetch_ts = 10**12

    async def slow_probe(_token: str, _proxy_url: str, _timeout: float):
        await asyncio.sleep(2.0)
        return False, "timeout", False

    async def _run_cancel() -> None:
        cancel_ev = asyncio.Event()

        async def _trigger():
            await asyncio.sleep(0.05)
            cancel_ev.set()

        with patch.object(manager, "probe_proxy", side_effect=slow_probe):
            t = asyncio.create_task(_trigger())
            ok, err, fatal, found = await manager.find_working_proxy(cfg, cancel_event=cancel_ev)
            await t
            assert ok is False
            assert fatal is False
            assert found is None
            assert "cancel" in (err or "").lower()

    asyncio.run(_run_cancel())

    # Mid-scan primary (VPN) recovery stops proxy scanning and returns (True, None, False, None)
    manager2 = ProxyFallbackManager()
    manager2._buckets = [["socks5://10.0.0.1:1080", "socks5://10.0.0.2:1080"]]
    manager2._cached_urls = tuple(DEFAULT_FALLBACK_PROXY_LISTS)
    manager2._last_fetch_ts = 10**12

    async def _run_primary_recovery() -> None:
        with patch.object(manager2, "probe_proxy", AsyncMock(return_value=(False, "err", False))):
            ok, err, fatal, found = await manager2.find_working_proxy(
                cfg,
                primary_check_cb=AsyncMock(return_value=(True, None, False)),
            )
            assert ok is True
            assert err is None
            assert fatal is False
            assert found is None

    asyncio.run(_run_primary_recovery())
