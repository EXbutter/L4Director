"""Unified data storage service - stores mod metadata, packs, and settings in a single JSON file.
Zero external dependencies, uses Python standard library only."""

import json
import os
import threading
import time
from pathlib import Path
from typing import Optional
from dataclasses import dataclass, field, asdict, fields
from datetime import datetime


_CACHE_DIR = Path.home() / '.l4d2-manager'
_DATA_FILE = _CACHE_DIR / 'data.json'

# File lock for thread safety
_file_lock = threading.Lock()

# In-memory cache (avoids disk reads on every call)
_cache: Optional[dict] = None
_cache_timestamp: float = 0
_CACHE_TTL = 2.0  # seconds before re-reading from disk


@dataclass
class ModMeta:
    """Per-mod metadata stored persistently."""
    display_name: Optional[str] = None
    category: Optional[str] = None
    notes: Optional[str] = None
    tags: list[str] = field(default_factory=list)
    last_updated: Optional[str] = None
    # 用户在软件里手动设置的启用状态（None = 没设置过，跟随 addonlist.txt）。
    # 游戏（或 Steam 云同步）会改写 addonlist.txt，把软件里的禁用设置覆盖掉，
    # 所以软件需要自己持久化一份权威状态，并在启动游戏前写回文件。
    enabled: Optional[bool] = None
    # 用户手动设置的分类标签（None = 没设置过，跟随内容自动检测）。
    # 一旦设置过就以它为准：既能删掉自动检测出来的标签，也能一次加多个。
    tags_override: Optional[list[str]] = None
    # 用户手动声明的「自定义依赖」：本地 Mod 没有工坊 children 可查，
    # 但用户可能知道它依赖别的 Mod（如需要某个角色包 / 脚本包才能生效）。
    # 存的是依赖的 Mod 名（display_name / vpk 名均可，仅作提示，不做强校验）。
    dependencies: list[str] = field(default_factory=list)


@dataclass
class PackData:
    """整合包数据"""
    id: str
    name: str
    # 成员顺序的唯一来源（有序）。历史版本里它存的是 mod 文件名 / 归一化名。
    mod_ids: list[str] = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""
    # 本包内「目标为禁用」的成员（归一化 key），是 mod_ids 的子集。
    # 场景切换（apply）时按它决定每个成员该开还是该关。
    disabled_members: list[str] = field(default_factory=list)
    # 包级描述（卡片上一行说明），空串表示没填。
    description: str = ""
    # 钉住的封面成员 key；None = 沿用「最后一个仍存在的成员」。
    cover_mod: Optional[str] = None

    @classmethod
    def from_dict(cls, raw: dict) -> "PackData":
        """用字典构造，**过滤掉未知键**后再实例化。

        只加键、不迁 data.json 结构的前提下，旧版软件回滚后读到新版本写入的
        未知键（disabled_members/description/cover_mod 之外的未来字段）时，
        `PackData(**raw)` 会直接抛 TypeError —— 整个整合包列表都读不出来。
        这里丢掉不认识的键，保证前向/后向兼容。
        """
        known = {f.name for f in fields(cls)}
        data = {k: v for k, v in (raw or {}).items() if k in known}
        return cls(**data)


@dataclass
class AppSettings:
    """应用设置"""
    addons_path: Optional[str] = None
    theme: str = "dark"
    background: Optional[dict] = None
    # addonlist.txt 自动备份（「设置 → Addonlist 备份」）：
    addonlist_backup_enabled: bool = True
    addonlist_backup_interval_min: int = 30
    addonlist_backup_limit: int = 20
    # 用户自定义的 L4D2 启动参数（空格分隔的原文），加在 -insecure 之后原样传给游戏。
    # 空串 = 用默认启动；只加键，不影响既有 data.json 结构。
    launch_options: str = ""
    # 工具备份目录（DXVK / 8 人插件 / L4N 的备份都放这里）。
    # None/空 = 用默认位置（用户目录下的 tool_backups）。**不再往游戏目录里丢备份**。
    tool_backup_dir: Optional[str] = None


@dataclass
class ScanManifest:
    """扫描清单 - 用于增量扫描"""
    files: dict[str, float] = field(default_factory=dict)  # filename -> mtime
    last_scan: Optional[str] = None


@dataclass
class AppData:
    """顶层数据容器"""
    version: int = 2  # data format version
    mod_metas: dict[str, dict] = field(default_factory=dict)  # mod_name -> ModMeta dict
    packs: list[dict] = field(default_factory=list)  # list of PackData dicts
    settings: dict = field(default_factory=dict)  # AppSettings dict
    scan_manifest: dict = field(default_factory=dict)  # ScanManifest dict
    # 「软件最后一次写 addonlist.txt」的内容指纹（见 mod_scanner._collect_addonlist_changes）。
    # 指纹对不上 = 文件被外部（游戏 / Steam 云 / 手动编辑）改过 → 由界面弹窗询问用户是否同步。
    # 放在顶层而不是 settings 里：get_settings() 用 AppSettings(**settings) 构造，
    # 多出来的键会让它抛 TypeError。
    addonlist_state: dict = field(default_factory=dict)
    # 「游戏运行期间用户在软件里改过 Mod 启停」的标记。
    # 游戏（Add-ons 菜单）在退出时会把**它内存里认为的**启停状态写回 addonlist.txt，
    # 把用户在软件里刚做的设置覆盖掉 —— 用户反馈的「全部禁用后还有几十个 Mod 是启用、
    # 刷新又弹『检测到游戏内已启用』」就是这么来的（见 main._reapply_prefs_after_game_exit）。
    # 有该标记时，后端在检测到游戏进程退出后会以软件设置为准重新写回文件。
    pending_game_reapply: dict = field(default_factory=dict)
    # 「软件里的启停设置还没写回 addonlist.txt」的标记：改动 Mod 后置位、点「应用」后清除。
    # 界面上的「应用」按钮据此点亮，提醒用户还有改动没同步给游戏。
    prefs_dirty: bool = False
    # 用户自建的标签池（「最爱」「待测试」「某某系列」这类只有自己看得懂的归类）。
    # 和内置分类分开放：内置词表跟着代码走，自定义标签是纯用户数据 ——
    # 升级不该覆盖它，删标签也不该动内置词表。
    custom_tags: list[str] = field(default_factory=list)


