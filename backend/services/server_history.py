"""软件自己的服务器历史状态（**只读 Steam，不写 Steam 文件**）。

「主页 → 服务器 → 导入历史」读的是 Steam 的 `serverbrowser_hist.vdf`（只读）。
「清空历史」不直接改 Steam 文件，而是在这里记录一个「清空时间点」：
`server_query.read_history()` 会把 `last_played <= 清空时间点` 的条目过滤掉 ——
旧的被「清掉」，之后 Steam 里新玩过的（last_played 更晚）照常出现。

数据文件：`~/.l4d2-manager/server_history.json`（原子写 + 上一版 .bak）。
与 `data.json` 分开放：这是独立语义，且不占用 data.json 的迁移/结构版本。
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

_DIR = Path.home() / ".l4d2-manager"
_FILE = _DIR / "server_history.json"

_lock = threading.Lock()


def _load() -> dict:
    """读当前状态；文件不存在或损坏都按空状态处理（不抛异常）。"""
    if not _FILE.exists():
        return {}
    try:
        data = json.loads(_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _atomic_write(data: dict) -> None:
    """原子写：临时文件 fsync → 备份上一版 → replace。"""
    _DIR.mkdir(parents=True, exist_ok=True)
    tmp = _FILE.with_suffix(".tmp")
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())

    try:
        if _FILE.exists():
            _FILE.with_name(_FILE.name + ".bak").write_bytes(_FILE.read_bytes())
    except OSError:
        pass  # 备份失败不阻断主流程
    tmp.replace(_FILE)


def get_cleared_at() -> int:
    """返回「清空历史」的时间戳（秒）。从没清过返回 0。"""
    with _lock:
        data = _load()
        v = data.get("cleared_at")
        if isinstance(v, (int, float)):
            return int(v)
        return 0


def mark_cleared(timestamp: int) -> None:
    """记录清空时间点（秒时间戳）。"""
    with _lock:
        data = _load()
        data["cleared_at"] = int(timestamp)
        _atomic_write(data)
