"""验证 8 人插件工具的「配置写入 / 卸载 / 备份」逻辑（不碰真实网络与下载）。

只测本地可测的部分：
  1. 定位 addons / cfg 目录；
  2. 写 autoexec.cfg 标记区块（新建 + 合并已有内容）；
  3. 卸载删除标记区块，保留用户自己写的其它配置；
  4. 每次写前都生成 .l4d2bak 备份。

下载环节（走工坊 CDN）无法离线测，这里用 monkeypatch 把 fetch_details /
_download_vpk 替换掉，只验证安装流程的落盘与状态机。
"""
import os
import sys
import tempfile
import time
from pathlib import Path

TEMP_HOME = Path(tempfile.mkdtemp(prefix='l4d2-8p-home-'))
os.environ['HOME'] = str(TEMP_HOME)
os.environ['USERPROFILE'] = str(TEMP_HOME)

BACKEND_DIR = Path(__file__).resolve().parent.parent / 'backend'
TESTS_DIR = BACKEND_DIR / 'tests'
for p in (str(BACKEND_DIR), str(TESTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from services import eight_players as ep  # noqa: E402

results: list[tuple[bool, str]] = []


def check(desc, actual, expected):
    ok = actual == expected
    results.append((ok, desc))
    print(f"[{'PASS' if ok else 'FAIL'}] {desc}" + ('' if ok else f"（期望 {expected!r}，实际 {actual!r}）"))


def check_true(desc, cond):
    check(desc, bool(cond), True)


# ── 造假游戏目录 ──────────────────────────────────────────────────────────
ROOT = Path(tempfile.mkdtemp(prefix='l4d2-8p-game-'))
GAME = ROOT / 'Left 4 Dead 2'
L4D2 = GAME / 'left4dead2'
ADDONS = L4D2 / 'addons'
CFG = L4D2 / 'cfg'
ADDONS.mkdir(parents=True)
CFG.mkdir(parents=True)

os.environ['L4D2_GAME_DIR'] = str(GAME)

# 已有 autoexec.cfg，含用户自己的配置（卸载后必须保留）
(CFG / 'autoexec.cfg').write_text('echo "my own config"\nsv_cheats 0\n', encoding='utf-8')

check('定位游戏目录', ep.game_dir(), GAME)
check('定位 addons', ep.addons_dir(), ADDONS)
check('定位 autoexec.cfg', ep.autoexec_path(), CFG / 'autoexec.cfg')

# ── 1. 写配置（合并，不覆盖用户内容）──────────────────────────────────────
ep._write_cfg_block(CFG / 'autoexec.cfg')
cfg_text = ep._read_cfg(CFG / 'autoexec.cfg')
check_true('配置里包含标记起始', ep._BEGIN_MARK in cfg_text)
check_true('配置里包含 sv_allow_lobby_connect_only 0', 'sv_allow_lobby_connect_only 0' in cfg_text)
check_true('配置里包含 sv_maxplayers 8', 'sv_maxplayers 8' in cfg_text)
check_true('配置里包含 sv_force_unreserved 1', 'sv_force_unreserved 1' in cfg_text)
check_true('用户原有配置被保留', 'echo "my own config"' in cfg_text)
# v1.4.1：备份统一到「设置 → 备份目录」，按相对游戏目录的结构存放，不再就地留 .l4d2bak
_bdir = ep.backup_dir()
check_true('备份落到统一备份目录（不在游戏目录里）', _bdir is not None and _bdir != (CFG / 'autoexec.cfg').parent)
check_true('生成了备份文件',
           bool(_bdir) and any(p.name == 'autoexec.cfg' for p in _bdir.rglob('*')))
check_true('游戏目录里不再留 .l4d2bak',
           not any(p.name.endswith('.l4d2bak') for p in (CFG).rglob('*')))
# 标记必须是纯 ASCII：UTF-8 中文注释会被 L4D2 引擎当命令执行（Unknown command "===="）
check_true('标记是纯 ASCII（无中文）', ep._BEGIN_MARK.isascii() and ep._END_MARK.isascii())
raw_bytes = (CFG / 'autoexec.cfg').read_bytes()
check_true('写出的 cfg 是纯 ASCII 字节', all(b < 0x80 for b in raw_bytes))

# ── 1b. 历史中文标记会被清理（旧版本写进去的，会一直报 Unknown command）────
# 旧版本用 UTF-8 写入，这里直接造一份带 UTF-8 中文标记的 cfg 来模拟。
legacy = CFG / 'autoexec.cfg'
legacy_bytes = ('echo "keep me"\n' + ep._LEGACY_MARKS[0] + '\nsv_maxplayers 8\n'
                + ep._LEGACY_MARKS[1] + '\n').encode('utf-8')
legacy.write_bytes(legacy_bytes)
ep._write_cfg_block(legacy)
txt = ep._read_cfg(legacy)
check_true('旧中文标记已被清掉', ep._LEGACY_MARKS[0] not in txt and ep._LEGACY_MARKS[1] not in txt)
check_true('用户内容在清理后仍在', 'echo "keep me"' in txt)
check_true('清理后写出的是纯 ASCII', all(b < 0x80 for b in legacy.read_bytes()))

# ── 2. 卸载：只删标记区块，保留用户配置 ────────────────────────────────────
ep._remove_cfg_block(CFG / 'autoexec.cfg')
cfg_text2 = ep._read_cfg(CFG / 'autoexec.cfg')
check_true('卸载后无标记起始', ep._BEGIN_MARK not in cfg_text2)
check_true('卸载后无 8 人配置', 'sv_maxplayers 8' not in cfg_text2)
check_true('卸载后用户配置仍在', 'echo "keep me"' in cfg_text2)

# ── 3. 全新文件（无 autoexec.cfg）时也能写入 ───────────────────────────────
(CFG / 'autoexec.cfg').unlink()
ep._write_cfg_block(CFG / 'autoexec.cfg')
check_true('全新写入成功', (CFG / 'autoexec.cfg').exists())
check_true('全新写入含配置', 'sv_allow_lobby_connect_only 0' in ep._read_cfg(CFG / 'autoexec.cfg'))

# ── 4. VPK 备份（卸载时会先备份再删）──────────────────────────────────────
vpk = ADDONS / '2539311505.vpk'
vpk.write_bytes(b'FAKE_VPK')
ep._backup_file(vpk)
_bdir2 = ep.backup_dir()
check_true('VPK 备份存在（统一备份目录）',
           bool(_bdir2) and any(p.name == '2539311505.vpk' for p in _bdir2.rglob('*')))

# ── 5. SourceMod 解压安装（离线，用假 zip 模拟官方包结构）──────────────────
# 官方 windows zip 根目录就是 addons/ 和 cfg/
import zipfile
sm_zip = ROOT / 'sourcemod-fake.zip'
with zipfile.ZipFile(sm_zip, 'w') as zf:
    zf.writestr('addons/sourcemod/bin/sourcemod_mm.dll', b'SM_CORE')
    zf.writestr('addons/metamod/metaplugins/sourcemod_mm.dll', b'MM_CORE')
    zf.writestr('addons/metamod.vdf', b'Plugin file "addons/sourcemod/bin/sourcemod_mm"')
    zf.writestr('cfg/sourcemod/sourcemod.cfg', b'// sm config')

ep._install_sourcemod(sm_zip, '1.12.0')
check_true('SourceMod 核心已解压', (L4D2 / 'addons' / 'sourcemod' / 'bin' / 'sourcemod_mm.dll').exists())
check_true('MetaMod 已解压', (L4D2 / 'addons' / 'metamod' / 'metaplugins' / 'sourcemod_mm.dll').exists())
check_true('metamod.vdf 已写入', (L4D2 / 'addons' / 'metamod.vdf').exists())
check_true('sourcemod.cfg 已写入', (L4D2 / 'cfg' / 'sourcemod' / 'sourcemod.cfg').exists())
# 关键：让 MetaMod 加载 SourceMod 的两个入口都要在（否则 plugin_print 里可能没有 SourceMod）
_ini = L4D2 / 'addons' / 'metamod' / 'metaplugins.ini'
_vdf = L4D2 / 'addons' / 'metamod' / 'sourcemod.vdf'
check_true('metaplugins.ini 存在', _ini.exists())
check_true('metaplugins.ini 登记了 sourcemod_mm',
           _ini.exists() and 'sourcemod_mm' in _ini.read_text(encoding='ascii', errors='ignore'))
check_true('sourcemod.vdf 加载入口存在',
           _vdf.exists() and 'sourcemod_mm' in _vdf.read_text(encoding='ascii', errors='ignore'))

# 解压后版本记录在 state
check('SourceMod 版本已记录', ep.status()['sourcemod_version'], '1.12.0')

# ── 6. 卸载 SourceMod ────────────────────────────────────────────────────
# 注意：SourceMod 的卸载**不负责**删 metamod（那是 MetaMod 的职责），
# 所以这里只断言 sourcemod 目录消失，metamod 的清理在第 7 段单独验证。
ep._uninstall_sourcemod()
check_true('卸载后 sourcemod 目录消失', not (L4D2 / 'addons' / 'sourcemod').exists())
check('卸载后版本清空', ep.status()['sourcemod_version'], None)

# ── 7. MetaMod 安装（离线，monkeypatch 下载 + 假 zip）────────────────────
# 这是「plugin_print 为空」的根因：SourceMod zip 不含 MetaMod 本体与 metamod.vdf
import zipfile as _zipfile
import io as _io

ADDONS.mkdir(parents=True, exist_ok=True)

def _fake_mm_download(url, dest):
    buf = _io.BytesIO()
    with _zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('addons/metamod/bin/server.dll', b'MM_SERVER')
        zf.writestr('addons/metamod/bin/win64/server.dll', b'MM_SERVER64')
        zf.writestr('addons/metamod/metaplugins.ini', b'// metaplugins\n')
        zf.writestr('addons/metamod.vdf', b'"Plugin"\n{\n\t"file"\t"addons/metamod/bin/server"\n}\n')
        zf.writestr('addons/metamod_x64.vdf', b'"Plugin"\n{\n\t"file"\t"addons/metamod/bin/win64/server"\n}\n')
    dest.write_bytes(buf.getvalue())

ep._download_url_to = _fake_mm_download
# 跳过真实下载（1.11 固定地址）
ep._fetch_metamod_version = lambda: {'tag': '1.12.0.1231', 'version': '1.12.0.1231', 'url': 'fake', 'size': 0}

ep._install_metamod()
check_true('MetaMod server.dll 已装', (L4D2 / 'addons' / 'metamod' / 'bin' / 'server.dll').exists())
check_true('MetaMod metamod.vdf 已装（关键加载入口）', (L4D2 / 'addons' / 'metamod.vdf').exists())
check('MetaMod 版本已记录', ep.status()['metamod_version'], '1.12.0.1231')
# L4D2 是 32 位：x64 入口必须被跳过，否则引擎会去找不存在的 win64\server.dll
check_true('metamod_x64.vdf 未被安装（32 位游戏）', not (L4D2 / 'addons' / 'metamod_x64.vdf').exists())
check_true('win64 目录未被安装（32 位游戏）', not (L4D2 / 'addons' / 'metamod' / 'bin' / 'win64').exists())

# 卸载 SourceMod 不应删掉 MetaMod
ep._uninstall_sourcemod()
check_true('卸载 SourceMod 后 MetaMod 仍在', (L4D2 / 'addons' / 'metamod' / 'bin' / 'server.dll').exists())

# 卸载 MetaMod 才删
ep._uninstall_metamod()
check_true('卸载 MetaMod 后 server.dll 消失', not (L4D2 / 'addons' / 'metamod' / 'bin' / 'server.dll').exists())
check_true('卸载 MetaMod 后 metamod.vdf 消失', not (L4D2 / 'addons' / 'metamod.vdf').exists())

# ── 8. l4dtoolz 安装（离线，monkeypatch 下载 + 假 zip）────────────────────
def _fake_download_url_to(url, dest):
    # 假装下载 l4dtoolz zip，内容含 l4dtoolz.dll + l4dtoolz.vdf
    buf = _io.BytesIO()
    with _zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('l4dtoolz.dll', b'L4DTOOLZ_DLL')
        zf.writestr('l4dtoolz.so', b'L4DTOOLZ_SO')
        zf.writestr('l4dtoolz.vdf', b'"Plugin"\n{\n\t"file"\t"addons/l4dtoolz"\n}\n')
    dest.write_bytes(buf.getvalue())

ep._download_url_to = _fake_download_url_to
ep._install_l4dtoolz('2.5.1')
# l4dtoolz.vdf 写的是 "addons/l4dtoolz"，所以 DLL 必须在 addons 根，
# 放 sourcemod/extensions 里游戏会报 Can't find addons\l4dtoolz.dll
check_true('l4dtoolz.dll 已装到 addons 根（与 vdf 路径一致）', (ADDONS / 'l4dtoolz.dll').exists())
check_true('l4dtoolz.dll 不在 sourcemod/extensions', not (ADDONS / 'sourcemod' / 'extensions' / 'l4dtoolz.dll').exists())
check_true('l4dtoolz.vdf 已装到 addons 根', (ADDONS / 'l4dtoolz.vdf').exists())
check('l4dtoolz 版本已记录', ep.status()['l4dtoolz_version'], '2.5.1')

# ── 8. l4d2_rmc 安装（离线，monkeypatch 下载）────────────────────────────
def _fake_rmc_download(url, dest):
    dest.write_bytes(b'SMX_CONTENT')

ep._download_url_to = _fake_rmc_download
ep._install_l4d2_rmc()
check_true('l4d2_rmc.smx 已装', (ADDONS / 'sourcemod' / 'plugins' / 'l4d2_rmc.smx').exists())
check_true('l4d2_unreservelobby.smx 已装', (ADDONS / 'sourcemod' / 'plugins' / 'l4d2_unreservelobby.smx').exists())

# ── 9. 卸载 l4dtoolz / l4d2_rmc ──────────────────────────────────────────
ep._uninstall_l4dtoolz()
ep._uninstall_l4d2_rmc()
check_true('卸载后 l4dtoolz.dll 消失', not (ADDONS / 'l4dtoolz.dll').exists())
check_true('卸载后 l4dtoolz.vdf 消失', not (ADDONS / 'l4dtoolz.vdf').exists())
check_true('卸载后 l4d2_rmc.smx 消失', not (ADDONS / 'sourcemod' / 'plugins' / 'l4d2_rmc.smx').exists())
check_true('卸载后 l4d2_unreservelobby.smx 消失', not (ADDONS / 'sourcemod' / 'plugins' / 'l4d2_unreservelobby.smx').exists())

# ── 汇总 ─────────────────────────────────────────────────────────────────
passed = sum(1 for ok, _ in results if ok)
total = len(results)
print(f"\n{'=' * 56}\n通过 {passed}/{total}")
if passed != total:
    for ok, desc in results:
        if not ok:
            print(f'  - {desc}')
    sys.exit(1)
print('全部通过。')
