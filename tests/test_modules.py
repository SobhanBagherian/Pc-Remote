import asyncio
import json
from pathlib import Path

from pc_remote.config import AppConfig
from pc_remote.modules import apps, system, terminal
from pc_remote.modules.power import PowerManager
from pc_remote.utils import format_bytes, format_duration, make_progress_bar


def _make_cfg(tmp_path: Path, allow_shell: bool = True) -> AppConfig:
    p = tmp_path / "config.json"
    p.write_text(
        json.dumps(
            {
                "telegram": {"bot_token": "123:ABC", "allowed_user_ids": [1]},
                "security": {
                    "allow_shell": allow_shell,
                    "blocked_shell_patterns": ["rm -rf /", "mkfs"],
                },
            }
        ),
        encoding="utf-8",
    )
    return AppConfig.load(p)


def test_utils_formatting() -> None:
    assert format_bytes(500) == "500 B"
    assert format_bytes(2048) == "2.0 KB"
    assert format_duration(3665) == "1h 1m 5s"
    assert make_progress_bar(50, width=10) == "█████░░░░░"


def test_shell_execution_and_cd_tracking(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    sub = tmp_path / "workdir"
    sub.mkdir()

    rc, out, new_cwd = asyncio.run(terminal.execute_shell(f"cd {sub}", tmp_path, cfg))
    assert rc == 0
    assert new_cwd == sub.resolve()

    rc2, out2, _ = asyncio.run(terminal.execute_shell("pwd", new_cwd, cfg))
    assert rc2 == 0
    assert str(sub.resolve()) in out2

    rc3, out3, _ = asyncio.run(terminal.execute_shell("rm -rf /", new_cwd, cfg))
    assert rc3 == -1
    assert "blocked" in out3.lower()


def test_shell_disabled_in_config(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path, allow_shell=False)
    rc, out, _ = asyncio.run(terminal.execute_shell("echo hi", tmp_path, cfg))
    assert rc == -1
    assert "disabled" in out.lower()


def test_system_overview_and_alerts(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    overview = asyncio.run(system.get_system_overview(cfg))
    assert "CPU" in overview
    assert "RAM" in overview

    # Force low threshold to verify alert triggering + cooldown
    cfg.raw["monitoring"]["cpu_threshold_percent"] = 0
    cfg.raw["monitoring"]["ram_threshold_percent"] = 0
    monitor = system.ResourceAlertMonitor()
    alerts_first = asyncio.run(monitor.check(cfg))
    assert len(alerts_first) >= 2
    alerts_second = asyncio.run(monitor.check(cfg))
    assert alerts_second == []


def test_power_timer_schedule_and_cancel() -> None:
    async def _run() -> None:
        pm = PowerManager()
        assert "No shutdown/reboot timer" in pm.get_schedule_status()

        async def _noop(_: str) -> None:
            return None

        msg = pm.schedule_action("shutdown", 10, _noop)
        assert "10 minute(s)" in msg
        assert "Active Timer" in pm.get_schedule_status()
        assert pm.cancel_schedule() is True
        assert pm.cancel_schedule() is False

    asyncio.run(_run())


def test_shell_cd_dash_and_non_hanging_stdin(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    sub = tmp_path / "sub"
    sub.mkdir()

    _, _, cwd1 = asyncio.run(terminal.execute_shell(f"cd {sub}", tmp_path, cfg))
    assert cwd1 == sub.resolve()

    _, _, cwd_back = asyncio.run(terminal.execute_shell("cd -", cwd1, cfg, prev_cwd=tmp_path))
    assert cwd_back == tmp_path.resolve()

    # `cat` with DEVNULL stdin must exit immediately instead of timing out
    rc, _, _ = asyncio.run(terminal.execute_shell("cat", tmp_path, cfg, shell_type="sh"))
    assert rc == 0


def test_apps_discovery_and_running_list(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    discovered = apps.discover_installed_apps(cfg)
    assert any(a.source == "quick" for a in discovered)

    running = apps.list_running_apps()
    assert isinstance(running, list)
    # Must never close bot's own PID
    import os
    ok, _ = apps.close_running_app("self", [os.getpid()])
    assert ok is False
