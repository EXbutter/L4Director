"""服务器收藏与加入端点的契约测试。"""
import pytest


def test_服务器收藏增删查(client):
    # 空列表
    assert client.get('/api/servers').json() == {'servers': []}

    # 收藏一个（带备注名）
    res = client.post('/api/servers', json={'name': '我的服务器', 'address': '192.168.1.5:27015'})
    assert res.status_code == 200
    item = res.json()['server']
    assert item['name'] == '我的服务器'
    assert item['address'] == '192.168.1.5:27015'
    assert item['id']

    # 列表可见
    assert client.get('/api/servers').json()['servers'][0]['address'] == '192.168.1.5:27015'

    # 删除
    assert client.delete(f"/api/servers/{item['id']}").json() == {'ok': True}
    assert client.get('/api/servers').json() == {'servers': []}

    # 删除不存在的 → 404
    assert client.delete('/api/servers/nope').status_code == 404


def test_服务器一键清空(client):
    client.post('/api/servers', json={'address': '1.2.3.4:27015'})
    client.post('/api/servers', json={'address': '5.6.7.8:27015'})
    assert len(client.get('/api/servers').json()['servers']) == 2

    res = client.delete('/api/servers')
    assert res.status_code == 200
    assert res.json()['removed'] == 2
    assert client.get('/api/servers').json() == {'servers': []}

    # 再清空一次 → 0
    assert client.delete('/api/servers').json()['removed'] == 0


def test_服务器地址校验(client):
    # 缺端口 → 后端允许补默认端口
    res = client.post('/api/servers', json={'address': 'example.com'})
    assert res.status_code == 200
    assert res.json()['server']['address'] == 'example.com:27015'

    # 非法端口
    assert client.post('/api/servers', json={'address': '1.2.3.4:99999'}).status_code == 400
    # 空地址
    assert client.post('/api/servers', json={'address': ''}).status_code == 400


def test_加入服务器返回深链(client):
    res = client.post('/api/servers/join', json={'address': '8.8.8.8:27015'})
    assert res.status_code == 200
    body = res.json()
    assert body['connect_url'] == 'steam://connect/8.8.8.8:27015'
    assert body['host'] == '8.8.8.8'
    assert body['port'] == 27015

    # 纯主机名补默认端口
    res2 = client.post('/api/servers/join', json={'address': 'myserver.local'})
    assert res2.json()['connect_url'] == 'steam://connect/myserver.local:27015'

    # 非法端口
    assert client.post('/api/servers/join', json={'address': '8.8.8.8:99999'}).status_code == 400
    # 空主机（只有冒号和端口）
    assert client.post('/api/servers/join', json={'address': ':27015'}).status_code == 400


def test_导入历史按地址列表(client, monkeypatch):
    """import-history 支持精确地址列表导入（去重 + 只导给定地址）。"""
    import services.server_query as sq

    def fake_history():
        return [
            {"address": "1.1.1.1:27015", "last_played": 300},
            {"address": "2.2.2.2:27015", "last_played": 200},
            {"address": "3.3.3.3:27015", "last_played": 100},
        ]

    monkeypatch.setattr(sq, "read_history", fake_history)

    # 指定地址列表：只导 1 和 3，跳过 2
    res = client.post('/api/servers/import-history', json={
        "addresses": ["1.1.1.1:27015", "3.3.3.3:27015"],
    })
    assert res.status_code == 200
    assert res.json()["imported"] == 2
    got = {s["address"] for s in client.get('/api/servers').json()['servers']}
    assert got == {"1.1.1.1:27015", "3.3.3.3:27015"}

    # 重复导入（含已收藏的 1）→ 只新增没收藏过的，且 2 仍不会被导进来
    res = client.post('/api/servers/import-history', json={
        "addresses": ["1.1.1.1:27015", "2.2.2.2:27015"],
    })
    assert res.status_code == 200
    assert res.json()["imported"] == 1
    got = {s["address"] for s in client.get('/api/servers').json()['servers']}
    assert got == {"1.1.1.1:27015", "2.2.2.2:27015", "3.3.3.3:27015"}


def test_导入历史_limit_兼容(client, monkeypatch):
    """旧的 limit 语义仍可用：按最近玩导入前 N 条。"""
    import services.server_query as sq

    def fake_history():
        return [
            {"address": "1.1.1.1:27015", "last_played": 300},
            {"address": "2.2.2.2:27015", "last_played": 200},
            {"address": "3.3.3.3:27015", "last_played": 100},
        ]

    monkeypatch.setattr(sq, "read_history", fake_history)
    res = client.post('/api/servers/import-history', json={"limit": 2})
    assert res.status_code == 200
    assert res.json()["imported"] == 2
    got = {s["address"] for s in client.get('/api/servers').json()['servers']}
    assert got == {"1.1.1.1:27015", "2.2.2.2:27015"}


def test_导入历史_limit非整数报400(client):
    """limit 传了非整数应报 400，而不是 int() 抛异常变 500。"""
    assert client.post('/api/servers/import-history', json={"limit": "abc"}).status_code == 400


def test_批量查询_返回按地址索引(client, monkeypatch):
    """query-batch 返回 {address: info}，且非法 payload 报 400。"""
    import services.server_query as sq

    monkeypatch.setattr(
        sq, "query_servers",
        lambda addrs: {a: {"ok": True, "name": f"n-{a}"} for a in addrs},
    )
    res = client.post('/api/servers/query-batch', json={
        "addresses": ["1.1.1.1:27015", "2.2.2.2:27015"],
    })
    assert res.status_code == 200
    body = res.json()["servers"]
    assert body["1.1.1.1:27015"]["name"] == "n-1.1.1.1:27015"

    # 非法 payload
    assert client.post('/api/servers/query-batch', json={}).status_code == 400
    assert client.post('/api/servers/query-batch', json={"addresses": "x"}).status_code == 400


def test_清空历史命中正确路由(client, monkeypatch):
    """DELETE /api/servers/history 必须命中清空路由，而不是被 {server_id} 吞成 404。

    这是路由顺序回归测试：`/api/servers/history` 必须注册在
    `/api/servers/{server_id}` 之前，否则字面量 history 会被当成 server_id。
    """
    import services.server_query as sq

    monkeypatch.setattr(sq, "clear_history", lambda: 1)
    res = client.delete('/api/servers/history')
    assert res.status_code == 200
    assert res.json() == {"ok": True, "cleared": 1}
