"""验证 VPK 版本 2 检测：L4D2 引擎不支持 v2，扫描时标记为 unreadable 并给出明确原因。

用 vpk 库的 NewVPK（从目录读文件树 → save 生成 version=2 的 VPK）。
不碰真实网络。
"""
import os
import sys
import tempfile
from pathlib import Path

TEMP_HOME = Path(tempfile.mkdtemp(prefix='l4d2-vpk2-home-'))
os.environ['HOME'] = str(TEMP_HOME)
os.environ['USERPROFILE'] = str(TEMP_HOME)

BACKEND_DIR = Path(__file__).resolve().parent.parent / 'backend'
TESTS_DIR = BACKEND_DIR / 'tests'
for p in (str(BACKEND_DIR), str(TESTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import vpk as vpk_lib  # noqa: E402
from services.mod_scanner import ModScanner, open_vpk, invalidate_scan_cache  # noqa: E402

results: list[tuple[bool, str]] = []


def check(desc, actual, expected):
    ok = actual == expected
    results.append((ok, desc))
    print(f"[{'PASS' if ok else 'FAIL'}] {desc}" + ('' if ok else f"（期望 {expected!r}，实际 {actual!r}）"))


def check_true(desc, cond):
    check(desc, bool(cond), True)


# 造一个 v2 包：先建目录（含 addoninfo.txt），再用 NewVPK 生成 version=2
ROOT = Path(tempfile.mkdtemp(prefix='l4d2-vpk2-'))
GAME = ROOT / 'left4dead2'
ADDONS = GAME / 'addons'
ADDONS.mkdir(parents=True)

src_dir = ROOT / 'src'
src_dir.mkdir()
(src_dir / 'addoninfo.txt').write_text(
    '"AddonInfo"\n{\n\t"addontitle" "V2 Test"\n}\n', encoding='utf-8'
)
v2_path = ADDONS / '2503979832.vpk'
vpk_lib.NewVPK(str(src_dir)).save(str(v2_path))

# 确认版本确实是 2
check('构造的是 v2 包', open_vpk(v2_path, read_header_only=True).version, 2)

scanner = ModScanner()
scanner.set_addons_path(str(ADDONS))
scanner.invalidate_mod_enabled_cache()
invalidate_scan_cache()

mods = scanner.scan_mods()
v2_mod = next((m for m in mods if m.name == '2503979832.vpk'), None)
check_true('v2 包仍在列表里', v2_mod is not None)
check('v2 包标记为 unreadable', v2_mod.unreadable, True)
check_true('错误原因里提到 v2', bool(v2_mod.unreadable_reason) and '版本 2' in v2_mod.unreadable_reason)
check('v2 包带 vpk_version=2', v2_mod.vpk_version, 2)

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