def _get_default_data() -> dict:
    return asdict(AppData())


# 上一次「配置文件损坏被隔离」的记录。供 /api/status 汇报给界面，
# 让用户知道自己的合辑/自定义名没有被静默清空，而是留在旁边的备份里。
_last_recovery: Optional[dict] = None

# 「data.json 存在但读不出来」的原因（被占用 / 权限不足 / 盘掉线）。
# 一旦置位，本进程进入**只读模式**：所有写盘都被拒绝。
# 为什么必须这么做：以前读失败会回落到默认值并写进缓存，紧接着任何一次写盘
# （改个标签、勾一个 Mod）就会拿这份空默认值 replace 掉原文件 —— 用户的合辑、
# 自定义名、标签全没。宁可这一轮不让改，也不能把还能救回来的文件覆盖成空的。
_read_only_reason: Optional[str] = None


class DataStoreReadOnlyError(RuntimeError):
    """数据文件读不出来时，拒绝一切写操作。"""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(f'数据文件当前不可写：{reason}')


def get_last_recovery() -> Optional[dict]:
    """最近一次因为配置文件损坏而回落到默认值的记录（没有则为 None）。"""
    return dict(_last_recovery) if _last_recovery else None


def _quarantine_corrupt_data(reason: str) -> Optional[str]:
    """把损坏的 data.json 改名留档，返回备份路径。

    以前解析失败直接回落默认值，紧接着任何一次写盘（改个分类、勾一个 Mod）
    就会拿默认值把原文件 replace 掉 —— 用户的合辑、自定义名称、标签全没，且毫无提示。
    现在先把原文件挪到 data.json.corrupt-<时间戳>，至少还能手工捞回来。
    """
    global _last_recovery

    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    target = _DATA_FILE.with_name(f'{_DATA_FILE.name}.corrupt-{stamp}')
    # 同一秒内连着损坏两次时不要互相覆盖（时间戳精度只有秒）
    if target.exists():
        for i in range(2, 100):
            candidate = _DATA_FILE.with_name(f'{_DATA_FILE.name}.corrupt-{stamp}-{i}')
            if not candidate.exists():
                target = candidate
                break
    moved = True
    try:
        _DATA_FILE.replace(target)
    except OSError:
        # 改名失败（被杀软/编辑器占用、权限不足）：退化成复制，原文件先不动
        moved = False
        try:
            target.write_bytes(_DATA_FILE.read_bytes())
        except OSError:
            target = None  # type: ignore[assignment]

    _last_recovery = {
        'backup': str(target) if target else None,
        'reason': reason,
        'at': datetime.now().isoformat(),
        'moved': moved,
    }
    if target is not None:
        try:
            with open(_CACHE_DIR / 'recovery.log', 'a', encoding='utf-8') as fh:
                fh.write(f"[{_last_recovery['at']}] {reason} -> {target}\n")
        except OSError:
            pass
    return str(target) if target else None


def _read_data_raw() -> dict:
    """Read raw data from disk."""
    global _cache, _cache_timestamp, _read_only_reason

    now = time.time()
    if _cache is not None and (now - _cache_timestamp) < _CACHE_TTL:
        return _cache

    if _DATA_FILE.exists():
        raw_text: Optional[str] = None
        try:
            raw_text = _DATA_FILE.read_text(encoding='utf-8')
        except OSError as exc:
            # 读不到（被占用 / 权限 / 盘掉线）：进入只读模式，**绝不**拿默认值顶替。
            # 一旦把默认值写进缓存，下一次写盘就会把原文件覆盖成空文件，
            # 而这恰恰发生在"用户最需要原数据还在"的时候。
            _read_only_reason = f'无法读取 {_DATA_FILE}：{exc.strerror or exc}'
            print(f'[DataStore] {_read_only_reason}（进入只读模式，不会覆盖原文件）')
            return _get_default_data()

        if raw_text is not None:
            _read_only_reason = None
            data = None
            try:
                data = json.loads(raw_text)
            except json.JSONDecodeError as exc:
                _quarantine_corrupt_data(f'JSON 解析失败：{exc}')
            if isinstance(data, dict):
                # Version migration if needed
                if data.get('version', 0) < 2:
                    data = _migrate_v1_to_v2(data)
                _cache = data
                _cache_timestamp = now
                return data
            if data is not None:
                # 合法 JSON 但不是对象（例如被写成了数组/字符串）
                _quarantine_corrupt_data(f'顶层不是对象：{type(data).__name__}')

    # File doesn't exist or corrupt
    _read_only_reason = None
    default = _get_default_data()
    _cache = default
    _cache_timestamp = now
    return default


def get_read_only_reason() -> Optional[str]:
    """当前是否处于只读模式（data.json 存在但读不出来）。没有则为 None。"""
    return _read_only_reason


def _backup_previous_data():
    """写盘前把上一版留成 data.json.bak（只留一份，不滚动）。

    损坏隔离（data.json.corrupt-*）只处理"JSON 解析失败"，而一次逻辑 bug 或
    误操作把数据改乱了，文件本身是合法 JSON，隔离逻辑不会介入 —— 那时用户
    没有任何回滚手段。这里在正常写盘路径上补一份上一版快照。
    """
    try:
        if not _DATA_FILE.exists():
            return
        backup = _DATA_FILE.with_name(_DATA_FILE.name + '.bak')
        backup.write_bytes(_DATA_FILE.read_bytes())
    except OSError as exc:
        # 备份失败不该阻断主流程（磁盘满时用户更需要的是把新数据写下去）
        print(f'[DataStore] 备份上一版失败（不影响本次写入）：{exc}')


