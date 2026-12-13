"""Mod 域路由：列表 / 流式扫描、启停、标签与显示名、addonlist 双向同步、覆盖率看板。"""

import hashlib
import os
import threading
import time
import base64
import binascii
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

import app_state
from services.data_store import (
    add_custom_tag,
    get_custom_tags,
    get_mod_dependencies,
    get_mod_dependents,
    get_mod_display_name,
    get_prefs_dirty,
    remove_custom_tag,
    set_mod_dependencies,
    set_mod_display_name,
    set_pending_game_reapply,
)
from services.game_process import (
    game_is_running_cached,
    mark_pending_reapply_if_game_running,
)
from services.mod_scanner import (
    invalidate_scan_cache,
    invalidate_sidecar_cache,
    is_builtin_tag,
)

router = APIRouter()

# 列表里每条冲突明细最多带几个文件路径：冲突详情弹窗只需要给用户看「涉及哪些文件」
# 的线索，完整清单并不是列表首屏要展示的东西。文件路径（动辄 40~60 字符）是冲突明细里
# 最占体积的部分，再加上同一个冲突会同时出现在冲突双方的条目里，整份列表很容易被它撑大。
_CONFLICT_FILES_PREVIEW = 5


def _slim_conflict_detail(detail: dict) -> dict:
    """把一条冲突/提示明细裁成「列表首屏」需要的字段。

    冲突判定本身（严重度、涉及文件数 count、对方 Mod、对方角色标签）全部保留，
    只把 files 数组截到前 _CONFLICT_FILES_PREVIEW 条，并用 files_truncated 标记
    「还有更多」。完整的文件列表由 /api/mods/{name}/conflict-hints 按需取回，
    所以弹窗打开后信息不缺失。
    """
    files = detail.get('files') or []
    total = detail.get('count', len(files))
    head = files[:_CONFLICT_FILES_PREVIEW]
    slim = {
        'other': detail.get('other'),
        'severity': detail.get('severity'),
        'count': total,
        'files': head,
        'other_role_tags': detail.get('other_role_tags') or [],
    }
    if total > len(head):
        slim['files_truncated'] = True
    return slim


def _slim_mod_payload(mod) -> dict:
    """GET /api/mods 列表用的瘦身版 Mod 字典（不改动 ModInfo 本身）。

    - conflict_details：保留严重度/计数/对方角色标签，files 截断到前若干条；
    - conflict_hints：列表不再全量下发（软重叠通常比硬冲突还多，是 payload 大户），
      只保留条数 conflict_hints_count；完整提示由 /api/mods/{name}/conflict-hints 取回。
    """
    data = vars(mod).copy()
    data['conflict_details'] = [
        _slim_conflict_detail(d) for d in (mod.conflict_details or [])
    ]
    data['conflict_hints'] = []
    data['conflict_hints_count'] = len(mod.conflict_hints or [])
    return data


def _find_scanned_mod(mod_name: str):
    """按名称在扫描结果里找一个 ModInfo；找不到返回 None。"""
    try:
        for m in app_state.scanner.scan_mods():
            if m.name == mod_name:
                return m
    except Exception:
        pass
    return None


def _mod_title(mod_name: str) -> str:
    """展示名口径，与前端 getModTitle 一致：用户改名 → vpk_title → display_name → name。"""
    override = get_mod_display_name(mod_name)
    if override:
        return override
    m = _find_scanned_mod(mod_name)
    if m:
        return m.vpk_title or m.display_name or m.name
    return mod_name


def _mod_aliases(mod_name: str) -> set[str]:
    """一个 Mod 的所有等价写法（用于匹配自定义依赖里的名字）。"""
    aliases = {mod_name}
    override = get_mod_display_name(mod_name)
    if override:
        aliases.add(override)
    m = _find_scanned_mod(mod_name)
    if m:
        if m.display_name:
            aliases.add(m.display_name)
        if m.vpk_title:
            aliases.add(m.vpk_title)
    return aliases


@router.get("/api/mods")
def list_mods():
    """获取所有 Mod 列表（冲突明细瘦身 + 冲突提示按需加载）。"""
    mods = app_state.scanner.scan_mods()
    return {
        "count": len(mods),
        "mods": [_slim_mod_payload(m) for m in mods]
    }


@router.get("/api/mods/{mod_name}/conflict-hints")
def get_mod_conflict_hints(mod_name: str, path: Optional[str] = None):
    """按需取回某个 Mod 的完整冲突明细与提示（列表接口只给了计数/前几条）。

    列表 payload 为了瘦身把每条明细的 files 截断、conflict_hints 置空；
    用户在「冲突详情」弹窗里需要看到完整文件清单与全部提示，就由这里补齐。
    返回的是冲突判定原始结果，不改判定语义。
    """
    from urllib.parse import unquote
    mod_name = unquote(mod_name)
    path = unquote(path) if path else None

    mods = app_state.scanner.scan_mods()
    target = None
    for m in mods:
        if m.name != mod_name:
            continue
        if path is None or m.path == path:
            target = m
            break
    if target is None:
        raise HTTPException(
            status_code=404,
            detail=f"在 Mod 列表里找不到「{mod_name}」",
        )
    return {
        "name": target.name,
        "path": target.path,
        "conflict_details": target.conflict_details,
        "conflict_hints": target.conflict_hints,
    }


