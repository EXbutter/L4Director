"""下载器域路由：任务管理、落盘目录、工坊封面缓存。"""

import asyncio
import hashlib
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response

import app_state
from app_state import download_manager
from services.media_types import image_media_type, image_mime_from_bytes, sniff_file_mime
from services.mod_scanner import _CACHE_DIR
from services.workshop_downloader import (
    default_outdir as download_default_outdir,
    fetch_bytes as download_fetch_bytes,
    outdir_hint as download_outdir_hint,
)

router = APIRouter()

# ===== 创意工坊下载器 API =====
# 功能来自项目根目录的 L4D2创意工坊下载器.pyw：绕过 Steam 客户端，
# 直接从 UGC CDN 多线程分段下载 + SHA1 校验，落成 <工坊ID>.vpk。

_DL_THUMB_DIR = _CACHE_DIR / "dl_thumbs"


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """原子写缓存文件：先写唯一临时文件再 os.replace。

    封面缓存会被前台请求与后台预热池并发写同一个键；直接 write_bytes 一旦两个
    线程交错，就会落下一张半截损坏图，并被后续缓存命中一直显示坏图。
    """
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass


# 工坊封面抓图专用线程池。
#
# 以前 download_thumbnail 是同步端点：抓 Steam CDN 的封面会在 FastAPI 默认的
# anyio 线程池里跑，而这个线程池是**本地 Mod 封面（/api/thumbnail）也要共用**的。
# 一旦某张工坊封面慢/黑洞，就会把线程池占满，本地封面请求只能排队干等 ——
# 表现就是「工坊图片加载不出来时，本地 Mod 图片也被卡住」。
#
# 这里把「抓封面」这一最慢、最不可控的步骤单独丢到专用线程池里执行，
# 让它永远抢不到本地封面的线程；专用池再配一个硬超时，拿不到就放弃，
# 既不无限挂起，也不无限开线程。
_THUMB_FETCH_POOL = ThreadPoolExecutor(max_workers=10, thread_name_prefix="ws-thumb")
_THUMB_FETCH_TIMEOUT = 8.0


@router.get("/api/download/state")
def download_state():
    """下载队列 / 进度 / 日志的完整快照（前端轮询用）。"""
    return download_manager().snapshot()


@router.get("/api/download/default-dir")
def download_default_dir():
    """推荐输出目录（软件里配置的 addons/workshop）。"""
    mgr = download_manager()
    return {
        "outdir": mgr.outdir,
        "detected": download_default_outdir(),
        "hint": download_outdir_hint(mgr.outdir),
    }


@router.post("/api/download/resolve")
def download_resolve(payload: dict):
    """解析粘贴进来的工坊链接/ID，加入下载队列（合集会自动展开）。"""
    text = (payload or {}).get("text", "")
    return download_manager().add_targets(text)


@router.post("/api/download/start")
def download_start(payload: dict):
    """开始下载队列里待处理的条目。"""
    p = payload or {}
    return download_manager().start(p.get("outdir"), p.get("threads"), p.get("force"))


@router.post("/api/download/stop")
def download_stop():
    """停止下载（已下好的分段会保留，下次自动续传）。"""
    return download_manager().stop()


@router.post("/api/download/remove")
def download_remove(payload: dict):
    """从队列里移除若干条目。"""
    wids = [str(w) for w in ((payload or {}).get("wids") or [])]
    download_manager().remove(wids)
    return {"ok": True}


@router.post("/api/download/clear")
def download_clear():
    download_manager().clear()
    return {"ok": True}


@router.post("/api/download/open-dir")
def download_open_dir(payload: dict = None):
    """在资源管理器里打开输出目录。"""
    target = ((payload or {}).get("path") or download_manager().outdir or "").strip()
    if not target or not Path(target).is_dir():
        raise HTTPException(status_code=404, detail="目录不存在")
    try:
        os.startfile(target)  # type: ignore[attr-defined]  # Windows only
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"打开目录失败：{e}")
    return {"ok": True}


_THUMB_CACHE_LIMIT = 256 * 1024 * 1024   # 封面缓存上限，超了按最久未访问淘汰
_THUMB_CACHE_MAX_FILE = 4 * 1024 * 1024  # 单张超过这个大小就不落盘（GIF 动图居多）
_LAST_PRUNE = 0.0                        # 上次扫描缓存的时间戳（节流用）


def _preview_variant_url(url: str, width: int, height: int) -> str:
    """给 Steam 图床地址加上「按尺寸取图」参数。

    L4D2 工坊里有一批封面是几万像素的竖长条 / 二十多 MB 的 GIF 动图，原样抓下来
    既费流量又费显存。Steam 图床支持 `imw/imh/ima/impolicy` 做服务端缩放，
    典型收益：11.8 MB 的 600×600 动图 → 463 KB。

    注意两点：
      * 只有 steamusercontent 这类图床认这些参数，别的域名原样返回；
      * **并非所有文件都生效**（实测有个 24.7 MB 的 GIF 完全无视参数），
        所以客户端仍然必须做本地降采样兜底，参数只是省流量，不是正确性依赖。
    """
    if not url or width <= 0 or height <= 0:
        return url
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if "steamusercontent" not in host and "akamai" not in host:
        return url
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}imw={width}&imh={height}&ima=fit&impolicy=Letterbox"


