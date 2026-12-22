"""工具备份目录（DXVK / 8 人插件 / L4N 共用）。

背景（v1.4.1 修复）：这三类工具的备份以前各自硬编码在**游戏目录**里
（`<game>/dxvk_backup`、`<game>/l4n_backup` 等），结果：
  * 游戏根目录被塞进一堆备份文件，看起来像软件乱丢东西；
  * 用户无法统一管理，也没法挪到别的盘；
  * 备份散落导致「哪些是本软件改的」说不清。

现在的口径：**所有工具备份统一放在一个可配置目录**。
  * 设置里有 `tool_backup_dir` 就用它；
  * 没设就落到用户目录 `~/.l4d2-manager/tool_backups/`（不污染游戏目录）；
  * 每个工具一个子目录（dxvk / eight_players / l4n），互不干扰。
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Optional

# 默认根：用户目录下，和 data.json 同级，绝不写进游戏目录
_DEFAULT_ROOT = Path.home() / ".l4d2-manager" / "tool_backups"


def _configured_root() -> Optional[Path]:
    """读设置里的备份目录；空/非法返回 None。"""
    try:
        from services.data_store import get_setting
        raw = get_setting("tool_backup_dir", None)
    except Exception:
        return None
    if not raw or not isinstance(raw, str):
        return None
    raw = raw.strip()
    if not raw:
        return None
    return Path(raw)


def default_root() -> Path:
    """默认备份根目录（用户没自定义时用它）。"""
    return _DEFAULT_ROOT


def root_dir() -> Path:
    """备份根目录（不保证已存在）。"""
    cfg = _configured_root()
    return cfg if cfg else _DEFAULT_ROOT


def is_custom() -> bool:
    """是否用了用户自定义目录（界面据此提示「正在使用自定义备份目录」）。"""
    return _configured_root() is not None


def tool_dir(tool: str) -> Path:
    """某个工具的备份子目录：<root>/<tool>/。"""
    return root_dir() / tool


def ensure(tool: str) -> Path:
    """确保工具备份子目录存在并返回它。"""
    d = tool_dir(tool)
    d.mkdir(parents=True, exist_ok=True)
    return d


def set_root(path: Optional[str]) -> dict:
    """保存备份根目录（空 = 恢复默认）。返回 {ok, root, error}。"""
    try:
        from services.data_store import set_setting
        value = (path or "").strip()
        if value:
            p = Path(value)
            # 必须是可写目录：不存在就尝试建；建不出来直接拒绝，别等到备份时才发现
            p.mkdir(parents=True, exist_ok=True)
            probe = p / ".l4d2_write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            set_setting("tool_backup_dir", str(p))
            return {"ok": True, "root": str(p)}
        set_setting("tool_backup_dir", "")
        return {"ok": True, "root": str(_DEFAULT_ROOT)}
    except OSError as e:
        return {"ok": False, "error": f"备份目录不可写：{e}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def legacy_dirs(game_dir: Optional[Path]) -> list[Path]:
    """旧版遗留在游戏目录里的备份目录（用于「迁移到新位置」与清理）。"""
    if not game_dir:
        return []
    out = []
    for name in ("dxvk_backup", "l4n_backup", "eight_players_backup"):
        p = Path(game_dir) / name
        if p.is_dir():
            out.append(p)
    return out


# 旧目录名 → 新工具子目录名
_LEGACY_MAP = {
    "dxvk_backup": "dxvk",
    "l4n_backup": "l4n",
    "eight_players_backup": "eight_players",
}

# 旧版 8 人插件**就地**生成的备份后缀（`<file>.l4d2bak`）。
# 注意：只清理这个后缀 —— 游戏/插件/第三方自带的 `video.bak`、`*.vcd.bak`、
# `*.lmp.bak` 等**一律不动**（那些不是我们造的）。
_LEGACY_INPLACE_SUFFIX = ".l4d2bak"

# 我们可能就地留过 .l4d2bak 的**确切相对路径白名单**（相对 addons 目录）。
# 不用通配扫描：避免误删第三方同名后缀文件。
_LEGACY_INPLACE_FILES = (
    "metamod.vdf",
    "2539311505.vpk",
    "sourcemod/plugins/l4d2_rmc.smx",
    "sourcemod/plugins/l4d2_unreservelobby.smx",
    "l4dtoolz.dll",
    "l4dtoolz.vdf",
)


def legacy_inplace_backups(addons_dir: Optional[Path]) -> list[Path]:
    """旧版 8 人插件就地留下的 `<file>.l4d2bak`（白名单内、确实存在的）。"""
    if not addons_dir:
        return []
    out = []
    base = Path(addons_dir)
    for rel in _LEGACY_INPLACE_FILES:
        p = base / (rel + _LEGACY_INPLACE_SUFFIX)
        if p.is_file():
            out.append(p)
    # cfg/autoexec.cfg 在 addons 的兄弟目录，由调用方另行处理
    return out


def cleanup_legacy_inplace(addons_dir: Optional[Path],
                           cfg_path: Optional[Path] = None) -> dict:
    """清理旧版就地备份（**只删白名单里我们自造的那些**）。

    绝不按通配符扫 `.bak`：游戏/插件/第三方自带的备份（video.bak、*.vcd.bak、
    *.lmp.bak 等）不归我们管，一律不动。
    """
    removed: list[str] = []
    errors: list[str] = []
    targets = legacy_inplace_backups(addons_dir)
    if cfg_path:
        p = Path(str(cfg_path) + _LEGACY_INPLACE_SUFFIX)
        if p.is_file():
            targets.append(p)
    for p in targets:
        try:
            p.unlink()
            removed.append(str(p))
        except OSError as e:
            errors.append(f"{p}: {e}")
    return {"ok": not errors, "removed": removed, "errors": errors}


def migrate_legacy(game_dir: Optional[Path], remove_old: bool = False) -> dict:
    """把游戏目录里的旧备份搬进统一备份目录。

    默认**只复制不删除**（remove_old=False）：备份是安全网，宁可多留一份，
    也不要在用户没确认前删掉。搬完可在界面上让用户自己决定是否清理旧目录。
    """
    moved: list[dict] = []
    errors: list[str] = []
    for old in legacy_dirs(game_dir):
        tool = _LEGACY_MAP.get(old.name)
        if not tool:
            continue
        dst = tool_dir(tool)
        try:
            dst.mkdir(parents=True, exist_ok=True)
            n = 0
            for src in old.rglob("*"):
                if not src.is_file():
                    continue
                rel = src.relative_to(old)
                target = dst / rel
                if target.exists() and target.stat().st_size == src.stat().st_size:
                    continue      # 已搬过
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, target)
                n += 1
            moved.append({"from": str(old), "to": str(dst), "files": n})
            if remove_old and n == 0:
                # 只有「目标已全部就位」才敢删旧目录
                shutil.rmtree(old, ignore_errors=True)
        except (OSError, shutil.Error) as e:
            errors.append(f"{old}: {e}")
    return {"ok": not errors, "moved": moved, "errors": errors}


def open_dir(tool: Optional[str] = None) -> dict:
    """在资源管理器里打开备份目录（供设置页/工具页按钮）。"""
    d = ensure(tool) if tool else root_dir()
    d.mkdir(parents=True, exist_ok=True)
    try:
        if os.name == "nt":
            os.startfile(str(d))  # type: ignore[attr-defined]
        return {"ok": True, "path": str(d)}
    except OSError as e:
        return {"ok": False, "path": str(d), "error": str(e)}
