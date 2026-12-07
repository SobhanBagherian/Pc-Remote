import json
from pathlib import Path
from unittest.mock import patch

import main as app_main
from pc_remote.config import AppConfig
from pc_remote.wizard import needs_setup, run_first_run_wizard


def test_needs_setup_detection(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    assert needs_setup(cfg_path) is True

    cfg_path.write_text(
        json.dumps({"telegram": {"bot_token": "YOUR_TELEGRAM_BOT_TOKEN_HERE", "allowed_user_ids": []}}),
        encoding="utf-8",
    )
    assert needs_setup(cfg_path) is True

    cfg_path.write_text(
        json.dumps({"telegram": {"bot_token": "123456:ABCDEF_valid_token_1234567", "allowed_user_ids": [12345]}}),
        encoding="utf-8",
    )
    assert needs_setup(cfg_path) is False


def test_first_run_wizard_creates_valid_config(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    answers = iter(
        [
            "bad-token",                          # rejected by validator
            "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ123",  # valid bot token
            "not-a-number",                       # rejected by user id parser
            "111222333, 444555666",               # valid comma-separated IDs
            "",                                   # admin_chat_id default (111222333)
            "socks5://127.0.0.1:10808",           # proxy_url
            "Workstation-01",                     # hostname_label
            "9876",                               # pin_code
            "n",                                  # allow_shell = False
            "y",                                  # allow_power_actions = True
            "y",                                  # allow_file_delete = True
            "~/RemoteUploads",                    # upload_dir
            "y",                                  # notify_on_startup
            "n",                                  # notify_on_shutdown
            "y",                                  # enable_resource_alerts
            "85",                                 # cpu_threshold_percent
            "80",                                 # ram_threshold_percent
        ]
    )

    out_path = run_first_run_wizard(cfg_path, input_fn=lambda _p: next(answers))
    assert out_path == cfg_path.resolve()
    assert needs_setup(cfg_path) is False

    loaded = AppConfig.load(cfg_path)
    assert loaded.bot_token == "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ123"
    assert loaded.allowed_user_ids == [111222333, 444555666]
    assert loaded.admin_chat_id == 111222333
    assert loaded.proxy_url == "socks5://127.0.0.1:10808"
    assert loaded.system["hostname_label"] == "Workstation-01"
    assert loaded.security["pin_code"] == "9876"
    assert loaded.security["allow_shell"] is False
    assert loaded.security["allow_power_actions"] is True
    assert loaded.security["allow_file_delete"] is True
    assert loaded.files["upload_dir"] == "~/RemoteUploads"
    assert loaded.notifications["notify_on_startup"] is True
    assert loaded.notifications["notify_on_shutdown"] is False
    assert loaded.monitoring["cpu_threshold_percent"] == 85
    assert loaded.monitoring["ram_threshold_percent"] == 80


def test_main_non_tty_missing_config_returns_error(tmp_path: Path) -> None:
    cfg_path = tmp_path / "missing_config.json"
    with (
        patch("sys.argv", ["main.py", "--config", str(cfg_path)]),
        patch.object(app_main, "is_interactive_tty", return_value=False),
    ):
        code = app_main.main()
    assert code == 1
