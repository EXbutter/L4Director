"""工具页游戏路径解析的回归测试（v1.4.1）。

背景（真实事故）：设置页保存 addons 路径时只写 `config.json`，而工具页
（DXVK / 8 人插件 / L4N）读的是 `data.json.settings.addons_path`。两边不同源，
data.json 里没有该键时工具拿到 None，静默回落到「扫 Steam 库」→ 把 Mod 装到
另一个游戏目录。

这里守住三件事：
  1. `data_store.get_addons_path()` 是唯一真源（config.json 优先、data.json 兜底）；
  2. 保存路径时两个文件一起写，不再分叉；
  3. 三个工具解析出的游戏根目录与设置一致（且不会被「随便一个 addons 目录」骗到）。
"""
import json
from pathlib import Path

import pytest


@pytest.fixture
def game_tree(tmp_path: Path) -> Path:
    """造一个假的 L4D2 目录结构：<game>/left4dead2/addons/workshop。"""
    game = tmp_path / "Left 4 Dead 2"
    addons = game / "left4dead2" / "addons"
    (addons / "workshop").mkdir(parents=True)
    return game


def test_get_addons_path_reads_config_json_when_data_json_missing(monkeypatch, game_tree):
    """历史配置只在 config.json 里时，也必须能读到（否则工具静默装错）。"""
    from services import data_store as ds

    addons = game_tree / "left4dead2" / "addons"
    cfg = ds._CACHE_DIR / "config.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps({"addons_path": str(addons)}), encoding="utf-8")

    assert ds.get_addons_path() == str(addons)


def test_get_addons_path_falls_back_to_data_json(monkeypatch, game_tree):
    """没有 config.json 时回落到 data.json.settings。"""
    from services import data_store as ds

    addons = game_tree / "left4dead2" / "addons"
    cfg = ds._CACHE_DIR / "config.json"
    if cfg.exists():
        cfg.unlink()
    ds.set_setting("addons_path", str(addons))

    assert ds.get_addons_path() == str(addons)


def test_set_addons_path_writes_both_sources(monkeypatch, game_tree):
    """保存路径必须两个文件一起写，否则又会分叉。"""
    from services import data_store as ds

    addons = game_tree / "left4dead2" / "addons"
    ds.set_addons_path(str(addons))

    cfg = json.loads((ds._CACHE_DIR / "config.json").read_text(encoding="utf-8"))
    assert cfg["addons_path"] == str(addons)
    assert ds.get_setting("addons_path") == str(addons)


def test_scanner_set_addons_path_syncs_to_data_json(monkeypatch, game_tree):
    """扫描器（设置页入口）保存路径后，data.json 也要有值 —— 工具读的就是它。"""
    from services import data_store as ds
    from services.mod_scanner import ModScanner

    addons = game_tree / "left4dead2" / "addons"
    s = ModScanner()
    assert s.set_addons_path(str(addons)) is True

    assert ds.get_setting("addons_path") == str(addons.resolve())
    assert s.get_addons_path() == str(addons.resolve())


def test_tools_resolve_game_dir_from_settings(monkeypatch, game_tree):
    """三个工具必须都指向设置里的那个游戏目录（而不是 Steam 库里的另一个）。"""
    from services import data_store as ds
    from services import dxvk, eight_players, l4n_mod

    addons = game_tree / "left4dead2" / "addons"
    ds.set_addons_path(str(addons))
    # 不让环境变量/Steam 探测插手
    monkeypatch.delenv("L4D2_GAME_DIR", raising=False)
    monkeypatch.setattr(
        "services.workshop_downloader.steam_libraries", lambda: [], raising=False
    )

    expected = game_tree.resolve()
    assert dxvk.game_dir().resolve() == expected
    assert eight_players.game_dir().resolve() == expected
    # l4n_mod 直接复用 dxvk.game_dir
    assert l4n_mod.game_dir().resolve() == expected


def test_tools_ignore_bogus_addons_dir(monkeypatch, tmp_path: Path):
    """addons 不在 <game>/left4dead2/addons 结构下时，不要瞎猜游戏目录。"""
    from services import data_store as ds
    from services import dxvk, eight_players

    bogus = tmp_path / "random" / "addons"
    bogus.mkdir(parents=True)
    ds.set_addons_path(str(bogus))
    monkeypatch.delenv("L4D2_GAME_DIR", raising=False)
    monkeypatch.setattr(
        "services.workshop_downloader.steam_libraries", lambda: [], raising=False
    )

    # 猜不出来就返回 None，让调用方报「请先配置」，而不是装到错误目录
    assert dxvk._game_dir_from_addons() is None
    assert eight_players.game_dir() is None
