import json
from pathlib import Path

from pc_remote.auth import AuthManager
from pc_remote.config import AppConfig


def _make_config(tmp_path: Path, pin: str = "") -> AppConfig:
    p = tmp_path / "config.json"
    p.write_text(
        json.dumps(
            {
                "telegram": {"bot_token": "123:ABC", "allowed_user_ids": [100, 200]},
                "security": {"pin_code": pin, "pin_session_minutes": 10},
            }
        ),
        encoding="utf-8",
    )
    return AppConfig.load(p)


def test_user_whitelist_and_unauthorized_notify_once(tmp_path: Path) -> None:
    auth = AuthManager(_make_config(tmp_path))
    assert auth.is_user_allowed(100) is True
    assert auth.is_user_allowed(999) is False
    assert auth.is_user_allowed(None) is False

    assert auth.should_notify_unauthorized(999) is True
    assert auth.should_notify_unauthorized(999) is False


def test_pin_lock_and_verify(tmp_path: Path) -> None:
    auth = AuthManager(_make_config(tmp_path, pin="4321"))
    assert auth.has_pin() is True
    assert auth.is_pin_unlocked(100) is False
    assert auth.verify_pin(100, "0000") is False
    assert auth.verify_pin(100, "4321") is True
    assert auth.is_pin_unlocked(100) is True

    auth.lock_pin(100)
    assert auth.is_pin_unlocked(100) is False


def test_confirmations_scoped_to_user(tmp_path: Path) -> None:
    auth = AuthManager(_make_config(tmp_path))
    token = auth.create_confirmation(100, "reboot", lambda: (True, "ok"))

    # Another user cannot consume user 100's confirmation token
    assert auth.pop_confirmation(token, 200) is None
    pending = auth.pop_confirmation(token, 100)
    assert pending is not None
    assert pending.action_label == "reboot"
    # Second pop returns None
    assert auth.pop_confirmation(token, 100) is None
