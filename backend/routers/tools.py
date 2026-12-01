"""工具域路由：DXVK 一键安装 / 卸载 / 状态。"""

from fastapi import APIRouter, HTTPException

from services import dxvk

router = APIRouter()


@router.get("/api/tools/dxvk")
def dxvk_info():
    """DXVK 工具信息 + 当前状态（只读，不发请求）。"""
    return dxvk.tool_info()


@router.post("/api/tools/dxvk/install")
def dxvk_install():
    """后台开始安装 DXVK（下载 + 解压 + 备份 + 写 DLL）。"""
    result = dxvk.start_install()
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "无法开始安装"))
    return result


@router.post("/api/tools/dxvk/uninstall")
def dxvk_uninstall():
    """卸载 DXVK，从备份还原原 DLL。"""
    result = dxvk.start_uninstall()
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "无法卸载"))
    return result


@router.post("/api/tools/dxvk/cancel")
def dxvk_cancel():
    result = dxvk.cancel()
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "无法取消"))
    return result
