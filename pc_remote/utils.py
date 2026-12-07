"""Shared utilities: async subprocess runner, formatting, path safety, logging."""

from __future__ import annotations

import asyncio
import html
import logging
import shutil
import subprocess
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Iterable, Sequence

from pc_remote.config import AppConfig

IS_WINDOWS = sys.platform.startswith("win")
IS_LINUX = sys.platform.startswith("linux")
IS_MACOS = sys.platform == "darwin"


def setup_logging(config: AppConfig, base_dir: Path) -> logging.Logger:
    """Configure console + rotating file logging based on config.json."""
    log_cfg = config.logging_cfg
    level_name = str(log_cfg.get("level", "INFO")).upper()
    level = getattr(logging, level_name, logging.INFO)

    log_file = Path(log_cfg.get("file", "logs/pc_remote.log"))
    if not log_file.is_absolute():
        log_file = (base_dir / log_file).resolve()
    log_file.parent.mkdir(parents=True, exist_ok=True)

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root_logger = logging.getLogger("pc_remote")
    root_logger.setLevel(level)
    root_logger.handlers.clear()

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=int(log_cfg.get("max_bytes", 5 * 1024 * 1024)),
        backupCount=int(log_cfg.get("backup_count", 3)),
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    root_logger.addHandler(stream_handler)

    return root_logger


def escape_html(text: object) -> str:
    """Escape text for Telegram HTML parse mode."""
    return html.escape(str(text), quote=False)


def format_bytes(num_bytes: float) -> str:
    """Human-readable byte formatter."""
    units = ["B", "KB", "MB", "GB", "TB", "PB"]
    value = float(num_bytes)
    for unit in units:
        if abs(value) < 1024.0 or unit == units[-1]:
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{value:.1f} PB"


def format_duration(seconds: float) -> str:
    """Format seconds into readable duration (e.g. 2d 4h 12m 5s)."""
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if secs or not parts:
        parts.append(f"{secs}s")
    return " ".join(parts)


def make_progress_bar(percent: float, width: int = 10) -> str:
    """Render a compact unicode progress bar."""
    clamped = max(0.0, min(100.0, percent))
    filled = int(round((clamped / 100.0) * width))
    return "█" * filled + "░" * (width - filled)


def which_any(candidates: Iterable[str]) -> str | None:
    """Return the first available executable name/path from candidates."""
    for cmd in candidates:
        found = shutil.which(cmd)
        if found:
            return found
    return None


def is_path_allowed(target: Path, allowed_roots: Sequence[Path]) -> bool:
    """Verify target path resolves inside one of the allowed root directories."""
    resolved = target.expanduser().resolve()
    for root in allowed_roots:
        root_resolved = root.expanduser().resolve()
        if resolved == root_resolved or root_resolved in resolved.parents:
            return True
    return False


async def run_cmd(
    cmd: Sequence[str] | str,
    *,
    shell: bool = False,
    timeout: float = 15.0,
    cwd: str | Path | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    """Run a command asynchronously and return (returncode, stdout, stderr)."""
    kwargs: dict[str, object] = {
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "cwd": str(cwd) if cwd else None,
        "env": env,
    }
    if IS_WINDOWS:
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    if shell:
        proc = await asyncio.create_subprocess_shell(str(cmd), **kwargs)
    else:
        proc = await asyncio.create_subprocess_exec(*cmd, **kwargs)

    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return (
            proc.returncode if proc.returncode is not None else -1,
            stdout_b.decode("utf-8", errors="replace").strip(),
            stderr_b.decode("utf-8", errors="replace").strip(),
        )
    except asyncio.TimeoutError:
        proc.kill()
        await proc.communicate()
        return -1, "", f"Command timed out after {timeout}s"


def read_tail_lines(file_path: Path, lines: int = 40) -> str:
    """Read the last N lines of a text file safely."""
    if not file_path.exists():
        return "Log file has not been created yet."
    with file_path.open("r", encoding="utf-8", errors="replace") as fh:
        all_lines = fh.readlines()
    return "".join(all_lines[-lines:]).strip() or "(Log file is empty)"
