"""Authentication, PIN session lock, and confirmation token management."""

from __future__ import annotations

import hmac
import secrets
import time
from dataclasses import dataclass
from typing import Any, Callable

from pc_remote.config import AppConfig


@dataclass
class PendingConfirmation:
    """Represents a dangerous action waiting for explicit confirmation."""

    token: str
    user_id: int
    action_label: str
    callback: Callable[[], Any]
    created_at: float


class AuthManager:
    """Handles user authorization, optional PIN sessions, and action confirmations."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._unlocked_until: dict[int, float] = {}
        self._pending_confirmations: dict[str, PendingConfirmation] = {}
        self._notified_unauthorized: set[int] = set()

    def is_user_allowed(self, user_id: int | None) -> bool:
        if user_id is None:
            return False
        return user_id in self.config.allowed_user_ids

    def should_notify_unauthorized(self, user_id: int) -> bool:
        if not self.config.notifications.get("notify_unauthorized_access", True):
            return False
        if user_id in self._notified_unauthorized:
            return False
        self._notified_unauthorized.add(user_id)
        return True

    def has_pin(self) -> bool:
        return bool(str(self.config.security.get("pin_code", "")).strip())

    def is_pin_unlocked(self, user_id: int) -> bool:
        if not self.has_pin():
            return True
        expiry = self._unlocked_until.get(user_id, 0.0)
        return time.monotonic() < expiry

    def verify_pin(self, user_id: int, entered_pin: str) -> bool:
        expected = str(self.config.security.get("pin_code", "")).strip()
        if not expected:
            return True
        if hmac.compare_digest(entered_pin.strip(), expected):
            minutes = float(self.config.security.get("pin_session_minutes", 15))
            self._unlocked_until[user_id] = time.monotonic() + (minutes * 60.0)
            return True
        return False

    def lock_pin(self, user_id: int) -> None:
        self._unlocked_until.pop(user_id, None)

    def needs_confirmation(self) -> bool:
        return bool(self.config.security.get("confirm_dangerous_actions", True))

    def create_confirmation(
        self,
        user_id: int,
        action_label: str,
        callback: Callable[[], Any],
    ) -> str:
        """Register a dangerous action and return a short confirmation token."""
        self._prune_expired_confirmations()
        token = secrets.token_hex(6)
        self._pending_confirmations[token] = PendingConfirmation(
            token=token,
            user_id=user_id,
            action_label=action_label,
            callback=callback,
            created_at=time.monotonic(),
        )
        return token

    def pop_confirmation(self, token: str, user_id: int) -> PendingConfirmation | None:
        """Consume a confirmation token if it belongs to user_id and hasn't expired."""
        self._prune_expired_confirmations()
        pending = self._pending_confirmations.get(token)
        if pending is None or pending.user_id != user_id:
            return None
        return self._pending_confirmations.pop(token)

    def cancel_confirmation(self, token: str, user_id: int) -> bool:
        pending = self._pending_confirmations.get(token)
        if pending and pending.user_id == user_id:
            self._pending_confirmations.pop(token, None)
            return True
        return False

    def _prune_expired_confirmations(self, ttl_seconds: float = 120.0) -> None:
        now = time.monotonic()
        expired = [k for k, v in self._pending_confirmations.items() if now - v.created_at > ttl_seconds]
        for key in expired:
            self._pending_confirmations.pop(key, None)
