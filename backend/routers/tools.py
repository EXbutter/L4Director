"""工具域路由：DXVK 一键安装、8 人插件一键安装、L4N Mod 一键安装。"""

from fastapi import APIRouter, HTTPException

from services import dxvk, eight_players, l4n_mod

router = APIRouter()


@router.get("/api/tools/dxvk")
def dxvk_info():
    """DXVK 工具信息 + 当前状态（只读，不发请求）。"""
    return dxvk.tool_info()


@router.get("/api/tools/dxvk/versions")
def dxvk_versions(force: int = 0):
    """DXVK 可安装版本列表（force=1 跳过缓存，打开下拉时用）。"""
    return dxvk.list_versions(force=bool(force))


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


@router.post("/api/tools/eight-players/install")
def eight_players_install():
    """后台下载 8 人 Mod VPK 并写 autoexec.cfg 配置。"""
    result = eight_players.start_install()
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "无法开始安装"))
    return result


@router.post("/api/tools/eight-players/switch-sourcemod")
def eight_players_switch_sourcemod():
    """已安装时只换 SourceMod 版本（不重下 VPK / 不重装其它组件）。"""
    result = eight_players.start_sourcemod_switch()
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "无法更换 SourceMod 版本"))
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


@router.get("/api/tools/l4n")
def l4n_info():
    """L4N Mod 工具信息 + 当前状态（只读）。"""
    return l4n_mod.tool_info()


@router.post("/api/tools/l4n/install")
def l4n_install():
    """后台下载 L4N Mod 并解压覆盖到游戏根目录。"""
    result = l4n_mod.start_install()
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "无法开始安装"))
    return result


@router.post("/api/tools/l4n/uninstall")
def l4n_uninstall():
    """卸载 L4N Mod：从备份还原覆盖的文件、删除新增的文件。"""
    result = l4n_mod.start_uninstall()
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "无法卸载"))
    return result


@router.post("/api/tools/l4n/cancel")
def l4n_cancel():
    result = l4n_mod.cancel()
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "无法取消"))
    return result
