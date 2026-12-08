import asyncio
import shutil
import zipfile
from pathlib import Path

from pc_remote.modules import files


def test_list_directory_and_path_restrictions(tmp_path: Path) -> None:
    root = tmp_path / "allowed"
    root.mkdir()
    (root / "sub").mkdir()
    (root / "a.txt").write_text("hello", encoding="utf-8")
    outside = tmp_path / "secret"
    outside.mkdir()

    entries, total, total_pages, err = files.list_directory(root, [root], page=0, page_size=10)
    assert err is None
    assert total == 2
    assert total_pages == 1
    assert entries[0].is_dir is True
    assert entries[0].name == "sub"
    assert entries[1].name == "a.txt"

    _, _, _, err_outside = files.list_directory(outside, [root])
    assert err_outside is not None


def test_prepare_download_file_and_zip_folder(tmp_path: Path) -> None:
    root = tmp_path / "allowed"
    sub = root / "bundle"
    sub.mkdir(parents=True)
    f = sub / "data.txt"
    f.write_text("some content", encoding="utf-8")
    empty = root / "empty.txt"
    empty.write_text("", encoding="utf-8")

    # Regular file
    p, is_tmp, err = asyncio.run(files.prepare_download(f, [root], max_mb=10))
    assert err is None
    assert p == f.resolve()
    assert is_tmp is False

    # Empty file rejected
    p_empty, _, err_empty = asyncio.run(files.prepare_download(empty, [root], max_mb=10))
    assert p_empty is None
    assert err_empty is not None

    # Folder zipped automatically
    p_zip, is_tmp_zip, err_zip = asyncio.run(files.prepare_download(sub, [root], max_mb=10))
    assert err_zip is None
    assert p_zip is not None and p_zip.suffix == ".zip" and p_zip.exists()
    assert is_tmp_zip is True
    shutil.rmtree(p_zip.parent, ignore_errors=True)


def test_search_and_delete_guards(tmp_path: Path) -> None:
    root = tmp_path / "allowed"
    root.mkdir()
    target = root / "report_2026.log"
    target.write_text("log", encoding="utf-8")

    res = files.search_files(root, "report", [root])
    assert "report_2026.log" in res

    # Cannot delete root itself
    ok_root, _ = files.delete_path(root, [root])
    assert ok_root is False

    ok_del, _ = files.delete_path(target, [root])
    assert ok_del is True
    assert not target.exists()


def test_move_copy_rename_mkdir_and_extract(tmp_path: Path) -> None:
    root = tmp_path / "allowed"
    src_dir = root / "src"
    dest_dir = root / "dest"
    src_dir.mkdir(parents=True)
    dest_dir.mkdir(parents=True)

    f = src_dir / "note.txt"
    f.write_text("abc", encoding="utf-8")

    # Rename with extension-only change & full name
    ok_ren, _, renamed = files.rename_path(f, ".md", [root])
    assert ok_ren is True and renamed is not None
    assert renamed.name == "note.md"

    # Copy to dest
    ok_cp, _, copied = files.copy_path(renamed, dest_dir, [root])
    assert ok_cp is True and copied is not None
    assert copied.exists() and renamed.exists()

    # Move to dest (collision produces unique name)
    ok_mv, _, moved = files.move_path(renamed, dest_dir, [root])
    assert ok_mv is True and moved is not None
    assert moved.exists() and not renamed.exists()
    assert moved.name == "note (1).md"

    # Prevent moving dir into itself
    ok_self, _, _ = files.move_path(root, dest_dir, [root])
    assert ok_self is False

    # Mkdir
    ok_mk, _, created = files.create_directory(root, "NewFolder", [root])
    assert ok_mk is True and created is not None and created.is_dir()

    # Extract zip + Zip Slip guard
    zpath = root / "pack.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("hello.txt", "world")
    ok_ext, _ = asyncio.run(files.extract_archive(zpath, [root]))
    assert ok_ext is True
    assert (root / "pack" / "hello.txt").read_text(encoding="utf-8") == "world"

    bad_zip = root / "bad.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../../evil.txt", "nope")
    ok_bad, msg_bad = asyncio.run(files.extract_archive(bad_zip, [root]))
    assert ok_bad is False
    assert "unsafe" in msg_bad.lower()


def test_resolve_upload_filename() -> None:
    assert files.resolve_upload_filename("video.mp4", ".mkv") == "video.mkv"
    assert files.resolve_upload_filename("video.mp4", "clip") == "clip.mp4"
    assert files.resolve_upload_filename("video.mp4", "clip.webm") == "clip.webm"
    assert files.resolve_upload_filename("video.mp4", "../../hack.sh") == "hack.sh"
