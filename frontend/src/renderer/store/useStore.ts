import { create } from 'zustand';
import {
  BACKGROUND_HEAVY_CHARS,
  isBackgroundOptimized,
  markBackgroundOptimized,
  optimizeBackgroundImage,
} from '../utils/backgroundImage';
import { showToast } from '../components/Toast';
import { applyUiFont, loadUiFontKey, saveUiFontKey } from '../utils/uiFont';
import type { CoverageMap, RosterFamily } from '../utils/mix';
import { DEFAULT_ACCENT, applyAccent, loadAccent, normalizeHex, saveAccent } from '../utils/themeColor';

export type Page = 'home' | 'my-mods' | 'workshop' | 'download' | 'packs' | 'settings' | 'tools';

/**
 * 游戏进程状态：
 * - `idle`      游戏未运行
 * - `launching` 已发出启动请求，正在等待 left4dead2.exe 出现
 * - `running`   检测到游戏进程，正在游戏中
 */
export type GameState = 'idle' | 'launching' | 'running';

/** 收藏的服务器条目（主页「服务器」面板） */
export interface ServerFavorite {
  id: string;
  name: string;
  address: string;
  created_at?: string;
  /** A2S_INFO 查到的服务器名（与 name 区分：name 是用户备注，server_name 是真实服务器名） */
  server_name?: string;
  map?: string;
  players?: number;
  max_players?: number;
  ping_ms?: number;
}

/** A2S_INFO 查询结果（后端 /api/servers/query 与 refresh 返回） */
export interface ServerQueryResult {
  ok: boolean;
  host?: string;
  port?: number;
  name?: string;
  map?: string;
  players?: number;
  max_players?: number;
  ping_ms?: number;
  error?: string;
}

/** Steam 历史里的服务器条目 */
export interface ServerHistoryEntry {
  address: string;
  last_played: number;
}


export interface ModData {
  name: string;
  display_name: string;
  path: string;
  size_bytes: number;
  enabled: boolean;
  is_workshop: boolean;
  workshop_id: string | null;
  last_modified: string | null;
  /** 文件被放进 addons 的时间（创建时间，取不到时等于 last_modified）。
   *  「按添加时间排序」用它，改动文件不会改变这个值。 */
  added_at?: string | null;
  description: string | null;
  author: string | null;
  version: string | null;
  tags: string[];
  /** 分类标签是手动设置的吗（true = 手动，可通过右键「恢复自动检测」还原） */
  tags_manual?: boolean;
  /** 本地 Mod 的 VPK 里没有 addoninfo.txt：游戏不收录它，addonlist.txt 里写 "0"
   *  也会被游戏改回 "1" —— 界面提示风险，并提供「补 addoninfo」修复。 */
  missing_addoninfo?: boolean;
  thumbnail_url: string | null;
  vpk_title: string | null;
  conflicts: string[];
  /** 冲突明细（只含真互斥：双方都改过同一官方资源 / 脚本重名） */
  conflict_details?: ConflictDetail[];
  /** 提示级重叠（单向覆盖 / 脚本入口 / 同系列素材），不报警 */
  conflict_hints?: ConflictDetail[];
  /** 包的主角色：campaign（地图）/ art（美术）/ script（脚本）/ hud */
  role?: 'campaign' | 'art' | 'script' | 'hud';
  /** 多标签：地图 / 脚本 / 音效 / 美术 */
  role_tags?: string[];
  /**
   * 整套替换识别：家族 → 命中情况。
   * 家族固定是 生还者 / 特感 / 物品 / 武器，只在真的替换了该类资源时才有键；
   * `hit === total` 即「整套换完」。判定在后端（tagger.coverage），
   * 计算与展示见 utils/mix.ts。
   */
  coverage?: CoverageMap;
  /** VPK 解析失败（坏包 / 非标准编码），这类包不参与冲突判定 */
  unreadable?: boolean;
  /** 解析失败的具体原因（后端给出，例如 'JSONDecodeError: ...'），展示在卡片与底部提示里 */
  unreadable_reason?: string | null;
  /** VPK 容器版本：1 正常；2 表示新版 VPKDir 打包，L4D2 引擎不支持（会报 Unknown version 2） */
  vpk_version?: number;
  /** 同一个 Mod 装在另一处的副本（工坊订阅 + 手动拖进 addons 的同一个包） */
  duplicates?: DuplicateRef[];
  /** content = 两份内容完全一致；version = 标题相同、内容不同（多半是两个版本） */
  duplicate_kind?: 'content' | 'version' | null;
  /**
   * 包级闪退风险（v2，来自 conflict_engine.ModReport）。
   * 与「路径重叠」不同：两个包各自只带半个模型、路径毫不重叠，装一起也会崩。
   * 后端已算好，冲突弹窗据此在顶部给一条醒目提示。
   */
  crash_risk?: 'low' | 'medium' | 'high';
  /** 与之拼出闪退的另一方 Mod 名 */
  crash_with?: string;
  /** 人话风险说明 */
  crash_reason?: string;
  /** 为了补齐对方模型，本包缺少/不完整的文件 */
  crash_files?: string[];
  /** 出问题的模型文件集 stem */
  crash_bundle?: string;
  crash_advice?: ConflictAdvice;
}

export interface DuplicateRef {
  name: string;
  /** 对侧文件的绝对路径（同名副本里只有路径能唯一指认） */
  path: string;
  title: string;
  is_workshop: boolean;
  workshop_id: string | null;
  kind: 'content' | 'version';
}

/** mod 的唯一键：同名文件可能同时存在于 addons 根与 workshop 下，只有路径唯一 */
export function modKey(mod: { path?: string; name: string }): string {
  return mod.path || mod.name;
}

export interface ConflictAdvice {
  /** disable = 建议禁用某一方；keep_one = 只保留一个；ignore = 无需处理 */
  action?: 'disable' | 'keep_one' | 'ignore' | string;
  /** 建议禁用的那一方（Mod 名）；空字符串表示不指定 */
  target?: string;
  /** 人话建议 */
  text?: string;
}

export interface ConflictDetail {
  other: string;
  severity: 'hard' | 'script' | 'copy' | 'entry' | 'soft';
  count: number;
  /** 涉及文件（后端最多给前 12 条；count 才是总数） */
  files: string[];
  /** files 是否被截断（列表接口瘦身时标记） */
  files_truncated?: boolean;
  other_role?: string;
  other_role_tags?: string[];
  /** 主类型（model/material/texture/sound/script/ui…） */
  kind?: string;
  /** 主类型的中文标签 */
  kind_label?: string;
  /** 多类型计数（仅当冲突涉及多种资源时才给） */
  kinds?: Record<string, number>;
  /** 该冲突的闪退风险 */
  risk?: 'low' | 'medium' | 'high';
  /** 风险的人话说明 */
  reason?: string;
  /** 处理建议 */
  advice?: ConflictAdvice;
}

export interface PackData {
  id: string;
  name: string;
  modNames: string[];  // frontend uses modNames, but API uses mod_ids
  /**
   * 本包内「目标为禁用」的成员（与 modNames 同一套写法；匹配一律走 normalizeModKey）。
   * 后端字段是 `disabled_members`，是 mod_ids 的子集 —— 记住哪些成员应处于关闭状态。
   */
  disabledMembers: string[];
  /** 包级描述（可编辑，详情页 inline 保存） */
  description: string;
  /** 钉住的封面成员 key（null = 沿用「最后一个仍存在的成员」） */
  coverMod: string | null;
  createdAt: string;
}

export interface StatusData {
  game_detected: boolean;
  mod_count: number;
  workshop_count: number;
  game_path: string | null;
  addons_configured: boolean;
  // 配置文件损坏被隔离留档时的记录（后端 data_store.get_last_recovery）
  data_recovery?: {
    backup: string | null;
    reason: string;
    at: string;
    moved: boolean;
  } | null;
}

// ===== v1.4.0「Mod 体检」=====
// 后端 GET /api/diagnose/report 的冻结契约（见任务说明）。这里只声明前端用到的形状，
// 字段名与后端 JSON 一一对应（snake_case），不做驼峰转换。

/** KPI 计数：8 个瓦片的数据源 */
export interface DiagnoseKpi {
  mods_total: number;
  mods_enabled: number;
  hard_conflict: number;
  crash_risk: number;
  duplicates: number;
  missing_addoninfo: number;
  unreadable: number;
  addonlist_drift: number;
  addonlist_orphans: number;
}

/** 一条问题明细里的单条 item（Mod 名 / 路径 / 冲突对方 / 建议等） */
export interface DiagnoseIssueItem {
  mod?: string;
  path?: string;
  other?: string;
  risk?: string;
  reason?: string;
  advice?: {
    action?: string;
    target?: string;
    text?: string;
  };
}

/**
 * 一键修复描述。
 * `action` 决定前端如何分发（disable / addoninfo / clean_orphans / apply_addonlist_changes）；
 * `safety` 决定是否需要二次确认（safe 可直接执行，cautious/manual 先确认）。
 */
export interface DiagnoseFix {
  action: string;
  label: string;
  safety: 'safe' | 'cautious' | 'manual';
  targets: string[];
  endpoint?: string;
}

/** 一条体检问题（后端已按严重度排序） */
export interface DiagnoseIssue {
  id: string;
  category: string;
  severity: 'critical' | 'warning' | 'info';
  title: string;
  detail: string;
  count: number;
  items_truncated?: boolean;
  items?: DiagnoseIssueItem[];
  fix: DiagnoseFix | null;
}

/** GET /api/diagnose/report 的完整返回 */
export interface DiagnoseReport {
  generated_at: string;
  scanning: boolean;
  addons_configured: boolean;
  baseline: { available: boolean; reason: string; message: string };
  kpi: DiagnoseKpi;
  summary: { critical: number; warning: number; info: number };
  issues: DiagnoseIssue[];
}

export interface DynamicThemeColors {
  accent: string;
  accentSecondary: string;
  accentHover: string;
  sidebarActive: string;
  launchBg: string;
  textPrimary: string;
  textSecondary: string;
}

export interface BackgroundSettings {
  imagePath: string | null;   // local file path
  blur: number;               // 0 - 20，无级（支持小数）
  dim: number;                // 0 - 80 (dark overlay %)，无级（支持小数）
  opacity: number;            // 0 - 100，背景图层可见程度：越高背景越明显
  uiTransparency: number;     // 0 - 100，内部窗口（容器底色 + 毛玻璃面板）透明度：越高越透
}

export interface GpuAccelerationStatus {
  gpuAccelerationDisabled: boolean;
}

/**
 * 「游戏内改过、还没同步进软件」的 Mod 启停变更。
 * 后端用 addonlist.txt 的内容指纹判断文件是否被自己以外的东西改过（游戏退出时写回、
 * Steam 云同步、手动编辑），检测到就由界面弹窗询问用户是否同步。
 */
export interface AddonlistChange {
  name: string;
  /** 文件（游戏里）里的当前状态 */
  enabled: boolean;
  /** 软件里原来的记录 */
  previous: boolean;
}

/**
 * 创意工坊 Mod 的更新状态。
 *
 * 后端查 Steam 的 `time_updated` 得到新版时间，和本地「已对齐的基线」比较；
 * 这里只负责展示与操作，判定口径全部在后端（services/workshop_updates.py）。
 */
export interface WorkshopUpdateItem {
  workshop_id: string;
  /** 本地文件名（用于和 ModData.name 对上，addons 根目录里的工坊包没有 is_workshop 标记） */
  name: string;
  paths: string[];
  title: string;
  /** 远端最新版的时间戳（秒） */
  remote_time: number;
  /** 本地文件 mtime（秒） */
  local_time: number;
  local_size: number;
  remote_size: number;
  update_available: boolean;
  /** 条目查不到详情（已下架 / 私有化） */
  unavailable: boolean;
}

export interface WorkshopUpdatesState {
  checked_at: number;
  checking: boolean;
  /** 上一轮检查是被用户取消的（只在这一刻有用，下一轮开始会重置） */
  cancelled?: boolean;
  /**
   * 检查进度。stage 是后端给的阶段：
   * scan（枚举本地 VPK）→ query（问 Steam，此时 done/total 有意义）→ compare（比对版本）
   * 一次查询往往一两秒就跑完，光看数字会以为「瞬间完成」，所以文案要跟着阶段走。
   */
  check_progress?: {
    done: number;
    total: number;
    failed: number;
    stage?: '' | 'scan' | 'query' | 'compare';
    started_at?: number;
    batch?: number;
    batches?: number;
  };
  last_error: string;
  auto_check: boolean;
  interval_hours: number;
  items: WorkshopUpdateItem[];
  update_count: number;
  applying: {
    running: boolean;
    total: number;
    done: number;
    current: string;
    pct: number;
    errors: string[];
    finished_at: number;
    /** 已请求停止，正在等当前分块下载退出 */
    cancelling?: boolean;
    /** 上一轮是被取消结束的 */
    cancelled?: boolean;
  };
}

interface AppState {
  gpuAccelerationDisabled: boolean;
  gpuAccelerationLoading: boolean;
  fetchGpuAccelerationStatus: () => Promise<void>;
  toggleGpuAcceleration: () => Promise<void>;
  currentPage: Page;
  theme: 'light' | 'dark';
  /** 主题主色（色卡），默认 PCL 蓝；改它等于整体换肤 */
  accentColor: string;
  setAccentColor: (color: string) => void;
  isMaximized: boolean;
  mods: ModData[];
  scanning: boolean;
  scanProgress: { done: number; total: number | null } | null;
  packs: PackData[];
  status: StatusData | null;
  /** 创意工坊更新检查结果（启动时后端自动查一次，也可手动触发） */
  workshopUpdates: WorkshopUpdatesState | null;
  addonsPath: string | null;
  loading: boolean;
  /**
   * 上一次操作的错误（已经是给人看的中文句子）。
   * 以前这里只有写入没有读取 —— 合辑切换失败、删除失败、设置保存失败全都静默
   * 过去了，用户只会觉得「点了没反应」。现在由 App 里的 ErrorBanner 统一展示。
   */
  error: string | null;
  /** 关掉错误提示（用户点「知道了」，或下一次操作成功时自动清） */
  clearError: () => void;
  background: BackgroundSettings;
  /** 主题切换是否播放过渡动画 */
  themeTransition: boolean;
  /** 是否在标题栏显示实时 FPS（调试） */
  showFps: boolean;
  /**
   * 界面缩放（字号大小）：1 = 100%，默认 1.1（110%）。
   * 由主进程的 webContents.setZoomFactor 实现 —— 页面会按缩放后的像素重新光栅化，
   * 所以放大后字与图标是「更清楚」而不是被拉伸变糊。
   */
  uiScale: number;
  selectedPack: PackData | null;
  contextMenu: { x: number; y: number; modName: string } | null;
  packContextMenu: { x: number; y: number; packId: string } | null;
  backendConnected: boolean;
  retryCount: number;
  setPage: (page: Page) => void;
  toggleThemeTransition: () => void;
  toggleFps: () => void;
  /** 设置界面缩放（立即生效并持久化，无需重启） */
  setUiScale: (scale: number) => Promise<void>;
  /** 从主进程读取当前生效的界面缩放（启动时同步一次，保证界面显示与实际一致） */
  fetchUiScale: () => Promise<void>;
  toggleTheme: () => void;
  setMaximized: (value: boolean) => void;
  fetchMods: () => Promise<void>;
  /** 读一次工坊更新状态（纯本地计算，很快；后端自动检查的结果也在这里） */
  fetchWorkshopUpdates: () => Promise<void>;
  /** 让后端联网检查一遍（后台跑，结果靠轮询回来） */
  checkWorkshopUpdates: () => Promise<void>;
  /** 叫停正在进行的检查（已查到的结果保留），不用等它跑完 */
  cancelWorkshopCheck: () => Promise<void>;
  /** 停止正在进行的工坊更新（还没下完的那些保持原样，已下完的保留） */
  cancelWorkshopApply: () => Promise<void>;
  /** 更新指定的工坊 Mod（重新下载覆盖），ids 为空 = 更新全部可更新的 */
  applyWorkshopUpdates: (ids?: string[]) => Promise<void>;
  /** 自动检查开关 / 间隔 */
  setWorkshopUpdateSettings: (patch: { auto_check?: boolean; interval_hours?: number }) => Promise<void>;
  fetchStatus: () => Promise<void>;
  fetchSettings: () => Promise<void>;
  setAddonsPath: (path: string) => Promise<boolean>;
  autoDetectPath: () => Promise<boolean>;
  /** 用户自定义的 L4D2 启动参数原文（空串 = 默认） */
  launchOptions: string;
  /** 保存启动参数，返回是否成功 */
  setLaunchOptions: (options: string) => Promise<boolean>;
  /** 网络代理：auto = 跟随系统代理，空 = 直连，否则 http(s)://host:port */
  networkProxy: string;
  /** 保存网络代理，返回是否成功 */
  setNetworkProxy: (value: string) => Promise<boolean>;
  /** 工具备份目录（DXVK / 8 人插件 / L4N 共用）；空串 = 用默认目录 */
  toolBackupDir: string;
  toolBackupIsCustom: boolean;
  toolBackupDefault: string;
  /** 游戏目录里残留的旧备份目录（待迁移） */
  toolBackupLegacy: string[];
  /** 旧版就地留下的 `<file>.l4d2bak`（只含我们自造的，第三方备份不列） */
  toolBackupLegacyInplace: string[];
  /** 保存工具备份目录，返回是否成功 */
  setToolBackupDir: (path: string) => Promise<boolean>;
  /** 把游戏目录里的旧备份迁移到统一备份目录 */
  migrateToolBackups: () => Promise<boolean>;
  /** 清理旧版就地备份（只删我们自造的 .l4d2bak） */
  cleanupLegacyInplace: () => Promise<boolean>;
  toggleMod: (modName: string, path?: string) => Promise<void>;
  /** 给缺 addoninfo.txt 的本地 Mod 补一份（会重写该 vpk，重建后逐条目校验）。 */
  addAddoninfo: (modName: string, path?: string) => Promise<boolean>;
  deleteMod: (modName: string, path?: string) => Promise<void>;
  /** 批量删除：串行执行，结束后只刷新一次（以前逐个 deleteMod，选 10 个 = 30 次请求 + 10 次全量扫描） */
  deleteMods: (modNames: string[]) => Promise<void>;
  refreshAll: () => Promise<void>;
  setBackground: (bg: Partial<BackgroundSettings>) => boolean;
  /** 把（可能是超大原图的）背景图压缩到合适尺寸，仅首次需要执行 */
  ensureBackgroundOptimized: () => Promise<void>;
  /** 游戏进程状态（启动按钮的「正在启动 / 游戏中」展示依赖它） */
  gameState: GameState;
  /** 游戏进程 PID（仅 running 时有值） */
  gamePid: number | null;
  /** 进入当前 gameState 的时间戳：启动中用于超时兜底，游戏中用于「已运行」计时 */
  gameStateSince: number | null;
  /** 本次启动方式（steam / direct / already-running），仅用于诊断展示 */
  gameLaunchMethod: string | null;
  /**
   * 启动游戏。点击后**立即**进入 `launching`（按钮先给出动画反馈，不等网络往返），
   * 随后由 ensureGameStatusPolling 的轮询确认游戏是否真的跑起来。
   * 返回 true 表示请求已被接受（不代表游戏一定成功启动）。
   */
  launchGame: () => Promise<boolean>;
  /** 查询一次游戏进程状态（通常由 ensureGameStatusPolling 自动调用） */
  refreshGameStatus: () => Promise<void>;
  /** 启动游戏状态轮询（幂等）。延迟随状态自适应：启动中 1.2s / 游戏中 3s / 空闲 10s */
  ensureGameStatusPolling: () => void;

