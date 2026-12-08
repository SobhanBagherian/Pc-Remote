"""Remote file manager: browse, move, copy, rename, mkdir, extract, download/zip, upload."""

from __future__ import annotations

import asyncio
import datetime
import shutil
import tarfile
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable, Sequence

import httpx

from pc_remote.proxy import build_httpx_client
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


def resolve_upload_filename(original_name: str, user_input: str) -> str:
    """
    Build a safe destination filename supporting full rename, stem-only rename, or extension-only change.
    Examples:
      - original='video.mp4', user_input='.mkv' -> 'video.mkv'
      - original='video.mp4', user_input='movie' -> 'movie.mp4'
      - original='video.mp4', user_input='movie.mkv' -> 'movie.mkv'
    """
    orig_safe = Path(original_name).name or "file"
    raw = Path(user_input.strip()).name
    if not raw or raw in (".", ".."):
        return orig_safe

    orig_path = Path(orig_safe)
    if raw.startswith(".") and raw.count(".") == 1 and len(raw) > 1:
        return f"{orig_path.stem}{raw}"

    if "." not in raw and orig_path.suffix:
        return f"{raw}{orig_path.suffix}"
    return raw


def unique_dest_path(dest_dir: Path, filename: str) -> Path:
    """Return dest_dir / filename, appending (1), (2), ... if it already exists."""
    safe_name = Path(filename).name or "file"
    candidate = dest_dir / safe_name
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    idx = 1
    while True:
        alt = dest_dir / f"{stem} ({idx}){suffix}"
        if not alt.exists():
            return alt
        idx += 1


def move_path(src: Path, dest_dir: Path, allowed_roots: Sequence[Path]) -> tuple[bool, str, Path | None]:
    """Move a file or directory safely into dest_dir."""
    src_res = src.expanduser().resolve()
    dest_res = dest_dir.expanduser().resolve()
    if not is_path_allowed(src_res, allowed_roots) or not is_path_allowed(dest_res, allowed_roots):
        return False, "Path is outside allowed_paths in config.json.", None
    if not src_res.exists():
        return False, "Source file or directory no longer exists.", None
    if not dest_res.exists() or not dest_res.is_dir():
        return False, "Destination directory does not exist.", None
    if src_res == dest_res or (src_res.is_dir() and src_res in dest_res.parents):
        return False, "Cannot move a directory into itself.", None
    if src_res.parent == dest_res:
        return False, "Item is already in this directory.", None

    target = unique_dest_path(dest_res, src_res.name)
    try:
        shutil.move(str(src_res), str(target))
        return True, f"✂️ Moved to <code>{escape_html(target)}</code>.", target
    except Exception as exc:
        return False, f"Failed to move item: {escape_html(exc)}", None


def copy_path(src: Path, dest_dir: Path, allowed_roots: Sequence[Path]) -> tuple[bool, str, Path | None]:
    """Copy a file or directory safely into dest_dir."""
    src_res = src.expanduser().resolve()
    dest_res = dest_dir.expanduser().resolve()
    if not is_path_allowed(src_res, allowed_roots) or not is_path_allowed(dest_res, allowed_roots):
        return False, "Path is outside allowed_paths in config.json.", None
    if not src_res.exists():
        return False, "Source file or directory no longer exists.", None
    if not dest_res.exists() or not dest_res.is_dir():
        return False, "Destination directory does not exist.", None
    if src_res == dest_res or (src_res.is_dir() and src_res in dest_res.parents):
        return False, "Cannot copy a directory into itself.", None

    target = unique_dest_path(dest_res, src_res.name)
    try:
        if src_res.is_dir():
            shutil.copytree(src_res, target)
        else:
            shutil.copy2(src_res, target)
        return True, f"📋 Copied to <code>{escape_html(target)}</code>.", target
    except Exception as exc:
        return False, f"Failed to copy item: {escape_html(exc)}", None


def rename_path(target: Path, new_name: str, allowed_roots: Sequence[Path]) -> tuple[bool, str, Path | None]:
    """Rename a file or directory within its parent folder."""
    src_res = target.expanduser().resolve()
    if not is_path_allowed(src_res, allowed_roots):
        return False, "Path is outside allowed_paths in config.json.", None
    if not src_res.exists():
        return False, "File or directory does not exist.", None

    clean_name = Path(new_name.strip()).name
    if not clean_name or clean_name in (".", ".."):
        return False, "Invalid target name.", None
    if src_res.is_file() and clean_name.startswith(".") and clean_name.count(".") == 1:
        clean_name = f"{src_res.stem}{clean_name}"

    dest = src_res.parent / clean_name
    if dest == src_res:
        return False, "New name is identical to the current name.", None
    if dest.exists():
        return False, f"An item named <code>{escape_html(clean_name)}</code> already exists here.", None
    if not is_path_allowed(dest, allowed_roots):
        return False, "Target path is outside allowed_paths.", None

    try:
        src_res.rename(dest)
        return True, f"✏️ Renamed to <code>{escape_html(dest.name)}</code>.", dest
    except Exception as exc:
        return False, f"Failed to rename: {escape_html(exc)}", None


