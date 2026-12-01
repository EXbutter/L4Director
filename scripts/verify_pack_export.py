"""验证整合包导出（v1.4.0 流式改造）。

重点覆盖两件事：
  1. **导出结果仍然是合法 ZIP**，且 `_name_map.json` 契约不变（导入端依赖它）；
  2. **ZIP_STORED 不压缩** —— 导出慢的主因是给 VPK（本身已压缩）再 deflate 一遍，
     改成存储后压缩方法应为 0（ZIP_STORED），且解出的字节与源文件逐字节一致；
  3. 新增 `X-Export-Total-Bytes` 响应头，主进程据此算进度。

用法：
    python scripts/verify_pack_export.py
    python scripts/run_all_verify.py pack_export
"""
import io
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

# ── 必须在 import 后端模块之前重定向 HOME（模块级路径在 import 时求值）──
TEMP_HOME = Path(tempfile.mkdtemp(prefix='l4d2-packexport-home-'))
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
from services.mod_scanner import ModScanner  # noqa: E402
from support import vpkbuild  # noqa: E402

ROOT = Path(tempfile.mkdtemp(prefix='l4d2-packexport-'))
GAME_DIR = ROOT / 'left4dead2'
ADDONS_DIR = GAME_DIR / 'addons'
ADDONS_DIR.mkdir(parents=True)
(ADDONS_DIR / 'workshop').mkdir(parents=True)

vpkbuild.make_mod(ADDONS_DIR, 'a.vpk', title='Alpha')
vpkbuild.make_mod(ADDONS_DIR, 'b.vpk', title='Beta')

scanner = ModScanner()
scanner.set_addons_path(str(ADDONS_DIR))
scanner.invalidate_mod_enabled_cache()
app_state.scanner = scanner
client = TestClient(backend_main.create_app())

results: list[tuple[bool, str]] = []


def check(desc: str, actual, expected):
    ok = actual == expected
    results.append((ok, desc))
    print(f"[{'PASS' if ok else 'FAIL'}] {desc}" + ('' if ok else f"（期望 {expected!r}，实际 {actual!r}）"))


def check_true(desc: str, cond: bool):
    check(desc, bool(cond), True)


# ── 1. 导出成功 + 响应头 ──────────────────────────────────────────────────
res = client.post('/api/packs/export', json={'packName': '测试包', 'modNames': ['a.vpk', 'b.vpk']})
check('导出返回 200', res.status_code, 200)
check('Content-Type 是 zip', res.headers.get('content-type'), 'application/zip')
check('X-Export-Files-Added == 2', res.headers.get('x-export-files-added'), '2')
check('X-Export-Files-Missing 为空', json.loads(res.headers.get('x-export-files-missing', '[]')), [])
check_true('带 X-Export-Total-Bytes 响应头', int(res.headers.get('x-export-total-bytes', '0')) > 0)

# ── 2. 结果是合法 ZIP，且契约不变 ─────────────────────────────────────────
blob = res.content
check_true('响应体非空', len(blob) > 0)
zf = zipfile.ZipFile(io.BytesIO(blob))
names = sorted(zf.namelist())
check('包含 _name_map.json', '_name_map.json' in names, True)
check('成员为 mod_1/mod_2 与缩略图位', [n for n in names if n.startswith('mod_')], ['mod_1.vpk', 'mod_2.vpk'])

name_map = json.loads(zf.read('_name_map.json').decode('utf-8'))
check('name_map 往返原文件名', name_map.get('mod_1.vpk'), 'a.vpk')
check('name_map 往返原文件名(2)', name_map.get('mod_2.vpk'), 'b.vpk')

# ── 3. 不压缩（导出慢的主因）─────────────────────────────────────────────
for info in zf.infolist():
    if info.filename.startswith('mod_'):
        check(f'{info.filename} 使用 ZIP_STORED（compress_type=0）', info.compress_type, zipfile.ZIP_STORED)

src = (ADDONS_DIR / 'a.vpk').read_bytes()
check('解出的内容与源文件逐字节一致', zf.read('mod_1.vpk'), src)
check_true('存储模式下大小与源一致', zf.getinfo('mod_1.vpk').file_size == len(src))

# ── 4. 空包 / 全缺失的报错 ────────────────────────────────────────────────
res = client.post('/api/packs/export', json={'packName': '空包', 'modNames': []})
check('空包返回 400', res.status_code, 400)
res = client.post('/api/packs/export', json={'packName': '缺失包', 'modNames': ['nope.vpk']})
check('全部找不到时返回 400', res.status_code, 400)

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