  /** 服务器收藏列表（主页「服务器」面板） */
  serverFavorites: ServerFavorite[];
  /** 拉取服务器收藏列表 */
  fetchServerFavorites: () => Promise<void>;
  /** 收藏一个服务器（name 可空），返回是否成功 */
  addServerFavorite: (name: string, address: string) => Promise<boolean>;
  /** 删除一条服务器收藏 */
  removeServerFavorite: (serverId: string) => Promise<boolean>;
  /** 一键清空所有服务器收藏，返回删除条数 */
  clearServerFavorites: () => Promise<number>;
  /** 加入服务器：返回 steam://connect 深链并交给主进程打开；失败返回 null */
  joinServer: (address: string) => Promise<string | null>;
  /** 查询单个服务器信息（名称/地图/人数/延迟） */
  queryServer: (address: string) => Promise<ServerQueryResult>;
  /** 刷新一条收藏的服务器信息并写回 */
  refreshServerFavorite: (serverId: string) => Promise<ServerQueryResult>;
  /** 读 Steam 服务器历史（按最近玩倒序） */
  fetchServerHistory: () => Promise<ServerHistoryEntry[]>;
  /** 从 Steam 历史导入到收藏（去重）：传地址列表精确导入，或传 limit 导入前 N 条 */
  importServerHistory: (options?: { addresses?: string[]; limit?: number }) => Promise<number>;
  /** 批量 A2S_INFO 查询，返回 {address: info} */
  queryServerBatch: (addresses: string[]) => Promise<Record<string, ServerQueryResult>>;
  /** 清空 Steam 服务器浏览历史，返回清掉的账号文件数 */
  clearServerHistory: () => Promise<number>;

  /**
   * 新建整合包。`modNames` 可选：创建时直接带上成员（「把已启用 Mod 一键导入」用），
   * 免得先建空包再补一次请求、中间失败留下一个空包。
   * 返回新建的包（失败返回 null），调用方可以立刻 selectPack 进去看结果。
   */
  createPack: (name: string, modNames?: string[]) => Promise<PackData | null>;
  deletePack: (packId: string) => void;
  renamePack: (packId: string, newName: string) => void;
  addModToPack: (modName: string, packId: string) => void;
  /** 批量把多个 Mod 加入整合包（一次请求，避免逐个请求的竞态） */
  addModsToPack: (modNames: string[], packId: string) => Promise<void>;
  removeModFromPack: (modName: string, packId: string) => void;
  selectPack: (pack: PackData | null) => void;
  setContextMenu: (menu: { x: number; y: number; modName: string } | null) => void;
  setPackContextMenu: (menu: { x: number; y: number; packId: string } | null) => void;
  /**
   * 一键启用/禁用整个整合包。
   * 不传 `enable` 时由**后端**按成员的真实状态决定方向（切换），避免前端算错方向
   * 导致「点了没反应」。返回后端统计（changed/missing/enable）；失败返回 null。
   */
  enablePackMods: (packId: string, enable?: boolean) => Promise<{ changed: number; missing: string[]; enable: boolean } | null>;
  /**
   * 「应用此整合包」——按本包目标启停精确恢复（场景化切换）。
   * 目标 = 成员中不在 disabledMembers 的置真、在的置假；`disableOthers` 时把
   * 当前启用但不在成员里的 Mod 一并关掉。后端一次写盘，前端拿 enable_map 局部更新。
   */
  applyPack: (
    packId: string,
    opts?: { disableOthers?: boolean }
  ) => Promise<{ changed: number; missing: string[]; outsideDisabled: string[] } | null>;
  /**
   * 「从当前启停状态更新本包」：把成员里当前处于禁用状态的记录下来，
   * PUT disabled_members。沿用乐观更新 + fetchPacks 兜底。
   */
  updatePackSnapshot: (packId: string) => Promise<void>;
  /** 整体替换整合包成员（PUT mod_ids，规范去重、保序） */
  replacePackMods: (packId: string, names: string[]) => Promise<void>;
  /** 清掉成员里在磁盘上已不存在的「失效成员」（PUT remove_mods） */
  removeMissingMembers: (packId: string) => Promise<void>;
  /** 更新整合包描述（PUT description） */
  setPackDescription: (packId: string, desc: string) => Promise<void>;
  /**
   * 导入整合包 ZIP（主进程解压 + 复用拖放导入的落盘/去重逻辑，再建包）。
   * 成功后返回新建的包（失败返回 null），调用方可立刻 selectPack 进入详情。
   */
  importPack: (
    zipPath: string,
    opts?: { name?: string; saveSnapshot?: boolean }
  ) => Promise<PackData | null>;
  /**
   * 一键混搭：一批里「这套启用、这些同类关掉」，一次写回 addonlist.txt。
   * 只有同一批里既有开也有关才用得上（整合包接口一次只朝一个方向）。
   */
  applyModMix: (enable: string[], disable: string[]) => Promise<{ changed: number; missing: string[]; writeError: string | null } | null>;
  /** 立刻强制刷新 Mod 列表：绕过「正在扫描」的并发保护，保证界面与后端一致 */
  refreshModsNow: () => Promise<void>;
  /**
   * 静默刷新：只更新 mods 数据（含冲突状态），**不**设置扫描中状态、
   * 因此不会弹出「正在扫描 Mod」横幅，也不会锁住按钮。
   */
  fetchModsSilently: () => Promise<void>;
  /**
   * 检测「游戏内已更改」的 Mod 启停（后端比对 addonlist.txt 指纹）。
   * 有变更时写入 pendingAddonlistChanges，由界面弹窗询问用户是否同步。
   */
  checkAddonlistChanges: () => Promise<void>;
  /**
   * 检测「Mod 文件在软件之外发生变化」（Steam 里取消订阅导致 vpk 被删、
   * 新订阅的 Mod 下载完成、手动往 addons 目录增删文件……）：
   * 命中变化就静默刷新列表，让已取消订阅的卡片自动消失。
   */
  checkModsChanges: () => Promise<void>;
  /** 启动「Mod 文件变化」轮询（幂等）。默认 5 秒一次，窗口不可见/扫描中跳过 */
  ensureModsChangePolling: () => void;
  /** 弹窗「同步」：把游戏里的启停改动写进软件记录，并刷新列表 */
  applyAddonlistChanges: () => Promise<void>;
  /** 弹窗「忽略」：保持软件里的设置（启动游戏时以软件为准），不再重复提示 */
  dismissAddonlistChanges: () => Promise<void>;
  /** 待用户确认的游戏内启停变更（空数组 = 无） */
  pendingAddonlistChanges: AddonlistChange[];
  /**
   * 游戏运行期间在软件里改过启停 → 改动要等游戏退出后才会真正生效。
   * 由后端根据 pending_game_reapply 标记给出（游戏退出时会自动以软件设置为准重写文件）。
   */
  pendingReapply: boolean;
  /** 「应用」是否正在执行（按钮 loading） */
  applyingPrefs: boolean;
  /**
   * 是否有 Mod 启停改动还没写回 addonlist.txt（界面左下角的「应用」按钮据此点亮）。
   * 数据以后端 /api/mods/apply-state 为准，改动 Mod 后会立刻置位。
   */
  modsDirty: boolean;
  /** 拉取「应用」按钮状态（dirty / 游戏是否在运行） */
  fetchApplyState: () => Promise<void>;
  /**
   * 「替换清单」的全集（生还者 8 / 特感 8 / 物品 4 / 武器 35）。
   * 完整度看板要知道「缺的是谁」就必须有全集，只靠各个 Mod 自己的
   * coverage 只能知道它换了哪几个。来自 /api/mods/coverage-roster。
   */
  coverageRoster: RosterFamily[];
  fetchCoverageRoster: () => Promise<void>;
  /** 界面字体预设 key（见 utils/uiFont.ts 的 FONT_PRESETS） */
  uiFontKey: string;
  /** 切换界面字体（立即生效并记住） */
  setUiFont: (key: string) => void;
  /**
   * 设置某个 Mod 的分类标签（多标签）。
   * 传 null = 恢复「跟随 VPK 内容自动检测」；传数组 = 以该数组为准（可增可删）。
   */
  setModTags: (modName: string, tags: string[] | null) => Promise<void>;
  /**
   * 用户自建的标签池（「最爱」「待测试」这类自己起的归类）。
   * 与内置分类的区别：内置词表写死在代码里，这里的是纯用户数据，
   * 可新建、可删除，给任意 Mod 打，还能出现在筛选栏里。
   */
  customTags: string[];
  fetchCustomTags: () => Promise<void>;
  /** 新建自定义标签，成功返回标签名（重名也返回原名，便于「输完直接打勾」） */
  createCustomTag: (name: string) => Promise<string | null>;
  /** 删除自定义标签，同时把它从所有 Mod 身上摘掉 */
  deleteCustomTag: (name: string) => Promise<void>;
  /**
   * 「应用到游戏」：把软件里记录的启停状态写入 addonlist.txt。
   *
   * L4D2 会在「启动时加载完创意工坊订阅」「进入/退出附加内容（Add-ons）菜单」时重读该文件，
   * 所以游戏运行中点完这个按钮后，进一次游戏内「附加内容」菜单即可让改动生效；
   * 游戏没运行时，下次启动游戏就是最新状态。
   */
  applyModPrefsToGame: () => Promise<void>;
  exportPackAsZip: (packId: string) => Promise<boolean>;
  fetchPacks: () => Promise<void>;
  // ===== v1.4.0「加载顺序」=====
  /** 读取 addonlist 条目顺序（= 加载顺序），每项 {key, enabled} */
  fetchAddonlistOrder: () => Promise<{ key: string; enabled: boolean }[]>;
  /** 按给定顺序重排 addonlist 条目，返回是否成功 */
  reorderAddonlist: (order: string[]) => Promise<boolean>;
  renameModDisplayName: (modName: string, newDisplayName: string) => void;
  getModDisplayName: (modName: string) => string | null;
  setModCategory: (modName: string, category: string | null) => Promise<void>;
  /** 读某个 Mod 的自定义依赖（用户手动声明） */
  fetchModDependencies: (modName: string) => Promise<string[]>;
  /** 设置某个 Mod 的自定义依赖（整体替换） */
  setModDependencies: (modName: string, dependencies: string[]) => Promise<string[]>;
  /** 读某个 Mod 的反向依赖（哪些 Mod 声明依赖了它） */
  fetchModDependents: (
    modName: string,
    aliases?: string[],
    workshopId?: string,
  ) => Promise<{ dependents: string[]; workshopDependents: { id: string; title: string; preview_url?: string }[] }>;
  /** 加一条「自定义被依赖」：让 owner 依赖当前 Mod */
  addModDependent: (modName: string, owner: string) => Promise<boolean>;
  /** 删除一条「自定义被依赖」：去掉 owner 对当前 Mod 的依赖 */
  removeModDependent: (modName: string, owner: string) => Promise<boolean>;
  confirmDeleteMod: (modName: string) => Promise<void>;
  setDeleteConfirmMod: (modName: string | null) => void;
  deleteConfirmMod: string | null;
  checkBackendConnection: () => Promise<void>;
  setBackendConnected: (connected: boolean) => void;
  exportLogs: () => Promise<void>;

  // ===== v1.4.0「Mod 体检」=====
  /** 最近一次体检报告（null = 还没体检过） */
  diagnoseReport: DiagnoseReport | null;
  /** 是否正在拉取体检报告 */
  diagnoseLoading: boolean;
  /** 重新体检：GET /api/diagnose/report。silent=true 用于后台轮询，不点亮 loading/不弹错误 toast */
  runDiagnose: (silent?: boolean) => Promise<void>;
  /** 按 issue.fix.action 分发修复，成功后重跑体检并刷新 Mod 列表 */
  fixIssue: (issue: DiagnoseIssue) => Promise<void>;
  /** 顺序处理所有 safety==='safe' 的修复项 */
  fixAllSafe: () => Promise<void>;
  // ===== v1.4.0「工具 · DXVK」=====
  dxvkInfo: DxvkInfo | null;
  fetchDxvk: () => Promise<void>;
  installDxvk: () => Promise<string | null>;
  uninstallDxvk: () => Promise<string | null>;
  cancelDxvk: () => Promise<void>;
  fetchDxvkVersions: () => Promise<void>;
  selectDxvkVersion: (version: string) => Promise<void>;
  // ===== v1.4.0「工具 · 8 人插件」=====
  eightPlayersInfo: EightPlayersInfo | null;
  fetchEightPlayers: () => Promise<void>;
  installEightPlayers: () => Promise<string | null>;
  uninstallEightPlayers: () => Promise<string | null>;
  cancelEightPlayers: () => Promise<void>;
  fetchEightPlayersVersions: () => Promise<void>;
  selectEightPlayersVersion: (version: string) => Promise<void>;
  switchEightPlayersSourcemod: () => Promise<string | null>;
  // ===== v1.4.0「工具 · L4N Mod」=====
  l4nInfo: L4nInfo | null;
  fetchL4n: () => Promise<void>;
  installL4n: () => Promise<string | null>;
  uninstallL4n: () => Promise<string | null>;
  cancelL4n: () => Promise<void>;
}

// ===== v1.4.0「工具 · DXVK」=====

export interface DxvkState {
  installed: string | null;
  busy: boolean;
  phase: 'idle' | 'download' | 'extract' | 'backup' | 'install' | 'uninstall' | 'done' | 'error';
  percent: number;
  downloaded: number;
  total: number;
  error: string | null;
  versions: { tag: string; version: string; url: string; size: number; published_at?: string; local_only?: boolean }[];
  selected_version: string | null;
  speed_testing: boolean;
  speed_result: { ok: boolean; speed_mbps: number; bytes_fetched: number; elapsed_ms: number; error: string | null } | null;
}

export interface DxvkInfo extends DxvkState {
  game_dir: string | null;
  bin_dir: string | null;
  backup_dir: string | null;
  version: string;
  /** 版本列表拉取失败的原因（成功时为 null） */
  versions_error?: string | null;
}

/**
 * DXVK 工具动作：查询状态 / 安装 / 卸载 / 取消。
 * 安装/卸载在后台线程执行，前端轮询 info() 直到 busy 变 false。
 */
export interface DxvkActions {
  dxvkInfo: DxvkInfo | null;
  fetchDxvk: () => Promise<void>;
  installDxvk: () => Promise<string | null>;
  uninstallDxvk: () => Promise<string | null>;
  cancelDxvk: () => Promise<void>;
}

// ===== v1.4.0「工具 · 8 人插件」=====

export interface EightPlayersInfo {
  workshop_id: string;
  vpk_path: string | null;
  cfg_path: string | null;
  sourcemod_dir: string | null;
  game_dir: string | null;
  installed: boolean;
  cfg_configured: boolean;
  sourcemod_installed: boolean;
  sourcemod_version: string | null;
  metamod_installed: boolean;
  metamod_version: string | null;
  l4dtoolz_installed: boolean;
  l4dtoolz_version: string | null;
  l4d2_rmc_installed: boolean;
  busy: boolean;
  phase: string;
  percent: number;
  downloaded: number;
  total: number;
  error: string | null;
  versions: { tag: string; version: string; url: string; size: number; published_at: string }[];
  selected_version: string | null;
  speed_testing: boolean;
  speed_result: { ok: boolean; speed_mbps: number; bytes_fetched: number; elapsed_ms: number; error: string | null } | null;
}

// ===== v1.4.0「工具 · L4N Mod」=====

export interface L4nInfo {
  workshop_id: string;
  game_dir: string | null;
  backup_dir: string | null;
  installed: boolean;
  file_count: number;
  installed_at: number | null;
  busy: boolean;
  phase: string;
  percent: number;
  downloaded: number;
  total: number;
  error: string | null;
}

let API_BASE = 'http://127.0.0.1:8288';

/**
 * 主进程在检测到 8288 被其他程序占用并自动改用备用端口时，
 * 会通过 'backend:info' 事件告知渲染进程，这里动态切换后端地址。
 */
