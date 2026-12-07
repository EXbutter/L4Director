"""服务器查询（A2S_INFO / 历史读取 / 当前服务器识别）的单元测试。

不碰真实网络：monkeypatch socket 层与 subprocess，验证解析与降级。
"""
import struct

import pytest

from services import server_query


def _info_response(name="天域国度-炼狱RPG新手服#4", mapname="c10m4_mainstreet", players=7, maxp=16):
    body = b"\x11" + name.encode() + b"\x00" + mapname.encode() + b"\x00" \
        + b"left4dead2\x00" + b"Left 4 Dead 2\x00" + struct.pack("<H", 550) + bytes([players, maxp])
    return b"\xFF\xFF\xFF\xFF\x49" + body


def test_query_server_返回名字地图人数延迟(monkeypatch):
    resp = _info_response()
    calls = {"n": 0}

    class _FakeSock:
        def __init__(self, *a, **k):
            pass
        def settimeout(self, t):
            pass
        def sendto(self, data, addr):
            calls["n"] += 1
        def recvfrom(self, n):
            # 第一次调用返回挑战，第二次返回 info
            if calls["n"] == 1:
                return b"\xFF\xFF\xFF\xFF\x41" + struct.pack("<i", 1234), ("1.2.3.4", 27015)
            return resp, ("1.2.3.4", 27015)
        def close(self):
            pass

    monkeypatch.setattr(server_query.socket, "socket", _FakeSock)
    r = server_query.query_server("1.2.3.4", 27015)
    assert r["ok"] is True
    assert r["name"] == "天域国度-炼狱RPG新手服#4"
    assert r["map"] == "c10m4_mainstreet"
    assert r["players"] == 7
    assert r["max_players"] == 16
    assert isinstance(r["ping_ms"], int)


def test_query_server_超时降级(monkeypatch):
    class _FakeSock:
        def __init__(self, *a, **k):
            pass
        def settimeout(self, t):
            pass
        def sendto(self, data, addr):
            raise TimeoutError()
        def close(self):
            pass

    monkeypatch.setattr(server_query.socket, "socket", _FakeSock)
    r = server_query.query_server("1.2.3.4", 27015)
    assert r["ok"] is False
    assert r["error"]


def test_read_history_去重丢弃本地地址(monkeypatch):
    txt = (
        '"1" { "name" "43.249.194.250:27036" "address" "43.249.194.250:27036" "LastPlayed" "1733570000" }\n'
        '"2" { "name" "43.249.194.250:27036" "address" "43.249.194.250:27036" "LastPlayed" "1733570100" }\n'
        '"3" { "name" "127.0.0.1:27015" "address" "127.0.0.1:27015" "LastPlayed" "1733570200" }\n'
        '"4" { "name" "0.0.0.1:27015" "address" "0.0.0.1:27015" "LastPlayed" "1733570300" }\n'
        '"5" { "name" "114.215.183.165:27015" "address" "114.215.183.165:27015" "LastPlayed" "1733560000" }\n'
    )

    class _P:
        def __init__(self, path):
            pass
        def is_file(self):
            return True
        def read_text(self, **kw):
            return txt

    monkeypatch.setattr(server_query, "_history_paths", lambda: [_P("x")])
    h = server_query.read_history()
    addrs = [x["address"] for x in h]
    # 去重后只剩两个公网地址，按最近玩倒序
    assert addrs == ["43.249.194.250:27036", "114.215.183.165:27015"]
    # 本地/占位地址被丢弃
    assert "127.0.0.1:27015" not in addrs
    assert "0.0.0.1:27015" not in addrs


def test_current_server_从_netstat_解析(monkeypatch):
    # tasklist 输出 left4dead2.exe PID 1234
    def fake_run(cmd, **kw):
        if "tasklist" in cmd[0]:
            return type("R", (), {
                "stdout": b'"left4dead2.exe","1234","Console","1","1,000 K"\r\n',
            })()
        # netstat
        return type("R", (), {
            "stdout": (
                b"  UDP    0.0.0.0:27005          *:*                                    1234\r\n"
                b"  UDP    192.168.1.2:27005      43.249.194.250:27036                   1234\r\n"
            ),
        })()

    monkeypatch.setattr(server_query.subprocess, "run", fake_run)
    assert server_query.current_server() == "43.249.194.250:27036"


def test_current_server_无游戏(monkeypatch):
    def fake_run(cmd, **kw):
        if "tasklist" in cmd[0]:
            return type("R", (), {"stdout": b"", })()

    monkeypatch.setattr(server_query.subprocess, "run", fake_run)
    assert server_query.current_server() is None
