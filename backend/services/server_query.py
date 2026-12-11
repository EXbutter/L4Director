"""服务器查询：A2S_INFO 取名字/地图/人数/延迟 + 读 Steam 历史。

能力，围绕「主页 · 服务器」面板：

1. **A2S_INFO 单服 / 批量查询**（直接 UDP 问 IP:端口）：
   拿服务器名 / 当前地图 / 玩家数 / 延迟。这跟「列出大厅」是两码事——
   大厅走 hl2master 主服务器（国内被 DNS 污染），这里是直连目标 IP，
   实测能拿到「天域国度-炼狱RPG新手服#4」这类真实名字。

2. **读 Steam 历史**：`<steam>/userdata/<uid>/7/remote/serverbrowser_hist.vdf`
   里记着用户连过的服务器（name=地址 + LastPlayed 时间戳），按最近玩排序去重。

安全与边界：
  - 每步短超时，查不到返回可读说明，绝不阻塞其它请求；
  - 批量查询并发上限 4，失败单条降级不拖累整批；
  - A2S 查询在 FastAPI 线程池里跑（同步端点），不影响本地 Mod 封面。
"""
from __future__ import annotations

import re
import socket
import struct
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Iterable, Optional

from services.steam_paths import get_steam_install_path
from services.server_history import get_cleared_at, mark_cleared

APP_ID = "550"
INFO_TIMEOUT = 2.5          # 单个 A2S_INFO 查询超时
PING_TIMEOUT = 2.5          # 延迟探测超时
BATCH_TIMEOUT = 1.2         # 批量查询里单条超时（死服快速失败，不拖整批）
BATCH_WORKERS = 4           # 批量查询并发上限

# 历史文件相对 Steam userdata 的路径：<uid>/7/remote/serverbrowser_hist.vdf
_HIST_REL = Path("7") / "remote" / "serverbrowser_hist.vdf"


# ── A2S_INFO ─────────────────────────────────────────────────────────────
def query_server(host: str, port: int, timeout: float = INFO_TIMEOUT) -> dict:
    """直连查询单个服务器：名称 / 地图 / 玩家数 / 延迟。

    失败不抛异常，返回带 `ok=False` + `error` 的字典，便于调用方降级。
    """
    result: dict = {"ok": False, "host": host, "port": port, "error": ""}
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        # 先发挑战，往返时间就是「延迟」的第一近似
        t0 = time.perf_counter()
        s.sendto(b"\xFF\xFF\xFF\xFFTSource Engine Query\x00", (host, port))
        data, _ = s.recvfrom(1400)
        rtt = (time.perf_counter() - t0) * 1000.0

        if len(data) < 9 or data[0:4] != b"\xFF\xFF\xFF\xFF" or data[4] != 0x41:
            result["error"] = "服务器不是 Source 引擎（挑战响应异常）"
            return result
        challenge = struct.unpack("<i", data[5:9])[0]

        # 带挑战号请求详细信息
        req = b"\xFF\xFF\xFF\xFFTSource Engine Query\x00" + struct.pack("<i", challenge)
        s.sendto(req, (host, port))
        data, _ = s.recvfrom(8192)

        if len(data) < 6 or data[0:4] != b"\xFF\xFF\xFF\xFF" or data[4] != 0x49:
            result["error"] = "服务器未返回有效信息"
            return result

        body = data[6:]
        name_end = body.find(b"\x00")
        if name_end < 0:
            result["error"] = "响应字段不完整"
            return result
        name = body[:name_end].decode("utf-8", "replace")
        rest = body[name_end + 1:]

        map_end = rest.find(b"\x00")
        map_name = rest[:map_end].decode("utf-8", "replace") if map_end >= 0 else ""
        rest = rest[map_end + 1:] if map_end >= 0 else rest

        # 跳过：游戏目录、游戏描述
        for _ in range(2):
            e = rest.find(b"\x00")
            if e < 0:
                result["error"] = "响应字段截断"
                return result
            rest = rest[e + 1:]

        rest = rest[2:]  # appid（2 字节）
        players = rest[0] if len(rest) >= 1 else 0
        max_players = rest[1] if len(rest) >= 2 else 0

        result.update({
            "ok": True,
            "name": name,
            "map": map_name,
            "players": players,
            "max_players": max_players,
            "ping_ms": round(rtt),
        })
        return result
    except socket.timeout:
        result["error"] = "连接超时（服务器不可达 / 需加速器 / 已关闭）"
        return result
    except Exception as e:
        result["error"] = f"{type(e).__name__}: {e}"
        return result
    finally:
        s.close()


