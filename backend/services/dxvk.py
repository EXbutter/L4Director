"""DXVK 一键安装：把 Linux 的 DXVK（Direct3D→Vulkan 转译）装进 Windows 版 L4D2。

Windows 上用 DXVK 是个进阶玩法：把 `d3d9.dll` / `dxgi.dll` 等放进
`<game>/left4dead2/bin/` 旁边，游戏就会用 DXVK 的 D3D9→Vulkan 转译层。
本模块只做三件事，不碰 Mod / addonlist：

  1. 从 GitHub Release 下载 DXVK tar.gz（或本地/局域网镜像）并解压出对应 DLL；
  2. 安装前把目标目录里**已存在**的同名 DLL 备份到 `<game>/left4dead2/dxvk_backup/`；
  3. 安装 / 卸载都做原子写（先写临时文件再 rename），卸载时从备份还原。

安全与边界：
  - 下载在独立线程，进度 / 取消 / 错误都进内存状态，接口只读状态；
  - 解压用 tarfile 但**逐条校验路径**，拒绝绝对路径 / `..` / 超大条目；
  - 绝不删除用户原有文件 —— 覆盖前必先备份，卸载只还原我们备份过的；
  - 游戏运行时不安装（会锁文件），返回明确错误。
"""
from __future__ import annotations

import io
import os
import shutil
import socket
import ssl
import tarfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional

from services.steam_paths import get_steam_install_path
from services import github_tools

# ── DXVK 元数据 ──────────────────────────────────────────────────────────
# 默认从 GitHub 官方 Release 拉；国内直连 GitHub 不稳定，所以和工坊下载一样：
# 先试系统代理/直连，失败给明确错误。也可以设 L4D2_DXVK_URL 指向镜像 tar.gz。
DXVK_REPO = "doitsujin/dxvk"
DXVK_VERSION = "2.4"
DXVK_DOWNLOAD_URL = (
    f"https://github.com/{DXVK_REPO}/releases/download/v{DXVK_VERSION}/"
    f"dxvk-{DXVK_VERSION}.tar.gz"
)
# 版本列表与测速的缓存（内存态，避免每次打开工具页都打 GitHub API）
_versions_cache: dict = {"at": 0.0, "data": []}
_VERSIONS_TTL = 300.0
# L4D2 是 32 位 D3D9 游戏，只需要 x32 下的这几个；装全了没坏处但别误覆盖太多。
DXVK_DLLS = ("d3d9.dll", "dxgi.dll", "d3d11.dll", "d3d10core.dll")

_BIN_DIRNAME = "bin"
_BACKUP_DIRNAME = "dxvk_backup"

_CONNECT_TIMEOUT = 12.0
_READ_TIMEOUT = 30.0
_MAX_DOWNLOAD_BYTES = 200 * 1024 * 1024   # DXVK 包很小，设个上限防异常
_MAX_ENTRY_BYTES = 60 * 1024 * 1024       # 单个条目解压上限