def _write_data_raw(data: dict):
    """Write data to disk atomically."""
    global _cache, _cache_timestamp

    if _read_only_reason:
        raise DataStoreReadOnlyError(_read_only_reason)

    _DATA_FILE.parent.mkdir(parents=True, exist_ok=True)

    # Atomic write: write to temp file, fsync, then rename.
    # 少了 fsync 的话数据只是交给 OS 的写缓存，rename 一旦先落盘而内容还没落，
    # 断电后 data.json 会是 0 字节 —— 下次启动就按「损坏」处理了。
    tmp_file = _DATA_FILE.with_suffix('.tmp')
    payload = json.dumps(data, ensure_ascii=False, indent=2, default=str)
    with open(tmp_file, 'w', encoding='utf-8') as fh:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())

    # 新内容已经安全落在临时文件里了，此时才动旧文件（备份 → 替换）
    try:
        _backup_previous_data()
        tmp_file.replace(_DATA_FILE)
    except OSError:
        # 写盘失败，但调用方已经就地改过 `_cache`（它的引用就是缓存本身），
        # 内存与磁盘此刻不一致。先把缓存作废，下次读取回到磁盘上的真实内容，
        # 避免出现"这次看着改成功了，重启又变回去"。
        _cache = None
        _cache_timestamp = 0
        try:
            tmp_file.unlink()
        except OSError:
            pass
        raise

    _cache = data
    _cache_timestamp = time.time()


def _migrate_v1_to_v2(data: dict) -> dict:
    """Migrate from v1 format to v2."""
    new_data = _get_default_data()

    # Migrate mod categories from old file
    old_categories_file = _CACHE_DIR / 'mod_categories.json'
    if old_categories_file.exists():
        try:
            old_cats = json.loads(old_categories_file.read_text(encoding='utf-8'))
            for mod_name, cat in old_cats.items():
                if mod_name not in new_data['mod_metas']:
                    new_data['mod_metas'][mod_name] = {}
                new_data['mod_metas'][mod_name]['category'] = cat
                new_data['mod_metas'][mod_name]['last_updated'] = datetime.now().isoformat()
        except Exception:
            pass

    # Migrate old config
    old_config = _CACHE_DIR / 'config.json'
    if old_config.exists():
        try:
            old_cfg = json.loads(old_config.read_text(encoding='utf-8'))
            if old_cfg.get('addons_path'):
                new_data['settings']['addons_path'] = old_cfg['addons_path']
        except Exception:
            pass

    new_data['version'] = 2
    return new_data


# ===== Public API =====

def get_mod_meta(mod_name: str) -> ModMeta:
    """Get metadata for a specific mod."""
    with _file_lock:
        data = _read_data_raw()
        raw = data['mod_metas'].get(mod_name, {})
        return ModMeta(**raw)


def set_mod_meta(mod_name: str, meta: ModMeta):
    """Set metadata for a specific mod."""
    with _file_lock:
        data = _read_data_raw()
        meta.last_updated = datetime.now().isoformat()
        data['mod_metas'][mod_name] = asdict(meta)
        _write_data_raw(data)


def get_all_mod_metas() -> dict[str, ModMeta]:
    """Get all mod metadata."""
    with _file_lock:
        data = _read_data_raw()
        result = {}
        for name, raw in data['mod_metas'].items():
            result[name] = ModMeta(**raw)
        return result


def get_mod_category(mod_name: str) -> Optional[str]:
    """Get category override for a mod."""
    meta = get_mod_meta(mod_name)
    return meta.category


def get_mod_dependencies(mod_name: str) -> list[str]:
    """读某个 Mod 的自定义依赖（用户手动声明的，仅作提示）。"""
    meta = get_mod_meta(mod_name)
    return list(meta.dependencies or [])


def set_mod_dependencies(mod_name: str, dependencies: list[str]) -> list[str]:
    """设置某个 Mod 的自定义依赖（整体替换）。"""
    meta = get_mod_meta(mod_name)
    cleaned = [str(d).strip() for d in dependencies if str(d).strip()]
    meta.dependencies = list(dict.fromkeys(cleaned))  # 去重、保序
    set_mod_meta(mod_name, meta)
    return list(meta.dependencies)


def get_mod_dependents(mod_name: str, aliases: Optional[list[str]] = None) -> list[str]:
    """反向依赖：找出哪些 Mod 在自定义依赖里声明了 `mod_name`。

    `aliases` 是 `mod_name` 的等价写法（display_name / vpk_title），
    因为自定义依赖里用户填的可能是有标题的显示名，也可能是文件名。
    """
    names = {mod_name}
    if aliases:
        names.update(str(a).strip() for a in aliases if str(a).strip())
    with _file_lock:
        data = _read_data_raw()
        out = []
        for owner_name, raw in data.get('mod_metas', {}).items():
            deps = raw.get('dependencies') if isinstance(raw, dict) else None
            if not deps:
                continue
            for d in deps:
                if str(d).strip() in names:
                    out.append(owner_name)
                    break
        return out


def set_mod_category(mod_name: str, category: Optional[str]):
    """Set category override for a mod."""
    meta = get_mod_meta(mod_name)
    meta.category = category
    set_mod_meta(mod_name, meta)


def get_mod_tags_override(mod_name: str) -> Optional[list[str]]:
    """用户手动设置的分类标签（None = 没设置过，跟随内容自动检测）。"""
    tags = get_mod_meta(mod_name).tags_override
    return list(tags) if tags is not None else None


def set_mod_tags_override(mod_name: str, tags: Optional[list[str]]):
    """设置 / 清除某个 Mod 的手动分类标签（传 None 表示恢复「跟随自动检测」）。"""
    meta = get_mod_meta(mod_name)
    meta.tags_override = list(tags) if tags is not None else None
    set_mod_meta(mod_name, meta)


