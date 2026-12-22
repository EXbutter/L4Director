# v1.4.1 —— v1.4.0 稳定化补丁：修 bug、统一备份、文档说真话

本版是 v1.4.0 的纯修复补丁（无新功能）：修掉下载 / 代理链路的 4 个真 bug 与「工具页不按设置里的游戏路径安装」，补全 DXVK 备份并统一工具备份目录，对齐主页体检的口径，并把 v1.4.0 之后与代码脱节的一批文档数字全部校准。

## 修复

- **「直连」选项名不副实**：网络代理留空时仍会读环境变量 / 系统代理；现在留空真正直连，只有 `auto` 才跟随系统代理。
- **切网络代理不清 IP 缓存**：切换代理后仍用旧解析 IP → 现在同时清 IP 缓存。
- **工坊封面缓存并发写损坏**：前台抓图与后台预热可能同键同时写 → 改为临时文件 + `os.replace` 原子写。
- **封面缓存剪枝竞态**：并发删文件时可能 500 → 一次性收集 `(path, size, mtime)` 并容错。
- **工坊缩略图接口补齐安全校验**（扩展名白名单 + resolve 落根）。
- **单流下载不校验 HTTP 状态码** → 校验 200/206。
- **CORS**：`allow_credentials` 改为 False（通配来源 + credentials 是无效组合）。
- **工具页不按设置的游戏路径安装**：设置页只写 `config.json`、工具读的是 `data.json.settings.addons_path`（为空）→ 回落扫 Steam 库；现在 `get_addons_path()` 是唯一真源，保存时双写，三个工具统一解析并校验 `<game>/left4dead2/addons` 结构。
- **DXVK 备份补全**：补齐 `d3d10core.dll` 等全部 DLL，并写 `backup_manifest.json`；卸载按清单还原 / 删除。修复旧位置目录不存在导致卸载中断的 bug。
- **工具备份不再乱丢**：DXVK / 8 人插件 / L4N 的备份统一到「设置 → 工具备份目录」（默认 `~/.l4d2-manager/tool_backups/`），8 人插件不再就地写 `.l4d2bak`，旧备份可一键迁移。
- **主页体检口径**：Hero 改为「发现 X 类问题，共 Y 项，其中 Z 项严重」；严重度分布与顶部 ISSUES 同步改条目数。
- **石墨色卡** `#475569 → #64748b`（亮度回到 0.13~0.30 硬约束内）。

## 改进

- 工具页版本列表改为打开下拉时动态获取（跳缓存），进工具页不再挂载即请求 GitHub；已装版本不在列表时补占位项。
- 工具卡片显示「游戏目录：…」，可当场核对装到哪。
- 设置页新增「工具备份目录」区块（自定义 / 当前 / 默认 / 迁移 / 清理旧的就地备份）。
- 清理旧版遗留的 `.l4d2bak` 只清白名单内我们自造的文件；游戏或插件自带的备份（`video.bak`、`*.vcd.bak`）不动。
- `frontend/package.json` 补 `"test": "vitest run"`。

## 维护 / 测试

- 文档尘埃清扫：`_METADATA_VERSION` 8→9、verify 30→33、路由快照 118→124 等。
- 新增 `backend/tests/test_network_proxy.py`（8）、`test_tools_game_path.py`（6）、`test_tool_backups.py`（16）。
- 后端 pytest **254** 用例、前端 vitest **75** 用例 / 8 文件、`run_all_verify.py` **33/33**。
- 用当前机器重新生成 `backend/bench_baseline_scan.json`。

## 已知取舍

- **安装包未签名**：无签名证书时 `signAndEditExecutable` 已关闭，Windows SmartScreen 可能提示「未知发布者」——选择「仍要运行」即可。
- **网络代理只作用于下载与封面**：工坊浏览 / 搜索始终直连（设置页有注明）。
- **`webSecurity:false` 未改**：需要 Electron 实机验证，本版记录待评估。
- 旧版就地 `.l4d2bak` 只按白名单清理我们自造的，其余 `.bak` 一律不碰。
- `bench_baseline_scan.json` 已用当前机器重生成（20 核 / Python 3.14），与此前历史数字不可比。
