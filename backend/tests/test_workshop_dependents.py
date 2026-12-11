"""工坊反向依赖（被依赖）的单测。

覆盖 workshop_browse.workshop_dependents 的 children 反查，以及
/api/mods/{name}/dependents 合并自定义依赖 + 工坊 children 的行为。
不碰真实网络：monkeypatch 掉 GetDetails 调用与 api key。
"""
import pytest


def test_workshop_dependents_反查children(monkeypatch):
    from services import workshop_browse as wb

    monkeypatch.setattr(wb, 'get_api_key', lambda: 'A' * 32)
    raw = [
        {'publishedfileid': '111', 'title': 'Depends', 'preview_url': 'https://x/a.jpg', 'children': [{'publishedfileid': '999'}]},
        {'publishedfileid': '222', 'title': 'Independent', 'children': []},
        {'publishedfileid': '333', 'title': 'AlsoDepends', 'children': [{'publishedfileid': '888'}, {'publishedfileid': '999'}]},
    ]
    monkeypatch.setattr(wb, '_run_off_main', lambda fn, timeout: (False, raw))
    monkeypatch.setattr(wb, '_cache_get', lambda k: None)
    monkeypatch.setattr(wb, '_cache_put', lambda k, v: None)

    res = wb.workshop_dependents('999', ['111', '222', '333'])
    assert [r['id'] for r in res] == ['111', '333']
    assert res[0]['title'] == 'Depends'
    assert res[0]['preview_url'] == 'https://x/a.jpg'


def test_workshop_dependents_无key返回空(monkeypatch):
    from services import workshop_browse as wb
    monkeypatch.setattr(wb, 'get_api_key', lambda: '')
    assert wb.workshop_dependents('999', ['111']) == []


def test_workshop_dependents_非数字target或空候选(monkeypatch):
    from services import workshop_browse as wb
    monkeypatch.setattr(wb, 'get_api_key', lambda: 'A' * 32)
    assert wb.workshop_dependents('abc', ['111']) == []
    assert wb.workshop_dependents('999', []) == []


def test_workshop_dependents_跳过目标自身(monkeypatch):
    """目标自身即使 children 里出现了它（病态数据）也不能出现在结果里。"""
    from services import workshop_browse as wb
    monkeypatch.setattr(wb, 'get_api_key', lambda: 'A' * 32)
    raw = [
        {'publishedfileid': '999', 'title': 'Self', 'children': [{'publishedfileid': '999'}]},
        {'publishedfileid': '111', 'title': 'RealDep', 'children': [{'publishedfileid': '999'}]},
    ]
    monkeypatch.setattr(wb, '_run_off_main', lambda fn, timeout: (False, raw))
    monkeypatch.setattr(wb, '_cache_get', lambda k: None)
    monkeypatch.setattr(wb, '_cache_put', lambda k, v: None)
    res = wb.workshop_dependents('999', ['999', '111'])
    assert [r['id'] for r in res] == ['111']


def test_依赖接口合并自定义与工坊(client, monkeypatch):
    """路由应同时返回自定义依赖反向与工坊 children 反向。"""
    import app_state
    import routers.mods as mods_router
    from services import workshop_browse as wb

    monkeypatch.setattr(mods_router, 'get_mod_dependents', lambda name, aliases=None: ['custom.vpk'])

    class _FakeMod:
        def __init__(self, wid):
            self.workshop_id = wid

    monkeypatch.setattr(app_state.scanner, 'scan_mods', lambda: [_FakeMod('111'), _FakeMod('999')])
    monkeypatch.setattr(
        wb, 'workshop_dependents',
        lambda wid, cands: [{'id': '111', 'title': 'WS Dep'}],
    )

    res = client.get('/api/mods/x.vpk/dependents?workshop_id=999')
    assert res.status_code == 200
    body = res.json()
    assert body['dependents'] == ['custom.vpk']
    assert body['workshop_dependents'] == [{'id': '111', 'title': 'WS Dep'}]
    assert body['workshop_ids'] == ['111']