# ===== 自定义标签池 =====
# 内置分类（CATEGORIES / tagger.FINE_TAGS）是代码里的词表，用户改不了。
# 自定义标签是用户自己起的名字，存在 data.json 顶层，可跨 Mod 复用、可筛选。

def get_custom_tags() -> list[str]:
    """用户自建的标签池。"""
    with _file_lock:
        data = _read_data_raw()
        raw = data.get('custom_tags')
        return [str(t) for t in raw] if isinstance(raw, list) else []


def set_custom_tags(tags: list[str]) -> list[str]:
    """整体覆盖自定义标签池（去重、保序、丢掉空串）。"""
    with _file_lock:
        data = _read_data_raw()
        cleaned = [str(t).strip() for t in tags if str(t).strip()]
        data['custom_tags'] = list(dict.fromkeys(cleaned))
        _write_data_raw(data)
        return list(data['custom_tags'])


def add_custom_tag(name: str) -> list[str]:
    """把标签加进池子（已存在就原样返回，不写盘）。"""
    name = str(name or '').strip()
    if not name:
        return get_custom_tags()
    with _file_lock:
        data = _read_data_raw()
        raw = data.get('custom_tags')
        current = [str(t) for t in raw] if isinstance(raw, list) else []
        if name in current:
            return list(current)
        current.append(name)
        data['custom_tags'] = current
        _write_data_raw(data)
        return list(current)


def remove_custom_tag(name: str) -> tuple[list[str], int]:
    """删除标签定义，并把它从所有 Mod 身上一起摘掉。

    只删池子里的条目是不够的：Mod 的 tags_override 里还留着这个名字，
    卡片会继续显示一个「筛选栏里已经不存在」的标签，点它又筛不出任何东西。
    返回 (剩余标签, 被清理的 Mod 数)。
    """
    name = str(name or '').strip()
    with _file_lock:
        data = _read_data_raw()
        raw = data.get('custom_tags')
        current = [str(t) for t in raw] if isinstance(raw, list) else []
        # 池子里没有这个标签 = 它要么是内置标签（大类/细分/收藏），要么从来不存在。
        # 这种情况下**什么都不做**：以前会继续往下遍历所有 Mod 摘引用，
        # 一个 DELETE /api/custom-tags/我的最爱 就能把全库的收藏标签抹掉。
        if name not in current:
            return list(current), 0

        remaining = [t for t in current if t != name]

        touched = 0
        for raw_meta in data.get('mod_metas', {}).values():
            override = raw_meta.get('tags_override')
            if isinstance(override, list) and name in override:
                kept = [t for t in override if t != name]
                # 摘完一个标签都不剩 = 这个 Mod 本来只挂着自定义标签。
                # 此时回落成 None（恢复自动检测），否则它会变成「什么分类都没有」，
                # 在按类型筛选时彻底消失 —— 而用户只是删掉了一个标签而已。
                raw_meta['tags_override'] = kept or None
                touched += 1

        if remaining != current or touched:
            data['custom_tags'] = remaining
            _write_data_raw(data)
        if touched:
            # 扫描结果里嵌着每个 Mod 的最终标签，删完标签必须作废那份缓存，
            # 否则界面刷新拿到的还是「带着这个标签」的旧结果。
            # data_store 不能直接 import mod_scanner（mod_scanner 反过来依赖它，
            # 会循环导入），所以延迟到真正用到时再导。
            try:
                from .mod_scanner import invalidate_scan_cache
                invalidate_scan_cache()
            except Exception:
                pass
        return remaining, touched


def get_mod_enabled(mod_name: str) -> Optional[bool]:
    """Get the user-set enabled state for a mod (None = never set by the user)."""
    return get_mod_meta(mod_name).enabled


def set_mod_enabled(mod_name: str, enabled: Optional[bool]):
    """Persist the user-set enabled state for a mod."""
    meta = get_mod_meta(mod_name)
    meta.enabled = enabled
    set_mod_meta(mod_name, meta)


def get_all_mod_enabled() -> dict[str, bool]:
    """Get every mod that has a user-set enabled state (mod_name -> enabled)."""
    result: dict[str, bool] = {}
    for name, meta in get_all_mod_metas().items():
        if meta.enabled is not None:
            result[name] = bool(meta.enabled)
    return result


def commit_mod_state_changes(
    states: Optional[dict[str, Optional[bool]]] = None,
    prefs_dirty: Optional[bool] = None,
    addonlist_state: Optional[dict] = None,
) -> bool:
    """把「一次 Mod 启停切换」涉及的多类改动合成**一次** data.json 写盘。

    一次批量启停会同时改动三样东西：addonlist.txt 的内容指纹、每个 Mod 的启用偏好、
    「有改动还没应用」标记。它们本来就住在同一份 data.json 里，但以前分三次调用
    （set_addonlist_state / set_mods_enabled_bulk / set_prefs_dirty），
    于是每次开关要 3 次「读 → 原子写（fsync + .bak 备份）」。这里收进同一个
    _file_lock 与同一次 _write_data_raw：要么全部落盘、要么一个字节都不动，
    也不会留下「偏好写进去了、脏标记没写」这种半截状态。

    参数都可选，None = 本次不改那一部分。返回是否真的写了盘
    （传进来的东西都已经一致时不写，避免空转 fsync）。
    """
    has_states = bool(states)
    with _file_lock:
        data = _read_data_raw()
        # 先判断「要不要写」，再改 data —— _read_data_raw() 返回的就是缓存本体，
        # 先改后不写会让内存与磁盘不一致（下一次别的写入会把这份未确认的改动带出去）。
        states_need_write = has_states and any(
            (data['mod_metas'].get(name) or {}).get('enabled') != enabled
            for name, enabled in states.items()
        )
        dirty_needs_write = prefs_dirty is not None and bool(data.get('prefs_dirty')) != bool(prefs_dirty)
        state_needs_write = bool(addonlist_state)
        if not states_need_write and not dirty_needs_write and not state_needs_write:
            return False

        if states_need_write:
            now = datetime.now().isoformat()
            for name, enabled in states.items():
                meta = dict(data['mod_metas'].get(name) or {})
                meta['enabled'] = enabled
                meta['last_updated'] = now
                data['mod_metas'][name] = meta
        if dirty_needs_write:
            data['prefs_dirty'] = bool(prefs_dirty)
        if state_needs_write:
            data['addonlist_state'] = {
                'fingerprint': addonlist_state.get('fingerprint') or '',
                'path': addonlist_state.get('path'),
                'updated_at': datetime.now().isoformat(),
            }
        _write_data_raw(data)
        return True


