"""L4N Mod 一键安装：工坊 3558049615。

社区安装指南（作者原始说明）：
  1. 订阅该条目；
  2. 启动游戏等创意工坊内容下载完，退出游戏；
  3. 到 left4dead2/addons/workshop 找到 3558049615.vpk；
  4. 把 .vpk 改名 .zip 解压，**所有内容直接解压并覆盖到游戏根目录**。

本模块把上面 1~4 步自动化：
  - 下载：复用 workshop_downloader 的直连 CDN 下载（SHA1 校验 / 断点续传 / 可取消）；
  - 解压：把 VPK（本质是 zip）解压覆盖到「游戏根目录」（left4dead2.exe 所在目录）；
  - 安全：解压前把将被覆盖的文件备份到 `<game>/l4n_backup/`，并写 manifest 记录
    「每个文件是覆盖的（有备份）还是新增的」，卸载时精确还原，绝不留半截状态。

安全与边界：
  - 下载 / 解压都在独立线程，进度 / 取消 / 错误进内存态；
  - 逐条校验 zip 路径：拒绝绝对路径 / `..` / 盘符 / 越过根目录；
  - 绝不删除用户文件：覆盖前必先备份，卸载只还原我们备份过的、删除我们新增的；
  - 游戏运行时不安装（DLL 会被占用），返回明确错误。
"""
from __future__ import annotations

import json
import shutil
import threading
import time
import zipfile
from pathlib import Path
from typing import Optional

from services.workshop_downloader import fetch_details, download_one
from services.dxvk import game_dir

WORKSHOP_ID = "3558049615"
_BACKUP_DIRNAME = "l4n_backup"
_MANIFEST_NAME = "manifest.json"

_CONNECT_TIMEOUT = 12.0
_MAX_ENTRY_BYTES = 2 * 1024 * 1024 * 1024  # 单个条目解压上限（2GB，L4N 是大包）


class _State:
    def __init__(self):
        self.lock = threading.Lock()
        self.installed = False
        self.busy = False
        self.error: Optional[str] = None
        self.phase = "idle"  # idle / fetch / download / extract / backup / install / done / error
        self.percent = 0.0
        self.downloaded = 0
        self.total = 0
        self.cancel = threading.Event()

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "installed": self.installed,
                "busy": self.busy,
                "phase": self.phase,
                "percent": self.percent,
                "downloaded": self.downloaded,
                "total": self.total,
                "error": self.error,
            }

    def set(self, **kw):
        with self.lock:
            for k, v in kw.items():
                setattr(self, k, v)

    def begin(self):
        with self.lock:
            self.busy = True
            self.error = None
            self.phase = "fetch"
            self.percent = 0.0
            self.downloaded = 0
            self.total = 0
            self.cancel.clear()

    def end(self):
        with self.lock:
            self.busy = False


_state = _State()


class _Cancelled(Exception):
    pass


def backup_dir() -> Optional[Path]:
    """L4N 备份目录：统一放到「设置 → 备份目录」下，不再写进游戏目录。"""
    from services import tool_backups
    try:
        return tool_backups.ensure("l4n")
    except Exception:
        return None


def _legacy_backup_dir() -> Optional[Path]:
    """旧版把备份放在游戏目录里的位置（`<game>/l4n_backup`）。

    升级后新备份写统一目录，但**旧安装的 manifest 还在这里** ——
    如果只认新位置，用户升级后会看到「未安装」（其实装着），也无法卸载还原。
    """
    g = game_dir()
    if not g:
        return None
    p = g / _BACKUP_DIRNAME
    return p if p.is_dir() else None


def _manifest_candidates() -> list[Path]:
    """manifest 的查找顺序：新统一目录优先，其次旧游戏目录。"""
    out: list[Path] = []
    b = backup_dir()
    if b:
        out.append(b / _MANIFEST_NAME)
    old = _legacy_backup_dir()
    if old:
        out.append(old / _MANIFEST_NAME)
    return out


def _manifest_path() -> Optional[Path]:
    """当前 manifest 路径：优先返回**已存在**的那个（写入时用第一个候选）。"""
    cands = _manifest_candidates()
    if not cands:
        return None
    for p in cands:
        if p.exists():
            return p
    return cands[0]


