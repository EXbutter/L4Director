"""Steam 主服务器查询 + A2S 详情：给「服务器列表」提供当前大厅。

协议（Valve 官方，无第三方依赖）：

1. 主服务器查询
   - 请求：``0x31 0xFF "0.0.0.0:0\\0" "\\appid\\550\\0"``
     （appid=550 是 Left 4 Dead 2）
   - 发到 ``hl2master.steampowered.com:27011``（UDP）
   - 响应头：``0x66 0x0A``，之后每 6 字节一条：4 字节 IPv4（大端）+ 2 字节端口（小端）
   - 用 ``0.0.0.0:0`` 表示「不设地区过滤，给所有」。

2. A2S_INFO（对每个返回的 IP:port 再问详情）
   - 先发挑战请求 ``0xFF FF FF FF 54 "Source Engine Query\\0"``，
     服务器回 ``0xFF FF FF FF 41 <4字节挑战号>``；
   - 再发 ``0xFF FF FF FF 54 "Source Engine Query\\0" <4字节挑战号>``，
     服务器回 ``0xFF FF FF FF 49 ...``，正文里是 NUL 分隔的字段。

由于大陆网络直连 Steam 主服务器常不通（本项目其余联网功能都有加速器/DNS 兜底，
这里同样），本模块对每步都设短超时、逐条做超时预算，查不到就返回空列表并带
说明，绝不阻塞其它请求（跑在 FastAPI 线程池里，见 routers/server.py 的端点）。
"""
from __future__ import annotations

import socket
import struct
import threading
import time
from typing import Optional

APP_ID = 550
MASTER_HOST = "hl2master.steampowered.com"
MASTER_PORT = 27011

# 单次主服务器查询超时；返回多少条 IP 上限（太多了也没意义，用户看不过来）
MASTER_TIMEOUT = 8.0
MAX_SERVERS = 60
# 每个 A2S_INFO 的超时与总预算
INFO_TIMEOUT = 2.0
INFO_TOTAL_BUDGET = 20.0

# 缓存：主服务器结果 60 秒内复用（大厅列表不需要实时到秒级）
_cache: dict = {"at": 0.0, "servers": []}
_cache_lock = threading.Lock()
_CACHE_TTL = 60.0


class ServerQueryError(RuntimeError):
    """给界面看的错误：message 是一句用户能照做的话。"""


def _challenge(ip: str, port: int) -> Optional[int]:
    """向服务器要一个 A2S_INFO 挑战号；失败返回 None。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(INFO_TIMEOUT)
    try:
        s.sendto(b"\xFF\xFF\xFF\xFFTSource Engine Query\x00", (ip, port))
        data, _ = s.recvfrom(1400)
        if len(data) >= 9 and data[0:4] == b"\xFF\xFF\xFF\xFF" and data[4] == 0x41:
            return struct.unpack("<i", data[5:9])[0]
        return None
    except Exception:
        return None
    finally:
        s.close()


def _info(ip: str, port: int, challenge: int) -> Optional[dict]:
    """带挑战号请求 A2S_INFO，解析成 {name, map, players, max_players}。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(INFO_TIMEOUT)
    try:
        req = b"\xFF\xFF\xFF\xFFTSource Engine Query\x00" + struct.pack("<i", challenge)
        s.sendto(req, (ip, port))
        data, _ = s.recvfrom(8192)
    except Exception:
        return None
    finally:
        s.close()

    if len(data) < 6 or data[0:4] != b"\xFF\xFF\xFF\xFF" or data[4] != 0x49:
        return None
    try:
        body = data[6:]
        # 字段 0：协议版本（1 字节）；字段 1：服务器名（NUL 结尾）
        name_end = body.find(b"\x00")
        if name_end < 0:
            return None
        name = body[:name_end].decode("utf-8", "replace")
        rest = body[name_end + 1:]
        # 字段 2：地图名
        map_end = rest.find(b"\x00")
        if map_end < 0:
            return None
        map_name = rest[:map_end].decode("utf-8", "replace")
        rest = rest[map_end + 1:]
        # 字段 3：游戏目录；字段 4：游戏描述（各 NUL 结尾）
        for _ in range(2):
            end = rest.find(b"\x00")
            if end < 0:
                return None
            rest = rest[end + 1:]
        # 字段 5：appid（2 字节小端）
        if len(rest) < 2:
            return None
        rest = rest[2:]
        # 字段 6：在线玩家数（1 字节）；字段 7：最大玩家数（1 字节）
        if len(rest) < 2:
            return None
        players = rest[0]
        max_players = rest[1]
        return {
            "name": name,
            "map": map_name,
            "players": players,
            "max_players": max_players,
        }
    except Exception:
        return None


