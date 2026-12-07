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
