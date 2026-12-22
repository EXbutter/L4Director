"""L4D2 Mod Scanner Service"""
import os
import re
import json
import queue
import shutil
import threading
import time
import locale
from collections import defaultdict, OrderedDict
from urllib.parse import quote
from pathlib import Path
from typing import Optional
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
from concurrent.futures import ThreadPoolExecutor, as_completed
import vpk as vpk_lib

from . import tagger
from . import vpk_repair
from .conflict_engine import (
    META_FILES,
    OfficialIndex,
    open_vpk,
    analyze as analyze_conflicts,
    detect_role,
    role_tags,
    KIND_LABELS,
    SEVERITY_COPY,
    SEVERITY_ENTRY,
    SEVERITY_HARD,
    SEVERITY_SCRIPT,
    SEVERITY_SOFT,
)

# 冲突告警只认这两种：双方都真改过、内容还不同；以及脚本互相顶掉。
# 入口重叠 / 单向覆盖 / 软重叠 只进冲突详情里的「提示」区。
_ALERT_SEVERITIES = (SEVERITY_HARD, SEVERITY_SCRIPT)

# Use unified data store instead of scattered file I/O
from .data_store import (
    get_mod_category, set_mod_category,
    get_mod_tags_override, set_mod_tags_override,
    get_custom_tags,
    set_mod_enabled, set_mods_enabled_bulk,
    commit_mod_state_changes,
    get_all_mod_metas,
    get_scan_manifest, save_scan_manifest, ScanManifest,
    get_addons_path,
    get_addonlist_state, set_addonlist_state,
    set_prefs_dirty,
    remove_mod_from_all_packs,
    get_setting, set_setting,
)


@dataclass
class ModInfo:
    name: str
    display_name: str
    path: str
    size_bytes: int
    enabled: bool
    is_workshop: bool
    workshop_id: Optional[str] = None
    last_modified: Optional[str] = None
    # 文件被放进 addons 的时间（创建时间，取不到时退回 mtime）。
    # 「按添加时间排序」用的是这个，而不是 mtime —— 后者在外部工具
    # 碰过文件、或游戏重写文件时会变，排出来的顺序就不是「谁先装的」了。
    added_at: Optional[str] = None
    description: Optional[str] = None
    author: Optional[str] = None
    version: Optional[str] = None
    tags: list[str] = field(default_factory=list)
    thumbnail_url: Optional[str] = None
    vpk_title: Optional[str] = None
    category: Optional[str] = None
    conflicts: list[str] = field(default_factory=list)
    # ── 冲突检测（优化版）─────────────────────────────────────────────
    # conflicts 只放"真互斥"（双方都改过同一官方资源 / 脚本重名），用于红色告警；
    # 单向覆盖、入口重叠、软重叠放 conflict_hints，只做提示，不报警。
    conflict_details: list[dict] = field(default_factory=list)
    conflict_hints: list[dict] = field(default_factory=list)
    role: str = 'art'                     # campaign / art / script / hud
    role_tags: list[str] = field(default_factory=list)   # 地图 / 脚本 / 音效 / 美术
    # 整套替换识别：{家族: {'hit': n, 'total': m, 'names': [...]}}
    # 家族固定是 生还者 / 特感 / 物品 / 武器（见 tagger.COVERAGE_FAMILIES）。
    # 只在这个包确实替换了该类资源时才有键，`hit == total` 即「整套换完」。
    # 「我的 Mod」用它标「8/8 生还者」，一键混搭用它挑候选。
    coverage: dict = field(default_factory=dict)
    unreadable: bool = False              # VPK 解析失败（坏包/非标准编码）
    # 解析失败的具体原因。条目本身仍然留在列表里（带 unreadable=True），
    # 用户能看到"这个包有问题"，而不是"我明明装了却不见了"。
    unreadable_reason: Optional[str] = None
    # VPK 容器版本：1 = L4D2 支持；2 = 新版 VPKDir 打包，L4D2 引擎会报
    # "Unknown version 2"，必须标记出来提示用户，而不是当成正常 Mod 加载。
    vpk_version: int = 1
    # ── 重复安装（同一个 Mod 装了两份）────────────────────────────────
    # 典型来源：Steam 创意工坊订阅了一份，又把同一个 vpk 手动拖进了 addons 根目录。
    # 冲突引擎对「内容完全一致」的两份会判成无冲突（逐字节相同不算资源争夺），
    # 但游戏确实会把它们各加载一遍，界面里也会出现两条同名条目 —— 就是用户看到的
    # 「启用后重复显示」。这里的 duplicates 记录对侧条目，duplicate_kind 说明依据：
    #   content = 两份 VPK 携带的资源条目完全一致（铁证）
    #   version = 标题相同、内容不同，且分属工坊/外部两种来源（多半是同一 Mod 的两个版本）
    duplicates: list[dict] = field(default_factory=list)
    duplicate_kind: Optional[str] = None
    # 分类标签是用户手动设置的吗（true = 手动，可通过右键「恢复自动检测」还原）
    tags_manual: bool = False
    # 本地 Mod 的 VPK 里没有 addoninfo.txt → 游戏不收录它，addonlist.txt 里写 "0"
    # 会被游戏改回 "1"（「附加内容」里也看不到）。界面据此提示风险并提供「补 addoninfo」。
    missing_addoninfo: bool = False
    # ── 闪退风险（v2）────────────────────────────────────────────────
    # 与「冲突」不同：两个包各带半个模型、路径毫不重叠也算冲突之外的高风险。
    # crash_risk: low / medium / high；crash_with：与之拼出闪退的另一方包名；
    # crash_files：为了让对方模型完整、本包缺少的文件；crash_bundle：出问题的模型文件集。
    crash_risk: str = 'low'
    crash_with: str = ''
    crash_reason: str = ''
    crash_files: list[str] = field(default_factory=list)
    crash_bundle: str = ''
    crash_advice: dict = field(default_factory=dict)


_VPK_COVER_NAMES = [
    'thumb.jpg', 'thumbnail.jpg', 'thumbnail.png',
    'logo.png', 'addon_logo.png',
    'addonimage.jpg', 'addonimage.png',
    'preview.jpg', 'preview.png',
    'icon.png', 'icon.jpg',
    'materials/vgui/thumbnails/thumb.jpg',
    'materials/vgui/thumbnails/thumb.png',
    'materials/vgui/thumbnails/thumbnail.jpg',
    'materials/vgui/thumbnails/thumbnail.png',
    'materials/vgui/thumbnails/preview.jpg',
    'materials/vgui/thumbnails/preview.png',
    'materials/vgui/logos/spray/default.png',
    'materials/console/startup_loading.tga',
]

# 从 VPK 文件清单里「兜底」挑预览图的文件名关键词（按这个顺序优先）：
# 很多工坊 Mod 的预览图放在五花八门的位置，靠上面的固定路径根本找不到，
# 这里再从清单里挑「看起来就是预览图」的图片（避免误抓游戏本体的普通贴图）。
_COVER_HINT_KEYWORDS = ('thumb', 'preview', 'logo', 'addonimage', 'addon_logo', 'icon', 'cover')
# .gif / .webp 一并收进来：一部分 Mod 的封面本来就是动图（GIF / 动图 WebP），
# 以前只认 jpg/png，这类包的封面只能落到占位图。播放侧由前端逐帧解码并限流，
# 不会因为「封面会动」就把滚动帧率拖垮。
_COVER_IMAGE_EXTS = ('.jpg', '.jpeg', '.png', '.gif', '.webp')


def _cover_candidates_from_manifest(manifest: set) -> list:
    """从 VPK 文件清单里挑出可能的预览图路径（按可信度排序）。

    规则（从严到宽）：
      1. 路径里带 thumb/preview/logo/addonimage/icon/cover 的图片；
      2. VPK 根目录下的图片（`xxx.jpg` 这种没目录的，大概率就是封面）；
      3. materials/vgui/thumbnails/ 下的图片（工坊 Mod 的惯用位置）。
    """
    hinted: list = []
    root_level: list = []
    thumbnails: list = []
    for path in manifest:
        if not isinstance(path, str):
            continue
        low = path.lower()
        if not low.endswith(_COVER_IMAGE_EXTS):
            continue
        if any(k in low for k in _COVER_HINT_KEYWORDS):
            hinted.append(low)
        elif '/' not in low:
            root_level.append(low)
        elif low.startswith('materials/vgui/thumbnails/'):
            thumbnails.append(low)

    def _rank(p: str) -> tuple:
        # 根目录优先、路径越短越优先（避免挑到深层素材图）
        return ('/' in p, len(p))

    return sorted(hinted, key=_rank) + sorted(root_level, key=_rank) + sorted(thumbnails, key=_rank)

# 与 VPK 同名的外部封面图扩展名
# （L4D2 没有官方的本地 Mod 封面约定，玩家普遍就用「和 vpk 同名」的图片）
_SIDECAR_THUMB_EXTS = ('.jpg', '.jpeg', '.png', '.webp', '.bmp', '.gif')

# _find_sidecar_thumbnail 的短 TTL 缓存：该函数既被缓存键计算调用、又被扫描解析调用
# （同一个 vpk 一次扫描要被问好几遍），而每次查找最多要 stat 十几个候选路径。
# TTL 很短 —— 用户新放一张图片后重新扫描就能生效。
_SIDECAR_CACHE: dict = {}
_SIDECAR_CACHE_TTL = 3.0


def invalidate_sidecar_cache() -> None:
    """丢弃「同名封面图」的查找缓存。

    导入 .vpk 时会把同名图片一起复制进 addons 目录。如果这张图是在
    `_SIDECAR_CACHE_TTL` 内被查过一次（结果为空），随后的扫描仍会拿到
    旧的「没有封面」结论，卡片要等好几秒才显示图片。导入完成后主动
    调用这里清一次，扫描立刻就能认出新图片。
    """
    _SIDECAR_CACHE.clear()


def file_created_ts(st: os.stat_result) -> float:
    """文件「被放进 addons」的时间戳。

    优先用创建时间：Windows 上 Python 3.12+ 提供 `st_birthtime`，
    更早版本里 `st_ctime` 就是创建时间。Linux 的 `st_ctime` 是 inode
    变更时间（chmod 之类都会改它），那里退回 mtime。
    """
    birth = getattr(st, 'st_birthtime', None)
    if birth:
        return float(birth)
    if os.name == 'nt':
        return float(st.st_ctime)
    return float(st.st_mtime)


def _normalize_mod_key(name: str) -> str:
    """把 mod 名归一化成可比较的 key，容忍历史数据里的各种写法差异：

    - `mod-xxx.vpk` 前缀（早期版本存进整合包的 id 形式）
    - 缺少/多出 `.vpk` 后缀
    - `workshop\\xxx.vpk` / `workshop/<id>/xxx.vpk` 之类的路径写法
    - 大小写差异
    """
    n = str(name or '').strip().replace('\\', '/')
    n = n.rsplit('/', 1)[-1]
    if n.lower().startswith('mod-'):
        n = n[4:]
    if n.lower().endswith('.vpk'):
        n = n[:-4]
    return n.lower()


# ── addonlist.txt 的编码兼容 ───────────────────────────────────────────────
# L4D2（Source 引擎）写 addonlist.txt 用的是**系统 ANSI 代码页**（简中 Windows = CP936），
# 中文 Mod 名在 UTF-8 下解析不出来，会被 surrogateescape 保留成代理字符（U+DC80–U+DCFF）。
# 不还原的话就会出现用户反馈的：
#   「软件里禁用了某个中文名 Mod，游戏里其实还是启用」
# —— 软件匹配不到游戏写的那一行，于是又追加了一条 UTF-8 名字的新条目，
#    而游戏只认它自己写的那条（值仍然是 1）。

_ANSI_ENCODINGS_CACHE: Optional[list] = None


def _has_surrogates(text: str) -> bool:
    """是否含 surrogateescape 留下的代理字符（= 这段文本里混着「非 UTF-8 字节」）。"""
    return any('\udc80' <= ch <= '\udcff' for ch in text)


def _ansi_encodings() -> list:
    """本地 ANSI 代码页候选（按可信度排序，带缓存）。"""
    global _ANSI_ENCODINGS_CACHE
    if _ANSI_ENCODINGS_CACHE is not None:
        return _ANSI_ENCODINGS_CACHE

    candidates: list = []
    if os.name == 'nt':
        # Windows 的 'mbcs' 就是当前 ANSI 代码页（简中 = cp936，繁中 = cp950 …）
        candidates.append('mbcs')
    try:
        candidates.append(locale.getpreferredencoding(False))
    except Exception:
        pass
    candidates += ['gbk', 'cp936', 'big5', 'cp1252']

    ordered: list = []
    for enc in candidates:
        if enc and enc.lower() not in [e.lower() for e in ordered]:
            ordered.append(enc)
    _ANSI_ENCODINGS_CACHE = ordered
    return ordered


def _decode_ansi_key(raw: str) -> str:
    """把「代理字符形式」的条目名还原成真正的 Unicode 文本（无需还原时原样返回）。"""
    if not _has_surrogates(raw):
        return raw
    try:
        data = raw.encode('utf-8', errors='surrogateescape')
    except Exception:
        return raw
    for enc in _ansi_encodings():
        try:
            decoded = data.decode(enc)
        except Exception:
            continue
        if _has_surrogates(decoded):
            continue
        return decoded
    return raw


def _encode_key_for(ansi_encoding: Optional[str], key: str) -> str:
    """把待写出的条目名转成「文件正在使用的编码」对应的文本。

    转成代理字符后，写入方的 `.encode('utf-8', 'surrogateescape')` 会把它还原成原始
    ANSI 字节 —— 游戏才认得出这是同一个 Mod；该编码表示不了时退回 UTF-8。

    路径分隔符保持 Windows 风格的反斜杠：游戏自己写出来的就是
    `"workshop\\2841019256.vpk"`。这里以前统一换成 `/`，于是同一个文件里
    游戏写的和软件补的两种写法并存 —— Source 引擎两种都读得懂，但混着写
    会让「为什么这条补不进去 / 怎么冒出两条」这种问题极难排查。
    """
    text = str(key)
    if not ansi_encoding or text.isascii():
        return text
    try:
        return text.encode(ansi_encoding).decode('utf-8', errors='surrogateescape')
    except Exception:
        return text


def _detect_ansi_encoding(text: str) -> Optional[str]:
    """从文件内容推断它用的 ANSI 代码页（只有含代理字符时才有意义）。"""
    if not _has_surrogates(text):
        return None
    for enc in _ansi_encodings():
        try:
            text.encode('utf-8', errors='surrogateescape').decode(enc)
            return enc
        except Exception:
            continue
    return None


def _find_sidecar_thumbnail(vpk_path: Path) -> Optional[Path]:
    """查找与 VPK「同名」的外部封面图，例如 `myaddon.vpk` + `myaddon.jpg`。

    支持两类位置：
    1. 与 vpk 同目录、同名（本地 Mod 与创意工坊 Mod 都适用）；
    2. 创意工坊的 vpk 位于 `addons/workshop/<id>/<id>.vpk` 时，
       图片也可能被放在上一级 `addons/workshop/<id>.jpg`。

    以前这里只判断 is_workshop 且只认 `.jpg`，于是「本地 Mod 的 vpk 和图片同名」
    时卡片始终没有封面图。
    """
    key = str(vpk_path)
    now = time.time()
    cached = _SIDECAR_CACHE.get(key)
    if cached and (now - cached[0]) <= _SIDECAR_CACHE_TTL:
        return Path(cached[1]) if cached[1] else None

    found: Optional[Path] = None
    try:
        # 1) 同目录 + 同名
        for ext in _SIDECAR_THUMB_EXTS:
            candidate = vpk_path.with_suffix(ext)
            if candidate.is_file():
                found = candidate
                break
        # 2) 创意工坊：addons/workshop/<id>/<id>.vpk → addons/workshop/<id>.jpg
        if found is None and vpk_path.parent.parent.name.lower() == 'workshop':
            for ext in _SIDECAR_THUMB_EXTS:
                candidate = vpk_path.parent.parent / f'{vpk_path.stem}{ext}'
                if candidate.is_file():
                    found = candidate
                    break
    except Exception:
        found = None

    _SIDECAR_CACHE[key] = (now, str(found) if found else None)
    return found


_CACHE_DIR = Path.home() / '.l4d2-manager'
_VPK_CACHE_DIR = _CACHE_DIR / 'vpk_covers'
_INDEX_CACHE_DIR = _CACHE_DIR / 'vpk_index'
_MANIFEST_CACHE_DIR = _CACHE_DIR / 'manifests'
_METADATA_CACHE_DIR = _CACHE_DIR / 'vpk_metadata'
# addonlist.txt 写盘前的自动历史快照目录（写盘兜底 / 一键回滚）。放在用户缓存目录，
# 不污染游戏的 left4dead2 目录；里面只存原始文本，文件名含时间戳与内容指纹。
_ADDONLIST_HISTORY_DIR = _CACHE_DIR / 'addonlist_history'
# 历史快照最多保留几份：够覆盖最近几次误写 / 被游戏覆盖的情况，又不至于无限增长。
ADDONLIST_HISTORY_LIMIT = 20
# 「设置 → Addonlist 备份」里可调的定时自动备份参数（缺省值；实际以 data.json 的设置为准）。
ADDONLIST_BACKUP_INTERVAL_MIN = 30
ADDONLIST_BACKUP_MIN_INTERVAL = 1
ADDONLIST_BACKUP_MAX_INTERVAL = 1440
ADDONLIST_BACKUP_MIN_LIMIT = 1
ADDONLIST_BACKUP_MAX_LIMIT = 200

# ── 元数据缓存的版本号 ──────────────────────────────────────────────
# 解析逻辑有实质变化时 +1：缓存键里带上它，旧磁盘缓存自然失效并重新解析。
# 不加版本号的话，老缓存里没有新字段（例如 category_tags），
# 会把旧数据一直喂给界面（用户反馈：分类改成新 11 类后，旧标签还在）。
#   v3: 分类换成 11 类 + 多标签（category_tags）；旧的单值 category 不再当标签用
#   v4: 自动分类换成 tagger（按人工标注校准），旧缓存里的旧标签必须重算
#   v5: VPK 路径表非 UTF-8 时改走 latin-1 重试（老 Mod 用 GBK 存中文贴图名），
#       旧缓存里那些「解析失败 / 没有细分标签」的结果必须重算
#   v6: 新增 coverage（整套替换识别：8 生还者 / 8 特感 / 4 物品 / 35 武器），
#       老缓存里没有这个字段 → 不重算的话「混搭」会一个候选都挑不出来
#   v7/v8: coverage 加了「必须带模型贴图」这道闸（xdr 那类动画库曾被判成
#       8/8 生还者；v7 先试了按标准材质路径卡，把自定义目录的替换包全卡掉了），
#       v6/v7 缓存里的错误覆盖结果必须重算
#   v9: 无常规封面时改从 VPK 内的 VGUI 立绘贴图（.vtf）解一张预览图当封面
#       （s_panel_<角色> 也算角色立绘）；旧缓存里这类 Mod 是 thumbnail_url=None
#       （空白占位），必须重算才会补上
_METADATA_VERSION = 9

# 旧版分类名（曾作为自动分类）：老缓存里可能残留，展示时一并过滤掉
_LEGACY_CATEGORY_NAMES = {
    '地图', '武器/道具', '角色模型', '材质/皮肤', '脚本/插件', 'UI/界面', '字体',
}

# Priority-ordered patterns for addoninfo scraping
_ADDONINFO_PATTERNS = {
    'title': [
        r'\t"AddonTitle"\s+"(.+?)"',
        r'\t"addontitle"\s+"(.+?)"',
        r'"addontitle"[ \t\x00]*"([^"]+)"',
        r'"AddonTitle"[ \t\x00]*"([^"]+)"',
        r'addontitle[ \t\x00]*"([^"]+)"',
        r'AddonTitle[ \t\x00]*"([^"]+)"',
        r'"AddonName"\s*"(.+?)"',
        r'"addonname"\s*"(.+?)"',
    ],
    'author': [
        r'"addonauthor"[ \t\x00]*"([^"]+)"',
        r'"AddonAuthor"[ \t\x00]*"([^"]+)"',
        r'addonauthor[ \t]*"([^"]+)"',
        r'AddonAuthor[ \t\x00]*"([^"]+)"',
    ],
    'description': [
        r'"addondescription"\s*"(.+?)"',
        r'"AddonDescription"\s*"(.+?)"',
        r'addondescription\s+"(.+?)"',
    ],
    'version': [
        r'"addonversion"\s*"(.+?)"',
        r'"AddonVersion"\s*"(.+?)"',
        r'addonversion\s+(\d+\.?\d*)',
    ],
    'type': [
        r'"addontype"\s*"(.+?)"',
        r'"AddonType"\s*"(.+?)"',
        r'addontype\s+"(.+?)"',
    ],
    'tags': [
        r'"addontags"\s*"(.+?)"',
        r'"AddonTags"\s*"(.+?)"',
        r'addontags\s+"(.+?)"',
    ],
}

_NON_CONFLICT_FILES = {
    'addoninfo.txt', 'addonimage.jpg', 'addonimage.png',
    'thumb.jpg', 'thumbnail.jpg', 'thumbnail.png',
    'logo.png', 'addon_logo.png', 'addon.dat',
}

# 这些前缀下的文件即使被多个 Mod 同时覆盖，对玩家也基本「无感」：
# 游戏只是后加载的覆盖先加载的，界面图标、缩略图、色调校正这类资源人人自带一份，
# 以前把它们也算成冲突，导致软件报出来的冲突数比游戏里实际多得多
# （用户反馈「当前冲突比游戏里实际的多很多」）。
_NON_CONFLICT_PREFIXES = (
    'materials/vgui/',        # 界面图标 / HUD 贴图 / 缩略图（海量且互相覆盖无感）
    'materials/console/',     # 控制台背景图
    'materials/letterbox/',   # 上下黑边遮罩
    'materials/tff/',         # 字体贴图
    'materials/correction/',  # 色调校正（几乎所有 Mod 都自带一份）
)

