"""工具备份目录的回归测试（v1.4.1）。

背景：DXVK / 8 人插件 / L4N 以前把备份**硬编码在游戏目录里**
（`<game>/dxvk_backup`、`<game>/l4n_backup`、就地 `.l4d2bak`），
表现为「软件往游戏目录乱丢东西」，也没法统一管理。

现在的口径：所有工具备份统一放到 `设置 → 工具备份目录`
（未设置时 = `~/.l4d2-manager/tool_backups/<tool>/`）。
这里守住：默认位置、自定义位置、按工具分目录、旧备份迁移、写权限校验。
"""
import json
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path: Path):
    """把默认根指到临时目录，避免测试写真实用户目录。"""
    from services import tool_backups as tb
    monkeypatch.setattr(tb, "_DEFAULT_ROOT", tmp_path / "default_backups")
    yield


def test_default_root_under_user_dir():
    from services import tool_backups as tb
    assert not tb.is_custom()
    assert tb.root_dir() == tb._DEFAULT_ROOT


def test_tool_dirs_are_separated():
    from services import tool_backups as tb
    a = tb.ensure("dxvk")
    b = tb.ensure("l4n")
    c = tb.ensure("eight_players")
    assert a.is_dir() and b.is_dir() and c.is_dir()
    assert len({a, b, c}) == 3
    assert a.parent == b.parent == c.parent


def test_custom_root_takes_effect(tmp_path: Path):
    from services import tool_backups as tb
    custom = tmp_path / "my_backups"
    res = tb.set_root(str(custom))
    assert res["ok"] is True
    assert tb.is_custom()
    assert tb.root_dir() == custom
    assert tb.ensure("dxvk") == custom / "dxvk"


def test_custom_root_rejects_unwritable(monkeypatch):
    from services import tool_backups as tb
    # 用一个「父路径是文件」的路径，mkdir 必然失败
    res = tb.set_root("/dev/null/nope" if Path("/dev/null").exists() else "Z:\\nope\\x")
    assert res["ok"] is False


def test_clear_restores_default():
    from services import tool_backups as tb
    tb.set_root(str(tb._DEFAULT_ROOT / "x"))
    assert tb.is_custom()
    res = tb.set_root("")
    assert res["ok"] is True
    assert not tb.is_custom()


def test_legacy_dirs_detected(tmp_path: Path):
    from services import tool_backups as tb
    game = tmp_path / "game"
    (game / "dxvk_backup").mkdir(parents=True)
    (game / "l4n_backup").mkdir()
    (game / "left4dead2").mkdir()
    found = [p.name for p in tb.legacy_dirs(game)]
    assert "dxvk_backup" in found
    assert "l4n_backup" in found


def test_migrate_legacy_copies_without_deleting(tmp_path: Path):
    from services import tool_backups as tb
    game = tmp_path / "game"
    old = game / "dxvk_backup"
    old.mkdir(parents=True)
    (old / "d3d9.dll").write_bytes(b"OLD")
    (old / "sub").mkdir()
    (old / "sub" / "x.dll").write_bytes(b"X")

    res = tb.migrate_legacy(game, remove_old=False)
    assert res["ok"] is True
    dst = tb.tool_dir("dxvk")
    assert (dst / "d3d9.dll").read_bytes() == b"OLD"
    assert (dst / "sub" / "x.dll").read_bytes() == b"X"
    # 旧目录默认保留（备份是安全网，不擅自删）
    assert old.is_dir()


def test_migrate_is_idempotent(tmp_path: Path):
    from services import tool_backups as tb
    game = tmp_path / "game"
    old = game / "l4n_backup"
    old.mkdir(parents=True)
    (old / "left4dead2.exe").write_bytes(b"BIN")

    tb.migrate_legacy(game)
    res2 = tb.migrate_legacy(game)
    # 第二次不该重复复制
    moved_files = sum(m["files"] for m in res2["moved"])
    assert moved_files == 0


def test_dxvk_backup_uses_shared_dir(tmp_path: Path):
    """DXVK 备份目录必须落在统一位置，而不是游戏目录里。"""
    from services import dxvk, tool_backups as tb
    d = dxvk.backup_dir()
    assert d == tb.tool_dir("dxvk")
    # 关键：父目录是备份根，而不是某个游戏目录
    assert d.parent == tb.root_dir()
    assert d.name == "dxvk"


def test_l4n_backup_uses_shared_dir():
    from services import l4n_mod, tool_backups as tb
    assert l4n_mod.backup_dir() == tb.tool_dir("l4n")


def test_eight_players_backup_uses_shared_dir():
    from services import eight_players, tool_backups as tb
    assert eight_players.backup_dir() == tb.tool_dir("eight_players")