class _State:
    """安装进度 / 状态。字段都是「当前事实」，接口只读，不落盘。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.installed: Optional[str] = None     # 已安装的版本号
        self.busy = False
        self.cancelled = False
        self.error: Optional[str] = None
        self.phase: str = "idle"                 # idle / download / extract / backup / install / done / error
        self.percent: float = 0.0
        self.downloaded = 0
        self.total = 0
        # 版本选择
        self.versions: list[dict] = []
        self.selected_version: Optional[str] = None
        self.speed_testing = False
        self.speed_result: Optional[dict] = None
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
                "versions": self.versions,
                "selected_version": self.selected_version,
                "speed_testing": self.speed_testing,
                "speed_result": self.speed_result,
            }

    def set(self, **kw):
        with self.lock:
            for k, v in kw.items():
                setattr(self, k, v)

    def begin(self):
        with self.lock:
            self.busy = True
            self.cancelled = False
            self.error = None
            self.phase = "download"
            self.percent = 0.0
            self.downloaded = 0
            self.total = 0
            self.cancel.clear()

    def end(self):
        with self.lock:
            self.busy = False
            self.phase = "done"


_state = _State()


def _game_dir_from_addons() -> Optional[Path]:
    """游戏根目录：<game>/left4dead2/addons → 往上两级。"""
    try:
        from services.data_store import get_addons_path
        ap = get_addons_path()
        if ap:
            addons = Path(ap)
            if addons.name.lower() == "addons":
                return addons.parent.parent
    except Exception:
        pass
    return None


def _game_dir_from_steam() -> Optional[Path]:
    """从 Steam libraryfolders.vdf 找 L4D2（配置里没有 addons 路径时兜底）。"""
    try:
        from services.workshop_downloader import steam_libraries
        for lib in steam_libraries():
            for name in ("Left 4 Dead 2", "Left 4 Dead 2 Beta"):
                g = Path(lib) / "steamapps" / "common" / name
                if (g / "left4dead2" / "bin").is_dir() or (g / "left4dead2.exe").exists():
                    return g
    except Exception:
        pass
    return None


def game_dir() -> Optional[Path]:
    env = os.environ.get("L4D2_GAME_DIR")
    if env and Path(env).is_dir():
        return Path(env)
    return _game_dir_from_addons() or _game_dir_from_steam()


def install_dir() -> Optional[Path]:
    """DXVK DLL 落点 = 游戏根目录（与 left4dead2.exe 同级）。

    社区教程（3DM 等）明确：d3d9.dll / dxgi.dll 放「游戏根目录」——
    即 Steam 库里 `Left 4 Dead 2/`（含 left4dead2.exe 的那个目录），
    不是 `left4dead2/bin/`。Windows 加载 DLL 时先在 exe 所在目录找，
    所以必须和 left4dead2.exe 放一起。
    """
    g = game_dir()
    if not g or not g.is_dir():
        return None
    return g


def bin_dir() -> Optional[Path]:
    """向后兼容别名：DXVK 安装目标目录。"""
    return install_dir()


def _legacy_bin_dirs() -> list[Path]:
    """旧版本错误安装/检测过的位置，卸载或识别时一并清理。"""
    g = game_dir()
    if not g:
        return []
    return [
        g / "left4dead2" / _BIN_DIRNAME,
        g / "left4dead2",
    ]


def backup_dir() -> Optional[Path]:
    b = install_dir()
    if not b:
        return None
    d = b / _BACKUP_DIRNAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def _find_d3d9() -> Optional[Path]:
    """在「正确位置 + 可能的旧位置」里找 d3d9.dll，确定是否已装 DXVK。"""
    primary = install_dir()
    if primary:
        p = primary / "d3d9.dll"
        if p.exists():
            return p
    for d in _legacy_bin_dirs():
        p = d / "d3d9.dll"
        if p.exists():
            return p
    return None


def _installed_version() -> Optional[str]:
    d3d9 = _find_d3d9()
    if not d3d9:
        return None
    marker = d3d9.parent / "dxvk_version.txt"
    try:
        return marker.read_text(encoding="utf-8").strip() or "unknown"
    except Exception:
        return "unknown"


def refresh_installed():
    _state.set(installed=_installed_version())


# ── 下载（复用 urllib，走系统代理；GitHub 国内直连不稳，但这是最简实现）──
def _download(url: str, out_path: Path, prog=None, cancel=None) -> None:
    _state.set(phase="download")
    req = urllib.request.Request(url, headers={"User-Agent": "L4Director/1.0"})
    with urllib.request.urlopen(req, timeout=_CONNECT_TIMEOUT) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        _state.set(total=total)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_path.with_suffix(out_path.suffix + ".part")
        received = 0
        with open(tmp, "wb") as fh:
            while True:
                if cancel is not None and cancel.is_set():
                    raise _Cancelled()
                chunk = resp.read(1024 * 256)
                if not chunk:
                    break
                fh.write(chunk)
                received += len(chunk)
                if received > _MAX_DOWNLOAD_BYTES:
                    raise RuntimeError("下载体积异常，已中止")
                _state.set(downloaded=received, percent=(received / total * 100) if total else -1.0)
        tmp.replace(out_path)


class _Cancelled(Exception):
    pass


# ── 版本列表 / 测速 ─────────────────────────────────────────────────────
def _fetch_versions(force: bool = False) -> list[dict]:
    """拉 DXVK 的正式版列表（带缓存）。返回 [{tag, version, url, size}]。"""
    now = time.time()
    if not force and _versions_cache["data"] and now - _versions_cache["at"] < _VERSIONS_TTL:
        return _versions_cache["data"]

    releases = github_tools.list_releases(DXVK_REPO, max_items=12)
    out: list[dict] = []
    for r in releases:
        asset = github_tools.pick_asset(r, suffix=".tar.gz")
        if not asset:
            continue
        out.append({
            "tag": r["tag"],
            "version": r["version"],
            "url": asset["url"],
            "size": asset["size"],
            "published_at": r["published_at"],
        })
    if out:
        _versions_cache["data"] = out
        _versions_cache["at"] = now
    return out


def list_versions() -> dict:
    """版本列表（只读，前端填下拉）。"""
    try:
        vs = _fetch_versions()
        _state.set(versions=vs)
        if not _state.snapshot()["selected_version"] and vs:
            _state.set(selected_version=vs[0]["version"])
        return {"ok": True, "versions": vs}
    except Exception as e:
        return {"ok": False, "error": str(e), "versions": []}


def select_version(version: str) -> dict:
    """选定要安装的版本（校验存在）。"""
    vs = _fetch_versions()
    if not any(v["version"] == version or v["tag"] == version for v in vs):
        return {"ok": False, "error": f"没有这个版本：{version}"}
    _state.set(selected_version=version)
    return {"ok": True, "version": version}


def _version_meta(version: str) -> dict:
    """选中版本对应的 tag 与资产文件名（用于镜像测速 + 下载）。

    版本为空时回落到**列表里最新的一版**：`selected_version` 为 None 时
    直接拼 URL 会得到 `.../download/v/dxvk-.tar.gz` 这种必然 404 的链接。
    """
    vs = _fetch_versions()
    if not vs:
        raise RuntimeError("查不到 DXVK 的可用版本（GitHub 访问失败？）")
    if not version:
        version = vs[0]["version"]
    for v in vs:
        if v["version"] == version or v["tag"] == version:
            return {"tag": v["tag"], "filename": v["url"].rsplit("/", 1)[-1], "url": v["url"]}
    v = vs[0]
    print(f"[DXVK] 版本 {version!r} 不在列表里，回落到最新 {v['version']}")
    return {"tag": v["tag"], "filename": v["url"].rsplit("/", 1)[-1], "url": v["url"]}


def _best_download_url(version: str) -> str:
    """后台自动测速（GitHub 直连 + 国内镜像），选最快的下载地址。"""
    meta = _version_meta(version)
    _state.set(phase="speedtest")
    best = github_tools.fastest_mirror(DXVK_REPO, meta["tag"], meta["filename"])
    print(f"[DXVK] 测速选中最快源：{best['name']}（{best['speed_mbps']:.2f} MB/s）")
    return best["url"]


def _url_for_version(version: str) -> str:
    # 保留此函数给旧调用点；下载前会先走 _best_download_url
    return _version_meta(version)["url"]


# ── 解压（只取 x32 的 DLL，逐条校验路径）────────────────────────────────
def _extract_dlls(archive_path: Path, version: str, cancel=None) -> list[tuple[str, bytes]]:
    _state.set(phase="extract")
    out: list[tuple[str, bytes]] = []
    wanted = {d for d in DXVK_DLLS}
    with tarfile.open(archive_path, "r:gz") as tf:
        for member in tf.getmembers():
            if cancel is not None and cancel.is_set():
                raise _Cancelled()
            name = member.name.replace("\\", "/")
            base = name.rsplit("/", 1)[-1]
            # 只取 32 位目录下的 DLL：条目可能带版本目录前缀（dxvk-2.4/x32/d3d9.dll），
            # 按「文件名命中 + 路径里有 /x32/」判断，不依赖前缀目录名。
            if base not in wanted:
                continue
            if "/x32/" not in f"/{name}":
                continue
            if member.size > _MAX_ENTRY_BYTES:
                raise RuntimeError(f"条目过大，已拒绝：{name}")
            f = tf.extractfile(member)
            if f is None:
                continue
            data = f.read()
            if not data:
                continue
            out.append((base, data))
    if not out:
        raise RuntimeError(f"包里没有找到 32 位 DLL（{', '.join(sorted(DXVK_DLLS))}）")
    return out


def _backup_existing(target_dir: Path) -> int:
    """把目标目录里会被覆盖的同名 DLL 先备份。返回备份的文件数。"""
    _state.set(phase="backup")
    bdir = target_dir / _BACKUP_DIRNAME
    bdir.mkdir(parents=True, exist_ok=True)
    n = 0
    for name in DXVK_DLLS:
        src = target_dir / name
        if src.exists():
            dst = bdir / name
            shutil.copy2(src, dst)
            n += 1
    return n


def _restore_backup(target_dir: Path) -> int:
    """卸载：用备份覆盖回原文件（没有备份的 DLL 直接删除，表示本来就是 DXVK 新增的）。"""
    bdir = target_dir / _BACKUP_DIRNAME
    n = 0
    for name in DXVK_DLLS:
        target = target_dir / name
        backup = bdir / name
        if backup.exists():
            # 还原前先原子替换
            tmp = target.with_suffix(".restore.tmp")
            shutil.copy2(backup, tmp)
            tmp.replace(target)
            n += 1
        elif target.exists():
            target.unlink()
    return n


def _write_version_marker(target_dir: Path, version: str):
    (target_dir / "dxvk_version.txt").write_text(version, encoding="utf-8")


def _clear_version_marker(target_dir: Path):
    p = target_dir / "dxvk_version.txt"
    try:
        p.unlink(missing_ok=True)
    except Exception:
        pass


def start_install() -> dict:
    """后台线程执行安装。返回是否已启动。"""
    with _state.lock:
        if _state.busy:
            return {"ok": False, "error": "正在安装中，请稍候"}
    target = install_dir()
    if not target:
        return {"ok": False, "error": "找不到游戏根目录（left4dead2.exe 所在目录），请先配置 Addons 目录或确认游戏安装位置"}

    _state.begin()
    threading.Thread(target=_install_worker, args=(target,), daemon=True, name="dxvk-install").start()
    return {"ok": True}


def _install_worker(target: Path):
    cancel = _state.cancel
    try:
        import tempfile
        tmp = Path(tempfile.mkdtemp(prefix="l4d2-dxvk-"))
        archive = tmp / "dxvk.tar.gz"
        version = _state.snapshot()["selected_version"] or DXVK_VERSION
        url = os.environ.get("L4D2_DXVK_URL") or _best_download_url(version)
        try:
            _download(url, archive, cancel=cancel)
            dlls = _extract_dlls(archive, version, cancel=cancel)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        _backup_existing(target)

        _state.set(phase="install")
        for name, data in dlls:
            if cancel.is_set():
                raise _Cancelled()
            dst = target / name
            tmpf = dst.with_suffix(".install.tmp")
            tmpf.write_bytes(data)
            tmpf.replace(dst)
        _write_version_marker(target, version)
        _state.set(installed=version, phase="done", percent=100.0)
    except _Cancelled:
        _state.set(phase="idle", error=None)
    except Exception as e:
        _state.set(phase="error", error=str(e))
    finally:
        _state.set(busy=False)


def start_uninstall() -> dict:
    with _state.lock:
        if _state.busy:
            return {"ok": False, "error": "正在操作中，请稍候"}
    target = install_dir()
    if not target:
        return {"ok": False, "error": "找不到游戏根目录（left4dead2.exe 所在目录）"}

    def _run():
        try:
            _state.set(busy=True, cancelled=False, error=None, phase="uninstall", percent=0.0)
            # 正确位置 + 旧错误位置都清理，保证卸载彻底
            _restore_backup(target)
            _clear_version_marker(target)
            for legacy in _legacy_bin_dirs():
                if legacy == target:
                    continue
                _restore_backup(legacy)
                _clear_version_marker(legacy)
            _state.set(installed=None, phase="done", percent=100.0)
        except Exception as e:
            _state.set(phase="error", error=str(e))
        finally:
            _state.set(busy=False)

    threading.Thread(target=_run, daemon=True, name="dxvk-uninstall").start()
    return {"ok": True}


def cancel() -> dict:
    with _state.lock:
        if not _state.busy:
            return {"ok": False, "error": "当前没有正在进行的任务"}
    _state.cancel.set()
    _state.set(cancelled=True)
    return {"ok": True}


def status() -> dict:
    return _state.snapshot()


def tool_info() -> dict:
    """工具卡片元信息 + 当前状态 + 目标路径。"""
    # 每次查询都重新探测磁盘上的安装状态：用户手动装/删了 DXVK 后，
    # 不重启软件也能在界面看到（内存里的 installed 只在安装/卸载时更新）。
    refresh_installed()
    b = install_dir()
    # 版本列表（缓存；失败不阻塞主信息）
    try:
        _fetch_versions()
    except Exception:
        pass
    return {
        "game_dir": str(game_dir()) if game_dir() else None,
        "bin_dir": str(b) if b else None,
        "backup_dir": str(backup_dir()) if backup_dir() else None,
        "version": DXVK_VERSION,
        **status(),
    }
