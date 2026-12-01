"""整合包域路由：增删改查、导入导出、整包启停。"""

import json
import tempfile
import urllib.parse
import zipfile
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response, StreamingResponse

import app_state
from services.data_store import (
    add_pack,
    delete_pack,
    get_packs,
    update_pack,
)
from services.game_process import mark_pending_reapply_if_game_running

router = APIRouter()


def _pack_payload(p) -> dict:
    """整合包的统一返回结构（GET 列表 / 创建 / 更新共用）。"""
    return {
        "id": p.id,
        "name": p.name,
        "mod_ids": p.mod_ids,
        "disabled_members": p.disabled_members,
        "description": p.description,
        "cover_mod": p.cover_mod,
        "created_at": p.created_at,
        "updated_at": p.updated_at,
    }


def _member_norm(name: str) -> str:
    """成员名归一化：与 data_store / mod_scanner 的 _normalize_mod_key 一致。

    只用于「disabled_members 是否命中成员」的比对，兼容历史写法
    （`mod-xxx.vpk` / 缺扩展名 / 大小写 / 带目录）。
    """
    n = str(name or '').strip().replace('\\', '/')
    n = n.rsplit('/', 1)[-1]
    if n.lower().startswith('mod-'):
        n = n[4:]
    if n.lower().endswith('.vpk'):
        n = n[:-4]
    return n.lower()