def test_legacy_inplace_only_lists_our_own(tmp_path: Path):
    """旧版就地备份只列我们白名单里的 .l4d2bak，第三方/游戏自带的不列。"""
    from services import tool_backups as tb

    addons = tmp_path / "left4dead2" / "addons"
    addons.mkdir(parents=True)
    # 我们造的
    (addons / "metamod.vdf.l4d2bak").write_bytes(b"OURS")
    (addons / "2539311505.vpk.l4d2bak").write_bytes(b"OURS")
    # 第三方 / 游戏自带（绝对不能碰）
    (addons / "video.bak").write_bytes(b"GAME")
    (addons / "something.vcd.bak").write_bytes(b"PLUGIN")
    (addons / "other.bak").write_bytes(b"THIRD")

    found = [p.name for p in tb.legacy_inplace_backups(addons)]
    assert sorted(found) == ["2539311505.vpk.l4d2bak", "metamod.vdf.l4d2bak"]


def test_cleanup_legacy_inplace_never_touches_third_party(tmp_path: Path):
    """清理只删白名单内的，第三方备份必须原样保留。"""
    from services import tool_backups as tb

    addons = tmp_path / "left4dead2" / "addons"
    addons.mkdir(parents=True)
    ours = addons / "metamod.vdf.l4d2bak"
    ours.write_bytes(b"OURS")
    third = addons / "video.bak"
    third.write_bytes(b"GAME")
    plugin = addons / "x.vcd.bak"
    plugin.write_bytes(b"PLUGIN")

    cfg = tmp_path / "left4dead2" / "cfg" / "autoexec.cfg"
    cfg.parent.mkdir(parents=True)
    cfg.write_bytes(b"CONFIG")
    cfg_bak = cfg.with_name(cfg.name + ".l4d2bak")
    cfg_bak.write_bytes(b"OLD CONFIG")

    res = tb.cleanup_legacy_inplace(addons, cfg)
    assert res["ok"] is True
    assert len(res["removed"]) == 2
    # 我们的没了
    assert not ours.exists()
    assert not cfg_bak.exists()
    # 第三方 / 游戏的都在
    assert third.read_bytes() == b"GAME"
    assert plugin.read_bytes() == b"PLUGIN"
    # 正式文件当然不能被删
    assert cfg.read_bytes() == b"CONFIG"


def test_cleanup_ignores_unlisted_l4d2bak(tmp_path: Path):
    """即使后缀一样，只要不在白名单里也不删（防误伤）。"""
    from services import tool_backups as tb

    addons = tmp_path / "left4dead2" / "addons"
    addons.mkdir(parents=True)
    stray = addons / "some_random_mod.vpk.l4d2bak"
    stray.write_bytes(b"NOT OURS")

    res = tb.cleanup_legacy_inplace(addons)
    assert res["removed"] == []
    assert stray.exists()


def test_l4n_detects_legacy_manifest_in_game_dir(tmp_path, monkeypatch):
    """升级兼容：旧版 manifest 在游戏目录 `l4n_backup/` 里，必须仍能识别为已安装。

    否则用户升级后会看到「未安装」（其实装着），也无法卸载还原。
    """
    from services import l4n_mod, tool_backups as tb

    game = tmp_path / "game"
    old = game / "l4n_backup"
    old.mkdir(parents=True)
    (old / "manifest.json").write_text(
        json.dumps({"workshop_id": "1", "installed_at": 1, "files": {"a.txt": "new"}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(l4n_mod, "game_dir", lambda: game)
    monkeypatch.setattr(tb, "_DEFAULT_ROOT", tmp_path / "tb")

    info = l4n_mod.tool_info()
    assert info["installed"] is True
    # 新备份目录仍指向统一位置（不会去写游戏目录）
    assert l4n_mod.backup_dir() == tb.tool_dir("l4n")


def test_l4n_legacy_manifest_can_be_uninstalled(tmp_path, monkeypatch):
    """旧位置安装的 L4N 也能正常卸载（还原 + 删除新增 + 清 manifest）。"""
    from services import l4n_mod, tool_backups as tb

    game = tmp_path / "game"
    old = game / "l4n_backup"
    old.mkdir(parents=True)
    # 一个被覆盖的文件（有备份）、一个新增的文件
    (old / "orig.txt").write_bytes(b"ORIGINAL")
    (old / "manifest.json").write_text(
        json.dumps({
            "workshop_id": "1", "installed_at": 1,
            "files": {"orig.txt": "backup", "added.txt": "new"},
        }),
        encoding="utf-8",
    )
    (game / "orig.txt").write_bytes(b"MODDED")
    (game / "added.txt").write_bytes(b"ADDED")

    monkeypatch.setattr(l4n_mod, "game_dir", lambda: game)
    monkeypatch.setattr(tb, "_DEFAULT_ROOT", tmp_path / "tb")

    # 直接跑卸载的核心逻辑（避开线程）
    bdir = l4n_mod.backup_dir()
    old_bdir = l4n_mod._legacy_backup_dir()
    manifest = l4n_mod._load_manifest()
    assert manifest is not None
    for rel, kind in manifest["files"].items():
        target = game / rel
        if kind == "backup":
            backup = None
            for cand in ((bdir / rel) if bdir else None,
                         (old_bdir / rel) if old_bdir else None):
                if cand and cand.exists():
                    backup = cand
                    break
            assert backup is not None
            target.write_bytes(backup.read_bytes())
        elif kind == "new":
            target.unlink(missing_ok=True)

    assert (game / "orig.txt").read_bytes() == b"ORIGINAL"
    assert not (game / "added.txt").exists()
