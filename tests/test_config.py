import json
from pathlib import Path

import pytest

from pc_remote.config import AppConfig, ConfigError


def _write_cfg(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_load_valid_config_merges_defaults(tmp_path: Path) -> None:
    cfg_path = _write_cfg(
        tmp_path / "config.json",
        {
            "telegram": {
                "bot_token": "123456:ABCDEF_valid_token",
                "allowed_user_ids": [111222333],
            }
        },
    )
    cfg = AppConfig.load(cfg_path)
    assert cfg.bot_token == "123456:ABCDEF_valid_token"
    assert cfg.allowed_user_ids == [111222333]
    assert cfg.admin_chat_id == 111222333
    assert cfg.security["allow_shell"] is True
    assert cfg.files["max_download_size_mb"] == 48


def test_placeholder_token_raises(tmp_path: Path) -> None:
    cfg_path = _write_cfg(
        tmp_path / "config.json",
        {
            "telegram": {
                "bot_token": "YOUR_TELEGRAM_BOT_TOKEN_HERE",
                "allowed_user_ids": [111],
            }
        },
    )
    with pytest.raises(ConfigError):
        AppConfig.load(cfg_path)


def test_empty_allowed_users_raises(tmp_path: Path) -> None:
    cfg_path = _write_cfg(
        tmp_path / "config.json",
        {
            "telegram": {
                "bot_token": "123456:ABCDEF",
                "allowed_user_ids": [],
            }
        },
    )
    with pytest.raises(ConfigError):
        AppConfig.load(cfg_path)


def test_invalid_max_download_size_raises(tmp_path: Path) -> None:
    cfg_path = _write_cfg(
        tmp_path / "config.json",
        {
            "telegram": {"bot_token": "123456:ABCDEF", "allowed_user_ids": [1]},
            "files": {"max_download_size_mb": 100},
        },
    )
    with pytest.raises(ConfigError):
        AppConfig.load(cfg_path)


def test_reload_picks_up_disk_changes(tmp_path: Path) -> None:
    cfg_path = _write_cfg(
        tmp_path / "config.json",
        {
            "telegram": {"bot_token": "123456:ABCDEF", "allowed_user_ids": [1]},
            "security": {"allow_shell": True},
        },
    )
    cfg = AppConfig.load(cfg_path)
    assert cfg.security["allow_shell"] is True

    _write_cfg(
        cfg_path,
        {
            "telegram": {"bot_token": "123456:ABCDEF", "allowed_user_ids": [1, 2]},
            "security": {"allow_shell": False},
        },
    )
    cfg.reload()
    assert cfg.allowed_user_ids == [1, 2]
    assert cfg.security["allow_shell"] is False