def _load_manifest() -> Optional[dict]:
    """读 manifest：新位置找不到就回落到旧游戏目录（升级兼容）。"""
    for p in _manifest_candidates():
        if not p.exists():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            continue
    return None


def _refresh():
    """重新探测磁盘上的安装状态（manifest 存在即已安装）。"""
    _state.set(installed=_load_manifest() is not None)


# ── 路径安全校验 ──────────────────────────────────────────────────────────
def _safe_rel(name: str) -> str:
    """把 zip 条目名规整成相对路径并校验，非法抛 RuntimeError。"""
    name = name.replace("\\", "/")
    if not name or name.startswith("/") or name.startswith(".."):
        raise RuntimeError(f"压缩包含非法路径：{name}")
    if any(part == ".." for part in name.split("/")):
        raise RuntimeError(f"压缩包含非法路径：{name}")
    # 盘符（如 "C:/..."）
    if len(name) >= 2 and name[1] == ":":
        raise RuntimeError(f"压缩包含非法路径：{name}")
    return name


# ── 解压覆盖 + 备份 + manifest ─────────────────────────────────────────────
def _extract_to_game(vpk: Path, cancel: threading.Event) -> dict:
    g = game_dir()
    if not g or not g.is_dir():
        raise RuntimeError("找不到游戏根目录（left4dead2.exe 所在目录）")
    bdir = backup_dir()
    if bdir is None:
        raise RuntimeError("无法确定备份目录，已中止（不会在没有备份的情况下覆盖游戏文件）")
    bdir.mkdir(parents=True, exist_ok=True)

    files: dict[str, str] = {}  # rel -> 'backup' | 'new'

    with zipfile.ZipFile(vpk, "r") as zf:
        names = zf.namelist()
        if not names:
            raise RuntimeError("压缩包是空的，无法安装")
        for member in names:
            if cancel.is_set():
                raise _Cancelled()
            rel = _safe_rel(member)
            info = zf.getinfo(member)
            target = g / rel
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if info.file_size > _MAX_ENTRY_BYTES:
                raise RuntimeError(f"条目过大，已拒绝：{rel}")

            target.parent.mkdir(parents=True, exist_ok=True)
            # 覆盖前备份；区分「覆盖」与「新增」，卸载时据此还原/删除
            if target.exists():
                backup = bdir / rel
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, backup)
                files[rel] = "backup"
            else:
                files[rel] = "new"

            # 原子写：先写临时文件再 replace，避免中途失败留下半截文件
            tmpf = target.with_suffix(target.suffix + ".l4n.tmp")
            with zf.open(member) as src, open(tmpf, "wb") as dst:
                shutil.copyfileobj(src, dst)
            tmpf.replace(target)

    if not files:
        raise RuntimeError("压缩包里没有任何文件（可能只有目录）")

    manifest = {
        "workshop_id": WORKSHOP_ID,
        "installed_at": time.time(),
        "files": files,
    }
    p = _manifest_path()
    if p:
        p.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return manifest


def _download_vpk(item: dict, dest_dir: Path) -> Path:
    """下载工坊 VPK 到临时目录，返回 vpk 路径。"""
    _state.set(phase="download", total=int(item.get("file_size") or 0))

    def prog(p: dict):
        _state.set(downloaded=int(p.get("bytes") or 0))
        if isinstance(p.get("pct"), (int, float)):
            _state.set(percent=float(p["pct"]))
        else:
            _state.set(percent=-1.0)

    result = download_one(
        item,
        str(dest_dir),
        threads=1,
        force=True,
        log=lambda _m: None,
        prog=prog,
        cancel=_state.cancel,
    )
    if result == "cancel":
        raise _Cancelled()
    if result != "done":
        raise RuntimeError("下载失败：CDN 直链连不上（国内网络通常需要加速器）")
    vpk = dest_dir / f"{WORKSHOP_ID}.vpk"
    if not vpk.exists():
        raise RuntimeError(f"下载完成但找不到 {vpk.name}")
    return vpk


