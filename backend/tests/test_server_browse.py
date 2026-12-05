"""服务器大厅浏览（Steam 主服务器 + A2S_INFO）的单元测试。

不碰真实网络：monkeypatch socket 层的 _query_master / _challenge / _info，
验证解析、排序、缓存与降级。
"""
import struct

import pytest

from services import server_browse as sb


def test_主服务器响应解析():
    # 伪造主服务器响应：FF FF FF FF 66 0A 头 + 两条 IP:port（IP 大端，端口小端）
    payload = b"\xFF\xFF\xFF\xFF\x66\x0A"
    for ip, port in [("192.168.1.2", 27015), ("10.0.0.5", 27016)]:
        payload += bytes(int(x) for x in ip.split("."))
        payload += struct.pack("<H", port)

    class _FakeSock:
        def __init__(self, *a, **k):
            pass
        def settimeout(self, t):
            pass
        def sendto(self, data, addr):
            pass
        def recvfrom(self, n):
            return payload, ("1.2.3.4", 27011)
        def close(self):
            pass

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(sb.socket, "socket", _FakeSock)
    try:
        ips = sb._query_master()
    finally:
        monkeypatch.undo()

    assert ips == [("192.168.1.2", 27015), ("10.0.0.5", 27016)]


def test_A2S_INFO解析():
    # 构造 A2S_INFO 响应：FF FF FF FF 49 + protocol(0x11) + 字段
    name = "8 slots lobbies fixed".encode()
    mapname = "c1m1_hotel".encode()
    gamedir = "left4dead2".encode()
    gamedesc = "Left 4 Dead 2".encode()
    body = b"\x11" + name + b"\x00" + mapname + b"\x00" + gamedir + b"\x00" + gamedesc + b"\x00"
    body += struct.pack("<H", 550)  # appid
    body += bytes([7, 8])  # players=7, max=8
    resp = b"\xFF\xFF\xFF\xFF\x49" + body

    class _FakeSock:
        def __init__(self, *a, **k):
            pass
        def settimeout(self, t):
            pass
        def sendto(self, data, addr):
            pass
        def recvfrom(self, n):
            return resp, ("1.2.3.4", 27015)
        def close(self):
            pass

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(sb.socket, "socket", _FakeSock)
    try:
        info = sb._info("1.2.3.4", 27015, 123456)
    finally:
        monkeypatch.undo()

    assert info == {
        "name": "8 slots lobbies fixed",
        "map": "c1m1_hotel",
        "players": 7,
        "max_players": 8,
    }


def test_browse_降级到空列表_带说明(monkeypatch):
    # 主服务器解析失败 → 返回空 + note，不抛异常
    def _fail():
        raise sb.ServerQueryError("Steam 主服务器响应超时。请确认网络/加速器后重试。")

    monkeypatch.setattr(sb, "_query_master", _fail)
    monkeypatch.setattr(sb, "_cache", {"at": 0.0, "servers": []})

    result = sb.browse_servers(force=True)
    assert result["servers"] == []
    assert result["note"]


def test_browse_命中缓存(monkeypatch):
    cached = [{"name": "A", "address": "1.2.3.4:27015", "players": 8, "max_players": 8, "map": "c1m1"}]
    monkeypatch.setattr(sb, "_cache", {"at": __import__("time").time(), "servers": cached})

    result = sb.browse_servers(force=False)
    assert result["cached"] is True
    assert result["servers"] == cached
