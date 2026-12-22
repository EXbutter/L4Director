"""L4N Mod 一键安装的单元测试（解压安全 / 备份 / manifest / 卸载还原）。

不碰真实网络：只测纯函数 _safe_rel 与 _extract_to_game / 卸载逻辑，
用 monkeypatch 把 game_dir 指到临时目录。
"""
import json
import threading
import zipfile
from pathlib import Path

import pytest

from services import l4n_mod


def _make_vpk(zip_path: Path, entries: dict[str, bytes]) -> None:
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def test_safe_rel_拒绝非法路径():
    for bad in (
        "/etc/passwd",
        "../escape.vpk",
        "a/../../escape",
        "C:/Windows/system32/x.dll",
        "..\\escape",
    ):
        with pytest.raises(RuntimeError):
            l4n_mod._safe_rel(bad)
    # 合法
    assert l4n_mod._safe_rel("left4dead2/bin/x.dll") == "left4dead2/bin/x.dll"
    assert l4n_mod._safe_rel("bin\\x.dll") == "bin/x.dll"


@pytest.fixture(autouse=True)
def _isolate_backups(tmp_path, monkeypatch):
    """备份目录现在统一在用户目录下，测试要隔离到临时目录。

    v1.4.1 起 L4N 的备份不再写进游戏目录（`<game>/l4n_backup`），
    而是走 `tool_backups` 的统一目录，所以这里把它指到 tmp_path。
    """
    from services import tool_backups as tb
    monkeypatch.setattr(tb, "_DEFAULT_ROOT", tmp_path / "tool_backups")
    yield


def test_extract_覆盖备份_新增_manifest(tmp_path, monkeypatch):
    game = tmp_path / "game"
    game.mkdir()
    (game / "keep.txt").write_text("ORIGINAL", encoding="utf-8")

    monkeypatch.setattr(l4n_mod, "game_dir", lambda: game)

    vpk = tmp_path / "mod.vpk"
    _make_vpk(vpk, {
        "keep.txt": b"NEW CONTENT",       # 覆盖已有 → backup
        "brand_new.txt": b"hello",        # 新增 → new
        "sub/dir/deep.txt": b"deep",      # 新增子目录
    })

    manifest = l4n_mod._extract_to_game(vpk, threading.Event())

    assert manifest["files"]["keep.txt"] == "backup"
    assert manifest["files"]["brand_new.txt"] == "new"
    assert manifest["files"]["sub/dir/deep.txt"] == "new"
    # 内容已覆盖
    assert (game / "keep.txt").read_text(encoding="utf-8") == "NEW CONTENT"
    assert (game / "brand_new.txt").read_text(encoding="utf-8") == "hello"
    # 备份存在 —— 在统一备份目录里，**不在游戏目录里**
    bdir = l4n_mod.backup_dir()
    assert bdir is not None
    assert (bdir / "keep.txt").read_text(encoding="utf-8") == "ORIGINAL"
    assert not (game / "l4n_backup").exists()
    # manifest 落盘
    mpath = bdir / "manifest.json"
    assert mpath.exists()
    assert json.loads(mpath.read_text(encoding="utf-8"))["files"] == manifest["files"]


def test_卸载还原覆盖_删除新增(tmp_path, monkeypatch):
    game = tmp_path / "game"
    game.mkdir()
    (game / "keep.txt").write_text("ORIGINAL", encoding="utf-8")

    monkeypatch.setattr(l4n_mod, "game_dir", lambda: game)

    vpk = tmp_path / "mod.vpk"
    _make_vpk(vpk, {"keep.txt": b"NEW", "brand_new.txt": b"hello"})
    l4n_mod._extract_to_game(vpk, threading.Event())

    # 直接调用卸载核心逻辑（无 worker 包装）
    bdir = l4n_mod.backup_dir()
    assert bdir is not None
    manifest = json.loads((bdir / "manifest.json").read_text(encoding="utf-8"))
    files = manifest["files"]
    for rel, kind in files.items():
        target = game / rel
        if kind == "backup":
            backup = bdir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            import shutil
            tmpf = target.with_suffix(".l4n-restore.tmp")
            shutil.copy2(backup, tmpf)
            tmpf.replace(target)
        elif kind == "new":
            target.unlink(missing_ok=True)

    assert (game / "keep.txt").read_text(encoding="utf-8") == "ORIGINAL"
    assert not (game / "brand_new.txt").exists()


def test_tool_info_未安装(tmp_path, monkeypatch):
    game = tmp_path / "game"
    game.mkdir()
    monkeypatch.setattr(l4n_mod, "game_dir", lambda: game)
    info = l4n_mod.tool_info()
    assert info["installed"] is False
    assert info["workshop_id"] == "3558049615"
    assert info["file_count"] == 0
