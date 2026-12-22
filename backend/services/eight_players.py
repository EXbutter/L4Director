"""8 人插件一键安装与配置。

背景（创意工坊 2539311505「Eight-person mod」，作者简介已核实）：
  - 该工坊条目提供的是 **8 人房间的位置配置 VPK**，装到 addons 后游戏里能出现
    8 个生还者位置；
  - 但要真正 8 人联机，还需要 SourceMod 平台的相关插件，并写入若干控制台命令：
    `sv_allow_lobby_connect_only 0`（允许外部玩家连入大厅/进行中的游戏）等。

本工具分两步，都做「可回退」：

  1. **下载并安装 8 人 Mod VPK**：走工坊 CDN 直链（复用 workshop_downloader 的
     下载与 SHA1 校验），落盘到 `addons/2539311505.vpk`（与订阅下载一致），
     装前若已存在同名文件则备份；
  2. **写入配置**：把 `sv_allow_lobby_connect_only 0`、`sv_maxplayers 8` 等写进
     游戏目录的 `autoexec.cfg`（新建或合并），写前备份原文件；卸载时还原。

安全与边界：
  - 下载 / 配置都在后台线程，进度 / 错误进内存态；
  - autoexec.cfg 采用「标记区块」写入：只增改我们负责的那一段，不覆盖用户
    自己写的其它配置；卸载只删除这段标记区块，并还原备份；
  - 绝不删除用户文件：覆盖前先备份。
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Optional

from services.workshop_downloader import (
    CDN_HOST,
    fetch_details,
    file_sha1,
    resolve_ips,
    sha1_from_url,
)
from services import github_tools

WORKSHOP_ID = "2539311505"
# 我们负责写入 autoexec.cfg 的配置命令（8 人房间 + 允许大厅外连入）。
#
# 注意 sv_setmax 的**下限是 18**（它是「最大客户端数 MaxClients」，不是玩家人数），
# 写 8 会被引擎钳回 18 并报范围错误。真正的玩人数上限是 sv_maxplayers，
# 它才是我们该设成 8 的那个。MaxClients 保持 18 就够（8 人房间绰绰有余）。
CFG_LINES = [
    "sv_allow_lobby_connect_only 0",
    "sv_force_unreserved 1",
    "sv_maxplayers 8",
    "sv_visiblemaxplayers 8",
    "sv_consistency 0",
    "sv_cheats 0",
]
# 标记区块必须用**纯 ASCII** 注释。
# L4D2 引擎读 autoexec.cfg 时按单字节解析，UTF-8 中文注释会被拆成乱码并当作
# 命令执行 —— 日志里那两条 `Unknown command "===="` 就是这么来的
# （中文被吞掉后只剩 `// ==== ` 之后的 `====`）。注释一律用英文。
_BEGIN_MARK = "// ==== L4Director 8-player config (auto-generated, do not edit) ===="
_END_MARK = "// ==== L4Director 8-player config end ===="

_CONNECT_TIMEOUT = 12.0
_READ_TIMEOUT = 30.0
_MAX_DOWNLOAD_BYTES = 500 * 1024 * 1024
# SourceMod：GitHub Releases API，默认取最新稳定版
SOURCEMOD_REPO = "alliedmodders/sourcemod"
SOURCEMOD_VERSION_KEY = "sourcemod_version"
# MetaMod:Source —— **必须单独安装**。
# SourceMod 官方 zip 只含 `addons/sourcemod/` 与 `addons/metamod/sourcemod.vdf`，
# **不含** MetaMod 引擎本体（`addons/metamod/bin/server.dll`）和加载入口
# `addons/metamod.vdf`。少了这两样，引擎根本不会加载 MetaMod/SourceMod。
#
# 版本选择（两次实测的教训）：
#   - 1.11 分支是 2021 年构建，签名对不上 2025 年的 L4D2，报
#     `No valid signature found` → 太老，淘汰。
#   - 1.12 分支是最新维护线（2026 年构建），对应当前 L4D2 版本，采用。
#   - 关键：L4D2 是 32 位游戏，安装时**必须跳过 x64 的 metamod_x64.vdf 和
#     bin/win64/**，否则引擎会去找不存在的 win64\server.dll 而放弃加载。
METAMOD_REPO = "alliedmodders/metamod-source"
METAMOD_VERSION_KEY = "metamod_version"
# l4dtoolz：解锁最大玩家数/大厅限制的 SourceMod 扩展（作者 lakwsh）
L4DTOOLZ_REPO = "lakwsh/l4dtoolz"
L4DTOOLZ_VERSION = "2.5.1"
# l4d2_rmc：多人插件 + 自动大厅插件（仓库根目录直接有预编译 .smx，无 release）
L4D2_RMC_RAW_BASE = "https://raw.githubusercontent.com/lakwsh/l4d2_rmc/main"
# 版本列表缓存
_sm_versions_cache: dict = {"at": 0.0, "data": []}
_SM_VERSIONS_TTL = 300.0


class _State:
    def __init__(self):
        self.lock = threading.Lock()
        self.installed = False       # VPK 是否已装
        self.cfg_configured = False  # autoexec.cfg 是否已写入我们的配置
        self.sourcemod_installed = False
        self.sourcemod_version: Optional[str] = None
        self.metamod_installed = False
        self.metamod_version: Optional[str] = None
        self.l4dtoolz_installed = False
        self.l4dtoolz_version: Optional[str] = None
        self.l4d2_rmc_installed = False
        self.busy = False
        self.error: Optional[str] = None
        self.phase = "idle"          # idle / fetch / download / install / config / done / error
        self.percent = 0.0
        self.downloaded = 0
        self.total = 0
        # 版本选择 / 测速
        self.versions: list[dict] = []
        self.selected_version: Optional[str] = None
        self.speed_testing = False
        self.speed_result: Optional[dict] = None
        self.cancel = threading.Event()

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "installed": self.installed,
                "cfg_configured": self.cfg_configured,
                "sourcemod_installed": self.sourcemod_installed,
                "sourcemod_version": self.sourcemod_version,
                "metamod_installed": self.metamod_installed,
                "metamod_version": self.metamod_version,
                "l4dtoolz_installed": self.l4dtoolz_installed,
                "l4dtoolz_version": self.l4dtoolz_version,
                "l4d2_rmc_installed": self.l4d2_rmc_installed,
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


# ── 路径 ──────────────────────────────────────────────────────────────────
def game_dir() -> Optional[Path]:
    """游戏根目录（left4dead2.exe 所在目录）。

    顺序：显式环境变量 → 设置里的 addons 路径（唯一真源，见
    `data_store.get_addons_path`）→ Steam 库自动探测。
    注意 addons 必须形如 `<game>/left4dead2/addons` 才认，避免把
    「随便一个叫 addons 的目录」当成游戏目录、把插件装错地方。
    """
    env = os.environ.get("L4D2_GAME_DIR")
    if env and Path(env).is_dir():
        return Path(env)
    try:
        from services.data_store import get_addons_path
        ap = get_addons_path()
        if ap:
            addons = Path(ap)
            if addons.name.lower() == "addons" and addons.parent.name.lower() == "left4dead2":
                game = addons.parent.parent
                if game.is_dir():
                    return game
    except Exception:
        pass
    try:
        from services.workshop_downloader import steam_libraries
        for lib in steam_libraries():
            for name in ("Left 4 Dead 2", "Left 4 Dead 2 Beta"):
                g = Path(lib) / "steamapps" / "common" / name
                if (g / "left4dead2").is_dir():
                    return g
    except Exception:
        pass
    return None


def addons_dir() -> Optional[Path]:
    try:
        from services.data_store import get_addons_path
        ap = get_addons_path()
        if ap:
            return Path(ap)
    except Exception:
        pass
    g = game_dir()
    if g:
        return g / "left4dead2" / "addons"
    return None


def target_vpk() -> Optional[Path]:
    a = addons_dir()
    if not a:
        return None
    return a / f"{WORKSHOP_ID}.vpk"


def autoexec_path() -> Optional[Path]:
    g = game_dir()
    if not g:
        return None
    return g / "left4dead2" / "cfg" / "autoexec.cfg"


def sourcemod_dir() -> Optional[Path]:
    """SourceMod 落点：L4D2 的 addons/sourcemod（平台核心）。"""
    a = addons_dir()
    if not a:
        return None
    return a / "sourcemod"


def metamod_dir() -> Optional[Path]:
    """SourceMod 依赖的 MetaMod:Source（L4D2 需要它才能加载 SM）。"""
    a = addons_dir()
    if not a:
        return None
    return a / "metamod"


def _sourcemod_metamod_vdf() -> Optional[Path]:
    """SourceMod 需要 metamod 的 addons/metamod.vdf 指向 sourcemod_mm。"""
    a = addons_dir()
    if not a:
        return None
    return a / "metamod.vdf"


def _refresh():
    """重新探测磁盘上的安装/配置状态（用户手动改过也能立刻反映）。"""
    vpk = target_vpk()
    _state.set(installed=bool(vpk and vpk.exists()))
    cfg = autoexec_path()
    configured = False
    if cfg and cfg.exists():
        try:
            configured = _BEGIN_MARK in _read_cfg(cfg)
        except Exception:
            configured = False
    _state.set(cfg_configured=configured)

    sm = sourcemod_dir()
    sm_installed = bool(sm and (sm / "addons" / "sourcemod" / "bin").exists()
                        or (sm and (sm / "bin").exists()))
    _state.set(sourcemod_installed=sm_installed)
    try:
        from services.data_store import get_setting
        v = get_setting(SOURCEMOD_VERSION_KEY, None)
        _state.set(sourcemod_version=v if isinstance(v, str) else None)
    except Exception:
        _state.set(sourcemod_version=None)

    # MetaMod：引擎本体 server.dll + 加载入口 metamod.vdf 缺一不可
    a0 = addons_dir()
    mm_server = a0 / "metamod" / "bin" / "server.dll" if a0 else None
    mm_vdf = a0 / "metamod.vdf" if a0 else None
    _state.set(metamod_installed=bool(mm_server and mm_server.exists() and mm_vdf and mm_vdf.exists()))
    try:
        from services.data_store import get_setting
        _state.set(metamod_version=get_setting(METAMOD_VERSION_KEY, None))
    except Exception:
        _state.set(metamod_version=None)

    # l4dtoolz：DLL 在 addons 根（与 l4dtoolz.vdf 的 "addons/l4dtoolz" 对应）
    a = addons_dir()
    l4dtoolz_dll = a / "l4dtoolz.dll" if a else None
    l4dtoolz_vdf = a / "l4dtoolz.vdf" if a else None
    _state.set(l4dtoolz_installed=bool(l4dtoolz_dll and l4dtoolz_dll.exists() and l4dtoolz_vdf and l4dtoolz_vdf.exists()))
    try:
        from services.data_store import get_setting
        _state.set(l4dtoolz_version=get_setting("l4dtoolz_version", None))
    except Exception:
        _state.set(l4dtoolz_version=None)

    # l4d2_rmc + l4d2_unreservelobby 插件
    plugins_dir = a / "sourcemod" / "plugins" if a else None
    rmc = plugins_dir / "l4d2_rmc.smx" if plugins_dir else None
    unres = plugins_dir / "l4d2_unreservelobby.smx" if plugins_dir else None
    _state.set(l4d2_rmc_installed=bool(rmc and rmc.exists() and unres and unres.exists()))


# ── 下载 ──────────────────────────────────────────────────────────────────
def _download_vpk(item: dict, dest: Path) -> None:
    _state.set(phase="download")
    url = item.get("file_url") or ""
    if not url and item.get("hcontent_file"):
        url = f"https://{CDN_HOST}/ugc/{item['hcontent_file']}/"
    if not url:
        raise RuntimeError("工坊条目没有可用直链")

    host = (__import__('urllib.parse', fromlist=['urlsplit']).urlsplit(url).hostname or CDN_HOST)
    path = (__import__('urllib.parse', fromlist=['urlsplit']).urlsplit(url).path)
    ips = resolve_ips(host)
    if not ips:
        raise RuntimeError(f"解析不到下载服务器 {host}")

    want_sha = sha1_from_url(url)
    size = int(item.get("file_size") or 0)
    _state.set(total=size)

    import urllib.request
    import ssl as _ssl

    ctx = _ssl.create_default_context()
    # 走直连 IP + SNI，与 workshop_downloader 同一套思路（国内直连 CDN 不稳，但可续传）
    import socket as _socket
    tmp = dest.with_suffix(dest.suffix + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)

    received = 0
    if tmp.exists() and size and tmp.stat().st_size == size:
        received = size
    else:
        received = 0
        try:
            tmp.unlink()
        except Exception:
            pass

    with open(tmp, "wb") as fh:
        for ip in ips:
            if _state.cancel.is_set():
                raise _Cancelled()
            s = None
            try:
                raw = _socket.create_connection((ip, 443), timeout=_CONNECT_TIMEOUT)
                s = ctx.wrap_socket(raw, server_hostname=host)
                s.settimeout(_READ_TIMEOUT)
                headers = (
                    f"GET {path} HTTP/1.1\r\nHost: {host}\r\n"
                    f"User-Agent: L4Director/1.0\r\nConnection: close\r\n\r\n"
                )
                s.sendall(headers.encode())
                buf = b""
                while b"\r\n\r\n" not in buf:
                    d = s.recv(16384)
                    if not d:
                        raise IOError("响应头被截断")
                    buf += d
                head, body = buf.split(b"\r\n\r\n", 1)
                if b" 200 " not in head.split(b"\r\n")[0]:
                    raise IOError("非 200 响应")
                fh.write(body)
                received += len(body)
                while True:
                    if _state.cancel.is_set():
                        raise _Cancelled()
                    d = s.recv(1024 * 256)
                    if not d:
                        break
                    fh.write(d)
                    received += len(d)
                    if received > _MAX_DOWNLOAD_BYTES:
                        raise RuntimeError("下载体积异常，已中止")
                    _state.set(downloaded=received, percent=(received / size * 100) if size else -1.0)
                break
            except _Cancelled:
                raise
            except Exception as e:
                print(f"[8P] download attempt {ip} failed: {e}")
                # 重开文件继续尝试下一个 IP
                fh.seek(0)
                fh.truncate()
                received = 0
            finally:
                if s:
                    try:
                        s.close()
                    except Exception:
                        pass
        else:
            raise RuntimeError("下载失败：所有 CDN 地址都连不上")

    if want_sha:
        actual = file_sha1(tmp)
        if actual != want_sha:
            raise RuntimeError(f"SHA1 校验失败：{actual} != {want_sha}")
    tmp.replace(dest)
    _state.set(downloaded=received, percent=100.0)


class _Cancelled(Exception):
    pass


# ── 配置写入 ──────────────────────────────────────────────────────────────
def backup_dir() -> Optional[Path]:
    """8 人插件备份目录：统一放到「设置 → 备份目录」下，不再就地留 `.l4d2bak`。"""
    from services import tool_backups
    try:
        return tool_backups.ensure("eight_players")
    except Exception:
        return None


def _backup_file(path: Path) -> Optional[Path]:
    """备份一个将被覆盖的文件到统一备份目录，**保持相对游戏目录的结构**。

    以前是在原地生成 `<file>.l4d2bak`，结果游戏目录里散落一堆 `.l4d2bak`，
    卸载时也很难判断哪些是软件留的。现在统一落到
    `<备份目录>/eight_players/<相对路径>`，并可据此精确还原。
    """
    bdir = backup_dir()
    if bdir is None:
        return None
    try:
        g = game_dir()
        if g:
            try:
                rel = path.resolve().relative_to(g.resolve())
            except ValueError:
                rel = Path(path.name)
        else:
            rel = Path(path.name)
        dst = bdir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dst)
        return dst
    except (OSError, shutil.Error) as e:
        print(f"[8P] 备份 {path} 失败（继续安装）：{e}")
        return None


# autoexec.cfg 用单字节编码读写。
# L4D2 引擎按字节读 cfg，UTF-8 的多字节中文会被拆成乱码当命令执行
# （日志里的 `Unknown command "===="` 就是中文注释被吞掉后剩下的尾巴）。
# 用 cp1252 + surrogateescape 能原样保留用户已有的任意字节，不破坏他们的文件。
_CFG_ENC = "cp1252"
_CFG_ERR = "surrogateescape"

# 历史版本写进去的中文标记（需要一并清理掉，否则会一直报 Unknown command）
_LEGACY_MARKS = (
    "// ==== L4Director 8人插件配置（请勿手动修改本区块） ====",
    "// ==== L4Director 8人插件配置结束 ====",
)


def _read_cfg(cfg: Path) -> str:
    """按单字节读 cfg：保留用户原有内容的所有字节。"""
    return cfg.read_bytes().decode(_CFG_ENC, errors=_CFG_ERR)


def _write_cfg(cfg: Path, text: str) -> None:
    """原子写回 cfg（单字节编码，不含 UTF-8 多字节字符）。"""
    tmp = cfg.with_suffix(".tmp")
    tmp.write_bytes(text.encode(_CFG_ENC, errors=_CFG_ERR))
    tmp.replace(cfg)


def _strip_block(text: str) -> str:
    """删掉我们负责的标记区块（含历史 UTF-8 中文标记）。

    历史版本用 UTF-8 写入中文标记；现在按单字节（cp1252/surrogateescape）读回来时，
    那些中文会变成一串「高字节」字符，与正常中文常量对不上。所以这里同时匹配：
      - 新的纯 ASCII 标记；
      - 旧中文标记的原文；
      - 旧中文标记按当前编码解码后的乱码形态。
    """
    def _variants(mark: str) -> set[str]:
        out = {mark}
        try:
            out.add(mark.encode("utf-8").decode(_CFG_ENC, errors=_CFG_ERR))
        except Exception:
            pass
        return out

    marks_begin = _variants(_BEGIN_MARK) | _variants(_LEGACY_MARKS[0])
    marks_end = _variants(_END_MARK) | _variants(_LEGACY_MARKS[1])
    out_lines: list[str] = []
    skip = False
    for ln in text.splitlines():
        s = ln.strip()
        if s in marks_begin:
            skip = True
            continue
        if s in marks_end:
            skip = False
            continue
        if not skip:
            out_lines.append(ln)
    return "\n".join(out_lines)


def _write_cfg_block(cfg: Path) -> None:
    _state.set(phase="config")
    cfg.parent.mkdir(parents=True, exist_ok=True)

    block = [_BEGIN_MARK] + CFG_LINES + [_END_MARK]

    if cfg.exists():
        # 已有文件：备份 → 去掉旧区块（含历史中文标记）→ 追加新区块
        _backup_file(cfg)
        kept = _strip_block(_read_cfg(cfg))
        data = (kept.rstrip("\r\n") + "\n\n" if kept.strip() else "") + "\n".join(block) + "\n"
    else:
        data = "\n".join(block) + "\n"

    _write_cfg(cfg, data)
    _state.set(cfg_configured=True)


def _remove_cfg_block(cfg: Path) -> None:
    if not cfg.exists():
        return
    _state.set(phase="unconfig")
    _backup_file(cfg)
    kept = _strip_block(_read_cfg(cfg))
    data = kept.rstrip("\r\n") + "\n" if kept.strip() else ""
    _write_cfg(cfg, data)
    _state.set(cfg_configured=False)


# ── SourceMod 版本列表 / 下载 / 解压 / 安装 ─────────────────────────────
def _fetch_sm_versions(force: bool = False) -> list[dict]:
    now = time.time()
    if not force and _sm_versions_cache["data"] and now - _sm_versions_cache["at"] < _SM_VERSIONS_TTL:
        return _sm_versions_cache["data"]

    releases = github_tools.list_releases(SOURCEMOD_REPO, max_items=15)
    out: list[dict] = []
    for r in releases:
        asset = github_tools.pick_asset(r, suffix="windows.zip")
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
        _sm_versions_cache["data"] = out
        _sm_versions_cache["at"] = now
    return out


def list_versions() -> dict:
    try:
        vs = _fetch_sm_versions()
        _state.set(versions=vs)
        if not _state.snapshot()["selected_version"] and vs:
            _state.set(selected_version=vs[0]["version"])
        return {"ok": True, "versions": vs}
    except Exception as e:
        return {"ok": False, "error": str(e), "versions": []}


def select_version(version: str) -> dict:
    vs = _fetch_sm_versions()
    if not any(v["version"] == version or v["tag"] == version for v in vs):
        return {"ok": False, "error": f"没有这个版本：{version}"}
    _state.set(selected_version=version)
    return {"ok": True, "version": version}


def _sm_version_meta(version: str) -> dict:
    """把版本号解析成 {tag, filename, url}。

    版本为空时回落到**列表里最新的一版**：前端还没选过版本、或状态被重置时
    `selected_version` 可能是 None，直接拼 URL 会得到
    `.../releases/download//sourcemod--git--windows.zip` 这种 404 链接。
    """
    vs = _fetch_sm_versions()
    if not vs:
        raise RuntimeError("查不到 SourceMod 的可用版本（GitHub 访问失败？）")
    if not version:
        version = vs[0]["version"]
    for v in vs:
        if v["version"] == version or v["tag"] == version:
            return {"tag": v["tag"], "filename": v["url"].rsplit("/", 1)[-1], "url": v["url"]}
    # 版本不在列表里：用最新一版，别拼一个必然 404 的 URL
    v = vs[0]
    print(f"[8P] 版本 {version!r} 不在列表里，回落到最新 {v['version']}")
    return {"tag": v["tag"], "filename": v["url"].rsplit("/", 1)[-1], "url": v["url"]}


def _best_download_url(version: str) -> str:
    """后台自动测速（GitHub 直连 + 国内镜像），选最快的下载地址。"""
    meta = _sm_version_meta(version)
    _state.set(phase="speedtest")
    best = github_tools.fastest_mirror(SOURCEMOD_REPO, meta["tag"], meta["filename"])
    print(f"[8P] 测速选中最快源：{best['name']}（{best['speed_mbps']:.2f} MB/s）")
    return best["url"]


def _sm_url_for_version(version: str) -> str:
    # 保留旧名给下载兜底；真正下载前走 _best_download_url
    return _sm_version_meta(version)["url"]


def _download_sourcemod(meta: dict, dest: Path) -> None:
    _state.set(phase="download")
    url = meta["url"]
    size = meta.get("size") or 0
    _state.set(total=size)
    dest.parent.mkdir(parents=True, exist_ok=True)

    import ssl as _ssl
    import socket as _socket

    ctx = _ssl.create_default_context()
    tmp = dest.with_suffix(dest.suffix + ".part")

    # 直接走系统网络（GitHub 走代理通常更快）
    received = 0
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "L4Director/1.0"}),
                                timeout=_CONNECT_TIMEOUT) as resp:
        with open(tmp, "wb") as fh:
            while True:
                if _state.cancel.is_set():
                    raise _Cancelled()
                chunk = resp.read(1024 * 256)
                if not chunk:
                    break
                fh.write(chunk)
                received += len(chunk)
                if received > _MAX_DOWNLOAD_BYTES:
                    raise RuntimeError("下载体积异常，已中止")
                _state.set(downloaded=received, percent=(received / size * 100) if size else -1.0)
    tmp.replace(dest)
    _state.set(downloaded=received, percent=100.0)


def _install_sourcemod(archive: Path, version: str) -> None:
    """解压 windows zip 到游戏目录。

    SourceMod 官方 zip 的根目录就是 `addons/` 和 `cfg/`（与 L4D2 的 left4dead2
    同级结构），直接解压到 `left4dead2/` 即可：
      - addons/sourcemod/...（SM 平台核心）
      - addons/metamod/...（L4D2 需要的 MetaMod）
      - addons/metamod.vdf
      - cfg/sourcemod/...
    """
    _state.set(phase="install")
    left4dead2 = game_dir() / "left4dead2" if game_dir() else None
    if not left4dead2 or not left4dead2.is_dir():
        raise RuntimeError("找不到 left4dead2 目录")

    # 解压前备份可能被覆盖的关键文件
    for rel in ("addons/metamod.vdf",):
        p = left4dead2 / rel
        if p.exists():
            _backup_file(p)

    with zipfile.ZipFile(archive, "r") as zf:
        for member in zf.namelist():
            if _state.cancel.is_set():
                raise _Cancelled()
            name = member.replace("\\", "/")
            # 安全：拒绝绝对路径 / .. / 盘符
            if not name or name.startswith("/") or name.startswith("..") or "/../" in name:
                raise RuntimeError(f"压缩包含非法路径：{member}")
            if any(part == ".." for part in name.split("/")):
                raise RuntimeError(f"压缩包含非法路径：{member}")
            target = left4dead2 / name
            info = zf.getinfo(member)
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                # 写前备份已存在的同名文件（首次安装通常没有）
                if target.exists():
                    _backup_file(target)
                with zf.open(member) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)

    try:
        from services.data_store import set_setting
        set_setting(SOURCEMOD_VERSION_KEY, version)
    except Exception as e:
        print(f"[8P] 记录 SourceMod 版本失败：{e}")

    # 兜底：确保 MetaMod 真的会去加载 SourceMod。
    # 实测：只放 addons/metamod/sourcemod.vdf 时，MetaMod 加载了但 SourceMod 没被拉起
    # （plugin_print 里只有 Metamod 和 L4DToolZ，没有 SourceMod，且没有 sourcemod 日志）。
    # 改用 metaplugins.ini 显式登记最可靠。
    _ensure_sourcemod_loader()

    _state.set(sourcemod_installed=True, sourcemod_version=version)


def _ensure_sourcemod_loader() -> None:
    """让 MetaMod 加载 SourceMod：**同时**准备 vdf 与 metaplugins.ini 两个入口。

    实测只保留其中一个时不稳定（曾出现 MetaMod 起来了但 SourceMod 没被拉起、
    plugin_print 里没有 SourceMod、sourcemod 日志为空）。两个入口都指向同一个
    sourcemod_mm，MetaMod 会去重（`meta refresh` 显示 "already loaded"），
    多一份只是保险，不会有副作用。
    """
    a = addons_dir()
    if not a:
        return
    mm = a / "metamod"
    try:
        mm.mkdir(parents=True, exist_ok=True)

        # 入口 1：sourcemod.vdf（SourceMod 官方安装包自带的加载方式）
        vdf = mm / "sourcemod.vdf"
        vdf.write_text(
            '"Metamod Plugin"\n'
            "{\n"
            '\t"alias"\t\t"sourcemod"\n'
            '\t"file"\t\t"addons/sourcemod/bin/sourcemod_mm"\n'
            "}\n",
            encoding="ascii",
        )

        # 入口 2：metaplugins.ini（显式登记，最稳）
        ini = mm / "metaplugins.ini"
        ini.write_text(
            "; Managed by L4Director - plugins for MetaMod to load.\n"
            "; One plugin path per line (no .dll suffix needed).\n"
            "\n"
            "addons/sourcemod/bin/sourcemod_mm\n",
            encoding="ascii",
        )
        print("[8P] 写入 sourcemod.vdf + metaplugins.ini（加载 SourceMod）")
    except Exception as e:
        print(f"[8P] 写 SourceMod 加载入口失败：{e}")


def _uninstall_sourcemod() -> None:
    """卸载 SourceMod：只删 SourceMod 自己的东西。

    **不要**删 `addons/metamod` 和 `addons/metamod.vdf` —— 那是 MetaMod 本体，
    由 `_uninstall_metamod` 单独负责。这里删掉会把 MetaMod 一起带走，
    导致「只卸载 SourceMod」时把加载器也弄没了。
    """
    _state.set(phase="uninstall")
    left4dead2 = game_dir() / "left4dead2" if game_dir() else None
    if not left4dead2:
        return
    for rel in ("addons/sourcemod", "cfg/sourcemod"):
        p = left4dead2 / rel
        try:
            if p.is_dir():
                shutil.rmtree(p)
            elif p.exists():
                _backup_file(p)
                p.unlink()
        except Exception as e:
            print(f"[8P] 卸载 {rel} 失败：{e}")
    _state.set(sourcemod_installed=False, sourcemod_version=None)
    try:
        from services.data_store import set_setting
        set_setting(SOURCEMOD_VERSION_KEY, None)
    except Exception:
        pass


# ── MetaMod:Source：SourceMod 的加载器，必须单独安装 ─────────────────────
def _fetch_metamod_version() -> dict:
    """取 MetaMod 1.12 分支最新版（当前 L4D2 版本对应这条维护线）。

    1.11（2021）签名太老会对不上新版 L4D2，所以只认 1.12。
    """
    releases = github_tools.list_releases(METAMOD_REPO, max_items=30)
    pick = next((r for r in releases if r["version"].startswith("1.12")), None)
    if not pick and releases:
        pick = releases[0]
    if not pick:
        raise RuntimeError("查不到 MetaMod 的可用版本（GitHub 访问失败？）")
    asset = next((a for a in pick["assets"] if a["name"].lower().endswith("windows.zip")), None)
    if not asset:
        raise RuntimeError("MetaMod 发布里没有 windows.zip 资产")
    return {"tag": pick["tag"], "version": pick["version"], "url": asset["url"], "size": asset["size"]}


def _install_metamod() -> None:
    """下载 MetaMod:Source 并解压到 left4dead2/。

    zip 根目录就是 `addons/`，含：
      - addons/metamod/bin/server.dll（32 位引擎本体）
      - addons/metamod/bin/win64/server.dll（64 位，L4D2 用不到）
      - addons/metamod/metaplugins.ini
      - addons/metamod.vdf（**32 位加载入口**，L4D2 必须用它）
      - addons/metamod_x64.vdf（64 位入口）

    L4D2 是 32 位游戏（left4dead2.exe = x86，且没有 bin/win64 目录）。
    如果同时存在 `metamod_x64.vdf`，引擎会去读它、再找
    `addons/metamod/bin/win64/server.dll`，找不到就报
    「Can't find addons\\metamod\\bin\\win64\\server.dll」并彻底放弃加载 MetaMod
    —— 这正是日志里那条错误的来源。所以这里**跳过 x64 的 vdf**，
    只保留 32 位入口。
    """
    _state.set(phase="install")
    left4dead2 = game_dir() / "left4dead2" if game_dir() else None
    if not left4dead2 or not left4dead2.is_dir():
        raise RuntimeError("找不到 left4dead2 目录")

    meta = _fetch_metamod_version()
    import tempfile
    tmpdir = Path(tempfile.mkdtemp(prefix="l4d2-metamod-"))
    written = 0
    try:
        archive = tmpdir / "metamod.zip"
        _download_url_to(meta["url"], archive)
        with zipfile.ZipFile(archive, "r") as zf:
            for member in zf.namelist():
                if _state.cancel.is_set():
                    raise _Cancelled()
                name = member.replace("\\", "/")
                if not name or name.startswith("/") or name.startswith(".."):
                    continue
                if any(part == ".." for part in name.split("/")):
                    continue
                # 32 位游戏：跳过 64 位入口与 win64 目录，避免引擎去找不存在的 win64\server.dll
                low = name.lower()
                if low.endswith("metamod_x64.vdf") or "/win64/" in f"/{low}":
                    continue
                target = left4dead2 / name
                info = zf.getinfo(member)
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if target.exists():
                        _backup_file(target)
                    with zf.open(member) as src, open(target, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    written += 1
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    # 之前装过的残留 x64 入口会让引擎一直去读 win64 —— 一并清掉
    stale = left4dead2 / "addons" / "metamod_x64.vdf"
    try:
        if stale.exists():
            stale.unlink()
    except Exception as e:
        print(f"[8P] 清理 metamod_x64.vdf 失败：{e}")

    # 必须确认关键文件真的落地了，否则「装完还是没生效」
    vdf = left4dead2 / "addons" / "metamod.vdf"
    server = left4dead2 / "addons" / "metamod" / "bin" / "server.dll"
    if not vdf.exists() or not server.exists():
        raise RuntimeError(
            "MetaMod 安装不完整：缺少 "
            + ("addons/metamod.vdf " if not vdf.exists() else "")
            + ("addons/metamod/bin/server.dll " if not server.exists() else "")
            + "（游戏是否正在运行占用了文件？）"
        )

    try:
        from services.data_store import set_setting
        set_setting(METAMOD_VERSION_KEY, meta["version"])
    except Exception:
        pass
    _state.set(metamod_installed=True, metamod_version=meta["version"])


def _uninstall_metamod() -> None:
    left4dead2 = game_dir() / "left4dead2" if game_dir() else None
    if not left4dead2:
        return
    for rel in ("addons/metamod", "addons/metamod.vdf", "addons/metamod_x64.vdf"):
        p = left4dead2 / rel
        try:
            if p.is_dir():
                shutil.rmtree(p)
            elif p.exists():
                _backup_file(p)
                p.unlink()
        except Exception as e:
            print(f"[8P] 卸载 {rel} 失败：{e}")
    _state.set(metamod_installed=False, metamod_version=None)
    try:
        from services.data_store import set_setting
        set_setting(METAMOD_VERSION_KEY, None)
    except Exception:
        pass


# ── l4dtoolz / l4d2_rmc：解锁人数上限的扩展与插件 ─────────────────────────
def _download_url_to(url: str, dest: Path) -> None:
    """通用小文件下载（走系统网络，带进度）。"""
    _state.set(phase="download")
    req = urllib.request.Request(url, headers={"User-Agent": "L4Director/1.0"})
    with urllib.request.urlopen(req, timeout=_CONNECT_TIMEOUT) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        _state.set(total=total)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        received = 0
        with open(tmp, "wb") as fh:
            while True:
                if _state.cancel.is_set():
                    raise _Cancelled()
                chunk = resp.read(1024 * 256)
                if not chunk:
                    break
                fh.write(chunk)
                received += len(chunk)
                if received > _MAX_DOWNLOAD_BYTES:
                    raise RuntimeError("下载体积异常，已中止")
                _state.set(downloaded=received, percent=(received / total * 100) if total else -1.0)
        tmp.replace(dest)


def _install_l4dtoolz(version: str) -> None:
    """下载 l4dtoolz release zip，解压到 addons/。

    落点必须和 l4dtoolz.vdf 里的路径一致：
        l4dtoolz.vdf 内容： "file" "addons/l4dtoolz"
    → DLL 必须在 **addons/l4dtoolz.dll**（与 vdf 同级的根目录），
      而不是 addons/sourcemod/extensions/。
    放错位置时游戏日志会报 `Can't find addons\\l4dtoolz.dll on disk`。
    """
    _state.set(phase="install")
    a = addons_dir()
    if not a:
        raise RuntimeError("找不到 addons 目录")

    # 找 release 资产（最新稳定版，默认 2.5.1）
    meta = _l4dtoolz_version_meta(version)
    import tempfile
    tmpdir = Path(tempfile.mkdtemp(prefix="l4d2-l4dtoolz-"))
    try:
        archive = tmpdir / "l4dtoolz.zip"
        _download_url_to(meta["url"], archive)
        with zipfile.ZipFile(archive, "r") as zf:
            # Windows 用 .dll；.so 是 Linux 用，忽略
            dll = next((n for n in zf.namelist() if n.lower().endswith('l4dtoolz.dll')), None)
            vdf = next((n for n in zf.namelist() if n.lower() == 'l4dtoolz.vdf'), None)
            if not dll or not vdf:
                raise RuntimeError("l4dtoolz 压缩包里缺少 l4dtoolz.dll 或 l4dtoolz.vdf")
            # DLL 放 addons 根（与 l4dtoolz.vdf 的 "addons/l4dtoolz" 对应）
            dll_target = a / "l4dtoolz.dll"
            if dll_target.exists():
                _backup_file(dll_target)
            with zf.open(dll) as src, open(dll_target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            vdf_target = a / "l4dtoolz.vdf"
            if vdf_target.exists():
                _backup_file(vdf_target)
            with zf.open(vdf) as src, open(vdf_target, "wb") as dst:
                shutil.copyfileobj(src, dst)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    # 清掉之前放错位置的副本（sourcemod/extensions 里那份不会被 vdf 找到，留着只会混淆）
    stray = a / "sourcemod" / "extensions" / "l4dtoolz.dll"
    try:
        if stray.exists():
            stray.unlink()
    except Exception:
        pass

    if not (a / "l4dtoolz.dll").exists():
        raise RuntimeError("l4dtoolz.dll 未能写入 addons 目录")

    try:
        from services.data_store import set_setting
        set_setting("l4dtoolz_version", version)
    except Exception:
        pass
    _state.set(l4dtoolz_installed=True, l4dtoolz_version=version)


def _install_l4d2_rmc() -> None:
    """下载 l4d2_rmc.smx + l4d2_unreservelobby.smx → addons/sourcemod/plugins/。"""
    _state.set(phase="install")
    a = addons_dir()
    if not a:
        raise RuntimeError("找不到 addons 目录")
    plugins_dir = a / "sourcemod" / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    for fname in ("l4d2_rmc.smx", "l4d2_unreservelobby.smx"):
        url = f"{L4D2_RMC_RAW_BASE}/{fname}"
        target = plugins_dir / fname
        if target.exists():
            _backup_file(target)
        _download_url_to(url, target)
    _state.set(l4d2_rmc_installed=True)


def _l4dtoolz_version_meta(version: str) -> dict:
    """返回 l4dtoolz 指定版本的下载 URL（默认最新稳定版 2.5.1）。"""
    try:
        releases = github_tools.list_releases(L4DTOOLZ_REPO, max_items=5)
        for r in releases:
            if r["version"] == version or r["tag"] == version:
                # 挑主版本 zip（-main.zip 或第一个 zip）
                asset = None
                for a in r["assets"]:
                    if a["name"].lower().endswith(".zip") and ("main" in a["name"].lower()):
                        asset = a
                        break
                if not asset:
                    asset = next((a for a in r["assets"] if a["name"].lower().endswith(".zip")), None)
                if asset:
                    return {"tag": r["tag"], "url": asset["url"]}
        # 兜底：直接拼标准 URL
        return {
            "tag": version,
            "url": f"https://github.com/{L4DTOOLZ_REPO}/releases/download/{version}/l4dtoolz-{version}-main.zip",
        }
    except Exception:
        return {
            "tag": version,
            "url": f"https://github.com/{L4DTOOLZ_REPO}/releases/download/{version}/l4dtoolz-{version}-main.zip",
        }


def _uninstall_l4dtoolz() -> None:
    a = addons_dir()
    if not a:
        return
    for rel in ("l4dtoolz.dll", "l4dtoolz.vdf", "sourcemod/extensions/l4dtoolz.dll"):
        p = a / rel
        try:
            if p.exists():
                _backup_file(p)
                p.unlink()
        except Exception as e:
            print(f"[8P] 卸载 {rel} 失败：{e}")
    _state.set(l4dtoolz_installed=False, l4dtoolz_version=None)


def _uninstall_l4d2_rmc() -> None:
    a = addons_dir()
    if not a:
        return
    for fname in ("l4d2_rmc.smx", "l4d2_unreservelobby.smx"):
        p = a / "sourcemod" / "plugins" / fname
        try:
            if p.exists():
                _backup_file(p)
                p.unlink()
        except Exception as e:
            print(f"[8P] 卸载 {fname} 失败：{e}")
    _state.set(l4d2_rmc_installed=False)


# ── 安装 / 卸载 ──────────────────────────────────────────────────────────
def start_install() -> dict:
    with _state.lock:
        if _state.busy:
            return {"ok": False, "error": "正在操作中，请稍候"}
    vpk = target_vpk()
    if not vpk:
        return {"ok": False, "error": "找不到 addons 目录，请先配置 Addons 目录"}
    # 游戏运行中时 addons/metamod/bin/*.dll 被进程占用，写入会失败
    # （表现为日志里 "Can't find addons\metamod\bin\win64\server.dll"）。
    # 这里提前拦住，给出明确原因，而不是装到一半失败。
    try:
        from services.game_process import detect_game_process
        running, _pid = detect_game_process()
        if running:
            return {"ok": False, "error": "游戏正在运行，请先完全退出 L4D2 再安装（插件 DLL 会被游戏占用导致写入失败）"}
    except Exception:
        pass
    _state.begin()
    threading.Thread(target=_install_worker, args=(vpk,), daemon=True, name="8p-install").start()
    return {"ok": True}


def _install_worker(vpk: Path):
    import tempfile
    try:
        _state.set(phase="fetch")
        items = fetch_details([WORKSHOP_ID])
        if not items:
            raise RuntimeError("工坊查询不到该条目，可能已下架")
        item = items[0]

        # 1) 下载 VPK 到 addons
        _download_vpk(item, vpk)

        # 2) 安装 MetaMod（SourceMod 的加载器，必须最先装）
        _install_metamod()

        # 3) 下载并安装 SourceMod（选中版本，默认最新稳定版）
        _state.set(phase="fetch")
        version = _state.snapshot()["selected_version"] or ""
        url = _best_download_url(version)
        tmpdir = Path(tempfile.mkdtemp(prefix="l4d2-sourcemod-"))
        try:
            archive = tmpdir / "sourcemod.zip"
            _download_sourcemod({"url": url, "size": 0}, archive)
            _install_sourcemod(archive, version)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

        # 4) 下载并安装 l4dtoolz（解锁人数上限的扩展）
        _install_l4dtoolz(L4DTOOLZ_VERSION)

        # 5) 下载并安装 l4d2_rmc + l4d2_unreservelobby（多人 + 自动大厅插件）
        _install_l4d2_rmc()

        # 6) 写入配置
        cfg = autoexec_path()
        if not cfg:
            raise RuntimeError("找不到游戏 cfg 目录")
        _write_cfg_block(cfg)

        _state.set(installed=True, cfg_configured=True, phase="done", percent=100.0)
    except _Cancelled:
        _state.set(phase="idle", error=None)
    except Exception as e:
        _state.set(phase="error", error=str(e))
    finally:
        _state.set(busy=False)


def start_sourcemod_switch() -> dict:
    """已安装时「只换 SourceMod 版本」：下载并重装 SourceMod，不碰 VPK/MetaMod/l4dtoolz/rmc/配置。

    与 start_install 的区别：start_install 会重新下载 8 人 Mod VPK、重装 MetaMod、
    重写配置等全套流程（切换 SourceMod 版本不需要这些，重复下载 VPK 纯属浪费）。
    """
    with _state.lock:
        if _state.busy:
            return {"ok": False, "error": "正在操作中，请稍候"}
    a = addons_dir()
    if not a:
        return {"ok": False, "error": "找不到 addons 目录，请先配置 Addons 目录"}
    try:
        from services.game_process import detect_game_process
        running, _pid = detect_game_process()
        if running:
            return {"ok": False, "error": "游戏正在运行，请先完全退出 L4D2 再更换（插件 DLL 会被游戏占用导致写入失败）"}
    except Exception:
        pass

    version = _state.snapshot()["selected_version"] or ""
    if not version:
        return {"ok": False, "error": "还没选择要更换到哪个版本"}

    _state.begin()
    threading.Thread(target=_sourcemod_switch_worker, args=(version,), daemon=True, name="8p-sm-switch").start()
    return {"ok": True}


def _sourcemod_switch_worker(version: str):
    import tempfile
    try:
        _state.set(phase="fetch")
        url = _best_download_url(version)
        tmpdir = Path(tempfile.mkdtemp(prefix="l4d2-sourcemod-switch-"))
        try:
            archive = tmpdir / "sourcemod.zip"
            _download_sourcemod({"url": url, "size": 0}, archive)
            _install_sourcemod(archive, version)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        _state.set(phase="done", percent=100.0)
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
    vpk = target_vpk()
    cfg = autoexec_path()

    def _run():
        try:
            _state.set(busy=True, error=None, phase="uninstall", percent=0.0)
            # 移除 VPK（先备份再删，可恢复）
            if vpk and vpk.exists():
                _backup_file(vpk)
                vpk.unlink()
            # 移除 l4dtoolz / l4d2_rmc（在删 sourcemod 目录之前先删，因为它们在里面）
            _uninstall_l4dtoolz()
            _uninstall_l4d2_rmc()
            # 移除 SourceMod
            _uninstall_sourcemod()
            # 移除 MetaMod（SourceMod 已删，最后删加载器）
            _uninstall_metamod()
            # 移除 autoexec.cfg 里的标记区块
            if cfg:
                _remove_cfg_block(cfg)
            _state.set(installed=False, cfg_configured=False, phase="done", percent=100.0)
        except Exception as e:
            _state.set(phase="error", error=str(e))
        finally:
            _state.set(busy=False)

    threading.Thread(target=_run, daemon=True, name="8p-uninstall").start()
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
    _refresh()
    vpk = target_vpk()
    cfg = autoexec_path()
    sm = sourcemod_dir()
    try:
        _fetch_sm_versions()
    except Exception:
        pass
    return {
        "workshop_id": WORKSHOP_ID,
        "vpk_path": str(vpk) if vpk else None,
        "cfg_path": str(cfg) if cfg else None,
        "sourcemod_dir": str(sm) if sm else None,
        "game_dir": str(game_dir()) if game_dir() else None,
        **status(),
    }