# In-memory caches (persist across requests for speed)
#
# 三份缓存都是「每个 Mod 一份完整目录树」，早期完全没有上限：1000 个 Mod 时
# 光是这三份副本就能吃掉几百 MB 到 1 GB，用户感知是「用久了越来越卡、偶尔闪退」。
# 现在统一走 _BoundedCache，超出条目上限时淘汰最久没被访问的那个；被淘汰的 Mod
# 下次用到会重新解析 VPK（慢一点，但结果一样）。
class _BoundedCache(OrderedDict):
    """带容量上限的 LRU 字典（用法与 dict 一致）。"""

    def __init__(self, max_entries: int):
        super().__init__()
        self.max_entries = max(1, int(max_entries))

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        super().move_to_end(key)
        while len(self) > self.max_entries:
            super().popitem(last=False)

    def __getitem__(self, key):
        value = super().__getitem__(key)
        super().move_to_end(key)
        return value

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default


_VPK_MANIFEST_CACHE: dict[str, set[str]] = _BoundedCache(600)
_VPK_METADATA_CACHE: dict[str, dict] = _BoundedCache(600)

# 冲突检测用的「路径 + CRC」索引缓存。索引格式升级时把版本号 +1，旧缓存自动失效。
# index 是三者里最占内存的（每条路径都带 crc + size），上限压得最低。
_INDEX_VERSION = 1
_VPK_INDEX_CACHE: dict[str, dict[str, tuple[int, int]]] = _BoundedCache(400)
_OFFICIAL_INDEX_CACHE: dict[str, tuple[float, object]] = _BoundedCache(8)
# 官方名单「解析失败」的记录（key 与上面相同，值是 (mtime, 错误信息)）：
# pak01 下坏时不该每次 /api/status 都去撞一遍解析并刷一行日志。
_OFFICIAL_INDEX_ERRORS: dict[str, tuple[float, str]] = _BoundedCache(8)
_LAST_SCAN_KEY: Optional[str] = None
_LAST_SCAN_RESULT: list[ModInfo] = []
# 冲突检测结果缓存：仅当“启用状态指纹”变化时才重算（避免每次请求都重复 O(N^3) 计算）
_LAST_CONFLICT_KEY: Optional[str] = None

