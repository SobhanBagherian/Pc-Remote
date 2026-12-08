import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from telegram.error import NetworkError, TimedOut

from pc_remote.bot import PcRemoteBot
from pc_remote.config import AppConfig
from pc_remote.proxy import ProxyFallbackManager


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


def test_on_error_triggers_failover_after_consecutive_network_errors(tmp_path: Path) -> None:
    bot = PcRemoteBot(_make_cfg(tmp_path), tmp_path)
    fake_app = SimpleNamespace(stop_running=MagicMock())
    bot._app = fake_app

    async def _run() -> None:
        err_ctx = SimpleNamespace(error=TimedOut("timed out"))
        # Single transient error should not trigger failover yet
        await bot.on_error(None, err_ctx)
        assert bot.connection_lost is False
        fake_app.stop_running.assert_not_called()

        # Successful update resets error streak
        await bot._reset_network_error_counter(None, None)
        await bot.on_error(None, err_ctx)
        assert bot.connection_lost is False

        # Second consecutive network error triggers failover & stops polling
        err_ctx2 = SimpleNamespace(error=NetworkError("proxy unreachable"))
        await bot.on_error(None, err_ctx2)
        assert bot.connection_lost is True
        assert bot._proxy_switch_requested is True
        fake_app.stop_running.assert_called_once()

    asyncio.run(_run())