@router.post("/api/packs/export")
def export_pack(data: dict):
    """导出整合包为 ZIP 文件"""
    
    pack_name = data.get("packName", "整合包")
    mod_names_input = data.get("modNames", [])
    
    if not mod_names_input:
        raise HTTPException(status_code=400, detail="整合包中没有 Mod")
    
    addons_path = app_state.scanner.get_addons_path()
    if not addons_path:
        raise HTTPException(status_code=400, detail="请先配置 Addons 目录")
    
    addons_dir = Path(addons_path)
    files_to_add = []  # list of (original_path, archive_name)
    files_missing = []
    
    print(f"[Export] Starting export for pack '{pack_name}' with {len(mod_names_input)} mods")
    
    # Get all scanned mods to map display_name -> actual file
    all_mods = app_state.scanner.scan_mods()
    
    for mod_name in mod_names_input:
        found_path = None
        
        # Method 1: 直接按名字拼接（精确路径，不受通配符影响）
        for ext in ['.vpk', '.vpz', '']:
            p = addons_dir / f"{mod_name}{ext}"
            if p.exists() and p.is_file():
                found_path = p
                break
        
        # Method 2: 交给扫描器按名字精确查找（addons 根目录 / workshop / workshop/<id>/）。
        # 不能用 glob：mod 名里的 `[ ]`（例如 `[武器]SCAR.vpk`、`[ 4k  Full HD ]`）
        # 会被 glob 当成字符类，匹配不到真实文件 —— 导出时就会报「找不到文件」。
        if not found_path:
            hit = app_state.scanner.find_mod_file(mod_name)
            if hit:
                found_path = hit[0]
        
        # （原先这里还有一段针对 workshop 目录的 glob 查找，
        #   现已由 Method 2 的精确查找覆盖，故移除）
        
        # Method 4: Use mod info from scanner
        if not found_path:
            mod_info = next((m for m in all_mods if m.name == mod_name), None)
            if mod_info and mod_info.path:
                p = Path(mod_info.path)
                if p.exists() and p.is_file():
                    found_path = p
        
        if found_path:
            files_to_add.append(found_path)
            print(f"[Export] Added: {found_path.name}")
        else:
            files_missing.append(mod_name)
            print(f"[Export] Missing: {mod_name}")
    
    if not files_to_add:
        raise HTTPException(status_code=400, detail=f"未找到任何可导出的 Mod 文件")
    
    # Also add companion thumbnail files (.jpg next to .vpk)
    companion_thumbs = []
    for vpk_path in files_to_add:
        thumb_jpg = vpk_path.with_suffix('.jpg')
        thumb_png = vpk_path.with_suffix('.png')
        if thumb_jpg.exists():
            companion_thumbs.append(thumb_jpg)
        elif thumb_png.exists():
            companion_thumbs.append(thumb_png)
    
    print(f"[Export] Found {len(companion_thumbs)} companion thumbnail files")

    # ── 归档条目名：直接用原始文件名 ──────────────────────────────────────
    # 以前一律改写成 `mod_1.vpk` / `mod_2.vpk`，靠 `_name_map.json` 才能还原 ——
    # 用户解压后看到一堆 mod_N.vpk，分不清谁是谁，也认不出自己原本的 Mod。
    # 现在 ZIP 内条目就是原名；只有**重名冲突**（不同目录下的同名文件）时才加
    # ` (2)` 之类后缀，并把「归档名 → 原名」写进 _name_map.json 供导入端还原。
    used_archive = set()
    name_map = {}   # archive_name -> original_filename（仅记录被改名的条目）

    def _unique_archive_name(filename: str) -> str:
        base = Path(filename).name
        if base.lower() not in used_archive:
            used_archive.add(base.lower())
            return base
        stem, suffix = Path(base).stem, Path(base).suffix
        n = 2
        while True:
            candidate = f"{stem} ({n}){suffix}"
            if candidate.lower() not in used_archive:
                used_archive.add(candidate.lower())
                name_map[candidate] = base
                return candidate
            n += 1

    archive_names: list[str] = []
    for file_path in files_to_add:
        archive_names.append(_unique_archive_name(file_path.name))
    thumb_archive: list[tuple[Path, str]] = []
    for thumb_path in companion_thumbs:
        thumb_archive.append((thumb_path, _unique_archive_name(thumb_path.name)))

    # 同步生成器（不是 async）：压缩是 CPU 密集 + 磁盘读取，交给 FastAPI 的
    # 线程池迭代，不会堵住事件循环。
    def stream_zip():
        # SpooledTemporaryFile：小于 64MB 时只占内存，超过就自动落到临时文件。
        # 以前是 io.BytesIO + zf.writestr(name, f.read()) —— 每个 VPK 整个读进内存，
        # 一个 3GB 的整合包峰值要 6GB（原文件 + zip 各一份），Electron 直接 OOM。
        with tempfile.SpooledTemporaryFile(max_size=64 * 1024 * 1024) as spool:
            # ZIP_STORED（不压缩）：VPK 本身就是压缩过的二进制包，再 deflate 一遍
            # 几乎压不下去（实测省不到 1%），却要多花几十秒 CPU —— 导出慢的主因。
            # 打包/传输体积基本不变，导出速度接近磁盘读取上限。
            with zipfile.ZipFile(spool, 'w', zipfile.ZIP_STORED, allowZip64=True) as zf:
                # 只在有条目被改名（重名冲突）时才写映射表
                if name_map:
                    zf.writestr('_name_map.json', json.dumps(name_map, ensure_ascii=False, indent=2))

                # Write each VPK file（zf.write 由 zipfile 自己分块读源文件）
                for archive_name, file_path in zip(archive_names, files_to_add):
                    print(f"[Export] Adding {file_path.name} -> {archive_name}")
                    zf.write(file_path, arcname=archive_name)

                # Write companion thumbnails（同名封面跟着对应的 vpk 一起进包）
                for thumb_path, archive_name in thumb_archive:
                    zf.write(thumb_path, arcname=archive_name)

            spool.seek(0)
            while True:
                chunk = spool.read(1024 * 1024)
                if not chunk:
                    break
                yield chunk
    
    encoded_filename = urllib.parse.quote(f"{pack_name}.zip", safe='')
    total_bytes = sum(p.stat().st_size for p in files_to_add) + sum(
        p.stat().st_size for p in companion_thumbs
    )

    return StreamingResponse(
        stream_zip(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_filename}",
            "X-Export-Files-Added": str(len(files_to_add)),
            "X-Export-Files-Missing": json.dumps(files_missing),
            "X-Export-Thumbnails": str(len(companion_thumbs)),
            # 原始文件总字节数：主进程据此算导出进度（ZIP_STORED 下与实际传输量接近）
            "X-Export-Total-Bytes": str(total_bytes),
        }
    )