export function setBackendApiBase(url: string): boolean {
  if (API_BASE === url) return false;
  API_BASE = url;
  // 后端端口变了：发往旧端口的流式请求不可能再返回数据，
  // 主动中止并复位扫描状态，避免「正在扫描 Mod」永久停留
  abortScan();
  return true;
}

/**
 * 当前后端地址。
 * 8288 被占用时主进程会把后端换到备用端口，此时组件里**不能**再写死
 * http://127.0.0.1:8288（否则缩略图、封面等 URL 会全部 404）。
 */
export function getApiBase(): string {
  return API_BASE;
}

/**
 * mod 名归一化：容忍历史数据里的各种写法差异
 * （`mod-xxx.vpk` 前缀、缺少 `.vpk` 后缀、`workshop\xxx.vpk` 路径、大小写不同）。
 *
 * 整合包成员（后端 mod_ids）是不同版本写进去的字符串，直接用 `===` 比较时
 * 只要有一点写法差异就会匹配不上 —— 于是「一键禁用」改了后端、界面却纹丝不动。
 * 后端 mod_scanner._normalize_mod_key 使用完全相同的规则。
 */
export function normalizeModKey(name: string): string {
  let n = String(name || '').trim().replace(/\\/g, '/');
  const slash = n.lastIndexOf('/');
  if (slash >= 0) n = n.slice(slash + 1);
  if (n.toLowerCase().startsWith('mod-')) n = n.slice(4);
  if (n.toLowerCase().endsWith('.vpk')) n = n.slice(0, -4);
  return n.toLowerCase();
}

// 仅上报「本次进程的首次扫描」耗时：避免后续手动刷新把启动性能数据覆盖成更大的值
let startupScanPerfReported = false;

// ===== 扫描（流式拉取）的看门狗状态 =====
//
// /api/mods/stream 是长连接流式接口。若连接僵死（后端重启、8288 被占用后切到备用端口、
// 中间层吞掉响应……），reader.read() 会永远 pending，`scanning` 就永久停在 true。
// 表现就是用户反馈的「Mod 列表早就加载完了，一切到别的页面却弹出『正在扫描 Mod』」。
// 下面这组状态（空闲看门狗 + 可中止 + 代号校验）保证扫描状态一定会被复位。
const SCAN_IDLE_TIMEOUT_MS = 20000;  // 连续 20 秒收不到任何数据即视为僵死
let scanRunId = 0;                   // 当前扫描代号：旧请求的回调会被丢弃
let scanAbort: AbortController | null = null;
let scanLastActivity = 0;            // 最近一次收到数据的时间（performance.now）
// 扫描进行中被跳过的刷新请求：扫描结束后自动补一次
// （否则「扫描期间做了启用/禁用」在界面上不会体现 —— 看起来像点了没反应）
let pendingModsRefresh = false;
// 静默刷新的去抖定时器与请求序号：连点启停时会连续触发刷新，
// 一来没必要（后端数据每次都一样），二来多个请求乱序返回会把界面刷回旧状态。
let silentFetchTimer: ReturnType<typeof setTimeout> | null = null;
let silentFetchSeq = 0;

/** 计划一次静默刷新（去抖 300ms；连续操作只跑最后一次） */
function scheduleSilentModsRefresh() {
  if (silentFetchTimer) clearTimeout(silentFetchTimer);
  silentFetchTimer = setTimeout(() => {
    silentFetchTimer = null;
    useStore.getState().fetchModsSilently();
  }, 300);
}

/** 中止正在进行的扫描，并把 scanning/scanProgress 复位（后端断开、后端端口变化时调用） */
function abortScan() {
  scanAbort?.abort();
  scanAbort = null;
  scanRunId += 1;  // 让旧请求的回调失效
  const state = useStore.getState();
  if (state.scanning) {
    useStore.setState({ scanning: false, scanProgress: null });
  }
}

// ===== 后台请求超时 =====
//
// 浏览器（Chromium）对同一个 origin 只允许 6 条并发连接。若某个请求永远不返回
// （后端卡住/卡死后端线程池），它就会永久占着一条连接；这类请求攒到 6 条，
// **连 /api/health 都发不出去**，界面就表现为「整个软件卡死」——
// 这正是「改启停/点应用之后卡死」事故中被放大的那一环（后端锁泄漏是根因，
// 见 backend/services/mod_scanner.py 的 _ScanLock 复盘）。
// 所以：所有非流式的后台请求都必须带超时，超时就放弃这次请求，让连接能被回收。
const BACKGROUND_FETCH_TIMEOUT_MS = 15000;

/** 带超时的 fetch（仅用于不需要外部 signal 的后台请求） */
async function fetchWithTimeout(
  url: string,
  init: RequestInit = {},
  timeoutMs: number = BACKGROUND_FETCH_TIMEOUT_MS
): Promise<Response> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...init, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

// ===== 「Mod 文件在软件之外发生变化」的轮询 =====
//
// 用户在 Steam 里取消订阅、新订阅的 Mod 下载完成、手动往 addons 目录丢文件……
// 这些变化软件是感知不到的（没有文件监听），于是「已取消订阅的 Mod 卡片还留在
// 界面上」成为最常见的反馈。这里定期问一次后端「磁盘上的文件集合与上次扫描
// 是否一致」（/api/mods/scan-status，后端只做 glob + stat，开销极小），
// 命中变化就静默刷新列表 —— 不需要用户手动刷新，也不会弹出扫描横幅。
const MODS_CHANGE_POLL_MS = 5000;

let modsChangePollTimer: ReturnType<typeof setTimeout> | null = null;
let modsChangeVisibilityHooked = false;

/** 安排下一次「文件变化」轮询（幂等：重复调用只会重置定时器，不会产生多个循环） */
function scheduleModsChangePoll() {
  if (modsChangePollTimer) clearTimeout(modsChangePollTimer);
  modsChangePollTimer = setTimeout(async () => {
    try {
      await useStore.getState().checkModsChanges();
    } finally {
      // 无论成功失败都继续排期（后端暂时不可用时下次再试）
      scheduleModsChangePoll();
    }
  }, MODS_CHANGE_POLL_MS);
}


// ===== 游戏进程状态的轮询调度 =====
//
// 后端 /api/game/status 用 tasklist 查询 left4dead2.exe（自带 2 秒缓存）。
// 前端按状态自适应轮询频率：启动中要快（尽快把按钮从「正在启动」切到「游戏中」），
// 游戏中 3 秒（及时感知退出），空闲 10 秒（几乎零开销）。
const GAME_POLL_DELAY_MS: Record<GameState, number> = {
  idle: 10000,
  launching: 1200,
  running: 3000,
};

/** 启动确认超时：超过这个时间还没检测到进程就回到 idle（Steam 弹窗/校验/被拦截等） */
const GAME_LAUNCH_TIMEOUT_MS = 90000;

/** 连续两次都查不到进程才判定「游戏已退出」，避免 tasklist 偶发抖动导致状态闪烁 */
const GAME_EXIT_CONFIRMATIONS = 2;

let gamePollTimer: ReturnType<typeof setTimeout> | null = null;
let gameMissCount = 0;

/**
 * 安排下一次游戏状态轮询。每次调用都会重置定时器，
 * 因此「状态刚变化时立刻重新排期」可以马上切到新的频率。
 */
function scheduleGamePoll() {
  if (gamePollTimer) clearTimeout(gamePollTimer);
  const delay = GAME_POLL_DELAY_MS[useStore.getState().gameState] ?? GAME_POLL_DELAY_MS.idle;
  gamePollTimer = setTimeout(async () => {
    try {
      await useStore.getState().refreshGameStatus();
    } finally {
      // 无论成功失败都继续排期：状态可能已变化，这里会采用新的延迟
      scheduleGamePoll();
    }
  }, delay);
}

let workshopPollTimer: ReturnType<typeof setTimeout> | null = null;
/**
 * 上一次写进 store 的动态字段签名。
 * 检查/更新期间 1.2 秒轮询一次，如果每轮都 set()，整个「我的 Mod」页（几百张卡）
 * 会跟着重渲染 —— 检查期间界面发顿就是这么来的。内容没变就不写。
 */
let workshopStateSig = '';
/** 上一次轮询时「是否正在更新」，用来在跑完的那一刻弹一次结果提示 */
let workshopApplyingBefore = false;
/** 上一次轮询时「是否正在检查更新」，同样用来在检查结束那一刻给个结果 */
let workshopCheckingBefore = false;
/**
 * 这一轮检查是谁发起的：
 * - 'manual' 用户点了「检查更新」/「立即检查」→ 无论有没有新版本都要回一句，
 *   否则点完按钮什么也没发生，像是没反应；
 * - 'auto' 启动时后端自己查的 → 只有发现新版本或出错才提示，别每次开软件都报平安。
 */
let workshopCheckIntent: 'manual' | 'auto' | null = null;

/**
 * 检查/更新过程中的状态轮询。检查要联网、更新要下载，都可能持续几十秒，
 * 全靠后端状态快照驱动界面；一旦两边都空闲就停表，不留空转的定时器。
 *
 * 两件事的节奏不一样：一次检查总共才几秒，1.2 秒轮询基本只能采到「开始」和
 * 「结束」两帧，中间批次全被跳过（界面看起来就是从 0/88 瞬间完成）；
 * 而更新是下载，进度本来就是连续变化的，1.2 秒足够，问太勤只是白耗 CPU。
 */
function scheduleWorkshopUpdatePoll() {
  if (workshopPollTimer) clearTimeout(workshopPollTimer);
  const st0 = useStore.getState().workshopUpdates;
  const delay = st0?.checking ? 300 : 1200;
  workshopPollTimer = setTimeout(async () => {
    try {
      await useStore.getState().fetchWorkshopUpdates();
    } finally {
      const st = useStore.getState().workshopUpdates;
      if (st && (st.checking || st.applying.running)) scheduleWorkshopUpdatePoll();
    }
  }, delay);
}

/** 把「已运行时长」格式化成 mm:ss / h:mm:ss */
export function formatGameElapsed(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  const pad = (n: number) => String(n).padStart(2, '0');
  return hours > 0 ? `${hours}:${pad(minutes)}:${pad(seconds)}` : `${pad(minutes)}:${pad(seconds)}`;
}

const DEFAULT_BACKGROUND: BackgroundSettings = {
  imagePath: null,
  blur: 8,
  dim: 30,
  opacity: 100,
  // 默认 0 = 保持原有观感；越高界面越透，最高可透出底层背景图
  uiTransparency: 0,
};

/** 读取历史数据时把数值限制在有效区间，避免脏数据把界面撑坏 */
function clampNumber(value: unknown, min: number, max: number, fallback: number): number {
  const num = typeof value === 'number' ? value : Number(value);
  if (!Number.isFinite(num)) return fallback;
  return Math.min(Math.max(num, min), max);
}

function loadBackground(): BackgroundSettings {
  try {
    const saved = localStorage.getItem('l4d2-bg-settings');
    if (saved) {
      const parsed = JSON.parse(saved) as Partial<BackgroundSettings>;
      return {
        imagePath: typeof parsed.imagePath === 'string' ? parsed.imagePath : null,
        blur: clampNumber(parsed.blur, 0, 20, DEFAULT_BACKGROUND.blur),
        dim: clampNumber(parsed.dim, 0, 80, DEFAULT_BACKGROUND.dim),
        // 老版本没有 opacity 字段，缺失时按"背景完全可见"处理
        opacity: clampNumber(parsed.opacity, 0, 100, DEFAULT_BACKGROUND.opacity),
        // 老版本没有 uiTransparency 字段，缺失时按"保持原有观感"处理
        uiTransparency: clampNumber(
          parsed.uiTransparency,
          0,
          100,
          DEFAULT_BACKGROUND.uiTransparency
        ),
      };
    }
  } catch {}
  return { ...DEFAULT_BACKGROUND };
}

/** 主题切换是否播放过渡动画（默认开；机器卡的用户可在设置里关掉） */
function loadThemeTransition(): boolean {
  try {
    const saved = localStorage.getItem('l4d2-theme-transition');
    if (saved !== null) return JSON.parse(saved);
  } catch {}
  return true;
}

function saveThemeTransition(enabled: boolean) {
  try {
    localStorage.setItem('l4d2-theme-transition', JSON.stringify(enabled));
  } catch {}
}

/** 是否在标题栏显示实时 FPS（默认关；调试用） */
function loadShowFps(): boolean {
  try {
    const saved = localStorage.getItem('l4d2-show-fps');
    if (saved !== null) return JSON.parse(saved);
  } catch {}
  return false;
}

function saveShowFps(enabled: boolean) {
  try {
    localStorage.setItem('l4d2-show-fps', JSON.stringify(enabled));
  } catch {}
}

// ── 界面缩放（字号大小）───────────────────────────────────────────────
// 用户反馈「软件内字体太小 / 不清晰」。除了把过小字号抬到 12px 底线、提高次要文字
// 对比度之外，这里提供整体缩放：主进程用 webContents.setZoomFactor 实现，
// Chromium 会按缩放后的设备像素重新光栅化，所以字体是变清晰而不是被拉糊。
/** 取值边界（与主进程 main.ts 里的 UI_SCALE_MIN/MAX 保持一致） */
export const UI_SCALE_MIN = 0.8;
export const UI_SCALE_MAX = 2.0;
/** 默认 110%：既不显得挤，又比原来明显清晰 */
export const DEFAULT_UI_SCALE = 1.1;

function clampUiScale(value: number): number {
  if (!Number.isFinite(value) || value <= 0) return DEFAULT_UI_SCALE;
  const clamped = Math.min(UI_SCALE_MAX, Math.max(UI_SCALE_MIN, value));
  return Math.round(clamped * 100) / 100;
}

function loadUiScale(): number {
  try {
    const saved = localStorage.getItem('l4d2-ui-scale');
    if (saved !== null) return clampUiScale(Number(JSON.parse(saved)));
  } catch {}
  return DEFAULT_UI_SCALE;
}

function saveUiScale(scale: number) {
  try {
    localStorage.setItem('l4d2-ui-scale', JSON.stringify(scale));
  } catch {}
}

function saveBackground(bg: BackgroundSettings): boolean {
  try {
    localStorage.setItem('l4d2-bg-settings', JSON.stringify(bg));
    return true;
  } catch (e) {
    // 图片过大时可能触发 localStorage 配额限制
    console.error('[store] 保存背景设置失败:', e);
    return false;
  }
}

function loadTheme(): 'light' | 'dark' {
  try {
    const saved = localStorage.getItem('l4d2-theme');
    if (saved === 'light' || saved === 'dark') return saved;
  } catch {}
  // PCL 风格默认亮色
  return 'light';
}

function saveTheme(theme: 'light' | 'dark') {
  localStorage.setItem('l4d2-theme', theme);
}

function loadModDisplayNames(): Record<string, string> {
  try {
    const saved = localStorage.getItem('l4d2-mod-display-names');
    if (saved) return JSON.parse(saved);
  } catch {}
  return {};
}

function saveModDisplayNames(names: Record<string, string>) {
  localStorage.setItem('l4d2-mod-display-names', JSON.stringify(names));
}

