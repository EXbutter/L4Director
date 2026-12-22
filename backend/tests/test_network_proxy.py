"""v1.4.1 修复回归：网络代理语义 / IP 缓存失效 / 缩略图缓存原子写与剪枝。

对应代码深审 §1.5：
  #1「直连」实际不直连（system_proxy_url 空值仍读系统/环境代理）
  #2 切代理未清 IP 缓存
  #3 缩略图缓存并发写非原子
  #4 缓存剪枝 stat() 竞态（已在实现里消除，这里守住「不抛异常」）
"""
import pytest

from services import workshop_downloader as wd


def _manual(monkeypatch, value):
    """把 system_proxy_url 读到的 network_proxy 固定为 value，并清空代理缓存。"""
    monkeypatch.setattr(
        wd, "get_setting",
        lambda key, default=None: value if key == "network_proxy" else default,
    )
    wd.clear_proxy_cache()


def test_empty_means_direct_even_with_env(monkeypatch):
    # 留空 = 直连：即便环境变量里有代理，也必须返回 None，不能被环境代理劫持。
    monkeypatch.setenv("HTTPS_PROXY", "http://10.0.0.1:8080")
    monkeypatch.setenv("HTTP_PROXY", "http://10.0.0.1:8080")
    _manual(monkeypatch, "")
    assert wd.system_proxy_url() is None


def test_auto_follows_env(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://10.9.9.9:7890")
    _manual(monkeypatch, "auto")
    assert wd.system_proxy_url() == "http://10.9.9.9:7890"


def test_explicit_proxy_kept(monkeypatch):
    _manual(monkeypatch, "http://127.0.0.1:7890")
    assert wd.system_proxy_url() == "http://127.0.0.1:7890"


def test_explicit_proxy_without_scheme_gets_http(monkeypatch):
    _manual(monkeypatch, "127.0.0.1:7890")
    assert wd.system_proxy_url() == "http://127.0.0.1:7890"


def test_clear_ip_cache_all_and_specific():
    wd._IP_CACHE["a.example"] = ["1.1.1.1"]
    wd._IP_CACHE["b.example"] = ["2.2.2.2"]
    wd.clear_ip_cache("a.example")
    assert "a.example" not in wd._IP_CACHE
    assert "b.example" in wd._IP_CACHE
    wd.clear_ip_cache()
    assert wd._IP_CACHE == {}


def test_set_network_proxy_clears_ip_cache(monkeypatch):
    """切代理时旧的解析 IP 必须作废（否则加速器 hosts 变了仍用旧 IP）。"""
    from routers import settings as settings_router

    wd._IP_CACHE["cdn.example"] = ["3.3.3.3"]
    # 不落真实 data.json
    monkeypatch.setattr(settings_router, "set_setting", lambda *a, **k: None)
    settings_router.set_network_proxy({"network_proxy": "http://127.0.0.1:7890"})
    assert wd._IP_CACHE == {}


def test_atomic_write_bytes(tmp_path):
    from routers import download as dl

    p = tmp_path / "x.jpg"
    dl._atomic_write_bytes(p, b"abc")
    assert p.read_bytes() == b"abc"
    # 覆盖写也应成功
    dl._atomic_write_bytes(p, b"defgh")
    assert p.read_bytes() == b"defgh"
    # 不残留临时文件
    assert [q.name for q in tmp_path.iterdir()] == ["x.jpg"]


def test_prune_thumb_cache_prunes_without_raising(tmp_path, monkeypatch):
    from routers import download as dl

    d = tmp_path / "dl"
    d.mkdir()
    for i in range(4):
        (d / f"{i}.jpg").write_bytes(b"x" * 1000)
    monkeypatch.setattr(dl, "_DL_THUMB_DIR", d)
    monkeypatch.setattr(dl, "_LAST_PRUNE", 0.0)
    dl._prune_thumb_cache(limit=2500)   # 4000B > 2500B，收到 80%(2000B)
    remaining = list(d.glob("*.jpg"))
    assert sum(p.stat().st_size for p in remaining) <= 2500
