"""服务器域路由：收藏管理、一键加入、服务器信息查询、历史导入、当前服务器识别。

「主页 → 服务器」：
  - 收藏常玩的 L4D2 服务器（地址 + 备注名）；
  - 加入时用 Steam 深链 `steam://connect/<host:port>` 唤起游戏直连；
  - 收藏时 / 手动刷新时用 A2S_INFO 拿服务器名 / 地图 / 人数 / 延迟；
  - 一键从 Steam 历史（serverbrowser_hist.vdf）导入玩过的服务器；
  - 识别游戏当前连着的服务器地址。
"""
from fastapi import APIRouter, HTTPException

from services.data_store import (
    add_server_favorite,
    clear_server_favorites,
    get_server_favorites,
    remove_server_favorite,
    update_server_favorite,
)
from services import server_query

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


@router.post("/api/servers")
def add_server(payload: dict):
    """收藏一个服务器。payload: {name?, address}。

    收藏成功后顺带做一次 A2S_INFO 查询（不阻塞返回），把查到的服务器名 /
    地图 / 人数 / 延迟写回该收藏。
    """
    p = payload or {}
    address = str(p.get('address') or '').strip()
    name = str(p.get('name') or '').strip()
    try:
        host, port = _split_address(address)
        item = add_server_favorite(name, f"{host}:{port}")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # 收藏后立刻查一次信息（同步，但 A2S 单查有 2.5s 超时上限）
    info = server_query.query_server(host, port)
    if info.get("ok"):
        update_server_favorite(
            item["id"],
            server_name=info.get("name"),
            map=info.get("map"),
            players=info.get("players"),
            max_players=info.get("max_players"),
            ping_ms=info.get("ping_ms"),
        )
        item.update(
            server_name=info.get("name"),
            map=info.get("map"),
            players=info.get("players"),
            max_players=info.get("max_players"),
            ping_ms=info.get("ping_ms"),
        )
    return {"server": item}


@router.delete("/api/servers/{server_id}")
def delete_server(server_id: str):
    """删除一条收藏。"""
    if not remove_server_favorite(server_id):
        raise HTTPException(status_code=404, detail="服务器收藏不存在")
    return {"ok": True}


@router.delete("/api/servers")
def clear_servers():
    """一键清空所有服务器收藏。"""
    n = clear_server_favorites()
    return {"ok": True, "removed": n}


@router.post("/api/servers/join")
def join_server(payload: dict):
    """一键加入服务器：返回 steam://connect 深链 + 实际启动参数。"""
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


@router.post("/api/servers/query")
def query_server(payload: dict):
    """实时查询单个服务器的信息：名称 / 地图 / 人数 / 延迟。"""
    p = payload or {}
    address = str(p.get('address') or '').strip()
    try:
        host, port = _split_address(address)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return server_query.query_server(host, port)


@router.post("/api/servers/{server_id}/refresh")
def refresh_server(server_id: str):
    """刷新一条收藏：重新 A2S_INFO 拿名字/地图/人数/延迟并写回。"""
    fav = next((s for s in get_server_favorites() if s.get("id") == server_id), None)
    if not fav:
        raise HTTPException(status_code=404, detail="服务器收藏不存在")
    try:
        host, port = _split_address(fav["address"])
    except ValueError:
        raise HTTPException(status_code=400, detail="收藏地址无效")
    info = server_query.query_server(host, port)
    if info.get("ok"):
        update_server_favorite(
            server_id,
            server_name=info.get("name"),
            map=info.get("map"),
            players=info.get("players"),
            max_players=info.get("max_players"),
            ping_ms=info.get("ping_ms"),
        )
    return info


@router.get("/api/servers/history")
def server_history():
    """读 Steam 服务器浏览历史（按最近玩倒序、去重、丢弃本地/占位地址）。"""
    return {"servers": server_query.read_history()}


@router.post("/api/servers/import-history")
def import_history(payload: dict):
    """把 Steam 历史里的服务器导入收藏（去重）。

    payload: {limit?: int} 最多导入多少条（默认全部）。
    返回导入了几条。A2S_INFO 查询是异步做的，不阻塞导入本身。
    """
    p = payload or {}
    limit = int(p.get("limit") or 0)
    history = server_query.read_history()
    if limit > 0:
        history = history[:limit]

    imported = 0
    existing = {s.get("address") for s in get_server_favorites()}
    for h in history:
        addr = h["address"]
        if addr in existing:
            continue
        try:
            host, port = _split_address(addr)
        except ValueError:
            continue
        add_server_favorite("", f"{host}:{port}")
        existing.add(addr)
        imported += 1
    return {"ok": True, "imported": imported}


@router.get("/api/servers/current")
def current_server():
    """识别游戏当前连着的服务器地址，并顺带 A2S_INFO 查名/延迟。"""
    addr = server_query.current_server()
    if not addr:
        return {"ok": True, "address": None, "note": "未检测到游戏正在连接服务器"}
    try:
        host, port = _split_address(addr)
    except ValueError:
        return {"ok": True, "address": addr, "note": "地址无法解析"}
    info = server_query.query_server(host, port)
    return {"ok": True, "address": addr, "info": info}
