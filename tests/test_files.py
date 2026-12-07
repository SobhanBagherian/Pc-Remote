import asyncio
import shutil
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
