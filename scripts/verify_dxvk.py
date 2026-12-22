"""验证 DXVK 一键安装（v1.4.0 工具侧边栏）。

在**临时 HOME + 临时游戏目录**里跑，不碰用户真实游戏 / 不碰真实网络：

  1. 用一个本地构造的 tar.gz 作为 `L4D2_DXVK_URL`，验证下载→解压→安装→版本标记；
  2. 安装前把目标目录里已存在的同名 DLL 备份，卸载时**从备份还原**（不删用户文件）；
  3. 卸载后清除版本标记、状态回到「未安装」；
  4. 找不到游戏目录时 install 返回明确错误；
  5. 解压只取 x32 下的 DLL，拒绝超大条目 / 绝对路径（安全面）。

用法：
    python scripts/verify_dxvk.py
    python scripts/run_all_verify.py dxvk
"""
import io
import os
import sys
import tarfile
import tempfile
import time
from pathlib import Path

# ── 必须在 import 后端模块之前重定向 HOME（模块级路径在 import 时求值）──
TEMP_HOME = Path(tempfile.mkdtemp(prefix='l4d2-dxvk-home-'))
os.environ['HOME'] = str(TEMP_HOME)
os.environ['USERPROFILE'] = str(TEMP_HOME)

BACKEND_DIR = Path(__file__).resolve().parent.parent / 'backend'
TESTS_DIR = BACKEND_DIR / 'tests'
for p in (str(BACKEND_DIR), str(TESTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from services import dxvk  # noqa: E402

results: list[tuple[bool, str]] = []


def check(desc: str, actual, expected):
    ok = actual == expected
    results.append((ok, desc))
    print(f"[{'PASS' if ok else 'FAIL'}] {desc}" + ('' if ok else f"（期望 {expected!r}，实际 {actual!r}）"))


def check_true(desc: str, cond: bool):
    check(desc, bool(cond), True)


# ── 造一个假的游戏目录 + 假 DXVK 包 ──────────────────────────────────────
ROOT = Path(tempfile.mkdtemp(prefix='l4d2-dxvk-game-'))
GAME = ROOT / 'Left 4 Dead 2'
# DXVK 落点 = 游戏根目录（与 left4dead2.exe 同级），不是 left4dead2/bin
GAME.mkdir(parents=True)
(GAME / 'left4dead2.exe').write_bytes(b'fake-exe')

# 游戏根目录里放一个「用户原有」的 d3d9.dll，安装时应被备份、卸载应还原。
# 体积做 ≥2MB：真实 DXVK 的 d3d9.dll 有 4~8MB，而本软件用「体积像不像 DXVK」
# 来判断「用户手动装过 DXVK 但没有版本标记」的情况。太小的假文件会被正确判成
# 「不是 DXVK」，那样这条用例就测不到目标行为了。
orig_d3d9 = b'ORIGINAL_D3D9' + b'\0' * (2 * 1024 * 1024)
(GAME / 'd3d9.dll').write_bytes(orig_d3d9)

# 构造一个合法的 tar.gz，只含 x32 下的 DLL（再夹一个无关文件与一个 x64 文件）
def make_fake_archive(path: Path):
    with tarfile.open(path, 'w:gz') as tf:
        def add(name, data):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        add('dxvk-2.4/x32/d3d9.dll', b'DXVK_D3D9')
        add('dxvk-2.4/x32/dxgi.dll', b'DXVK_DXGI')
        add('dxvk-2.4/x32/d3d11.dll', b'DXVK_D3D11')
        add('dxvk-2.4/x32/d3d10core.dll', b'DXVK_D3D10CORE')
        add('dxvk-2.4/x64/d3d9.dll', b'IGNORED_X64')
        add('dxvk-2.4/setup_dxvk.sh', b'#!/bin/sh\necho no')

archive = ROOT / 'dxvk-fake.tar.gz'
make_fake_archive(archive)

# 把游戏目录指到临时目录，下载源指到本地 tar.gz（file:// 或直接用 urllib 可读的路径）
os.environ['L4D2_GAME_DIR'] = str(GAME)
os.environ['L4D2_DXVK_URL'] = archive.as_uri()

# ── 1. 安装 ─────────────────────────────────────────────────────────────
# 游戏根目录里已放了 d3d9.dll（模拟用户手动装过 DXVK 但没有版本标记）：
# 产品要求「识别已装 DXVK」，所以这里应报「已安装(unknown)」而不是「未安装」。
check('识别到根目录里的 d3d9.dll = 已安装(unknown)', dxvk.tool_info()['installed'], 'unknown')
check('能定位游戏根目录', dxvk.install_dir(), GAME)

r = dxvk.start_install()
check_true('启动安装返回 ok', r.get('ok') is True)

# 等待后台线程完成（最多 10 秒）
deadline = time.time() + 10
while dxvk.status()['busy'] and time.time() < deadline:
    time.sleep(0.1)
check('安装完成 busy=false', dxvk.status()['busy'], False)
check('安装后标记版本', dxvk.status()['installed'], '2.4')
check('安装后 d3d9.dll 是 DXVK 的', (GAME / 'd3d9.dll').read_bytes(), b'DXVK_D3D9')
check('dxgi.dll 已写入', (GAME / 'dxgi.dll').read_bytes(), b'DXVK_DXGI')
check_true('版本标记文件已写', (GAME / 'dxvk_version.txt').exists())

# ── 2. 备份：用户原有 d3d9.dll 被备份下来 ─────────────────────────────
backup = dxvk.backup_dir() / 'd3d9.dll'
check_true('备份目录不在游戏目录里（统一到设置备份目录）', dxvk.backup_dir() != GAME / 'dxvk_backup')
check_true('原有 d3d9.dll 已被备份', backup.exists())
check('备份内容 = 原文件', backup.read_bytes(), orig_d3d9)

# ── 3. 卸载：还原 ───────────────────────────────────────────────────────
r = dxvk.start_uninstall()
check_true('启动卸载返回 ok', r.get('ok') is True)
deadline = time.time() + 10
while dxvk.status()['busy'] and time.time() < deadline:
    time.sleep(0.1)
check('卸载后 busy=false', dxvk.status()['busy'], False)
check('卸载后回到未安装', dxvk.status()['installed'], None)
check('卸载还原了原有 d3d9.dll', (GAME / 'd3d9.dll').read_bytes(), orig_d3d9)
check_true('卸载清除了 DXVK 新增的 dxgi.dll', not (GAME / 'dxgi.dll').exists())
check_true('卸载清除了版本标记', not (GAME / 'dxvk_version.txt').exists())

# ── 4. 找不到游戏目录时报错 ────────────────────────────────────────────
# 把探测函数全部 stub 掉，模拟「既没配置 addons、也扫不到 Steam 库」——
# 否则测试机器上若真装了 L4D2，会意外探测成功导致断言不稳。
orig_from_addons = dxvk._game_dir_from_addons
orig_from_steam = dxvk._game_dir_from_steam
dxvk._game_dir_from_addons = lambda: None
dxvk._game_dir_from_steam = lambda: None
os.environ.pop('L4D2_GAME_DIR', None)
check('无游戏目录时 install 报错', dxvk.start_install().get('ok'), False)
dxvk._game_dir_from_addons = orig_from_addons
dxvk._game_dir_from_steam = orig_from_steam

# ── 5. 安全：解压只取 x32，拒绝超大条目 ─────────────────────────────────
# 造一个含 x32 DLL + 一个超大条目的包，验证超限拒绝
big_archive = ROOT / 'big.tar.gz'
with tarfile.open(big_archive, 'w:gz') as tf:
    info = tarfile.TarInfo('dxvk-2.4/x32/d3d9.dll')
    info.size = 4
    tf.addfile(info, io.BytesIO(b'DXVK'))
    info2 = tarfile.TarInfo('dxvk-2.4/x32/d3d11.dll')
    info2.size = dxvk._MAX_ENTRY_BYTES + 1
    # 用一个惰性文件对象，避免真把 60MB 读进内存（只需 size 字段超限即可触发拒绝）
    class _Big:
        def read(self, n=-1):
            return b'x' * min(n, 1024 * 1024)
    tf.addfile(info2, _Big())
try:
    dxvk._extract_dlls(big_archive, '2.4')
    check('超大条目被拒绝', False, True)
except RuntimeError:
    check('超大条目被拒绝', True, True)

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