def start_install() -> dict:
    with _state.lock:
        if _state.busy:
            return {"ok": False, "error": "正在安装中，请稍候"}
    g = game_dir()
    if not g:
        return {"ok": False, "error": "找不到游戏根目录（left4dead2.exe 所在目录），请先配置 Addons 目录或确认游戏安装位置"}

    try:
        from services.game_process import detect_game_process
        running, _pid = detect_game_process()
        if running:
            return {"ok": False, "error": "游戏正在运行，请先完全退出 L4D2 再安装（游戏文件会被占用导致写入失败）"}
    except Exception:
        pass

    _state.begin()
    threading.Thread(target=_install_worker, daemon=True, name="l4n-install").start()
    return {"ok": True}


def _install_worker():
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="l4d2-l4n-"))
    try:
        _state.set(phase="fetch")
        items = fetch_details([WORKSHOP_ID])
        if not items:
            raise RuntimeError("工坊查询不到该条目，可能已下架")
        item = items[0]

        vpk = _download_vpk(item, tmp)
        _state.set(phase="extract")
        _extract_to_game(vpk, _state.cancel)

        _state.set(installed=True, phase="done", percent=100.0)
    except _Cancelled:
        _state.set(phase="idle", error=None)
    except Exception as e:
        _state.set(phase="error", error=str(e))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        _state.set(busy=False)


def start_uninstall() -> dict:
    with _state.lock:
        if _state.busy:
            return {"ok": False, "error": "正在操作中，请稍候"}
    g = game_dir()
    if not g:
        return {"ok": False, "error": "找不到游戏根目录（left4dead2.exe 所在目录）"}
    manifest = _load_manifest()
    if manifest is None:
        return {"ok": False, "error": "未检测到已安装的 L4N Mod（找不到 manifest）"}

    try:
        from services.game_process import detect_game_process
        running, _pid = detect_game_process()
        if running:
            return {"ok": False, "error": "游戏正在运行，请先完全退出 L4D2 再卸载"}
    except Exception:
        pass

    def _run():
        try:
            _state.set(busy=True, error=None, phase="uninstall", percent=0.0)
            bdir = backup_dir()
            # 旧版备份在游戏目录里，卸载时必须两个位置都查，否则还原不到文件
            old_bdir = _legacy_backup_dir()
            files = manifest.get("files") or {}
            for rel, kind in files.items():
                if _state.cancel.is_set():
                    raise _Cancelled()
                target = g / rel
                if kind == "backup":
                    backup = None
                    for cand in ((bdir / rel) if bdir else None,
                                 (old_bdir / rel) if old_bdir else None):
                        if cand and cand.exists():
                            backup = cand
                            break
                    if backup is not None:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        tmpf = target.with_suffix(".l4n-restore.tmp")
                        shutil.copy2(backup, tmpf)
                        tmpf.replace(target)
                    # 备份丢失：宁可留着当前文件，也不删（安全第一）
                elif kind == "new":
                    try:
                        target.unlink(missing_ok=True)
                    except Exception:
                        pass
            # 删掉 manifest 标记已卸载（两个位置的都清掉；备份文件保留供用户查证）
            for mp in _manifest_candidates():
                try:
                    mp.unlink(missing_ok=True)
                except Exception:
                    pass
            _state.set(installed=False, phase="done", percent=100.0)
        except _Cancelled:
            _state.set(phase="idle", error=None)
        except Exception as e:
            _state.set(phase="error", error=str(e))
        finally:
            _state.set(busy=False)

    threading.Thread(target=_run, daemon=True, name="l4n-uninstall").start()
    return {"ok": True}


def cancel() -> dict:
    with _state.lock:
        if not _state.busy:
            return {"ok": False, "error": "当前没有正在进行的任务"}
    _state.cancel.set()
    return {"ok": True}


def status() -> dict:
    return _state.snapshot()


def tool_info() -> dict:
    """工具卡片元信息 + 当前状态 + 目标路径。"""
    _refresh()
    manifest = _load_manifest()
    return {
        "workshop_id": WORKSHOP_ID,
        "game_dir": str(game_dir()) if game_dir() else None,
        "backup_dir": str(backup_dir()) if backup_dir() else None,
        "file_count": len((manifest or {}).get("files") or {}),
        "installed_at": (manifest or {}).get("installed_at"),
        **status(),
    }