@router.post("/api/mods/refresh-covers")
def refresh_covers():
    """清掉「同名封面图」的查找缓存。

    拖放导入时会把与 .vpk 同名的封面图片一起复制进 addons 目录。
    `_find_sidecar_thumbnail` 为了少 stat 几次带了 3 秒 TTL，导入后立刻
    重新扫描时会命中「之前没有封面」的旧结果，卡片要等一会儿才出图。
    导入成功后由渲染进程调用这个接口，下次扫描就能立刻识别新图片。
    """
    invalidate_sidecar_cache()
    return {"ok": True}


@router.get("/api/mods/stream")
def stream_mods():
    """流式返回 Mod 列表（NDJSON）：每解析完一个就推送一行，前端可边收边显示，
    冷启动/首次扫描时无需等待全部解析完成。"""
    import json as _json

    def gen():
        try:
            for evt in app_state.scanner.stream_mods():
                yield _json.dumps(evt, ensure_ascii=False, default=str) + "\n"
        except Exception as e:
            print(f"[Scan] Stream error: {e}")
            yield _json.dumps({"type": "error", "detail": str(e)}) + "\n"

    return StreamingResponse(gen(), media_type="application/x-ndjson")


# ── 游戏内启停改动的「询问式同步」 ───────────────────────────────────────
# 游戏退出时会把 Add-ons 菜单里的启停状态写回 addonlist.txt。软件用「内容指纹」
# 判断这个文件是否被自己以外的东西改过（详见 mod_scanner._collect_addonlist_changes），
# 但**不**自动采纳 —— 由界面弹窗询问用户「是否同步」，避免把 Steam 云同步回来的
# 旧配置悄悄盖掉用户在软件里的设置。


@router.get("/api/mods/addonlist-changes")
def get_addonlist_changes():
    """检测游戏内（或 Steam 云）改动过的 Mod 启停，返回待用户确认的变更列表。

    游戏里「附加内容 → 完成」会把游戏内的启停状态写入 addonlist.txt，
    这里照常检测、由用户决定「同步 / 忽略」。
    游戏退出时若软件里有更新过的设置，后端会先自动以软件设置为准写回文件
    （见 _reapply_prefs_after_game_exit），所以不会出现「拿游戏内存里的旧状态覆盖
    软件设置，还回头问用户」的情况。
    """
    changes = app_state.scanner.get_pending_addonlist_changes()
    return {"pending": len(changes) > 0, "count": len(changes), "changes": changes}


@router.post("/api/mods/apply-prefs")
def apply_mod_prefs_endpoint():
    """「应用到游戏」：把软件里记录的 Mod 启停状态写入 addonlist.txt。

    L4D2 会在这些时机重新读取该文件：
      * 启动时加载完创意工坊订阅之后；
      * 进入「附加内容（Add-ons）」菜单、以及在该菜单里点「完成」时。
    所以游戏**运行中**也能生效：点完这个按钮后，在游戏里进一次「附加内容」菜单即可；
    游戏没运行时，下次启动游戏就是最新状态。
    """
    if not app_state.scanner.get_addons_path():
        raise HTTPException(status_code=400, detail="请先配置 Addons 目录")

    count = app_state.scanner.apply_mod_prefs_to_addonlist()
    # count == 0 有两种可能：本来就没有需要写的条目，或者写失败了。
    # 后者必须报出来 —— 否则用户点完「应用」看到成功，进游戏发现设置没变。
    write_error = app_state.scanner.last_addonlist_error()
    if write_error and count == 0:
        raise HTTPException(
            status_code=500,
            detail=f"设置已保存在软件里，但写入 addonlist.txt 失败：{write_error}",
        )
    game_running = game_is_running_cached()
    if not game_running:
        # 游戏没在运行：文件就是最终状态，不需要再纠正
        set_pending_game_reapply(False)
    # 游戏运行中则**保留**标记：游戏内存里可能还持有旧状态，退出时会把旧状态写回文件，
    # 留着标记能让后端在游戏退出后再自动纠正一次（见 _reapply_prefs_after_game_exit）
    return {"status": "ok", "count": count, "game_running": game_running}


@router.post("/api/mods/addonlist-changes/apply")
def apply_addonlist_changes():
    """用户点「同步」：把游戏里的启停改动写进软件记录。"""
    count = app_state.scanner.apply_addonlist_changes()
    return {"status": "ok", "count": count}


@router.post("/api/mods/addonlist-changes/dismiss")
def dismiss_addonlist_changes():
    """用户点「忽略」：不动软件记录（启动游戏时仍以软件里的设置为准），不再重复提示。"""
    count = app_state.scanner.dismiss_addonlist_changes()
    return {"status": "ok", "count": count}


