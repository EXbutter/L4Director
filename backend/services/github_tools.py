"""GitHub Releases 通用工具：拉版本列表 + 下载前测速。

供 DXVK / SourceMod 这类「从 GitHub Release 下载安装」的工具共用，避免两处
各写一套解析逻辑。只做只读的查询与测速，不改任何文件。
"""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from typing import Optional

_CONNECT_TIMEOUT = 12.0
_READ_TIMEOUT = 30.0
_UA = "L4Director/1.0"


class GithubError(RuntimeError):
    pass


def _api_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={
        "User-Agent": _UA,
        "Accept": "application/vnd.github+json",
    })
    try:
        with urllib.request.urlopen(req, timeout=_CONNECT_TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        raise GithubError(f"访问 GitHub 失败：{e}") from e


def list_releases(repo: str, max_items: int = 20) -> list[dict]:
    """拉一个仓库的 release 列表（只取正式版，跳过 prerelease/draft）。

    返回 [{tag, version, assets:[{name, url, size}]}]，按发布时间从新到旧。
    version = tag 去掉开头的 'v'。
    """
    raw = _api_json(f"https://api.github.com/repos/{repo}/releases?per_page=50")
    out: list[dict] = []
    for r in raw:
        if r.get("draft") or r.get("prerelease"):
            continue
        tag = r.get("tag_name") or ""
        if not tag:
            continue
        assets = [
            {
                "name": a.get("name") or "",
                "url": a.get("browser_download_url") or "",
                "size": int(a.get("size") or 0),
            }
            for a in (r.get("assets") or [])
            if a.get("browser_download_url")
        ]
        if not assets:
            continue
        out.append({
            "tag": tag,
            "version": tag.lstrip("v"),
            "published_at": r.get("published_at") or "",
            "assets": assets,
        })
        if len(out) >= max_items:
            break
    return out


def pick_asset(release: dict, *, suffix: str) -> Optional[dict]:
    """从 release 的资产里挑一个匹配后缀的（如 '.tar.gz' / 'windows.zip'）。"""
    for a in release.get("assets", []):
        if (a.get("name") or "").lower().endswith(suffix):
            return a
    return None


def speed_test(url: str, fetch_bytes: int = 2 * 1024 * 1024, max_seconds: float = 8.0) -> dict:
    """对指定下载 URL 做一次快速测速：下载一小段，估算平均速度。

    返回 {ok, speed_mbps, bytes_fetched, elapsed_ms, error}。
    不落盘，只测到 fetch_bytes 或 max_seconds 就停。
    """
    if not url:
        return {"ok": False, "speed_mbps": 0.0, "bytes_fetched": 0, "elapsed_ms": 0, "error": "没有下载地址"}

    req = urllib.request.Request(url, headers={
        "User-Agent": _UA,
        # 断点续传式：只抓前一段即可测速，不必下整个文件
        "Range": f"bytes=0-{fetch_bytes - 1}",
    })
    start = time.time()
    received = 0
    try:
        with urllib.request.urlopen(req, timeout=_CONNECT_TIMEOUT) as resp:
            while received < fetch_bytes:
                if time.time() - start > max_seconds:
                    break
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                received += len(chunk)
    except Exception as e:
        return {
            "ok": False,
            "speed_mbps": 0.0,
            "bytes_fetched": received,
            "elapsed_ms": int((time.time() - start) * 1000),
            "error": str(e),
        }

    elapsed = time.time() - start
    if elapsed <= 0:
        elapsed = 0.001
    speed_mbps = (received / elapsed) / (1024 * 1024)
    return {
        "ok": received > 0,
        "speed_mbps": round(speed_mbps, 2),
        "bytes_fetched": received,
        "elapsed_ms": int(elapsed * 1000),
        "error": None if received > 0 else "没有收到数据",
    }
