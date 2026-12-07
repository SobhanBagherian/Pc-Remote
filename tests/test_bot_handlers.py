import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from pc_remote.bot import PcRemoteBot
from pc_remote.config import AppConfig


def _make_cfg(tmp_path: Path, pin: str = "") -> AppConfig:
    p = tmp_path / "config.json"
    p.write_text(
        json.dumps(
            {
                "telegram": {"bot_token": "123456:TEST_TOKEN", "allowed_user_ids": [42], "admin_chat_id": 42},
                "security": {"pin_code": pin, "confirm_dangerous_actions": True},
                "files": {"default_browse_dir": str(tmp_path), "upload_dir": str(tmp_path / "up")},
                "logging": {"file": str(tmp_path / "test.log")},
            }
        ),
        encoding="utf-8",
    )
    return AppConfig.load(p)


def _fake_update(user_id: int, text: str = "") -> SimpleNamespace:
    msg = SimpleNamespace(
        text=text,
        reply_text=AsyncMock(),
        reply_document=AsyncMock(),
        reply_photo=AsyncMock(),
    )
    user = SimpleNamespace(id=user_id, username="tester", full_name="Test User")
    return SimpleNamespace(
        effective_user=user,
        effective_message=msg,
        callback_query=None,
    )


def _fake_context(args: list[str] | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        args=args or [],
        bot=SimpleNamespace(send_message=AsyncMock()),
    )


def _extract_reply_text(mock_fn: AsyncMock) -> str:
    call = mock_fn.call_args
    return call.kwargs.get("text") if "text" in call.kwargs else call.args[0]


def test_build_application_registers_handlers(tmp_path: Path) -> None:
    bot = PcRemoteBot(_make_cfg(tmp_path), tmp_path)
    app = bot.build_application()
    assert len(app.handlers[0]) >= 30


def test_unauthorized_user_blocked_and_admin_notified(tmp_path: Path) -> None:
    bot = PcRemoteBot(_make_cfg(tmp_path), tmp_path)
    upd = _fake_update(999, "/start")
    ctx = _fake_context()

    asyncio.run(bot.cmd_start(upd, ctx))

    upd.effective_message.reply_text.assert_awaited_once()
    reply_text = _extract_reply_text(upd.effective_message.reply_text)
    assert "Unauthorized" in reply_text
    assert "999" in reply_text
    ctx.bot.send_message.assert_awaited_once()


def test_authorized_start_and_pin_flow(tmp_path: Path) -> None:
    bot = PcRemoteBot(_make_cfg(tmp_path, pin="2468"), tmp_path)
    upd = _fake_update(42, "/start")
    ctx = _fake_context()

    # Blocked until PIN entered
    asyncio.run(bot.cmd_start(upd, ctx))
    assert "PIN" in _extract_reply_text(upd.effective_message.reply_text)
    assert bot.user_input_mode[42] == "pin"

    # Enter correct PIN via text handler
    upd_pin = _fake_update(42, "2468")
    asyncio.run(bot.on_text_input(upd_pin, ctx))
    assert "verified" in _extract_reply_text(upd_pin.effective_message.reply_text)
    assert 42 not in bot.user_input_mode

    # Now /start opens main panel
    upd_ok = _fake_update(42, "/start")
    asyncio.run(bot.cmd_start(upd_ok, ctx))
    assert "PC-Remote Control Panel" in _extract_reply_text(upd_ok.effective_message.reply_text)


def test_startup_and_shutdown_notifications(tmp_path: Path) -> None:
    bot = PcRemoteBot(_make_cfg(tmp_path), tmp_path)
    fake_app = SimpleNamespace(
        bot=SimpleNamespace(
            set_my_commands=AsyncMock(),
            send_message=AsyncMock(),
        ),
        job_queue=None,
    )
    asyncio.run(bot._on_startup(fake_app))
    assert "online" in fake_app.bot.send_message.call_args.kwargs["text"]

    asyncio.run(bot._on_shutdown(fake_app))
    assert "stopped" in fake_app.bot.send_message.call_args_list[-1].kwargs["text"]