# ── addonlist.txt 写盘兜底：历史快照与一键回滚 ─────────────────────────
# 软件每次覆盖 addonlist.txt 前都会自动留一份快照（后台在 ModScanner 里做）。
# 这里给界面两个入口：列出快照、把某个快照写回文件。写回前会再留一份当前快照，
# 所以「回滚」本身也能再回滚，不会丢东西。


@router.get("/api/mods/addonlist-backups")
def list_addonlist_backups():
    """列出 addonlist.txt 的历史快照（最新的在前）。"""
    return {"backups": app_state.scanner.list_addonlist_backups()}


@router.post("/api/mods/addonlist-backups/{backup_id}/restore")
def restore_addonlist_backup(backup_id: str):
    """一键回滚：把指定的 addonlist.txt 历史快照写回文件。"""
    if not app_state.scanner.get_addons_path():
        raise HTTPException(status_code=400, detail="请先配置 Addons 目录")
    try:
        return app_state.scanner.restore_addonlist_backup(backup_id)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ── addonlist.txt 备份：设置（定时开关 / 间隔 / 保留数量）+ 立即备份 + 导出/导入 ──


@router.get("/api/mods/addonlist-backup-settings")
def get_addonlist_backup_settings():
    """读取自动备份设置（开关 / 间隔分钟 / 保留数量 / 文件夹 / 当前份数）。"""
    return app_state.scanner.get_addonlist_backup_config()


@router.post("/api/mods/addonlist-backup-settings")
def set_addonlist_backup_settings(payload: dict):
    """保存自动备份设置（范围由后端夹紧）。"""
    payload = payload or {}
    try:
        return app_state.scanner.set_addonlist_backup_config(
            enabled=(payload.get('enabled') if 'enabled' in payload else None),
            interval_min=(payload.get('interval_min') if 'interval_min' in payload else None),
            limit=(payload.get('limit') if 'limit' in payload else None),
        )
    except (TypeError, ValueError) as e:
        raise HTTPException(status_code=400, detail=f'备份设置不合法：{e}')


@router.post("/api/mods/addonlist-backup-now")
def addonlist_backup_now():
    """立刻手动备份一份当前 addonlist.txt。"""
    if not app_state.scanner.get_addons_path():
        raise HTTPException(status_code=400, detail="请先配置 Addons 目录")
    try:
        return app_state.scanner.backup_addonlist_now()
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/api/mods/addonlist-export")
def export_addonlist():
    """导出当前 addonlist.txt（原始字节，base64），由主进程弹「另存为」写入磁盘。"""
    if not app_state.scanner.get_addons_path():
        raise HTTPException(status_code=400, detail="请先配置 Addons 目录")
    try:
        out = app_state.scanner.export_addonlist()
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {
        'content_b64': base64.b64encode(out['data']).decode('ascii'),
        'default_name': out['default_name'],
        'bytes': out['bytes'],
        'entries': out['entries'],
    }


@router.post("/api/mods/addonlist-import")
def import_addonlist(payload: dict):
    """导入一份备份文件写回 addonlist.txt（写前自动备份当前内容，可撤销）。"""
    if not app_state.scanner.get_addons_path():
        raise HTTPException(status_code=400, detail="请先配置 Addons 目录")
    raw = (payload or {}).get('content_b64')
    if not isinstance(raw, str) or not raw:
        raise HTTPException(status_code=400, detail="缺少备份内容")
    try:
        data = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=400, detail="备份内容不是合法的文件数据")
    try:
        return app_state.scanner.import_addonlist_bytes(data)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ── addonlist.txt 卫生：孤儿条目（指向已不存在的 .vpk）检测与一键清理 ──


@router.get("/api/mods/addonlist-orphans")
def addonlist_orphans():
    """检测 addonlist.txt 里的孤儿条目（只读）。"""
    return app_state.scanner.get_addonlist_orphans()