def create_directory(parent_dir: Path, folder_name: str, allowed_roots: Sequence[Path]) -> tuple[bool, str, Path | None]:
    """Create a new subdirectory inside parent_dir safely."""
    parent_res = parent_dir.expanduser().resolve()
    if not is_path_allowed(parent_res, allowed_roots):
        return False, "Path is outside allowed_paths in config.json.", None
    if not parent_res.is_dir():
        return False, "Parent directory does not exist.", None

    clean_name = Path(folder_name.strip()).name
    if not clean_name or clean_name in (".", ".."):
        return False, "Invalid folder name.", None

    new_dir = parent_res / clean_name
    if new_dir.exists():
        return False, f"<code>{escape_html(clean_name)}</code> already exists.", None
    try:
        new_dir.mkdir(parents=False, exist_ok=False)
        return True, f"📁 Created folder <code>{escape_html(new_dir)}</code>.", new_dir
    except Exception as exc:
        return False, f"Failed to create folder: {escape_html(exc)}", None


def _extract_sync(archive_res: Path, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    lname = archive_res.name.lower()
    if lname.endswith(".zip"):
        with zipfile.ZipFile(archive_res, "r") as zf:
            for member in zf.infolist():
                member_path = (out_dir / member.filename).resolve()
                if out_dir not in member_path.parents and member_path != out_dir:
                    raise ValueError(f"Blocked unsafe zip path: {member.filename}")
            zf.extractall(out_dir)
        return

    with tarfile.open(archive_res, "r:*") as tf:
        for member in tf.getmembers():
            member_path = (out_dir / member.name).resolve()
            if out_dir not in member_path.parents and member_path != out_dir:
                raise ValueError(f"Blocked unsafe tar path: {member.name}")
        tf.extractall(out_dir)


async def extract_archive(archive_path: Path, allowed_roots: Sequence[Path]) -> tuple[bool, str]:
    """Safely extract a .zip or .tar* archive into a folder next to it."""
    archive_res = archive_path.expanduser().resolve()
    if not is_path_allowed(archive_res, allowed_roots):
        return False, "Path is outside allowed_paths in config.json."
    if not archive_res.is_file():
        return False, "Archive file not found."

    lname = archive_res.name.lower()
    if not lname.endswith((".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")):
        return False, "Supported archive formats: .zip, .tar, .tar.gz, .tgz, .tar.bz2, .tar.xz."

    stem = archive_res.name[:-7] if lname.endswith(".tar.gz") else archive_res.stem
    out_dir = unique_dest_path(archive_res.parent, stem).resolve()
    try:
        await asyncio.to_thread(_extract_sync, archive_res, out_dir)
        return True, f"📂 Extracted archive into <code>{escape_html(out_dir)}</code>."
    except Exception as exc:
        return False, f"Extraction failed: {escape_html(exc)}"


def describe_path(target: Path, allowed_roots: Sequence[Path]) -> str:
    """Return detailed metadata text for a file or directory."""
    resolved = target.expanduser().resolve()
    if not is_path_allowed(resolved, allowed_roots):
        return "⛔ Path is outside allowed_paths."
    if not resolved.exists():
        return "❌ Item no longer exists."

    st = resolved.stat()
    mtime = datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
    kind = "📁 Directory" if resolved.is_dir() else "📄 File"
    size_line = "" if resolved.is_dir() else f"• Size: <b>{format_bytes(st.st_size)}</b>\n"
    ext_line = f"• Format: <code>{escape_html(resolved.suffix or 'none')}</code>\n" if resolved.is_file() else ""
    return (
        f"{kind}: <b>{escape_html(resolved.name)}</b>\n"
        f"{size_line}"
        f"{ext_line}"
        f"• Modified: <code>{mtime}</code>\n"
        f"• Path: <code>{escape_html(resolved)}</code>"
    )


async def stream_download_url(
    url: str,
    dest_path: Path,
    *,
    proxy_url: str | None = None,
    expected_size: int = 0,
    progress_cb: Callable[[int, int, float], Awaitable[None]] | None = None,
    cancel_event: asyncio.Event | None = None,
) -> tuple[bool, int, str | None]:
    """
    Stream-download a URL to dest_path via .part temp file with live progress callbacks.
    Returns (ok, total_bytes_written, error_message).
    """
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    part_path = dest_path.with_name(f".{dest_path.name}.part")
    timeout = httpx.Timeout(connect=15.0, read=60.0, write=15.0, pool=15.0)
    downloaded = 0
    started = time.monotonic()

    try:
        async with build_httpx_client(proxy_url=proxy_url, timeout=timeout) as client:
            async with client.stream("GET", url, follow_redirects=True) as resp:
                resp.raise_for_status()
                header_len = resp.headers.get("content-length")
                total_size = int(header_len) if header_len and header_len.isdigit() else int(expected_size or 0)

                with part_path.open("wb") as fh:
                    async for chunk in resp.aiter_bytes(chunk_size=65536):
                        if cancel_event is not None and cancel_event.is_set():
                            raise asyncio.CancelledError("Download cancelled by user")
                        if not chunk:
                            continue
                        fh.write(chunk)
                        downloaded += len(chunk)
                        if progress_cb is not None:
                            await progress_cb(downloaded, total_size, max(0.001, time.monotonic() - started))

        if progress_cb is not None:
            await progress_cb(downloaded, total_size or downloaded, max(0.001, time.monotonic() - started))
        part_path.replace(dest_path)
        return True, downloaded, None
    except asyncio.CancelledError:
        part_path.unlink(missing_ok=True)
        return False, downloaded, "Download cancelled."
    except Exception as exc:
        part_path.unlink(missing_ok=True)
        return False, downloaded, str(exc) or exc.__class__.__name__
