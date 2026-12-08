"""Configuration management for PC-Remote using config.json."""

from __future__ import annotations

import copy
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


DEFAULT_FALLBACK_PROXY_LISTS: list[str] = [
    "https://raw.githubusercontent.com/proxifly/free-proxy-list/refs/heads/main/proxies/protocols/socks5/data.json",
    "https://raw.githubusercontent.com/proxifly/free-proxy-list/refs/heads/main/proxies/protocols/socks4/data.json",
    "https://raw.githubusercontent.com/proxifly/free-proxy-list/refs/heads/main/proxies/protocols/https/data.json",
    "https://raw.githubusercontent.com/proxifly/free-proxy-list/refs/heads/main/proxies/protocols/http/data.json",
]

DEFAULT_CONFIG: dict[str, Any] = {
    "telegram": {
        "bot_token": "",
        "allowed_user_ids": [],
        "admin_chat_id": None,
        "proxy_url": "",
    },
    "connection": {
        "connect_timeout_seconds": 10,
        "retry_interval_seconds": 15,
        "notify_desktop_on_connection_error": True,
        "error_alert_cooldown_minutes": 5,
        "notify_desktop_on_reconnect": True,
        "fallback_proxy_enabled": True,
        "fallback_proxy_lists": list(DEFAULT_FALLBACK_PROXY_LISTS),
        "fallback_proxy_timeout_seconds": 5,
        "fallback_proxy_concurrency": 10,
        "fallback_proxy_max_candidates": 30,
        "fallback_proxy_auto_optimize": True,
        "fallback_proxy_benchmark_candidates": 60,
        "fallback_proxy_optimize_interval_seconds": 300,
    },
    "security": {
        "pin_code": "",
        "pin_session_minutes": 15,
        "confirm_dangerous_actions": True,
        "allow_shell": True,
        "shell_timeout_seconds": 30,
        "blocked_shell_patterns": [
            "rm -rf /",
            "mkfs",
            ":(){:|:&};:",
        ],
        "allow_power_actions": True,
        "allow_file_download": True,
        "allow_file_upload": True,
        "allow_file_delete": False,
        "allowed_paths": ["~"],
    },
    "files": {
        "default_browse_dir": "~",
        "upload_dir": "~/Downloads/TelegramRemote",
        "max_download_size_mb": 48,
    },
    "notifications": {
        "notify_on_startup": True,
        "notify_on_shutdown": True,
        "notify_unauthorized_access": True,
    },
    "monitoring": {
        "enable_resource_alerts": True,
        "check_interval_seconds": 60,
        "alert_cooldown_minutes": 15,
        "cpu_threshold_percent": 90,
        "ram_threshold_percent": 90,
        "disk_threshold_percent": 90,
        "battery_low_percent": 15,
    },
    "system": {
        "hostname_label": "My Linux PC",
        "quick_apps": {
            "Browser": "xdg-open https://google.com",
            "Terminal": "gnome-terminal",
            "Files": "nautilus ~",
        },
        "managed_services": [
            "ssh",
            "docker",
            "NetworkManager",
            "bluetooth",
        ],
        "ping_hosts": ["1.1.1.1", "8.8.8.8"],
    },
    "logging": {
        "level": "INFO",
        "file": "logs/pc_remote.log",
        "max_bytes": 5242880,
        "backup_count": 3,
    },
}


