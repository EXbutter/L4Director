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


def test_query_servers_批量查询(monkeypatch):
    def fake_query(host, port, timeout=None):
        return {"ok": True, "host": host, "port": port, "name": f"srv-{host}"}

    monkeypatch.setattr(server_query, "query_server", fake_query)
    r = server_query.query_servers(["1.1.1.1:27015", "2.2.2.2:27015"])
    assert set(r) == {"1.1.1.1:27015", "2.2.2.2:27015"}
    assert r["1.1.1.1:27015"]["name"] == "srv-1.1.1.1"


def test_query_servers_跳过非法地址(monkeypatch):
    seen = []

    def fake_query(host, port, timeout=None):
        seen.append(host)
        return {"ok": True, "host": host, "port": port}

    monkeypatch.setattr(server_query, "query_server", fake_query)
    r = server_query.query_servers(["", "1.1.1.1:27015", "no-port", "9.9.9.9:99999"])
    assert list(r) == ["1.1.1.1:27015"]
    assert seen == ["1.1.1.1"]


def test_read_history_过滤清空点之前(monkeypatch, tmp_path):
    """清空时间点之前的历史被过滤，之后的保留。"""
    p = tmp_path / "serverbrowser_hist.vdf"
    p.write_text(
        '"Filters"\n{\n\t"history"\n\t{\n'
        '\t\t"1" { "name" "1.1.1.1:27015" "address" "1.1.1.1:27015" "LastPlayed" "100" }\n'
        '\t\t"2" { "name" "2.2.2.2:27015" "address" "2.2.2.2:27015" "LastPlayed" "300" }\n'
        '\t}\n}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(server_query, "_history_paths", lambda: [p])
    monkeypatch.setattr(server_query, "get_cleared_at", lambda: 200)
    h = server_query.read_history()
    addrs = [x["address"] for x in h]
    # 只有 300 > 200 的保留
    assert addrs == ["2.2.2.2:27015"]


def test_read_history_无清空点返回全部(monkeypatch, tmp_path):
    p = tmp_path / "serverbrowser_hist.vdf"
    p.write_text(
        '"Filters"\n{\n\t"history"\n\t{\n'
        '\t\t"1" { "name" "1.1.1.1:27015" "address" "1.1.1.1:27015" "LastPlayed" "100" }\n'
        '\t}\n}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(server_query, "_history_paths", lambda: [p])
    monkeypatch.setattr(server_query, "get_cleared_at", lambda: 0)
    assert [x["address"] for x in server_query.read_history()] == ["1.1.1.1:27015"]


def test_clear_history_只记录时间点不写_steam(monkeypatch, tmp_path):
    """清空历史只改软件自己的状态文件，Steam vdf 原样不动。"""
    p = tmp_path / "serverbrowser_hist.vdf"
    original = '"Filters"\n{\n\t"history"\n\t{\n\t\t"1" { "name" "1.1.1.1:27015" "address" "1.1.1.1:27015" "LastPlayed" "100" }\n\t}\n}\n'
    p.write_text(original, encoding="utf-8")
    monkeypatch.setattr(server_query, "_history_paths", lambda: [p])

    marked = {"v": 0}

    def fake_get():
        return marked["v"]

    def fake_mark(ts):
        marked["v"] = ts

    monkeypatch.setattr(server_query, "get_cleared_at", fake_get)
    monkeypatch.setattr(server_query, "mark_cleared", fake_mark)

    assert server_query.clear_history() == 1
    # Steam 文件没被写
    assert p.read_text(encoding="utf-8") == original
    # 清空点已记录
    assert marked["v"] > 0


def test_clear_history_无历史返回0(monkeypatch):
    """没有可见历史时清空应返回 0（不是永远返回 1）。"""
    monkeypatch.setattr(server_query, "_history_paths", lambda: [])
    monkeypatch.setattr(server_query, "get_cleared_at", lambda: 0)
    marked = {"v": 0}
    monkeypatch.setattr(server_query, "mark_cleared", lambda ts: marked.__setitem__("v", ts))
    assert server_query.clear_history() == 0
    assert marked["v"] > 0
