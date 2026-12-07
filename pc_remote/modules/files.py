"""Remote file manager: browse directories, download/zip, upload, search, delete."""

from __future__ import annotations

import asyncio
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from pc_remote.utils import escape_html, format_bytes, is_path_allowed


@dataclass
class DirEntryInfo:
    name: str
    path: Path
    is_dir: bool
    size: int


def list_directory(
    directory: Path,
    allowed_roots: Sequence[Path],
    page: int = 0,
    page_size: int = 10,
) -> tuple[list[DirEntryInfo], int, int, str | None]:
    """
    List entries inside directory safely.
    Returns (entries_on_page, total_entries, total_pages, error_msg).
    """
    resolved = directory.expanduser().resolve()
    if not is_path_allowed(resolved, allowed_roots):
        return [], 0, 1, "Access to this path is not allowed in config.json."
    if not resolved.exists() or not resolved.is_dir():
        return [], 0, 1, "Target directory does not exist."

    try:
        raw_items = list(resolved.iterdir())
    except PermissionError:
        return [], 0, 1, "Permission denied to read this directory."

    dirs: list[DirEntryInfo] = []
    files: list[DirEntryInfo] = []
    for item in raw_items:
        try:
            is_d = item.is_dir()
            size = 0 if is_d else item.stat().st_size
            info = DirEntryInfo(name=item.name, path=item, is_dir=is_d, size=size)
            if is_d:
                dirs.append(info)
            else:
                files.append(info)
        except OSError:
            continue

    dirs.sort(key=lambda e: (e.name.startswith("."), e.name.lower()))
    files.sort(key=lambda e: (e.name.startswith("."), e.name.lower()))
    all_entries = dirs + files

    total = len(all_entries)
    total_pages = max(1, (total + page_size - 1) // page_size)
    clamped_page = max(0, min(page, total_pages - 1))
    start = clamped_page * page_size
    return all_entries[start : start + page_size], total, total_pages, None


def _zip_directory_sync(src_dir: Path, max_bytes: int) -> tuple[Path | None, str | None]:
    tmp_dir = Path(tempfile.mkdtemp(prefix="pc_remote_zip_"))
    zip_path = tmp_dir / f"{src_dir.name}.zip"
    total_uncompressed = 0
    try:
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in src_dir.rglob("*"):
                if item.is_file() and not item.is_symlink():
                    size = item.stat().st_size
                    total_uncompressed += size
                    if total_uncompressed > max_bytes * 4:
                        raise ValueError("Directory is too large to send over Telegram.")
                    zf.write(item, arcname=item.relative_to(src_dir))
        if zip_path.stat().st_size > max_bytes:
            raise ValueError(
                f"Compressed archive size ({format_bytes(zip_path.stat().st_size)}) exceeds the limit "
                f"({format_bytes(max_bytes)})."
            )
        return zip_path, None
    except Exception as exc:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return None, str(exc)


async def prepare_download(
    target: Path,
    allowed_roots: Sequence[Path],
    max_mb: float,
) -> tuple[Path | None, bool, str | None]:
    """
    Prepare a file or zipped directory for Telegram sending.
    Returns (path_to_send, is_temp_archive, error_message).
    """
    resolved = target.expanduser().resolve()
    if not is_path_allowed(resolved, allowed_roots):
        return None, False, "Path is outside allowed_paths in config.json."
    if not resolved.exists():
        return None, False, "File or directory not found."

    max_bytes = int(max_mb * 1024 * 1024)
    if resolved.is_file():
        size = resolved.stat().st_size
        if size == 0:
            return None, False, "File is empty (0 bytes); Telegram rejects empty documents."
        if size > max_bytes:
            return None, False, (
                f"File size ({format_bytes(size)}) exceeds the limit ({format_bytes(max_bytes)})."
            )
        return resolved, False, None

    if resolved.is_dir():
        zip_path, err = await asyncio.to_thread(_zip_directory_sync, resolved, max_bytes)
        if err:
            return None, False, err
        return zip_path, True, None

    return None, False, "Unsupported file type."


def search_files(
    root_dir: Path,
    pattern: str,
    allowed_roots: Sequence[Path],
    limit: int = 25,
) -> str:
    """Search files by substring pattern inside root_dir."""
    resolved = root_dir.expanduser().resolve()
    if not is_path_allowed(resolved, allowed_roots):
        return "Access to this path is not allowed."
    if not resolved.is_dir():
        return "Invalid search root directory."

    needle = pattern.strip().lower()
    if not needle:
        return "Search query cannot be empty."

    results: list[str] = []
    scanned = 0
    for item in resolved.rglob("*"):
        scanned += 1
        if scanned > 15000:
            break
        if needle in item.name.lower():
            icon = "📁" if item.is_dir() else "📄"
            size_str = "" if item.is_dir() else f" ({format_bytes(item.stat().st_size)})"
            results.append(f"{icon} <code>{escape_html(item)}</code>{size_str}")
            if len(results) >= limit:
                break

    if not results:
        return f"No files found matching <code>{escape_html(pattern)}</code>."
    return f"🔎 <b>Search Results ({len(results)}):</b>\n\n" + "\n".join(results)


def delete_path(target: Path, allowed_roots: Sequence[Path]) -> tuple[bool, str]:
    """Delete a file or directory safely within allowed_roots."""
    resolved = target.expanduser().resolve()
    if not is_path_allowed(resolved, allowed_roots):
        return False, "Path is outside allowed_paths."
    if resolved in [r.expanduser().resolve() for r in allowed_roots]:
        return False, "Deleting a configured root path is not allowed!"
    if not resolved.exists():
        return False, "File or directory does not exist."

    try:
        if resolved.is_dir():
            shutil.rmtree(resolved)
        else:
            resolved.unlink()
        return True, f"🗑 Deleted <code>{escape_html(resolved)}</code>."
    except Exception as exc:
        return False, f"Failed to delete path: {escape_html(exc)}"