def test_依赖接口无workshop_id只查自定义(client, monkeypatch):
    import routers.mods as mods_router
    monkeypatch.setattr(mods_router, 'get_mod_dependents', lambda name, aliases=None: ['a.vpk'])
    res = client.get('/api/mods/x.vpk/dependents')
    body = res.json()
    assert body['dependents'] == ['a.vpk']
    assert body['workshop_dependents'] == []


def test_依赖接口补齐用户改名别名(client, monkeypatch):
    """「手动加的被依赖」存的是用户改名（_mod_title 优先改名），
    GET 反向依赖时服务端要把用户改名补进别名，否则刚加的记录查不到。"""
    import routers.mods as mods_router

    captured = {}

    def fake_dependents(name, aliases=None):
        captured['aliases'] = list(aliases or [])
        return ['owner.vpk']

    monkeypatch.setattr(mods_router, 'get_mod_display_name', lambda n: '我的改名')
    monkeypatch.setattr(mods_router, 'get_mod_dependents', fake_dependents)
    res = client.get('/api/mods/x.vpk/dependents')
    assert res.status_code == 200
    assert '我的改名' in captured['aliases']


def _patch_dep_store(monkeypatch, initial=None):
    """用内存字典替换 mods 路由里的依赖读写 + Mod 解析，隔离真实 data_store。"""
    import routers.mods as mods_router
    store = {k: list(v) for k, v in (initial or {}).items()}
    monkeypatch.setattr(mods_router, 'get_mod_dependencies', lambda n: list(store.get(n, [])))
    monkeypatch.setattr(mods_router, 'set_mod_dependencies', lambda n, deps: store.__setitem__(n, list(deps)) or store[n])
    monkeypatch.setattr(mods_router, '_find_scanned_mod', lambda n: object() if n in ('owner.vpk', 'target.vpk') else None)
    monkeypatch.setattr(mods_router, '_mod_title', lambda n: 'TargetTitle')
    monkeypatch.setattr(mods_router, '_mod_aliases', lambda n: {n, 'TargetTitle'})
    return store


def test_添加自定义被依赖(client, monkeypatch):
    store = _patch_dep_store(monkeypatch, {'owner.vpk': ['existing']})
    res = client.post('/api/mods/target.vpk/dependents', json={'owner': 'owner.vpk'})
    assert res.status_code == 200
    assert res.json()['ok'] is True
    assert 'TargetTitle' in store['owner.vpk']
    assert 'existing' in store['owner.vpk']


def test_添加被依赖_已存在不重复(client, monkeypatch):
    store = _patch_dep_store(monkeypatch, {'owner.vpk': ['TargetTitle']})
    res = client.post('/api/mods/target.vpk/dependents', json={'owner': 'owner.vpk'})
    assert res.status_code == 200
    assert res.json().get('unchanged') is True
    assert store['owner.vpk'].count('TargetTitle') == 1


def test_添加被依赖_校验(client, monkeypatch):
    _patch_dep_store(monkeypatch)
    # 缺 owner
    assert client.post('/api/mods/target.vpk/dependents', json={}).status_code == 400
    # 依赖自己
    assert client.post('/api/mods/target.vpk/dependents', json={'owner': 'target.vpk'}).status_code == 400
    # owner 不存在
    assert client.post('/api/mods/target.vpk/dependents', json={'owner': 'ghost.vpk'}).status_code == 404


def test_删除自定义被依赖(client, monkeypatch):
    store = _patch_dep_store(monkeypatch, {'owner.vpk': ['TargetTitle', 'keep']})
    res = client.delete('/api/mods/target.vpk/dependents?owner=owner.vpk')
    assert res.status_code == 200
    assert 'TargetTitle' not in store['owner.vpk']
    assert 'keep' in store['owner.vpk']