@router.post("/api/mods/addonlist-clean-orphans")
def addonlist_clean_orphans():
    """把 addonlist.txt 里的孤儿条目删掉（写前自动历史快照，可回滚）。"""
    if not app_state.scanner.get_addons_path():
        raise HTTPException(status_code=400, detail="请先配置 Addons 目录")
    try:
        return app_state.scanner.clean_addonlist_orphans()
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/api/mods/addonlist-order")
def addonlist_order():
    """读取 addonlist.txt 的条目行顺序（= 加载顺序，后加载覆盖先加载）。只读。"""
    if not app_state.scanner.get_addons_path():
        raise HTTPException(status_code=400, detail="请先配置 Addons 目录")
    try:
        return app_state.scanner.get_addonlist_order()
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/api/mods/addonlist-order")
def addonlist_reorder(data: dict):
    """按给定顺序重排 addonlist.txt 条目（加载顺序）。写前自动历史快照。"""
    if not app_state.scanner.get_addons_path():
        raise HTTPException(status_code=400, detail="请先配置 Addons 目录")
    ordered = data.get("order")
    if not isinstance(ordered, list):
        raise HTTPException(status_code=400, detail="order 必须是字符串数组")
    try:
        return app_state.scanner.reorder_addonlist([str(k) for k in ordered])
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/api/mods/{mod_name}/toggle")
def toggle_mod(mod_name: str, path: Optional[str] = None):
    """切换 Mod 启用/禁用状态。

    `path` 可选：addons 根目录与 workshop 下可能各有一份同名 vpk（同一个 Mod
    既订阅了工坊、又被手动拖进来）。只按文件名查找永远命中根目录那一份，
    传了路径才能精确作用到用户点的那一条。
    """
    from urllib.parse import unquote
    mod_name = unquote(mod_name)

    result = app_state.scanner.toggle_mod(mod_name, path_hint=unquote(path) if path else None)
    if result is None:
        raise HTTPException(
            status_code=404,
            detail=f"在 addons 目录里找不到「{mod_name}」对应的 vpk 文件（可能已被移动、改名或删除）",
        )
    # 游戏正在运行时改的启停只是「写进文件」，游戏内存里仍是旧状态，
    # 退出时会把旧状态写回、覆盖掉这次改动；标记一下，等游戏退出后自动重新应用。
    mark_pending_reapply_if_game_running()
    payload = vars(result)
    # addonlist.txt 没写成（只读 / 被占用）：卡片的勾选已经在软件里生效，
    # 但游戏读到的还是旧文件 —— 必须如实告诉界面，别让它显示成完全成功。
    write_error = app_state.scanner.last_addonlist_error()
    if write_error:
        payload['addonlist_write_error'] = write_error
    return payload


@router.post("/api/mods/addoninfo")
def add_addoninfo(data: dict):
    """给本地 Mod 的 VPK 补一份 addoninfo.txt（用户点卡片上的提示时调用）。

    没有这个文件的包不会被游戏列为「附加内容」，addonlist.txt 里写 "0" 也会被
    游戏改回 "1" —— 也就是软件里关掉、游戏里照样加载。补上之后才真正可控。
    注意：这会重写 vpk 文件（内部先写临时包、逐条目校验、最后原子替换）。
    """
    from urllib.parse import unquote
    name = unquote(str(data.get("name") or ""))
    path = data.get("path")
    if not name:
        raise HTTPException(status_code=400, detail="缺少 Mod 名称")
    try:
        return app_state.scanner.add_addoninfo(name, path_hint=unquote(path) if path else None)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except RuntimeError as e:
        # 重建失败/拒绝改写（非 ASCII 路径、包已被占用等）：原文件没动过，如实告知
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/api/mods/{mod_name}")
def delete_mod(mod_name: str, path: Optional[str] = None):
    """删除 Mod 文件（`path` 用于在同名副本之间精确指定删哪一个）"""
    from urllib.parse import unquote
    mod_name = unquote(mod_name)

    success = app_state.scanner.delete_mod(mod_name, path_hint=unquote(path) if path else None)
    if not success:
        raise HTTPException(status_code=404, detail=f"Mod '{mod_name}' not found or could not be deleted")
    return {"status": "deleted", "mod_name": mod_name}


@router.post("/api/mods/{mod_name}/category")
def set_mod_category(mod_name: str, data: dict):
    """手动设置 Mod 的分类"""
    from urllib.parse import unquote
    mod_name = unquote(mod_name)
    
    category = data.get("category")  # can be None to clear override
    
    # Validate category if provided
    valid_categories = ['地图', '武器/道具', '角色模型', '材质/皮肤', '音效', '脚本/插件', 'UI/界面', '字体']
    if category and category not in valid_categories:
        raise HTTPException(status_code=400, detail=f"无效的分类: {category}，有效分类: {', '.join(valid_categories)}")
    
    result = app_state.scanner.set_mod_category(mod_name, category)
    if result is None:
        raise HTTPException(status_code=404, detail=f"Mod '{mod_name}' not found")
    return {
        "status": "ok",
        "category": result.category,
        "mod": vars(result)
    }


# ===== 一键混搭 =====


@router.get("/api/mods/coverage-roster")
def get_coverage_roster():
    """「替换清单」的完整名册：生还者 8 / 特感 8 / 物品 4 / 武器 35。

    界面要画出「当前搭配覆盖了谁、还差谁」，就必须知道**全集** ——
    只靠 Mod 自己的 coverage 只能知道它替换了哪几个，缺的那几个名字
    只有这里能给出（清单定义在 tagger.COVERAGE_ROSTER，单一来源）。
    """
    from services import tagger

    return {
        "families": [
            {
                "key": fam,
                "total": len(tagger.COVERAGE_ROSTER[fam]),
                "names": list(tagger.COVERAGE_ROSTER[fam]),
            }
            for fam in tagger.COVERAGE_FAMILIES
        ]
    }