def test_background_optimizer_switches_to_faster_proxy_without_shutdown_spam(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    cfg.runtime_proxy_url = "socks5://10.0.0.1:1080"
    manager = ProxyFallbackManager()
    bot = PcRemoteBot(cfg, tmp_path, proxy_manager=manager, suppress_startup_notification=True)
    fake_app = SimpleNamespace(
        bot=SimpleNamespace(set_my_commands=AsyncMock(), send_message=AsyncMock()),
        stop_running=MagicMock(),
    )

    async def _run() -> None:
        with (
            patch("pc_remote.bot.asyncio.sleep", AsyncMock()),
            patch.object(
                manager,
                "find_faster_proxy",
                AsyncMock(return_value=("socks5://10.0.0.3:1080", 180.0, 950.0)),
            ),
        ):
            await bot._run_proxy_optimizer(fake_app)

        assert bot.next_proxy_url == "socks5://10.0.0.3:1080"
        assert bot._proxy_switch_requested is True
        fake_app.stop_running.assert_called_once()

        # _on_shutdown should skip shutdown notification during proxy swap
        await bot._on_shutdown(fake_app)
        fake_app.bot.send_message.assert_not_awaited()

    asyncio.run(_run())


def test_export_and_import_session_state(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path, pin="1234")
    bot1 = PcRemoteBot(cfg, tmp_path)
    assert bot1.auth.verify_pin(42, "1234") is True
    bot1.user_cwd[42] = tmp_path

    state = bot1.export_session_state()
    bot2 = PcRemoteBot(cfg, tmp_path, suppress_startup_notification=True)
    bot2.import_session_state(state)

    assert bot2.auth.is_pin_unlocked(42) is True
    assert bot2.user_cwd[42] == tmp_path


def test_file_upload_card_rename_folder_picker_and_progress_download(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    # Allow tmp_path for file ops
    cfg.raw["security"]["allowed_paths"] = [str(tmp_path)]
    bot = PcRemoteBot(cfg, tmp_path)

    doc = SimpleNamespace(file_id="FILE123", file_name="clip.mp4", file_size=2048)
    msg = SimpleNamespace(
        document=doc,
        photo=None,
        video=None,
        audio=None,
        voice=None,
        video_note=None,
        animation=None,
        reply_text=AsyncMock(),
    )
    upd = SimpleNamespace(
        effective_user=SimpleNamespace(id=42, username="u", full_name="U"),
        effective_message=msg,
        callback_query=None,
    )
    ctx = _fake_context()

    asyncio.run(bot.on_file_upload(upd, ctx))
    assert 42 in bot.pending_uploads
    assert "clip.mp4" in _extract_reply_text(msg.reply_text)

    # Rename format only (.mkv) via text handler
    bot.user_input_mode[42] = "rename_upload"
    upd_ren = _fake_update(42, ".mkv")
    asyncio.run(bot.on_text_input(upd_ren, ctx))
    assert bot.pending_uploads[42]["filename"] == "clip.mkv"
    assert "clip.mkv" in _extract_reply_text(upd_ren.effective_message.reply_text)

    # Progress bar formatting includes percentage, bar, speed, and remaining time
    prog_txt = bot._format_download_progress("clip.mkv", tmp_path / "up", 1024, 2048, 2.0)
    assert "50.0%" in prog_txt
    assert "Remaining" in prog_txt
    assert "512 B/s" in prog_txt

    # Execute actual download flow with mocked stream_download_url
    status_msg = SimpleNamespace(edit_text=AsyncMock())
    upd_save = SimpleNamespace(
        effective_user=SimpleNamespace(id=42, username="u", full_name="U"),
        effective_message=SimpleNamespace(reply_text=AsyncMock(return_value=status_msg)),
        callback_query=None,
    )

    async def fake_stream(_url, dest_path: Path, **_kwargs):
        dest_path.write_bytes(b"data")
        return True, 4, None

    fake_tg_file = SimpleNamespace(file_path="documents/clip.mkv")
    ctx.bot.get_file = AsyncMock(return_value=fake_tg_file)

    async def _run_dl() -> None:
        with patch("pc_remote.modules.files.stream_download_url", side_effect=fake_stream):
            await bot._start_download_with_progress(upd_save, ctx, 42)
            await asyncio.sleep(0.05)

    asyncio.run(_run_dl())
    assert (tmp_path / "up" / "clip.mkv").exists()
    assert "saved successfully" in status_msg.edit_text.call_args.args[0].lower()


def test_file_manager_remote_shortcut_and_move_to_remote(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    cfg.raw["security"]["allowed_paths"] = [str(tmp_path)]
    bot = PcRemoteBot(cfg, tmp_path)

    src_file = tmp_path / "doc.txt"
    src_file.write_text("hello", encoding="utf-8")

    text, kb = bot._render_file_browser(42, page=0)
    flat_labels = [btn.text for row in kb.inline_keyboard for btn in row]
    assert any("Remote" in lbl for lbl in flat_labels)
    assert "doc.txt" in text or any("doc.txt" in lbl for lbl in flat_labels)

    # Simulate clicking Move to Remote on doc.txt
    doc_idx = next(i for i, e in enumerate(bot.user_browse_entries[42]) if e.name == "doc.txt")
    ctx = _fake_context()
    cb_query = SimpleNamespace(
        data=f"fil:mv_rem:{doc_idx}",
        answer=AsyncMock(),
        edit_message_text=AsyncMock(),
    )
    upd_cb = SimpleNamespace(
        effective_user=SimpleNamespace(id=42, username="u", full_name="U"),
        effective_message=None,
        callback_query=cb_query,
    )
    asyncio.run(bot.on_callback(upd_cb, ctx))
    assert (tmp_path / "up" / "doc.txt").exists()
    assert not src_file.exists()


def test_apps_and_terminal_callbacks(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    bot = PcRemoteBot(cfg, tmp_path)
    ctx = _fake_context()

    for cb_data in ("app:list:0", "app:run:0", "trm:shell_mode", "trm:switch_shell", "trm:exit_shell"):
        cb_query = SimpleNamespace(
            data=cb_data,
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
        )
        upd = SimpleNamespace(
            effective_user=SimpleNamespace(id=42, username="u", full_name="U"),
            effective_message=None,
            callback_query=cb_query,
        )
        asyncio.run(bot.on_callback(upd, ctx))
        cb_query.edit_message_text.assert_awaited_once()


def test_shell_outputs_terminal_code_block_and_mobile_buttons(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    bot = PcRemoteBot(cfg, tmp_path)
    bot.user_input_mode[42] = "shell"
    upd = _fake_update(42, "echo hello_terminal")

    asyncio.run(bot._run_and_send_shell(upd, 42, "echo hello_terminal"))
    reply_txt = _extract_reply_text(upd.effective_message.reply_text)
    assert '<pre><code class="language-Terminal">' in reply_txt
    assert "hello_terminal" in reply_txt

    for row in bot._main_menu_kb().inline_keyboard:
        for btn in row:
            assert len(btn.text) <= 18