def set_mods_enabled_bulk(states: dict[str, Optional[bool]]):
    """批量持久化 mod 启用状态（整个整合包一次写盘，而不是逐个 mod 写一次）。

    逐个 set_mod_enabled() 会每个 mod 都读写一遍 data.json，整合包里有几百个 mod 时
    会明显卡顿，甚至因为请求乱序导致界面状态回退。

    只是 commit_mod_state_changes() 的单用途包装：一次切换里还要顺手写
    「未应用标记 / addonlist 指纹」时，直接调那个入口就能省掉多余的写盘。
    """
    commit_mod_state_changes(states=states)


def get_mod_display_name(mod_name: str) -> Optional[str]:
    """Get display name override for a mod."""
    meta = get_mod_meta(mod_name)
    return meta.display_name


def set_mod_display_name(mod_name: str, display_name: Optional[str]):
    """Set display name override for a mod."""
    meta = get_mod_meta(mod_name)
    meta.display_name = display_name
    set_mod_meta(mod_name, meta)


# ===== Pack API =====

def get_packs() -> list[PackData]:
    """Get all packs."""
    with _file_lock:
        data = _read_data_raw()
        return [PackData.from_dict(p) for p in data['packs']]


def save_packs(packs: list[PackData]):
    """Save all packs (atomic replace)."""
    with _file_lock:
        data = _read_data_raw()
        data['packs'] = [asdict(p) for p in packs]
        _write_data_raw(data)


def add_pack(name: str, mod_ids: Optional[list[str]] = None) -> PackData:
    """Create a new pack, optionally with initial members.

    「把已启用的 Mod 一键导入新整合包」走这条路：先建空包再发一次 PUT 会多一次
    读写盘，中途失败还会留下一个空包。
    """
    packs = get_packs()
    now = datetime.now().isoformat()

    seen: set[str] = set()
    members: list[str] = []
    for raw in (mod_ids or []):
        mod_id = str(raw or '').strip()
        if mod_id and mod_id not in seen:
            seen.add(mod_id)
            members.append(mod_id)

    # 毫秒时间戳做 id，同一毫秒内连续创建会撞号（撞了后面那个包就再也选不中）
    pack_id = str(int(time.time() * 1000))
    existing_ids = {p.id for p in packs}
    while pack_id in existing_ids:
        pack_id = str(int(pack_id) + 1)

    new_pack = PackData(
        id=pack_id,
        name=name,
        mod_ids=members,
        created_at=now,
        updated_at=now,
    )
    packs.append(new_pack)
    save_packs(packs)
    return new_pack


def delete_pack(pack_id: str) -> bool:
    """Delete a pack by ID."""
    packs = get_packs()
    filtered = [p for p in packs if p.id != pack_id]
    if len(filtered) == len(packs):
        return False
    save_packs(filtered)
    return True


def rename_pack(pack_id: str, new_name: str) -> bool:
    """Rename a pack."""
    packs = get_packs()
    for p in packs:
        if p.id == pack_id:
            p.name = new_name
            p.updated_at = datetime.now().isoformat()
            save_packs(packs)
            return True
    return False


def add_mod_to_pack(pack_id: str, mod_id: str) -> bool:
    """Add a mod to a pack by mod_id (file path hash)."""
    packs = get_packs()
    for p in packs:
        if p.id == pack_id and mod_id not in p.mod_ids:
            p.mod_ids.append(mod_id)
            p.updated_at = datetime.now().isoformat()
            save_packs(packs)
            return True
    return False


def remove_mod_from_pack(pack_id: str, mod_id: str) -> bool:
    """Remove a mod from a pack."""
    packs = get_packs()
    for p in packs:
        if p.id == pack_id and mod_id in p.mod_ids:
            p.mod_ids = [m for m in p.mod_ids if m != mod_id]
            # 成员被移除后，它不该再留在「本包内目标禁用」列表里（否则会变成幽灵引用）
            p.disabled_members = [m for m in p.disabled_members if m != mod_id]
            p.updated_at = datetime.now().isoformat()
            save_packs(packs)
            return True
    return False


def _normalize_mod_key(name: str) -> str:
    """mod 名归一化：与 mod_scanner._normalize_mod_key 保持一致。

    用于「删除 Mod 时清理整合包」等场景，避免因为历史写法差异
    （`mod-xxx.vpk` / 缺扩展名 / 大小写）漏掉整合包里的残留成员。
    """
    n = str(name or '').strip().replace('\\', '/')
    n = n.rsplit('/', 1)[-1]
    if n.lower().startswith('mod-'):
        n = n[4:]
    if n.lower().endswith('.vpk'):
        n = n[:-4]
    return n.lower()


def add_mods_to_pack(pack_id: str, mod_ids: list[str]) -> bool:
    """批量把多个 mod 加入整合包（只写一次盘）。

    逐条调用 add_mod_to_pack() 会为每个 mod 读写一遍 data.json，并且前端每加一个就
    重新拉取一次整合包列表，响应乱序时界面会停在「只加进去一部分」的中间状态。
    """
    if not mod_ids:
        return False
    with _file_lock:
        data = _read_data_raw()
        changed = False
        for p in data['packs']:
            if p.get('id') != pack_id:
                continue
            ids = list(p.get('mod_ids', []))
            for m in mod_ids:
                if m not in ids:
                    ids.append(m)
                    changed = True
            if changed:
                p['mod_ids'] = ids
                p['updated_at'] = datetime.now().isoformat()
            break
        if changed:
            _write_data_raw(data)
        return changed