@router.post("/api/mods/mix/apply")
def apply_mod_mix(data: dict):
    """一键混搭：同一批里「这套启用、这些同类关掉」。

    和整合包批量启停同源（scanner.set_mods_states），区别只在于一批里
    允许两个方向 —— 混搭必然要同时干这两件事：选中的那套开，被顶下去的
    同类关。分两次调用也能实现，但会写两遍 addonlist.txt，中途失败就留下
    一个「一半开一半没关」的组合，那正是混搭最不该出现的状态。
    """
    if not app_state.scanner.get_addons_path():
        raise HTTPException(status_code=400, detail="请先配置 Addons 目录")

    states: dict[str, bool] = {}
    for name in (data.get("enable") or []):
        if isinstance(name, str) and name.strip():
            states[name.strip()] = True
    for name in (data.get("disable") or []):
        if isinstance(name, str) and name.strip():
            # 同一批里既启用又禁用时以「启用」为准（前端已经算过互斥，这里只是兜底）
            states.setdefault(name.strip(), False)

    if not states:
        raise HTTPException(status_code=400, detail="这套混搭里没有可应用的 Mod")

    result = app_state.scanner.set_mods_states(states)
    # 同整合包：游戏运行中的改动会被退出时写回的内存状态覆盖，标记一下
    mark_pending_reapply_if_game_running()
    return {
        "status": "ok",
        "changed": result.get("changed", 0),
        "missing": result.get("missing", []),
        "updated": result.get("updated", {}),
        # addonlist.txt 没写成：软件里已经是新状态，但游戏读到的还是旧文件
        "write_error": result.get("write_error"),
    }


# ===== Mod 显示名称 API =====


@router.post("/api/mods/{mod_name}/display-name")
def set_mod_display_name_api(mod_name: str, data: dict):
    """设置 Mod 显示名称"""
    from urllib.parse import unquote
    mod_name = unquote(mod_name)
    display_name = data.get("display_name")  # None to clear
    set_mod_display_name(mod_name, display_name)
    return {"status": "ok", "display_name": display_name}


@router.post("/api/mods/{mod_name}/tags")
def set_mod_tags_api(mod_name: str, data: dict):
    """设置 Mod 的分类标签（多标签）。

    body: ``{"tags": ["武器", "皮肤"]}``；传 ``{"tags": null}`` 表示恢复自动检测。
    """
    from urllib.parse import unquote
    mod_name = unquote(mod_name)

    raw = data.get("tags", None)
    if raw is None:
        tags = None
    elif isinstance(raw, list):
        tags = [str(t) for t in raw]
    else:
        raise HTTPException(status_code=400, detail="tags 必须是数组或 null")

    result = app_state.scanner.set_mod_tags(mod_name, tags)
    if result is None:
        raise HTTPException(status_code=404, detail=f"Mod '{mod_name}' not found")
    mod = vars(result)
    # 标签影响了分类筛选，让前端的分类统计也跟着刷新
    mod['_scan_invalidated'] = True
    return {"status": "ok", "tags": result.tags, "manual": result.tags_manual, "mod": mod}


@router.get("/api/mods/{mod_name}/dependencies")
def get_mod_dependencies_api(mod_name: str):
    """读某个 Mod 的自定义依赖（用户手动声明的，仅作提示，不强校验）。"""
    from urllib.parse import unquote
    mod_name = unquote(mod_name)
    return {"dependencies": get_mod_dependencies(mod_name)}


@router.get("/api/mods/{mod_name}/dependents")
def get_mod_dependents_api(mod_name: str, aliases: Optional[str] = None, workshop_id: Optional[str] = None):
    """反向依赖：哪些 Mod 在自定义依赖里声明了当前这个 Mod。

    `aliases` 查询参数传等价写法（display_name / vpk_title），逗号分隔。
    `workshop_id` 可选：给了就同时查工坊 children 反向依赖（谁依赖了这个工坊 ID），
    与自定义依赖结果合并。
    """
    from urllib.parse import unquote
    mod_name = unquote(mod_name)
    alias_list = []
    if aliases:
        alias_list = [unquote(a).strip() for a in aliases.split(',') if a.strip()]
    # 「手动加的被依赖」在 data_store 里存的是 _mod_title()，其优先用用户改名；
    # 前端拼的别名只有 name / display_name / vpk_title，缺用户改名会导致刚加的记录查不到。
    # 这里在服务端补上用户改名，保证「加了就能看到、能删」。
    override = get_mod_display_name(mod_name)
    if override and override.strip() and override not in alias_list:
        alias_list.append(override)
    custom = get_mod_dependents(mod_name, alias_list)

    workshop: list[dict] = []
    wid = (workshop_id or '').strip()
    if wid:
        try:
            from services import workshop_browse as wb
            mods = app_state.scanner.scan_mods()
            # 传全部工坊 ID（含目标自身）：workshop_dependents 内部按「children 含目标」过滤，
            # 目标自身的条目不会被选中；这样缓存 key 与目标无关，任意 Mod 打开抽屉都复用
            # 同一份「已装工坊 children 明细」，而不是每次换目标就全量重查一遍。
            candidates = [m.workshop_id for m in mods if m.workshop_id]
            workshop = wb.workshop_dependents(wid, candidates)
        except Exception as e:
            # 工坊反查失败不影响自定义依赖结果，静默降级
            print(f"[Dependents] workshop dependents lookup failed: {e}")

    # 合并：自定义依赖返回的是 Mod 名（字符串），工坊返回 {id,title}。
    # 前端需要把工坊 id 映射回本地 Mod 名来显示，这里统一成「字符串列表 + 附带映射」。
    workshop_ids = [w['id'] for w in workshop]
    return {
        "dependents": custom,
        "workshop_dependents": workshop,
        "workshop_ids": workshop_ids,
    }