class ConfigError(ValueError):
    """Raised when config.json is missing or invalid."""


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge override values on top of base defaults."""
    merged = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], val)
        else:
            merged[key] = copy.deepcopy(val)
    return merged


def resolve_config_path(config_path: str | Path | None = None) -> Path:
    """Resolve the config.json path from argument, env var, or project root."""
    if config_path is not None:
        return Path(config_path).expanduser().resolve()
    env_path = os.environ.get("PC_REMOTE_CONFIG")
    if env_path:
        return Path(env_path).expanduser().resolve()
    return (Path(__file__).resolve().parent.parent / "config.json").resolve()


@dataclass
class AppConfig:
    """Typed wrapper around config.json with hot-reload support."""

    path: Path
    raw: dict[str, Any] = field(default_factory=dict)
    runtime_proxy_url: str = field(default="", init=False, repr=False)

    @classmethod
    def load(cls, config_path: str | Path | None = None) -> "AppConfig":
        """Load and validate configuration from JSON file."""
        resolved = resolve_config_path(config_path)
        if not resolved.exists():
            raise ConfigError(
                f"Config file not found: {resolved}\n"
                "Copy config.example.json to config.json and fill in bot_token & allowed_user_ids."
            )
        try:
            with resolved.open("r", encoding="utf-8") as fh:
                user_data = json.load(fh)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"Invalid JSON in {resolved}: {exc}") from exc

        if not isinstance(user_data, dict):
            raise ConfigError(f"Root of {resolved} must be a JSON object.")

        merged = _deep_merge(DEFAULT_CONFIG, user_data)
        cls._validate(merged)
        return cls(path=resolved, raw=merged)

    def reload(self) -> None:
        """Reload configuration in-place from disk."""
        fresh = self.load(self.path)
        self.raw = fresh.raw

    def save(self) -> None:
        """Persist current raw configuration back to disk."""
        with self.path.open("w", encoding="utf-8") as fh:
            json.dump(self.raw, fh, indent=2, ensure_ascii=False)
            fh.write("\n")

    @staticmethod
    def _validate(data: dict[str, Any]) -> None:
        tg = data.get("telegram", {})
        token = str(tg.get("bot_token", "")).strip()
        if not token or token == "YOUR_TELEGRAM_BOT_TOKEN_HERE":
            raise ConfigError("telegram.bot_token must be configured in config.json.")

        allowed = tg.get("allowed_user_ids", [])
        if not isinstance(allowed, list) or not allowed:
            raise ConfigError("telegram.allowed_user_ids must be a non-empty list of Telegram user IDs.")
        for uid in allowed:
            if not isinstance(uid, int):
                raise ConfigError(f"Invalid user ID in allowed_user_ids: {uid!r} (must be integer).")

        max_dl = data.get("files", {}).get("max_download_size_mb", 48)
        if not isinstance(max_dl, (int, float)) or max_dl <= 0 or max_dl > 50:
            raise ConfigError("files.max_download_size_mb must be between 1 and 50 (Telegram bot limit).")

    # --- Convenience properties ---
    @property
    def bot_token(self) -> str:
        return str(self.raw["telegram"]["bot_token"]).strip()

    @property
    def allowed_user_ids(self) -> list[int]:
        return [int(x) for x in self.raw["telegram"]["allowed_user_ids"]]

    @property
    def admin_chat_id(self) -> int:
        val = self.raw["telegram"].get("admin_chat_id")
        return int(val) if val is not None else self.allowed_user_ids[0]

    @property
    def proxy_url(self) -> str:
        return str(self.raw["telegram"].get("proxy_url", "") or "").strip()

    @property
    def effective_proxy_url(self) -> str:
        return self.runtime_proxy_url.strip() or self.proxy_url

    @property
    def connection(self) -> dict[str, Any]:
        return self.raw["connection"]

    @property
    def security(self) -> dict[str, Any]:
        return self.raw["security"]

    @property
    def files(self) -> dict[str, Any]:
        return self.raw["files"]

    @property
    def notifications(self) -> dict[str, Any]:
        return self.raw["notifications"]

    @property
    def monitoring(self) -> dict[str, Any]:
        return self.raw["monitoring"]

    @property
    def system(self) -> dict[str, Any]:
        return self.raw["system"]

    @property
    def logging_cfg(self) -> dict[str, Any]:
        return self.raw["logging"]

    @property
    def allowed_paths(self) -> list[Path]:
        paths = self.security.get("allowed_paths") or ["~"]
        return [Path(p).expanduser().resolve() for p in paths]

    @property
    def default_browse_dir(self) -> Path:
        return Path(self.files.get("default_browse_dir", "~")).expanduser().resolve()

    @property
    def upload_dir(self) -> Path:
        return Path(self.files.get("upload_dir", "~/Downloads/TelegramRemote")).expanduser().resolve()