def remove_mods_from_pack(pack_id: str, mod_ids: list[str]) -> bool:
    """批量把多个 mod 移出整合包（只写一次盘）。"""
    if not mod_ids:
        return False
    with _file_lock:
        data = _read_data_raw()
        changed = False
        for p in data['packs']:
            if p.get('id') != pack_id:
                continue
            ids = list(p.get('mod_ids', []))
            drop = set(mod_ids)
            new_ids = [m for m in ids if m not in drop]
            if len(new_ids) != len(ids):
                p['mod_ids'] = new_ids
                # 移除成员的同时，把它从「本包内目标禁用」列表里摘掉
                disabled = list(p.get('disabled_members', []) or [])
                new_disabled = [m for m in disabled if m not in drop]
                if new_disabled != disabled:
                    p['disabled_members'] = new_disabled
                p['updated_at'] = datetime.now().isoformat()
                changed = True
            break
        if changed:
            _write_data_raw(data)
        return changed


def remove_mod_from_all_packs(mod_id: str) -> int:
    """把某个 mod 从所有整合包中移除（删除 Mod 后调用），返回受影响的整合包数。

    否则整合包里会残留已删除的文件名：包卡片上的数量虚高、详情页却一个都匹配不到，
    导出时还会报「文件缺失」。比较时用归一化名字，兼容历史写法差异。
    """
    target = _normalize_mod_key(mod_id)
    with _file_lock:
        data = _read_data_raw()
        affected = 0
        for p in data['packs']:
            ids = list(p.get('mod_ids', []))
            kept = [m for m in ids if _normalize_mod_key(m) != target]
            if len(kept) != len(ids):
                p['mod_ids'] = kept
                # 同步清理「本包内目标禁用」里的同一份引用（按归一化名比对）
                disabled = list(p.get('disabled_members', []) or [])
                new_disabled = [m for m in disabled if _normalize_mod_key(m) != target]
                if new_disabled != disabled:
                    p['disabled_members'] = new_disabled
                p['updated_at'] = datetime.now().isoformat()
                affected += 1
        if affected:
            _write_data_raw(data)
        return affected


# 用于区分「调用方没传这个字段」与「显式传 None 清空」（cover_mod 用）
_UNSET = object()


def _dedupe_str_list(values) -> list[str]:
    """去掉空串、去重、保序（成员整体替换 / disabled_members 归一化共用）。"""
    seen: set[str] = set()
    out: list[str] = []
    for raw in (values or []):
        v = str(raw or '').strip()
        if v and v not in seen:
            seen.add(v)
            out.append(v)
    return out


def update_pack(
    pack_id: str,
    *,
    name: Optional[str] = None,
    mod_ids: Optional[list[str]] = None,
    add_mods: Optional[list[str]] = None,
    remove_mods: Optional[list[str]] = None,
    add_mod: Optional[str] = None,
    remove_mod: Optional[str] = None,
    disabled_members: Optional[list[str]] = None,
    description: Optional[str] = None,
    cover_mod=_UNSET,
) -> Optional[PackData]:
    """一次性更新整合包的多个字段（**同一次原子写盘**，要么全成要么不动）。

    PUT /api/packs/{id} 会因为「改名 + 整体替换成员 + 改快照/描述/封面」同时到达，
    以前拆成 rename/add/remove 多次调用会有多次 fsync + .bak，中途失败还会留下半截
    状态。这里把全部改动收进一次 `_write_data_raw`。

    参数为 None 表示「本次不改这个字段」（cover_mod 用 _UNSET 区分「不改」与「显式置 null 清空」）。
    返回更新后的 PackData；包不存在返回 None。
    """
    with _file_lock:
        data = _read_data_raw()
        target = next((p for p in data['packs'] if p.get('id') == pack_id), None)
        if target is None:
            return None

        changed = False

        if name is not None:
            new_name = str(name).strip()
            if new_name and new_name != target.get('name'):
                target['name'] = new_name
                changed = True

        # ── 成员：先整体替换（如提供），再增删，全程保序去重 ──
        ids = list(target.get('mod_ids', []) or [])
        if mod_ids is not None:
            ids = _dedupe_str_list(mod_ids)
        for m in (add_mods or []):
            v = str(m or '').strip()
            if v and v not in ids:
                ids.append(v)
        if add_mod is not None:
            v = str(add_mod).strip()
            if v and v not in ids:
                ids.append(v)
        drop: set[str] = {str(m) for m in (remove_mods or [])}
        if remove_mod is not None:
            drop.add(str(remove_mod))
        if drop:
            ids = [m for m in ids if m not in drop]
        if ids != list(target.get('mod_ids', []) or []):
            target['mod_ids'] = ids
            changed = True

        # ── 目标禁用成员：必须是成员的子集；移除成员时自动摘掉 ──
        # 匹配同时容忍「成员原写法」与「归一化名」（与 apply 侧 _member_norm 一致），
        # 但**存回成员的原始写法**，保证 disabled_members 恒为 mod_ids 的子集。
        allowed = set(ids)
        allowed_norm: dict[str, str] = {}
        for m in ids:
            allowed_norm.setdefault(_normalize_mod_key(m), m)
        current_disabled = list(target.get('disabled_members', []) or [])
        wanted = _dedupe_str_list(disabled_members) if disabled_members is not None else current_disabled
        new_disabled: list[str] = []
        seen_disabled: set[str] = set()
        for m in wanted:
            canon = m if m in allowed else allowed_norm.get(_normalize_mod_key(m))
            if canon is not None and canon not in seen_disabled:
                seen_disabled.add(canon)
                new_disabled.append(canon)
        if new_disabled != current_disabled:
            target['disabled_members'] = new_disabled
            changed = True

        if description is not None:
            new_desc = str(description)
            if new_desc != (target.get('description') or ''):
                target['description'] = new_desc
                changed = True

        if cover_mod is not _UNSET:
            if cover_mod is None:
                new_cover = None
            else:
                v = str(cover_mod).strip()
                new_cover = v or None
            if new_cover != target.get('cover_mod'):
                target['cover_mod'] = new_cover
                changed = True

        if changed:
            target['updated_at'] = datetime.now().isoformat()
            _write_data_raw(data)
        return PackData.from_dict(target)