def _query_master() -> list[tuple[str, int]]:
    """问主服务器要当前 L4D2 大厅的 IP 列表。失败抛 ServerQueryError。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(MASTER_TIMEOUT)
    try:
        req = b"\x31\xFF" + b"0.0.0.0:0\x00" + b"\\appid\\" + str(APP_ID).encode() + b"\x00"
        s.sendto(req, (MASTER_HOST, MASTER_PORT))
        data, _ = s.recvfrom(65536)
    except socket.gaierror:
        raise ServerQueryError(
            "无法解析 Steam 主服务器域名（hl2master.steampowered.com）。"
            "大陆网络通常需要加速器；请开启加速器后重试。"
        )
    except socket.timeout:
        raise ServerQueryError("Steam 主服务器响应超时。请确认网络/加速器后重试。")
    except Exception as e:
        raise ServerQueryError(f"Steam 主服务器查询失败：{type(e).__name__}")
    finally:
        s.close()

    if len(data) < 6 or data[4:6] != b"\x66\x0A":
        return []
    servers: list[tuple[str, int]] = []
    offset = 6
    while offset + 6 <= len(data) and len(servers) < MAX_SERVERS:
        ip = ".".join(str(b) for b in data[offset:offset + 4])
        port = struct.unpack("<H", data[offset + 4:offset + 6])[0]
        if ip and port:
            servers.append((ip, port))
        offset += 6
    return servers


def browse_servers(force: bool = False) -> dict:
    """返回当前大厅服务器列表。

    - 命中缓存（60 秒内）直接返回；
    - 否则问主服务器拿 IP，再对每台逐条 A2S_INFO 取详情（受总预算约束）；
    - 查不到任何详情时返回空列表 + 一句可读的 note，绝不抛错给前端。
    """
    with _cache_lock:
        if not force and time.time() - _cache["at"] < _CACHE_TTL:
            return {"servers": _cache["servers"], "cached": True, "note": ""}

    try:
        ips = _query_master()
    except ServerQueryError as e:
        with _cache_lock:
            # 失败不污染缓存：下次仍会重试
            _cache["at"] = 0.0
        return {"servers": [], "cached": False, "note": str(e), "error": str(e)}

    if not ips:
        with _cache_lock:
            _cache.update(at=time.time(), servers=[])
        return {"servers": [], "cached": False, "note": "当前大厅没有可返回的服务器（主服务器响应为空）"}

    results: list[dict] = []
    deadline = time.time() + INFO_TOTAL_BUDGET
    for ip, port in ips:
        if time.time() >= deadline:
            break
        try:
            challenge = _challenge(ip, port)
            if challenge is None:
                continue
            info = _info(ip, port, challenge)
            if info:
                info["address"] = f"{ip}:{port}"
                results.append(info)
        except Exception:
            continue

    # 稳定排序：在线人数从多到少（和游戏内置浏览器一致）
    results.sort(key=lambda r: r["players"], reverse=True)

    with _cache_lock:
        _cache.update(at=time.time(), servers=results)
    return {"servers": results, "cached": False, "note": ""}