def ping_server(host: str, port: int) -> Optional[int]:
    """只测延迟（毫秒）。A2S 挑战往返即延迟，失败返回 None。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(PING_TIMEOUT)
    try:
        t0 = time.perf_counter()
        s.sendto(b"\xFF\xFF\xFF\xFFTSource Engine Query\x00", (host, port))
        data, _ = s.recvfrom(1400)
        if len(data) < 5 or data[0:4] != b"\xFF\xFF\xFF\xFF":
            return None
        return round((time.perf_counter() - t0) * 1000.0)
    except Exception:
        return None
    finally:
        s.close()


def query_servers(addresses: Iterable[str]) -> dict[str, dict]:
    """批量 A2S_INFO 查询，返回 {address: info}。

    失败单条降级（info.ok=False），不拖累整批；并发上限 BATCH_WORKERS。
    """
    targets: list[tuple[str, str, int]] = []
    for raw in addresses:
        addr = (raw or "").strip()
        if not addr:
            continue
        host, sep, port_s = addr.rpartition(":")
        if not sep or not port_s.isdigit():
            continue
        port = int(port_s)
        if not host or not (1 <= port <= 65535):
            continue
        targets.append((addr, host, port))

    result: dict[str, dict] = {}
    if not targets:
        return result

    def _one(t: tuple[str, str, int]) -> tuple[str, dict]:
        addr, host, port = t
        return addr, query_server(host, port, timeout=BATCH_TIMEOUT)

    with ThreadPoolExecutor(max_workers=BATCH_WORKERS) as pool:
        for addr, info in pool.map(_one, targets):
            result[addr] = info
    return result


# ── Steam 历史 ──────────────────────────────────────────────────────────
def _history_paths() -> list[Path]:
    """所有 Steam 账号的 serverbrowser_hist.vdf 路径。"""
    out: list[Path] = []
    sp = get_steam_install_path()
    if not sp:
        return out
    userdata = sp / "userdata"
    if not userdata.is_dir():
        return out
    for uid in userdata.iterdir():
        p = uid / _HIST_REL
        if p.is_file():
            out.append(p)
    return out


def read_history() -> list[dict]:
    """读所有账号的服务器历史，按「最近玩」倒序去重。

    只读 Steam 文件；并过滤掉 `last_played <= 软件记录的清空时间点` 的条目
    （「清空历史」的语义：旧的清掉，之后新玩过的照常出现）。

    返回 [{address, last_played(秒时间戳)}]。
    """
    cleared_at = get_cleared_at()
    entries: dict[str, int] = {}  # address -> last_played
    for p in _history_paths():
        try:
            txt = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for m in re.finditer(
            r'"(\d+)"\s*\{\s*"name"\s+"([^"]+)"\s*"address"\s+"([^"]+)"\s*"LastPlayed"\s+"(\d+)"',
            txt,
        ):
            addr = m.group(3)
            ts = int(m.group(4))
            # 「清空」之前的条目不再出现
            if cleared_at and ts <= cleared_at:
                continue
            # 丢弃明显非法的占位地址（0.0.0.x、127.0.0.1 这种本地/占位）
            host = addr.rsplit(":", 1)[0]
            if host.startswith("0.") or host in ("127.0.0.1", "localhost"):
                continue
            if addr not in entries or ts > entries[addr]:
                entries[addr] = ts

    ordered = sorted(entries.items(), key=lambda kv: kv[1], reverse=True)
    return [{"address": addr, "last_played": ts} for addr, ts in ordered]


def clear_history() -> int:
    """清空服务器历史：只记录「清空时间点」，**不写 Steam 文件**。

    返回被清掉的条数（清空前 read_history() 的可见数量）；0 表示本来就没有历史可清。
    保留此函数名以兼容路由语义，实际不碰 serverbrowser_hist.vdf。
    """
    removed = len(read_history())
    mark_cleared(int(time.time()))
    return removed