export const useStore = create<AppState>((set, get) => ({
  currentPage: 'home',
  theme: loadTheme(),
  accentColor: loadAccent(),
  isMaximized: false,
  mods: [],
  scanning: false,
  scanProgress: null,
  packs: [],
  status: null,
  workshopUpdates: null,
  addonsPath: null,
  launchOptions: '',
  networkProxy: '',
  toolBackupDir: '',
  toolBackupIsCustom: false,
  toolBackupDefault: '',
  toolBackupLegacy: [],
  toolBackupLegacyInplace: [],
  loading: false,
  error: null,
  background: loadBackground(),
  themeTransition: loadThemeTransition(),
  showFps: loadShowFps(),
  uiScale: loadUiScale(),
  selectedPack: null,
  contextMenu: null,
  packContextMenu: null,
  deleteConfirmMod: null,
  backendConnected: false,
  retryCount: 0,
  gpuAccelerationDisabled: false,
  gpuAccelerationLoading: false,
  gameState: 'idle',
  gamePid: null,
  gameStateSince: null,
  gameLaunchMethod: null,
  serverFavorites: [],
  pendingAddonlistChanges: [],
  pendingReapply: false,
  applyingPrefs: false,
  modsDirty: false,
  coverageRoster: [],
  customTags: [],
  uiFontKey: loadUiFontKey(),
  diagnoseReport: null,
  diagnoseLoading: false,
  dxvkInfo: null,
  eightPlayersInfo: null,
  l4nInfo: null,
  
  exportLogs: async () => {
    // 1) 后端在线时优先走后端 API（含 mods 快照等更完整信息）
    let backendExported = false;
    try {
      const res = await fetch(`${API_BASE}/api/logs/export`);
      if (res.ok) {
        // Download the zip file
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        // Extract filename from Content-Disposition header, or use default
        const cdHeader = res.headers.get('Content-Disposition');
        let filename = `L4Director_logs.zip`;
        if (cdHeader) {
          const match = cdHeader.match(/filename\*?=UTF-8''([^;\s]+)/i);
          if (match) {
            filename = decodeURIComponent(match[1]);
          }
        }
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        URL.revokeObjectURL(url);
        backendExported = true;
      }
    } catch { /* 后端不可用，走下面的本地导出 */ }

    if (!backendExported) {
      // 2) 后端连不上/导出失败时，回退到主进程本地导出（收集本地日志，不依赖后端）
      const api = (window as any).electronAPI as any;
      if (api && typeof api.exportLogs === 'function') {
        try {
          const r = await api.exportLogs();
          if (r && r.canceled) return; // 用户取消，不算错误
          if (r && r.ok) return;
          set({ error: '导出日志失败: ' + ((r && r.error) || '未知错误') });
        } catch (e) {
          set({ error: '导出日志失败: ' + String(e) });
        }
        return;
      }
      set({ error: '导出日志失败: 无法连接到后端服务' });
    }
  },

  checkBackendConnection: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/health`);
      if (res.ok) {
        const data = await res.json();
        if (data.status === 'ok') {
          // 只有状态真的变化时才 set，避免每次轮询都触发整树重渲染
          if (!get().backendConnected || get().retryCount !== 0) {
            set({ backendConnected: true, retryCount: 0 });
          }
          return;
        }
      }
    } catch {
      // 连接失败按“未连接”处理（冷启动阶段后端可能还没起来）
    }
    // 未连接：累计失败次数（用于提示文案与错误提示的轮询退避）
    // 同时中止正在进行的扫描：连接都没了，流式请求不可能再有数据回来，
    // 否则「正在扫描 Mod」会永久停留（切到别的页面就会弹出这个横幅）
    if (get().scanning) abortScan();
    set((state) => ({
      backendConnected: false,
      retryCount: state.retryCount + 1,
    }));
  },
  
  setBackendConnected: (connected: boolean) => {
    set({ backendConnected: connected, retryCount: connected ? 0 : get().retryCount + 1 });
  },

  fetchGpuAccelerationStatus: async () => {
    if (!(window as any).electronAPI?.getGpuAccelerationStatus) return;
    set({ gpuAccelerationLoading: true });
    try {
      const status = await (window as any).electronAPI.getGpuAccelerationStatus();
      set({ gpuAccelerationDisabled: status.gpuAccelerationDisabled, gpuAccelerationLoading: false });
    } catch (e) {
      console.error('Failed to fetch GPU acceleration status:', e);
      set({ gpuAccelerationLoading: false });
    }
  },

  toggleGpuAcceleration: async () => {
    if (!(window as any).electronAPI?.setGpuAcceleration) return;
    const current = get().gpuAccelerationDisabled;
    const newValue = !current;
    set({ gpuAccelerationDisabled: newValue, gpuAccelerationLoading: true });
    try {
      const result = await (window as any).electronAPI.setGpuAcceleration(newValue);
      if (!result.success) {
        // Revert on failure
        set({ gpuAccelerationDisabled: current });
        console.error('Failed to toggle GPU acceleration:', result.error);
      }
      set({ gpuAccelerationLoading: false });
    } catch (e) {
      set({ gpuAccelerationDisabled: current, gpuAccelerationLoading: false });
      console.error('Failed to toggle GPU acceleration:', e);
    }
  },

  setPage: (page) => set({ currentPage: page }),
  clearError: () => set({ error: null }),
  toggleTheme: () =>
    set((state) => {
      const next = state.theme === 'light' ? 'dark' : 'light';
      saveTheme(next);
      // 不透明窗口的底色要跟着主题走：否则切到日间后窗口边缘仍是深色，
      // 又变成「显示的边界和窗口边界不一致」的观感。
      (window as any).electronAPI?.setWindowTheme?.(next);
      return { theme: next };
    }),
  // 换主题色：立刻写 CSS 变量（皮肤整体跟着变），并记住选择
  setAccentColor: (color) =>
    set((state) => {
      const hex = normalizeHex(color) || DEFAULT_ACCENT;
      saveAccent(hex);
      applyAccent(hex, state.theme);
      return { accentColor: hex };
    }),
  setMaximized: (value) => set({ isMaximized: value }),

  launchGame: async () => {
    const state = get();

    // 正在启动：忽略重复点击，只给个提示，避免连点拉起多个启动请求
    if (state.gameState === 'launching') {
      showToast('游戏正在启动中，请稍候…', 'info');
      return true;
    }
    // 已经在游戏中：同样不重复启动（后端也会拦一层）
    if (state.gameState === 'running') {
      showToast('游戏已经在运行中啦', 'info');
      return true;
    }

    // 点击立刻进入「正在启动」：按钮马上开始播放动画，不等网络往返，
    // 否则后端在写 addonlist.txt / 查 Steam 路径时按钮会「毫无反应」。
    set({
      gameState: 'launching',
      gamePid: null,
      gameStateSince: Date.now(),
      gameLaunchMethod: null,
    });
    gameMissCount = 0;
    scheduleGamePoll(); // 立刻切到 1.2s 的快轮询，尽快确认游戏是否真的起来了

    try {
      const res = await fetch(`${API_BASE}/api/game/launch`, { method: 'POST' });
      const data = await res.json().catch(() => ({} as any));

      if (res.ok) {
        set({ gameLaunchMethod: typeof data.method === 'string' ? data.method : null });
        showToast(`${data.message || '游戏已启动'}`, 'success');
        return true;
      }

      // 失败（例如没配置 Addons 目录）：退回 idle，让按钮恢复可点
      set({ gameState: 'idle', gamePid: null, gameStateSince: null, gameLaunchMethod: null });
      const detail = (data && data.detail) || '启动游戏失败';
      console.error('Launch game error:', detail);
      showToast(`${detail}`, 'error');
      return false;
    } catch (e) {
      set({ gameState: 'idle', gamePid: null, gameStateSince: null, gameLaunchMethod: null });
      console.error('Launch game error:', e);
      showToast('启动游戏失败：无法连接到后端服务', 'error');
      return false;
    }
  },

  refreshGameStatus: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/game/status`);
      if (!res.ok) return;
      const data = await res.json().catch(() => null);
      if (!data) return;

      const running = Boolean(data.running);
      const pid = typeof data.pid === 'number' ? data.pid : null;
      // 后端在「游戏运行期间软件里改过启停、游戏刚退出」时，会把软件设置重新写回
      // addonlist.txt（否则会被游戏内存里的旧状态覆盖）。这里给出明确反馈。
      const reapplied = typeof data.reapplied === 'number' ? data.reapplied : null;
      if (reapplied !== null && reapplied > 0) {
        showToast(`游戏已退出：已按软件设置重新应用 ${reapplied} 个 Mod 的启停`, 'success');
      }
      // 游戏运行期间改过启停（后端标记未消费）→ 界面要提示「退出游戏后才会生效」
      const pendingReapply = Boolean(data.pending_reapply);
      if (get().pendingReapply !== pendingReapply) set({ pendingReapply });
      const state = get();

      if (running) {
        gameMissCount = 0;
        // 只有状态真的变化时才 set，避免每次轮询都触发重渲染
        if (state.gameState !== 'running' || state.gamePid !== pid) {
          set({ gameState: 'running', gamePid: pid, gameStateSince: Date.now() });
        }
        return;
      }

      // 未检测到进程
      if (state.gameState === 'idle') return;

      if (state.gameState === 'launching') {
        // 还没起来：超时后放弃等待，避免按钮永远停在「正在启动」
        if (state.gameStateSince && Date.now() - state.gameStateSince > GAME_LAUNCH_TIMEOUT_MS) {
          set({ gameState: 'idle', gamePid: null, gameStateSince: null, gameLaunchMethod: null });
          showToast('等待游戏启动超时，请检查 Steam 是否正常弹出了启动提示', 'warning');
        }
        return;
      }

      // running -> idle：需要连续两次确认，防止偶发的检测失败让按钮闪回「启动游戏」
      gameMissCount += 1;
      if (gameMissCount >= GAME_EXIT_CONFIRMATIONS) {
        gameMissCount = 0;
        set({ gameState: 'idle', gamePid: null, gameStateSince: null, gameLaunchMethod: null });
        showToast('游戏已退出', 'info');
        // 用户很可能刚在游戏里（Add-ons 菜单）启用了/禁用了 Mod：游戏退出时会把改动写回
        // addonlist.txt。稍等一下（Steam 云同步可能还在写文件）再检测一次，检测到就弹窗
        // 询问「是否同步」，由用户决定（不会自动改动任何一边的设置）。
        window.setTimeout(() => { get().checkAddonlistChanges(); }, 1500);
      }
    } catch {
      // 后端不可用：保持当前状态不动（避免误报「游戏已退出」）
    }
  },

  ensureGameStatusPolling: () => {
    // 幂等：scheduleGamePoll 内部会先清掉旧定时器，重复调用不会产生多个循环
    scheduleGamePoll();
  },

  fetchServerFavorites: async () => {
    try {
      const res = await fetchWithTimeout(`${API_BASE}/api/servers`, {}, 8000);
      if (!res.ok) return;
      const data = await res.json().catch(() => null);
      const servers = data && Array.isArray(data.servers) ? data.servers : [];
      set({ serverFavorites: servers as ServerFavorite[] });
    } catch {
      // 后端不可用时静默：面板显示「暂无数据」即可
    }
  },

  addServerFavorite: async (name, address) => {
    try {
      const res = await fetchWithTimeout(`${API_BASE}/api/servers`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, address }),
      }, 8000);
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        showToast(data.detail || '收藏服务器失败', 'error');
        return false;
      }
      if (data.server) {
        set((state) => ({ serverFavorites: [...state.serverFavorites, data.server as ServerFavorite] }));
      } else {
        await get().fetchServerFavorites();
      }
      return true;
    } catch {
      showToast('收藏服务器失败：无法连接到后端服务', 'error');
      return false;
    }
  },

  removeServerFavorite: async (serverId) => {
    try {
      const res = await fetchWithTimeout(`${API_BASE}/api/servers/${encodeURIComponent(serverId)}`, {
        method: 'DELETE',
      }, 8000);
      if (!res.ok) {
        const data = await res.json().catch(() => ({} as any));
        showToast(data.detail || '删除失败', 'error');
        return false;
      }
      set((state) => ({ serverFavorites: state.serverFavorites.filter((s) => s.id !== serverId) }));
      return true;
    } catch {
      showToast('删除失败：无法连接到后端服务', 'error');
      return false;
    }
  },

  clearServerFavorites: async () => {
    try {
      const res = await fetchWithTimeout(`${API_BASE}/api/servers`, {
        method: 'DELETE',
      }, 8000);
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        showToast(data.detail || '清空失败', 'error');
        return 0;
      }
      const n = typeof data.removed === 'number' ? data.removed : 0;
      set({ serverFavorites: [] });
      return n;
    } catch {
      showToast('清空失败：无法连接到后端服务', 'error');
      return 0;
    }
  },

  joinServer: async (address) => {
    try {
      const res = await fetchWithTimeout(`${API_BASE}/api/servers/join`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ address }),
      }, 8000);
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        showToast(data.detail || '加入服务器失败', 'error');
        return null;
      }
      const url = typeof data.connect_url === 'string' ? data.connect_url : '';
      if (!url) {
        showToast('后端未返回可用的连接地址', 'error');
        return null;
      }
      // 用系统协议处理器打开 steam://connect 深链（渲染进程 fetch 无法触发系统协议）
      const api = (window as any).electronAPI;
      if (api && typeof api.openExternal === 'function') {
        await api.openExternal(url);
      }
      return url;
    } catch {
      showToast('加入服务器失败：无法连接到后端服务', 'error');
      return null;
    }
  },

  queryServer: async (address) => {
    try {
      const res = await fetchWithTimeout(`${API_BASE}/api/servers/query`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ address }),
      }, 6000);
      return (await res.json().catch(() => ({} as any))) as ServerQueryResult;
    } catch {
      return { ok: false, error: '无法连接到后端服务' };
    }
  },

  refreshServerFavorite: async (serverId) => {
    try {
      const res = await fetchWithTimeout(`${API_BASE}/api/servers/${encodeURIComponent(serverId)}/refresh`, {
        method: 'POST',
      }, 6000);
      const data = (await res.json().catch(() => ({} as any))) as ServerQueryResult;
      if (data.ok) {
        set((state) => ({
          serverFavorites: state.serverFavorites.map((s) =>
            s.id === serverId
              ? { ...s, server_name: data.name, map: data.map, players: data.players, max_players: data.max_players, ping_ms: data.ping_ms }
              : s,
          ),
        }));
      }
      return data;
    } catch {
      return { ok: false, error: '无法连接到后端服务' };
    }
  },

  fetchServerHistory: async () => {
    try {
      const res = await fetchWithTimeout(`${API_BASE}/api/servers/history`, {}, 8000);
      if (!res.ok) return [];
      const data = await res.json().catch(() => ({} as any));
      return (Array.isArray(data.servers) ? data.servers : []) as ServerHistoryEntry[];
    } catch {
      return [];
    }
  },

  importServerHistory: async (options) => {
    try {
      const body: Record<string, unknown> = {};
      if (options?.addresses) body.addresses = options.addresses;
      else if (options?.limit) body.limit = options.limit;
      const res = await fetchWithTimeout(`${API_BASE}/api/servers/import-history`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      }, 10000);
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        showToast(data.detail || '导入失败', 'error');
        return 0;
      }
      const n = typeof data.imported === 'number' ? data.imported : 0;
      await get().fetchServerFavorites();
      return n;
    } catch {
      showToast('导入失败：无法连接到后端服务', 'error');
      return 0;
    }
  },

  queryServerBatch: async (addresses) => {
    try {
      const res = await fetchWithTimeout(`${API_BASE}/api/servers/query-batch`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ addresses }),
      }, 10000);
      if (!res.ok) return {};
      const data = await res.json().catch(() => ({} as any));
      return (data.servers && typeof data.servers === 'object' ? data.servers : {}) as Record<string, ServerQueryResult>;
    } catch {
      return {};
    }
  },

  clearServerHistory: async () => {
    try {
      const res = await fetchWithTimeout(`${API_BASE}/api/servers/history`, {
        method: 'DELETE',
      }, 8000);
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        showToast(data.detail || '清空历史失败', 'error');
        return 0;
      }
      return typeof data.cleared === 'number' ? data.cleared : 0;
    } catch {
      showToast('清空历史失败：无法连接到后端服务', 'error');
      return 0;
    }
  },

  setBackground: (partial) => {
    let saved = true;
    set((state) => {
      const updated = { ...state.background, ...partial };
      saved = saveBackground(updated);
      return { background: updated };
    });
    return saved;
  },

  /**
   * 老版本把用户选择的原图（可能几千万像素）直接存进了 localStorage，
   * 会导致解码内存暴涨、GPU 纹理超限而卡顿；这里在启动时做一次性压缩迁移。
   */
  ensureBackgroundOptimized: async () => {
    const current = get().background.imagePath;
    if (!current) return;
    // 标记位用于避免重复处理；但若存的仍是"重图"（例如旧版本又写入过一次大图），
    // 也要重新压缩一次
    if (isBackgroundOptimized() && current.length <= BACKGROUND_HEAVY_CHARS) return;
    try {
      const optimized = await optimizeBackgroundImage(current);
      if (optimized !== current) {
        get().setBackground({ imagePath: optimized });
        console.info('[store] 背景图已压缩优化，体积:', current.length, '->', optimized.length);
      }
    } catch (e) {
      console.warn('[store] 背景图优化失败，保留原图:', e);
    } finally {
      // 无论成功与否都标记，避免每次启动重复处理
      markBackgroundOptimized();
    }
  },

  toggleThemeTransition: () => {
    set((state) => {
      const newVal = !state.themeTransition;
      saveThemeTransition(newVal);
      return { themeTransition: newVal };
    });
  },

  toggleFps: () => {
    set((state) => {
      const newVal = !state.showFps;
      saveShowFps(newVal);
      return { showFps: newVal };
    });
  },

  setUiScale: async (scale: number) => {
    const next = clampUiScale(scale);
    const prev = get().uiScale;
    set({ uiScale: next });
    saveUiScale(next);

    const api = (window as any).electronAPI;
    if (!api?.setUiScale) {
      // 浏览器里调试（没有 Electron 桥）：退回 CSS zoom，同样能放大且重新光栅化
      document.documentElement.style.zoom = String(next);
      return;
    }
    try {
      const result = await api.setUiScale(next);
      if (result && result.success === false) {
        set({ uiScale: prev });
        saveUiScale(prev);
        showToast('界面缩放设置失败，已恢复原值', 'error');
        return;
      }
      // 以主进程实际生效的值（做了边界收敛）为准
      const applied = clampUiScale(Number(result?.scale ?? next));
      if (applied !== next) {
        set({ uiScale: applied });
        saveUiScale(applied);
      }
      showToast(`界面缩放已设为 ${Math.round(applied * 100)}%`, 'success');
    } catch (e) {
      console.error('setUiScale error:', e);
      set({ uiScale: prev });
      saveUiScale(prev);
      showToast('界面缩放设置失败', 'error');
    }
  },

  fetchUiScale: async () => {
    const api = (window as any).electronAPI;
    // 主进程在窗口创建时就按配置文件设置了 zoom factor，因此这里的返回值才是权威值
    // （localStorage 只用于首屏渲染前的兜底展示）
    if (!api?.getUiScale) {
      document.documentElement.style.zoom = String(get().uiScale);
      return;
    }
    try {
      const result = await api.getUiScale();
      const scale = clampUiScale(Number(result?.scale));
      saveUiScale(scale);
      if (scale !== get().uiScale) set({ uiScale: scale });
    } catch (e) {
      console.error('fetchUiScale error:', e);
    }
  },

  applyModPrefsToGame: async () => {
    if (get().applyingPrefs) return;
    const running = get().gameState === 'running';
    set({ applyingPrefs: true });
    try {
      const res = await fetch(`${API_BASE}/api/mods/apply-prefs`, { method: 'POST' });
      if (!res.ok) {
        const detail = await res.json().catch(() => null);
        throw new Error((detail && detail.detail) || `HTTP ${res.status}`);
      }
      const data = await res.json().catch(() => ({} as any));
      const count = typeof data?.count === 'number' ? data.count : 0;
      if (running) {
        // 游戏已把 Add-ons 读进内存：需要在游戏里进一次「附加内容」菜单让它重读文件
        showToast(
          `已写入 addonlist.txt（${count} 项）：请在游戏里打开一次「附加内容」菜单让游戏重读（退出游戏后也会自动生效）`,
          'success'
        );
      } else {
        showToast(`已应用：${count} 项设置已写入 addonlist.txt，下次启动游戏即生效`, 'success');
      }
      // 应用成功：清掉「未应用」标记（左下角按钮熄灭），并同步游戏状态
      set({ modsDirty: false });
      get().refreshGameStatus();
      get().fetchApplyState();
    } catch (e: any) {
      console.error('applyModPrefsToGame error:', e);
      showToast(`应用失败：${e?.message || '无法连接到后端服务'}`, 'error');
    } finally {
      set({ applyingPrefs: false });
    }
  },

  setUiFont: (key: string) => {
    saveUiFontKey(key);
    applyUiFont(key);
    set({ uiFontKey: key });
  },

  fetchApplyState: async () => {
    if (!get().backendConnected) return;
    try {
      const res = await fetchWithTimeout(`${API_BASE}/api/mods/apply-state`);
      if (!res.ok) return;
      const data = await res.json().catch(() => null);
      if (!data) return;
      const dirty = Boolean(data.dirty);
      if (get().modsDirty !== dirty) set({ modsDirty: dirty });
    } catch {
      // 后端不可用时保持现状：下次改动或刷新还会再拉
    }
  },

  fetchCoverageRoster: async () => {
    if (!get().backendConnected) return;
    try {
      const res = await fetchWithTimeout(`${API_BASE}/api/mods/coverage-roster`);
      if (!res.ok) return;
      const data = await res.json().catch(() => null);
      const families = (data?.families ?? []) as RosterFamily[];
      if (!Array.isArray(families) || families.length === 0) return;
      set({ coverageRoster: families });
    } catch {
      // 拉不到就退到「用已有 coverage 拼一份」的兜底（见 CoverageBoard）
    }
  },

  setModTags: async (modName: string, tags: string[] | null) => {
    try {
      const encoded = encodeURIComponent(modName);
      const res = await fetch(`${API_BASE}/api/mods/${encoded}/tags`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ tags }),
      });
      if (!res.ok) {
        const detail = await res.json().catch(() => null);
        throw new Error((detail && detail.detail) || `HTTP ${res.status}`);
      }
      const data = await res.json().catch(() => ({} as any));
      const newTags: string[] = Array.isArray(data?.tags) ? data.tags : [];
      const manual = Boolean(data?.manual);
      // 局部更新这张卡片（不触发全量扫描）
      const key = normalizeModKey(modName);
      set((state) => ({
        mods: state.mods.map((m) =>
          normalizeModKey(m.name) === key
            ? { ...m, tags: newTags, tags_manual: manual }
            : m
        ),
      }));
      if (tags === null) {
        showToast('已恢复为自动检测的分类', 'info');
      } else if (newTags.length === 0) {
        showToast('已清空该 Mod 的分类标签', 'info');
      } else {
        showToast(`分类已更新：${newTags.join(' / ')}`, 'success');
      }
    } catch (e: any) {
      console.error('setModTags error:', e);
      showToast(`分类修改失败：${e?.message || '无法连接到后端服务'}`, 'error');
    }
  },

  fetchCustomTags: async () => {
    if (!get().backendConnected) return;
    try {
      const res = await fetchWithTimeout(`${API_BASE}/api/custom-tags`);
      if (!res.ok) return;
      const data = await res.json().catch(() => null);
      const tags = data?.tags;
      set({ customTags: Array.isArray(tags) ? tags.map(String) : [] });
    } catch {
      // 后端不可用就保持现状：标签池是锦上添花，不该挡住列表加载
    }
  },

  createCustomTag: async (name: string) => {
    const trimmed = name.trim();
    if (!trimmed) return null;
    try {
      const res = await fetch(`${API_BASE}/api/custom-tags`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: trimmed }),
      });
      if (!res.ok) {
        const detail = await res.json().catch(() => null);
        throw new Error((detail && detail.detail) || `HTTP ${res.status}`);
      }
      const data = await res.json().catch(() => ({} as any));
      const tags: string[] = Array.isArray(data?.tags) ? data.tags.map(String) : [];
      set({ customTags: tags });
      // 后端会把名字 trim 一遍；以它返回的为准，避免「结尾多个空格」打不上勾
      return typeof data?.name === 'string' ? data.name : trimmed;
    } catch (e: any) {
      showToast(`新建标签失败：${e?.message || '无法连接到后端服务'}`, 'error');
      return null;
    }
  },

  deleteCustomTag: async (name: string) => {
    try {
      const res = await fetch(`${API_BASE}/api/custom-tags/${encodeURIComponent(name)}`, {
        method: 'DELETE',
      });
      if (!res.ok) {
        const detail = await res.json().catch(() => null);
        throw new Error((detail && detail.detail) || `HTTP ${res.status}`);
      }
      const data = await res.json().catch(() => ({} as any));
      const tags: string[] = Array.isArray(data?.tags) ? data.tags.map(String) : [];
      // 本地同步摘掉：卡片上的这个标签也要一起消失，不能等下次扫描
      set((state) => ({
        customTags: tags,
        mods: state.mods.map((m) =>
          m.tags?.includes(name)
            ? { ...m, tags: m.tags.filter((t) => t !== name) }
            : m
        ),
      }));
      const touched = Number(data?.updated_mods) || 0;
      showToast(
        touched > 0
          ? `已删除标签「${name}」，并从 ${touched} 个 Mod 上摘掉（自动分类刷新后恢复）`
          : `已删除标签「${name}」`,
        'info'
      );
    } catch (e: any) {
      showToast(`删除标签失败：${e?.message || '无法连接到后端服务'}`, 'error');
    }
  },

  fetchMods: async () => {
    // 后端未连接时先不加载；等连接上后再由 App 触发
    if (!get().backendConnected) return;
    // 避免并发重复拉取；但上一次扫描若已经僵死（长时间收不到数据），允许抢占重试
    if (get().scanning) {
      if (scanLastActivity && performance.now() - scanLastActivity < SCAN_IDLE_TIMEOUT_MS) {
        // 扫描正在正常进行：记下这次刷新请求，等扫描结束后自动补一次。
        // 直接 return 会让「扫描期间用户点的启用/禁用」在界面上不体现出来。
        pendingModsRefresh = true;
        return;
      }
      abortScan();
    }

    const runId = ++scanRunId;
    const controller = new AbortController();
    scanAbort = controller;
    scanLastActivity = performance.now();

    // 空闲看门狗：流式接口正常会持续推送；长时间毫无动静说明连接已僵死，
    // 主动中止（由 finally 复位 scanning），避免「正在扫描 Mod」永久停留
    const watchdog = setInterval(() => {
      if (performance.now() - scanLastActivity > SCAN_IDLE_TIMEOUT_MS) {
        controller.abort();
      }
    }, 2000);

    set({ scanning: true, scanProgress: { done: get().mods.length, total: null }, error: null });
    const perfStart = performance.now();
    let perfFirstReported = false;
    const reportPerf = (name: string, extra: Record<string, any> = {}) => {
      (window as any).electronAPI?.reportPerf?.(name, {
        elapsed: Math.round(performance.now()),
        ...extra,
      });
    };
    try {
      const res = await fetch(`${API_BASE}/api/mods/stream`, { signal: controller.signal });
      if (!res.ok || !res.body) {
        // 旧后端或无流支持时回退到一次性接口
        const data = await res.json();
        set({ mods: (data && data.mods) || [], error: null });
        if (!startupScanPerfReported) {
          startupScanPerfReported = true;
          reportPerf('first-mod', { fallback: true, renderer_first_mod_ms: Math.round(performance.now() - perfStart) });
          reportPerf('scan-done', { fallback: true, count: (data && data.mods)?.length ?? 0 });
        }
        return;
      }

      // 非首次刷新时保留已有数据，避免界面闪空；逐块批量更新，实现“收一个显示一个”
      // 且不会每次事件都整表重渲。
      // 键用**路径**而不是文件名：addons 根目录与 workshop 下可能各有一份同名 vpk
      //（同一个 Mod 既订阅了工坊、又被手动拖进来），用文件名当键会让两条互相覆盖，
      // 一次流式刷新后只剩一条，而静默刷新（/api/mods 数组）又变回两条。
      const modsMap = new Map<string, ModData>();
      if (get().mods.length > 0) {
        for (const m of get().mods) modsMap.set(modKey(m), m);
      }
      const streamSeen = new Set<string>();

      // 扫描流节流：以前每收到一个网络 chunk 就整页 set 一次，300 个 Mod、几十个
      // chunk 时等于「chunk 数 × 卡片数」的重渲染，是「我的 Mod 页比工坊页卡」的
      // 主因之一。这里把进度/列表刷新合并到约 12fps；循环结束后的 set 会补一次
      // 完整结果，不会丢数据，只是中间帧更稀疏。
      const SCAN_FLUSH_MS = 90;
      let lastScanFlush = 0;

      let total: number | null = null;
      let backendDone: Record<string, any> | null = null;
      const reader = res.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let buffer = '';

      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        scanLastActivity = performance.now();
        buffer += decoder.decode(value, { stream: true });

        let changed = false;
        let conflictsChanged = false;
        let nl = buffer.indexOf('\n');
        while (nl >= 0) {
          const line = buffer.slice(0, nl).trim();
          buffer = buffer.slice(nl + 1);
          if (!line) continue;
          try {
            const evt = JSON.parse(line);
            if (evt.type === 'meta') {
              total = evt.total ?? total;
            } else if (evt.type === 'done') {
              backendDone = evt;
            } else if (evt.type === 'mod') {
              const m = evt.mod as ModData;
              if (m && m.name) {
                modsMap.set(modKey(m), m);
                streamSeen.add(modKey(m));
                changed = true;
                if (!perfFirstReported) {
                  perfFirstReported = true;
                  reportPerf('first-mod', {
                    renderer_first_mod_ms: Math.round(performance.now() - perfStart),
                  });
                }
              }
            } else if (evt.type === 'conflict' && evt.name && Array.isArray(evt.conflicts)) {
              const cur = modsMap.get(evt.name);
              if (cur) {
                cur.conflicts = evt.conflicts;
                if (Array.isArray(evt.conflict_details)) cur.conflict_details = evt.conflict_details;
                if (Array.isArray(evt.conflict_hints)) cur.conflict_hints = evt.conflict_hints;
                if (evt.role) cur.role = evt.role;
                if (Array.isArray(evt.role_tags)) cur.role_tags = evt.role_tags;
              }
              conflictsChanged = true;
            } else if (evt.type === 'duplicates' && evt.items) {
              // 重复安装只能等全部包解析完才能判定，后端单独补一条事件。
              // 键是文件路径（同名文件可能有两份，文件名不唯一）。
              for (const [key, refs] of Object.entries(evt.items as Record<string, DuplicateRef[]>)) {
                const target = modsMap.get(key);
                if (!target) continue;
                target.duplicates = refs;
                target.duplicate_kind = refs.some((r) => r.kind === 'content') ? 'content' : 'version';
                conflictsChanged = true;
              }
            }
          } catch { /* 跳过异常/半行 */ }
          nl = buffer.indexOf('\n');
        }

        // 进度与列表渐进更新，但按 SCAN_FLUSH_MS 节流（见上方说明）；
        // 最终完整结果由循环结束后的 set 保证。
        if (changed || conflictsChanged || total != null) {
          const now = performance.now();
          if (now - lastScanFlush >= SCAN_FLUSH_MS) {
            lastScanFlush = now;
            set({
              mods: Array.from(modsMap.values()),
              scanProgress: { done: streamSeen.size, total },
            });
          }
        }
      }

      // 清理已从磁盘删除的 mod（本次流中未出现的旧条目）
      if (streamSeen.size > 0) {
        for (const key of Array.from(modsMap.keys())) {
          if (!streamSeen.has(key)) modsMap.delete(key);
        }
      }

      set({ mods: Array.from(modsMap.values()), error: null });

      // 上报「扫描完成」耗时（含后端自己的统计），作为加载速度基准的最终里程碑
      if (!startupScanPerfReported) {
        startupScanPerfReported = true;
        reportPerf('scan-done', {
          count: modsMap.size,
          backend_mode: backendDone?.cached ? 'cached' : 'full',
          backend_elapsed_ms: backendDone?.elapsed_ms ?? null,
          backend_first_mod_ms: backendDone?.first_mod_ms ?? null,
          renderer_total_ms: Math.round(performance.now() - perfStart),
        });
      }
    } catch (e) {
      // 看门狗超时或后端端口切换导致的中止不算错误，不必打扰用户
      if (!controller.signal.aborted) {
        console.error('fetchMods error:', e);
        set({ error: '无法连接到后端服务' });
      }
    } finally {
      clearInterval(watchdog);
      if (scanAbort === controller) scanAbort = null;
      // 只有仍是本轮扫描时才复位，避免过期请求把新一轮扫描的状态清掉
      if (runId === scanRunId) {
        set({ scanning: false, scanProgress: null });
        if (pendingModsRefresh) {
          pendingModsRefresh = false;
          setTimeout(() => { get().fetchMods(); }, 0);
        }
        // 每次扫描结束后顺手检测一次「游戏内更改」：覆盖「软件一直开着、用户在游戏里
        // 改完退出」「Steam 云把文件同步回来」等场景（已有的弹窗不会被重复弹出）。
        get().checkAddonlistChanges();
      }
    }
  },

  // 批量启用/禁用之后必须能立刻看到结果：这里先中止可能残留的扫描（否则 fetchMods
  // 会被并发保护直接跳过），再重新拉取一次。
  refreshModsNow: async () => {
    abortScan();
    await get().fetchMods();
  },

  // 静默刷新：一次性接口，只替换 mods 数据，不碰 scanning/进度。
  // 用于「启用/禁用之后同步冲突状态」——不会有扫描横幅，也不会阻塞按钮。
  // 带超时：后端若卡住，不能让这条连接永远挂着（见 fetchWithTimeout 的说明）。
  fetchModsSilently: async () => {
    const seq = ++silentFetchSeq;
    try {
      const res = await fetchWithTimeout(`${API_BASE}/api/mods`);
      if (!res.ok) return;
      const data = await res.json();
      // 期间又发起了新的静默刷新 → 丢弃这次过期响应，避免把界面刷回旧状态
      if (seq !== silentFetchSeq) return;
      if (data && Array.isArray(data.mods)) {
        set({ mods: data.mods });
      }
    } catch {
      // 静默刷新失败无需打扰用户（下次扫描或手动刷新会纠正）
    }
  },

  // 检测游戏内改过的 Mod 启停：后端比对 addonlist.txt 的内容指纹（软件自己写的文件
  // 指纹一致 → 没有外部改动），有变更就弹窗询问用户，而不是自动覆盖任何一边的设置。
  checkAddonlistChanges: async () => {
    if (!get().backendConnected) return;
    // 注意：游戏运行中要不要弹「检测到游戏内已更改」由**后端**判断 ——
    // 只有「游戏运行中 + 用户在软件里刚改过启停」时才抑制（那种差异是游戏把它内存里的
    // 旧状态回写造成的，弹窗会诱导用户点「同步」把软件里的设置撤销）；
    // 用户在游戏「附加内容」菜单里自己改的，照常提示。
    try {
      const res = await fetchWithTimeout(`${API_BASE}/api/mods/addonlist-changes`);
      if (!res.ok) return;
      const data = await res.json().catch(() => null);
      const changes: AddonlistChange[] = Array.isArray(data?.changes) ? data.changes : [];
      const current = get().pendingAddonlistChanges;
      // 没有变化就不要重复 set：避免弹窗在用户操作过程中被无谓地重渲染
      if (changes.length === 0 && current.length === 0) return;
      set({ pendingAddonlistChanges: changes });
    } catch {
      // 后端不可用时静默：下次扫描或游戏退出时会再检测
    }
  },

  // 「Mod 文件在软件之外变化」的检测：后端 /api/mods/scan-status 会用
  // scan_manifest（每次扫描后写入）与当前磁盘做对比。
  // 命中变化 → 静默刷新列表：已取消订阅的 Mod 卡片会随之消失，
  // 新下载/新丢进来的 Mod 也会自动出现。
  checkModsChanges: async () => {
    const state = get();
    if (!state.backendConnected) return;
    // 窗口在后台时不必轮询：既没有观感收益，也只是白白唤醒磁盘
    if (typeof document !== 'undefined' && document.visibilityState !== 'visible') return;
    // 正在扫描时不要插队（扫描结束后会自然排到下一次轮询）
    if (state.scanning) return;
    try {
      const res = await fetchWithTimeout(`${API_BASE}/api/mods/scan-status`, {}, 10000);
      if (!res.ok) return;
      const data = await res.json().catch(() => null);
      if (!data || !data.changed) return;
      await get().fetchModsSilently();
    } catch {
      // 后端不可用或超时：下一次轮询再试
    }
  },

  ensureModsChangePolling: () => {
    // 幂等：scheduleModsChangePoll 内部会先清掉旧定时器，重复调用不会产生多个循环
    scheduleModsChangePoll();
    // 窗口从后台切回时立刻查一次：用户在 Steam 里取消订阅后切回软件，
    // 不用再等一个轮询周期；同时重置节奏，避免刚切回来又立刻轮询。
    if (!modsChangeVisibilityHooked && typeof document !== 'undefined') {
      modsChangeVisibilityHooked = true;
      document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'visible') {
          useStore.getState().checkModsChanges();
          scheduleModsChangePoll();
        }
      });
    }
  },

  applyAddonlistChanges: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/mods/addonlist-changes/apply`, { method: 'POST' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json().catch(() => ({} as any));
      set({ pendingAddonlistChanges: [] });
      const count = typeof data?.count === 'number' ? data.count : 0;
      showToast(`已同步游戏内的 ${count} 项 Mod 改动`, 'success');
      // 启用状态已经变了：静默刷新列表（不会有扫描横幅、不锁按钮）
      await get().fetchModsSilently();
    } catch (e) {
      console.error('applyAddonlistChanges error:', e);
      showToast('同步失败：无法连接到后端服务', 'error');
    }
  },

  dismissAddonlistChanges: async () => {
    set({ pendingAddonlistChanges: [] });
    try {
      await fetch(`${API_BASE}/api/mods/addonlist-changes/dismiss`, { method: 'POST' });
      showToast('已忽略游戏内的改动：保持软件里的设置，并已写回 addonlist.txt', 'info');
    } catch {
      // 忽略失败也不打扰用户：下次扫描会重新检测出来
    }
  },

  fetchStatus: async () => {
    try {
      const res = await fetchWithTimeout(`${API_BASE}/api/status`);
      const data = await res.json();
      set({ status: data, error: null });
      // 配置文件曾经损坏并被隔离留档：提示一次（按备份路径去重，避免每次启动都弹）
      const recovery = data?.data_recovery;
      if (recovery?.backup) {
        try {
          const seenKey = 'l4d2-data-recovery-seen';
          if (localStorage.getItem(seenKey) !== recovery.backup) {
            localStorage.setItem(seenKey, recovery.backup);
            showToast(`配置文件损坏，已按默认设置启动。原文件备份在：${recovery.backup}`, 'error');
          }
        } catch {
          // localStorage 不可用时宁可不提示，也不要每次刷新都弹
        }
      }
    } catch (e) {
      set({ error: '无法连接到后端服务' });
    }
  },

  // ===== v1.4.0「Mod 体检」=====
  runDiagnose: async (silent = false) => {
    if (!silent) set({ diagnoseLoading: true });
    try {
      const res = await fetch(`${getApiBase()}/api/diagnose/report`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = (await res.json()) as DiagnoseReport;
      // 成功：整份替换。后端每次都会重新算，直接以最新为准。
      set({ diagnoseReport: data, diagnoseLoading: false });
    } catch (e) {
      // 失败：保留旧报告（diagnoseReport 不动），只关掉 loading 并提示（静默轮询不打扰）。
      set({ diagnoseLoading: false });
      if (!silent) {
        showToast('刷新失败：' + ((e as Error)?.message || '无法连接到后端服务'), 'error');
      }
    }
  },

  fixIssue: async (issue: DiagnoseIssue) => {
    const fix = issue.fix;
    if (!fix) return; // 手动处理项：不提供一键修复
    try {
      if (fix.action === 'disable') {
        // 用批量「显式置禁用」（applyModMix → 后端 set_mods_states 一次写盘）。
        // 不用 toggleMod：toggle 是「翻转状态」，若目标已被禁用（多个问题命中同一 Mod、
        // 或 fixAllSafe 顺序处理时）会被重新启用，反而帮了倒忙。
        const r = await get().applyModMix([], fix.targets);
        if (r === null) throw new Error('禁用失败');
      } else if (fix.action === 'addoninfo') {
        for (const target of fix.targets) {
          await get().addAddoninfo(target);
        }
      } else if (fix.action === 'clean_orphans') {
        const res = await fetch(`${getApiBase()}/api/mods/addonlist-clean-orphans`, {
          method: 'POST',
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
      } else if (fix.action === 'apply_addonlist_changes') {
        const res = await fetch(`${getApiBase()}/api/mods/addonlist-changes/apply`, {
          method: 'POST',
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
      } else {
        // 未知动作按手动处理，直接返回（不误报成功）
        return;
      }

      // 修完之后重新体检 + 刷新列表，让界面与新状态对齐
      await get().runDiagnose();
      await get().fetchMods();
      showToast(`已处理：${issue.title}`, 'success');
    } catch (e) {
      showToast('修复失败：' + ((e as Error)?.message || '无法连接到后端服务'), 'error');
    }
  },

  fixAllSafe: async () => {
    const report = get().diagnoseReport;
    if (!report) return;
    const safeIssues = report.issues.filter((i) => i.fix && i.fix.safety === 'safe');
    let done = 0;
    // 顺序执行：避免多个修复同时改写 addonlist.txt / vpk 造成竞争
    for (const issue of safeIssues) {
      await get().fixIssue(issue);
      done += 1;
    }
    // fixIssue 每次都刷新了，这里再统一刷一次，保证结束后界面一定是最终态
    await get().runDiagnose();
    await get().fetchMods();
    showToast(`已处理 ${done} 个安全项`, 'success');
  },

  // ===== v1.4.0「工具 · DXVK」=====
  fetchDxvk: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/tools/dxvk`);
      if (!res.ok) return;
      set({ dxvkInfo: (await res.json()) as DxvkInfo });
    } catch {
      /* 工具页轮询失败静默：下一轮会重试 */
    }
  },
  installDxvk: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/tools/dxvk/install`, { method: 'POST' });
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        const msg = data?.detail || '安装失败';
        showToast(msg, 'error');
        return msg;
      }
      return null;
    } catch (e) {
      const msg = '无法连接到后端服务';
      showToast(msg, 'error');
      return msg;
    }
  },
  uninstallDxvk: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/tools/dxvk/uninstall`, { method: 'POST' });
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        const msg = data?.detail || '卸载失败';
        showToast(msg, 'error');
        return msg;
      }
      return null;
    } catch (e) {
      const msg = '无法连接到后端服务';
      showToast(msg, 'error');
      return msg;
    }
  },
  cancelDxvk: async () => {
    try {
      await fetch(`${API_BASE}/api/tools/dxvk/cancel`, { method: 'POST' });
    } catch {
      /* ignore */
    }
  },
  fetchDxvkVersions: async () => {
    try {
      // 打开下拉时才调用：force=1 让后端跳过 5 分钟缓存，保证看到的是最新版本
      const res = await fetch(`${API_BASE}/api/tools/dxvk/versions?force=1`);
      if (!res.ok) return;
      const data = await res.json();
      const current = get().dxvkInfo;
      if (current) {
        set({
          dxvkInfo: {
            ...current,
            versions: data.versions || [],
            versions_error: data.error ?? null,
            selected_version: current.selected_version || data.versions?.[0]?.version || null,
          },
        });
      }
    } catch {
      /* ignore */
    }
  },
  selectDxvkVersion: async (version: string) => {
    try {
      const res = await fetch(`${API_BASE}/api/tools/dxvk/select-version`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ version }),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({} as any));
        showToast(data?.detail || '切换版本失败', 'error');
        return;
      }
      const current = get().dxvkInfo;
      if (current) set({ dxvkInfo: { ...current, selected_version: version } });
    } catch {
      showToast('无法连接到后端服务', 'error');
    }
  },

  // ===== v1.4.0「工具 · 8 人插件」=====
  fetchEightPlayers: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/tools/eight-players`);
      if (!res.ok) return;
      set({ eightPlayersInfo: (await res.json()) as EightPlayersInfo });
    } catch {
      /* 轮询失败静默 */
    }
  },
  installEightPlayers: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/tools/eight-players/install`, { method: 'POST' });
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        const msg = data?.detail || '安装失败';
        showToast(msg, 'error');
        return msg;
      }
      return null;
    } catch {
      const msg = '无法连接到后端服务';
      showToast(msg, 'error');
      return msg;
    }
  },
  uninstallEightPlayers: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/tools/eight-players/uninstall`, { method: 'POST' });
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        const msg = data?.detail || '卸载失败';
        showToast(msg, 'error');
        return msg;
      }
      return null;
    } catch {
      const msg = '无法连接到后端服务';
      showToast(msg, 'error');
      return msg;
    }
  },
  cancelEightPlayers: async () => {
    try {
      await fetch(`${API_BASE}/api/tools/eight-players/cancel`, { method: 'POST' });
    } catch {
      /* ignore */
    }
  },
  fetchEightPlayersVersions: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/tools/eight-players/versions`);
      if (!res.ok) return;
      const data = await res.json();
      const current = get().eightPlayersInfo;
      if (current) {
        set({ eightPlayersInfo: { ...current, versions: data.versions || [], selected_version: data.versions?.[0]?.version || current.selected_version } });
      }
    } catch {
      /* ignore */
    }
  },
  selectEightPlayersVersion: async (version: string) => {
    try {
      const res = await fetch(`${API_BASE}/api/tools/eight-players/select-version`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ version }),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({} as any));
        showToast(data?.detail || '切换版本失败', 'error');
        return;
      }
      const current = get().eightPlayersInfo;
      if (current) set({ eightPlayersInfo: { ...current, selected_version: version } });
    } catch {
      showToast('无法连接到后端服务', 'error');
    }
  },
  switchEightPlayersSourcemod: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/tools/eight-players/switch-sourcemod`, { method: 'POST' });
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        const msg = data?.detail || '更换版本失败';
        showToast(msg, 'error');
        return msg;
      }
      return null;
    } catch {
      const msg = '无法连接到后端服务';
      showToast(msg, 'error');
      return msg;
    }
  },

  // ===== v1.4.0「工具 · L4N Mod」=====
  fetchL4n: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/tools/l4n`);
      if (!res.ok) return;
      set({ l4nInfo: (await res.json()) as L4nInfo });
    } catch {
      /* 轮询失败静默 */
    }
  },
  installL4n: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/tools/l4n/install`, { method: 'POST' });
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        const msg = data?.detail || '安装失败';
        showToast(msg, 'error');
        return msg;
      }
      return null;
    } catch {
      const msg = '无法连接到后端服务';
      showToast(msg, 'error');
      return msg;
    }
  },
  uninstallL4n: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/tools/l4n/uninstall`, { method: 'POST' });
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        const msg = data?.detail || '卸载失败';
        showToast(msg, 'error');
        return msg;
      }
      return null;
    } catch {
      const msg = '无法连接到后端服务';
      showToast(msg, 'error');
      return msg;
    }
  },
  cancelL4n: async () => {
    try {
      await fetch(`${API_BASE}/api/tools/l4n/cancel`, { method: 'POST' });
    } catch {
      /* ignore */
    }
  },

  fetchSettings: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/settings`);
      const data = await res.json();
      set({
        addonsPath: data.addons_path,
        launchOptions: typeof data.launch_options === 'string' ? data.launch_options : '',
        networkProxy: typeof data.network_proxy === 'string' ? data.network_proxy : '',
        error: null,
      });
      // 工具备份目录单独一个接口（含默认值 / 是否自定义 / 旧备份位置）
      try {
        const r2 = await fetch(`${API_BASE}/api/settings/tool-backup`);
        if (r2.ok) {
          const tb = await r2.json();
          set({
            toolBackupDir: typeof tb.tool_backup_dir === 'string' ? tb.tool_backup_dir : '',
            toolBackupIsCustom: !!tb.is_custom,
            toolBackupDefault: typeof tb.default_dir === 'string' ? tb.default_dir : '',
            toolBackupLegacy: Array.isArray(tb.legacy_dirs) ? tb.legacy_dirs : [],
            toolBackupLegacyInplace: Array.isArray(tb.legacy_inplace) ? tb.legacy_inplace : [],
          });
        }
      } catch {
        /* 备份目录信息拿不到不影响设置页其它部分 */
      }
    } catch (e) {
      set({ error: '无法连接到后端服务' });
    }
  },

  setAddonsPath: async (path: string) => {
    try {
      const res = await fetch(`${API_BASE}/api/settings/addons-path`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path }),
      });
      if (res.ok) {
        const data = await res.json();
        const count = typeof data.vpk_count === 'number' ? data.vpk_count : null;
        set({
          addonsPath: data.addons_path,
          // 路径合法但一个包都没有：多半是选错层级（选到 left4dead2 而不是 addons）。
          // 以前这里显示「已保存 ✓」就完事了，用户回到 Mod 页看到空白列表只会困惑。
          error: count === 0
            ? `目录已保存，但里面一个 .vpk 都没有（${data.addons_path}）。如果 Mod 不在这一层，请改选到真正的 addons 目录。`
            : null,
        });
        return true;
      }
      const errText = await res.text();
      console.error('[Store] Error response:', res.status, errText);
      let detail = '';
      try {
        detail = String(JSON.parse(errText)?.detail || '');
      } catch { /* 非 JSON 响应 */ }
      set({ error: detail || `保存 addons 路径失败（HTTP ${res.status}），请确认目录存在并且有访问权限` });
      return false;
    } catch (e) {
      console.error('[Store] Network error:', e);
      set({ error: '无法连接到后端服务' });
      return false;
    }
  },

  autoDetectPath: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/settings/auto-detect`, {
        method: 'POST',
      });
      if (res.ok) {
        const data = await res.json();
        const count = typeof data.vpk_count === 'number' ? data.vpk_count : null;
        set({
          addonsPath: data.addons_path,
          error: count === 0
            ? `已检测到目录，但里面没有 .vpk 文件（${data.addons_path}）`
            : null,
        });
        await get().refreshAll();
        return true;
      }
      let detail = '';
      try {
        detail = String((await res.json())?.detail || '');
      } catch { /* 忽略 */ }
      // 以前不管成没成功，设置页都显示「已保存 ✓」—— 检测失败时用户完全不知道。
      set({ error: detail || '自动检测失败：没有找到《求生之路 2》的 addons 目录' });
      return false;
    } catch (e) {
      set({ error: '自动检测失败：无法连接到后端服务' });
      return false;
    }
  },

  setLaunchOptions: async (options) => {
    try {
      const res = await fetch(`${API_BASE}/api/settings/launch-options`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ options }),
      });
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        showToast(data.detail || '保存启动参数失败', 'error');
        return false;
      }
      const saved = typeof data.launch_options === 'string' ? data.launch_options : options;
      set({ launchOptions: saved });
      return true;
    } catch {
      showToast('保存启动参数失败：无法连接到后端服务', 'error');
      return false;
    }
  },

  setToolBackupDir: async (path) => {
    try {
      const res = await fetch(`${API_BASE}/api/settings/tool-backup`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path }),
      });
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        showToast(data.detail || '保存备份目录失败', 'error');
        return false;
      }
      set({
        toolBackupDir: typeof data.root === 'string' ? data.root : path,
        toolBackupIsCustom: !!data.is_custom,
      });
      showToast('备份目录已保存', 'success');
      return true;
    } catch {
      showToast('保存备份目录失败：无法连接到后端服务', 'error');
      return false;
    }
  },

  migrateToolBackups: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/settings/tool-backup/migrate`, { method: 'POST' });
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        showToast(data.detail || '迁移备份失败', 'error');
        return false;
      }
      const moved = Array.isArray(data.moved) ? data.moved : [];
      const files = moved.reduce((n: number, m: any) => n + (m?.files || 0), 0);
      showToast(moved.length ? `已迁移 ${files} 个备份文件到统一目录` : '没有需要迁移的旧备份', 'success');
      await get().fetchSettings();
      return true;
    } catch {
      showToast('迁移备份失败：无法连接到后端服务', 'error');
      return false;
    }
  },

  cleanupLegacyInplace: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/settings/tool-backup/cleanup-inplace`, {
        method: 'POST',
      });
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        showToast(data.detail || '清理旧备份失败', 'error');
        return false;
      }
      const removed = Array.isArray(data.removed) ? data.removed : [];
      showToast(removed.length ? `已清理 ${removed.length} 个旧备份文件` : '没有需要清理的旧备份', 'success');
      await get().fetchSettings();
      return true;
    } catch {
      showToast('清理旧备份失败：无法连接到后端服务', 'error');
      return false;
    }
  },

  setNetworkProxy: async (value) => {
    try {
      const res = await fetch(`${API_BASE}/api/settings/network-proxy`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ network_proxy: value }),
      });
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        showToast(data.detail || '保存网络代理失败', 'error');
        return false;
      }
      set({ networkProxy: typeof data.network_proxy === 'string' ? data.network_proxy : value });
      return true;
    } catch {
      showToast('保存网络代理失败：无法连接到后端服务', 'error');
      return false;
    }
  },

  toggleMod: async (modName: string, path?: string) => {
    const target = normalizeModKey(modName);
    // 传了路径就按路径匹配：同名副本（addons 根 + workshop）必须各改各的
    const match = (m: ModData) => (path ? m.path === path : normalizeModKey(m.name) === target);
    const prevState = get().mods.find(match)?.enabled;

    // 失败时回滚到点击前的状态
    const rollback = () => {
      set((state) => ({
        mods: state.mods.map((m) => (match(m) ? { ...m, enabled: prevState ?? !m.enabled } : m)),
      }));
    };

    // 先乐观切换，界面立刻响应（用归一化名字匹配，兼容各种历史写法）
    set((state) => ({
      mods: state.mods.map((m) => (match(m) ? { ...m, enabled: !m.enabled } : m)),
    }));

    try {
      const encoded = encodeURIComponent(modName);
      const qs = path ? `?path=${encodeURIComponent(path)}` : '';
      const res = await fetch(`${API_BASE}/api/mods/${encoded}/toggle${qs}`, {
        method: 'POST',
      });
      if (!res.ok) {
        rollback();
        // 以前这里只写 store.error，而界面上并没有地方展示它 —— 用户只感觉到
        // 「点了没反应」。现在把后端的说明弹出来（例如文件被移动/改名后找不到）。
        const detail = await res.json().catch(() => null);
        const message = (detail && detail.detail) || '切换 Mod 状态失败';
        set({ error: message });
        showToast(`${message}`, 'error');
        return;
      }

      // 用后端返回的最新数据替换该 Mod。
      // 不再调用全量刷新：那会弹出「正在扫描 Mod」，而且要点卡片就得等一整轮扫描。
      const data = await res.json().catch(() => null);
      if (data && data.name) {
        const key = normalizeModKey(data.name);
        // 后端按名字返回、不带路径：优先用路径精确落到那一条
        const hitPath = path || (data.path as string | undefined);
        set((state) => ({
          mods: state.mods.map((m) => {
            const same = hitPath ? m.path === hitPath : normalizeModKey(m.name) === key;
            if (!same) return m;
            const merged = { ...m, ...data };
            // 禁用后立刻清掉冲突（冲突只在启用中的 Mod 之间才有意义）；
            // 仍启用时先沿用旧值，等随后的静默刷新来校正。
            merged.conflicts = merged.enabled ? (m.conflicts || []) : [];
            merged.conflict_details = merged.enabled ? (m.conflict_details || []) : [];
            merged.conflict_hints = merged.enabled ? (m.conflict_hints || []) : [];
            // 重复信息由扫描产出，toggle 的返回值里没有，沿用旧值
            merged.duplicates = m.duplicates;
            merged.duplicate_kind = m.duplicate_kind;
            return merged;
          }),
        }));
      }
      // 后台静默同步（刷新冲突等派生数据）：不 await、不显示扫描横幅
      // 改动已落到软件设置里但还没写回 addonlist.txt → 点亮左下角的「应用」
      set({ modsDirty: true });
      scheduleSilentModsRefresh();
    } catch (e) {
      rollback();
      set({ error: '切换 Mod 状态失败' });
      showToast('切换 Mod 状态失败：无法连接到后端服务', 'error');
    }
  },

  addAddoninfo: async (modName: string, path?: string) => {
    try {
      const res = await fetch(`${API_BASE}/api/mods/addoninfo`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: modName, path }),
      });
      const data = await res.json().catch(() => null);
      if (!res.ok) {
        showToast(`${(data && data.detail) || '补 addoninfo 失败'}`, 'error');
        return false;
      }
      // 后端返回重打包后重新解析出的 Mod（标题/封面可能都变了），按路径精确覆盖那一条
      const fresh = data && (data.mod as ModData | null);
      if (fresh && fresh.path) {
        set((state) => ({
          mods: state.mods.map((m) => (m.path === fresh.path ? { ...m, ...fresh, duplicates: m.duplicates, duplicate_kind: m.duplicate_kind } : m)),
        }));
      }
      showToast(
        data && data.status === 'already'
          ? '这个包本来就有 addoninfo.txt'
          : '已补上 addoninfo.txt，现在可以真正关掉它了（进游戏确认一下）',
        'success'
      );
      return true;
    } catch {
      showToast('补 addoninfo 失败：无法连接到后端服务', 'error');
      return false;
    }
  },

  deleteMod: async (modName: string, path?: string) => {
    try {
      const encoded = encodeURIComponent(modName);
      const qs = path ? `?path=${encodeURIComponent(path)}` : '';
      const res = await fetch(`${API_BASE}/api/mods/${encoded}${qs}`, {
        method: 'DELETE',
      });
      if (res.ok) {
        await get().fetchMods();
        await get().fetchStatus();
        // 后端会把该 Mod 从所有整合包里移除，这里同步一下
        // （否则整合包卡片上的数量会虚高、详情页却匹配不到）
        await get().fetchPacks();
      }
    } catch (e) {
      set({ error: '删除 Mod 失败' });
    }
  },

  deleteMods: async (modNames: string[]) => {
    if (modNames.length === 0) return;
    let failed = 0;
    // 串行而不是 Promise.all：几百 MB 的 vpk 同时删会把磁盘和界面一起拖住，
    // 而且失败时也分不清是哪一个。
    for (const modName of modNames) {
      try {
        const res = await fetch(`${API_BASE}/api/mods/${encodeURIComponent(modName)}`, {
          method: 'DELETE',
        });
        if (!res.ok) failed += 1;
      } catch {
        failed += 1;
      }
    }
    try {
      await get().fetchMods();
      await get().fetchStatus();
      await get().fetchPacks();
    } catch {
      /* 刷新失败不影响删除结果 */
    }
    if (failed > 0) {
      set({
        error: `${failed} 个 Mod 删除失败（共 ${modNames.length} 个）。文件可能正被游戏或 Steam 占用，关掉游戏后再试。`,
      });
    }
  },

  refreshAll: async () => {
    set({ loading: true });
    // 先流式加载 mods（冷启动/首次扫描较慢），完成后缓存已就绪，
    // 其余轻量接口再并行刷新（避免与流式扫描同时触发重复的全量解析）。
    await get().fetchMods();
    await Promise.all([
      get().fetchStatus(),
      get().fetchSettings(),
      get().fetchPacks(),
    ]);
    set({ loading: false });
  },

  fetchPacks: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/packs`);
      if (res.ok) {
        const data = await res.json();
        // Convert backend format (mod_ids) to frontend format (modNames)
        const packs: PackData[] = data.packs.map((p: any) => ({
          id: p.id,
          name: p.name,
          modNames: p.mod_ids || [],
          disabledMembers: Array.isArray(p.disabled_members) ? p.disabled_members : [],
          description: typeof p.description === 'string' ? p.description : '',
          coverMod: typeof p.cover_mod === 'string' && p.cover_mod ? p.cover_mod : null,
          createdAt: p.created_at || p.updated_at || new Date().toISOString(),
        }));
        set((state) => {
          const current = state.selectedPack;
          return {
            packs,
            // 关键：让 selectedPack 重新指向新数组里的对象。
            // 以前这里只 set({ packs })，selectedPack 仍引用旧对象 ——
            // 于是「在 Mod 页往整合包里加了 Mod / 重命名 / 任何 refreshAll」之后，
            // 整合包详情页依旧渲染那份陈旧数据（加了 Mod 却不显示、名字不更新）。
            selectedPack: current ? packs.find((p) => p.id === current.id) || null : null,
          };
        });
      }
    } catch (e) {
      console.error('Failed to fetch packs:', e);
    }
  },

  createPack: async (name: string, modNames?: string[]) => {
    const members = Array.from(new Set((modNames || []).filter(Boolean)));
    try {
      const res = await fetch(`${API_BASE}/api/packs`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        // 带成员创建走同一个接口：后端一次读写盘就落好盘，不需要再补一次 PUT
        body: JSON.stringify(members.length > 0 ? { name, mod_ids: members } : { name }),
      });
      if (!res.ok) return null;
      const data = await res.json();
      await get().fetchPacks();
      const createdId = data?.pack?.id;
      // 以刚拉取的列表为准：后端可能对成员做过去重/裁剪
      const created =
        (createdId ? get().packs.find((p) => p.id === createdId) : undefined) ||
        (data?.pack
          ? {
              id: data.pack.id,
              name: data.pack.name,
              modNames: (data.pack.mod_ids as string[]) || [],
              disabledMembers: Array.isArray(data.pack.disabled_members) ? data.pack.disabled_members : [],
              description: typeof data.pack.description === 'string' ? data.pack.description : '',
              coverMod: typeof data.pack.cover_mod === 'string' && data.pack.cover_mod ? data.pack.cover_mod : null,
              createdAt: data.pack.created_at || new Date().toISOString(),
            }
          : null);
      return created;
    } catch (e) {
      console.error('Failed to create pack:', e);
      return null;
    }
  },

  deletePack: async (packId: string) => {
    // 先乐观移除，UI 立刻响应
    set((state) => ({
      packs: state.packs.filter((p) => p.id !== packId),
      selectedPack: state.selectedPack?.id === packId ? null : state.selectedPack,
    }));
    try {
      // 404 表示服务端本来就没有这个包，同样按已删除处理
      await fetch(`${API_BASE}/api/packs/${packId}`, { method: 'DELETE' });
    } catch (e) {
      console.error('Failed to delete pack:', e);
    }
    // 以服务端为准（失败时会自动恢复，避免界面与后端不一致）
    await get().fetchPacks();
  },

  renamePack: async (packId: string, newName: string) => {
    try {
      const res = await fetch(`${API_BASE}/api/packs/${packId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: newName }),
      });
      if (res.ok) {
        await get().fetchPacks();
      }
    } catch (e) {
      console.error('Failed to rename pack:', e);
    }
  },

  addModToPack: async (modName: string, packId: string) => {
    await get().addModsToPack([modName], packId);
  },

  addModsToPack: async (modNames: string[], packId: string) => {
    const unique = Array.from(new Set(modNames.filter(Boolean)));
    if (unique.length === 0) return;

    // 乐观更新：立刻反映到界面
    set((state) => {
      const merged = (names: string[]) => {
        const out = [...names];
        for (const n of unique) if (!out.includes(n)) out.push(n);
        return out;
      };
      return {
        packs: state.packs.map((p) =>
          p.id === packId ? { ...p, modNames: merged(p.modNames) } : p
        ),
        selectedPack:
          state.selectedPack?.id === packId
            ? { ...state.selectedPack, modNames: merged(state.selectedPack.modNames) }
            : state.selectedPack,
      };
    });

    try {
      await fetch(`${API_BASE}/api/packs/${packId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        // 一次请求写入全部：逐个请求时多个响应会乱序返回，
        // 界面会停在「只加进去一部分」的中间状态（刷新后才恢复正常）。
        body: JSON.stringify({ add_mods: unique }),
      });
    } catch (e) {
      console.error('Failed to add mods to pack:', e);
    }
    // 以服务端为准（同时把 selectedPack 重新绑定到最新数据）
    await get().fetchPacks();
  },

  removeModFromPack: async (modName: string, packId: string) => {
    // Optimistic update
    set((state) => ({
      packs: state.packs.map((p) =>
        p.id === packId ? { ...p, modNames: p.modNames.filter((m) => m !== modName) } : p
      ),
      selectedPack:
        state.selectedPack?.id === packId
          ? { ...state.selectedPack, modNames: state.selectedPack.modNames.filter((m) => m !== modName) }
          : state.selectedPack,
    }));
    try {
      const res = await fetch(`${API_BASE}/api/packs/${packId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ remove_mod: modName }),
      });
      if (res.ok) {
        await get().fetchPacks();
      } else {
        // Revert on failure
        set((state) => ({
          packs: state.packs.map((p) =>
            p.id === packId && !p.modNames.includes(modName)
              ? { ...p, modNames: [...p.modNames, modName] }
              : p
          ),
          selectedPack:
            state.selectedPack?.id === packId &&
            !state.selectedPack.modNames.includes(modName)
              ? { ...state.selectedPack, modNames: [...state.selectedPack.modNames, modName] }
              : state.selectedPack,
        }));
      }
    } catch (e) {
      console.error('Failed to remove mod from pack:', e);
      // Revert on error
      set((state) => ({
        packs: state.packs.map((p) =>
          p.id === packId && !p.modNames.includes(modName)
            ? { ...p, modNames: [...p.modNames, modName] }
            : p
        ),
        selectedPack:
          state.selectedPack?.id === packId &&
          !state.selectedPack.modNames.includes(modName)
            ? { ...state.selectedPack, modNames: [...state.selectedPack.modNames, modName] }
            : state.selectedPack,
      }));
    }
  },

  selectPack: (pack) => set({ selectedPack: pack }),

  setContextMenu: (menu) => set({ contextMenu: menu }),

  setPackContextMenu: (menu) => set({ packContextMenu: menu }),

  setModCategory: async (modName: string, category: string | null) => {
    try {
      const encoded = encodeURIComponent(modName);
      const res = await fetch(`${API_BASE}/api/mods/${encoded}/category`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ category }),
      });
      if (res.ok) {
        // Re-fetch all mods to get fully consistent data (tags, category, etc.)
        await get().fetchMods();
      } else {
        console.error('Failed to set category:', await res.text());
      }
    } catch (e) {
      console.error('Failed to set category:', e);
    }
  },

  setDeleteConfirmMod: (modName) => set({ deleteConfirmMod: modName }),

  fetchModDependencies: async (modName) => {
    try {
      const res = await fetch(`${API_BASE}/api/mods/${encodeURIComponent(modName)}/dependencies`);
      if (!res.ok) return [];
      const data = await res.json().catch(() => ({} as any));
      return Array.isArray(data.dependencies) ? data.dependencies : [];
    } catch {
      return [];
    }
  },

  setModDependencies: async (modName, dependencies) => {
    try {
      const res = await fetch(`${API_BASE}/api/mods/${encodeURIComponent(modName)}/dependencies`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ dependencies }),
      });
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        showToast(data.detail || '保存依赖失败', 'error');
        return [];
      }
      return Array.isArray(data.dependencies) ? data.dependencies : [];
    } catch {
      showToast('保存依赖失败：无法连接到后端服务', 'error');
      return [];
    }
  },

  fetchModDependents: async (modName, aliases = [], workshopId) => {
    try {
      const params = new URLSearchParams();
      if (aliases.length) params.set('aliases', aliases.join(','));
      if (workshopId) params.set('workshop_id', workshopId);
      const q = params.toString() ? `?${params.toString()}` : '';
      const res = await fetch(`${API_BASE}/api/mods/${encodeURIComponent(modName)}/dependents${q}`);
      if (!res.ok) return { dependents: [], workshopDependents: [] };
      const data = await res.json().catch(() => ({} as any));
      return {
        dependents: Array.isArray(data.dependents) ? data.dependents : [],
        workshopDependents: Array.isArray(data.workshop_dependents) ? data.workshop_dependents : [],
      };
    } catch {
      return { dependents: [], workshopDependents: [] };
    }
  },

  addModDependent: async (modName, owner) => {
    try {
      const res = await fetch(`${API_BASE}/api/mods/${encodeURIComponent(modName)}/dependents`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ owner }),
      });
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        showToast(data.detail || '添加被依赖失败', 'error');
        return false;
      }
      return true;
    } catch {
      showToast('添加被依赖失败：无法连接到后端服务', 'error');
      return false;
    }
  },

  removeModDependent: async (modName, owner) => {
    try {
      const res = await fetch(
        `${API_BASE}/api/mods/${encodeURIComponent(modName)}/dependents?owner=${encodeURIComponent(owner)}`,
        { method: 'DELETE' },
      );
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        showToast(data.detail || '删除被依赖失败', 'error');
        return false;
      }
      return true;
    } catch {
      showToast('删除被依赖失败：无法连接到后端服务', 'error');
      return false;
    }
  },

  getModDisplayName: (modName) => {
    const names = loadModDisplayNames();
    return names[modName] || null;
  },

  renameModDisplayName: (modName, newDisplayName) => {
    const names = loadModDisplayNames();
    if (newDisplayName.trim()) {
      names[modName] = newDisplayName.trim();
    } else {
      delete names[modName];
    }
    saveModDisplayNames(names);
  },

  confirmDeleteMod: async (modName) => {
    await get().deleteMod(modName);
    set({ deleteConfirmMod: null });
  },

  enablePackMods: async (packId: string, enable?: boolean) => {
    const state = get();
    const pack = state.packs.find((p) => p.id === packId);
    if (!pack || pack.modNames.length === 0) return null;

    // 后端批量接口：整包只读写一次 addonlist.txt。
    // 以前是循环调用 /api/mods/{name}/toggle —— 每个 Mod 都要读写一遍文件并重新解析 VPK，
    // 几百个 Mod 的整合包会卡住很久，而且前端还无法感知进度。
    try {
      const res = await fetch(`${API_BASE}/api/packs/${packId}/toggle`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        // 不传 enable 时由后端按成员真实状态决定方向（切换语义）
        body: JSON.stringify(enable === undefined ? {} : { enable }),
      });
      if (!res.ok) {
        const detail = await res.json().catch(() => ({} as any));
        set({ error: detail.detail || '整合包切换失败' });
        return null;
      }
      const data = await res.json().catch(() => ({} as any));

      // 一律以后端返回的「实际目标」为准（前端不再自己猜方向）
      const finalEnable = typeof data.enable === 'boolean' ? data.enable : Boolean(enable);
      // 改动还没写回 addonlist.txt → 点亮左下角的「应用」
      set({ modsDirty: true });

      const targets = new Set(pack.modNames.map(normalizeModKey));
      const updated: Record<string, boolean> =
        data && typeof data.updated === 'object' && data.updated ? data.updated : {};
      for (const name of Object.keys(updated)) targets.add(normalizeModKey(name));

      // 局部更新界面状态（不触发全量扫描：那会弹出「正在扫描 Mod」并锁住按钮）
      let matchedAny = false;
      const nextMods = get().mods.map((m) => {
        if (!targets.has(normalizeModKey(m.name))) return m;
        matchedAny = true;
        // 关键：被禁用后必须立刻清掉冲突信息。
        // 冲突只在「已启用」的 Mod 之间才有意义（后端也只在启用集合里计算），
        // 若这里保留旧的 conflicts，卡片就会在禁用后继续显示「冲突」。
        return {
          ...m,
          enabled: finalEnable,
          conflicts: finalEnable ? m.conflicts : [],
          conflict_details: finalEnable ? m.conflict_details : [],
          conflict_hints: finalEnable ? m.conflict_hints : [],
        };
      });

      if (matchedAny) {
        set({ mods: nextMods });
        // 后台静默同步（刷新冲突等派生数据）：不 await、不显示扫描横幅
        scheduleSilentModsRefresh();
      } else {
        // 一个都没匹配上：说明当前 mods 列表里没有这些成员（可能还没加载完，
        // 或成员名是历史写法）。用静默刷新兜底，保证界面最终与后端一致。
        await get().fetchModsSilently();
      }

      return {
        changed: typeof data.changed === 'number' ? data.changed : 0,
        missing: Array.isArray(data.missing) ? (data.missing as string[]) : [],
        enable: finalEnable,
      };
    } catch (e) {
      console.error('Failed to toggle pack mods:', e);
      set({ error: '整合包切换失败：网络错误' });
      return null;
    }
  },

  applyPack: async (packId, opts) => {
    const disableOthers = !!opts?.disableOthers;
    try {
      const res = await fetch(`${API_BASE}/api/packs/${packId}/apply`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ disable_others: disableOthers }),
      });
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        const message = (data && data.detail) || '应用整合包失败';
        set({ error: message });
        showToast(message, 'error');
        return null;
      }

      // 目标状态已写回 addonlist.txt
      set({ modsDirty: true });

      // 后端返回 enable_map：成员名 → 目标启停。局部更新，不触发全量扫描。
      const enableMap: Record<string, unknown> =
        data && typeof data.enable_map === 'object' && data.enable_map ? data.enable_map : {};
      const byKey = new Map<string, boolean>();
      for (const [name, val] of Object.entries(enableMap)) {
        byKey.set(normalizeModKey(name), !!val);
      }

      if (byKey.size > 0) {
        let matchedAny = false;
        const nextMods = get().mods.map((m) => {
          const key = normalizeModKey(m.name);
          if (!byKey.has(key)) return m;
          matchedAny = true;
          const enabled = byKey.get(key) as boolean;
          if (enabled === m.enabled) return m;
          return {
            ...m,
            enabled,
            // 禁用后冲突不再成立；启用则等静默刷新校正
            conflicts: enabled ? m.conflicts : [],
            conflict_details: enabled ? m.conflict_details : [],
            conflict_hints: enabled ? m.conflict_hints : [],
          };
        });
        if (matchedAny) {
          set({ mods: nextMods });
          scheduleSilentModsRefresh();
        } else {
          await get().fetchModsSilently();
        }
      } else {
        // 空包 / 只关包外项：局部无从更新，静默刷新兜底
        await get().fetchModsSilently();
      }

      void get().fetchApplyState();

      return {
        changed: typeof data.changed === 'number' ? data.changed : 0,
        missing: Array.isArray(data.missing) ? (data.missing as string[]) : [],
        outsideDisabled: Array.isArray(data.outside_disabled) ? (data.outside_disabled as string[]) : [],
      };
    } catch (e) {
      console.error('Failed to apply pack:', e);
      set({ error: '应用整合包失败：网络错误' });
      showToast('应用整合包失败：网络错误', 'error');
      return null;
    }
  },

  updatePackSnapshot: async (packId) => {
    const state = get();
    const pack = state.packs.find((p) => p.id === packId);
    if (!pack) return;

    const byKey = new Map<string, ModData>();
    for (const m of state.mods) {
      const k = normalizeModKey(m.name);
      if (!byKey.has(k)) byKey.set(k, m);
    }
    // 成员里当前处于禁用状态的 → 记录为本包目标禁用（保持 mod_names 原写法，保证是 mod_ids 的子集）
    const disabled: string[] = [];
    const seen = new Set<string>();
    for (const name of pack.modNames) {
      const key = normalizeModKey(name);
      const mod = byKey.get(key);
      if (mod && !mod.enabled && !seen.has(key)) {
        seen.add(key);
        disabled.push(name);
      }
    }

    // 乐观更新
    set((s) => ({
      packs: s.packs.map((p) => (p.id === packId ? { ...p, disabledMembers: disabled } : p)),
      selectedPack:
        s.selectedPack?.id === packId ? { ...s.selectedPack, disabledMembers: disabled } : s.selectedPack,
    }));

    try {
      const res = await fetch(`${API_BASE}/api/packs/${packId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ disabled_members: disabled }),
      });
      if (!res.ok) {
        const detail = await res.json().catch(() => ({} as any));
        showToast((detail && detail.detail) || '更新整合包启停快照失败', 'error');
      }
    } catch (e) {
      console.error('Failed to update pack snapshot:', e);
      showToast('更新整合包启停快照失败：网络错误', 'error');
    }
    await get().fetchPacks();
  },

  replacePackMods: async (packId, names) => {
    const unique = Array.from(new Set(names.filter(Boolean)));
    const keySet = new Set(unique.map(normalizeModKey));
    // 乐观更新：整体替换成员，disabled_members 只保留仍在成员里的项
    set((s) => ({
      packs: s.packs.map((p) =>
        p.id === packId
          ? {
              ...p,
              modNames: unique,
              disabledMembers: p.disabledMembers.filter((n) => keySet.has(normalizeModKey(n))),
            }
          : p
      ),
      selectedPack:
        s.selectedPack?.id === packId
          ? {
              ...s.selectedPack,
              modNames: unique,
              disabledMembers: s.selectedPack.disabledMembers.filter((n) => keySet.has(normalizeModKey(n))),
            }
          : s.selectedPack,
    }));
    try {
      await fetch(`${API_BASE}/api/packs/${packId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mod_ids: unique }),
      });
    } catch (e) {
      console.error('Failed to replace pack mods:', e);
    }
    await get().fetchPacks();
  },

  removeMissingMembers: async (packId) => {
    const state = get();
    const pack = state.packs.find((p) => p.id === packId);
    if (!pack) return;

    const presentKeys = new Set(state.mods.map((m) => normalizeModKey(m.name)));
    const missing = pack.modNames.filter((n) => !presentKeys.has(normalizeModKey(n)));
    if (missing.length === 0) {
      showToast('没有失效成员需要清理', 'info');
      return;
    }
    const missingKeys = new Set(missing.map(normalizeModKey));

    // 乐观移除
    set((s) => ({
      packs: s.packs.map((p) =>
        p.id === packId
          ? {
              ...p,
              modNames: p.modNames.filter((n) => !missingKeys.has(normalizeModKey(n))),
              disabledMembers: p.disabledMembers.filter((n) => !missingKeys.has(normalizeModKey(n))),
            }
          : p
      ),
      selectedPack:
        s.selectedPack?.id === packId
          ? {
              ...s.selectedPack,
              modNames: s.selectedPack.modNames.filter((n) => !missingKeys.has(normalizeModKey(n))),
              disabledMembers: s.selectedPack.disabledMembers.filter((n) => !missingKeys.has(normalizeModKey(n))),
            }
          : s.selectedPack,
    }));

    try {
      await fetch(`${API_BASE}/api/packs/${packId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ remove_mods: missing }),
      });
    } catch (e) {
      console.error('Failed to remove missing members:', e);
    }
    await get().fetchPacks();
  },

  setPackDescription: async (packId, desc) => {
    const value = desc ?? '';
    // 乐观更新，失焦即保存
    set((s) => ({
      packs: s.packs.map((p) => (p.id === packId ? { ...p, description: value } : p)),
      selectedPack: s.selectedPack?.id === packId ? { ...s.selectedPack, description: value } : s.selectedPack,
    }));
    try {
      const res = await fetch(`${API_BASE}/api/packs/${packId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ description: value }),
      });
      if (!res.ok) {
        showToast('保存整合包描述失败', 'error');
      }
    } catch (e) {
      console.error('Failed to set pack description:', e);
      showToast('保存整合包描述失败：网络错误', 'error');
    }
    await get().fetchPacks();
  },

  importPack: async (zipPath, opts) => {
    const api = (window as any).electronAPI;
    if (!api || typeof api.importPackZip !== 'function') {
      const msg = '当前版本不支持导入整合包';
      set({ error: msg });
      showToast(msg, 'error');
      return null;
    }

    let addonsPath = get().addonsPath;
    if (!addonsPath) {
      await get().fetchSettings();
      addonsPath = get().addonsPath;
    }
    if (!addonsPath) {
      const msg = '尚未设置 addons 目录，无法导入整合包';
      set({ error: msg });
      showToast(msg, 'error');
      return null;
    }

    try {
      const result = await api.importPackZip(zipPath, addonsPath);
      if (!result || !result.ok) {
        const msg = (result && result.error) || '导入整合包失败';
        set({ error: msg });
        showToast(msg, 'error');
        return null;
      }
      const members: string[] = Array.isArray(result.members) ? result.members : [];
      if (members.length === 0) {
        showToast('ZIP 中没有可导入的 Mod', 'warning');
        return null;
      }
      const fallbackName =
        String(zipPath || '')
          .split(/[\\/]/)
          .pop()
          ?.replace(/\.zip$/i, '') || '导入的整合包';
      const packName = (opts?.name && opts.name.trim()) || fallbackName;
      const created = await get().createPack(packName, members);
      if (!created) {
        showToast('整合包创建失败', 'error');
        return null;
      }
      // 先把新落盘的 Mod 拉进列表（新文件才会出现在 mods 里），再按需要记录启停快照
      await get().fetchModsSilently();
      if (opts?.saveSnapshot) {
        await get().updatePackSnapshot(created.id);
      }
      // 返回最新实例（快照写回后 fetchPacks 已重建对象）
      return get().packs.find((p) => p.id === created.id) || created;
    } catch (e) {
      console.error('Failed to import pack:', e);
      const msg = '导入整合包失败：网络错误';
      set({ error: msg });
      showToast(msg, 'error');
      return null;
    }
  },

  applyModMix: async (enable: string[], disable: string[]) => {
    if (enable.length === 0 && disable.length === 0) {
      return { changed: 0, missing: [], writeError: null };
    }

    try {
      const res = await fetch(`${API_BASE}/api/mods/mix/apply`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enable, disable }),
      });
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        const message = (data && data.detail) || '混搭应用失败';
        set({ error: message });
        showToast(message, 'error');
        return null;
      }

      // 改动写进了 addonlist.txt，但软件里也可能还有别的未应用改动 → 点亮「应用」
      set({ modsDirty: true });

      const updated: Record<string, boolean> =
        data && typeof data.updated === 'object' && data.updated ? data.updated : {};
      const targets = new Set(Object.keys(updated).map(normalizeModKey));

      // 局部更新，不触发全量扫描（那会弹「正在扫描 Mod」并把按钮锁住）
      if (targets.size > 0) {
        set((state) => ({
          mods: state.mods.map((m) => {
            if (!targets.has(normalizeModKey(m.name))) return m;
            const enabled = updated[m.name] ?? updated[m.name.replace(/\.vpk$/i, '')];
            if (typeof enabled !== 'boolean') return m;
            return {
              ...m,
              enabled,
              // 禁用后冲突不再成立；启用则等静默刷新校正
              conflicts: enabled ? m.conflicts : [],
              conflict_details: enabled ? m.conflict_details : [],
              conflict_hints: enabled ? m.conflict_hints : [],
            };
          }),
        }));
        scheduleSilentModsRefresh();
      } else {
        await get().fetchModsSilently();
      }

      void get().fetchApplyState();

      return {
        changed: typeof data.changed === 'number' ? data.changed : 0,
        missing: Array.isArray(data.missing) ? (data.missing as string[]) : [],
        writeError: typeof data.write_error === 'string' ? data.write_error : null,
      };
    } catch (e) {
      console.error('Failed to apply mod mix:', e);
      set({ error: '混搭应用失败：网络错误' });
      return null;
    }
  },


  exportPackAsZip: async (packId: string) => {
    const state = get();
    const pack = state.packs.find((p) => p.id === packId);
    if (!pack || pack.modNames.length === 0) {
      // 抛给调用方显示提示（以前是静默 return，用户点了导出没有任何反应）
      throw new Error('整合包中没有 Mod');
    }
    // 走主进程：弹「另存为」→ 流式接收 → 边收边写盘 → 实时上报进度。
    // 旧实现是渲染层 res.blob() 把整个 ZIP 吃进内存再触发浏览器下载：
    // 几 GB 的整合包会长时间无任何反馈（用户以为卡死），内存也扛不住。
    const api = (window as any).electronAPI;
    if (api?.exportPackZip) {
      const result = await api.exportPackZip(pack.name, pack.modNames);
      if (result?.canceled) return false;
      if (!result?.ok) throw new Error(result?.error || '导出失败');
      return true;
    }

    // 浏览器里调试（没有 Electron 桥）时的兜底：仍是旧的 blob 方式
    const res = await fetch(`${API_BASE}/api/packs/export`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        packName: pack.name,
        modNames: pack.modNames,
      }),
    });

    if (!res.ok) {
      let detail = '未知错误';
      try {
        const err = await res.json();
        detail = err.detail || detail;
      } catch {
        // ignore
      }
      // 抛错而不是写全局 error：全局 error 会在其它页面/组件里被当成别的错误显示
      throw new Error(detail);
    }

    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${pack.name}.zip`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
    return true;
  },

  // ===== v1.4.0「加载顺序」=====
  fetchAddonlistOrder: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/mods/addonlist-order`);
      if (!res.ok) return [];
      const data = await res.json();
      return Array.isArray(data.order) ? (data.order as { key: string; enabled: boolean }[]) : [];
    } catch {
      return [];
    }
  },
  reorderAddonlist: async (order: string[]) => {
    try {
      const res = await fetch(`${API_BASE}/api/mods/addonlist-order`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ order }),
      });
      const data = await res.json().catch(() => ({} as any));
      if (!res.ok) {
        showToast(data?.detail || '重排失败', 'error');
        return false;
      }
      return true;
    } catch {
      showToast('无法连接到后端服务', 'error');
      return false;
    }
  },

  // ── 创意工坊更新 ──────────────────────────────────────────────
  // 判定全在后端（查 Steam 的 time_updated 与基线比对），这里只管轮询与交互反馈。

  fetchWorkshopUpdates: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/workshop-updates`);
      if (!res.ok) return;
      const data: WorkshopUpdatesState = await res.json();
      const wasRunning = workshopApplyingBefore;
      workshopApplyingBefore = !!data.applying?.running;
      // 刚跑完更新：给一次明确的结果提示（成功几个 / 失败几个），
      // 否则用户只能盯着卡片上的小字猜到底做完了没有
      if (wasRunning && !workshopApplyingBefore) {
        const errs = data.applying?.errors?.length ?? 0;
        const okCount = data.applying?.done ?? 0;
        if (errs > 0) {
          showToast(`更新结束：${okCount} 个已更新，${errs} 个失败（详见悬浮提示）`, 'warning');
        } else if (okCount > 0) {
          showToast(`已更新 ${okCount} 个创意工坊 Mod`, 'success');
        }
      }

      // 检查也同理：结束那一刻要在底部给一句结论，不能只是按钮从「检查中…」变回来
      const wasChecking = workshopCheckingBefore;
      workshopCheckingBefore = !!data.checking;
      if (data.checking && workshopCheckIntent === null) {
        // 不是用户点的，那就是后端启动时的自动检查
        workshopCheckIntent = 'auto';
      }
      if (wasChecking && !data.checking) {
        const manual = workshopCheckIntent === 'manual';
        if (data.cancelled) {
          showToast('已取消检查（查到的部分已保留）', 'info');
        } else if (data.last_error) {
          // 启动时那次自动检查失败不弹窗（断网的用户每次开软件都会被吓一次），
          // 失败原因留在设置页和按钮的悬浮提示里，手动检查失败才弹
          if (manual) showToast(`检查更新失败：${data.last_error}`, 'error');
        } else if (data.update_count > 0) {
          showToast(`检查完成：${data.update_count} 个 Mod 有更新`, 'info');
        } else if (manual) {
          showToast('检查完成：所有创意工坊 Mod 都是最新版本', 'success');
        }
        workshopCheckIntent = null;
      }

      // 只把「会变的东西」拼成签名：签名一样就说明界面无需重画，跳过 set
      const sig = JSON.stringify([
        data.checking,
        data.cancelled,
        data.check_progress,
        data.checked_at,
        data.update_count,
        data.last_error,
        data.applying?.running,
        data.applying?.done,
        data.applying?.pct,
        data.items.length,
      ]);
      if (sig !== workshopStateSig) {
        workshopStateSig = sig;
        set({ workshopUpdates: data });
      }
      if (data.checking || data.applying?.running) scheduleWorkshopUpdatePoll();
    } catch {
      // 后端不可用：保留上次结果，不打扰用户
    }
  },
  checkWorkshopUpdates: async () => {
    try {
      workshopCheckIntent = 'manual';
      workshopCheckingBefore = true;
      // 先把本地状态打成「检查中」，按钮立刻有反馈；进度由轮询补上
      set((s) => (s.workshopUpdates
        ? {
            workshopUpdates: {
              ...s.workshopUpdates,
              checking: true,
              cancelled: false,
              last_error: '',
              check_progress: { done: 0, total: 0, failed: 0 },
            },
          }
        : {}));
      const res = await fetch(`${API_BASE}/api/workshop-updates/check`, { method: 'POST' });
      if (!res.ok) {
        // 409 = 后端已经在查（多半是刚启动时它自己那次）：接着看进度，不算失败
        if (res.status === 409) {
          await get().fetchWorkshopUpdates();
          scheduleWorkshopUpdatePoll();
          return;
        }
        const d = await res.json().catch(() => ({}));
        showToast(d.detail || '检查更新失败', 'error');
        workshopCheckIntent = null;
        workshopCheckingBefore = false;
        await get().fetchWorkshopUpdates();
        return;
      }
      scheduleWorkshopUpdatePoll();
    } catch {
      workshopCheckIntent = null;
      workshopCheckingBefore = false;
      showToast('检查更新失败：无法连接到后端服务', 'error');
    }
  },

  cancelWorkshopCheck: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/workshop-updates/cancel`, { method: 'POST' });
      if (!res.ok) {
        // 刚好已经跑完 / 本来就没在查：刷新一下状态，别弹错吓人
        await get().fetchWorkshopUpdates();
        return;
      }
      scheduleWorkshopUpdatePoll();
    } catch {
      showToast('无法连接到后端服务', 'error');
    }
  },

  cancelWorkshopApply: async () => {
    try {
      const res = await fetch(`${API_BASE}/api/workshop-updates/apply/cancel`, { method: 'POST' });
      if (!res.ok) {
        // 刚好已更新完 / 本来就没在跑：刷新状态就好，不当成错误弹出来
        await get().fetchWorkshopUpdates();
        return;
      }
      scheduleWorkshopUpdatePoll();
    } catch {
      showToast('无法连接到后端服务', 'error');
    }
  },

  applyWorkshopUpdates: async (ids) => {
    try {
      const body = ids && ids.length > 0 ? { ids } : { all: true };
      const res = await fetch(`${API_BASE}/api/workshop-updates/apply`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        showToast(d.detail || '更新失败', 'error');
        return;
      }
      workshopApplyingBefore = true;
      scheduleWorkshopUpdatePoll();
      showToast(
        ids && ids.length > 0 ? `开始更新 ${ids.length} 个 Mod…` : '开始更新全部可更新的 Mod…',
        'info'
      );
    } catch {
      showToast('更新失败：无法连接到后端服务', 'error');
    }
  },

  setWorkshopUpdateSettings: async (patch) => {
    try {
      const res = await fetch(`${API_BASE}/api/workshop-updates/settings`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch),
      });
      if (!res.ok) return;
      const data = await res.json();
      set((s) => (s.workshopUpdates ? { workshopUpdates: { ...s.workshopUpdates, ...data } } : {}));
    } catch {
      // 保存失败时保持原值，下次进设置页还能看到真实状态
    }
  },
}));
