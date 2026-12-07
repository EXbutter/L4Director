"""服务器查询：A2S_INFO 取名字/地图/人数/延迟 + 读 Steam 历史 + 识别当前服务器。

三类能力，围绕「主页 · 服务器」面板：

1. **A2S_INFO 单服查询**（直接 UDP 问单个 IP:端口）：
   拿服务器名 / 当前地图 / 玩家数 / 延迟。这跟「列出大厅」是两码事——
   大厅走 hl2master 主服务器（国内被 DNS 污染），这里是直连目标 IP，
   实测能拿到「天域国度-炼狱RPG新手服#4」这类真实名字。

2. **读 Steam 历史**：`<steam>/userdata/<uid>/7/remote/serverbrowser_hist.vdf`
   里记着用户连过的服务器（name=地址 + LastPlayed 时间戳），按最近玩排序去重。

3. **识别当前服务器**：查 left4dead2.exe 进程的 UDP 连接（本地端口 27005、
   远端非空的那条），就是游戏当前连着的服务器地址。

安全与边界：
  - 每步短超时，查不到返回可读说明，绝不阻塞其它请求；
  - A2S 查询在 FastAPI 线程池里跑（同步端点），不影响本地 Mod 封面。
"""
from __future__ import annotations

import re
import socket
import struct
import subprocess
import time
from pathlib import Path
from typing import Optional

from services.steam_paths import get_steam_install_path
from services.workshop_downloader import steam_libraries

APP_ID = "550"
INFO_TIMEOUT = 2.5          # 单个 A2S_INFO 查询超时
PING_TIMEOUT = 2.5          # 延迟探测超时

# 历史文件相对 Steam userdata 的路径：<uid>/7/remote/serverbrowser_hist.vdf
_HIST_REL = Path("7") / "remote" / "serverbrowser_hist.vdf"

# 游戏进程名与「客户端连接源端口」：Source 引擎客户端连服务器时本地固定用 27005
_GAME_PROCESS = "left4dead2.exe"
_CLIENT_PORT = 27005


# ── A2S_INFO ─────────────────────────────────────────────────────────────
def query_server(host: str, port: int) -> dict:
    """直连查询单个服务器：名称 / 地图 / 玩家数 / 延迟。

    失败不抛异常，返回带 `ok=False` + `error` 的字典，便于调用方降级。
    """
    result: dict = {"ok": False, "host": host, "port": port, "error": ""}
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(INFO_TIMEOUT)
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

    返回 [{address, last_played(秒时间戳)}]。
    """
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
            # 丢弃明显非法的占位地址（0.0.0.x、127.0.0.1 这种本地/占位）
            host = addr.rsplit(":", 1)[0]
            if host.startswith("0.") or host in ("127.0.0.1", "localhost"):
                continue
            if addr not in entries or ts > entries[addr]:
                entries[addr] = ts

    ordered = sorted(entries.items(), key=lambda kv: kv[1], reverse=True)
    return [{"address": addr, "last_played": ts} for addr, ts in ordered]


# ── 识别当前正在玩的服务器 ────────────────────────────────────────────────
def current_server() -> Optional[str]:
    """识别游戏当前连着的服务器地址（IP:端口）。

    Source 引擎客户端连服务器时，本地源端口固定是 27005、且远端有具体地址。
    用 netstat 查 left4dead2.exe 进程的 UDP 连接，取「本地端口 27005 且远端非空」。
    """
    try:
        # 先找 left4dead2.exe 的 PID
        completed = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq left4dead2.exe", "/FO", "CSV", "/NH"],
            capture_output=True, timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = (completed.stdout or b"").decode("utf-8", errors="replace")
        if "left4dead2.exe" not in out.lower():
            return None
        # CSV 行："left4dead2.exe","1234","Console",...
        pids = []
        for line in out.splitlines():
            cells = [c.strip().strip('"') for c in line.strip().split('","')]
            if cells and cells[0].lower() == "left4dead2.exe" and len(cells) > 1 and cells[1].isdigit():
                pids.append(cells[1])
    except Exception:
        return None

    if not pids:
        return None

    try:
        netstat = subprocess.run(
            ["netstat", "-ano"],
            capture_output=True, timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        netout = (netstat.stdout or b"").decode("utf-8", errors="replace")
    except Exception:
        return None

    pid_set = set(pids)
    best = None
    for line in netout.splitlines():
        parts = line.split()
        # UDP 行没有 State 列，只有 4 列：UDP / 本地 / 远端 / PID；
        # TCP 行才有 State（5 列）。这里只关心 UDP。
        if not parts or parts[0].upper() != "UDP":
            continue
        if len(parts) < 4:
            continue
        local = parts[1]
        remote = parts[2]
        pid = parts[3]
        if pid not in pid_set:
            continue
        # 本地源端口 27005，远端有具体 IP:端口
        if not local.endswith(f":{_CLIENT_PORT}"):
            continue
        if remote in ("*:*", "*") or remote.endswith(":*"):
            continue
        best = remote
    return best or _current_server_alt()


def _current_server_alt() -> Optional[str]:
    """备选：用 PowerShell Get-NetUDPEndpoint（netstat 被禁时兜底）。"""
    try:
        ps = (
            "Get-Process left4dead2 -ErrorAction SilentlyContinue | "
            "Select-Object -ExpandProperty Id"
        )
        pid_out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        pids = [l.strip() for l in (pid_out.stdout or b"").decode("utf-8", errors="replace").splitlines() if l.strip().isdigit()]
        if not pids:
            return None
        cmd = (
            "Get-NetUDPEndpoint -OwningProcess " + ",".join(pids) +
            " -ErrorAction SilentlyContinue | Select-Object LocalPort,RemoteAddress,RemotePort | ConvertTo-Csv -NoTypeInformation"
        )
        ep_out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", cmd],
            capture_output=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        lines = (ep_out.stdout or b"").decode("utf-8", errors="replace").splitlines()
        for ln in lines[1:]:
            cells = [c.strip().strip('"') for c in ln.split('","')]
            if len(cells) >= 3:
                lport, raddr, rport = cells[0], cells[1], cells[2]
                if lport == str(_CLIENT_PORT) and raddr and raddr not in ("0.0.0.0", "::") and rport:
                    return f"{raddr}:{rport}"
    except Exception:
        pass
    return None
