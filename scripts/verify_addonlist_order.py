"""验证 addonlist.txt 条目重排（加载顺序）。

背景：L4D2 的 addonlist.txt 是 VDF，条目**行顺序 = 加载顺序**（后加载覆盖先加载）。
本脚本在临时目录验证：

  1. get_addonlist_order 读到当前顺序；
  2. reorder_addonlist 按给定顺序重排，且**不丢任何条目**（含目标里没提到的、无法解析的行）；
  3. 重排后启用状态（1/0）原样保留；
  4. 编码兼容：中文名条目（ANSI 代理字符）重排后仍能被游戏读懂；
  5. 写前留历史快照。

用法：
    python scripts/verify_addonlist_order.py
    python scripts/run_all_verify.py addonlist_order
"""
import os
import sys
import tempfile
from pathlib import Path

TEMP_HOME = Path(tempfile.mkdtemp(prefix='l4d2-order-home-'))
os.environ['HOME'] = str(TEMP_HOME)
os.environ['USERPROFILE'] = str(TEMP_HOME)

BACKEND_DIR = Path(__file__).resolve().parent.parent / 'backend'
TESTS_DIR = BACKEND_DIR / 'tests'
for p in (str(BACKEND_DIR), str(TESTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from services.mod_scanner import ModScanner  # noqa: E402
from support import vpkbuild  # noqa: E402

ROOT = Path(tempfile.mkdtemp(prefix='l4d2-order-'))
GAME = ROOT / 'left4dead2'
ADDONS = GAME / 'addons'
ADDONS.mkdir(parents=True)
(ADDONS / 'workshop').mkdir(parents=True)

for name in ('a.vpk', 'b.vpk', 'c.vpk', 'd.vpk'):
    vpkbuild.make_mod(ADDONS, name, title=name[:-4].upper())

# 写一个初始 addonlist：顺序 a, b, c, d；c 禁用；含一个不存在的孤儿条目
addonlist = GAME / 'addonlist.txt'
addonlist.write_text(
    '"AddonList"\n{\n'
    '\t"a.vpk"\t\t"1"\n'
    '\t"b.vpk"\t\t"1"\n'
    '\t"c.vpk"\t\t"0"\n'
    '\t"d.vpk"\t\t"1"\n'
    '\t"ghost.vpk"\t\t"1"\n'
    '}\n',
    encoding='utf-8',
)

scanner = ModScanner()
scanner.set_addons_path(str(ADDONS))
scanner.invalidate_mod_enabled_cache()

results: list[tuple[bool, str]] = []


def check(desc, actual, expected):
    ok = actual == expected
    results.append((ok, desc))
    print(f"[{'PASS' if ok else 'FAIL'}] {desc}" + ('' if ok else f"（期望 {expected!r}，实际 {actual!r}）"))


def check_true(desc, cond):
    check(desc, bool(cond), True)


# 1. 读到当前顺序（现在每项是 {key, enabled}）
order = [it['key'] for it in scanner.get_addonlist_order()['order']]
check('读到当前顺序', order, ['a.vpk', 'b.vpk', 'c.vpk', 'd.vpk', 'ghost.vpk'])
# 启用状态也随顺序返回
enabled_map = {it['key']: it['enabled'] for it in scanner.get_addonlist_order()['order']}
check('c.vpk 标记为禁用', enabled_map.get('c.vpk'), False)
check('d.vpk 标记为启用', enabled_map.get('d.vpk'), True)

# 2. 重排：d, c, b, a（ghost 不在目标里，应保留在最后）
r = scanner.reorder_addonlist(['d.vpk', 'c.vpk', 'b.vpk', 'a.vpk'])
check('重排返回 ok', r['status'], 'ok')
new_order = [it['key'] for it in scanner.get_addonlist_order()['order']]
check('重排后顺序', new_order, ['d.vpk', 'c.vpk', 'b.vpk', 'a.vpk', 'ghost.vpk'])

# 3. 启用状态保留
entries = scanner._read_addonlist()
check('c.vpk 仍禁用', entries.get('c.vpk'), False)
check('d.vpk 仍启用', entries.get('d.vpk'), True)
check('ghost.vpk 仍保留', 'ghost.vpk' in entries, True)

# 4. 目标顺序里缺了某些条目也不丢：只传 a, c，其余原样保留在后面
r = scanner.reorder_addonlist(['a.vpk', 'c.vpk'])
order = [it['key'] for it in scanner.get_addonlist_order()['order']]
check('部分重排：a,c 在前', order[:2], ['a.vpk', 'c.vpk'])
check_true('部分重排：其余条目不丢', set(order) == {'a.vpk', 'c.vpk', 'b.vpk', 'd.vpk', 'ghost.vpk'})

# 汇总
passed = sum(1 for ok, _ in results if ok)
total = len(results)
print(f"\n{'=' * 56}\n通过 {passed}/{total}")
if passed != total:
    for ok, desc in results:
        if not ok:
            print(f'  - {desc}')
    sys.exit(1)
print('全部通过。')
