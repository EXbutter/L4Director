"""体检聚合（v1.4.0）：把散在各处的诊断信号聚成一份结构化报告。

报告是「首页 · Mod 体检控制台」的唯一数据源。**只读**：所有信号都来自
`scanner.scan_mods()` 的同一份扫描缓存（与 `/api/mods` 同源），
不重算冲突/重复，也不触发重扫、不改任何磁盘数据。

报告结构（契约，键只增不改）：
    {
      generated_at, scanning, addons_configured,
      baseline: {available, reason, message},
      kpi: {...},
      summary: {critical, warning, info},   # 按「问题条目种类」计数，供首页 Hero
      issues: [ {id, category, severity, title, detail, count,
                 items_truncated, items:[...], fix:{action,label,safety,targets,endpoint}|null} ]
    }
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from services.mod_scanner import official_baseline_status

# 每类问题最多带多少条明细，避免 1000 个坏包时把报告撑爆（KPI/count 始终是全量）。
_ITEM_LIMIT = 50

_SEV_RANK = {"critical": 0, "warning": 1, "info": 2}


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _empty_kpi() -> dict:
    return {
        "mods_total": 0,
        "mods_enabled": 0,
        "hard_conflict": 0,
        "crash_risk": 0,
        "duplicates": 0,
        "missing_addoninfo": 0,
        "unreadable": 0,
        "addonlist_drift": 0,
        "addonlist_orphans": 0,
    }


def _clip(items: list) -> tuple[list, bool]:
    return items[:_ITEM_LIMIT], len(items) > _ITEM_LIMIT


def _fix(action: str, label: str, safety: str, targets: Optional[list] = None, endpoint: str = "") -> dict:
    return {
        "action": action,
        "label": label,
        "safety": safety,          # safe（零数据丢失，可「全部处理」）/ cautious / manual
        "targets": targets or [],
        "endpoint": endpoint,
    }


def build_report(scanner) -> dict:
    """构造体检报告。任何单一信号读取失败都不影响整份报告（降级为空）。"""
    addons_path = scanner.get_addons_path()
    addons_configured = bool(addons_path)
    baseline = official_baseline_status(addons_path)

    if not addons_configured:
        return {
            "generated_at": _now_iso(),
            "scanning": False,
            "addons_configured": False,
            "baseline": baseline,
            "kpi": _empty_kpi(),
            "summary": {"critical": 0, "warning": 0, "info": 1},
            "issues": [
                {
                    "id": "no_addons",
                    "category": "config",
                    "severity": "info",
                    "title": "还没有配置 Addons 目录",
                    "detail": "到「设置 → Addons 目录」选择 left4dead2/addons 后即可体检。",
                    "count": 0,
                    "items": [],
                    "items_truncated": False,
                    "fix": None,
                }
            ],
        }

    try:
        mods = scanner.scan_mods()
    except Exception as e:  # 扫描异常也不让首页崩
        print(f"[Diagnose] scan_mods failed: {e}")
        mods = []

    kpi = _empty_kpi()
    kpi["mods_total"] = len(mods)
    kpi["mods_enabled"] = sum(1 for m in mods if getattr(m, "enabled", False))

    issues: list[dict] = []

    # ── 1. 真冲突（severity=hard）与脚本冲突（severity=script）────────────────
    hard_items: list[dict] = []
    script_items: list[dict] = []
    seen_hard: set = set()
    seen_script: set = set()
    for mod in mods:
        if not getattr(mod, "enabled", False):
            continue  # 禁用的包不构成实际冲突
        for d in (getattr(mod, "conflict_details", None) or []):
            sev = d.get("severity")
            other = d.get("other") or ""
            key = tuple(sorted([mod.name, other]))
            item = {
                "mod": mod.name,
                "path": mod.path,
                "other": other,
                "severity": sev,
                "risk": d.get("risk", "low"),
                "kind": d.get("kind"),
                "kind_label": d.get("kind_label"),
                "reason": d.get("reason") or "",
                "advice": d.get("advice") or {},
            }
            if sev == "hard" and key not in seen_hard:
                seen_hard.add(key)
                hard_items.append(item)
            elif sev == "script" and key not in seen_script:
                seen_script.add(key)
                script_items.append(item)

    kpi["hard_conflict"] = len(hard_items)

    if hard_items:
        items, trunc = _clip(hard_items)
        # 建议禁用的目标：advice.target（若给出），否则取「另一侧」不明确时留空由用户决定
        targets = sorted({it["advice"].get("target") for it in hard_items if it["advice"].get("target")})
        issues.append({
            "id": "hard_conflict",
            "category": "conflict",
            "severity": "critical",
            "title": f"{len(hard_items)} 对 Mod 真互斥，同时启用会互相覆盖",
            "detail": "双方都改过同一处官方资源、内容不同，只能有一个生效。按建议禁用其中一个即可。",
            "count": len(hard_items),
            "items": items,
            "items_truncated": trunc,
            "fix": _fix("disable", "禁用建议的包", "safe", targets, "POST /api/mods/{name}/toggle") if targets else None,
        })

    if script_items:
        items, trunc = _clip(script_items)
        issues.append({
            "id": "script_conflict",
            "category": "conflict",
            "severity": "warning",
            "title": f"{len(script_items)} 对 Mod 脚本重名，功能可能被顶掉",
            "detail": "脚本常驻加载，重名时后加载的会覆盖先加载的，某方的功能可能失效。",
            "count": len(script_items),
            "items": items,
            "items_truncated": trunc,
            "fix": None,
        })

    # ── 2. 闪退风险（crash_risk=high，与路径是否冲突无关）────────────────────
    crash_items: list[dict] = []
    for mod in mods:
        if not getattr(mod, "enabled", False):
            continue
        if getattr(mod, "crash_risk", "low") != "high":
            continue
        crash_items.append({
            "mod": mod.name,
            "path": mod.path,
            "other": getattr(mod, "crash_with", "") or "",
            "risk": "high",
            "reason": getattr(mod, "crash_reason", "") or "",
            "advice": getattr(mod, "crash_advice", {}) or {},
        })
    kpi["crash_risk"] = len(crash_items)
    if crash_items:
        items, trunc = _clip(crash_items)
        targets = sorted({it["advice"].get("target") for it in crash_items if it["advice"].get("target")})
        issues.append({
            "id": "crash_risk",
            "category": "conflict",
            "severity": "critical",
            "title": f"{len(crash_items)} 个 Mod 会拼出闪退（模型部件不完整）",
            "detail": "两个包各带半个模型，路径不重叠也会在加载时崩溃。按建议禁用不完整的那个。",
            "count": len(crash_items),
            "items": items,
            "items_truncated": trunc,
            "fix": _fix("disable", "禁用建议的包", "safe", targets, "POST /api/mods/{name}/toggle") if targets else None,
        })

    # ── 3. 重复安装 ──────────────────────────────────────────────────────────
    dup_items: list[dict] = []
    seen_dup: set = set()
    for mod in mods:
        for ref in (getattr(mod, "duplicates", None) or []):
            key = tuple(sorted([mod.path, ref.get("path", "")]))
            if key in seen_dup:
                continue
            seen_dup.add(key)
            dup_items.append({
                "mod": mod.name,
                "path": mod.path,
                "other": ref.get("name", ""),
                "other_path": ref.get("path", ""),
                "kind": ref.get("kind"),
            })
    kpi["duplicates"] = len(dup_items)
    if dup_items:
        items, trunc = _clip(dup_items)
        issues.append({
            "id": "duplicates",
            "category": "duplicate",
            "severity": "warning",
            "title": f"{len(dup_items)} 组 Mod 装了两份",
            "detail": "同一个 Mod 在 addons 根目录和工坊各有一份，游戏会各加载一遍。请手动确认保留哪份后删除另一份。",
            "count": len(dup_items),
            "items": items,
            "items_truncated": trunc,
            "fix": None,  # 重复删除信息不足以安全自动化 → 手动
        })

    # ── 4. 缺 addoninfo.txt ──────────────────────────────────────────────────
    addoninfo_items = [
        {"mod": m.name, "path": m.path}
        for m in mods if getattr(m, "missing_addoninfo", False)
    ]
    kpi["missing_addoninfo"] = len(addoninfo_items)
    if addoninfo_items:
        items, trunc = _clip(addoninfo_items)
        issues.append({
            "id": "missing_addoninfo",
            "category": "metadata",
            "severity": "warning",
            "title": f"{len(addoninfo_items)} 个 Mod 缺 addoninfo.txt",
            "detail": "缺这个文件的包游戏不会列进「附加内容」，在软件里关掉也可能照样加载。可一键补写。",
            "count": len(addoninfo_items),
            "items": items,
            "items_truncated": trunc,
            "fix": _fix("addoninfo", "一键补全", "safe",
                        [it["mod"] for it in addoninfo_items], "POST /api/mods/addoninfo"),
        })

    # ── 5. 坏包（解析失败）────────────────────────────────────────────────────
    unreadable_items = [
        {"mod": m.name, "path": m.path, "reason": getattr(m, "unreadable_reason", None) or ""}
        for m in mods if getattr(m, "unreadable", False)
    ]
    kpi["unreadable"] = len(unreadable_items)
    if unreadable_items:
        items, trunc = _clip(unreadable_items)
        issues.append({
            "id": "unreadable",
            "category": "corrupt",
            "severity": "warning",
            "title": f"{len(unreadable_items)} 个 VPK 解析失败",
            "detail": "文件损坏 / 被截断 / 路径表编码异常，读不出内容。请重新下载或在资源管理器里处理。",
            "count": len(unreadable_items),
            "items": items,
            "items_truncated": trunc,
            "fix": None,  # 坏包不做一键删除（信息不足）→ 手动
        })

    # ── 6. addonlist 漂移 / 孤儿 ─────────────────────────────────────────────
    try:
        changes = scanner.get_pending_addonlist_changes() or []
    except Exception as e:
        print(f"[Diagnose] addonlist changes failed: {e}")
        changes = []
    kpi["addonlist_drift"] = len(changes)
    if changes:
        items, trunc = _clip([
            {"mod": c.get("name"), "enabled": c.get("enabled")} for c in changes
        ])
        issues.append({
            "id": "addonlist_drift",
            "category": "sync",
            "severity": "warning",
            "title": f"{len(changes)} 个 Mod 的启停在游戏里被改过",
            "detail": "游戏退出时会写回 addonlist.txt。同步游戏里的改动，或以软件设置为准。",
            "count": len(changes),
            "items": items,
            "items_truncated": trunc,
            "fix": _fix("apply_addonlist_changes", "同步游戏改动", "cautious", [],
                        "POST /api/mods/addonlist-changes/apply"),
        })

    try:
        orphan_data = scanner.get_addonlist_orphans() or {}
        orphans = orphan_data.get("orphans", []) or []
    except Exception as e:
        print(f"[Diagnose] addonlist orphans failed: {e}")
        orphans = []
    kpi["addonlist_orphans"] = len(orphans)
    if orphans:
        items, trunc = _clip([{"mod": name} for name in orphans])
        issues.append({
            "id": "addonlist_orphans",
            "category": "sync",
            "severity": "info",
            "title": f"addonlist.txt 里有 {len(orphans)} 条失效条目",
            "detail": "这些条目指向的 .vpk 已经不存在了。可一键清理（写前自动留历史快照，可回滚）。",
            "count": len(orphans),
            "items": items,
            "items_truncated": trunc,
            "fix": _fix("clean_orphans", "清理失效条目", "safe", [],
                        "POST /api/mods/addonlist-clean-orphans"),
        })

    # ── 7. 官方基准降级（体检的冲突项可能不全）────────────────────────────────
    if not baseline.get("available", False) and baseline.get("reason") != "addons_not_configured":
        issues.append({
            "id": "baseline_degraded",
            "category": "config",
            "severity": "info",
            "title": "冲突判定已降级：真冲突可能漏报",
            "detail": baseline.get("message") or "读不到游戏本体的官方资源名单，只能显示路径重叠。",
            "count": 0,
            "items": [],
            "items_truncated": False,
            "fix": None,
        })

    issues.sort(key=lambda it: (_SEV_RANK.get(it["severity"], 3), -it.get("count", 0)))

    summary = {"critical": 0, "warning": 0, "info": 0}
    for it in issues:
        sev = it.get("severity")
        if sev in summary:
            summary[sev] += 1

    return {
        "generated_at": _now_iso(),
        "scanning": False,
        "addons_configured": True,
        "baseline": baseline,
        "kpi": kpi,
        "summary": summary,
        "issues": issues,
    }