@router.post("/api/mods/{mod_name}/dependents")
def add_mod_dependent_api(mod_name: str, data: dict):
    """手动加一条「自定义被依赖」：让 owner 这个 Mod 依赖当前 Mod。

    body: ``{"owner": "<依赖方的 Mod 名>"}``。会在 owner 的自定义依赖里补上当前 Mod。
    """
    from urllib.parse import unquote
    mod_name = unquote(mod_name)
    owner = unquote(str((data or {}).get("owner") or "").strip())
    if not owner:
        raise HTTPException(status_code=400, detail="缺少 owner（依赖方的 Mod 名）")
    if owner == mod_name:
        raise HTTPException(status_code=400, detail="一个 Mod 不能依赖它自己")
    if _find_scanned_mod(owner) is None:
        raise HTTPException(status_code=404, detail=f"找不到 Mod：{owner}")

    aliases = _mod_aliases(mod_name)
    deps = get_mod_dependencies(owner)
    # 已经依赖了（任意别名写法）就不重复加
    if any(str(d).strip() in aliases for d in deps):
        return {"ok": True, "owner": owner, "dependencies": deps, "unchanged": True}
    saved = set_mod_dependencies(owner, deps + [_mod_title(mod_name)])
    return {"ok": True, "owner": owner, "dependencies": saved}


@router.delete("/api/mods/{mod_name}/dependents")
def remove_mod_dependent_api(mod_name: str, owner: str):
    """删除一条「自定义被依赖」：把 owner 对当前 Mod 的依赖去掉。

    query: ``owner=<依赖方 Mod 名>``。只移除能匹配到当前 Mod（任意别名）的那条。
    """
    from urllib.parse import unquote
    mod_name = unquote(mod_name)
    owner = unquote(owner or "").strip()
    if not owner:
        raise HTTPException(status_code=400, detail="缺少 owner")
    aliases = _mod_aliases(mod_name)
    deps = get_mod_dependencies(owner)
    kept = [d for d in deps if str(d).strip() not in aliases]
    saved = set_mod_dependencies(owner, kept)
    return {"ok": True, "owner": owner, "dependencies": saved}


@router.post("/api/mods/{mod_name}/dependencies")
def set_mod_dependencies_api(mod_name: str, data: dict):
    """设置某个 Mod 的自定义依赖（整体替换）。

    body: ``{"dependencies": ["依赖A.vpk", "依赖B"]}``；空数组清空。
    """
    from urllib.parse import unquote
    mod_name = unquote(mod_name)
    raw = data.get("dependencies", None)
    if not isinstance(raw, list):
        raise HTTPException(status_code=400, detail="dependencies 必须是数组")
    result = set_mod_dependencies(mod_name, [str(x) for x in raw])
    return {"status": "ok", "dependencies": result}


# ===== 自定义标签 API =====
# 用户自己起的标签（「最爱」「待测试」「某某作者合集」…），和内置分类共用同一套
# 「给 Mod 打标签」的接口（POST /api/mods/{name}/tags），只是标签名先要在池子里注册。


