"""设置域路由：addons 路径、Steam API Key、启动参数。"""

import os
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException

import app_state
from app_state import wb, wsu
from services.data_store import (
    get_launch_options,
    set_launch_options,
    get_setting,
    set_setting,
)

router = APIRouter()

@router.get("/api/settings")
def get_settings():
    """获取当前设置"""
    return {
        "addons_path": app_state.scanner.get_addons_path(),
        "launch_options": get_launch_options(),
        "network_proxy": str(get_setting("network_proxy", "") or ""),
    }


@router.get("/api/settings/network-proxy")
def get_network_proxy():
    """读当前网络代理设置（auto = 跟随系统/加速器，空 = 直连）。"""
    from services.workshop_downloader import clear_proxy_cache, system_proxy_url
    return {
        "network_proxy": str(get_setting("network_proxy", "") or ""),
        "effective": system_proxy_url(),
    }


@router.post("/api/settings/network-proxy")
def set_network_proxy(payload: dict):
    """保存网络代理（auto = 跟随系统代理，空 = 直连，否则为 http(s)://host:port）。"""
    from services.workshop_downloader import clear_proxy_cache, clear_ip_cache
    value = str((payload or {}).get("network_proxy") or "").strip()
    if len(value) > 512:
        raise HTTPException(status_code=400, detail="代理地址过长（最多 512 字符）")
    if value and value.lower() != "auto" and "://" not in value:
        value = "http://" + value
    set_setting("network_proxy", value)
    clear_proxy_cache()
    clear_ip_cache()      # 代理切换后旧的解析 IP 也要作废（加速器 hosts 可能已变）
    return {"status": "ok", "network_proxy": value}


def _count_vpks(addons_dir: Path) -> int:
    """数一下目录里有多少个 VPK（含 workshop 两层）。用来说明「这个目录到底对不对」。"""
    total = 0
    try:
        total += sum(1 for _ in addons_dir.glob('*.vpk'))
        ws = addons_dir / 'workshop'
        if ws.is_dir():
            total += sum(1 for _ in ws.rglob('*.vpk'))
    except OSError:
        pass
    return total


@router.post("/api/settings/addons-path")
def set_addons_path(data: dict):
    """设置 addons 路径"""
    path = data.get("path", "")
    
    if not path:
        raise HTTPException(status_code=400, detail="Path is required")
    
    normalized_path = os.path.normpath(path.strip())
    
    success = app_state.scanner.set_addons_path(normalized_path)
    if not success:
        raise HTTPException(status_code=400, detail=f"Invalid path: {normalized_path}")

    # 首次配置路径时补一次工坊更新检查：启动时的自动检查因为当时还没有路径而跳过了
    try:
        wsu().maybe_auto_check(normalized_path)
    except Exception as _e:
        print(f"[WsUpdate] auto check after path set failed: {_e}")

    # 带回 VPK 数量：路径合法但一个包都没有时（选错层级、选了空目录），
    # 界面要能说「已保存，但这个目录里没有 Mod」，而不是干巴巴的「已保存 ✓」。
    return {
        "status": "ok",
        "addons_path": normalized_path,
        "vpk_count": _count_vpks(Path(normalized_path)),
    }


@router.post("/api/settings/auto-detect")
def auto_detect_path():
    """自动检测 addons 路径"""
    path = app_state.scanner.auto_detect_addons_path()
    if path:
        return {"status": "ok", "addons_path": path, "vpk_count": _count_vpks(Path(path))}
    raise HTTPException(
        status_code=404,
        detail="没找到《求生之路 2》的 addons 目录，请在下面手动选择一次",
    )


@router.post("/api/settings/launch-options")
def set_launch_options_route(payload: dict):
    """保存 L4D2 启动参数（空串 = 恢复默认）。"""
    options = str((payload or {}).get("options") or "")
    # 长度上限，防止手滑贴进去一大段
    if len(options) > 2048:
        raise HTTPException(status_code=400, detail="启动参数过长（最多 2048 字符）")
    set_launch_options(options)
    return {"status": "ok", "launch_options": get_launch_options()}


@router.get("/api/settings/steam-key")
def get_steam_key():
    """只返回是否配置 + 指纹，永远不把 key 原样回传给界面。"""
    return wb().key_status()


@router.post("/api/settings/steam-key")
def set_steam_key(payload: dict):
    """保存 key（空字符串 = 清除）。保存前先验一次，避免存进去一个无效 key。"""
    key = ((payload or {}).get("key") or "").strip()
    try:
        if key:
            tested = wb().verify_key(key)
        else:
            tested = None
        state = wb().set_api_key(key)
    except wb().WorkshopError as e:
        raise HTTPException(status_code=400, detail=wb().redact(str(e)))
    wb().clear_cache()
    return {**state, "test": tested}


@router.post("/api/settings/steam-key/test")
def test_steam_key(payload: dict):
    """试一下这把 key 能不能用（不保存）。返回实测耗时，用户能看到「能用且多快」。"""
    key = ((payload or {}).get("key") or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="先填一个 key 再测试")
    try:
        return wb().verify_key(key)
    except wb().WorkshopError as e:
        raise HTTPException(status_code=400, detail=wb().redact(str(e)))
