"""Proxy helpers, SOCKS4/SOCKS4a transport, and public proxy-list fallback."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import random
import struct
import time
import typing
from urllib.parse import urlsplit

import httpcore
import httpx
from httpcore._backends.anyio import AnyIOBackend
from httpcore._exceptions import ConnectError
from telegram.ext import ApplicationBuilder
from telegram.request import HTTPXRequest

from pc_remote.config import AppConfig, DEFAULT_FALLBACK_PROXY_LISTS

SUPPORTED_PROXY_SCHEMES = frozenset({"socks5", "socks5h", "socks4", "socks4a", "https", "http"})
SOCKS4_SCHEMES = frozenset({"socks4", "socks4a"})


def parse_proxy_url(proxy_url: str) -> tuple[str, str, int] | None:
    """Validate and split a proxy URL into (scheme, host, port), or return None."""
    raw = str(proxy_url or "").strip()
    if not raw or "://" not in raw:
        return None
    try:
        parsed = urlsplit(raw)
        scheme = (parsed.scheme or "").lower()
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if scheme not in SUPPORTED_PROXY_SCHEMES or not host or port is None:
        return None
    if not (1 <= port <= 65535):
        return None
    return scheme, host, port


class Socks4NetworkBackend(AnyIOBackend):
    """AnyIO network backend tunneling TCP connections through a SOCKS4/SOCKS4a proxy."""

    def __init__(self, proxy_host: str, proxy_port: int) -> None:
        self.proxy_host = proxy_host
        self.proxy_port = proxy_port

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: typing.Iterable[tuple[int, int, int | bytes]] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        stream = await super().connect_tcp(
            self.proxy_host,
            self.proxy_port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )
        try:
            try:
                ip_bytes = ipaddress.IPv4Address(host).packed
                domain_bytes = b""
            except ValueError:
                # SOCKS4a: signal remote hostname resolution with 0.0.0.1
                ip_bytes = b"\x00\x00\x00\x01"
                domain_bytes = host.encode("idna") + b"\x00"

            request = b"\x04\x01" + struct.pack("!H", port) + ip_bytes + b"\x00" + domain_bytes
            await stream.write(request, timeout=timeout)

            reply = b""
            while len(reply) < 8:
                chunk = await stream.read(8 - len(reply), timeout=timeout)
                if not chunk:
                    raise ConnectError("SOCKS4 proxy closed connection during handshake.")
                reply += chunk

            if reply[1] != 0x5A:
                raise ConnectError(f"SOCKS4 proxy rejected connection (code {reply[1]}).")
            return stream
        except Exception:
            await stream.aclose()
            raise


def build_socks4_transport(proxy_url: str) -> httpx.AsyncHTTPTransport:
    """Create an httpx AsyncHTTPTransport backed by a SOCKS4/SOCKS4a proxy."""
    parsed = parse_proxy_url(proxy_url)
    if parsed is None or parsed[0] not in SOCKS4_SCHEMES:
        raise ValueError(f"Invalid SOCKS4 proxy URL: {proxy_url!r}")
    _, host, port = parsed
    transport = httpx.AsyncHTTPTransport()
    transport._pool = httpcore.AsyncConnectionPool(
        ssl_context=httpcore.default_ssl_context(),
        network_backend=Socks4NetworkBackend(host, port),
        max_connections=100,
        max_keepalive_connections=20,
        keepalive_expiry=5.0,
    )
    return transport


def build_httpx_client(
    proxy_url: str | None = None,
    timeout: float | httpx.Timeout = 10.0,
) -> httpx.AsyncClient:
    """Build an httpx.AsyncClient supporting direct, HTTP/HTTPS, SOCKS5, and SOCKS4 proxies."""
    clean_proxy = (proxy_url or "").strip()
    if not clean_proxy:
        return httpx.AsyncClient(timeout=timeout)
    parsed = parse_proxy_url(clean_proxy)
    if parsed is not None and parsed[0] in SOCKS4_SCHEMES:
        return httpx.AsyncClient(transport=build_socks4_transport(clean_proxy), timeout=timeout)
    return httpx.AsyncClient(proxy=clean_proxy, timeout=timeout)


def apply_proxy_to_builder(builder: ApplicationBuilder, proxy_url: str) -> ApplicationBuilder:
    """Apply HTTP/HTTPS/SOCKS5 or SOCKS4 proxy configuration to a PTB ApplicationBuilder."""
    clean_proxy = (proxy_url or "").strip()
    if not clean_proxy:
        return builder
    parsed = parse_proxy_url(clean_proxy)
    if parsed is not None and parsed[0] in SOCKS4_SCHEMES:
        req = HTTPXRequest(
            connect_timeout=15.0,
            read_timeout=20.0,
            write_timeout=15.0,
            pool_timeout=10.0,
            httpx_kwargs={"transport": build_socks4_transport(clean_proxy)},
        )
        updates_req = HTTPXRequest(
            connect_timeout=15.0,
            read_timeout=30.0,
            write_timeout=15.0,
            pool_timeout=10.0,
            httpx_kwargs={"transport": build_socks4_transport(clean_proxy)},
        )
        return builder.request(req).get_updates_request(updates_req)

    req = HTTPXRequest(
        proxy=clean_proxy,
        connect_timeout=15.0,
        read_timeout=20.0,
        write_timeout=15.0,
        pool_timeout=10.0,
    )
    updates_req = HTTPXRequest(
        proxy=clean_proxy,
        connect_timeout=15.0,
        read_timeout=30.0,
        write_timeout=15.0,
        pool_timeout=10.0,
    )
    return builder.request(req).get_updates_request(updates_req)


def parse_proxy_list_payload(payload: Any) -> list[str]:
    """Extract, validate, and deduplicate proxy URLs from a proxifly JSON payload."""
    if not isinstance(payload, list):
        return []

    seen: set[str] = set()
    result: list[str] = []
    for item in payload:
        candidate = ""
        if isinstance(item, str):
            candidate = item.strip()
        elif isinstance(item, dict):
            raw_proxy = item.get("proxy")
            if isinstance(raw_proxy, str) and raw_proxy.strip():
                candidate = raw_proxy.strip()
            else:
                proto = str(item.get("protocol", "") or "").strip().lower()
                ip = str(item.get("ip", "") or "").strip()
                port = item.get("port")
                if proto and ip and port is not None:
                    candidate = f"{proto}://{ip}:{port}"

        parsed = parse_proxy_url(candidate)
        if parsed is None:
            continue
        scheme, host, port = parsed
        normalized = f"{scheme}://{host}:{port}"
        if normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return result


class ProxyFallbackManager:
    """Fetches public proxy lists and probes for a working Telegram API proxy on failure."""

    def __init__(self, cache_ttl_seconds: float = 600.0) -> None:
        self.cache_ttl_seconds = cache_ttl_seconds
        self._buckets: list[list[str]] = []
        self._cached_urls: tuple[str, ...] = ()
        self._last_fetch_ts: float = 0.0
        self._failed: set[str] = set()
        self._verified_pool: dict[str, float] = {}
        self._last_working: str | None = None
        self._last_working_latency_ms: float | None = None

    @property
    def last_working_proxy(self) -> str | None:
        return self._last_working

    @property
    def last_working_latency_ms(self) -> float | None:
        return self._last_working_latency_ms

    def mark_failed(self, proxy_url: str) -> None:
        """Record a proxy URL as dead/unusable for the current cache cycle."""
        clean = (proxy_url or "").strip()
        if not clean:
            return
        self._failed.add(clean)
        self._verified_pool.pop(clean, None)
        if self._last_working == clean:
            self._last_working = None
            self._last_working_latency_ms = None

    def _record_working(self, proxy_url: str, latency_ms: float) -> None:
        self._failed.discard(proxy_url)
        self._verified_pool[proxy_url] = latency_ms
        self._last_working = proxy_url
        self._last_working_latency_ms = latency_ms

    @staticmethod
    def _get_list_urls(config: AppConfig) -> list[str]:
        raw_lists = config.connection.get("fallback_proxy_lists")
        if isinstance(raw_lists, list):
            urls = [str(u).strip() for u in raw_lists if str(u).strip()]
            if urls:
                return urls
        return list(DEFAULT_FALLBACK_PROXY_LISTS)

    async def _fetch_single_list(
        self,
        client: httpx.AsyncClient,
        url: str,
        logger: logging.Logger | None,
    ) -> list[str]:
        try:
            resp = await client.get(url)
            resp.raise_for_status()
            proxies = parse_proxy_list_payload(resp.json())
            random.shuffle(proxies)
            return proxies
        except Exception as exc:
            if logger:
                logger.debug("Failed to fetch proxy list %s: %s", url, exc)
            return []

    async def _fetch_buckets(
        self,
        urls: list[str],
        fallback_fetch_proxy: str | None,
        timeout: float,
        logger: logging.Logger | None,
    ) -> list[list[str]]:
        fetch_timeout = max(timeout, 10.0)
        async with build_httpx_client(None, timeout=fetch_timeout) as client:
            buckets = await asyncio.gather(*(self._fetch_single_list(client, u, logger) for u in urls))

        if any(buckets) or not fallback_fetch_proxy:
            return list(buckets)

        # Retry fetching lists through the user's configured proxy if direct GitHub access failed
        try:
            async with build_httpx_client(fallback_fetch_proxy, timeout=fetch_timeout) as client:
                buckets = await asyncio.gather(*(self._fetch_single_list(client, u, logger) for u in urls))
            return list(buckets)
        except Exception as exc:
            if logger:
                logger.debug("Fallback-proxy list fetch failed: %s", exc)
            return list(buckets)

    async def _ensure_candidates(
        self,
        config: AppConfig,
        timeout: float,
        logger: logging.Logger | None,
    ) -> None:
        urls = self._get_list_urls(config)
        url_tuple = tuple(urls)
        now = time.monotonic()

        remaining = sum(1 for bucket in self._buckets for p in bucket if p not in self._failed)
        expired = (now - self._last_fetch_ts) >= self.cache_ttl_seconds
        if self._buckets and url_tuple == self._cached_urls and not expired and remaining > 0:
            return

        buckets = await self._fetch_buckets(urls, config.proxy_url or None, timeout, logger)
        if any(buckets):
            self._buckets = buckets
            self._cached_urls = url_tuple
            self._last_fetch_ts = now
            self._failed.clear()
        elif not self._buckets:
            self._cached_urls = url_tuple

    def _select_batch(self, max_candidates: int, exclude: set[str] | None = None) -> list[str]:
        """Select up to max_candidates un-failed proxies, favoring the first list (SOCKS5) while sampling others."""
        if max_candidates <= 0 or not self._buckets:
            return []

        skip = self._failed | (exclude or set())
        available_buckets = [[p for p in bucket if p not in skip] for bucket in self._buckets]
        available_buckets = [b for b in available_buckets if b]
        if not available_buckets:
            return []

        selected: list[str] = []
        seen: set[str] = set()

        def _append(proxy: str) -> None:
            if proxy not in seen and len(selected) < max_candidates:
                seen.add(proxy)
                selected.append(proxy)

        # Reserve up to half the batch for the primary list (e.g. SOCKS5) for fast connection
        primary = available_buckets[0]
        others = available_buckets[1:]
        primary_quota = max_candidates if not others else max(1, max_candidates // 2)
        for proxy in primary[:primary_quota]:
            _append(proxy)

        # Round-robin across secondary protocols (SOCKS4, HTTPS, HTTP)
        if others and len(selected) < max_candidates:
            max_other_len = max(len(b) for b in others)
            for idx in range(max_other_len):
                for bucket in others:
                    if idx < len(bucket):
                        _append(bucket[idx])
                        if len(selected) >= max_candidates:
                            return selected

        # Top up from primary remainder if secondary buckets were smaller than their share
        for proxy in primary[primary_quota:]:
            _append(proxy)
            if len(selected) >= max_candidates:
                break

        return selected

    async def probe_proxy(self, bot_token: str, proxy_url: str, timeout: float) -> tuple[bool, str | None, bool]:
        """Verify Telegram Bot API reachability via a specific proxy URL with a hard wall-clock timeout."""
        url = f"https://api.telegram.org/bot{bot_token}/getMe"
        client = build_httpx_client(proxy_url, timeout=timeout)
        try:
            resp = await asyncio.wait_for(client.get(url), timeout=timeout + 1.5)
            if resp.status_code == 200:
                return True, None, False
            if resp.status_code == 401:
                return False, "Telegram rejected bot_token (HTTP 401 Unauthorized).", True
            return False, f"HTTP {resp.status_code}", False
        except asyncio.TimeoutError:
            return False, "Proxy probe timed out", False
        except Exception as exc:
            return False, str(exc) or exc.__class__.__name__, False
        finally:
            try:
                await asyncio.wait_for(client.aclose(), timeout=1.0)
            except Exception:
                pass

    async def probe_proxy_timed(
        self,
        bot_token: str,
        proxy_url: str,
        timeout: float,
    ) -> tuple[bool, str | None, bool, float]:
        """Probe a proxy and measure round-trip latency in milliseconds."""
        t0 = time.perf_counter()
        ok, err, fatal = await self.probe_proxy(bot_token, proxy_url, timeout)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return ok, err, fatal, elapsed_ms

    async def find_working_proxy(
        self,
        config: AppConfig,
        logger: logging.Logger | None = None,
        *,
        cancel_event: asyncio.Event | None = None,
        progress_cb: typing.Callable[[int, int], typing.Awaitable[None]] | None = None,
        primary_check_cb: typing.Callable[[], typing.Awaitable[tuple[bool, str | None, bool]]] | None = None,
    ) -> tuple[bool, str | None, bool, str | None]:
        """
        Test proxies and connect immediately to the first working one found.
        Returns (ok, error_detail, is_fatal_token_error, working_proxy_url).
        When primary_check_cb succeeds mid-scan (e.g. VPN connected), returns (True, None, False, None).
        """
        if cancel_event is not None and cancel_event.is_set():
            return False, "Cancelled by user.", False, None

        conn_cfg = config.connection
        timeout = max(1.0, float(conn_cfg.get("fallback_proxy_timeout_seconds", 5)))
        concurrency = max(1, min(50, int(conn_cfg.get("fallback_proxy_concurrency", 10))))
        max_candidates = max(1, int(conn_cfg.get("fallback_proxy_max_candidates", 30)))

        # 1. Re-test previously working fallback proxy first
        if self._last_working and self._last_working not in self._failed:
            ok, err, fatal, latency_ms = await self.probe_proxy_timed(config.bot_token, self._last_working, timeout)
            if ok:
                self._record_working(self._last_working, latency_ms)
                return True, None, False, self._last_working
            if fatal:
                return False, err, True, None
            self.mark_failed(self._last_working)

        # 2. Try already-verified faster backup proxies before scanning unverified lists
        for backup_proxy, _ in sorted(self._verified_pool.items(), key=lambda kv: kv[1]):
            if cancel_event is not None and cancel_event.is_set():
                return False, "Cancelled by user.", False, None
            if backup_proxy in self._failed:
                continue
            ok, err, fatal, latency_ms = await self.probe_proxy_timed(config.bot_token, backup_proxy, timeout)
            if ok:
                self._record_working(backup_proxy, latency_ms)
                return True, None, False, backup_proxy
            if fatal:
                return False, err, True, None
            self.mark_failed(backup_proxy)

        await self._ensure_candidates(config, timeout, logger)
        if cancel_event is not None and cancel_event.is_set():
            return False, "Cancelled by user.", False, None

        candidates = self._select_batch(max_candidates)
        if not candidates:
            return False, "No candidate proxies available from fallback proxy lists.", False, None

        if logger:
            logger.info("Probing up to %d fallback proxies (connecting to first working)...", len(candidates))

        async def _probe_one(proxy_url: str) -> tuple[str, bool, str | None, bool, float]:
            ok, err, fatal, latency_ms = await self.probe_proxy_timed(config.bot_token, proxy_url, timeout)
            return proxy_url, ok, err, fatal, latency_ms

        tested = 0
        for start in range(0, len(candidates), concurrency):
            if cancel_event is not None and cancel_event.is_set():
                return False, "Cancelled by user.", False, None

            # Re-check primary (e.g. VPN came online) between waves
            if start > 0 and primary_check_cb is not None:
                p_ok, p_err, p_fatal = await primary_check_cb()
                if p_ok:
                    return True, None, False, None
                if p_fatal:
                    return False, p_err, True, None

            if progress_cb is not None:
                await progress_cb(tested, len(candidates))

            chunk = candidates[start : start + concurrency]
            probe_tasks = {asyncio.create_task(_probe_one(p)) for p in chunk}
            cancel_task = asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None
            pending: set[asyncio.Task[Any]] = set(probe_tasks)
            if cancel_task is not None:
                pending.add(cancel_task)

            try:
                while probe_tasks:
                    done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                    if cancel_task is not None and cancel_task in done:
                        return False, "Cancelled by user.", False, None
                    for task in done:
                        if task is cancel_task:
                            continue
                        probe_tasks.discard(task)
                        tested += 1
                        if task.cancelled():
                            continue
                        exc = task.exception()
                        if exc is not None:
                            continue
                        proxy_url, ok, err, fatal, latency_ms = task.result()
                        if fatal:
                            return False, err, True, None
                        if ok:
                            self._record_working(proxy_url, latency_ms)
                            return True, None, False, proxy_url
                        self.mark_failed(proxy_url)
            finally:
                for task in list(probe_tasks) + ([cancel_task] if cancel_task is not None else []):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*probe_tasks, *( [cancel_task] if cancel_task is not None else [] ), return_exceptions=True)

        return False, f"Tested {len(candidates)} fallback proxies without success.", False, None

    async def find_faster_proxy(
        self,
        config: AppConfig,
        current_proxy: str,
        logger: logging.Logger | None = None,
    ) -> tuple[str | None, float | None, float | None]:
        """
        Benchmark remaining proxies in the background to find one meaningfully faster
        than current_proxy (VPN 'Fastest' mode).
        Returns (best_proxy_url, best_latency_ms, current_latency_ms).
        """
        conn_cfg = config.connection
        timeout = max(1.0, float(conn_cfg.get("fallback_proxy_timeout_seconds", 5)))
        concurrency = max(1, min(50, int(conn_cfg.get("fallback_proxy_concurrency", 10))))
        benchmark_count = max(1, int(conn_cfg.get("fallback_proxy_benchmark_candidates", 60)))

        cur_ok, _, cur_fatal, current_ms = await self.probe_proxy_timed(config.bot_token, current_proxy, timeout)
        if cur_fatal:
            return None, None, None
        if cur_ok:
            self._record_working(current_proxy, current_ms)
        else:
            self.mark_failed(current_proxy)

        await self._ensure_candidates(config, timeout, logger)
        batch = self._select_batch(benchmark_count, exclude={current_proxy})
        # Also include known backup proxies not equal to current_proxy
        seen = set(batch)
        candidates = [p for p in self._verified_pool if p != current_proxy and p not in self._failed and p not in seen]
        candidates.extend(batch)
        candidates = candidates[:benchmark_count]
        if not candidates:
            return None, None, current_ms if cur_ok else None

        if logger:
            logger.debug(
                "Background proxy benchmark: testing %d candidates (current %s = %.0fms)...",
                len(candidates),
                current_proxy,
                current_ms if cur_ok else -1,
            )

        best_proxy: str | None = None
        best_ms: float | None = None

        async def _probe_one(proxy_url: str) -> tuple[str, bool, bool, float]:
            ok, _, fatal, latency_ms = await self.probe_proxy_timed(config.bot_token, proxy_url, timeout)
            return proxy_url, ok, fatal, latency_ms

        for start in range(0, len(candidates), concurrency):
            chunk = candidates[start : start + concurrency]
            results = await asyncio.gather(*(_probe_one(p) for p in chunk), return_exceptions=True)
            for res in results:
                if isinstance(res, BaseException):
                    continue
                proxy_url, ok, fatal, latency_ms = res
                if fatal:
                    return None, None, None
                if ok:
                    self._verified_pool[proxy_url] = latency_ms
                    if best_ms is None or latency_ms < best_ms:
                        best_proxy = proxy_url
                        best_ms = latency_ms
                else:
                    self.mark_failed(proxy_url)
            await asyncio.sleep(0.05)

        if not best_proxy or best_ms is None:
            return None, None, current_ms if cur_ok else None

        # If current proxy died during benchmark, switch immediately to best working proxy
        if not cur_ok:
            self._record_working(best_proxy, best_ms)
            return best_proxy, best_ms, None

        # Require meaningful improvement (at least 25% and 100ms faster) to avoid churn
        if best_ms < current_ms * 0.75 and (current_ms - best_ms) >= 100.0:
            confirm_ok, _, confirm_fatal, confirm_ms = await self.probe_proxy_timed(
                config.bot_token, best_proxy, timeout
            )
            if confirm_fatal:
                return None, None, None
            if confirm_ok and confirm_ms < current_ms * 0.85:
                self._record_working(best_proxy, confirm_ms)
                return best_proxy, confirm_ms, current_ms

        return None, None, current_ms
