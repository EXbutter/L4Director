"""体检聚合（v1.4.0 `services/diagnostics.py`）单测。

覆盖：build_report 的结构、KPI 汇总、严重度排序、成对去重、禁用包不计冲突、
降级（未配置 addons / 无问题）、fix 的 safety 与 targets。
用 SimpleNamespace 造 ModInfo，避免依赖真实 VPK 与官方基准。
"""
import types

import pytest

import services.diagnostics as diag


def _mod(**kw):
    base = dict(
        name="m.vpk", path="C:/m.vpk", enabled=True,
        conflict_details=[], crash_risk="low", crash_with="", crash_reason="", crash_advice={},
        duplicates=[], missing_addoninfo=False, unreadable=False, unreadable_reason=None,
    )
    base.update(kw)
    return types.SimpleNamespace(**base)


class FakeScanner:
    def __init__(self, mods=None, changes=None, orphans=None, path="C:/fake/addons"):
        self._mods = mods or []
        self._changes = changes or []
        self._orphans = orphans or []
        self._path = path

    def get_addons_path(self):
        return self._path

    def scan_mods(self):
        return self._mods

    def get_pending_addonlist_changes(self):
        return self._changes

    def get_addonlist_orphans(self):
        return {"orphans": self._orphans, "total": len(self._orphans), "present": 0}


@pytest.fixture(autouse=True)
def _baseline_ok(monkeypatch):
    """默认把官方基准当作可用，避免污染测试的真实 FS 探测。"""
    monkeypatch.setattr(
        diag, "official_baseline_status",
        lambda p: {"available": True, "reason": "ok", "message": ""},
    )


def _issue_ids(report):
    return [i["id"] for i in report["issues"]]


def _issue(report, iid):
    return next(i for i in report["issues"] if i["id"] == iid)


def test_未配置addons_只给一条提示():
    r = diag.build_report(FakeScanner(path=None))
    assert r["addons_configured"] is False
    assert r["kpi"]["mods_total"] == 0
    assert _issue_ids(r) == ["no_addons"]
    assert r["summary"] == {"critical": 0, "warning": 0, "info": 1}


def test_无问题_全绿():
    r = diag.build_report(FakeScanner(mods=[_mod(name="ok.vpk")]))
    assert r["addons_configured"] is True
    assert r["kpi"]["mods_total"] == 1
    assert r["kpi"]["mods_enabled"] == 1
    assert all(v == 0 for k, v in r["kpi"].items() if k not in ("mods_total", "mods_enabled"))
    assert r["issues"] == []
    assert r["summary"] == {"critical": 0, "warning": 0, "info": 0}


def test_聚合各类问题_并按严重度排序():
    a = _mod(
        name="a.vpk", path="C:/a.vpk",
        conflict_details=[{"severity": "hard", "other": "b.vpk", "risk": "high",
                           "reason": "x", "advice": {"action": "disable", "target": "a.vpk"}}],
        duplicates=[{"name": "a2.vpk", "path": "C:/a2.vpk", "kind": "content"}],
        missing_addoninfo=True,
    )
    b = _mod(
        name="b.vpk", path="C:/b.vpk",
        conflict_details=[{"severity": "hard", "other": "a.vpk", "risk": "high",
                           "reason": "x", "advice": {"action": "disable", "target": "b.vpk"}}],
        crash_risk="high", crash_with="a.vpk", crash_reason="缺 vtx",
        crash_advice={"action": "disable", "target": "b.vpk"},
    )
    r = diag.build_report(FakeScanner(
        mods=[a, b],
        changes=[{"name": "a.vpk", "enabled": False}],
        orphans=["ghost.vpk"],
    ))

    kpi = r["kpi"]
    assert kpi["mods_total"] == 2 and kpi["mods_enabled"] == 2
    assert kpi["hard_conflict"] == 1          # a/b 成对去重，只算 1
    assert kpi["crash_risk"] == 1
    assert kpi["duplicates"] == 1
    assert kpi["missing_addoninfo"] == 1
    assert kpi["unreadable"] == 0
    assert kpi["addonlist_drift"] == 1
    assert kpi["addonlist_orphans"] == 1

    ids = _issue_ids(r)
    # critical 在前、info 在后
    assert ids.index("hard_conflict") < ids.index("duplicates")
    assert ids.index("crash_risk") < ids.index("addonlist_orphans")
    sev_order = [{"critical": 0, "warning": 1, "info": 2}[i["severity"]] for i in r["issues"]]
    assert sev_order == sorted(sev_order), "issues 必须按严重度排序"

    hc = _issue(r, "hard_conflict")
    assert hc["severity"] == "critical"
    assert hc["fix"]["safety"] == "safe"
    assert hc["fix"]["action"] == "disable"
    # 一对冲突只取一条建议禁用目标（按对去重后保留首个），避免同时禁用双方
    assert hc["fix"]["targets"] == ["a.vpk"]

    dup = _issue(r, "duplicates")
    assert dup["fix"] is None, "重复安装不应提供一键删除"

    orp = _issue(r, "addonlist_orphans")
    assert orp["fix"]["action"] == "clean_orphans"
    assert orp["fix"]["safety"] == "safe"

    assert r["summary"]["critical"] >= 2


def test_禁用的mod不计冲突():
    a = _mod(name="a.vpk", enabled=False,
             conflict_details=[{"severity": "hard", "other": "b.vpk", "risk": "high",
                                "reason": "x", "advice": {}}])
    b = _mod(name="b.vpk", enabled=True)
    r = diag.build_report(FakeScanner(mods=[a, b]))
    assert r["kpi"]["hard_conflict"] == 0
    assert "hard_conflict" not in _issue_ids(r)


def test_items_超上限时截断并标记():
    mods = [_mod(name=f"m{i}.vpk", path=f"C:/m{i}.vpk", missing_addoninfo=True) for i in range(60)]
    r = diag.build_report(FakeScanner(mods=mods))
    issue = _issue(r, "missing_addoninfo")
    assert issue["count"] == 60
    assert len(issue["items"]) == diag._ITEM_LIMIT
    assert issue["items_truncated"] is True