# ===== 服务器收藏 API =====
# 「主页 → 服务器」：收藏常玩的 L4D2 服务器（地址 + 备注名），一键加入。
# 地址存成「主机:端口」原文（可含域名/IP），加入时由前端拼成 steam://connect/ 深链。

def _server_id(favorites: list[dict]) -> str:
    """毫秒时间戳做 id，撞号时递增（与 add_pack 同一策略）。

    注意：必须传入**已加载的** favorites，内部不重新读盘 ——
    add_server_favorite 持锁时调用它，若这里再 get_server_favorites() 会嵌套
    获取同一个非可重入 _file_lock 造成死锁。
    """
    existing = {str(s.get('id') or '') for s in favorites}
    sid = str(int(time.time() * 1000))
    while sid in existing:
        sid = str(int(sid) + 1)
    return sid


def _normalize_server_address(address: str) -> str:
    """把「主机:端口」规整成可存可读的形态。

    允许：`host`、`host:port`、`ip`、`ip:port`、以及带 steam://connect/ 前缀的完整链接。
    去掉协议前缀、首尾空白；端口缺省补 27015（L4D2 默认）。纯主机名原样保留。
    """
    raw = str(address or '').strip()
    if not raw:
        return ''
    raw = raw.replace('steam://connect/', '').replace('steam://', '')
    raw = raw.strip()
    if not raw:
        return ''
    # 已带端口就不动；否则补默认端口（IPv6 先不做特殊处理，本项目面向本地/好友直连）
    host, sep, port = raw.rpartition(':')
    if sep and port and port.isdigit():
        return raw
    return f"{raw}:27015"


def get_server_favorites() -> list[dict]:
    """服务器收藏列表（按加入时间先后）。"""
    with _file_lock:
        data = _read_data_raw()
        raw = data.get('server_favorites')
        return [dict(s) for s in raw] if isinstance(raw, list) else []


def add_server_favorite(name: str, address: str) -> dict:
    """收藏一个服务器（name 可空 → 用地址当名字）。返回新条目，地址非法抛 ValueError。"""
    addr = _normalize_server_address(address)
    if not addr or addr.endswith(':'):
        raise ValueError('服务器地址无效：请填「IP:端口」或「域名:端口」')
    label = str(name or '').strip() or addr
    with _file_lock:
        data = _read_data_raw()
        raw = data.get('server_favorites')
        favorites = [dict(s) for s in raw] if isinstance(raw, list) else []
        # 去重：同地址不重复收藏
        if any(s.get('address') == addr for s in favorites):
            return dict(next(s for s in favorites if s.get('address') == addr))
        item = {
            'id': _server_id(favorites),
            'name': label,
            'address': addr,
            'created_at': datetime.now().isoformat(),
        }
        favorites.append(item)
        data['server_favorites'] = favorites
        _write_data_raw(data)
        return dict(item)


def update_server_favorite(server_id: str, **fields) -> bool:
    """更新收藏的服务器信息（server_name / map / players / ping_ms 等）。

    只写白名单字段，返回是否找到并更新。
    """
    allowed = {'name', 'server_name', 'map', 'players', 'max_players', 'ping_ms'}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return False
    with _file_lock:
        data = _read_data_raw()
        raw = data.get('server_favorites')
        favorites = [dict(s) for s in raw] if isinstance(raw, list) else []
        found = False
        for s in favorites:
            if s.get('id') == server_id:
                s.update(updates)
                found = True
                break
        if not found:
            return False
        data['server_favorites'] = favorites
        _write_data_raw(data)
        return True


def remove_server_favorite(server_id: str) -> bool:
    """删除一条服务器收藏。"""
    with _file_lock:
        data = _read_data_raw()
        raw = data.get('server_favorites')
        favorites = [dict(s) for s in raw] if isinstance(raw, list) else []
        kept = [s for s in favorites if s.get('id') != server_id]
        if len(kept) == len(favorites):
            return False
        data['server_favorites'] = kept
        _write_data_raw(data)
        return True


def clear_server_favorites() -> int:
    """一键清空所有服务器收藏，返回删除条数。"""
    with _file_lock:
        data = _read_data_raw()
        raw = data.get('server_favorites')
        favorites = [dict(s) for s in raw] if isinstance(raw, list) else []
        n = len(favorites)
        if not n:
            return 0
        data['server_favorites'] = []
        _write_data_raw(data)
        return n


# ===== Settings API =====

def get_setting(key: str, default=None):
    """Get a setting value."""
    with _file_lock:
        data = _read_data_raw()
        return data['settings'].get(key, default)


def set_setting(key: str, value):
    """Set a setting value."""
    with _file_lock:
        data = _read_data_raw()
        data['settings'][key] = value
        _write_data_raw(data)


def get_settings() -> AppSettings:
    """Get all settings.

    只取 AppSettings 里确实存在的字段：测试脚本历史上会往 settings 里写入
    `test_key` 之类的键，而 `AppSettings(**settings)` 遇到未知键会直接抛
    TypeError（用户环境里 data.json 一旦被污染，这个函数就永远不可用）。
    """
    with _file_lock:
        data = _read_data_raw()
        raw = data.get('settings')
        raw = raw if isinstance(raw, dict) else {}
        known = {f.name for f in fields(AppSettings)}
        return AppSettings(**{k: v for k, v in raw.items() if k in known})


