"""体检域路由：只读聚合报告（首页 · Mod 体检控制台的数据源）。"""

from fastapi import APIRouter

import app_state
from services.diagnostics import build_report

router = APIRouter()


@router.get("/api/diagnose/report")
def diagnose_report():
    """一键体检报告：聚合冲突 / 闪退风险 / 重复安装 / 缺 addoninfo / 坏包 /
    addonlist 漂移与孤儿 / 官方基准降级。只读扫描缓存，不触发重扫、不改数据。"""
    return build_report(app_state.scanner)
