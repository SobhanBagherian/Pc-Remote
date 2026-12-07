"""Interactive first-run setup wizard for creating or updating config.json."""

from __future__ import annotations

import copy
import json
import os
import platform
import re
import sys
from pathlib import Path
from typing import Any, Callable

from pc_remote.config import DEFAULT_CONFIG, resolve_config_path

TOKEN_RE = re.compile(r"^\d+:[A-Za-z0-9_-]{20,}$")


def needs_setup(config_path: Path) -> bool:
    """Return True if config.json is missing, unreadable, or still has placeholder/empty credentials."""
    if not config_path.exists():
        return True
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except Exception:
        return True
    if not isinstance(data, dict):
        return True
    tg = data.get("telegram", {})
    token = str(tg.get("bot_token", "")).strip()
    allowed = tg.get("allowed_user_ids", [])
    if not token or token == "YOUR_TELEGRAM_BOT_TOKEN_HERE":
        return True
    if not isinstance(allowed, list) or not allowed:
        return True
    return False


def _prompt_text(
    prompt: str,
    *,
    default: str = "",
    validator: Callable[[str], str | None] | None = None,
    input_fn: Callable[[str], str] = input,
) -> str:
    suffix = f" [{default}]" if default else ""
    while True:
        val = input_fn(f"{prompt}{suffix}: ").strip()
        if not val and default != "":
            val = default
        if validator:
            err = validator(val)
            if err:
                print(f"  ! {err}")
                continue
        return val


def _prompt_bool(
    prompt: str,
    *,
    default: bool = True,
    input_fn: Callable[[str], str] = input,
) -> bool:
    hint = "Y/n" if default else "y/N"
    while True:
        raw = input_fn(f"{prompt} [{hint}]: ").strip().lower()
        if not raw:
            return default
        if raw in ("y", "yes", "true", "1"):
            return True
        if raw in ("n", "no", "false", "0"):
            return False
        print("  ! Please enter y (yes) or n (no).")


def _prompt_int(
    prompt: str,
    *,
    default: int,
    min_val: int,
    max_val: int,
    input_fn: Callable[[str], str] = input,
) -> int:
    while True:
        raw = input_fn(f"{prompt} [{default}]: ").strip()
        if not raw:
            return default
        try:
            num = int(raw)
        except ValueError:
            print("  ! Please enter a valid integer.")
            continue
        if num < min_val or num > max_val:
            print(f"  ! Value must be between {min_val} and {max_val}.")
            continue
        return num


def _validate_bot_token(val: str) -> str | None:
    if not val or val == "YOUR_TELEGRAM_BOT_TOKEN_HERE":
        return "Bot token is required (get one from @BotFather)."
    if not TOKEN_RE.match(val):
        return "Invalid token format. Expected something like 123456789:ABCdef..."
    return None


def _parse_user_ids(raw: str) -> list[int] | None:
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if not parts:
        return None
    ids: list[int] = []
    for part in parts:
        try:
            uid = int(part)
        except ValueError:
            return None
        if uid not in ids:
            ids.append(uid)
    return ids


