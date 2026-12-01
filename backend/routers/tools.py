"""工具域路由：DXVK 一键安装、8 人插件一键安装。"""

from fastapi import APIRouter, HTTPException

from services import dxvk, eight_players

router = APIRouter()


@router.get("/api/tools/dxvk")
def dxvk_info():
    """DXVK 工具信息 + 当前状态（只读，不发请求）。"""
    return dxvk.tool_info()


@router.get("/api/tools/dxvk/versions")
def dxvk_versions():
    """DXVK 可安装版本列表。"""
    return dxvk.list_versions()


@router.post("/api/tools/dxvk/select-version")
def dxvk_select_version(data: dict):
    """选定 DXVK 版本。"""
    ver = (data or {}).get("version")
    if not ver:
        raise HTTPException(status_code=400, detail="缺少 version")
    result = dxvk.select_version(str(ver))
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.post("/api/tools/dxvk/speed-test")
def dxvk_speed_test():
    """对当前选中版本测速（后台线程）。"""
    result = dxvk.run_speed_test()
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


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


@router.get("/api/tools/eight-players")
def eight_players_info():
    """8 人插件信息 + 当前状态（只读）。"""
    return eight_players.tool_info()


@router.get("/api/tools/eight-players/versions")
def eight_players_versions():
    """SourceMod 可安装版本列表。"""
    return eight_players.list_versions()


@router.post("/api/tools/eight-players/select-version")
def eight_players_select_version(data: dict):
    ver = (data or {}).get("version")
    if not ver:
        raise HTTPException(status_code=400, detail="缺少 version")
    result = eight_players.select_version(str(ver))
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.post("/api/tools/eight-players/speed-test")
def eight_players_speed_test():
    result = eight_players.run_speed_test()
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.post("/api/tools/eight-players/install")
def eight_players_install():
    """后台下载 8 人 Mod VPK 并写 autoexec.cfg 配置。"""
    result = eight_players.start_install()
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "无法开始安装"))
    return result


@router.post("/api/tools/eight-players/uninstall")
def eight_players_uninstall():
    """卸载 8 人 Mod 并还原配置。"""
    result = eight_players.start_uninstall()
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "无法卸载"))
    return result


@router.post("/api/tools/eight-players/cancel")
def eight_players_cancel():
    result = eight_players.cancel()
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "无法取消"))
    return result