def _prune_thumb_cache(limit: int = _THUMB_CACHE_LIMIT) -> None:
    """把封面缓存压到限额以内（按最后访问时间淘汰最旧的）。

    这不是用户数据，是随时可重建的派生缓存；不设上限时实测跑一趟工坊就能
    堆到 500 MB（一张 28 MB 的动图比比皆是）。删不掉的文件（正被读取/占用）
    直接跳过，下次再收。

    每 60 秒最多扫一次：卡片是一张张加载的，每写一张就 glob 一遍目录，
    缓存上万文件时光这一项就够拖慢响应。
    """
    global _LAST_PRUNE
    now = time.time()
    if now - _LAST_PRUNE < 60:
        return
    _LAST_PRUNE = now
    try:
        entries = []
        for p in _DL_THUMB_DIR.glob("*"):
            try:
                if p.is_file():
                    st = p.stat()
                    entries.append((p, st.st_size, st.st_mtime))
            except OSError:
                continue
    except OSError:
        return
    total = sum(sz for _, sz, _ in entries)
    if total <= limit:
        return
    entries.sort(key=lambda e: e[2])
    for p, size, _ in entries:
        if total <= limit * 0.8:      # 一次收到 80%，避免每次写盘都触发一轮扫描
            break
        try:
            p.unlink()
            total -= size
        except OSError:
            continue


def _thumb_cache_name(wid: str, url: Optional[str],
                      w: Optional[int], h: Optional[int]) -> str:
    """工坊缩略图在磁盘上的缓存文件名。

    键里**必须**带上这张图 URL 的指纹。以前只用 `wid`，同一个 Mod 的多张截图
    会撞进同一个缓存文件 —— 表现就是详情页图集里每一张都显示成第一张（封面）。
    """
    variant = f"_{w}x{h}" if w and h else ""
    url_tag = hashlib.md5(url.encode('utf-8')).hexdigest()[:12] if url else 'nocover'
    return f"{wid}_{url_tag}{variant}.jpg"


@router.get("/api/download/thumbnail")
async def download_thumbnail(wid: str, url: Optional[str] = None,
                             w: Optional[int] = None, h: Optional[int] = None):
    """工坊封面：优先读本地已下载的 <id>.jpg，其次走同一套直连逻辑抓取并缓存。

    `w` / `h` 是**卡片显示尺寸**（不是原图尺寸）：传了就让图床把图缩到这个
    大小再抓，缓存也按尺寸分开存（`<id>_320x180.jpg`）。不传则保持原行为，
    已下载的 Mod 目录里那份封面仍然优先。

    端点本身是 async：命中本地文件/磁盘缓存时立即返回；需要联网抓图时，
    把同步的 `fetch_bytes` 丢进**工坊封面专用线程池**（见文件顶部），
    既不占本地 Mod 封面共用的 anyio 线程池，又用 asyncio.wait_for 兜住总时长。
    """
    if not wid:
        raise HTTPException(status_code=400, detail="wid is required")
    # 工坊 ID 一定是纯数字。以前直接 f"{wid}.jpg" 拼路径，传 ../../ 就能读到目录外的东西。
    if not re.fullmatch(r'[0-9]{1,20}', wid):
        raise HTTPException(status_code=400, detail="wid 必须是纯数字的创意工坊 ID")

    cache_headers = {"Cache-Control": "public, max-age=86400"}
    local = Path(download_manager().outdir) / f"{wid}.jpg"
    # 本地这份是 Steam 客户端下载时附带的**封面**，好坏都得认（用户已经装了这个 Mod）。
    # 但只有「没指定具体图」时才用它：详情页图集里每张图都带着自己的 url，
    # 一旦这里无条件优先返回本地封面，整个图集就会全部显示成封面那一张。
    if not url and not w and not h and local.is_file() and local.stat().st_size > 512:
        return FileResponse(str(local), media_type=sniff_file_mime(local), headers=cache_headers)

    cached = _DL_THUMB_DIR / _thumb_cache_name(wid, url, w, h)
    if cached.is_file() and cached.stat().st_size > 512:
        try:
            os.utime(cached, None)      # 记一次访问，LRU 淘汰时不会被误杀
        except OSError:
            pass
        return FileResponse(str(cached), media_type=sniff_file_mime(cached), headers=cache_headers)

    # 卡片请求的是缩放图（带 w/h），但磁盘上可能早先按「原图」缓存过同一张。
    # 命中就直接返回这份本地原图：省一次网络抓取，客户端 ThumbImage 本来也会
    # 再降采样，原图大一点可接受 —— 慢网络下这是最稳的兜底。
    if w or h:
        orig_cached = _DL_THUMB_DIR / _thumb_cache_name(wid, url, None, None)
        if orig_cached.is_file() and orig_cached.stat().st_size > 512:
            return FileResponse(str(orig_cached), media_type=sniff_file_mime(orig_cached), headers=cache_headers)

    if not url:
        raise HTTPException(status_code=404, detail="no preview")

    # 抓图总预算：8 秒足够 CDN 边缘命中（实测 0.2s），超时就 404 让卡片立即落到
    # 占位图，而不是让整批封面陪着等。这个超时只约束「等待这次抓图」，
    # 专用线程池里的线程即使超时也不会再抢本地封面的线程。
    target_url = _preview_variant_url(url, w or 0, h or 0)
    loop = asyncio.get_running_loop()
    try:
        data = await asyncio.wait_for(
            loop.run_in_executor(
                _THUMB_FETCH_POOL,
                partial(download_fetch_bytes, target_url, deadline=_THUMB_FETCH_TIMEOUT),
            ),
            timeout=_THUMB_FETCH_TIMEOUT,
        )
    except Exception:
        data = None
    if not data:
        raise HTTPException(status_code=404, detail="preview fetch failed")
    # 超大封面不落盘：工坊里既有 28 MB 的 GIF，也有 11 MB 的竖长条，缓存它们
    # 等于让磁盘替 CDN 背锅（实测跑几趟就 500 MB）。这些图本来就来自边缘缓存、
    # 重取只要 0.2 秒，不缓存反而更好；常见尺寸（几百 KB）照常缓存。
    if len(data) <= _THUMB_CACHE_MAX_FILE:
        try:
            _DL_THUMB_DIR.mkdir(parents=True, exist_ok=True)
            _atomic_write_bytes(cached, data)
        except OSError:
            pass
    _prune_thumb_cache()
    return Response(content=data, media_type=image_mime_from_bytes(data), headers=cache_headers)