def _validate_custom_tag_name(raw) -> str:
    """校验用户输入的标签名，返回去掉首尾空白后的结果。"""
    name = str(raw if raw is not None else "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="标签名不能为空")
    # 标签会画在卡片上的小圆角块里，太长会把整行标签挤没；16 字够写清楚一个归类了
    if len(name) > 16:
        raise HTTPException(status_code=400, detail="标签名最多 16 个字符")
    if any(ch in name for ch in "\r\n\t"):
        raise HTTPException(status_code=400, detail="标签名不能包含换行或制表符")
    # 「ID: xxx」是创意工坊编号的专用前缀，客户端靠它识别来源
    if name.startswith("ID: "):
        raise HTTPException(status_code=400, detail="「ID: 」是创意工坊编号专用前缀，请换个名字")
    if name in ("外部 Mod", "创意工坊 Mod"):
        raise HTTPException(status_code=400, detail=f"「{name}」是来源标签，请换个名字")
    if is_builtin_tag(name):
        raise HTTPException(status_code=409, detail=f"「{name}」是内置标签，换一个名字吧")
    return name


@router.get("/api/custom-tags")
def list_custom_tags_api():
    """自定义标签池（按用户创建顺序）。"""
    return {"tags": get_custom_tags()}


@router.post("/api/custom-tags")
def create_custom_tag_api(data: dict):
    """新建一个自定义标签。已存在时幂等返回（不报错，方便前端「输入完直接打勾」）。"""
    name = _validate_custom_tag_name(data.get("name"))
    return {"status": "ok", "name": name, "tags": add_custom_tag(name)}


@router.delete("/api/custom-tags/{name}")
def delete_custom_tag_api(name: str):
    """删除标签定义，并把它从所有 Mod 身上摘掉。

    只删得掉**自定义**标签：内置的大类/细分/收藏标签不在池子里，
    也不该被一个删除请求顺手抹掉（data_store 那边同样做了兜底）。
    """
    from urllib.parse import unquote
    name = unquote(name).strip()
    if not name:
        raise HTTPException(status_code=400, detail="标签名不能为空")
    if is_builtin_tag(name) or name in ("外部 Mod", "创意工坊 Mod"):
        raise HTTPException(status_code=400, detail=f"「{name}」是内置标签，不能删除")
    tags, touched = remove_custom_tag(name)
    if touched:
        # 有 Mod 的标签变了 → 作废扫描缓存，否则刷新后卡片上还挂着这个标签
        invalidate_scan_cache()
    return {"status": "ok", "tags": tags, "updated_mods": touched}


@router.get("/api/mods/apply-state")
def get_apply_state():
    """「应用」按钮的状态：是否有改动还没写回 addonlist.txt + 游戏是否在运行。"""
    return {
        "dirty": get_prefs_dirty(),
        "game_running": game_is_running_cached(),
    }


@router.get("/api/mods/{mod_name}/display-name")
def get_mod_display_name_api(mod_name: str):
    """获取 Mod 显示名称"""
    from urllib.parse import unquote
    mod_name = unquote(mod_name)
    display_name = get_mod_display_name(mod_name)
    return {"display_name": display_name}


# ===== 增量扫描 API =====


@router.get("/api/mods/delta")
def list_mods_delta(since: Optional[str] = None):
    """增量获取 Mod 列表 — 只返回变化的 Mod
    
    支持参数：
    - since: ISO 时间戳，只返回该时间后变化的 Mod
    """
    mods = app_state.scanner.scan_mods()
    
    if since:
        try:
            from datetime import datetime
            since_dt = datetime.fromisoformat(since)
            
            # Filter: only mods that have changed since the timestamp
            changed = []
            for m in mods:
                if m.last_modified:
                    try:
                        mod_dt = datetime.fromisoformat(m.last_modified)
                        if mod_dt > since_dt:
                            changed.append(m)
                    except Exception:
                        changed.append(m)
            
            return {
                "delta": True,
                "since": since,
                "count": len(changed),
                "mods": [vars(m) for m in changed],
                "total_count": len(mods),
            }
        except ValueError:
            # Invalid since format, return all
            pass
    
    return {
        "delta": False,
        "count": len(mods),
        "mods": [vars(m) for m in mods]
    }


_SCAN_STATUS_FAST_TTL = 60.0
_scan_status_sig = {'sig': None, 'at': 0.0}
_scan_status_lock = threading.Lock()


def _addons_signature(addons_dir: Path):
    """addons 目录的轻量指纹：(目录 mtime, 顶层 vpk 数, 顶层最大 mtime, 顶层总字节,
    workshop mtime, workshop vpk 数, workshop 最大 mtime, workshop 总字节)。

    用途是**快速负判定**：前端每 5 秒轮询一次 scan-status，而完整比对要 glob 三次
    再给每个 VPK 单独 stat。1000 个包的机器上那是持续的抖动。

    为什么不能只看目录 mtime：目录 mtime 只在「增删条目」时变，**原地改写文件内容
    不会**（下载器覆盖、手动替换同名文件都可能发生在同一秒内）。所以指纹里必须带
    上文件本身的 mtime 与大小，否则会出现「文件确实变了但 scan-status 说没变」。
    Windows 上 os.scandir 返回的 entry 自带 stat 信息，取它不会多一次系统调用。
    """
    def _walk(dir_path: Path, collect_top_vpk: bool):
        """返回 (vpk 数, 最大 mtime, 总字节, [子目录路径])。"""
        count = 0
        newest = 0.0
        total = 0
        subdirs: list[Path] = []
        try:
            with os.scandir(dir_path) as it:
                for entry in it:
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    total += st.st_size
                    newest = max(newest, st.st_mtime)
                    if entry.name.lower().endswith('.vpk'):
                        if collect_top_vpk or entry.is_file(follow_symlinks=False):
                            count += 1
                    elif collect_top_vpk and entry.is_dir(follow_symlinks=False):
                        subdirs.append(Path(entry.path))
        except OSError:
            return None
        return count, newest, total, subdirs

    try:
        dir_stat = addons_dir.stat()
    except OSError:
        return None

    root = _walk(addons_dir, collect_top_vpk=True)
    if root is None:
        return None
    root_count, root_newest, root_total, subdirs = root

    ws_mtime = None
    ws_count = 0
    ws_newest = 0.0
    ws_total = 0
    for sub in subdirs:
        if sub.name.lower() != 'workshop':
            continue
        try:
            ws_mtime = sub.stat().st_mtime
        except OSError:
            continue
        # workshop 下两种落法：workshop/*.vpk 与 workshop/<id>/*.vpk
        ws_root = _walk(sub, collect_top_vpk=True)
        if ws_root:
            ws_count += ws_root[0]
            ws_newest = max(ws_newest, ws_root[1])
            ws_total += ws_root[2]
            for inner in ws_root[3]:
                got = _walk(inner, collect_top_vpk=False)
                if got:
                    ws_count += got[0]
                    ws_newest = max(ws_newest, got[1])
                    ws_total += got[2]

    return (
        dir_stat.st_mtime, root_count, root_newest, root_total,
        ws_mtime, ws_count, ws_newest, ws_total,
    )


def _remember_scan_signature(sig):
    with _scan_status_lock:
        _scan_status_sig['sig'] = sig
        _scan_status_sig['at'] = time.time()


@router.get("/api/mods/scan-status")
def scan_status():
    """获取扫描状态 — 检查 Mod 文件是否有变更，不用返回全部 Mod。

    这是「软件之外发生的改动」的探测器：前端每隔几秒轮询一次，命中 changed 就
    静默刷新列表，于是「在 Steam 里取消订阅（vpk 被删）」「新订阅的 Mod 下载完成」
    「手动往 addons 里丢 / 删文件」都会自动反映到界面上 —— 不再需要用户手动刷新，
    也不会出现「已经取消订阅，卡片还留在界面上」。

    对比的基线是 data.json 里的 scan_manifest（由 mod_scanner 每次扫描后写入，
    键是相对 addons 目录的 posix 路径，值是 mtime）。
    """
    addons_path = app_state.scanner.get_addons_path()
    if not addons_path:
        return {"changed": False, "reason": "not_configured"}

    addons_dir = Path(addons_path)
    if not addons_dir.is_dir():
        # 路径还在配置里，但目录没了（盘没挂上 / 被删 / 改名）。
        # 以前会一路走到"文件全被删光"的比对结果，把界面刷成空列表。
        return {"changed": False, "reason": "addons_missing"}

    from services.data_store import get_scan_manifest
    manifest = get_scan_manifest()
    # 只有"从没扫过"才需要报 changed 逼前端扫一次。
    # 扫过、但目录确实是空的（last_scan 有值且 files 为空）是正常状态，
    # 不能每次都回 changed —— 那会让前端的静默刷新永久空转。
    if not manifest.files and not manifest.last_scan:
        return {"changed": True, "reason": "no_previous_scan"}

    signature = _addons_signature(addons_dir)
    with _scan_status_lock:
        cached_sig = _scan_status_sig['sig']
        cached_at = _scan_status_sig['at']
    if (signature is not None and signature == cached_sig
            and (time.time() - cached_at) < _SCAN_STATUS_FAST_TTL):
        return {"changed": False, "reason": "no_changes"}

    current_files = {}
    
    # Collect all VPK files with their mtimes（键的写法必须与 scan_manifest 完全一致：
    # 根目录用 `name.vpk`，workshop 用 `workshop/...` 的 posix 写法）
    for vpk in addons_dir.glob('*.vpk'):
        try:
            s = vpk.stat()
            current_files[vpk.relative_to(addons_dir).as_posix()] = s.st_mtime
        except Exception:
            pass
    
    workshop_dir = addons_dir / 'workshop'
    if workshop_dir.exists():
        for vpk in workshop_dir.glob('*.vpk'):
            try:
                s = vpk.stat()
                current_files[f"workshop/{vpk.name}"] = s.st_mtime
            except Exception:
                pass
        for item in workshop_dir.iterdir():
            if item.is_dir():
                for vpk in item.glob('*.vpk'):
                    try:
                        s = vpk.stat()
                        current_files[f"workshop/{item.name}/{vpk.name}"] = s.st_mtime
                    except Exception:
                        pass
    
    # Compare with manifest
    old_files = manifest.files
    if current_files == old_files:
        _remember_scan_signature(signature)
        return {"changed": False, "reason": "no_changes"}

    # Compute differences
    added = [k for k in current_files if k not in old_files]
    removed = [k for k in old_files if k not in current_files]
    modified = [k for k in current_files if k in old_files and current_files[k] != old_files[k]]

    _remember_scan_signature(signature)
    return {
        "changed": True,
        "reason": "files_changed",
        "added": added,
        "removed": removed,
        "modified": modified,
    }


@router.post("/api/mods/addonlist/fill")
def fill_addonlist_endpoint():
    """一键补全 addonlist.txt：把本地所有 mod 补进去（只补缺失条目）。

    场景：刚拖进 addons 或刚订阅的包，addonlist.txt 里还没有它 ——
    游戏的「附加内容」列表里看不到，某些机器上还会被当成没装。
    已有的条目一律不动（启停状态、编码写法都保持原样）。
    """
    result = app_state.scanner.fill_addonlist()
    if result.get('ok'):
        # 补进去的都是启用状态 → 让下一次扫描重新读一遍
        invalidate_scan_cache()
    return result
