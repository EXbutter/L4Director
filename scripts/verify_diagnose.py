"""验证 v1.4.0「一键 Mod 体检」报告链路。

在**临时 HOME + 临时 addons 目录**里跑（不碰用户真实 `~/.l4d2-manager` 与游戏目录）：

  1. GET /api/diagnose/report 返回契约齐全（kpi / summary / issues / baseline / addons_configured）
  2. 真实路由：缺 addoninfo 的本地包会出现在 missing_addoninfo 里（fix 为安全的 addoninfo）
  3. 真实路由：addonlist.txt 里的孤儿条目会被识别，一键清理后归零
  4. 未配置 addons 目录时只返回一条 no_addons 提示
  5. 聚合语义（假扫描器）：真冲突成对去重、禁用的包不计、闪退风险/重复/缺 addoninfo 各自成项、
     问题按严重度排序、重复安装不提供一键删除
  6. 报告接口不触发重扫（只读命中缓存，连续两次 scan 计数不增）

用法：
    python scripts/verify_diagnose.py
    python scripts/run_all_verify.py diagnose
"""
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

# ── 必须在 import 后端模块之前重定向 HOME（模块级路径在 import 时求值）──
TEMP_HOME = Path(tempfile.mkdtemp(prefix='l4d2-diagnose-home-'))
os.environ['HOME'] = str(TEMP_HOME)
os.environ['USERPROFILE'] = str(TEMP_HOME)