# 扫描并发度：每个任务要做的是「读 VPK 目录树 / 解压封面」这类 I/O + 解压工作。
# 原来固定 4，在 8 核以上的机器上磁盘与 CPU 都有空闲；这里按核数自适应
# （下限 4 保证小机器不回退，上限 8 避免 HDD 上并发读过多反而抖动）。
_SCAN_WORKERS = min(8, max(4, (os.cpu_count() or 4) // 2))

# 最近一次扫描的性能数据（供 /api/status 展示、导出日志与压力测试对比使用）
_LAST_SCAN_PERF: Optional[dict] = None

# 扫描串行锁：后端所有端点都跑在线程池里（FastAPI 的 def 路由），
# 因此必须保证同一时刻只有一个扫描在进行 —— 既避免重复全量解析，
# 也避免多个请求同时改写 _LAST_SCAN_RESULT / 冲突缓存造成数据竞争。
#
# ⚠️ 这里刻意**不用 threading.Lock / RLock**（事故复盘）：
#   stream_mods() 原本写成 `with _SCAN_LOCK: yield from self._stream_mods_impl()`，
#   而 Starlette 会把同步生成器交给线程池逐块迭代（每块一次 run_in_threadpool），
#   于是生成器的收尾（最后一次 next()，或连接断开后被回收时的 close()）经常落在
#   **另一个线程**上 → RLock.release() 抛「cannot release un-acquired lock」，
#   with 块退出失败 → 这把锁被永久攥住。
#   后果：之后所有 /api/mods、/api/mods/stream（以及任何走 scan_mods 的接口）
#   永远阻塞；每个卡住的请求还各自占着一条后端线程和一条浏览器连接，而 Chromium
#   对同一个源只有 6 条连接 —— 占满后连 /api/health 都发不出去，界面表现为
#   「改一下 Mod 启停 / 点一下应用，整个软件就卡死」。
# 现在改用「信号量 + 线程局部计数」实现的可重入锁，并且允许任意线程释放：
#   * 跨线程释放不会抛异常，也不会把锁泄漏；
#   * 同线程重复 with 不会自死锁（保持原来 RLock 的可重入语义）；
#   * 多余的释放会被计数挡住，不会把信号量越撑越大。
_SCAN_LOCK_TIMEOUT = 180.0  # 等锁兜底上限（秒）：超时宁可降级并发扫描，也不永久挂住请求


class _ScanLock:
    """可重入、且允许跨线程释放的扫描锁（见上方事故复盘）。"""

    def __init__(self) -> None:
        self._sem = threading.Semaphore(1)
        self._guard = threading.Lock()
        self._held = 0  # 累计 acquire 次数（含重入），用于挡住多余的 release
        self._local = threading.local()

    def acquire(self, timeout: Optional[float] = None) -> bool:
        depth = getattr(self._local, 'depth', 0)
        if depth > 0:  # 同线程重入：只计数，不再抢信号量
            self._local.depth = depth + 1
            with self._guard:
                self._held += 1
            return True
        ok = self._sem.acquire(True, timeout) if timeout is not None else self._sem.acquire(True)
        if ok:
            self._local.depth = 1
            with self._guard:
                self._held += 1
        return ok

    def release(self) -> None:
        depth = getattr(self._local, 'depth', 0)
        if depth > 1:  # 只退掉一层重入
            self._local.depth = depth - 1
            with self._guard:
                self._held = max(0, self._held - 1)
            return
        if depth == 1:
            self._local.depth = 0
        with self._guard:
            if self._held <= 0:  # 多余/跨线程的释放：忽略，别让信号量变大
                return
            self._held -= 1
        self._sem.release()

    def __enter__(self):
        if self.acquire(_SCAN_LOCK_TIMEOUT):
            self._local.owned = True
        else:
            # 兜底：万一哪天又有人漏放锁，也只会短暂降级为「允许并发扫描」，
            # 而不是把之后的请求永久挂死。
            self._local.owned = False
            print(
                f"[Scan] WARNING: 等待扫描锁超过 {_SCAN_LOCK_TIMEOUT:.0f}s，"
                f"本次降级为不持锁扫描（若反复出现，请检查是否有扫描没释放锁）"
            )
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if getattr(self._local, 'owned', False):
            self._local.owned = False
            self.release()
        return False

    def held_count(self) -> int:
        """当前持有次数（0 = 空闲）。用于日志/诊断与回归测试判断锁有没有泄漏。"""
        with self._guard:
            return self._held


_SCAN_LOCK = _ScanLock()


def _record_scan_perf(mode: str, elapsed_ms: float, mods: int, extra: Optional[dict] = None) -> None:
    """记录一次扫描的耗时等信息（mode: full / cached / stream / stream-cached）。"""
    global _LAST_SCAN_PERF
    perf = {
        'at': datetime.now().isoformat(timespec='seconds'),
        'mode': mode,
        'elapsed_ms': round(elapsed_ms, 1),
        'mods': mods,
    }
    if extra:
        perf.update(extra)
    _LAST_SCAN_PERF = perf


def get_last_scan_perf() -> Optional[dict]:
    """获取最近一次扫描的性能数据（可能为 None，表示尚未扫描过）。"""
    return _LAST_SCAN_PERF


# 分类检测规则：VPK 内的文件路径命中这些前缀/片段就给对应标签（**支持多标签**）。
# 一个 Mod 可以同时命中多个分类 —— 例如「武器皮肤」既改模型又改贴图，
# 就会同时拿到「武器」和「皮肤」两个标签。
CATEGORIES = {
    '战役': [
        'maps/', 'missions/', '.bsp',
    ],
    '音效': [
        'sound/',
    ],
    '武器': [
        'models/weapons/', 'models/v_models/', 'models/w_models/',
        'materials/models/weapons/', 'materials/models/v_models/', 'materials/models/w_models/',
        'sound/weapons/', 'scripts/weapons/',
    ],
    '被感染者': [
        'models/infected/', 'materials/models/infected/',
        'sound/infected/', 'sound/npc/',
    ],
    '突变模式': [
        'scripts/mutations/', 'scripts/vscripts/mutation',
    ],
    '生还者': [
        'models/survivors/', 'materials/models/survivors/', 'sound/player/survivor/',
    ],
    '物品': [
        'models/items/', 'materials/models/items/', 'models/props/', 'scripts/items/',
    ],
    '脚本': [
        'scripts/', 'vscripts/', '.nut',
    ],
    '游戏界面': [
        'resource/', 'materials/vgui/', 'materials/hud/',
    ],
    '皮肤': [
        'materials/', 'overlays/',
    ],
    # 兜底分类：只用于手动选择，不参与自动检测（否则什么 Mod 都会被打上）
    '杂项': [],
}

_ALL_CATEGORY_NAMES = set(CATEGORIES.keys())
# 内置的收藏标签：卡片缩略图右下角的爱心直接切换它。
# 刻意**不放进 CATEGORIES** —— 它不描述内容（不是「这个包是什么」），只表达
# 「我收藏了」，所以不该出现在类型筛选和右键的大类列表里。
FAVORITE_TAG = '我的最爱'
# 注：自动分类不再走 CATEGORIES 的前缀命中打分（那套会把地图判成皮肤），
# 改由 services/tagger.py 判定；这里保留词表，用于校验手动改标签的合法性。
# 二级细分标签（AK-47/Tank/Zoey/Medkit…）与收藏标签同样允许手动增删，一并放行。
_ALL_TAG_NAMES = _ALL_CATEGORY_NAMES | tagger.FINE_TAG_NAMES | {FAVORITE_TAG}


def all_tag_names() -> set[str]:
    """当前允许的标签名 = 内置分类/细分 + 用户自建的标签。

    内置词表是常量，自定义标签却存在 data.json 里、随时会变，所以这个集合
    **不能**缓存成模块级常量：用户新建一个标签后立刻给它打勾，如果校验用的还是
    旧常量，那个标签会被当成非法值悄悄过滤掉 —— 界面表现为「点了没反应」。
    """
    return _ALL_TAG_NAMES | set(get_custom_tags())


def is_builtin_tag(name: str) -> bool:
    """是不是代码里预置的标签（大类或细分）。"""
    return name in _ALL_TAG_NAMES


def invalidate_scan_cache() -> None:
    """作废整份扫描结果缓存，让下一次扫描重新判定。

    典型场景：删掉一个自定义标签（要把所有 Mod 的 tags_override 一起摘掉）。
    只改 data.json 不动缓存的话，界面刷新拿到的还是带旧标签的那份结果。
    """
    global _LAST_SCAN_KEY, _LAST_SCAN_RESULT, _LAST_CONFLICT_KEY
    _LAST_SCAN_KEY = None
    _LAST_SCAN_RESULT = []
    _LAST_CONFLICT_KEY = None


def _apply_enabled_to_scan_cache(updated: dict[str, bool]) -> None:
    """把一次批量启停的结果**就地**写进扫描结果缓存，而不是整份作废。

    以前 `set_mods_states` 结尾把 `_LAST_SCAN_KEY / _LAST_SCAN_RESULT` 一起清空，
    于是「开关一个 Mod」之后紧跟着的那次 `/api/mods` 必然走全量重扫，还要持着
    全局 `_ScanLock`：98 个 Mod 实测 ~200ms，1000 个 Mod 约 1.5s，而且期间界面
    上任何别的扫描请求都得排队。开关本身只是改了一个布尔值，没必要重建整份结果。

    现在只更新本次真正匹配上的 Mod 的 `enabled`，`_LAST_SCAN_KEY` 原样保留，
    下一次扫描照常命中缓存（缓存命中分支还会按 addonlist + 偏好重新 resolve 一遍
    全部 enabled，所以这里即便漏改/多改，也会在下一次请求时自愈）。

    冲突缓存单独处理：`_conflict_fingerprint()` 把**每个** Mod 的 enabled 位都算进
    指纹，所以只要有一个 Mod 的启用状态真的翻转了，「参与冲突判定的启用集合」
    就可能变了 → 置 `_LAST_CONFLICT_KEY = None`，下一次缓存命中分支发现
    `fp != None` 就自动重算冲突（只重算冲突，不重扫文件）。
    反过来，一次「什么都没翻转」的调用（例如重复启用同一个 Mod、或者混搭点到的
    组合本来就是当前状态）不该让冲突缓存失效 —— 否则一次空操作也要白算一遍
    O(N^3) 的冲突分析。
    """
    global _LAST_CONFLICT_KEY
    if not updated or not _LAST_SCAN_RESULT:
        return

    wanted = {_normalize_mod_key(name): bool(value) for name, value in updated.items()}
    flipped = False
    for mod in _LAST_SCAN_RESULT:
        key = _normalize_mod_key(mod.name)
        if key not in wanted:
            continue
        target = wanted[key]
        if bool(mod.enabled) != target:
            mod.enabled = target
            flipped = True

    if flipped:
        _LAST_CONFLICT_KEY = None


def _get_vpk_cache_key(vpk_path: Path) -> str:
    """Generate a cache key based on vpk name + file size + mtime（+ 同名封面图指纹）。"""
    try:
        stat = vpk_path.stat()
        # Combine name, size, and mtime into a stable hash
        # 带上元数据缓存版本：解析逻辑升级后，旧缓存自动失效（见 _METADATA_VERSION）
        raw = (f"v{_METADATA_VERSION}.{tagger.RULES_VERSION}|"
               f"{vpk_path.name}|{stat.st_size}|{int(stat.st_mtime)}")
        # 把「与 vpk 同名的封面图」也纳入指纹：
        # 否则用户后补一张 myaddon.jpg 之后，磁盘缓存里那份 thumbnail_url=None 的
        # 元数据会一直被复用 —— 卡片永远显示不出图片（必须手动删缓存才行）。
        sidecar = _find_sidecar_thumbnail(vpk_path)
        if sidecar is not None:
            try:
                s = sidecar.stat()
                raw += f"|{sidecar.name}|{int(s.st_mtime)}"
            except Exception:
                raw += f"|{sidecar.name}"
        return hashlib.md5(raw.encode()).hexdigest()[:16]
    except Exception:
        return vpk_path.name


def _load_manifest_from_disk(cache_key: str) -> Optional[set[str]]:
    """Load a cached manifest from disk."""
    cache_file = _MANIFEST_CACHE_DIR / f"{cache_key}.json"
    if cache_file.exists():
        try:
            data = json.loads(cache_file.read_text(encoding='utf-8'))
            return set(data)
        except Exception:
            pass
    return None


def _save_manifest_to_disk(cache_key: str, manifest: set[str]):
    """Save a manifest to disk cache."""
    _MANIFEST_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = _MANIFEST_CACHE_DIR / f"{cache_key}.json"
    try:
        cache_file.write_text(json.dumps(list(manifest), ensure_ascii=False), encoding='utf-8')
    except Exception:
        pass


def _save_vpk_index_to_disk(cache_key: str, index: dict[str, tuple[int, int]]):
    """把 VPK 目录索引写入磁盘缓存（复用 `_get_vpk_index` 的格式与 key）。

    格式固定为 {'v': _INDEX_VERSION, 'files': {小写路径: [crc32, 长度]}}，
    文件名沿用 `_get_vpk_cache_key` 生成的 key —— 这样 `_get_vpk_data` 在一次 open 里
    产出的索引能被 `_get_vpk_index` 直接命中，旧磁盘缓存也照常可读。
    """
    try:
        _INDEX_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_file = _INDEX_CACHE_DIR / f"{cache_key}.json"
        cache_file.write_text(
            json.dumps({'v': _INDEX_VERSION, 'files': index}, ensure_ascii=False),
            encoding='utf-8',
        )
    except Exception:
        pass


def _load_metadata_from_disk(cache_key: str) -> Optional[dict]:
    """Load cached VPK metadata (title/author/cover/category/...) from disk.

    冷启动时避免重新打开每个 VPK：直接从磁盘 JSON 恢复元数据。
    """
    cache_file = _METADATA_CACHE_DIR / f"{cache_key}.json"
    if cache_file.exists():
        try:
            data = json.loads(cache_file.read_text(encoding='utf-8'))
            # 旧版本写的缓存直接忽略（重新解析）：否则新字段（如 category_tags）永远是空的
            if data.get('_meta_version') != _METADATA_VERSION:
                return None
            return data
        except Exception:
            pass
    return None


def _save_metadata_to_disk(cache_key: str, metadata: dict):
    """Persist VPK metadata to disk cache.

    排除 `_manifest` 字段——它体积大且已由 _MANIFEST_CACHE_DIR 单独缓存。
    """
    _METADATA_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = _METADATA_CACHE_DIR / f"{cache_key}.json"
    try:
        to_save = {k: v for k, v in metadata.items() if k != '_manifest'}
        to_save['_meta_version'] = _METADATA_VERSION
        cache_file.write_text(json.dumps(to_save, ensure_ascii=False), encoding='utf-8')
    except Exception:
        pass


def _parse_addoninfo_text(text: str) -> dict:
    result = {}
    for key, patterns in _ADDONINFO_PATTERNS.items():
        for pattern in patterns:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                result[key] = match.group(1).strip().strip('"').strip("'")
                break
    return result


def _parse_addoninfo(data: bytes) -> dict:
    text = None
    for enc in ['utf-8-sig', 'utf-8', 'utf-16-le', 'utf-16', 'shift-jis', 'gbk', 'latin-1']:
        try:
            text = data.decode(enc, errors='replace')
            if any(c.isalpha() for c in text[:200]):
                break
        except Exception:
            continue
    if text is None:
        text = data.decode('utf-8', errors='replace')
    return _parse_addoninfo_text(text.strip())


def _extract_manifest(path: Path) -> set[str]:
    """Extract file manifest from a VPK file."""
    manifest: set[str] = set()
    try:
        v = open_vpk(path.resolve())
        for p in v:
            if isinstance(p, str) and p.strip():
                manifest.add(p.lower().replace('\\', '/'))
        if not manifest and hasattr(v, 'tree') and isinstance(v.tree, dict):
            for p in v.tree:
                if isinstance(p, str) and p.strip():
                    manifest.add(p.lower().replace('\\', '/'))
    except Exception as e:
        print(f"[VPK] Error extracting manifest from {path.name}: {e}")
    return manifest


def _get_manifest(path: Path) -> set[str]:
    """Get VPK manifest from cache (in-memory then disk), parse on miss."""
    path_str = str(path.resolve())
    
    # 1. Check in-memory cache
    if path_str in _VPK_MANIFEST_CACHE:
        return _VPK_MANIFEST_CACHE[path_str]
    
    # 2. Check disk cache
    cache_key = _get_vpk_cache_key(path)
    disk_manifest = _load_manifest_from_disk(cache_key)
    if disk_manifest is not None:
        _VPK_MANIFEST_CACHE[path_str] = disk_manifest
        return disk_manifest
    
    # 3. Parse from VPK (slow)
    manifest = _extract_manifest(path)
    _VPK_MANIFEST_CACHE[path_str] = manifest
    _save_manifest_to_disk(cache_key, manifest)
    return manifest


def _has_addoninfo(path: Path) -> Optional[bool]:
    """VPK 里是否带 addoninfo.txt。读不出目录树时返回 None（未知，不据此报警）。

    这个文件决定了 L4D2 认不认这个 Mod：本地（addons 根目录）Mod 若缺它，
    游戏「附加内容」列表里不会出现，保存 addonlist.txt 时还会把它的条目
    无条件写回 "1" —— 软件里点的「禁用」在游戏里不生效。
    这里只做「告知 + 提供修复入口」，不再据此改写启停行为（见 inject_addoninfo）。
    """
    try:
        manifest = _get_manifest(path)
    except Exception:
        return None
    if not manifest:
        return None
    return any(e.rsplit('/', 1)[-1].lower() == 'addoninfo.txt' for e in manifest)


def _forget_vpk_caches(path: Path):
    """丢掉某个 VPK 的内存缓存（文件被重写之后必须调用）。

    磁盘缓存以「文件名+大小+mtime」为键，文件一改就自然失效；
    内存里这两张表按路径存，不手动清就会一直返回旧数据。
    """
    try:
        path_str = str(Path(path).resolve())
    except Exception:
        return
    _VPK_MANIFEST_CACHE.pop(path_str, None)
    _VPK_METADATA_CACHE.pop(path_str, None)
    _SIDECAR_CACHE.clear()


def _get_vpk_data(path: Path) -> dict:
    """Open VPK once and extract ALL data: manifest + metadata + cover. 
    This is the core optimization — one VPK open per file."""
    path_str = str(path.resolve())
    cache_key = _get_vpk_cache_key(path)
    
    # Check in-memory cache first
    if path_str in _VPK_METADATA_CACHE:
        return _VPK_METADATA_CACHE[path_str]
    
    # Check disk cache (cold-start speedup — avoid reopening every VPK)
    disk_meta = _load_metadata_from_disk(cache_key)
    if disk_meta is not None:
        _VPK_METADATA_CACHE[path_str] = disk_meta
        return disk_meta
    
    result = {
        'vpk_title': None, 'author': None, 'description': None,
        'version': None, 'category': None, 'category_tags': [], 'tags': [],
        'display_name': None, 'thumbnail_url': None,
        # 整套替换识别：{家族: {hit,total,names}}，见 tagger.coverage
        'coverage': {},
        '_manifest': None,  # will store parsed manifest to warm the manifest cache
    }
    
    v = None
    
    try:
        v = open_vpk(path.resolve())
        
        # ── 1+2. 单趟遍历目录树：一次拿到 addoninfo 条目、文件清单与冲突索引 ──
        # 旧实现里这段对 `for entry in v` 走了两趟（addoninfo 一趟、manifest 一趟），
        # 冲突检测稍后又调用 `_get_vpk_index` 二次 open_vpk 把同一棵目录树重新解析一遍。
        # 现在同一次 open 内顺带产出 {路径: (crc32, 长度)} 索引并写入索引缓存，
        # 让后面的 `_get_vpk_index` 直接命中、不再 open 第二次。
        addoninfo_files = []
        manifest_paths: set[str] = set()
        vpk_index: dict[str, tuple[int, int]] = {}
        tree = getattr(v, 'tree', None)
        tree_readable = isinstance(tree, dict)
        if tree_readable:
            for entry, meta in tree.items():
                if not isinstance(entry, str) or not entry.strip():
                    continue
                if 'addoninfo' in entry.lower():
                    addoninfo_files.append(entry)
                rel = entry.lower().replace('\\', '/')
                manifest_paths.add(rel)
                try:
                    _preload, crc, preload_len, _arch, _off, length = meta
                    vpk_index[rel] = (
                        int(crc) if crc else -1,
                        int(length) + int(preload_len or 0),
                    )
                except Exception:
                    pass
        else:
            # 兜底：目录树不可迭代时退回按名字遍历（拿不到 CRC，索引留空）
            for entry in v:
                if isinstance(entry, str) and entry.strip():
                    if 'addoninfo' in entry.lower():
                        addoninfo_files.append(entry)
                    manifest_paths.add(entry.lower().replace('\\', '/'))

        for name in (addoninfo_files if addoninfo_files else ['addoninfo.txt']):
            try:
                if v.get_file(name):
                    fp = v.get_file(name)
                    parsed = _parse_addoninfo(fp.read())
                    if parsed.get('title'):
                        result['vpk_title'] = parsed['title']
                        result['author'] = parsed.get('author')
                        result['description'] = parsed.get('description')
                        result['version'] = parsed.get('version')
                        result['category'] = parsed.get('type')
                        if 'tags' in parsed:
                            result['tags'] = [t.strip() for t in parsed['tags'].split(',')]
                        if result['vpk_title']:
                            result['display_name'] = result['vpk_title']
                        break
            except Exception:
                continue
        
        # 索引入库：内存缓存 + 磁盘缓存（复用 `_get_vpk_index` 的格式与 key）。
        # 目录树读成功就写（即便为空），与 `_get_vpk_index` 的语义一致——避免下次再 open。
        if tree_readable:
            _VPK_INDEX_CACHE[path_str] = vpk_index
            _save_vpk_index_to_disk(cache_key, vpk_index)

        # Warm the manifest cache
        if manifest_paths:
            _VPK_MANIFEST_CACHE[path_str] = manifest_paths
            _save_manifest_to_disk(cache_key, manifest_paths)
            result['_manifest'] = manifest_paths
            
            # 分类交给 tagger：按 57 个人工标注样本校准过的规则判定（见 tagger.py）。
            # reader 只在「纯脚本 Mod」时才被调用，用来判断它其实是音效包这类情况。
            def _read_inner(name: str, _v=v):
                fp = _v.get_file(name)
                return fp.read() if fp else b''

            tag_list, _degraded, cov = tagger.classify_full(manifest_paths, reader=_read_inner)
            result['category_tags'] = tag_list
            result['coverage'] = cov
        
        # ── 3. Extract cover image (lazy — only if not cached) ──
        cached_cover = _get_vpk_cover_cached_path(cache_key)
        if cached_cover:
            result['thumbnail_url'] = f'/api/thumbnail?vpk_cover={cached_cover.name}'
        else:
            # Try to extract cover from already-open VPK：
            # 先试约定路径，再从文件清单里兜底找（见 _cover_candidates_from_manifest）
            candidates = list(_VPK_COVER_NAMES) + _cover_candidates_from_manifest(manifest_paths)
            for cover_name in candidates:
                try:
                    if v.get_file(cover_name):
                        fp = v.get_file(cover_name)
                        data = fp.read()
                        ext = Path(cover_name).suffix.lower()
                        if ext in ('.jpg', '.jpeg'):
                            ext = '.jpg'
                        elif ext == '.tga':
                            continue  # Skip TGA
                        _VPK_CACHE_DIR.mkdir(parents=True, exist_ok=True)
                        out_path = _VPK_CACHE_DIR / f'{cache_key}{ext}'
                        out_path.write_bytes(data)
                        result['thumbnail_url'] = f'/api/thumbnail?vpk_cover={out_path.name}'
                        break
                except Exception:
                    continue
            # 没有常规封面图：角色/皮肤类 Mod 常只带 VGUI 立绘贴图（.vtf），
            # 从里面解一张当预览，避免这类本地 Mod 永远显示空白占位。
            if not result.get('thumbnail_url') and any(
                p.startswith('materials/vgui/') and p.endswith('.vtf') for p in manifest_paths
            ):
                portrait = _extract_vgui_portrait_cover(v, cache_key)
                if portrait:
                    result['thumbnail_url'] = f'/api/thumbnail?vpk_cover={portrait.name}'
    
    except Exception as e:
        print(f"[VPK] Error reading {path.name}: {e}")
        # 记下「这个包读不出来」。下面还会尽量从字节流里捞标题，但 unreadable
        # 必须留下来 —— 否则界面上它和正常包长得一模一样，用户只会觉得
        # "我明明装了，软件里没有"或者"装了但没生效"。
        result['unreadable'] = True
        result['unreadable_reason'] = f'{type(e).__name__}: {e}'
        # Raw binary fallback for metadata only.
        # addoninfo 位于 VPK 前部（header + 目录区/preload），只读文件开头即可，
        # 避免对超大文件整文件读取 + 解码 + 正则扫描（会灾难性回溯，拖慢扫描）。
        try:
            with open(path, 'rb') as f:
                raw = f.read(1_000_000)  # 前 1MB，足够覆盖 addoninfo 元数据
            for enc in ['utf-8', 'latin-1', 'gbk', 'shift-jis']:
                try:
                    decoded = raw.decode(enc, errors='replace')
                    if any(c.isalpha() for c in decoded[100:300]):
                        parsed = _parse_addoninfo_text(decoded)
                        if parsed.get('title'):
                            result['vpk_title'] = parsed['title']
                            result['author'] = parsed.get('author')
                            if result['vpk_title']:
                                result['display_name'] = result['vpk_title']
                            break
                except Exception:
                    continue
        except Exception:
            pass
    
    # VPK handle cleaned up automatically by Python GC
    
    # Friendly name fallback
    if not result['display_name']:
        stem = path.stem
        if not (stem.isdigit() and len(stem) >= 8):
            friendly = stem.replace('_', ' ').replace('-', ' ')
            friendly = re.sub(r'\s+', ' ', friendly).strip()
            if friendly:
                result['display_name'] = friendly.title() if friendly else None
    
    # 分类兜底：VPK 头损坏 / 条目名非 UTF-8 时上面会抛异常或给出空清单，
    # 退化成字节流关键词扫描，至少还能判出大类（旧版这种情况直接没有标签）。
    if not result.get('category_tags'):
        tag_list, _degraded, _cov = tagger.classify_full(None, vpk_path=path)
        result['category_tags'] = tag_list

    _VPK_METADATA_CACHE[path_str] = result
    _save_metadata_to_disk(cache_key, result)
    return result


def _get_metadata(path: Path) -> dict:
    """Get VPK metadata from cache or parse on miss. Wrapper for _get_vpk_data."""
    data = _get_vpk_data(path)
    # Return a copy without the internal _manifest field
    return {k: v for k, v in data.items() if k != '_manifest'}




def _get_vpk_cover_cached_path(cache_key: str) -> Optional[Path]:
    """Check if cover is already cached on disk."""
    _VPK_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cached_jpg = _VPK_CACHE_DIR / f'{cache_key}.jpg'
    cached_png = _VPK_CACHE_DIR / f'{cache_key}.png'
    if cached_jpg.exists():
        return cached_jpg
    if cached_png.exists():
        return cached_png
    return None


# VGUI 立绘里这些名字多半是 HUD 面板/计分板，不适合当封面。
# 注意：s_panel_<角色> 虽然也在 HUD 里出现，但它其实是**角色立绘**，要保留
# （角色/皮肤类 Mod 常只带它），只做降权，不作为排除项。
_VGUI_PORTRAIT_SKIP = ('hud', 'scoreboard')


def _pick_vgui_portrait_entries(v) -> list:
    """从 VPK 里挑出可能是角色立绘的 VGUI 贴图（原始大小写路径），按可信度排序。

    只认 materials/vgui/ 下的 .vtf，排除真正 HUD；s_panel/lobby/incap 变体降权
    但仍可用（很多皮肤 Mod 只带这些）。任何异常返回空列表（不让扫描崩）。
    """
    scored = []
    try:
        for e in v:
            s = str(e)
            low = s.lower()
            if not low.endswith('.vtf') or not low.startswith('materials/vgui/'):
                continue
            if low.startswith('materials/vgui/hud/'):
                continue
            base = low.rsplit('/', 1)[-1]
            if any(k in base for k in _VGUI_PORTRAIT_SKIP):
                continue
            # 普通 HUD 面板（panel_xxx）排除；但 s_panel_<角色> 是角色立绘，保留
            if 'panel_' in base and not base.startswith('s_panel'):
                continue
            penalty = 0
            if base.startswith('s_panel'):
                penalty += 1
            if 'lobby' in base:
                penalty += 2
            if 'incap' in base:
                penalty += 1
            scored.append((penalty, len(s), s))
        scored.sort()
        return [c[2] for c in scored]
    except Exception:
        return []


def _extract_vgui_portrait_cover(v, cache_key: str) -> Optional[Path]:
    """无常规封面时，从 VPK 内的 VGUI 立绘贴图解一张 PNG 当封面（解出后磁盘缓存）。"""
    try:
        from .vtf import decode_vtf
    except Exception:
        return None
    for name in _pick_vgui_portrait_entries(v):
        try:
            fp = v.get_file(name)
            if not fp:
                continue
            png = decode_vtf(fp.read())
            if not png:
                continue
            _VPK_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            out_path = _VPK_CACHE_DIR / f'{cache_key}.png'
            out_path.write_bytes(png)
            return out_path
        except Exception:
            continue
    return None


def _extract_vpk_cover(v: vpk_lib.VPK, cache_key: str) -> Optional[Path]:
    """Extract cover image from an already-open VPK object."""
    _VPK_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    
    for cover_name in _VPK_COVER_NAMES:
        try:
            if v.get_file(cover_name):
                fp = v.get_file(cover_name)
                data = fp.read()
                ext = Path(cover_name).suffix.lower()
                if ext in ('.jpg', '.jpeg'):
                    ext = '.jpg'
                elif ext == '.tga':
                    ext = '.png'  # Will skip below since we don't handle TGA
                    continue
                out_path = _VPK_CACHE_DIR / f'{cache_key}{ext}'
                out_path.write_bytes(data)
                return out_path
        except Exception:
            continue
    return None


def _is_conflict_file(file_path: str) -> bool:
    file_name = file_path.rsplit('/', 1)[-1] if '/' in file_path else file_path
    if file_name in _NON_CONFLICT_FILES:
        return False
    for prefix in _NON_CONFLICT_PREFIXES:
        if file_path.startswith(prefix):
            return False
    return True


def _conflict_fingerprint(mods: list[ModInfo], addons_path: Optional[str] = None) -> str:
    """冲突结果取决于「启用集合 + 每个 VPK 的身份 + 游戏路径」。

    除了名称和启用状态，还要带上 size/mtime：用户在工坊更新了某个 Mod
    （同名同启用状态、内容却变了）时必须重算，否则会一直复用旧的冲突结果。
    """
    parts = sorted(
        f"{m.name}:{'1' if m.enabled else '0'}:{m.size_bytes}:{m.last_modified or ''}"
        for m in mods
    )
    raw = '|'.join(parts) + f"@{addons_path or ''}"
    return hashlib.md5(raw.encode()).hexdigest()


def _looks_like_zip(path: Path) -> bool:
    """文件头是 PK\\x03\\x04：多半是 .zip 被改名成 .vpk。"""
    try:
        with open(path, 'rb') as fh:
            return fh.read(4) == b'PK\x03\x04'
    except OSError:
        return False


def _get_vpk_index(path: Path) -> dict[str, tuple[int, int]]:
    """VPK 目录树索引：{小写路径: (crc32, 字节数)}。

    比老的 `_get_manifest()` 只多读目录项里的 CRC32 字段，不解压任何内容。
    有了 CRC 才能判断「两个 Mod 带的同名文件是不是同一份内容」以及
    「某个文件是不是官方原版副本」—— 这两条是老逻辑 99% 误报的来源。
    """
    path_str = str(path.resolve())
    cached = _VPK_INDEX_CACHE.get(path_str)
    if cached is not None:
        return cached

    cache_key = _get_vpk_cache_key(path)
    cache_file = _INDEX_CACHE_DIR / f"{cache_key}.json"
    if cache_file.exists():
        try:
            raw = json.loads(cache_file.read_text(encoding='utf-8'))
            if raw.get('v') == _INDEX_VERSION:
                out = {p: (int(v[0]), int(v[1])) for p, v in (raw.get('files') or {}).items()}
                _VPK_INDEX_CACHE[path_str] = out
                return out
        except Exception:
            pass

    out: dict[str, tuple[int, int]] = {}
    try:
        v = open_vpk(path.resolve())
        for key, meta in (v.tree or {}).items():
            if not isinstance(key, str) or not key.strip():
                continue
            preload, crc, preload_len, _arch, _off, length = meta
            out[key.lower().replace('\\', '/')] = (
                int(crc) if crc else -1,
                int(length) + int(preload_len or 0),
            )
        _save_vpk_index_to_disk(cache_key, out)
    except Exception as e:
        # 最常见的一种「打不开」其实是压缩包被改名成 .vpk（下载站常见），
        # 游戏同样加载不了；直接说清楚，省得用户以为管理器解析有 bug。
        if _looks_like_zip(path):
            print(f"[VPK] {path.name} 实际是 zip 压缩包（不是 VPK），游戏也不会加载它")
        else:
            print(f"[VPK] 索引失败 {path.name}: {e}")
    _VPK_INDEX_CACHE[path_str] = out
    return out


def _official_index_state(addons_path: Optional[str]) -> tuple[Optional[OfficialIndex], dict]:
    """返回（官方资源名单 or None，给界面看的基准状态）。

    「拿不到基准」不是报错，而是一种**静默降级**：`hard` 冲突要三个条件同时成立，
    其中一条是「路径在官方名单里」；名单缺失时 `severity_of()` 会把所有路径都当成
    私有路径，`hard` 整片降级成 `soft`（只进 `conflict_hints`）—— 界面上看起来就是
    「红点全没了」，却一句提示都没有。所以这里把「为什么没有基准」分三档带出去，
    让 `/api/status` 能如实告诉用户当前处在降级状态。

    三种情况：没配 addons 路径 / pak01_dir.vpk 不存在 / pak01_dir.vpk 解析失败。

    读 pak01 的目录树约 50ms，按 pak 的 mtime 缓存在进程内（与冲突判定共用
    `_OFFICIAL_INDEX_CACHE`）；命中缓存时这里只多一次 stat，不会重读文件。
    """
    status: dict = {
        'available': False,
        'reason': '',
        'message': '',
        'path': None,
        'entries': 0,
    }

    if not addons_path:
        status['reason'] = 'addons_not_configured'
        status['message'] = '还没有设置 addons 目录，无法定位游戏本体'
        return None, status

    try:
        game_root = Path(addons_path).resolve().parent.parent
    except Exception as e:
        status['reason'] = 'addons_not_configured'
        status['message'] = f'addons 路径无法解析：{e}'
        return None, status

    pak = game_root / 'left4dead2' / 'pak01_dir.vpk'
    status['path'] = str(pak)
    try:
        mtime = pak.stat().st_mtime
    except Exception:
        status['reason'] = 'pak_not_found'
        status['message'] = f'找不到游戏本体资源包 {pak}'
        return None, status

    key = str(pak)
    hit = _OFFICIAL_INDEX_CACHE.get(key)
    if hit is not None and hit[0] == mtime:
        status['available'] = True
        status['entries'] = len(getattr(hit[1], 'paths', ()) or ())
        return hit[1], status

    # 「解析失败」也按 mtime 记住：pak 下坏了的时候，每次 /api/status 都去撞一遍
    # 解析既白费 I/O，还会反复往日志里刷同一行错误。文件被修好（验证完整性）后
    # mtime 会变，这里自然重新尝试。
    failed = _OFFICIAL_INDEX_ERRORS.get(key)
    if failed is not None and failed[0] == mtime:
        status['reason'] = 'parse_failed'
        status['message'] = f'读取 {pak} 失败：{failed[1]}'
        return None, status

    try:
        idx = OfficialIndex.from_game(game_root)
    except Exception as e:
        print(f"[Conflict] 读取官方资源名单失败: {e}")
        _OFFICIAL_INDEX_ERRORS[key] = (mtime, str(e))
        status['reason'] = 'parse_failed'
        status['message'] = f'读取 {pak} 失败：{e}'
        return None, status
    _OFFICIAL_INDEX_ERRORS.pop(key, None)
    _OFFICIAL_INDEX_CACHE[key] = (mtime, idx)
    status['available'] = True
    status['entries'] = len(idx.paths)
    return idx, status


def _get_official_index(addons_path: Optional[str]):
    """游戏本体资源名单（含 CRC），用于识别「原版副本」和判断是否官方路径。

    只读 pak01_dir.vpk 的目录树，约 50ms；按 pak 的 mtime 缓存在进程内。
    addons_path = <game>/left4dead2/addons，往上两级就是游戏根目录。
    """
    return _official_index_state(addons_path)[0]


def official_baseline_status(addons_path: Optional[str]) -> dict:
    """官方基准是否可用 —— 供 `/api/status` 汇报、设置页提示「冲突判定已降级」。

    返回 `{available, reason, message, path, entries}`：
    `reason` 是机器可读的档位（addons_not_configured / pak_not_found / parse_failed），
    `message` 是给用户看的一句话（带可复制的路径），`entries` 是名单条目数（可用时）。

    走的是冲突判定同一份 mtime 进程缓存：正常情况下只多一次 stat。
    """
    return _official_index_state(addons_path)[1]


def _conflict_entry(c, reports: dict, indices: dict,
                    role_tags_by_name: Optional[dict] = None) -> dict:
    """给前端的一份冲突明细。files 只带前 12 个，避免 JSON 过大。

    c 是 conflict_engine.PairConflict；v2 起额外带类型（kind/kind_label）、
    多类型计数（kinds）、闪退风险（risk/reason）与处理建议（advice）。

    role_tags_by_name 是「mod 名 -> role_tags」的预计算映射：role_tags 只看包内
    文件集合，同一次扫描里每个包恒定，没必要为每条冲突明细重复计算（原热点，
    4626 次明细调用 → 4768 次 role_tags）。传 None 时回退到按索引现算。
    """
    other = c.other
    other_rep = reports.get(other)
    if role_tags_by_name is not None and other in role_tags_by_name:
        other_role_tags = role_tags_by_name[other]
    else:
        other_role_tags = role_tags(indices.get(other, {}))
    return {
        'other': other,
        'severity': c.severity,
        'count': len(c.files),
        'files': c.files[:12],
        'other_role': getattr(other_rep, 'role', 'art') if other_rep else 'art',
        'other_role_tags': other_role_tags,
        'kind': getattr(c, 'kind', 'other'),
        'kind_label': KIND_LABELS.get(getattr(c, 'kind', 'other'), getattr(c, 'kind', 'other')),
        'kinds': getattr(c, 'kinds', {}) or {},
        'risk': getattr(c, 'risk', 'low'),
        'reason': getattr(c, 'reason', ''),
        'advice': getattr(c, 'advice', {}) or {},
    }


def _vpk_content_signature(path: Path) -> Optional[tuple[int, str]]:
    """VPK 内容指纹：(条目数, 排序后「路径+CRC32+长度」的 MD5)。

    只读目录树，不解压任何内容。两份 VPK 指纹相同 = 携带的资源逐条一致，
    与文件名、打包时间、addoninfo 里写了什么无关 —— 这正是「工坊订阅 +
    手动拖进来的同一个包」的形态。

    元数据文件（addoninfo.txt / 封面 / readme）不参与比对：重打包工具常常
    重写这些，它们不影响游戏实际加载的资源。
    """
    try:
        idx = _get_vpk_index(path)
    except Exception:
        return None
    if not idx:
        return None
    items = [
        (p, fp) for p, fp in idx.items()
        if p.rsplit('/', 1)[-1] not in META_FILES
    ]
    if not items:
        return None
    items.sort()
    raw = '|'.join(f'{p}:{c[0]}:{c[1]}' for p, c in items)
    return len(items), hashlib.md5(raw.encode()).hexdigest()


def _normalize_title(title: Optional[str]) -> str:
    """用于「同名」比较的标题：压空白、转小写。太短的标题不参与（误报太多）。"""
    if not title:
        return ''
    t = re.sub(r'\s+', ' ', title).strip().lower()
    return t if len(t) >= 4 else ''


def _infer_workshop_id(mod: 'ModInfo') -> Optional[str]:
    """尽可能推断一个 Mod 对应的工坊物品 ID（用来区分「不同工坊物品恰好同名」）。

    - 工坊目录里的 Mod 直接有 `workshop_id`；
    - 放在 addons 根、但文件名本身就是纯数字（如 `3645157119.vpk`）的，
      多半是用户手动下载/挪出来的工坊物品，用文件名当 ID。
    """
    wid = getattr(mod, 'workshop_id', None)
    if wid:
        return str(wid)
    base = _normalize_mod_key(mod.name)  # 已去 .vpk / 小写
    if base.isdigit() and len(base) >= 6:
        return base
    return None


def _same_mod_identity(a: 'ModInfo', b: 'ModInfo') -> bool:
    """两个「同名」Mod 是否真的是同一个 Mod（只是版本/来源不同）。

    标题相同远不足以判定是同一个 Mod —— 社区里不同作者/不同工坊物品用同一套
    标题（甚至同一作者）很常见。这里再挡两道：
      1. 两边都能推断出工坊 ID 且**不同** → 不同工坊物品，不是重复；
      2. 两边都有作者且作者不同 → 不是同一个 Mod。
    只要有一条能证明「不是同一个」，就不算重复。
    """
    ida, idb = _infer_workshop_id(a), _infer_workshop_id(b)
    if ida and idb and ida != idb:
        return False
    au_a = (getattr(a, 'author', None) or '').strip().lower()
    au_b = (getattr(b, 'author', None) or '').strip().lower()
    if au_a and au_b and au_a != au_b:
        return False
    return True


def _duplicate_ref(mod: 'ModInfo', kind: str) -> dict:
    return {
        'name': mod.name,
        # 同名文件可能有两份（addons 根 + workshop），只有路径能唯一指认
        'path': mod.path,
        'title': mod.display_name,
        'is_workshop': mod.is_workshop,
        'workshop_id': mod.workshop_id,
        'kind': kind,
    }


def _detect_duplicates(mods: list['ModInfo']) -> None:
    """标记「同一个 Mod 装了两份」的条目。

    判据两档：
      content  两份 VPK 的资源条目（路径 + CRC + 长度）完全一致 —— 铁证；
      version  标题相同、内容不同，且一份来自工坊、一份来自外部 —— 多半是
               同一个 Mod 的两个版本，一起提示让用户决定留哪份。

    为什么单独做而不并进冲突检测：冲突引擎认为「逐字节一致」是无害覆盖，
    直接跳过（见 analyze 里 len(fingerprints) >= 2 的判断）。对资源争夺来说
    这个结论没错，但「装了两份同一 Mod」本身是要提醒的 —— 游戏会各加载一遍。

    性能：先按体积分组，只有体积撞上了才读 VPK 目录树（走磁盘索引缓存），
    正常库（几十个 Mod）里体积相同的组通常只有个位数。
    """
    for mod in mods:
        mod.duplicates = []
        mod.duplicate_kind = None

    if len(mods) < 2:
        return

    linked: set[frozenset] = set()

    def link(a: 'ModInfo', b: 'ModInfo', kind: str) -> None:
        key = frozenset((a.name, b.name))
        if key in linked:
            return
        linked.add(key)
        a.duplicates.append(_duplicate_ref(b, kind))
        b.duplicates.append(_duplicate_ref(a, kind))

    # 1) 内容完全一致（先按体积筛，避免给整库算指纹）
    by_size: dict[int, list['ModInfo']] = defaultdict(list)
    for mod in mods:
        if mod.size_bytes > 0:
            by_size[mod.size_bytes].append(mod)

    by_sig: dict[tuple[int, str], list['ModInfo']] = defaultdict(list)
    for group in by_size.values():
        if len(group) < 2:
            continue
        for mod in group:
            sig = _vpk_content_signature(Path(mod.path))
            if sig is not None:
                by_sig[sig].append(mod)

    for group in by_sig.values():
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                link(group[i], group[j], 'content')

    # 2) 同名不同内容，且跨来源（只在工坊 × 外部之间提示，避免同来源变体互报）
    by_title: dict[str, list['ModInfo']] = defaultdict(list)
    for mod in mods:
        title = _normalize_title(mod.vpk_title or mod.display_name)
        if title:
            by_title[title].append(mod)

    for group in by_title.values():
        if len(group) < 2 or len({m.is_workshop for m in group}) < 2:
            continue
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                # 标题相同还不够：必须是「同一个 Mod」才有意义。
                # 不同工坊物品 ID / 不同作者 → 只是撞了标题，不能判重复。
                if not _same_mod_identity(group[i], group[j]):
                    continue
                link(group[i], group[j], 'version')

    for mod in mods:
        if mod.duplicates:
            mod.duplicate_kind = (
                'content' if any(d['kind'] == 'content' for d in mod.duplicates) else 'version'
            )


def _detect_conflicts(mods: list[ModInfo], addons_path: Optional[str] = None):
    """冲突检测：只看启用中的 Mod，基于 VPK 目录树（路径 + CRC + 长度）。

    与旧实现（纯路径重名）相比，判定分五档：

      hard    双方都改过同一条官方资源、内容还不同 → 红色告警，只能一个生效
      script  共享脚本 / 库重名 → 红色告警，功能可能被顶掉
      copy    一方带的是官方原版副本（逐字节相同）→ 提示，只会单向抹掉另一方
      entry   单实例入口文件（director_base_addon.nut 等）→ L4D2 结构限制，提示
      soft    私有路径重名（同系列地图共用素材）→ 提示

    只有 hard / script 会写进 `mod.conflicts`（前端红点、冲突筛选都读它），
    其余进 `mod.conflict_hints`，在冲突详情里折叠展示。
    """
    for mod in mods:
        mod.conflicts = []
        mod.conflict_details = []
        mod.conflict_hints = []
        mod.role_tags = []
        mod.crash_risk = 'low'
        mod.crash_with = ''
        mod.crash_reason = ''
        mod.crash_files = []
        mod.crash_bundle = ''
        mod.crash_advice = {}
        # 刻意**不**在这里清 unreadable / unreadable_reason：
        # 「这个包读不出来」是事实，不是冲突检测的中间结果。每轮重算都清一遍，
        # 坏包就会在界面上看起来一切正常，用户永远不知道它其实没被识别。

    enabled_mods = [m for m in mods if m.enabled]
    if len(enabled_mods) < 2:
        return

    # 1) 读索引（坏包标记为 unreadable，不再像以前那样静默当空清单）
    indices: dict[str, dict[str, tuple[int, int]]] = {}
    role_tags_by_name: dict[str, list[str]] = {}
    for mod in enabled_mods:
        try:
            idx = _get_vpk_index(Path(mod.path))
        except Exception:
            idx = {}
        if not idx:
            mod.unreadable = True
            if not mod.unreadable_reason:
                mod.unreadable_reason = 'VPK 目录树读取失败（包可能损坏、被截断，或者不是标准的 VPK）'
            continue
        indices[mod.name] = idx
        mod.role = detect_role(idx)
        mod.role_tags = role_tags(idx)
        role_tags_by_name[mod.name] = mod.role_tags

    if len(indices) < 2:
        return

    # 2) 判定（labels 用于闪退风险提示里的友好名）
    official = _get_official_index(addons_path)
    labels = {m.name: (m.display_name or Path(m.name).stem) for m in enabled_mods}
    reports = analyze_conflicts(
        indices,
        official if official is not None else frozenset(),
        labels=labels,
    )

    # 3) 写回
    for mod in enabled_mods:
        rep = reports.get(mod.name)
        if rep is None:
            continue
        # 包级闪退风险（与路径冲突无关，也要展示）
        mod.crash_risk = getattr(rep, 'crash_risk', 'low')
        mod.crash_with = getattr(rep, 'crash_with', '')
        mod.crash_reason = getattr(rep, 'crash_reason', '')
        mod.crash_files = list(getattr(rep, 'crash_files', []) or [])
        mod.crash_bundle = getattr(rep, 'crash_bundle', '')
        mod.crash_advice = dict(getattr(rep, 'crash_advice', {}) or {})

        alerts: list[dict] = []
        hints: list[dict] = []
        for c in rep.conflicts:
            item = _conflict_entry(c, reports, indices, role_tags_by_name)
            (alerts if c.severity in _ALERT_SEVERITIES else hints).append(item)
        for c in rep.copies:
            hints.append(_conflict_entry(c, reports, indices, role_tags_by_name))
        for c in rep.entries:
            hints.append(_conflict_entry(c, reports, indices, role_tags_by_name))
        for c in rep.overlaps:
            hints.append(_conflict_entry(c, reports, indices, role_tags_by_name))

        # 严重度从高到低，同级按涉及文件数排序
        order = {SEVERITY_HARD: 0, SEVERITY_SCRIPT: 1, SEVERITY_COPY: 2,
                 SEVERITY_ENTRY: 3, SEVERITY_SOFT: 4}
        alerts.sort(key=lambda d: (order.get(d['severity'], 9), -d['count']))
        hints.sort(key=lambda d: (order.get(d['severity'], 9), -d['count']))

        mod.conflict_details = alerts
        mod.conflict_hints = hints
        mod.conflicts = sorted({d['other'] for d in alerts})


def _make_friendly_name(filename: str) -> Optional[str]:
    stem = Path(filename).stem
    if stem.isdigit() and len(stem) >= 8:
        return None
    friendly = stem.replace('_', ' ').replace('-', ' ')
    friendly = re.sub(r'\s+', ' ', friendly).strip()
    return friendly.title() if friendly else None


# ── 缓存体积统计与回收 ────────────────────────────────────────────
# 缓存文件名就是 VPK 指纹（见 _get_vpk_cache_key：名称 + 大小 + mtime + 同名封面指纹）。
# VPK 一被改写（1.1 起的「一键更新」就是覆盖原文件），mtime 变了 → 指纹变了 → 另写一组缓存，
# 旧的那组从此不会被读到，也没人删。实测一台机器累积到 178MB / 439 个封面文件。
# 所以「还活着」的唯一判据是：这个缓存键现在还对得上某个现存 VPK；对不上的就是孤儿。
_CACHE_KINDS = (
    ('covers', _VPK_CACHE_DIR),
    ('index', _INDEX_CACHE_DIR),
    ('metadata', _METADATA_CACHE_DIR),
    ('manifests', _MANIFEST_CACHE_DIR),
)


def _iter_addon_vpks(addons_path: str):
    """枚举 addons 根目录 + addons/workshop（含子目录）下的 VPK，与扫描规则一致。"""
    root = Path(addons_path)
    try:
        for p in root.glob('*.vpk'):
            if p.is_file():
                yield p
    except OSError:
        pass

    workshop = root / 'workshop'
    if not workshop.exists():
        return
    try:
        for p in workshop.glob('*.vpk'):
            if p.is_file():
                yield p
        for item in workshop.iterdir():
            if item.is_dir():
                for p in item.glob('*.vpk'):
                    if p.is_file():
                        yield p
    except OSError:
        pass


def _cache_dir_usage(path: Path) -> tuple[int, int]:
    """返回 (文件数, 字节数)，目录不存在按 0 算。"""
    files = 0
    total = 0
    try:
        with os.scandir(path) as it:
            for entry in it:
                try:
                    if entry.is_file():
                        files += 1
                        total += entry.stat().st_size
                except OSError:
                    continue
    except OSError:
        pass
    return files, total


def cache_stats() -> dict:
    """各缓存目录的体积与文件数（只统计，不删除）。"""
    dirs: dict[str, dict] = {}
    total_bytes = 0
    total_files = 0
    for name, path in _CACHE_KINDS:
        files, size = _cache_dir_usage(path)
        dirs[name] = {'path': str(path), 'files': files, 'bytes': size}
        total_bytes += size
        total_files += files
    return {'total_bytes': total_bytes, 'total_files': total_files, 'dirs': dirs}


def cache_gc(addons_path: Optional[str] = None) -> dict:
    """删掉已经找不到对应 VPK 的缓存文件。

    宁可少删也不误删：addons 路径没配、或在那下面一个 VPK 都没枚举到
    （盘没挂上 / 游戏被移走 / 路径填错）时直接拒绝，绝不清空整个缓存目录。
    """
    stats = cache_stats()
    if not addons_path:
        return {'ok': False, 'reason': '还没有配置 addons 目录，已跳过清理',
                'removed_files': 0, 'freed_bytes': 0, **stats}

    vpk_paths = list(_iter_addon_vpks(addons_path))
    if not vpk_paths:
        return {'ok': False, 'reason': f'在 {addons_path} 下一个 VPK 都没找到，已跳过清理',
                'removed_files': 0, 'freed_bytes': 0, **stats}

    live: set[str] = set()
    for p in vpk_paths:
        try:
            live.add(_get_vpk_cache_key(p))
        except Exception:
            continue

    removed_files = 0
    freed_bytes = 0
    for _name, path in _CACHE_KINDS:
        try:
            entries = list(os.scandir(path))
        except OSError:
            continue
        for entry in entries:
            try:
                if not entry.is_file():
                    continue
                if entry.name.rsplit('.', 1)[0] in live:
                    continue
                size = entry.stat().st_size
                os.remove(entry.path)
                removed_files += 1
                freed_bytes += size
            except OSError:
                continue

    return {
        'ok': True,
        'removed_files': removed_files,
        'freed_bytes': freed_bytes,
        'live_keys': len(live),
        **cache_stats(),
    }




class AddonListWriteError(RuntimeError):
    """写 addonlist.txt 失败（只读 / 被占用 / 权限不足）。

    以前这种失败只在后端 print 一行就过去了，接口照样回「已应用 N 项」——
    用户看到软件里已经禁用，进游戏却还在加载。必须让调用方知道文件没写成。
    """

    def __init__(self, path: str, reason: str):
        self.path = path
        self.reason = reason
        super().__init__(f'写入 addonlist.txt 失败（{path}）：{reason}')


class ModScanner:
    def __init__(self, addons_path: Optional[str] = None):
        self._addons_path = None
        if addons_path:
            self.set_addons_path(addons_path)
        self._load_config()
        # 「软件里手动设置的启用状态」缓存（权威来源，见 _resolve_enabled）
        self._pref_cache: Optional[dict[str, bool]] = None
        # 偏好键的归一化索引：兼容历史数据里的 mod- 前缀 / 缺扩展名 / 大小写差异
        self._pref_norm_index: dict[str, bool] = {}
        self._pref_cache_ts: float = 0.0
        self._pref_lock = threading.Lock()
        # 最近一次写 addonlist.txt 失败的原因（None = 上次写成功/还没写过）
        self._last_addonlist_error: Optional[str] = None
        # 最近一次写 addonlist.txt 得到的内容指纹。写文件时不立刻落盘，
        # 而是由调用方连同偏好/脏标记合并成一次 data.json 写（见 set_mods_states）。
        self._last_addonlist_fingerprint: Optional[str] = None

    def last_addonlist_error(self) -> Optional[str]:
        """最近一次写 addonlist.txt 的失败原因（供路由层如实回报给界面）。"""
        return self._last_addonlist_error

    def _get_addons_path_from_store(self) -> Optional[str]:
        """Get addons path from unified data store."""
        return get_addons_path()

    def _get_config_path(self) -> Path:
        return _CACHE_DIR / 'config.json'

    def _get_addonlist_path(self) -> Optional[Path]:
        if not self._addons_path:
            return None
        return Path(self._addons_path).parent / 'addonlist.txt'

    def _read_addonlist(self) -> dict[str, bool]:
        result = {}
        addonlist_path = self._get_addonlist_path()
        if not addonlist_path or not addonlist_path.exists():
            return result
        try:
            text = addonlist_path.read_text(encoding='utf-8-sig', errors='surrogateescape')
            for line in text.splitlines():
                line = line.strip()
                if not line or line in ('{', '}') or line.startswith('"AddonList"'):
                    continue
                match = re.match(r'^"([^"]+)"\s+"(\d+)"', line)
                if match:
                    # 游戏用系统 ANSI 代码页写中文名（UTF-8 解析不出来 → 代理字符），
                    # 这里先还原成真正的 Unicode 名字，后面的匹配/比较才对得上磁盘文件名。
                    key = _decode_ansi_key(match.group(1)).replace('/', '\\')
                    result[key] = (match.group(2) == '1')
        except Exception as exc:
            # 读取/解析失败时不能静默：否则 _resolve_enabled() 拿不到偏好会默认「启用」，
            # 界面把 Mod 显示成开着、日志里却毫无痕迹，最难排查。
            print(f"[Addonlist] 读取 {addonlist_path} 失败: {exc}")
        return result

    def _read_addonlist_text(self) -> str:
        """读取 addonlist.txt 的原始文本。

        用 surrogateescape 保留「无法按 UTF-8 解码」的字节（例如游戏按 ANSI 写入的
        中文文件名），这样写回时能原样还原，不会把整份列表写成乱码。
        """
        addonlist_path = self._get_addonlist_path()
        if not addonlist_path or not addonlist_path.exists():
            return ''
        try:
            return addonlist_path.read_text(encoding='utf-8-sig', errors='surrogateescape')
        except Exception:
            return ''

    def _addonlist_fingerprint(self) -> str:
        """addonlist.txt 的「内容指纹」（原始字节的 md5），文件不存在/读不到时返回 ''。

        用来区分「软件自己写的文件」和「被外部改过的文件」：
        软件每次写文件都会记录指纹，因此指纹对不上就说明文件被游戏（退出时写回）、
        Steam 云同步或手动编辑改过 —— 详见 get_pending_addonlist_changes()。
        """
        addonlist_path = self._get_addonlist_path()
        if not addonlist_path or not addonlist_path.exists():
            return ''
        try:
            return hashlib.md5(addonlist_path.read_bytes()).hexdigest()
        except Exception:
            return ''

    def _write_addonlist(self, entries: dict[str, bool], record_state: bool = True) -> bool:
        """把 entries 里的启用状态写回 addonlist.txt（只改匹配到的行，其余原样保留）。

        返回是否真的写成功了。失败原因记在 self._last_addonlist_error 里 ——
        调用方必须据此决定要不要告诉界面「这次没生效」，而不是照样回一句成功。

        ``record_state=False`` 时**不**立刻把内容指纹写进 data.json，而是留在
        `self._last_addonlist_fingerprint` 里，由调用方和别的改动合并成一次写盘
        （见 set_mods_states：一次切换原本要写 3 次 data.json）。

        以前是「用解析结果重建整个文件」：只要某个条目解析不到（编码差异、格式变体），
        它就会从文件里消失 —— 游戏随后会把「文件里不存在的 addon」当成默认启用写回，
        表现就是用户反馈的「软件里禁用了，启动一次游戏后又变回启用」。
        """
        addonlist_path = self._get_addonlist_path()
        if not addonlist_path:
            self._last_addonlist_error = '还没有配置 addons 目录，找不到 addonlist.txt'
            return False
        try:
            addonlist_path.parent.mkdir(parents=True, exist_ok=True)

            old_text = self._read_addonlist_text()
            if not old_text and addonlist_path.exists():
                # 文件存在却读不出内容（异常）→ 宁可不写，也不要覆盖掉用户的配置
                print("[AddonList] Refuse to overwrite: existing file could not be read")
                self._last_addonlist_error = (
                    'addonlist.txt 存在但读不出内容（可能被游戏占用），为避免覆盖你的配置，本次没有写入'
                )
                return False

            had_bom = False
            try:
                had_bom = addonlist_path.read_bytes()[:3] == b'\xef\xbb\xbf'
            except Exception:
                had_bom = False

            lines = old_text.splitlines() if old_text else []
            # 文件里已有内容时，按它自身的编码写新条目（游戏用 ANSI，就是 GBK 字节）
            ansi_encoding = _detect_ansi_encoding(old_text)
            used: set = set()
            out: list = []
            seen_header = False

            for line in lines:
                s = line.strip()
                if s.startswith('"AddonList"'):
                    seen_header = True
                if s and s not in ('{', '}') and not s.startswith('"AddonList"'):
                    m = re.match(r'^"([^"]+)"\s+"(\d+)"', s)
                    if m:
                        raw_key = m.group(1)
                        # 关键：把 ANSI（GBK）形式的中文条目名也还原出来比对，
                        # 否则匹配不到游戏写的那一行 → 会追加一条游戏看不懂的 UTF-8 条目，
                        # 游戏仍按自己那条（1）执行 → 「软件里禁用了，游戏里没禁用」。
                        norm_key = _decode_ansi_key(raw_key).replace('/', '\\')
                        if norm_key in entries:
                            used.add(norm_key)
                            # 原样保留文件里的 key 写法（游戏只认它自己那种编码）
                            out.append(f'\t"{raw_key}"\t\t"{"1" if entries[norm_key] else "0"}"')
                            continue
                out.append(line)

            missing = sorted(k for k in entries if k not in used)
            new_lines = [
                '\t"' + _encode_key_for(ansi_encoding, k) + '"\t\t"' + ('1' if entries[k] else '0') + '"'
                for k in missing
            ]

            if not seen_header:
                # 文件不存在/内容为空 → 按游戏的标准格式新建
                out = ['"AddonList"', '{'] + new_lines + ['}']
            elif new_lines:
                # 插到结尾的 '}' 之前
                insert_at = len(out)
                if out and out[-1].strip() == '}':
                    insert_at = len(out) - 1
                out[insert_at:insert_at] = new_lines

            text = '\n'.join(out) + '\n'
            data = text.encode('utf-8', errors='surrogateescape')
            if had_bom:
                data = b'\xef\xbb\xbf' + data

            # 写盘兜底：把「马上要被覆盖」的当前内容先存一份历史快照（md5 去重 + 轮转）。
            # 万一这次写错了、或之后又被游戏 / Steam 云覆盖，用户能一键回滚到这一步之前。
            self._snapshot_current_addonlist(addonlist_path)

            # 原子写：先写临时文件再替换，避免游戏/Steam 恰好读到半个文件
            tmp_path = addonlist_path.with_suffix('.tmp')
            tmp_path.write_bytes(data)
            tmp_path.replace(addonlist_path)

            # 记下「软件自己写出来的内容」：下次扫描时若指纹对不上，
            # 就说明文件被外部（游戏 / Steam 云 / 手动编辑）改过，需要把改动采纳回来。
            fingerprint = hashlib.md5(data).hexdigest()
            self._last_addonlist_fingerprint = fingerprint
            if record_state:
                try:
                    set_addonlist_state(fingerprint, str(addonlist_path))
                except Exception as e:
                    print(f"[AddonList] Failed to record fingerprint: {e}")
            self._last_addonlist_error = None
            return True
        except Exception as e:
            self._last_addonlist_error = f'{type(e).__name__}: {e}'
            print(f"[AddonList] Write failed: {e}")
            # 替换失败时把临时文件清掉，别在游戏目录里留下一个 addonlist.tmp
            try:
                tmp_path.unlink()
            except (OSError, UnboundLocalError):
                pass
            return False

    # ===== addonlist.txt 写盘兜底：自动历史快照 + 一键回滚 =====
    # 软件每次覆盖 addonlist.txt 前，先把「即将被覆盖」的当前内容留一份快照。
    # 目的：软件自身逻辑出错、或游戏 / Steam 云把文件改成用户不想要的状态时，
    # 用户还有一个「回到几步之前」的按钮 —— 和 data.json 的 .bak 同一套思路，
    # 只是这里保留多份、按内容去重，能回滚好几次而不只是上一版。

    def _history_dir(self) -> Path:
        return _ADDONLIST_HISTORY_DIR

    def _snapshot_current_addonlist(self, path: Path) -> None:
        """把当前 addonlist.txt 内容存一份历史快照（内容去重 + 轮转保留最近 N 份）。

        只在文件存在且非空时执行。任何失败都只打印、不抛出 —— 备份不该阻断
        主写入流程（磁盘满时用户更需要的是把新状态写下去）。
        """
        try:
            if not path.exists():
                return
            current = path.read_bytes()
            if not current:
                return
            digest = hashlib.md5(current).hexdigest()[:8]
            hist = self._history_dir()
            hist.mkdir(parents=True, exist_ok=True)
            existing = sorted(hist.glob('addonlist-*.txt'))
            # 与最近一份快照内容相同就不重复存，避免连续保存同一状态刷屏。
            if existing:
                try:
                    if hashlib.md5(existing[-1].read_bytes()).hexdigest()[:8] == digest:
                        return
                except OSError:
                    pass
            stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
            (hist / f'addonlist-{stamp}-{digest}.txt').write_bytes(current)
            self._rotate_addonlist_history()
        except OSError as exc:
            print(f'[AddonList] 历史快照失败（不影响本次写入）：{exc}')

    def _rotate_addonlist_history(self, limit: int | None = None) -> None:
        """历史快照只保留最近 `limit` 份（默认读用户配置，缺省 20），多余的从旧到新删掉。"""
        if limit is None:
            limit = self.get_addonlist_backup_config()['limit']
        try:
            files = sorted(self._history_dir().glob('addonlist-*.txt'))
            for old in files[:-limit]:
                try:
                    old.unlink()
                except OSError:
                    pass
        except OSError:
            pass

    def list_addonlist_backups(self) -> list:
        """列出 addonlist.txt 的历史快照（最新的在前），供界面展示与回滚。"""
        hist = self._history_dir()
        if not hist.exists():
            return []
        items = []
        for p in sorted(hist.glob('addonlist-*.txt'), reverse=True):
            try:
                st = p.stat()
            except OSError:
                continue
            parts = p.stem.split('-')
            created = None
            if len(parts) >= 4:
                try:
                    created = datetime.strptime(
                        f'{parts[1]}-{parts[2]}-{parts[3]}', '%Y%m%d-%H%M%S-%f'
                    ).isoformat()
                except ValueError:
                    created = None
            try:
                text = p.read_text(encoding='utf-8-sig', errors='surrogateescape')
                entries = sum(
                    1 for ln in text.splitlines()
                    if re.match(r'^\s*"[^"]+"\s+"\d+"', ln)
                )
            except OSError:
                entries = 0
            items.append({
                'id': p.name,
                'created_at': created or datetime.fromtimestamp(st.st_mtime).isoformat(),
                'size': st.st_size,
                'entries': entries,
            })
        return items

    def restore_addonlist_backup(self, backup_id: str) -> dict:
        """把指定历史快照写回 addonlist.txt（一键回滚）。

        写前会先给「当前内容」再留一份快照，所以回滚本身也能被再次回滚，不会丢东西。
        抛 FileNotFoundError（快照不存在）/ ValueError（非法 id / 未配置目录）。
        """
        # 只接受纯文件名（防路径穿越），且必须符合快照命名。
        safe = Path(backup_id).name
        if safe != backup_id or not re.fullmatch(
            r'addonlist-\d{8}-\d{6}-\d{6}-[0-9a-f]{8}\.txt', safe
        ):
            raise ValueError('非法的备份标识')
        src = self._history_dir() / safe
        if not src.exists():
            raise FileNotFoundError('备份不存在或已被清理')
        addonlist_path = self._get_addonlist_path()
        if not addonlist_path:
            raise ValueError('还没有配置 addons 目录，找不到 addonlist.txt')

        content = src.read_bytes()
        # 回滚前先把当前内容留一份快照，回滚也能撤销。
        self._snapshot_current_addonlist(addonlist_path)

        addonlist_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = addonlist_path.with_suffix('.tmp')
        tmp_path.write_bytes(content)
        tmp_path.replace(addonlist_path)

        fingerprint = hashlib.md5(content).hexdigest()
        self._last_addonlist_fingerprint = fingerprint
        self._last_addonlist_error = None
        try:
            set_addonlist_state(fingerprint, str(addonlist_path))
        except Exception as e:
            print(f'[AddonList] 回滚后记录指纹失败：{e}')
        # 让下一次扫描按磁盘上的真实内容重新计算，界面才能立刻看到回滚效果。
        try:
            invalidate_scan_cache()
        except Exception:
            pass
        return {'status': 'ok', 'restored_from': safe, 'bytes': len(content)}

    # ===== addonlist 备份设置 / 定时自动备份 / 导出导入 =====

    def get_addonlist_backup_config(self) -> dict:
        """读取用户备份设置 + 当前备份文件夹状态（供设置页与定时器使用）。"""

        def _int(key: str, default: int, lo: int, hi: int) -> int:
            try:
                v = int(get_setting(key, default))
            except (TypeError, ValueError):
                v = default
            return max(lo, min(hi, v))

        enabled_raw = get_setting('addonlist_backup_enabled', True)
        enabled = bool(enabled_raw) if isinstance(enabled_raw, (bool, int)) else True
        hist = self._history_dir()
        try:
            count = len(list(hist.glob('addonlist-*.txt'))) if hist.exists() else 0
        except OSError:
            count = 0
        return {
            'enabled': enabled,
            'interval_min': _int(
                'addonlist_backup_interval_min', ADDONLIST_BACKUP_INTERVAL_MIN,
                ADDONLIST_BACKUP_MIN_INTERVAL, ADDONLIST_BACKUP_MAX_INTERVAL,
            ),
            'limit': _int(
                'addonlist_backup_limit', ADDONLIST_HISTORY_LIMIT,
                ADDONLIST_BACKUP_MIN_LIMIT, ADDONLIST_BACKUP_MAX_LIMIT,
            ),
            'folder': str(hist),
            'count': count,
        }

    def set_addonlist_backup_config(
        self, *, enabled=None, interval_min=None, limit=None
    ) -> dict:
        """保存备份设置（范围夹紧后写入 data.json），返回最新配置。"""
        if enabled is not None:
            set_setting('addonlist_backup_enabled', bool(enabled))
        if interval_min is not None:
            v = int(interval_min)
            set_setting(
                'addonlist_backup_interval_min',
                max(ADDONLIST_BACKUP_MIN_INTERVAL, min(ADDONLIST_BACKUP_MAX_INTERVAL, v)),
            )
        if limit is not None:
            v = int(limit)
            clamped = max(ADDONLIST_BACKUP_MIN_LIMIT, min(ADDONLIST_BACKUP_MAX_LIMIT, v))
            set_setting('addonlist_backup_limit', clamped)
            self._rotate_addonlist_history(clamped)
        return self.get_addonlist_backup_config()

    def backup_addonlist_now(self) -> dict:
        """手动立刻备份一份当前 addonlist.txt（与最新快照内容相同则跳过）。"""
        p = self._get_addonlist_path()
        if not p:
            raise ValueError('还没有配置 addons 目录，找不到 addonlist.txt')
        if not p.exists():
            raise FileNotFoundError('addonlist.txt 不存在')
        self._snapshot_current_addonlist(p)
        cfg = self.get_addonlist_backup_config()
        return {'status': 'ok', **cfg}

    @staticmethod
    def _count_addonlist_entries(data: bytes) -> int:
        try:
            text = data.decode('utf-8-sig', errors='surrogateescape')
        except Exception:
            return 0
        return sum(
            1 for ln in text.splitlines() if re.match(r'^\s*"[^"]+"\s+"\d+"', ln)
        )

    def export_addonlist(self) -> dict:
        """把当前 addonlist.txt 原样导出（返回原始字节，交给主进程「另存为」）。"""
        p = self._get_addonlist_path()
        if not p:
            raise ValueError('还没有配置 addons 目录，找不到 addonlist.txt')
        if not p.exists():
            raise FileNotFoundError('addonlist.txt 不存在')
        data = p.read_bytes()
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        return {
            'data': data,
            'default_name': f'addonlist-{stamp}.txt',
            'bytes': len(data),
            'entries': self._count_addonlist_entries(data),
        }

    def import_addonlist_bytes(self, data: bytes) -> dict:
        """把一份备份文件的字节内容写回 addonlist.txt（写前先给当前内容留快照）。"""
        if not isinstance(data, (bytes, bytearray)):
            raise ValueError('备份内容格式不正确')
        data = bytes(data)
        if not data:
            raise ValueError('备份文件是空的，已取消导入')
        addonlist_path = self._get_addonlist_path()
        if not addonlist_path:
            raise ValueError('还没有配置 addons 目录，找不到 addonlist.txt')
        # 覆盖前先把当前内容留一份快照，导入也能撤销。
        self._snapshot_current_addonlist(addonlist_path)
        addonlist_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = addonlist_path.with_suffix('.tmp')
        tmp_path.write_bytes(data)
        tmp_path.replace(addonlist_path)

        fingerprint = hashlib.md5(data).hexdigest()
        self._last_addonlist_fingerprint = fingerprint
        self._last_addonlist_error = None
        try:
            set_addonlist_state(fingerprint, str(addonlist_path))
        except Exception as e:
            print(f'[AddonList] 导入后记录指纹失败：{e}')
        try:
            invalidate_scan_cache()
        except Exception:
            pass
        return {
            'status': 'ok',
            'bytes': len(data),
            'entries': self._count_addonlist_entries(data),
        }

    def start_addonlist_backup_scheduler(self) -> None:
        """启动后台定时自动备份线程（进程内单例；重复调用无副作用）。

        定时器每 30 秒醒来一次，读一次用户配置；距上次备份超过 `interval_min` 分钟
        且开关打开时，就备份当前 addonlist.txt（内容与最新快照相同会自动跳过）。
        另外，`_write_addonlist()` 在每次写盘前**仍会**留一份快照 —— 定时备份只是
        额外的一层，不替代写前兜底。
        """
        if getattr(self, '_addonlist_backup_thread', None) is not None:
            return
        stop = threading.Event()
        self._addonlist_backup_stop = stop
        last_run = [time.monotonic()]

        def _loop():
            while not stop.is_set():
                try:
                    cfg = self.get_addonlist_backup_config()
                    due = (
                        cfg['enabled']
                        and cfg['interval_min'] > 0
                        and time.monotonic() - last_run[0] >= cfg['interval_min'] * 60
                    )
                    if due:
                        p = self._get_addonlist_path()
                        if p and p.exists():
                            self._snapshot_current_addonlist(p)
                        last_run[0] = time.monotonic()
                except Exception as e:
                    print(f'[AddonList] 定时备份跳过：{e}')
                stop.wait(30)

        t = threading.Thread(target=_loop, name='addonlist-backup', daemon=True)
        self._addonlist_backup_thread = t
        t.start()

    def stop_addonlist_backup_scheduler(self) -> None:
        stop = getattr(self, '_addonlist_backup_stop', None)
        if stop is not None:
            stop.set()
        self._addonlist_backup_thread = None

    # ===== addonlist.txt 卫生：孤儿条目检测 + 一键清理 =====
    # addonlist.txt 里可能残留指向「已经不在 addons 目录」的 .vpk 的行（用户手删了包、
    # 或整合包带进来的条目从没落地）。这类孤儿行不会自己消失，会让游戏的加载列表指空。
    # 这里只做检测 + 清理两件事，清理是写文件，所以同样先留历史快照、走原子写。

    def _existing_vpk_index(self) -> tuple[set, set]:
        """addons 目录下现存 .vpk 的相对路径集合与文件名集合（均小写、正斜杠）。"""
        addons_path = self.get_addons_path()
        rel: set = set()
        bases: set = set()
        if not addons_path:
            return rel, bases
        root = Path(addons_path)
        try:
            for p in root.rglob('*.vpk'):
                try:
                    rel.add(p.relative_to(root).as_posix().lower())
                except ValueError:
                    rel.add(p.name.lower())
                bases.add(p.name.lower())
        except OSError:
            pass
        return rel, bases

    def get_addonlist_orphans(self) -> dict:
        """检测 addonlist.txt 里指向的 .vpk 已不存在的「孤儿条目」（只读，不动文件）。"""
        entries = self._read_addonlist()
        if not entries:
            return {'orphans': [], 'total': 0, 'present': 0}
        rel, bases = self._existing_vpk_index()
        orphans: list = []
        present = 0
        for name in entries:
            norm = name.replace('\\', '/').lstrip('/').lower()
            base = norm.rsplit('/', 1)[-1]
            if norm in rel or base in bases:
                present += 1
            else:
                orphans.append(name)
        return {'orphans': sorted(orphans), 'total': len(entries), 'present': present}

    def clean_addonlist_orphans(self) -> dict:
        """删掉 addonlist.txt 里指向不存在 .vpk 的孤儿行（写前自动历史快照）。

        只删孤儿行：头部、花括号、正常条目、无法解析的行都原样保留。写前调
        `_snapshot_current_addonlist()`，所以「清理」本身也能通过历史快照撤销。
        """
        addonlist_path = self._get_addonlist_path()
        if not addonlist_path:
            raise ValueError('还没有配置 addons 目录，找不到 addonlist.txt')
        if not addonlist_path.exists():
            raise FileNotFoundError('addonlist.txt 不存在')
        old_text = self._read_addonlist_text()
        if not old_text:
            raise ValueError('addonlist.txt 读不出内容（可能被游戏占用），为避免覆盖本次未改动')
        rel, bases = self._existing_vpk_index()
        kept: list = []
        removed: list = []
        for line in old_text.splitlines():
            s = line.strip()
            if s and s not in ('{', '}') and not s.startswith('"AddonList"'):
                m = re.match(r'^"([^"]+)"\s+"(\d+)"', s)
                if m:
                    norm = _decode_ansi_key(m.group(1)).replace('\\', '/').lstrip('/')
                    low = norm.lower()
                    base = low.rsplit('/', 1)[-1]
                    if not (low in rel or base in bases):
                        removed.append(norm)
                        continue
            kept.append(line)
        if not removed:
            return {'status': 'ok', 'removed': [], 'removed_count': 0, 'remaining': 0}

        had_bom = False
        try:
            had_bom = addonlist_path.read_bytes()[:3] == b'\xef\xbb\xbf'
        except Exception:
            had_bom = False

        data = ('\n'.join(kept) + '\n').encode('utf-8', errors='surrogateescape')
        if had_bom:
            data = b'\xef\xbb\xbf' + data

        self._snapshot_current_addonlist(addonlist_path)
        tmp_path = addonlist_path.with_suffix('.tmp')
        tmp_path.write_bytes(data)
        tmp_path.replace(addonlist_path)

        fingerprint = hashlib.md5(data).hexdigest()
        self._last_addonlist_fingerprint = fingerprint
        self._last_addonlist_error = None
        try:
            set_addonlist_state(fingerprint, str(addonlist_path))
        except Exception as e:
            print(f'[AddonList] 清理孤儿条目后记录指纹失败：{e}')
        try:
            invalidate_scan_cache()
        except Exception:
            pass
        remaining = len(self.get_addonlist_orphans()['orphans'])
        return {
            'status': 'ok',
            'removed': sorted(removed),
            'removed_count': len(removed),
            'remaining': remaining,
        }

    def get_addonlist_order(self) -> dict:
        """读取 addonlist.txt 的**条目行顺序**（= 加载顺序，后加载覆盖先加载）。

        返回有序的条目 key 列表（保留文件里的原始写法），供前端「加载顺序」面板展示。
        头部 / 花括号 / 无法解析的行不算条目。解析不到的文本原样跳过，不影响返回。
        """
        entries: list[str] = []
        for line in self._read_addonlist_text().splitlines():
            s = line.strip()
            if not s or s in ('{', '}') or s.startswith('"AddonList"'):
                continue
            m = re.match(r'^"([^"]+)"\s+"(\d+)"', s)
            if m:
                raw = _decode_ansi_key(m.group(1))
                entries.append({
                    'key': raw,
                    'enabled': m.group(2) == '1',
                })
        return {'order': entries, 'total': len(entries)}

    def reorder_addonlist(self, ordered_keys: list[str]) -> dict:
        """把 addonlist.txt 的条目按 `ordered_keys` 重排（加载顺序由行序决定）。

        - `ordered_keys` 是**完整的有序目标**（含所有应保留的条目，按想要的顺序）；
        - 只在「文件名」层面匹配：同名 vpk（根目录 vs workshop）按 list_key 精确区分，
          匹配不到的行原样保留（可能是游戏新写进 / 我们没枚举到的），不丢任何条目；
        - 写前自动历史快照 + 原子写 + 记录指纹，与其它写盘路径同一套安全逻辑。
        """
        addonlist_path = self._get_addonlist_path()
        if not addonlist_path:
            raise ValueError('还没有配置 addons 目录，找不到 addonlist.txt')
        if not addonlist_path.exists():
            raise FileNotFoundError('addonlist.txt 不存在')
        old_text = self._read_addonlist_text()
        if not old_text:
            raise ValueError('addonlist.txt 读不出内容（可能被游戏占用），为避免覆盖本次未改动')

        # 目标顺序：normalize key -> 原始 key（ordered_keys 用 normalize 别名也能命中）
        target_index = {_normalize_mod_key(k): i for i, k in enumerate(ordered_keys)}

        parsed: list[tuple[int, str, str, str]] = []   # (order_idx, raw_key, normalized, enabled)
        rest: list[str] = []                       # 头部 / 花括号 / 无法匹配的条目行
        header: list[str] = []

        for line in old_text.splitlines():
            s = line.strip()
            if not s or s in ('{', '}'):
                rest.append(line)
                continue
            if s.startswith('"AddonList"'):
                header.append(line)
                continue
            m = re.match(r'^"([^"]+)"\s+"(\d+)"', s)
            if not m:
                rest.append(line)
                continue
            raw_key = m.group(1)
            norm = _normalize_mod_key(_decode_ansi_key(raw_key))
            idx = target_index.get(norm)
            if idx is None:
                rest.append(line)      # 目标里没有这条：原样保留在最后
            else:
                parsed.append((idx, raw_key, norm, m.group(2)))

        # 目标里有、但文件里没匹配到的：不新增（addonlist 只重排已有条目，新增走别处）
        parsed.sort(key=lambda t: (t[0], t[1]))

        had_bom = False
        try:
            had_bom = addonlist_path.read_bytes()[:3] == b'\xef\xbb\xbf'
        except Exception:
            had_bom = False

        # 重建文件：header → '{' → 按顺序的条目 → 无法匹配的行/其余 → '}'
        ansi_encoding = _detect_ansi_encoding(old_text)
        ordered_lines = [
            '\t"' + _encode_key_for(ansi_encoding, raw) + '"\t\t"' + enabled + '"'
            for _idx, raw, _norm, enabled in parsed
        ]

        out_lines: list[str] = []
        for line in header:
            out_lines.append(line)
        # 先把非花括号的 rest 行（无匹配条目）放在条目之后、'}' 之前
        unparsed = [ln for ln in rest if ln.strip() not in ('', '}')]

        out_lines.append('{')
        out_lines.extend(ordered_lines)
        out_lines.extend(unparsed)
        out_lines.append('}')

        data = ('\n'.join(out_lines) + '\n').encode('utf-8', errors='surrogateescape')
        if had_bom:
            data = b'\xef\xbb\xbf' + data

        self._snapshot_current_addonlist(addonlist_path)
        tmp_path = addonlist_path.with_suffix('.tmp')
        tmp_path.write_bytes(data)
        tmp_path.replace(addonlist_path)

        fingerprint = hashlib.md5(data).hexdigest()
        self._last_addonlist_fingerprint = fingerprint
        self._last_addonlist_error = None
        try:
            set_addonlist_state(fingerprint, str(addonlist_path))
        except Exception as e:
            print(f'[AddonList] 重排后记录指纹失败：{e}')
        # 注意：**不要** invalidate_scan_cache()。
        # 重排只是改 addonlist.txt 的行序，既不增删 VPK 文件，也不改任何 Mod 的
        # 启用状态或内容 —— 扫描结果（尤其是冲突判定）完全不受影响。
        # 以前这里整份作废缓存，导致保存顺序后下一次 /api/mods 必然全量重扫：
        #   ① 全量流式扫描「先推 Mod（conflicts 还是空）→ 最后才回填冲突」，
        #      前端「有冲突 N」会瞬间掉 0，看起来像冲突提示被卡掉；
        #   ② 白白重新解析整库 VPK（百来个 Mod 要 1~2 秒）。
        # 保留缓存后，下一次扫描命中缓存分支：会按 addonlist 重新 resolve 一遍
        # enabled（顺序变了也不影响），并复用已算好的冲突结果，快且不闪。
        return {'status': 'ok', 'ordered': len(ordered_lines), 'total': len(parsed) + len(unparsed)}

    # ===== mod 启用状态偏好：软件里的设置是权威来源 =====

    def _mod_enabled_prefs(self) -> dict[str, bool]:
        """读取用户在软件里手动设置过的 mod 启用状态（1 秒内复用缓存）。"""
        now = time.time()
        if self._pref_cache is not None and (now - self._pref_cache_ts) <= 1.0:
            return self._pref_cache
        with self._pref_lock:
            now = time.time()
            if self._pref_cache is None or (now - self._pref_cache_ts) > 1.0:
                prefs: dict[str, bool] = {}
                index: dict[str, bool] = {}
                try:
                    metas = get_all_mod_metas()
                except Exception as e:
                    print(f"[Prefs] Failed to read mod enabled prefs: {e}")
                    metas = {}

                # 按 last_updated 升序处理：历史数据里同一个 mod 可能同时存在
                # `mymod2.vpk` 与 `mod-mymod2.vpk` 两条偏好（不同版本写下的写法），
                # 归一化后同名 —— 必须以「最后设置的那条」为准。
                ordered = sorted(
                    ((n, m) for n, m in metas.items() if m.enabled is not None),
                    key=lambda kv: kv[1].last_updated or '',
                )
                for name, meta in ordered:
                    value = bool(meta.enabled)
                    prefs[name] = value
                    # 归一化索引只收「纯文件名」的偏好。带 `workshop\` 前缀的是
                    # 重复安装时按 list_key 存的（addons 根与 workshop 各一份同名
                    # vpk），归一化后会把路径信息丢掉，两份互相串味：
                    # 禁用了工坊那份，根目录那份也会跟着显示成禁用。
                    if '\\' in name or '/' in name:
                        continue
                    index[_normalize_mod_key(name)] = value   # 覆盖：后更新的胜出

                self._pref_cache = prefs
                self._pref_norm_index = index
                self._pref_cache_ts = now
            return self._pref_cache

    def invalidate_mod_enabled_cache(self):
        """丢弃偏好缓存（本地改动之后调用）。"""
        with self._pref_lock:
            self._pref_cache = None
            self._pref_norm_index = {}
            self._pref_cache_ts = 0.0

    def prefs_in_sync_with_addonlist(self) -> bool:
        """软件里记录的启停偏好是否已经和 addonlist.txt 的实际内容一致。

        用途：启动时校正持久化的「有改动还没应用」标记（data.json 的 prefs_dirty）。
        该标记只增不减的话，用户「改了 Mod 启停 → 没点应用就退出软件」，
        下次启动左下角的「应用」按钮就会一直亮着；而 toggle 时其实早就把状态写进
        addonlist.txt 了，那个提醒是假的。启动时按文件实际内容核对一次就能熄灯。

        判定口径与界面保持一致（_resolve_enabled）：只比较软件里手动设置过的 mod，
        磁盘上已经删掉的 mod 不算差异。
        """
        try:
            prefs = self._mod_enabled_prefs()
            if not prefs:
                return True
            addonlist = self._read_addonlist()
            if not addonlist:
                # 文件不存在 / 为空：没有可比对的内容，按「一致」处理，
                # 免得每次启动都把提示灭掉又点不亮（真正的缺文件由扫描逻辑负责）
                return True
            keys = self._mod_list_keys()
            for mod_name, enabled in prefs.items():
                list_key = keys.get(mod_name) or keys.get(_normalize_mod_key(mod_name))
                if not list_key:
                    continue
                list_key = self._resolve_list_key(addonlist, list_key)
                if list_key not in addonlist:
                    # 文件里没有这一条 = 游戏会按「启用」处理；偏好是禁用就属于不一致
                    if not enabled:
                        return False
                    continue
                if bool(addonlist[list_key]) != bool(enabled):
                    return False
            return True
        except Exception as e:
            print(f"[Prefs] Sync check failed: {e}")
            return True

    def _resolve_enabled(self, mod_name: str, list_key: str, addonlist: dict[str, bool]) -> bool:
        """决定某个 mod 的启用状态（界面上显示的就是这里的结果）。

        优先使用软件里设置过的状态：游戏（尤其是 Steam 云同步）会在软件之外改写
        addonlist.txt，若直接采信文件，就会出现用户反馈的
        「软件里禁用了 mod，启动游戏后再看软件又变回修改前的配置」。
        """
        prefs = self._mod_enabled_prefs()
        # 先看「按 list_key 记的偏好」：同名 vpk 在 addons 根与 workshop 下各有一份时，
        # 两份必须能各自启停，只能用 list_key 区分（名字是一样的）。
        pref = prefs.get(list_key)
        if pref is None:
            pref = prefs.get(mod_name)
        if pref is None:
            pref = self._pref_norm_index.get(_normalize_mod_key(mod_name))
        if pref is not None:
            return pref
        return addonlist.get(self._resolve_list_key(addonlist, list_key), True)

    def _mod_list_keys(self) -> dict[str, str]:
        """mod 名（含多种历史写法）-> addonlist.txt 里的真实条目 key。

        额外登记归一化别名（去掉 `mod-` 前缀 / `.vpk` 后缀 / 目录、统一小写），
        这样即使早期版本把成员记成了 `mod-xxx.vpk`、或漏了扩展名，也能正确匹配到文件。
        """
        mapping: dict[str, str] = {}
        if not self._addons_path:
            return mapping

        def add(name: str, list_key: str):
            mapping.setdefault(name, list_key)
            mapping.setdefault(name.lower(), list_key)
            mapping.setdefault(_normalize_mod_key(name), list_key)
            mapping.setdefault(f'mod-{name}', list_key)
            mapping.setdefault(_normalize_mod_key(f'mod-{name}'), list_key)

        addons_dir = Path(self._addons_path)
        try:
            for p in addons_dir.glob('*.vpk'):
                add(p.name, p.name)
            workshop_dir = addons_dir / 'workshop'
            if workshop_dir.exists():
                for p in workshop_dir.glob('*.vpk'):
                    add(p.name, 'workshop\\' + p.name)
                    # 精确登记 list_key 本身：重复安装时偏好是按 list_key 存的，
                    # 这里没有映射的话「应用设置到游戏 / 一致性检查」会把它漏掉
                    mapping.setdefault('workshop\\' + p.name, 'workshop\\' + p.name)
                for item in workshop_dir.iterdir():
                    if item.is_dir():
                        for p in item.glob('*.vpk'):
                            add(p.name, 'workshop\\' + p.name)
                            mapping.setdefault('workshop\\' + p.name, 'workshop\\' + p.name)
        except Exception as e:
            print(f"[Prefs] Failed to enumerate mods: {e}")
        return mapping

    def _resolve_list_key(self, addonlist: dict, list_key: str) -> str:
        """找到 addonlist 里与 list_key 等价的真实条目。

        兼容 `workshop/<id>/<name>.vpk`（带子目录）等写法：只要文件名相同就视为同一条目。
        否则会出现「软件写入了一个新条目、游戏仍在读原来那一条」的分裂状态，
        表现就是「点了禁用游戏里却还是启用」「界面上又显示成启用」。
        """
        if list_key in addonlist:
            return list_key
        target = _normalize_mod_key(list_key)
        for k in addonlist:
            if _normalize_mod_key(k) == target:
                return k
        return list_key

    def iter_mod_files(self):
        """枚举 addons 目录下所有 mod 的 VPK 文件，产出 (path, is_workshop)。"""
        if not self._addons_path:
            return
        addons_dir = Path(self._addons_path)
        try:
            for p in addons_dir.glob('*.vpk'):
                if p.is_file():
                    yield p, False
        except Exception:
            pass

        workshop_dir = addons_dir / 'workshop'
        if not workshop_dir.exists():
            return
        try:
            for p in workshop_dir.glob('*.vpk'):
                if p.is_file():
                    yield p, True
            for item in workshop_dir.iterdir():
                if item.is_dir():
                    for p in item.glob('*.vpk'):
                        if p.is_file():
                            yield p, True
        except Exception:
            pass

    def find_mod_file(self, mod_name: str) -> Optional[tuple[Path, bool]]:
        """按名字精确查找 mod 的 VPK，返回 (文件路径, 是否创意工坊)。

        这里**不能**用 `glob(f'*{mod_name}*')`：玩家的 mod 名里经常带方括号
        （`[武器]SCAR.vpk`、`(F)Props REmastered [ 4k  Full HD ].vpk`、
        `[2]Admin Menu 2.0.vpk` ……），而 glob 会把 `[ ]` 当成字符类解释，
        于是 pattern 与真实文件名再也对不上 —— 表现就是用户反馈的
        「有几个 mod 无法启用 / 禁用无效 / 分类设置不上」。

        匹配规则（前者优先）：
          1. 文件名（忽略大小写）完全相同；
          2. 归一化后相同（兼容 `mod-xxx.vpk` 前缀、缺 `.vpk` 后缀、带目录写法）。
        """
        if not self._addons_path or not mod_name:
            return None

        wanted = Path(str(mod_name).replace('\\', '/')).name
        if not wanted:
            return None
        wanted_lower = wanted.lower()
        wanted_norm = _normalize_mod_key(wanted)

        normalized_hit: Optional[tuple[Path, bool]] = None
        for path, is_workshop in self.iter_mod_files():
            if path.name.lower() == wanted_lower:
                return path, is_workshop
            # 归一化后为空（例如名字就是 `mod-`）时不做模糊回退，避免误匹配
            if wanted_norm and normalized_hit is None and _normalize_mod_key(path.name) == wanted_norm:
                normalized_hit = (path, is_workshop)
        return normalized_hit

    def _resolve_path_hint(self, path_hint: Optional[str]) -> Optional[tuple[Path, bool]]:
        """把前端传来的绝对路径解析成 (文件, 是否工坊)，并确认它就在 addons 目录内。

        为什么需要它：`find_mod_file` 按**文件名**匹配，而 addons 根目录与
        `workshop/` 下可能各放着一份同名 vpk（同一个 Mod 既订阅了工坊、又被
        手动拖进来）。只按名字查找永远返回根目录那一份 —— 于是点工坊那条的
        开关，改的其实是另一份文件，界面和游戏永远对不上。

        路径来自调用方，必须限定在 addons 目录内，避免被构造成任意文件操作。
        """
        if not path_hint or not self._addons_path:
            return None
        try:
            p = Path(path_hint).resolve()
            p.relative_to(Path(self._addons_path).resolve())
        except Exception:
            return None
        if not p.is_file() or p.suffix.lower() != '.vpk':
            return None
        parent = p.parent.name.lower()
        grandparent = p.parent.parent.name.lower()
        return p, (parent == 'workshop' or grandparent == 'workshop')

    def apply_mod_prefs_to_addonlist(self) -> int:
        """把软件里记录的启用状态写回 addonlist.txt（启动游戏前调用）。

        游戏会把「它内存里认为的」addon 列表写回该文件；启动前先写一次，
        能保证游戏读到的是软件里的配置，避免禁用设置被游戏（或 Steam 云同步）覆盖。
        返回实际同步的条目数。

        注意：此时还没被用户确认「同步」的游戏内改动会一并被覆盖掉 —— 这是有意的，
        因为「忽略 / 未处理」的语义就是「以软件里的设置为准」。
        """
        prefs = self._mod_enabled_prefs()
        if not prefs:
            return 0
        keys = self._mod_list_keys()
        addonlist = self._read_addonlist()
        changed = False
        applied = 0
        for mod_name, enabled in prefs.items():
            # 偏好键可能是历史写法（mod- 前缀 / 缺扩展名 / 大小写），同样做归一化回退查找
            list_key = keys.get(mod_name) or keys.get(_normalize_mod_key(mod_name))
            # 只处理仍然存在的 mod，避免把已删除 mod 的残留条目补回文件
            if not list_key:
                continue
            list_key = self._resolve_list_key(addonlist, list_key)
            applied += 1
            if addonlist.get(list_key) != enabled:
                addonlist[list_key] = enabled
                changed = True
        if changed:
            if not self._write_addonlist(addonlist):
                # 写不进去就等于一条都没生效，不能回「已应用 N 项」——
                # 用户会以为设置已经交给游戏了，进游戏却发现没变。
                print(f"[Prefs] Sync failed: {self._last_addonlist_error}")
                return 0
            print(f"[Prefs] Synced {applied} mod state(s) into addonlist.txt before launch")
        # 调用这个入口就意味着「已经按软件设置应用过一次」→ 清掉「未应用」标记
        # （界面上的「应用」按钮随之熄灭）
        try:
            set_prefs_dirty(False)
        except Exception as e:
            print(f"[Prefs] Failed to clear dirty flag: {e}")
        return applied

    def fill_addonlist(self) -> dict:
        """一键补全 addonlist.txt：把本地所有 mod 补进去，只补缺失的条目。

        为什么需要单独一个入口：`apply_mod_prefs_to_addonlist` 只处理「用户在软件里
        点过启停」的 mod。刚拖进 addons 或刚订阅的包从来没被点过 → prefs 里没有它 →
        addonlist.txt 里也就一直没有条目，游戏的「附加内容」列表里看不到它。

        只把「缺失的键」交给 `_write_addonlist`：它只改命中的行、其余原样保留，
        所以已有条目的启用状态和编码写法都不会被动到。

        补进去的一律是启用（"1"）—— 新装的 Mod 默认就是启用的，这也正是
        游戏自己补条目时的行为，用户之后要用软件禁用随时可以改。
        """
        addonlist_path = self._get_addonlist_path()
        if not addonlist_path:
            return {'ok': False, 'added': 0, 'missing': [], 'path': None,
                    'error': '还没有配置 addons 目录，找不到 addonlist.txt'}

        list_keys = sorted(set(self._mod_list_keys().values()))
        if not list_keys:
            return {'ok': True, 'added': 0, 'missing': [], 'path': str(addonlist_path),
                    'error': None, 'scanned': 0}

        addonlist = self._read_addonlist()
        missing: dict[str, bool] = {}
        for list_key in list_keys:
            # 兼容 workshop/<id>/<name>.vpk 这类写法：文件名相同就算同一条目
            real_key = self._resolve_list_key(addonlist, list_key)
            if real_key not in addonlist:
                missing[real_key] = True

        if not missing:
            return {'ok': True, 'added': 0, 'missing': [], 'path': str(addonlist_path),
                    'error': None, 'scanned': len(list_keys)}

        if not self._write_addonlist(missing):
            return {'ok': False, 'added': 0, 'missing': sorted(missing),
                    'path': str(addonlist_path), 'error': self._last_addonlist_error,
                    'scanned': len(list_keys)}

        print(f'[AddonList] Filled {len(missing)} missing entr(ies)')
        return {'ok': True, 'added': len(missing), 'missing': sorted(missing),
                'path': str(addonlist_path), 'error': None, 'scanned': len(list_keys)}

    def _collect_addonlist_changes(self) -> tuple[str, list[dict]]:
        """算出「addonlist.txt 与软件记录不一致」的条目（只计算，不写任何数据）。

        返回 (当前指纹, 变更列表)；变更项形如
        {'name': 'xx.vpk', 'enabled': True, 'previous': False}。

        这里用「内容指纹」区分改动来源（软件写文件时会记录指纹，见 _write_addonlist）：
          * 指纹一致 → 文件是软件自己写的，没有外部改动；
          * 指纹不一致 → 文件被外部改过（游戏里启停 Mod / Steam 云 / 手动编辑）。

        安全策略：只处理文件里**显式存在**的条目，且只关心**软件里本来就有记录**的 mod。
        这样既不会把 addonlist 里的历史僵尸条目当成变更，也不会因为 Steam 云回滚出一份
        「缺少条目的旧文件」就把用户好不容易禁用的 Mod 又改回启用。

        首次建立基线（老版本升级上来、或用户删掉了 data.json）时没有旧指纹可比，
        只能靠时间判断：文件比软件记录新 → 视为外部改动。
        """
        addonlist_path = self._get_addonlist_path()
        if not addonlist_path:
            return '', []

        fingerprint = self._addonlist_fingerprint()
        if not fingerprint:
            # 文件不存在/读不到：清掉基线，避免下次拿旧指纹做比较
            if get_addonlist_state().get('fingerprint'):
                set_addonlist_state('', str(addonlist_path))
            return '', []

        known = get_addonlist_state().get('fingerprint')
        if known == fingerprint:
            return fingerprint, []

        addonlist = self._read_addonlist()
        prefs = self._mod_enabled_prefs()
        metas = {}
        if not known:
            try:
                metas = get_all_mod_metas()
            except Exception:
                metas = {}

        changes: list[dict] = []
        for path, is_workshop in self.iter_mod_files():
            name = path.name
            canonical_key = f'workshop\\{name}' if is_workshop else name
            list_key = self._resolve_list_key(addonlist, canonical_key)
            # 条目在文件里不存在时不做任何推测（保持软件里的记录不变）
            if list_key not in addonlist:
                continue

            value = addonlist[list_key]
            # 重复安装时偏好按 list_key 存（见 toggle_mod），先按它取，再退回文件名
            pref_key = canonical_key if canonical_key in prefs else name
            pref = prefs.get(pref_key)
            if pref is None:
                pref = self._pref_norm_index.get(_normalize_mod_key(name))
            # 软件里没记录过的 mod：界面本来就跟随文件，无需提示同步
            if pref is None or pref == value:
                continue

            if not known and not self._file_is_newer_than_pref(addonlist_path, pref_key, metas):
                continue

            changes.append({'name': name, 'enabled': bool(value), 'previous': bool(pref)})

        changes.sort(key=lambda c: c['name'].lower())
        return fingerprint, changes

    def get_pending_addonlist_changes(self) -> list[dict]:
        """检测「游戏里改过、还没同步进软件」的 Mod 启停（只检测，不改动任何数据）。

        界面据此弹出「检测到游戏内已更改，是否同步」：
        点「同步」→ apply_addonlist_changes()，点「忽略」→ dismiss_addonlist_changes()。
        """
        try:
            return self._collect_addonlist_changes()[1]
        except Exception as e:
            print(f"[Sync] Failed to detect addonlist.txt changes: {e}")
            return []

    def apply_addonlist_changes(self) -> int:
        """把游戏里的启停改动同步进软件（用户点「同步」时调用），返回同步条目数。"""
        addonlist_path = self._get_addonlist_path()
        try:
            fingerprint, changes = self._collect_addonlist_changes()
            if fingerprint:
                # 即使没有变更也要推进指纹：否则同一份文件会被反复检测出来
                set_addonlist_state(fingerprint, str(addonlist_path))
            if not changes:
                return 0
            set_mods_enabled_bulk({c['name']: c['enabled'] for c in changes})
            self.invalidate_mod_enabled_cache()
            print(f"[Sync] Applied {len(changes)} mod state(s) changed in game")
            return len(changes)
        except Exception as e:
            print(f"[Sync] Failed to apply addonlist.txt changes: {e}")
            return 0

    def dismiss_addonlist_changes(self) -> int:
        """忽略游戏里的启停改动（用户点「忽略」时调用），返回被忽略的条目数。

        「忽略」= 以软件里的设置为准：除了推进指纹（不再重复提示），还会把软件里的
        设置立刻写回 addonlist.txt —— 否则文件里仍是游戏改过的值，用户从 Steam 启动
        游戏时看到的还是「软件里禁用了、游戏里却没禁用」，正是用户反馈的现象。
        """
        addonlist_path = self._get_addonlist_path()
        try:
            fingerprint, changes = self._collect_addonlist_changes()
            if fingerprint:
                # 先以「当前文件」为基线（apply_mod_prefs_to_addonlist 写完后会再更新一次）
                set_addonlist_state(fingerprint, str(addonlist_path))
            if not changes:
                return 0
            # 把软件里的设置写回文件，让「软件状态」和「游戏读到的状态」立刻一致
            self.apply_mod_prefs_to_addonlist()
            print(f"[Sync] Dismissed {len(changes)} mod state(s) changed in game (kept app state)")
            return len(changes)
        except Exception as e:
            print(f"[Sync] Failed to dismiss addonlist.txt changes: {e}")
            return 0

    def _file_is_newer_than_pref(self, addonlist_path: Path, mod_name: str, metas: dict) -> bool:
        """addonlist.txt 的修改时间是否晚于软件里该 mod 的记录时间。

        只在「首次建立指纹基线」时使用：此时没有历史指纹可比，需要判断到底是
        「游戏改了文件」还是「软件刚把设置写进了文件」。留 1 秒容差，
        避免同一秒内的写入顺序导致误判。
        """
        try:
            meta = metas.get(mod_name)
            if meta is None or not meta.last_updated:
                return False
            try:
                pref_ts = datetime.fromisoformat(meta.last_updated).timestamp()
            except Exception:
                return False
            return addonlist_path.stat().st_mtime > pref_ts + 1.0
        except Exception:
            return False

    def diagnose_mod_states(self) -> dict:
        """导出「软件里的状态 vs addonlist.txt 里的真实条目」对账信息。

        用于排查「软件里禁用了某些 Mod，游戏里其实没有禁用」这类问题：
        逐条给出软件记录（pref）、文件里的条目（是否存在 / 值 / 原始出现次数）以及
        界面显示值，并把不一致或可疑的条目挑出来。

        注意：文件里**没有条目**时，游戏按「启用」处理（默认值），这里也按此估算
        `game_enabled`；它只是推断，不代表游戏一定如此。
        """
        addonlist_path = self._get_addonlist_path()
        raw_text = self._read_addonlist_text()
        addonlist = self._read_addonlist()
        prefs = self._mod_enabled_prefs()

        # 原始条目：同一名字可能出现多条（例如旧版本按 UTF-8 追加过一条）
        raw_entries: dict[str, list] = {}
        for line in raw_text.splitlines():
            s = line.strip()
            if not s or s.startswith('"AddonList"'):
                continue
            m = re.match(r'^"([^"]+)"\s+"(\d+)"', s)
            if not m:
                continue
            key = _decode_ansi_key(m.group(1)).replace('/', '\\')
            raw_entries.setdefault(key, []).append(m.group(2))

        suspicious: list = []
        total = 0
        for path, is_workshop in self.iter_mod_files():
            total += 1
            name = path.name
            list_key = f'workshop\\{name}' if is_workshop else name
            resolved = self._resolve_list_key(addonlist, list_key)
            in_file = resolved in addonlist
            occurrences = raw_entries.get(resolved, [])

            pref = prefs.get(list_key)
            if pref is None:
                pref = prefs.get(name)
            if pref is None:
                pref = self._pref_norm_index.get(_normalize_mod_key(name))

            ui_enabled = self._resolve_enabled(name, list_key, addonlist)
            game_enabled = addonlist[resolved] if in_file else True

            if in_file and ui_enabled == game_enabled and len(occurrences) <= 1:
                continue

            suspicious.append({
                'name': name,
                'is_workshop': is_workshop,
                'pref': pref,
                'in_addonlist': in_file,
                'file_value': addonlist.get(resolved) if in_file else None,
                'file_occurrences': occurrences,
                'ui_enabled': ui_enabled,
                'game_enabled_guess': game_enabled,
            })

        return {
            'addons_path': self._addons_path,
            'addonlist_path': str(addonlist_path) if addonlist_path else None,
            'addonlist_found': bool(raw_text),
            # True = 文件里有按 ANSI 代码页写的中文条目（游戏写的），本次修复会正确处理它们
            'addonlist_uses_ansi': _has_surrogates(raw_text),
            'addonlist_entry_count': len(raw_entries),
            'mod_count': total,
            'pref_count': len(prefs),
            'suspicious_count': len(suspicious),
            'suspicious': suspicious,
            'addonlist_entries': raw_entries,
            'prefs': prefs,
        }

    def set_mods_enabled(self, mod_names: list, enable: Optional[bool] = None) -> dict:
        """批量设置一组 mod 的启用状态（整个整合包一次完成）。

        逐个调用 toggle_mod() 时，每个 mod 都要「读 addonlist → 写 addonlist → 重新解析 VPK」，
        整合包里几百个 mod 会卡住很久、界面也没有反馈；这里只读写一次文件。

        ``enable=None`` 表示「切换」：由后端按成员的真实状态决定目标
        （全启用 → 禁用；其余情况 → 全部启用）。让后端决定可以避免前端因为
        成员名匹配不上而算错方向 —— 那正是「一键启用/禁用点了没反应」的成因之一。

        返回 {'changed': 变更数量, 'missing': [没找到的 mod 名], 'updated': {名: 状态}, 'enable': 实际目标}
        """
        result = {'changed': 0, 'missing': [], 'updated': {}, 'enable': enable}
        if not self._addons_path or not mod_names:
            return result

        keys = self._mod_list_keys()
        addonlist = self._read_addonlist()

        if enable is None:
            # 切换语义：以成员的真实状态为准
            current_states = []
            for name in mod_names:
                list_key = keys.get(name) or keys.get(_normalize_mod_key(name))
                if not list_key:
                    continue
                current_states.append(self._resolve_enabled(name, list_key, addonlist))
            enable = (not all(current_states)) if current_states else False

        out = self.set_mods_states({name: enable for name in mod_names})
        out['enable'] = enable
        return out

    def set_mods_states(self, states: dict) -> dict:
        """按「每个 mod 一个目标状态」批量写 addonlist（一次读写）。

        和 `set_mods_enabled` 的区别：那边整批只有一个方向，这边允许
        启用一批、同时禁用另一批 —— 「一键混搭」就是同时要干这两件事
        （启用选中那套、关掉同类里被顶下去的）。分两次调用也能实现，
        但那会写两遍 addonlist.txt，中途失败就留下一个半套组合。

        返回 {'changed', 'missing', 'updated'}，语义同 `set_mods_enabled`。
        """
        result = {'changed': 0, 'missing': [], 'updated': {}}
        if not self._addons_path or not states:
            return result

        keys = self._mod_list_keys()
        addonlist = self._read_addonlist()

        changed_count = 0
        file_changed = False
        effective: dict = {}

        for name, enable in states.items():
            enable = bool(enable)
            # 先按原名查，再退化到归一化名（兼容 `MYMOD2` / `mod-xx.vpk` 这类历史写法）
            list_key = keys.get(name) or keys.get(_normalize_mod_key(name))
            if not list_key:
                result['missing'].append(name)
                continue
            # 写到文件里真实存在的那个条目（兼容各种历史写法）
            list_key = self._resolve_list_key(addonlist, list_key)
            effective[name] = enable
            # 回传给前端的「实际生效状态」：前端据此做局部更新，
            # 不必再触发一次全量流式扫描（那会让界面弹出「正在扫描 Mod」并把按钮锁住）
            result['updated'][name] = enable
            if addonlist.get(list_key) != enable:
                addonlist[list_key] = enable
                file_changed = True
                changed_count += 1

        wrote_addonlist = False
        self._last_addonlist_fingerprint = None
        if file_changed:
            # record_state=False：文件指纹先留在 self._last_addonlist_fingerprint 里，
            # 下面和偏好 / 脏标记合并成一次 data.json 写盘。
            wrote_addonlist = self._write_addonlist(addonlist, record_state=False)
            if not wrote_addonlist:
                # 文件没写成：state 照旧持久化（下次启动游戏前还会再试一次），
                # 但必须把「这次没生效」带回去，否则界面会显示成功、游戏里却毫无变化。
                result['write_error'] = self._last_addonlist_error or '写入 addonlist.txt 失败'

        # 持久化用户选择：一次切换只写一次 data.json。
        # addonlist 指纹、每个 Mod 的启用偏好、「有改动还没应用」标记本来就住在同一份
        # data.json 里，以前分三次调用 → 三次 fsync + 三次 .bak 备份；这里合成一次，
        # 既快，也不会留下「偏好写进去了、指纹没写」这种半截状态。
        addonlist_state = None
        if wrote_addonlist and self._last_addonlist_fingerprint:
            addonlist_path = self._get_addonlist_path()
            addonlist_state = {
                'fingerprint': self._last_addonlist_fingerprint,
                'path': str(addonlist_path) if addonlist_path else None,
            }
        try:
            commit_mod_state_changes(
                states=effective,
                # 只有真的写动了 addonlist 才标记「有改动还没应用」——
                # 一次什么都没改的批量（例如混搭点到的组合本来就是当前状态、
                # 或者成员名一个都没匹配上）不该把左下角的「应用」点亮。
                prefs_dirty=True if changed_count > 0 else None,
                addonlist_state=addonlist_state,
            )
        except Exception as e:
            print(f"[Packs] Failed to persist mod states: {e}")
        self.invalidate_mod_enabled_cache()

        # 让下一次扫描带上新状态：只就地更新这几个 Mod 的 enabled，
        # 保留扫描结果与文件指纹缓存（详见 _apply_enabled_to_scan_cache）。
        _apply_enabled_to_scan_cache(result['updated'])

        result['changed'] = changed_count
        return result

    def _forget_mod_pref(self, mod_name: str):
        """mod 被删除后清理它的残留数据：启用偏好 + 所有整合包里的引用。

        不清整合包的话，包卡片上的 Mod 数量会虚高、详情页却匹配不到任何东西，
        导出时还会报「文件缺失」。
        """
        try:
            set_mod_enabled(mod_name, None)
        except Exception:
            pass
        try:
            remove_mod_from_all_packs(mod_name)
        except Exception as e:
            print(f"[Prefs] Failed to remove {mod_name} from packs: {e}")
        self.invalidate_mod_enabled_cache()

    def _load_config(self):
        config_path = self._get_config_path()
        if config_path.exists():
            try:
                data = json.loads(config_path.read_text(encoding='utf-8'))
                if data.get('addons_path') and not self._addons_path:
                    self.set_addons_path(data['addons_path'])
            except Exception as e:
                # 以前这里是裸 except: pass —— 配置文件写坏后 addons 路径被静默丢掉，
                # 用户表现是「每次启动都要重新选一次目录」，日志里一个字都没有。
                print(f"[Config] 读取 {config_path} 失败（将忽略其中的设置）：{type(e).__name__}: {e}")

    def _save_config(self):
        config_path = self._get_config_path()
        config_path.parent.mkdir(parents=True, exist_ok=True)
        # 原子写：以前是 write_text 直接覆盖，断电/杀软占用时会留下半个 JSON，
        # 下次启动就静默丢设置。这里改成 tmp + fsync + replace。
        #
        # 必须**合并**而不是整体重写：config.json 里除了 addons_path 还存着
        # steam_api_key 等其它模块的配置。以前这里只写 addons_path 两个键，
        # 结果是「启动时自动检测到路径 → 保存一次 → 刚填的 API Key 被抹掉」，
        # 用户看到的现象是「key 明明填了，重启又要重填」。
        data = {}
        if config_path.exists():
            try:
                loaded = json.loads(config_path.read_text(encoding='utf-8'))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception as e:
                print(f"[Config] 保存前读取 {config_path} 失败（保留既有字段的目标放弃）：{type(e).__name__}: {e}")
        data['addons_path'] = self._addons_path
        data['updated_at'] = datetime.now().isoformat()
        payload = json.dumps(data, ensure_ascii=False, indent=2)
        tmp_path = config_path.with_name(config_path.name + '.tmp')
        try:
            with open(tmp_path, 'w', encoding='utf-8') as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            tmp_path.replace(config_path)
        except OSError as e:
            print(f"[Config] 写入 {config_path} 失败：{e}")
            try:
                tmp_path.unlink()
            except OSError:
                pass

    def get_addons_path(self) -> Optional[str]:
        return self._addons_path

    def set_addons_path(self, path: str) -> bool:
        p = Path(path)
        if not p.exists() or not p.is_dir():
            return False
        self._addons_path = str(p.resolve())
        self._save_config()
        # 同步写进 data.json：工具页（DXVK / 8 人插件 / L4N）与下载器读的是
        # data_store.get_addons_path()。以前只写 config.json，导致「设置里改了路径、
        # 工具却装到另一个游戏目录」。两处一起写，才是同一个真源。
        try:
            from services.data_store import set_setting
            set_setting('addons_path', self._addons_path)
        except Exception as e:
            print(f"[Config] 同步 addons 路径到 data.json 失败：{e}")
        return True

    def auto_detect_addons_path(self) -> Optional[str]:
        for path in [
            r'C:\Program Files (x86)\Steam\steamapps\common\Left 4 Dead 2\left4dead2\addons',
            r'C:\Program Files\Steam\steamapps\common\Left 4 Dead 2\left4dead2\addons',
            r'D:\SteamLibrary\steamapps\common\Left 4 Dead 2\left4dead2\addons',
        ]:
            if Path(path).exists():
                self.set_addons_path(path)
                return path
        return None

    def _sync_scan_manifest(self, files: dict[str, float]) -> None:
        """把「当前 Mod 文件清单（相对路径 -> mtime）」写进 data.json。

        `/api/mods/scan-status` 靠它判断「文件是否在软件之外发生了增删改」，
        前端据此轮询刷新列表 —— 这样「在 Steam 里取消订阅（vpk 被删掉）」
        「新订阅的 Mod 下载完成」「手动往 addons 里丢文件」都能自动反映到界面，
        不会再出现「已经取消订阅，卡片还留在界面上」。
        只有真的变化了才写盘，避免每次扫描都碰 data.json。

        注意 `last_scan` 的判断：以前只比 `files`，而空目录（或全新用户）两边都是
        空 dict → 永远 return、清单永远不落盘 → `scan-status` 每次都回
        `no_previous_scan / changed: true`，前端 5 秒轮询一次就判一次 changed，
        界面后面的静默刷新永久空转。现在"从没扫过"也算需要写。
        """
        try:
            current = get_scan_manifest()
            if current.files == files and current.last_scan:
                return
            save_scan_manifest(ScanManifest(
                files=files,
                last_scan=datetime.now().isoformat(timespec='seconds'),
            ))
        except Exception as e:
            print(f"[Scan] Failed to sync scan manifest: {e}")

    def scan_mods(self) -> list[ModInfo]:
        """线程安全入口：把真正的扫描实现包在锁里串行执行。"""
        with _SCAN_LOCK:
            return self._scan_mods_impl()

    def _scan_mods_impl(self) -> list[ModInfo]:
        if not self._addons_path:
            return []
        
        addons_dir = Path(self._addons_path)
        if not addons_dir.exists():
            # 目录不见了（盘没挂上 / 被删 / 改名）：写一份「扫过了，确实是空的」清单，
            # 否则 scan-status 永远停在 no_previous_scan，前端每 5 秒被判一次 changed。
            self._sync_scan_manifest({})
            return []
        
        global _LAST_SCAN_RESULT, _LAST_SCAN_KEY, _LAST_CONFLICT_KEY
        
        # Build a scan key: path + all vpk filenames + sizes + mtimes
        vpk_files = sorted(addons_dir.glob('*.vpk'), key=lambda f: f.stem.lower())
        workshop_dir = addons_dir / 'workshop'
        workshop_vpk = sorted(workshop_dir.glob('*.vpk'), key=lambda f: f.stem.lower()) if workshop_dir.exists() else []
        workshop_dirs = sorted(workshop_dir.iterdir()) if workshop_dir.exists() else []
        
        # Quick check if anything changed
        scan_parts = [self._addons_path]
        manifest: dict[str, float] = {}   # 相对路径(posix) -> mtime，供 /api/mods/scan-status 比对
        for fp in vpk_files:
            try:
                s = fp.stat()
                scan_parts.append(f"{fp.name}|{s.st_size}|{int(s.st_mtime)}")
                manifest[fp.name] = s.st_mtime
            except Exception:
                pass
        for fp in workshop_vpk:
            try:
                s = fp.stat()
                scan_parts.append(f"w|{fp.name}|{s.st_size}|{int(s.st_mtime)}")
                manifest[f"workshop/{fp.name}"] = s.st_mtime
            except Exception:
                pass
        for d in workshop_dirs:
            if d.is_dir():
                for fp in d.glob('*.vpk'):
                    try:
                        s = fp.stat()
                        scan_parts.append(f"wd|{d.name}|{fp.name}|{s.st_size}|{int(s.st_mtime)}")
                        manifest[f"workshop/{d.name}/{fp.name}"] = s.st_mtime
                    except Exception:
                        pass
        
        scan_key = hashlib.md5('|'.join(scan_parts).encode()).hexdigest()
        # 记录磁盘现状（缓存命中与否都要记），供界面轮询发现「软件之外的文件变化」
        self._sync_scan_manifest(manifest)
        
        # If nothing changed, return cached result
        if _LAST_SCAN_KEY == scan_key and _LAST_SCAN_RESULT:
            _t_cache0 = time.perf_counter()
            # Still need to refresh addonlist (toggles might have changed)
            addonlist = self._read_addonlist()
            for mod in _LAST_SCAN_RESULT:
                list_key = f'workshop\\{mod.name}' if mod.is_workshop else mod.name
                mod.enabled = self._resolve_enabled(mod.name, list_key, addonlist)
            # 仅当启用状态指纹变化时才重算冲突，否则直接复用上次结果，
            # 避免每次 /api/mods 请求都重复做昂贵的冲突检测。
            fp = _conflict_fingerprint(_LAST_SCAN_RESULT, self._addons_path)
            if fp != _LAST_CONFLICT_KEY:
                _detect_conflicts(_LAST_SCAN_RESULT, self._addons_path)
                _LAST_CONFLICT_KEY = fp
            _record_scan_perf(
                'cached', (time.perf_counter() - _t_cache0) * 1000, len(_LAST_SCAN_RESULT)
            )
            return _LAST_SCAN_RESULT

        print(f"[Scan] Scanning mods (key={scan_key[:8]}...)")
        _t_scan0 = time.perf_counter()
        
        addonlist = self._read_addonlist()
        all_mods: list[ModInfo] = []
        
        # Parse mods using ThreadPoolExecutor for parallel VPK parsing
        mod_tasks = []
        with ThreadPoolExecutor(max_workers=_SCAN_WORKERS) as executor:
            # Submit all VPK parsing tasks
            for file_path in vpk_files:
                mod_tasks.append(executor.submit(self._parse_vpk_fast, file_path, addonlist, False, None))
            
            if workshop_dir.exists():
                for file_path in workshop_vpk:
                    mod_tasks.append(executor.submit(
                        self._parse_vpk_fast, file_path, addonlist, True, file_path.stem
                    ))
                for item in workshop_dirs:
                    if item.is_dir():
                        vpk_list = list(item.glob('*.vpk'))
                        if vpk_list:
                            mod_tasks.append(executor.submit(
                                self._parse_vpk_fast, vpk_list[0], addonlist, True, item.name
                            ))
            
            # Collect results as they complete
            for future in as_completed(mod_tasks):
                try:
                    mod = future.result()
                    if mod:
                        all_mods.append(mod)
                except Exception as e:
                    print(f"[Scan] Task error: {e}")
        
        # Sort
        all_mods.sort(key=lambda m: (0 if not m.is_workshop else 1, m.display_name.lower()))
        
        # Detect conflicts（读 VPK 目录树的路径 + CRC，走磁盘索引缓存）
        _detect_conflicts(all_mods, self._addons_path)
        # 重复安装（工坊订阅 + 手动拖入的同一份包）与冲突无关，单独判定
        _detect_duplicates(all_mods)
        
        # Cache result
        _LAST_SCAN_KEY = scan_key
        _LAST_SCAN_RESULT = all_mods
        _LAST_CONFLICT_KEY = _conflict_fingerprint(all_mods, self._addons_path)
        
        print(f"[Scan] Done: {len(all_mods)} mods, {len([m for m in all_mods if m.conflicts])} with conflicts")
        _record_scan_perf(
            'full',
            (time.perf_counter() - _t_scan0) * 1000,
            len(all_mods),
            {'conflicts': len([m for m in all_mods if m.conflicts])},
        )
        return all_mods

    def stream_mods(self):
        """线程安全入口（生成器）：整段扫描在**单独一个工作线程**里跑完，
        解析结果通过队列交给调用方。

        为什么必须这样（而不是简单地 `with _SCAN_LOCK: yield from ...`）：
        这个同步生成器会被 Starlette 丢进线程池逐块迭代，生成器的收尾可能落在
        **另一个线程**上 —— 只要 acquire/release 不在同一线程，锁就会泄漏，
        之后整个后端被永久锁死（详见 _ScanLock 上方的事故复盘）。
        把整段扫描放进同一个线程 + 队列转交，acquire/release 一定成对且同线程；
        客户端中途断开（前端看门狗中止）时，下面的 finally 会把队列排空并等 worker
        收尾，锁照样会释放。
        """
        events: "queue.Queue" = queue.Queue()
        abandoned = threading.Event()  # 消费端提前退出时置位，worker 据此尽早收手
        _DONE = object()

        def worker():
            try:
                with _SCAN_LOCK:
                    for evt in self._stream_mods_impl():
                        if abandoned.is_set():
                            # 消费端已经断开（前端看门狗中止 / 用户切页 / 关闭窗口）：
                            # 尽早跳出，把扫描锁让给下一个请求，别空跑完整轮。
                            break
                        events.put(evt)
            except BaseException as e:  # 任何异常都要让消费端能正常结束
                try:
                    events.put({'type': 'error', 'detail': str(e)})
                except Exception:
                    pass
            finally:
                events.put(_DONE)

        threading.Thread(target=worker, name='mod-scan-stream', daemon=True).start()

        finished = False
        try:
            while True:
                evt = events.get()
                if evt is _DONE:
                    finished = True
                    return
                yield evt
        finally:
            if not finished:
                # 消费端提前退出：通知 worker 收手，并排空队列。
                # ⚠️ 这里**绝不能长时间等待**：同步生成器的收尾有可能发生在事件循环
                # 线程上（Starlette 的 async 生成器被回收时会就地 close 同步生成器），
                # 等太久会把整个后端的事件循环一起卡住。所以只做「置位 + 排空 + 短宽限」，
                # worker 会在下一个事件处自行跳出并释放扫描锁。
                abandoned.set()
                deadline = time.monotonic() + 0.25
                while True:
                    try:
                        if events.get(timeout=max(0.0, deadline - time.monotonic())) is _DONE:
                            break
                    except queue.Empty:
                        break

    def _stream_mods_impl(self):
        """流式扫描：每解析完一个 Mod 就产出一条事件，前端可“收一个显示一个”。

        产出事件（每条序列化为一行 NDJSON）：
          {'type':'meta','total':n}
          {'type':'mod','mod': {...ModInfo 字段...}}
          {'type':'conflict','name':...,'conflicts':[...]}   # 全量扫描完成后回填
          {'type':'done','count':n}
          {'type':'error','detail':...}
        """
        global _LAST_SCAN_KEY, _LAST_SCAN_RESULT, _LAST_CONFLICT_KEY
        if not self._addons_path:
            yield {'type': 'error', 'detail': 'Addons 路径未配置'}
            return

        addons_dir = Path(self._addons_path)
        if not addons_dir.exists():
            yield {'type': 'error', 'detail': f'Addons 目录不存在: {addons_dir}'}
            return

        # 枚举 vpk（与 scan_mods 保持一致）
        vpk_files = sorted(addons_dir.glob('*.vpk'), key=lambda f: f.stem.lower())
        workshop_dir = addons_dir / 'workshop'
        workshop_vpk = sorted(workshop_dir.glob('*.vpk'), key=lambda f: f.stem.lower()) if workshop_dir.exists() else []
        workshop_dir_vpk: list[tuple[Path, str]] = []  # (file_path, workshop_id)
        if workshop_dir.exists():
            for d in sorted(workshop_dir.iterdir()):
                if d.is_dir():
                    vl = sorted(d.glob('*.vpk'), key=lambda f: f.stem.lower())
                    if vl:
                        workshop_dir_vpk.append((vl[0], d.name))

        total = len(vpk_files) + len(workshop_vpk) + len(workshop_dir_vpk)

        # 构建 scan_key（与 scan_mods 一致：路径 + 名称/大小/修改时间）
        scan_parts = [self._addons_path]
        manifest: dict[str, float] = {}   # 相对路径(posix) -> mtime，供 /api/mods/scan-status 比对
        for fp in vpk_files:
            try:
                s = fp.stat()
                scan_parts.append(f"{fp.name}|{s.st_size}|{int(s.st_mtime)}")
                manifest[fp.name] = s.st_mtime
            except Exception:
                pass
        for fp in workshop_vpk:
            try:
                s = fp.stat()
                scan_parts.append(f"w|{fp.name}|{s.st_size}|{int(s.st_mtime)}")
                manifest[f"workshop/{fp.name}"] = s.st_mtime
            except Exception:
                pass
        for fp, ws_id in workshop_dir_vpk:
            try:
                s = fp.stat()
                scan_parts.append(f"wd|{ws_id}|{fp.name}|{s.st_size}|{int(s.st_mtime)}")
                manifest[f"workshop/{ws_id}/{fp.name}"] = s.st_mtime
            except Exception:
                pass
        scan_key = hashlib.md5('|'.join(scan_parts).encode()).hexdigest()
        # 记录磁盘现状（缓存命中与否都要记），供界面轮询发现「软件之外的文件变化」
        self._sync_scan_manifest(manifest)

        # 缓存命中：内容未变化 → 快速返回上次结果（含冲突），无需重新解析 VPK
        if _LAST_SCAN_RESULT and _LAST_SCAN_KEY == scan_key:
            _t_cache0 = time.perf_counter()
            yield {'type': 'meta', 'total': len(_LAST_SCAN_RESULT)}
            addonlist = self._read_addonlist()
            for mod in _LAST_SCAN_RESULT:
                list_key = f'workshop\\{mod.name}' if mod.is_workshop else mod.name
                mod.enabled = self._resolve_enabled(mod.name, list_key, addonlist)
            fp = _conflict_fingerprint(_LAST_SCAN_RESULT, self._addons_path)
            if fp != _LAST_CONFLICT_KEY:
                _detect_conflicts(_LAST_SCAN_RESULT, self._addons_path)
                _LAST_CONFLICT_KEY = fp
            for mod in _LAST_SCAN_RESULT:
                yield {'type': 'mod', 'mod': vars(mod)}
                yield {
                    'type': 'conflict',
                    'name': mod.name,
                    'conflicts': mod.conflicts,
                    'conflict_details': mod.conflict_details,
                    'conflict_hints': mod.conflict_hints,
                    'role': mod.role,
                    'role_tags': mod.role_tags,
                }
            _cached_elapsed = (time.perf_counter() - _t_cache0) * 1000
            _record_scan_perf('stream-cached', _cached_elapsed, len(_LAST_SCAN_RESULT))
            yield {
                'type': 'done',
                'count': len(_LAST_SCAN_RESULT),
                'cached': True,
                'elapsed_ms': round(_cached_elapsed, 1),
            }
            return

        print(f"[Scan] Streaming scan start (key={scan_key[:8]}...) total={total}")
        _t_stream0 = time.perf_counter()
        _first_mod_ms: Optional[float] = None
        yield {'type': 'meta', 'total': total}

        addonlist = self._read_addonlist()
        collected: list[ModInfo] = []
        mod_tasks = []

        with ThreadPoolExecutor(max_workers=_SCAN_WORKERS) as executor:
            for fp in vpk_files:
                mod_tasks.append(executor.submit(self._parse_vpk_fast, fp, addonlist, False, None))
            for fp in workshop_vpk:
                mod_tasks.append(executor.submit(self._parse_vpk_fast, fp, addonlist, True, fp.stem))
            for fp, ws_id in workshop_dir_vpk:
                mod_tasks.append(executor.submit(self._parse_vpk_fast, fp, addonlist, True, ws_id))

            for future in as_completed(mod_tasks):
                try:
                    mod = future.result()
                except Exception as e:
                    print(f"[Scan] Task error: {e}")
                    continue
                if mod:
                    collected.append(mod)
                    if _first_mod_ms is None:
                        _first_mod_ms = (time.perf_counter() - _t_stream0) * 1000
                    yield {'type': 'mod', 'mod': vars(mod)}

        collected.sort(key=lambda m: (0 if not m.is_workshop else 1, m.display_name.lower()))
        _detect_conflicts(collected, self._addons_path)
        _detect_duplicates(collected)

        _LAST_SCAN_KEY = scan_key
        _LAST_SCAN_RESULT = collected
        _LAST_CONFLICT_KEY = _conflict_fingerprint(collected, self._addons_path)

        # 重复安装只能在「全部解析完」之后判定（要比对两份包的目录树），
        # 所以单独补一条事件，前端收到后合并进对应条目。
        # 键用文件路径：同名文件可能同时存在于 addons 根与 workshop 下。
        dup_payload = {m.path: m.duplicates for m in collected if m.duplicates}
        if dup_payload:
            yield {'type': 'duplicates', 'items': dup_payload}

        # 全部解析完成后回填冲突
        for mod in collected:
            yield {
                'type': 'conflict',
                'name': mod.name,
                'conflicts': mod.conflicts,
                'conflict_details': mod.conflict_details,
                'conflict_hints': mod.conflict_hints,
                'role': mod.role,
                'role_tags': mod.role_tags,
            }

        print(f"[Scan] Stream done: {len(collected)} mods")
        _stream_elapsed = (time.perf_counter() - _t_stream0) * 1000
        _record_scan_perf(
            'stream',
            _stream_elapsed,
            len(collected),
            {
                'first_mod_ms': None if _first_mod_ms is None else round(_first_mod_ms, 1),
                'conflicts': len([m for m in collected if m.conflicts]),
            },
        )
        yield {
            'type': 'done',
            'count': len(collected),
            'cached': False,
            'elapsed_ms': round(_stream_elapsed, 1),
            'first_mod_ms': None if _first_mod_ms is None else round(_first_mod_ms, 1),
        }

    def _parse_vpk_fast(
        self, file_path: Path, addonlist: dict[str, bool],
        is_workshop: bool, workshop_id: Optional[str]
    ) -> Optional[ModInfo]:
        """Parse a single VPK into ModInfo (cached metadata)."""
        try:
            name = file_path.name
            list_key = f'workshop\\{name}' if is_workshop else name
            # 软件里设置过的状态优先（否则游戏/Steam 云改写过 addonlist.txt 后，
            # 界面上的禁用状态会被“反向”改回启用）
            is_enabled = self._resolve_enabled(name, list_key, addonlist)
            stat = file_path.stat()
            
            # Tags
            if is_workshop:
                tags = ['创意工坊 Mod']
                if workshop_id:
                    tags.append(f'ID: {workshop_id}')
            else:
                tags = ['外部 Mod']

            # ── VPK 容器版本检测 ──
            # L4D2 引擎只支持 VPK 版本 1；新版 VPKDir 打包器会产出版本 2，
            # 游戏启动时直接弹 "Unknown version 2"（引擎报错）。这里只读 header
            # 判版本，v2 立即标记为 unreadable，避免界面把它当正常 Mod、也避免
            # 冲突/标签/封面等后续解析浪费时间。
            try:
                vpk_ver = open_vpk(file_path.resolve(), read_header_only=True).version
            except Exception:
                vpk_ver = 1
            if vpk_ver != 1:
                return self._unreadable_mod(
                    file_path, addonlist, is_workshop, workshop_id,
                    RuntimeError(f'VPK 版本 {vpk_ver}，L4D2 引擎不支持（会报 "Unknown version {vpk_ver}"）'),
                    vpk_version=vpk_ver,
                )

            # Get cached metadata (fast on subsequent runs)
            # This also warms the manifest cache for conflict detection
            metadata = _get_metadata(file_path)
            
            # ── 分类标签（**多标签**）──
            # 手动优先：用户改过一次就以手动集合为准（可以删掉自动检测出来的类别）；
            # 没设置过则用内容自动检测出的多个标签（见 _get_metadata 的 category_tags）。
            override_tags = get_mod_tags_override(name)
            if override_tags is None:
                legacy = get_mod_category(name)      # 兼容早期版本的「单值手动分类」
                if legacy:
                    override_tags = [legacy]
            # 手动标签里可能混着用户自建标签，校验词表必须带上当前的标签池
            allowed_tags = all_tag_names()
            if override_tags is not None:
                category_tags = [t for t in override_tags if t in allowed_tags]
                tags_are_manual = True
            else:
                category_tags = list(metadata.get('category_tags') or [])
                # 兼容：极老缓存里只有单值 category，且必须是**当前**分类名才认
                # （否则「地图 / 材质/皮肤」这类旧分类名会被当成标签继续显示）
                if not category_tags and metadata.get('category') in _ALL_CATEGORY_NAMES:
                    category_tags = [metadata['category']]
                tags_are_manual = False

            # addoninfo 里作者自定义的标签（排除分类名/细分名与旧分类名，避免重复/过时）
            # 也排除用户自建标签：用户已经手动打上的标签不该被 addoninfo 的同名条目顶到前面
            extra_tags = [
                t for t in (metadata.get('tags') or [])
                if t not in allowed_tags and t not in _LEGACY_CATEGORY_NAMES
            ]

            # Merge tags（不改 metadata 本身：它是缓存对象，就地修改会污染缓存）
            for t in extra_tags + category_tags:
                if t not in tags:
                    tags.append(t)
            
            # Display name
            display_name = metadata['display_name'] or (name[:-4] if name.lower().endswith('.vpk') else name)
            
            # 封面优先级：
            #   1) 与 vpk 同名的外部图片（xxx.vpk ↔ xxx.jpg/png/…）—— 本地 Mod 与工坊
            #      都支持（以前只对工坊生效、且只认 .jpg，于是本地同名图片一直不显示）
            #   2) VPK 内部提取出来的封面（已缓存在 _VPK_CACHE_DIR）
            thumbnail_url = metadata.get('thumbnail_url')
            sidecar = _find_sidecar_thumbnail(file_path)
            if sidecar is not None:
                thumbnail_url = f'/api/thumbnail?path={quote(str(sidecar.resolve()))}'
            
            # 「缺 addoninfo.txt」只对本地产包判定：工坊目录里的包由 Steam 侧记录元数据，
            # 少了这个文件也不会被游戏强行启用（历史数据里 11 个工坊包缺它但表现正常）。
            missing_addoninfo = False
            if not is_workshop:
                missing_addoninfo = _has_addoninfo(file_path) is False

            return ModInfo(
                name=name, display_name=display_name,
                path=str(file_path.resolve()),
                size_bytes=stat.st_size, enabled=is_enabled,
                is_workshop=is_workshop, workshop_id=workshop_id,
                last_modified=datetime.fromtimestamp(stat.st_mtime).isoformat(),
                added_at=datetime.fromtimestamp(file_created_ts(stat)).isoformat(),
                tags=tags, thumbnail_url=thumbnail_url,
                vpk_title=metadata.get('vpk_title'),
                author=metadata.get('author'),
                description=metadata.get('description'),
                version=metadata.get('version'),
                category=(category_tags[0] if category_tags else None),
                tags_manual=tags_are_manual,
                coverage=(metadata.get('coverage') or {}),
                missing_addoninfo=missing_addoninfo,
                unreadable=bool(metadata.get('unreadable')),
                unreadable_reason=metadata.get('unreadable_reason'),
                vpk_version=1,
            )
        except Exception as e:
            print(f"[VPK] Error {file_path.name}: {e}")
            # 坏包 / 被截断 / 目录树编码异常：以前这里 return None，这张卡就从列表里
            # 直接消失了 —— 用户看到的是"我明明装了，软件里根本没有"，也没法删/禁用。
            # 现在产出一条最小记录并标记 unreadable，界面标「无法解析」。
            return self._unreadable_mod(file_path, addonlist, is_workshop, workshop_id, e)

    def _unreadable_mod(
        self, file_path: Path, addonlist: dict[str, bool],
        is_workshop: bool, workshop_id: Optional[str], exc: Exception,
        vpk_version: int = 1,
    ) -> ModInfo:
        """为解析失败的 VPK 产出一条最小可用的 ModInfo（只依赖 stat，不再碰包内容）。"""
        stat = None
        try:
            stat = file_path.stat()
        except OSError:
            pass
        name = file_path.name
        list_key = f'workshop\\{name}' if is_workshop else name
        try:
            is_enabled = self._resolve_enabled(name, list_key, addonlist)
        except Exception:
            is_enabled = False
        try:
            resolved = str(file_path.resolve())
        except OSError:
            resolved = str(file_path)
        return ModInfo(
            name=name,
            display_name=name[:-4] if name.lower().endswith('.vpk') else name,
            path=resolved,
            size_bytes=stat.st_size if stat else 0,
            enabled=is_enabled,
            is_workshop=is_workshop,
            workshop_id=workshop_id,
            last_modified=datetime.fromtimestamp(stat.st_mtime).isoformat() if stat else None,
            added_at=datetime.fromtimestamp(file_created_ts(stat)).isoformat() if stat else None,
            tags=['创意工坊 Mod'] if is_workshop else ['外部 Mod'],
            unreadable=True,
            unreadable_reason=f'{type(exc).__name__}: {exc}',
            vpk_version=vpk_version,
        )

    def add_addoninfo(self, mod_name: str, path_hint: Optional[str] = None) -> dict:
        """给某个本地 Mod 的 VPK 补一份 addoninfo.txt。

        用户点卡片上的「缺 addoninfo」提示时调用。补上之后游戏才会把它列进
        「附加内容」，addonlist.txt 里的 "0" 也才真正生效。

        只处理本地包：工坊包归 Steam 管，重打包会在下次更新时被覆盖，
        而且工坊包本来就受 Steam 侧元数据保护，没有这个问题。
        """
        if not self._addons_path:
            raise RuntimeError('还没设置 Addons 目录')
        found = self._resolve_path_hint(path_hint) or self.find_mod_file(mod_name)
        if not found:
            raise RuntimeError('找不到这个 Mod 的文件，可能已被移动或删除')
        file_path, is_workshop = found

        if is_workshop:
            raise RuntimeError('创意工坊的 Mod 不能改写：工坊包由 Steam 管理，重打包会在下次更新时被覆盖')
        state = _has_addoninfo(file_path)
        if state is True:
            return {'status': 'already', 'mod': None}

        metadata = {}
        try:
            metadata = _get_vpk_data(file_path) or {}
        except Exception:
            metadata = {}

        result = vpk_repair.inject_addoninfo(
            file_path,
            title=metadata.get('vpk_title') or metadata.get('display_name') or file_path.stem,
            author=metadata.get('author') or '',
            description=metadata.get('description') or '',
        )
        # 文件被重写：内存缓存必须丢，否则界面还是旧的「缺 addoninfo」
        _forget_vpk_caches(file_path)

        addonlist = self._read_addonlist()
        mod = self._parse_vpk_fast(file_path, addonlist, is_workshop, None)
        print(f"[Repair] addoninfo.txt injected into {file_path.name} ({result.get('status')})")
        return {'status': result.get('status', 'ok'), 'mod': vars(mod) if mod else None}

    def toggle_mod(self, mod_name: str, enable: Optional[bool] = None,
                   path_hint: Optional[str] = None) -> Optional[ModInfo]:
        if not self._addons_path:
            return None

        # 精确查找（不能再用 glob：mod 名里的 [ ] 会被当成字符类，
        # 导致「点启用没反应」—— 详见 find_mod_file 的说明）
        # path_hint 优先：同名文件可能同时存在于 addons 根与 workshop 下
        found = self._resolve_path_hint(path_hint) or self.find_mod_file(mod_name)
        if not found:
            return None
        file_path, is_workshop = found

        addonlist = self._read_addonlist()
        canonical_key = f'workshop\\{file_path.name}' if is_workshop else file_path.name
        # 用「界面同一套逻辑」取当前状态，并把值写到文件里真实存在的那个条目上：
        #   - 取反基准与界面显示一致 → 点一下必然切换（不会出现「点了没反应」）
        #   - 兼容 workshop/<id>/<name>.vpk 等写法 → 不会分裂成两条互不相关的记录
        list_key = self._resolve_list_key(addonlist, canonical_key)
        current = self._resolve_enabled(file_path.name, canonical_key, addonlist)
        new_enabled = not current if enable is None else enable
        addonlist[list_key] = new_enabled
        self._write_addonlist(addonlist)

        # 同名副本（addons 根 + workshop 各一份）存在时，偏好必须按 list_key 记：
        # 按文件名记的话两份共用一条，禁用其中一份会让另一份在界面上也变成禁用。
        twin_exists = any(
            p.name.lower() == file_path.name.lower()
            and str(p.resolve()).lower() != str(file_path.resolve()).lower()
            for p, _ws in self.iter_mod_files()
        )

        # 把用户的选择持久化为「软件配置」：游戏（或 Steam 云同步）之后改写
        # addonlist.txt 时，软件仍按这里的设置显示，并在启动游戏前写回文件。
        try:
            set_mod_enabled(canonical_key if twin_exists else file_path.name, new_enabled)
            # 记下「有改动还没写回 addonlist.txt」：界面左下角的「应用」按钮会点亮
            set_prefs_dirty(True)
        except Exception as e:
            print(f"[Toggle] Failed to persist state for {file_path.name}: {e}")
        self.invalidate_mod_enabled_cache()
        
        # Invalidate scan cache so next scan_mods() will re-detect conflicts correctly
        global _LAST_SCAN_KEY, _LAST_SCAN_RESULT, _LAST_CONFLICT_KEY
        _LAST_SCAN_KEY = None
        _LAST_SCAN_RESULT = []
        _LAST_CONFLICT_KEY = None
        
        return self._parse_vpk_fast(file_path, addonlist, is_workshop,
                                     file_path.stem if is_workshop else None)

    def set_mod_category(self, mod_name: str, category: Optional[str]) -> Optional[ModInfo]:
        if not self._addons_path:
            return None

        # 同样要精确查找：含 [ ] 的 mod 名用 glob 会匹配不到（分类改不上）
        found = self.find_mod_file(mod_name)
        if not found:
            return None
        file_path, is_workshop = found

        if category:
            set_mod_category(file_path.name, category)
        else:
            set_mod_category(file_path.name, None)
        
        # Invalidate metadata cache for this file so it re-parses with new override
        _VPK_METADATA_CACHE.pop(str(file_path.resolve()), None)
        
        addonlist = self._read_addonlist()
        return self._parse_vpk_fast(file_path, addonlist, is_workshop,
                                     file_path.stem if is_workshop else None)

    def set_mod_tags(self, mod_name: str, tags: Optional[list]) -> Optional[ModInfo]:
        """设置 / 清除某个 Mod 的分类标签（传 None = 恢复「跟随内容自动检测」）。

        支持多标签：传进来的列表就是最终的标签集合（可以只留一个，也可以同时留多个）。
        只接受合法的分类名（见 CATEGORIES、tagger.FINE_TAGS 与用户自建的标签池），
        自动去重并保持传入顺序。
        """
        if not self._addons_path:
            return None

        found = self.find_mod_file(mod_name)
        if not found:
            return None
        file_path, is_workshop = found

        try:
            if tags is None:
                set_mod_tags_override(file_path.name, None)
            else:
                cleaned = [str(t).strip() for t in tags if str(t).strip()]
                allowed = all_tag_names()
                valid = [t for t in dict.fromkeys(cleaned) if t in allowed]
                set_mod_tags_override(file_path.name, valid)
        except Exception as e:
            print(f"[Tags] Failed to persist tags for {file_path.name}: {e}")
            return None

        # 扫描结果缓存失效：下次扫描/刷新就带上新标签
        global _LAST_SCAN_KEY, _LAST_SCAN_RESULT, _LAST_CONFLICT_KEY
        _LAST_SCAN_KEY = None
        _LAST_SCAN_RESULT = []
        _LAST_CONFLICT_KEY = None

        addonlist = self._read_addonlist()
        return self._parse_vpk_fast(file_path, addonlist, is_workshop,
                                     file_path.stem if is_workshop else None)

    def delete_mod(self, mod_name: str, path_hint: Optional[str] = None) -> bool:
        if not self._addons_path:
            return False

        # 精确查找：名字里的 [ ] 会让 glob 匹配失败（表现为「删不掉」）
        # path_hint 优先：同名文件同时存在于 addons 根与 workshop 时，必须能指定删哪一份
        found = self._resolve_path_hint(path_hint) or self.find_mod_file(mod_name)
        if not found:
            return False
        file_path, _ = found
        parent = file_path.parent

        try:
            file_path.unlink()
        except Exception:
            return False

        # 还有同名副本（重复安装、只删了其中一份）时保留启用偏好：
        # 偏好是按文件名存的，删掉会连带把留下来的那份设置一起清空
        twin_exists = any(
            p.name.lower() == file_path.name.lower() and p.exists()
            for p, _ws in self.iter_mod_files()
        )

        # Clear caches for this file
        _VPK_MANIFEST_CACHE.pop(str(file_path.resolve()), None)
        _VPK_METADATA_CACHE.pop(str(file_path.resolve()), None)
        if not twin_exists:
            # 偏好可能按文件名存（普通 mod），也可能按 list_key 存（重复安装时）
            self._forget_mod_pref(file_path.name)
            self._forget_mod_pref(f'workshop\\{file_path.name}')

        # 连同名封面图一起删掉，避免留下一张孤儿图片
        for ext in ('.jpg', '.jpeg', '.png', '.webp', '.bmp'):
            try:
                sidecar = file_path.with_suffix(ext)
                if sidecar.is_file():
                    sidecar.unlink()
            except Exception:
                pass

        # 创意工坊的 `<id>/` 目录清空后一并移除
        try:
            if parent.name.lower() != 'workshop' and parent.parent.name.lower() == 'workshop':
                if parent.is_dir() and not any(parent.iterdir()):
                    shutil.rmtree(parent, ignore_errors=True)
        except Exception:
            pass

        return True