# ===== 整合包 CRUD API =====


@router.get("/api/packs")
def list_packs():
    """获取所有整合包"""
    packs = get_packs()
    return {
        "count": len(packs),
        "packs": [_pack_payload(p) for p in packs],
    }


@router.post("/api/packs")
def create_pack(data: dict):
    """创建新整合包

    `mod_ids` 可选：创建时直接带上成员，供「把已启用的 Mod 一键导入新整合包」使用。
    带成员创建只需要一次读写盘，也不会出现「包建好了但 Mod 没进去」的半成品。
    """
    name = data.get("name", "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="整合包名称不能为空")
    raw_mods = data.get("mod_ids")
    mod_ids = [str(m) for m in raw_mods] if isinstance(raw_mods, list) else None
    pack = add_pack(name, mod_ids)
    return {"status": "ok", "pack": _pack_payload(pack)}


@router.delete("/api/packs/{pack_id}")
def delete_pack_api(pack_id: str):
    """删除整合包"""
    success = delete_pack(pack_id)
    if not success:
        raise HTTPException(status_code=404, detail="整合包未找到")
    return {"status": "ok"}


@router.put("/api/packs/{pack_id}")
def update_pack_api(pack_id: str, data: dict):
    """更新整合包（改名 / 整体替换成员 / 增删成员 / 启停快照 / 描述 / 封面）。

    所有字段合并成**一次**原子写盘（见 data_store.update_pack），中途不会留下
    「名字改了、成员没改完」的半截状态。字段全部可选：
      - name?: str
      - mod_ids?: string[]     整体替换成员（规范去重、保序）
      - add_mods? / remove_mods? / add_mod? / remove_mod?   增量增删
      - disabled_members?: string[]   本包内目标禁用（自动收敛为成员子集）
      - description?: str
      - cover_mod?: string|null       传 null 清空（回到默认封面）
    """
    kwargs = {}
    if "name" in data:
        kwargs["name"] = data["name"]
    if isinstance(data.get("mod_ids"), list):
        kwargs["mod_ids"] = [str(m) for m in data["mod_ids"]]
    if isinstance(data.get("add_mods"), list):
        kwargs["add_mods"] = [str(m) for m in data["add_mods"]]
    if isinstance(data.get("remove_mods"), list):
        kwargs["remove_mods"] = [str(m) for m in data["remove_mods"]]
    if "add_mod" in data:
        kwargs["add_mod"] = data["add_mod"]
    if "remove_mod" in data:
        kwargs["remove_mod"] = data["remove_mod"]
    if isinstance(data.get("disabled_members"), list):
        kwargs["disabled_members"] = [str(m) for m in data["disabled_members"]]
    if "description" in data:
        kwargs["description"] = data["description"]
    if "cover_mod" in data:
        # 显式 null = 清空封面；这里必须把 None 传下去（不能当成「没传」）
        kwargs["cover_mod"] = data["cover_mod"]

    pack = update_pack(pack_id, **kwargs)
    if pack is None:
        raise HTTPException(status_code=404, detail="整合包未找到")
    return {"status": "ok", "pack": _pack_payload(pack)}


# ===== 整合包批量启用/禁用 API =====


@router.post("/api/packs/{pack_id}/toggle")
def toggle_pack(pack_id: str, data: dict):
    """一次性启用/禁用整个整合包里的所有 Mod。

    前端以前是逐个调用 /api/mods/{name}/toggle：后端每个 Mod 都要「读 addonlist
    → 写 addonlist → 重新解析 VPK」，几百个 Mod 的整合包会卡住很久，界面也没有反馈。
    这里合并成一次读写。
    """
    packs = get_packs()
    pack = next((p for p in packs if p.id == pack_id), None)
    if not pack:
        raise HTTPException(status_code=404, detail="整合包未找到")

    # enable 不传（或为 null）表示「切换」：由后端按成员真实状态决定目标方向，
    # 避免前端因为成员名匹配不上而算错方向 —— 表现就是「一键启用/禁用点了没反应」。
    raw_enable = data.get("enable", None)
    enable = None if raw_enable is None else bool(raw_enable)

    if not pack.mod_ids:
        return {"status": "ok", "enable": bool(enable), "changed": 0, "missing": [], "updated": {}}

    result = app_state.scanner.set_mods_enabled(list(pack.mod_ids), enable)
    # 同单个启停：游戏运行期间的改动会被游戏退出时写回的内存状态覆盖，
    # 标记一下，等游戏退出后自动以软件设置为准重新写回
    mark_pending_reapply_if_game_running()
    return {
        "status": "ok",
        "enable": result.get("enable"),
        "changed": result.get("changed", 0),
        "missing": result.get("missing", []),
        # 实际生效的「成员名 -> 启用状态」：前端用它做局部更新，
        # 从而不需要在每次启停后重新扫描一遍全部 Mod
        "updated": result.get("updated", {}),
    }


# ===== 应用整合包（场景切换）：按本包目标启停精确恢复 =====


@router.post("/api/packs/{pack_id}/apply")
def apply_pack(pack_id: str, data: dict):
    """应用此整合包：按本包记录的目标启停精确恢复每个成员的状态。

    与 `toggle`（整包全开/全关）不同，这里每个成员的目标状态可以不同：
    在 `disabled_members` 里的置 False，其余成员置 True。
    `disable_others=True` 时，还会把「当前启用但不在本包成员里」的 Mod 一并关掉 ——
    这样从「射击包」切到「近战包」时，上一个包的角色替换不会残留在外面互相覆盖。

    关键点：所有目标状态**一次性**交给 `scanner.set_mods_states()`，只读写一次
    addonlist.txt（绝不循环 toggle / 多次写文件），随后按需打「游戏退出后重新应用」标记。
    返回 `{status, enable_map, changed, missing, outside_disabled}`。
    """
    packs = get_packs()
    pack = next((p for p in packs if p.id == pack_id), None)
    if not pack:
        raise HTTPException(status_code=404, detail="整合包未找到")

    disable_others = bool((data or {}).get("disable_others", False))

    members = list(pack.mod_ids or [])
    disabled_exact = set(pack.disabled_members or [])
    disabled_norm = {_member_norm(m) for m in (pack.disabled_members or [])}

    targets: dict[str, bool] = {}
    for member in members:
        is_disabled = (member in disabled_exact) or (_member_norm(member) in disabled_norm)
        targets[member] = not is_disabled

    outside_candidates: list[str] = []
    if disable_others:
        member_set = set(members)
        member_norm = {_member_norm(m) for m in members}
        try:
            all_mods = app_state.scanner.scan_mods()
        except Exception as e:
            print(f"[Packs] apply: 扫描全部 Mod 失败（跳过包外禁用）：{e}")
            all_mods = []
        for mod in all_mods:
            name = mod.name
            if name in member_set or _member_norm(name) in member_norm:
                continue
            if getattr(mod, "enabled", False):
                targets[name] = False
                outside_candidates.append(name)

    result = app_state.scanner.set_mods_states(targets)
    # 游戏运行期间改启停会被游戏退出时写回的内存状态覆盖：标记一下，退出后以软件设置为准重写
    mark_pending_reapply_if_game_running()

    updated = result.get("updated", {}) or {}
    # 只有真正写进 addonlist 的包外项才算「已关闭」（missing 的不算）
    outside_disabled = [n for n in outside_candidates if n in updated]

    return {
        "status": "ok",
        "enable_map": updated,
        "changed": result.get("changed", 0),
        "missing": result.get("missing", []),
        "outside_disabled": outside_disabled,
    }