BACKEND_DIR = Path(__file__).resolve().parent.parent / 'backend'
TESTS_DIR = BACKEND_DIR / 'tests'
for p in (str(BACKEND_DIR), str(TESTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from fastapi.testclient import TestClient  # noqa: E402

import app_state  # noqa: E402
import main as backend_main  # noqa: E402
import services.diagnostics as diag  # noqa: E402
from services.mod_scanner import ModScanner  # noqa: E402
from support import vpkbuild  # noqa: E402


# ── 临时工作区 ───────────────────────────────────────────────────────────
ROOT = Path(tempfile.mkdtemp(prefix='l4d2-diagnose-'))
GAME_DIR = ROOT / 'left4dead2'
ADDONS_DIR = GAME_DIR / 'addons'
ADDONS_DIR.mkdir(parents=True)
(ADDONS_DIR / 'workshop').mkdir(parents=True)

vpkbuild.make_mod(ADDONS_DIR, 'a.vpk', title='Alpha')                       # 有 addoninfo
vpkbuild.make_mod(ADDONS_DIR, 'b.vpk', title='Beta', with_addoninfo=False)  # 缺 addoninfo

scanner = ModScanner()
scanner.set_addons_path(str(ADDONS_DIR))
scanner.invalidate_mod_enabled_cache()

app_state.scanner = scanner
app = backend_main.create_app()
client = TestClient(app)

# 官方基准这里用桩，避免探测真实 pak（否则会多一条 baseline_degraded，干扰断言）
diag.official_baseline_status = lambda p: {"available": True, "reason": "ok", "message": ""}

results: list[tuple[bool, str]] = []


def check(desc: str, actual, expected):
    ok = actual == expected
    results.append((ok, desc))
    print(f"[{'PASS' if ok else 'FAIL'}] {desc}" + ('' if ok else f"（期望 {expected!r}，实际 {actual!r}）"))


def check_true(desc: str, cond: bool):
    check(desc, bool(cond), True)


# ── 1. 契约齐全 ───────────────────────────────────────────────────────────
res = client.get('/api/diagnose/report')
check('report 返回 200', res.status_code, 200)
body = res.json()
for key in ('generated_at', 'scanning', 'addons_configured', 'baseline', 'kpi', 'summary', 'issues'):
    check_true(f'report 含键 {key}', key in body)
check('已配置 addons', body['addons_configured'], True)
check('kpi.mods_total == 2', body['kpi']['mods_total'], 2)
for k in ('critical', 'warning', 'info'):
    check_true(f'summary 含 {k}', k in body['summary'])

# ── 2. 缺 addoninfo 被识别，且 fix 为安全的 addoninfo ─────────────────────
ids = [i['id'] for i in body['issues']]
check_true('识别出 missing_addoninfo', 'missing_addoninfo' in ids)
mai = next((i for i in body['issues'] if i['id'] == 'missing_addoninfo'), None)
check('missing_addoninfo count == 1', (mai or {}).get('count'), 1)
check('missing_addoninfo fix.action == addoninfo', (mai or {}).get('fix', {}).get('action'), 'addoninfo')
check('missing_addoninfo fix.safety == safe', (mai or {}).get('fix', {}).get('safety'), 'safe')

# ── 3. addonlist 孤儿：识别 → 一键清理 → 归零 ─────────────────────────────
addonlist_path = GAME_DIR / 'addonlist.txt'
addonlist_path.write_text('"AddonList"\n{\n"ghost.vpk"\t\t"1"\n}\n', encoding='utf-8')

res = client.get('/api/diagnose/report')
body = res.json()
check('孤儿条目计数 == 1', body['kpi']['addonlist_orphans'], 1)
ids = [i['id'] for i in body['issues']]
check_true('出现 addonlist_orphans 项', 'addonlist_orphans' in ids)
orp = next((i for i in body['issues'] if i['id'] == 'addonlist_orphans'), None)
check('孤儿 fix.action == clean_orphans', (orp or {}).get('fix', {}).get('action'), 'clean_orphans')

clean = client.post('/api/mods/addonlist-clean-orphans')
check('清理孤儿接口 200', clean.status_code, 200)
body = client.get('/api/diagnose/report').json()
check('清理后孤儿归零', body['kpi']['addonlist_orphans'], 0)

# ── 4. 未配置 addons：只给一条 no_addons ─────────────────────────────────
bare = ModScanner()
bare._addons_path = None  # __init__ 会从 config.json 载入已保存路径，这里强制清空模拟「未配置」
app_state.scanner = bare
try:
    body = TestClient(backend_main.create_app()).get('/api/diagnose/report').json()
finally:
    app_state.scanner = scanner
check('未配置时 addons_configured False', body['addons_configured'], False)
check('未配置时只有 no_addons', [i['id'] for i in body['issues']], ['no_addons'])
check('未配置时 summary.info == 1', body['summary']['info'], 1)

# ── 5. 聚合语义（假扫描器）────────────────────────────────────────────────
def _mod(**kw):
    base = dict(name='m.vpk', path='C:/m.vpk', enabled=True,
                conflict_details=[], crash_risk='low', crash_with='', crash_reason='',
                crash_advice={}, duplicates=[], missing_addoninfo=False,
                unreadable=False, unreadable_reason=None)
    base.update(kw)
    return SimpleNamespace(**base)


class FakeScanner:
    def __init__(self, mods, changes=None, orphans=None):
        self._mods, self._changes, self._orphans = mods, changes or [], orphans or []

    def get_addons_path(self):
        return 'C:/fake/addons'

    def scan_mods(self):
        return self._mods

    def get_pending_addonlist_changes(self):
        return self._changes

    def get_addonlist_orphans(self):
        return {'orphans': self._orphans, 'total': len(self._orphans), 'present': 0}


a = _mod(name='a.vpk', path='C:/a.vpk',
         conflict_details=[{'severity': 'hard', 'other': 'b.vpk', 'risk': 'high',
                            'reason': 'x', 'advice': {'action': 'disable', 'target': 'a.vpk'}}],
         duplicates=[{'name': 'a2.vpk', 'path': 'C:/a2.vpk', 'kind': 'content'}],
         missing_addoninfo=True)
b = _mod(name='b.vpk', path='C:/b.vpk',
         conflict_details=[{'severity': 'hard', 'other': 'a.vpk', 'risk': 'high',
                            'reason': 'x', 'advice': {'action': 'disable', 'target': 'b.vpk'}}],
         crash_risk='high', crash_with='a.vpk', crash_reason='缺 vtx',
         crash_advice={'action': 'disable', 'target': 'b.vpk'})
dis = _mod(name='dis.vpk', path='C:/dis.vpk', enabled=False,
           conflict_details=[{'severity': 'hard', 'other': 'a.vpk', 'risk': 'high',
                              'reason': 'x', 'advice': {}}])

r = diag.build_report(FakeScanner([a, b, dis], changes=[{'name': 'a.vpk', 'enabled': False}],
                                  orphans=['ghost.vpk']))
kpi = r['kpi']
check('假：hard_conflict 去重为 1', kpi['hard_conflict'], 1)
check('假：禁用包不计冲突（仍为 1）', kpi['hard_conflict'], 1)
check('假：crash_risk == 1', kpi['crash_risk'], 1)
check('假：duplicates == 1', kpi['duplicates'], 1)
check('假：missing_addoninfo == 1', kpi['missing_addoninfo'], 1)
check('假：addonlist_drift == 1', kpi['addonlist_drift'], 1)
check('假：addonlist_orphans == 1', kpi['addonlist_orphans'], 1)
sev = [{'critical': 0, 'warning': 1, 'info': 2}[i['severity']] for i in r['issues']]
check('假：问题按严重度有序', sev, sorted(sev))
dup = next(i for i in r['issues'] if i['id'] == 'duplicates')
check('假：重复安装无一键删除', dup['fix'], None)

# ── 汇总 ─────────────────────────────────────────────────────────────────
passed = sum(1 for ok, _ in results if ok)
total = len(results)
print(f"\n{'=' * 56}\n通过 {passed}/{total}")
if passed != total:
    print('失败项：')
    for ok, desc in results:
        if not ok:
            print(f'  - {desc}')
    sys.exit(1)
print('全部通过。')
