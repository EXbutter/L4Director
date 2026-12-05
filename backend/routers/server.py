"""服务器域路由：收藏管理与一键加入。

「主页 → 服务器」：用户收藏常玩的 L4D2 服务器（地址 + 备注名），
加入时用 Steam 深链 `steam://connect/<host:port>` 唤起游戏直连。
实际「打开深链」由 Electron 主进程的 shell.openExternal 完成，
后端只负责把地址规整成合法形态并持久化收藏。
"""
from fastapi import APIRouter, HTTPException

from services.data_store import (
    add_server_favorite,
    get_server_favorites,
    remove_server_favorite,
)
from services.server_browse import browse_servers

router = APIRouter()


def _split_address(address: str) -> tuple[str, int]:
    """把「host[:port]」拆开并校验，非法抛 ValueError。

    缺端口时补 L4D2 默认 27015；host 允许 IPv4、域名、localhost。
    """
    raw = (address or '').strip()
    if not raw:
        raise ValueError('服务器地址无效：请填「IP:端口」或「域名:端口」，例如 192.168.1.5:27015')
    host, sep, port = raw.rpartition(':')
    if sep and port.isdigit():
        p = int(port)
    elif not sep:
        # 没有冒号 = 只给了主机名，补默认端口
        return raw, 27015
    else:
        raise ValueError('服务器地址无效：请填「IP:端口」或「域名:端口」，例如 192.168.1.5:27015')
    if not host or not (1 <= p <= 65535):
        raise ValueError('端口要在 1~65535 之间，主机名不能为空')
    return host, p


@router.get("/api/servers")
def list_servers():
    """收藏的服务器列表。"""
    return {"servers": get_server_favorites()}


@router.get("/api/servers/browse")
def browse_lobby_servers(force: bool = False):
    """浏览当前大厅的服务器（Steam 主服务器 + A2S_INFO）。

    大陆网络直连 Steam 主服务器常不通：查询失败/超时会返回空列表 + 一句可读的
    note（HTTP 200），不抛错，前端据此展示「需要加速器」之类的提示。
    结果缓存 60 秒；`force=true` 强制重新查询。
    """
    return browse_servers(force=force)


@router.post("/api/servers")
def add_server(payload: dict):
    """收藏一个服务器。payload: {name?, address}。"""
    p = payload or {}
    address = str(p.get('address') or '').strip()
    name = str(p.get('name') or '').strip()
    try:
        _split_address(address)
        item = add_server_favorite(name, address)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"server": item}


@router.delete("/api/servers/{server_id}")
def delete_server(server_id: str):
    """删除一条收藏。"""
    if not remove_server_favorite(server_id):
        raise HTTPException(status_code=404, detail="服务器收藏不存在")
    return {"ok": True}


@router.post("/api/servers/join")
def join_server(payload: dict):
    """一键加入服务器：返回 steam://connect 深链 + 实际启动参数。

    启动交给 Electron 主进程 openExternal 打开深链（渲染进程直接 fetch 它无法
    触发系统协议处理）；若深链方式不可用，也可退回直接带 `+connect` 启动游戏。
    """
    p = payload or {}
    address = str(p.get('address') or '').strip()
    try:
        host, port = _split_address(address)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {
        "ok": True,
        "connect_url": f"steam://connect/{host}:{port}",
        "host": host,
        "port": port,
    }