def run_first_run_wizard(
    config_path: str | Path | None = None,
    *,
    input_fn: Callable[[str], str] = input,
) -> Path:
    """
    Interactively collect Telegram credentials & variable settings and write config.json.
    """
    target = resolve_config_path(config_path)
    base_data: dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)

    if target.exists():
        try:
            existing = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                for section, vals in existing.items():
                    if isinstance(vals, dict) and isinstance(base_data.get(section), dict):
                        base_data[section].update(vals)
                    else:
                        base_data[section] = vals
        except Exception:
            pass

    print("\n====================================================")
    print("   PC-Remote — First-Run Setup Wizard")
    print("====================================================")
    print(f"Target config file: {target}")
    print("Press Enter on optional fields to keep the default.\n")

    # 1. Telegram Bot Token (required)
    existing_token = str(base_data["telegram"].get("bot_token", "")).strip()
    default_token = "" if existing_token in ("", "YOUR_TELEGRAM_BOT_TOKEN_HERE") else existing_token
    bot_token = _prompt_text(
        "1) Telegram Bot Token (from @BotFather)",
        default=default_token,
        validator=_validate_bot_token,
        input_fn=input_fn,
    )

    # 2. Allowed Telegram User IDs (required)
    existing_ids = base_data["telegram"].get("allowed_user_ids") or []
    default_ids_str = ",".join(str(x) for x in existing_ids) if existing_ids else ""
    while True:
        raw_ids = _prompt_text(
            "2) Authorized Telegram User ID(s) (comma-separated, from @userinfobot)",
            default=default_ids_str,
            input_fn=input_fn,
        )
        parsed_ids = _parse_user_ids(raw_ids)
        if parsed_ids:
            break
        print("  ! Please enter one or more numeric Telegram User IDs (e.g. 123456789).")

    # 3. Admin Chat ID
    default_admin = base_data["telegram"].get("admin_chat_id") or parsed_ids[0]
    admin_chat_id = _prompt_int(
        "3) Admin Chat ID for boot/shutdown & alert notifications",
        default=int(default_admin),
        min_val=-10**15,
        max_val=10**15,
        input_fn=input_fn,
    )

    # 4. Proxy URL (optional, useful for filtered networks)
    default_proxy = str(base_data["telegram"].get("proxy_url", "") or "")
    proxy_url = _prompt_text(
        "4) Proxy URL (optional, e.g. socks5://127.0.0.1:10808 or http://127.0.0.1:10809; blank = direct)",
        default=default_proxy,
        input_fn=input_fn,
    )

    # 5. Device Name / Hostname Label
    default_label = str(base_data["system"].get("hostname_label") or platform.node())
    if default_label == "My Linux PC":
        default_label = platform.node() or "My PC"
    hostname_label = _prompt_text(
        "5) Friendly Device Name",
        default=default_label,
        input_fn=input_fn,
    )

    # 6. Optional Security & Feature Variables
    print("\n--- Optional Security & Feature Variables ---")
    pin_code = _prompt_text(
        "6) Optional PIN Code to lock bot commands (blank = disabled)",
        default=str(base_data["security"].get("pin_code", "")),
        input_fn=input_fn,
    )
    allow_shell = _prompt_bool(
        "7) Allow remote terminal (/sh) commands?",
        default=bool(base_data["security"].get("allow_shell", True)),
        input_fn=input_fn,
    )
    allow_power = _prompt_bool(
        "8) Allow power actions (shutdown, reboot, suspend, timer)?",
        default=bool(base_data["security"].get("allow_power_actions", True)),
        input_fn=input_fn,
    )
    allow_delete = _prompt_bool(
        "9) Allow deleting files from File Manager?",
        default=bool(base_data["security"].get("allow_file_delete", False)),
        input_fn=input_fn,
    )
    upload_dir = _prompt_text(
        "10) Upload directory for files sent to the bot",
        default=str(base_data["files"].get("upload_dir", "~/Downloads/TelegramRemote")),
        input_fn=input_fn,
    )
    notify_startup = _prompt_bool(
        "11) Notify Telegram on system startup?",
        default=bool(base_data["notifications"].get("notify_on_startup", True)),
        input_fn=input_fn,
    )
    notify_shutdown = _prompt_bool(
        "12) Notify Telegram on system shutdown?",
        default=bool(base_data["notifications"].get("notify_on_shutdown", True)),
        input_fn=input_fn,
    )
    enable_alerts = _prompt_bool(
        "13) Enable automatic CPU/RAM/Disk/Battery threshold alerts?",
        default=bool(base_data["monitoring"].get("enable_resource_alerts", True)),
        input_fn=input_fn,
    )
    cpu_thresh = int(base_data["monitoring"].get("cpu_threshold_percent", 90))
    ram_thresh = int(base_data["monitoring"].get("ram_threshold_percent", 90))
    if enable_alerts:
        cpu_thresh = _prompt_int(
            "    CPU alert threshold (%)",
            default=cpu_thresh,
            min_val=10,
            max_val=100,
            input_fn=input_fn,
        )
        ram_thresh = _prompt_int(
            "    RAM alert threshold (%)",
            default=ram_thresh,
            min_val=10,
            max_val=100,
            input_fn=input_fn,
        )

    # Apply collected values
    base_data["telegram"]["bot_token"] = bot_token
    base_data["telegram"]["allowed_user_ids"] = parsed_ids
    base_data["telegram"]["admin_chat_id"] = admin_chat_id
    base_data["telegram"]["proxy_url"] = proxy_url

    base_data["system"]["hostname_label"] = hostname_label
    base_data["security"]["pin_code"] = pin_code
    base_data["security"]["allow_shell"] = allow_shell
    base_data["security"]["allow_power_actions"] = allow_power
    base_data["security"]["allow_file_delete"] = allow_delete
    base_data["files"]["upload_dir"] = upload_dir
    base_data["notifications"]["notify_on_startup"] = notify_startup
    base_data["notifications"]["notify_on_shutdown"] = notify_shutdown
    base_data["monitoring"]["enable_resource_alerts"] = enable_alerts
    base_data["monitoring"]["cpu_threshold_percent"] = cpu_thresh
    base_data["monitoring"]["ram_threshold_percent"] = ram_thresh

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(base_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if os.name == "posix":
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass

    print(f"\nSaved configuration to {target}!")
    print("Starting PC-Remote...\n")
    return target


def is_interactive_tty() -> bool:
    """Return True if stdin is attached to an interactive terminal."""
    try:
        return bool(sys.stdin and sys.stdin.isatty())
    except Exception:
        return False