# ===== 工坊封面后台预热 =====
#
# 为什么要有这一层：卡片请求封面时，`download_thumbnail` 只有 8 秒预算，
# 慢网络下单张原图/大图抓不完就 404，前端随即落到「暂无封面」—— 而一张张
# 补抓又都卡在同样 8 秒上，页面就一整片「暂无封面」。
#
# 所以在 `browse` 拿到列表后，**先在后台**用更多并发、更长预算把首屏那几十张
# 的缩放图抓进磁盘缓存；卡片稍后请求时直接命中缓存。它与前台请求解耦，前台
# 请求永远快速返回（缓存命中或立即失败），不会被慢抓图拖住整页。
_WARM_SIZE = (360, 226)          # 与工坊卡片请求的尺寸保持一致，命中同一份缓存
_WARM_LIMIT = 40                 # 只预热首屏附近，避免一次把整页都抓了
_WARM_DEADLINE = 25.0            # 后台可以多等一会儿（不占前台线程）
_WARM_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="ws-thumb-warm")
_WARM_INFLIGHT: set[str] = set()
_WARM_LOCK = threading.Lock()


def _warm_one(wid: str, url: str, w: int, h: int) -> None:
    key = _thumb_cache_name(wid, url, w, h)
    try:
        dst = _DL_THUMB_DIR / key
        if dst.is_file() and dst.stat().st_size > 512:
            return
        data = download_fetch_bytes(_preview_variant_url(url, w, h), deadline=_WARM_DEADLINE)
        if not data or len(data) < 512:
            return
        if len(data) <= _THUMB_CACHE_MAX_FILE:
            _DL_THUMB_DIR.mkdir(parents=True, exist_ok=True)
            _atomic_write_bytes(dst, data)
            _prune_thumb_cache()
    except Exception:
        pass
    finally:
        with _WARM_LOCK:
            _WARM_INFLIGHT.discard(key)


def warm_workshop_thumbs(items) -> int:
    """给一页工坊列表预热封面（异步、去重、只抓首屏一部分）。返回入队数量。"""
    if not items:
        return 0
    w, h = _WARM_SIZE
    queued = 0
    for it in list(items)[:_WARM_LIMIT]:
        # 已有较多预热在进行时先不再堆，避免快速切筛选把队列越积越长
        with _WARM_LOCK:
            if len(_WARM_INFLIGHT) >= 80:
                break
        try:
            wid = str(it.get("id") or "")
            url = it.get("preview_url") or ""
        except Exception:
            continue
        if not wid or not url:
            continue
        try:
            key = _thumb_cache_name(wid, url, w, h)
            dst = _DL_THUMB_DIR / key
            if dst.is_file() and dst.stat().st_size > 512:
                continue
            with _WARM_LOCK:
                if key in _WARM_INFLIGHT:
                    continue
                _WARM_INFLIGHT.add(key)
            _WARM_POOL.submit(_warm_one, wid, url, w, h)
            queued += 1
        except Exception:
            continue
    return queued
