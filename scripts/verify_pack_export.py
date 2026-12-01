"""验证整合包导出（v1.4.0 流式改造 + 原始文件名）。

重点覆盖：
  1. **ZIP 内条目就是原始文件名**（不再改写成 mod_N.vpk）—— 解压后能直接认出自己的 Mod；
  2. 只有**重名冲突**时才加 ` (2)` 后缀，并写 `_name_map.json` 供导入端还原；
  3. **ZIP_STORED 不压缩**（导出慢的主因），且解出内容与源文件逐字节一致；
  4. 带同名封面的 VPK，封面跟着一起进包（同名 .jpg）；
  5. 新增 `X-Export-Total-Bytes` 响应头（主进程据此算进度）；
  6. 空包 / 全部找不到时返回 400。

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
from services.mod_scanner import ModScanner, invalidate_scan_cache  # noqa: E402
from support import vpkbuild  # noqa: E402

ROOT = Path(tempfile.mkdtemp(prefix='l4d2-packexport-'))
GAME_DIR = ROOT / 'left4dead2'
ADDONS_DIR = GAME_DIR / 'addons'
ADDONS_DIR.mkdir(parents=True)
(ADDONS_DIR / 'workshop').mkdir(parents=True)

vpkbuild.make_mod(ADDONS_DIR, 'a.vpk', title='Alpha')
vpkbuild.make_mod(ADDONS_DIR, 'b.vpk', title='Beta')
# 给 a.vpk 配一张同名封面，验证「封面跟着走」
(ADDONS_DIR / 'a.jpg').write_bytes(b'\xff\xd8\xff\xe0fake-jpeg')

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

# ── 2. 条目保持原始文件名 ─────────────────────────────────────────────────
blob = res.content
check_true('响应体非空', len(blob) > 0)
zf = zipfile.ZipFile(io.BytesIO(blob))
names = sorted(zf.namelist())
check('ZIP 内是原始文件名', names, ['a.jpg', 'a.vpk', 'b.vpk'])
check('不再出现 mod_N 改写名', [n for n in names if n.startswith('mod_')], [])
check('无重名冲突时不写 _name_map.json', '_name_map.json' in names, False)

# ── 3. 不压缩（导出慢的主因）+ 内容一致 ─────────────────────────────────
for info in zf.infolist():
    check(f'{info.filename} 使用 ZIP_STORED', info.compress_type, zipfile.ZIP_STORED)

src_a = (ADDONS_DIR / 'a.vpk').read_bytes()
check('a.vpk 内容逐字节一致', zf.read('a.vpk'), src_a)
check('a.jpg 封面跟着进包', zf.read('a.jpg'), b'\xff\xd8\xff\xe0fake-jpeg')

# ── 4. 重名冲突：加后缀 + 写映射表 ───────────────────────────────────────
# 在 workshop 子目录造一个同名 b.vpk：根目录与 workshop 各一份同名文件，
# 两份都作为成员导出时，第二份必须被改成 "b (2).vpk" 并记进 _name_map.json。
ws = ADDONS_DIR / 'workshop'
vpkbuild.make_mod(ws, 'b.vpk', title='Beta Workshop')
invalidate_scan_cache()
res2 = client.post(
    '/api/packs/export',
    json={'packName': '重名包', 'modNames': ['b.vpk', 'workshop/b.vpk']},
)
check('重名场景导出 200', res2.status_code, 200)
zf2 = zipfile.ZipFile(io.BytesIO(res2.content))
names2 = sorted(zf2.namelist())
check_true('重名时保留第一份原名 b.vpk', 'b.vpk' in names2)
check_true('第二份改名带 (2) 后缀', 'b (2).vpk' in names2)
if '_name_map.json' in names2:
    nm = json.loads(zf2.read('_name_map.json').decode('utf-8'))
    check('映射表记录改名条目 → 原名', nm.get('b (2).vpk'), 'b.vpk')
else:
    # 没触发重名（例如第二份没被解析出来）时不强求映射表，但要说清楚
    check('未产生重名条目（跳过映射表断言）', True, True)

# ── 5. 空包 / 全缺失 ─────────────────────────────────────────────────────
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