def get_launch_options() -> str:
    """用户自定义的 L4D2 启动参数原文（空串 = 用默认）。"""
    return str(get_setting('launch_options') or '')


def set_launch_options(options: str) -> None:
    """保存用户自定义的 L4D2 启动参数（去掉首尾空白）。"""
    set_setting('launch_options', (options or '').strip())


# ===== Scan Manifest API =====

def get_scan_manifest() -> ScanManifest:
    """Get the scan manifest for incremental scanning."""
    with _file_lock:
        data = _read_data_raw()
        return ScanManifest(**data.get('scan_manifest', {}))


def save_scan_manifest(manifest: ScanManifest):
    """Save scan manifest."""
    with _file_lock:
        data = _read_data_raw()
        data['scan_manifest'] = asdict(manifest)
        _write_data_raw(data)


# ===== addonlist.txt 指纹（双向同步用） =====

def get_addonlist_state() -> dict:
    """读取「软件最后一次写 addonlist.txt」时记录的指纹信息。

    返回 {} 表示还没有基线（例如老版本升级上来的用户、或还没写过文件）。
    """
    with _file_lock:
        data = _read_data_raw()
        state = data.get('addonlist_state')
        return dict(state) if isinstance(state, dict) else {}


def set_addonlist_state(fingerprint: str, path: Optional[str] = None):
    """记录 addonlist.txt 的内容指纹（软件写入文件后 / 采纳外部改动后调用）。"""
    commit_mod_state_changes(addonlist_state={'fingerprint': fingerprint, 'path': path})


# ===== 「游戏退出后需要以软件设置为准重新写回」标记 =====

def _pending_mark_valid(state) -> bool:
    """标记是否存在且未过期（超过 24 小时视为过期，见 get_pending_game_reapply 的说明）。"""
    if not isinstance(state, dict) or not state.get('at'):
        return False
    try:
        at = datetime.fromisoformat(state['at'])
    except Exception:
        return False
    return (datetime.now() - at).total_seconds() < 24 * 3600


def get_pending_game_reapply() -> bool:
    """是否存在「游戏运行期间用户在软件里改过启停、需要以软件设置为准重新写回」的标记。

    标记带时间戳：超过 24 小时视为过期（例如用户改了设置就再没开过游戏，
    不能让它在下一次游戏退出时莫名其妙地吞掉游戏内的改动）。
    """
    with _file_lock:
        data = _read_data_raw()
        return _pending_mark_valid(data.get('pending_game_reapply'))


def set_pending_game_reapply(value: bool):
    """标记 / 清除「以软件设置为准重新写回 addonlist.txt」。"""
    with _file_lock:
        data = _read_data_raw()
        valid = _pending_mark_valid(data.get('pending_game_reapply'))
        # 已经是想要的状态就不写盘：游戏运行期间每次点启停都会走到这里，避免频繁写 data.json；
        # 过期的旧标记则会被下面的写入刷新成新时间戳（否则它会永远失效）。
        if value == valid:
            return
        data['pending_game_reapply'] = (
            {'at': datetime.now().isoformat(), 'reason': 'mod-state-changed-while-game-running'}
            if value else {}
        )
        _write_data_raw(data)


# ===== 「改动还没应用到游戏」标记（界面上的「应用」按钮据此点亮） =====

def get_prefs_dirty() -> bool:
    """软件里的启停设置是否有改动还没写回 addonlist.txt。"""
    with _file_lock:
        data = _read_data_raw()
        return bool(data.get('prefs_dirty'))


def set_prefs_dirty(value: bool):
    """置位 / 清除「有改动还没应用」标记（状态没变时不写盘）。"""
    with _file_lock:
        data = _read_data_raw()
        if bool(data.get('prefs_dirty')) == bool(value):
            return
        data['prefs_dirty'] = bool(value)
        _write_data_raw(data)


def _read_config_json() -> dict:
    """读历史遗留的 config.json（addons 路径 / steam key 等）。

    该文件是早期版本的独立配置，规格（docs-internal/07 第五节）里写明
    「读取优先级高于 data.json」。这里只读不写。
    """
    try:
        cfg = _CACHE_DIR / 'config.json'
        if cfg.exists():
            loaded = json.loads(cfg.read_text(encoding='utf-8'))
            return loaded if isinstance(loaded, dict) else {}
    except Exception:
        pass
    return {}


def get_addons_path() -> Optional[str]:
    """**唯一的 addons 路径真源**（扫描器、工具页、下载器都走这里）。

    历史坑：设置页保存路径时只写 `config.json`（扫描器读它），而工具页
    （DXVK / 8 人插件 / L4N）与下载器读的是 `data.json.settings.addons_path`。
    两边不同源 → data.json 里没有该键时工具拿到 None，静默回落到「扫 Steam 库」，
    于是「工具把 Mod 装到了另一个游戏目录」。

    现在的口径（与 07 规格一致）：config.json 优先，data.json 兜底。
    """
    cfg_path = _read_config_json().get('addons_path')
    if cfg_path:
        return cfg_path
    return get_setting('addons_path')


def set_addons_path(path: str):
    """保存 addons 路径：**两个来源一起写**，避免再次分叉。"""
    set_setting('addons_path', path)
    # config.json 也要同步（扫描器启动时优先从它恢复；老用户升级后两边一致）
    try:
        cfg_path = _CACHE_DIR / 'config.json'
        data = _read_config_json()
        data['addons_path'] = path
        data['updated_at'] = datetime.now().isoformat()
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cfg_path.with_name(cfg_path.name + '.tmp')
        with open(tmp, 'w', encoding='utf-8') as fh:
            fh.write(json.dumps(data, ensure_ascii=False, indent=2))
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(cfg_path)
    except OSError as e:
        print(f"[Config] 同步 addons 路径到 config.json 失败：{e}")
