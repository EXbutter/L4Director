import { useEffect, useRef, useState, useMemo } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { useStore } from '../store/useStore';
import type { DiagnoseIssue, DiagnoseKpi, ServerHistoryEntry } from '../store/useStore';
import { confirmDialog } from './ConfirmDialog';
import { showToast } from './Toast';
import { VERSION_LABEL } from '../utils/appVersion';
import { isCampaignMod } from '../utils/modRole';
import { formatSize } from './workshop/types';
import './HomePage.scss';

/** severity 的中文徽标文案 */
const SEVERITY_LABEL: Record<DiagnoseIssue['severity'], string> = {
  critical: '严重',
  warning: '警告',
  info: '提示',
};

/** KPI 瓦片定义：label + 取数 + 语义色档（zero 一律中性灰） */
interface KpiTile {
  label: string;
  hint: string;
  tone: 'neutral' | 'danger' | 'warn' | 'info';
  get: (k: DiagnoseKpi) => number;
}

const KPI_TILES: KpiTile[] = [
  { label: 'Mod 总数', hint: '扫描到的 Mod 总数量', tone: 'neutral', get: (k) => k.mods_total },
  { label: '已启用', hint: '当前处于启用状态的 Mod', tone: 'neutral', get: (k) => k.mods_enabled },
  { label: '真冲突', hint: '双方改了同一官方资源 / 脚本重名', tone: 'danger', get: (k) => k.hard_conflict },
  { label: '闪退风险', hint: '高风险组合，可能直接导致闪退', tone: 'danger', get: (k) => k.crash_risk },
  { label: '重复安装', hint: '同名 / 同内容被装了两份', tone: 'warn', get: (k) => k.duplicates },
  { label: '缺 addoninfo', hint: '缺少 addoninfo.txt，游戏无法真正关闭', tone: 'warn', get: (k) => k.missing_addoninfo },
  { label: '坏包', hint: '无法解析的 VPK', tone: 'danger', get: (k) => k.unreadable },
  {
    label: 'addonlist 待同步',
    hint: 'addonlist.txt 里的孤儿项 / 与配置漂移',
    tone: 'info',
    get: (k) => k.addonlist_drift + k.addonlist_orphans,
  },
];

/** 时间戳转成本地时分（generated_at 可能是 ISO 或空串） */
function formatTime(iso: string): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
}

/** 健康度评分（扣分制）：闪退风险 / 真冲突权重最高，其它依次递减 */
function healthScore(kpi: DiagnoseKpi): number {
  const dmg =
    kpi.hard_conflict * 15 +
    kpi.crash_risk * 20 +
    kpi.duplicates * 5 +
    kpi.missing_addoninfo * 3 +
    kpi.unreadable * 8 +
    kpi.addonlist_drift * 2 +
    kpi.addonlist_orphans * 1;
  return Math.max(0, Math.min(100, 100 - dmg));
}

/** 环形健康度仪表（纯 SVG，无第三方库） */
function HealthRing({ score, grade, tone }: { score: number; grade: string; tone: string }) {
  const r = 42;
  const circ = 2 * Math.PI * r;
  const offset = circ * (1 - score / 100);
  return (
    <svg className={`health-ring health-ring--${tone}`} viewBox="0 0 100 100" width="108" height="108">
      <circle className="health-ring__track" cx="50" cy="50" r={r} />
      <circle
        className="health-ring__bar"
        cx="50"
        cy="50"
        r={r}
        strokeDasharray={circ}
        strokeDashoffset={offset}
        transform="rotate(-90 50 50)"
      />
      <text className="health-ring__score" x="50" y="48">{score}</text>
      <text className="health-ring__grade" x="50" y="66">{grade}</text>
    </svg>
  );
}

export function HomePage() {
  const {
    diagnoseReport,
    diagnoseLoading,
    runDiagnose,
    fixIssue,
    fixAllSafe,
    scanning,
    status,
    mods,
    gameState,
    setPage,
    backendConnected,
    serverFavorites,
    fetchServerFavorites,
    addServerFavorite,
    removeServerFavorite,
    joinServer,
    refreshServerFavorite,
    importServerHistory,
    fetchServerHistory,
    queryServerBatch,
    clearServerHistory,
    clearServerFavorites,
  } = useStore(
    useShallow((s) => ({
      diagnoseReport: s.diagnoseReport,
      diagnoseLoading: s.diagnoseLoading,
      runDiagnose: s.runDiagnose,
      fixIssue: s.fixIssue,
      fixAllSafe: s.fixAllSafe,
      scanning: s.scanning,
      status: s.status,
      mods: s.mods,
      gameState: s.gameState,
      setPage: s.setPage,
      backendConnected: s.backendConnected,
      serverFavorites: s.serverFavorites,
      fetchServerFavorites: s.fetchServerFavorites,
      addServerFavorite: s.addServerFavorite,
      removeServerFavorite: s.removeServerFavorite,
      joinServer: s.joinServer,
      refreshServerFavorite: s.refreshServerFavorite,
      importServerHistory: s.importServerHistory,
      fetchServerHistory: s.fetchServerHistory,
      queryServerBatch: s.queryServerBatch,
      clearServerHistory: s.clearServerHistory,
      clearServerFavorites: s.clearServerFavorites,
    }))
  );

  // 存储占用：
  //   启动占用 = 已启用 Mod 的载入大小（战役地图按需载入、不计入，与右下角容量胶囊同一口径）
  //   Mod 总大小 = 素材库里所有 Mod 的总大小（含未启用、含地图）
  const { totalSize, loadSize } = useMemo(() => {
    let total = 0;
    let load = 0;
    for (const m of mods) {
      const b = m.size_bytes || 0;
      total += b;
      if (m.enabled && !isCampaignMod(m)) load += b;
    }
    return { totalSize: total, loadSize: load };
  }, [mods]);

  // 展开中的问题卡 id 集合
  const [expanded, setExpanded] = useState<Set<string>>(new Set());

  // ── 实时刷新 ─────────────────────────────────────────────────────────
  // 主页状态要「即时」跟随其它地方的变化，不能等 4 秒轮询。做法：
  //   1) 进入主页 / 每次扫描完成 → 立即拉一次（有旧报告时静默，避免按钮闪）；
  //   2) 直接订阅 store：只要 Mod 列表 / 状态 / 游戏态 / 脏标记变了 → 200ms 防抖立即重拉。
  const loadingRef = useRef(false);
  useEffect(() => {
    loadingRef.current = diagnoseLoading;
  }, [diagnoseLoading]);

  // 进入主页 / 扫描完成时立即刷新（首次无报告时非静默，显示骨架）
  useEffect(() => {
    if (!backendConnected || scanning) return;
    const silent = Boolean(useStore.getState().diagnoseReport);
    void runDiagnose(silent);
  }, [backendConnected, scanning, runDiagnose]);

  // 订阅 store 的相关字段：任一处变化（含其它页面操作后回到主页）立即刷新
  useEffect(() => {
    let timer: number | undefined;
    const unsub = useStore.subscribe((state, prev) => {
      if (state.currentPage !== 'home') return;
      const relevant =
        state.mods !== prev.mods ||
        state.status !== prev.status ||
        state.gameState !== prev.gameState ||
        state.scanning !== prev.scanning ||
        state.modsDirty !== prev.modsDirty;
      if (!relevant || state.scanning) return;
      if (timer) window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        if (loadingRef.current) return;
        void runDiagnose(true);
      }, 200);
    });
    return () => {
      unsub();
      if (timer) window.clearTimeout(timer);
    };
  }, [runDiagnose]);

  // 停留主页时定期复查，让状态「自动更新」（静默：不点亮 any 按钮、失败不打扰）
  useEffect(() => {
    if (!backendConnected) return;
    let busy = false;
    const id = window.setInterval(() => {
      if (document.hidden || scanning || loadingRef.current || busy) return;
      busy = true;
      void runDiagnose(true).finally(() => {
        busy = false;
      });
    }, 4000);
    return () => window.clearInterval(id);
  }, [backendConnected, scanning, runDiagnose]);

  // 窗口重新获得焦点 / 切回前台时立刻复查（从游戏切回来、从别的程序回来都算）
  useEffect(() => {
    const wake = () => {
      if (document.hidden || scanning || loadingRef.current) return;
      void runDiagnose(true);
    };
    window.addEventListener('focus', wake);
    document.addEventListener('visibilitychange', wake);
    return () => {
      window.removeEventListener('focus', wake);
      document.removeEventListener('visibilitychange', wake);
    };
  }, [scanning, runDiagnose]);

  const report = diagnoseReport;
  const summary = report?.summary ?? { critical: 0, warning: 0, info: 0 };
  const issues = report?.issues ?? [];
  // summary 统计的是「问题类别数」，而每个类别下可能有多条实例（如 3 对真冲突）。
  // 结论里把「类别数」与「条目总数」分开说清楚，避免「3 对冲突显示成 1 个问题」。
  const issueKinds = summary.critical + summary.warning + summary.info;
  let totalItems = 0;
  let criticalItems = 0;
  let warningItems = 0;
  let infoItems = 0;
  for (const it of issues) {
    // 每条问题按其实例数计权重（如「45 对真冲突」算 45 项）；count 为 0 的
    // 提示类问题（如基准降级）按 1 项计，避免整块分布显示成空。
    const c = Math.max(it.count || 0, 1);
    totalItems += c;
    if (it.severity === 'critical') criticalItems += c;
    else if (it.severity === 'warning') warningItems += c;
    else if (it.severity === 'info') infoItems += c;
  }
  const conclusion = report
    ? issueKinds === 0
      ? '状态良好，未发现问题'
      : totalItems > issueKinds
        ? `发现 ${issueKinds} 类问题，共 ${totalItems} 项，其中 ${criticalItems} 项严重`
        : `发现 ${issueKinds} 类问题，其中 ${criticalItems} 项严重`
    : !backendConnected
      ? '等待后端连接…'
      : '正在加载…';

  const configIssue = issues.find((i) => i.id === 'no_addons');
  const safeCount = issues.filter((i) => i.fix && i.fix.safety === 'safe').length;

  const gameDetected = Boolean(status?.game_detected);
  const gameStateLabel =
    gameState === 'running' ? '游戏中' : gameState === 'launching' ? '正在启动…' : '游戏未运行';

  // 仪表盘派生值
  const kpi = report?.kpi;
  const sevTotal = totalItems;   // 与 Hero 同一口径：按问题条目数，而非问题类别数
  const score = kpi ? healthScore(kpi) : 0;
  const grade = !kpi ? '—' : score >= 90 ? '优' : score >= 75 ? '良' : score >= 60 ? '中' : '差';
  const tone = !kpi ? 'warn' : score >= 85 ? 'ok' : score >= 65 ? 'warn' : 'bad';
  const enablePct =
    kpi && kpi.mods_total > 0 ? Math.round((kpi.mods_enabled / kpi.mods_total) * 100) : 0;

  const showSkeleton = diagnoseLoading && !report;
  // 未配置 addons 时，「未配置」那条 info 已在顶部横幅突出显示，卡片列表里不再重复
  const visibleIssues = issues.filter(
    (i) => !(report && report.addons_configured === false && i.id === 'no_addons')
  );

  const toggleExpand = (id: string) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const handleFix = async (issue: DiagnoseIssue) => {
    const fix = issue.fix;
    if (!fix) return;
    // 多目标 或 非 safe：先走应用内确认框（禁止 window.confirm）
    const needsConfirm = fix.targets.length > 1 || fix.safety !== 'safe';
    if (needsConfirm) {
      const ok = await confirmDialog({
        title: `执行修复：${issue.title}`,
        tone: fix.safety === 'safe' ? 'primary' : 'warning',
        description: (
          <>
            {'将执行「'}
            <strong>{fix.label}</strong>
            {'」'}
            {fix.targets.length > 0 && (
              <>
                ，涉及 <strong>{fix.targets.length}</strong> 个目标
              </>
            )}
            {fix.safety !== 'safe' ? '。此操作不会自动撤销，请确认。' : '。'}
          </>
        ),
        detail: fix.targets.length > 0 ? fix.targets.join('\n') : undefined,
        confirmText: '执行',
      });
      if (!ok) return;
    }
    await fixIssue(issue);
  };

  const handleFixAll = async () => {
    const ok = await confirmDialog({
      title: '一键处理',
      tone: 'primary',
      description: (
        <>
          {'将依次处理 '}
          <strong>{safeCount}</strong>
          {' 个可自动修复的问题。完成后会自动刷新。'}
        </>
      ),
      confirmText: '开始处理',
    });
    if (!ok) return;
    await fixAllSafe();
  };

  // ── 服务器收藏 ─────────────────────────────────────────────────────
  const [serverName, setServerName] = useState('');
  const [serverAddress, setServerAddress] = useState('');
  const [addingServer, setAddingServer] = useState(false);
  const [importingHistory, setImportingHistory] = useState(false);
  const [showImportModal, setShowImportModal] = useState(false);
  const [historyEntries, setHistoryEntries] = useState<ServerHistoryEntry[]>([]);
  const [historySearch, setHistorySearch] = useState('');
  const [historyNames, setHistoryNames] = useState<Record<string, string>>({});
  const [selectedImport, setSelectedImport] = useState<Set<string>>(new Set());
  const [refreshingIds, setRefreshingIds] = useState<Set<string>>(new Set());

  // 进入主页时拉一次服务器收藏（后端在线时）
  useEffect(() => {
    if (!backendConnected) return;
    void fetchServerFavorites();
  }, [backendConnected, fetchServerFavorites]);

  const handleAddServer = async () => {
    const addr = serverAddress.trim();
    if (!addr || addingServer) return;
    setAddingServer(true);
    try {
      const ok = await addServerFavorite(serverName.trim(), addr);
      if (ok) {
        setServerName('');
        setServerAddress('');
        await fetchServerFavorites();
      }
    } finally {
      setAddingServer(false);
    }
  };

  const handleJoinServer = async (address: string) => {
    await joinServer(address);
  };

  const handleRemoveServer = async (id: string) => {
    await removeServerFavorite(id);
  };

  const handleRefreshServer = async (id: string) => {
    if (refreshingIds.has(id)) return;
    setRefreshingIds((prev) => new Set(prev).add(id));
    try {
      await refreshServerFavorite(id);
    } finally {
      setRefreshingIds((prev) => {
        const next = new Set(prev);
        next.delete(id);
        return next;
      });
    }
  };

  const handleOpenImportModal = async () => {
    if (showImportModal) return;
    setShowImportModal(true);
    setHistorySearch('');
    setHistoryNames({});
    setSelectedImport(new Set());
    const entries = await fetchServerHistory();
    setHistoryEntries(entries);

    // 历史可能几百条（多账号合并），一次性批量查名字会卡到整体超时。
    // 这里只解析最近的 N 条，且分块渐进填充——列表先秒显 IP，名字陆续补上。
    const RECENT = 30;
    const CHUNK = 12;
    const recent = entries.slice(0, RECENT);
    const names: Record<string, string> = {};
    for (let i = 0; i < recent.length; i += CHUNK) {
      const chunk = recent.slice(i, i + CHUNK);
      const infos = await queryServerBatch(chunk.map((e) => e.address));
      for (const e of chunk) {
        const info = infos[e.address];
        if (info?.ok && info.name) names[e.address] = info.name;
      }
      setHistoryNames({ ...names });
    }
  };

  const handleImportSelected = async () => {
    if (importingHistory || selectedImport.size === 0) return;
    setImportingHistory(true);
    try {
      const n = await importServerHistory({ addresses: Array.from(selectedImport) });
      if (n > 0) {
        showToast(`已导入 ${n} 个服务器`, 'info');
      } else {
        showToast('所选服务器都已收藏', 'info');
      }
      setShowImportModal(false);
      setSelectedImport(new Set());
    } finally {
      setImportingHistory(false);
    }
  };

  const handleToggleImportSelect = (address: string) => {
    setSelectedImport((prev) => {
      const next = new Set(prev);
      if (next.has(address)) next.delete(address);
      else next.add(address);
      return next;
    });
  };

  const handleClearServerHistory = async () => {
    const ok = await confirmDialog({
      title: '清空服务器历史',
      tone: 'warning',
      description: (
        <>
          将清空软件里的服务器历史列表（记录一个「清空时间点」，<strong>不会改动 Steam 文件</strong>）。
          之后 Steam 里新玩过的服务器会照常出现。
        </>
      ),
      confirmText: '清空历史',
    });
    if (!ok) return;
    const n = await clearServerHistory();
    if (n > 0) {
      setHistoryEntries([]);
      setHistoryNames({});
      setSelectedImport(new Set());
      showToast('已清空服务器历史', 'info');
    } else {
      showToast('没有可清空的历史记录', 'info');
    }
  };

  const handleClearServers = async () => {
    if (serverFavorites.length === 0) return;
    const ok = await confirmDialog({
      title: '清空服务器收藏',
      tone: 'warning',
      description: (
        <>
          将删除全部 <strong>{serverFavorites.length}</strong> 条服务器收藏，此操作不可撤销。
        </>
      ),
      confirmText: '清空',
    });
    if (!ok) return;
    const n = await clearServerFavorites();
    if (n > 0) {
      showToast(`已清空 ${n} 条收藏`, 'info');
    }
  };

  return (
    <div className="content-area home-page">
      {/* ── Hero ── */}
      <header className="home-hero">
        <div className="home-hero__main">
          <h1 className="home-title">主页</h1>
          <p
            className={`home-conclusion${
              report && issueKinds === 0 ? ' home-conclusion--ok' : ''
            }`}
          >
            {conclusion}
          </p>
          <div className="home-hero__badges">
            <span className={`home-chip${gameDetected ? ' home-chip--on' : ' home-chip--off'}`}>
              <span className="home-chip__dot" />
              {gameDetected ? '已检测到游戏' : '未检测到游戏'}
            </span>
            <span className="home-chip home-chip--muted">{gameStateLabel}</span>
            {scanning && (
              <span className="home-chip home-chip--scan">
                <span className="home-chip__spin" />
                正在扫描 Mod…
              </span>
            )}
            {report && (
              <span className="home-chip home-chip--muted">更新于 {formatTime(report.generated_at)}</span>
            )}
          </div>
        </div>

        {safeCount > 0 && (
          <div className="home-hero__acts">
            <button
              type="button"
              className="home-btn home-btn--primary"
              onClick={() => void handleFixAll()}
              disabled={diagnoseLoading}
            >
              一键处理
              <span className="home-btn__badge">{safeCount}</span>
            </button>
          </div>
        )}
      </header>

      {/* ── 等宽 ticker（控制台味道）── */}
      <div className="home-ticker">
        <span>MODS<b>{kpi ? kpi.mods_total : '--'}</b></span>
        <span>ENABLED<b>{kpi ? kpi.mods_enabled : '--'}</b></span>
        <span className={kpi && kpi.hard_conflict > 0 ? 'home-ticker__warn' : ''}>
          CONFLICTS<b>{kpi ? kpi.hard_conflict : '--'}</b>
        </span>
        <span>ISSUES<b>{totalItems}</b></span>
        <span className="home-ticker__spacer" />
        <span>更新于 {report ? formatTime(report.generated_at) : '—'}</span>
        <span>{VERSION_LABEL || 'v—'}</span>
      </div>

      <div className="home-body">
        <div className="home-main">
          {/* ── 仪表盘：健康环 + 构成条 ── */}
          <section className="home-dash">
            <div className="dash-card dash-card--health">
              <div className="dash-card__title">健康度</div>
              {kpi ? (
                <HealthRing score={score} grade={grade} tone={tone} />
              ) : (
                <div className="health-ring-placeholder">{showSkeleton ? '…' : '--'}</div>
              )}
              <div className="dash-card__hint">扣分制：闪退风险 / 真冲突 权重最高</div>
            </div>

            <div className="dash-card dash-card--dist">
              <div className="dash-card__title">问题构成</div>
              <div className="dash-bars">
                <div>
                  <div className="dash-bars__row-label">
                    <span>严重度分布</span>
                    <b>{sevTotal} 项</b>
                  </div>
                  <div className="sev-bar">
                    {sevTotal === 0 ? (
                      <span className="sev-bar__ok" />
                    ) : (
                      <>
                        {criticalItems > 0 && (
                          <span className="sev-bar__seg sev-bar__seg--critical" style={{ flexGrow: criticalItems }} />
                        )}
                        {warningItems > 0 && (
                          <span className="sev-bar__seg sev-bar__seg--warning" style={{ flexGrow: warningItems }} />
                        )}
                        {infoItems > 0 && (
                          <span className="sev-bar__seg sev-bar__seg--info" style={{ flexGrow: infoItems }} />
                        )}
                      </>
                    )}
                  </div>
                  <div className="sev-legend">
                    {sevTotal === 0 ? (
                      <span className="sev-legend__item">
                        <i className="sev-legend__dot sev-legend__dot--ok" />无问题
                      </span>
                    ) : (
                      <>
                        <span className="sev-legend__item">
                          <i className="sev-legend__dot sev-legend__dot--critical" />严重 {criticalItems}
                        </span>
                        <span className="sev-legend__item">
                          <i className="sev-legend__dot sev-legend__dot--warning" />警告 {warningItems}
                        </span>
                        <span className="sev-legend__item">
                          <i className="sev-legend__dot sev-legend__dot--info" />提示 {infoItems}
                        </span>
                      </>
                    )}
                  </div>
                </div>
                <div>
                  <div className="dash-bars__row-label">
                    <span>Mod 启用比例</span>
                    <b>{kpi ? `${kpi.mods_enabled}/${kpi.mods_total}` : '—'}</b>
                  </div>
                  <div className="ratio-bar">
                    <span style={{ width: `${enablePct}%` }} />
                  </div>
                </div>
              </div>
            </div>
          </section>

          {/* ── KPI ── */}
          <section className="home-panel">
            <div className="home-panel__head">
              <h2>健康指标</h2>
              <span className="home-panel__sub">概览</span>
            </div>

            <div className="home-kpi-grid">
              {showSkeleton
                ? Array.from({ length: KPI_TILES.length }).map((_, i) => (
                    <div key={i} className="home-kpi home-kpi--skeleton">
                      <span className="home-kpi__num">--</span>
                      <span className="home-kpi__label">载入中</span>
                    </div>
                  ))
                : report
                  ? KPI_TILES.map((tile) => {
                      const value = tile.get(report.kpi);
                      const tone = value === 0 ? 'zero' : tile.tone;
                      return (
                        <div key={tile.label} className={`home-kpi home-kpi--${tone}`} title={tile.hint}>
                          <span className="home-kpi__dot" />
                          <span className="home-kpi__num">{value}</span>
                          <span className="home-kpi__label">{tile.label}</span>
                        </div>
                      );
                    })
                  : Array.from({ length: KPI_TILES.length }).map((_, i) => (
                      <div key={i} className="home-kpi home-kpi--skeleton">
                        <span className="home-kpi__num">--</span>
                        <span className="home-kpi__label">暂无数据</span>
                      </div>
                    ))}

              {/* 存储占用：已启用 Mod 载入大小 + 素材库里全部 Mod 总大小 */}
              <div
                className="home-kpi home-kpi--size"
                title="启动占用：已启用 Mod 的载入大小（战役地图按需载入、不计入）"
              >
                <span className="home-kpi__dot" />
                <span className="home-kpi__num">{formatSize(loadSize)}</span>
                <span className="home-kpi__label">启动占用</span>
              </div>
              <div
                className="home-kpi home-kpi--size"
                title="Mod 总大小：素材库里所有 Mod 的总大小（含未启用与地图）"
              >
                <span className="home-kpi__dot" />
                <span className="home-kpi__num">{formatSize(totalSize)}</span>
                <span className="home-kpi__label">Mod 总大小</span>
              </div>
            </div>
          </section>

          {/* ── 问题处置 ── */}
          <section className="home-panel">
            <div className="home-panel__head">
              <h2>问题处置</h2>
              <span className="home-panel__sub">{issues.length} 项</span>
            </div>

            {report && report.addons_configured === false && (
              <div className="home-config-warn">
                <div className="home-config-warn__text">
                  <strong>尚未配置游戏 addons 目录</strong>
                  <p>{configIssue?.detail || '先在设置里指定 addons 路径，才能完整扫描。'}</p>
                </div>
                <button
                  type="button"
                  className="home-btn home-btn--primary home-btn--sm"
                  onClick={() => setPage('settings')}
                >
                  去设置
                </button>
              </div>
            )}

            {report && issues.length === 0 && (
              <div className="home-issues-empty">没有发现问题 · 一切正常</div>
            )}

            {!report && !showSkeleton && (
              <div className="home-issues-empty">暂无数据</div>
            )}

            <div className="home-issues">
              {visibleIssues.map((issue) => {
                const items = issue.items ?? [];
                const hasItems = items.length > 0;
                const open = expanded.has(issue.id);
                return (
                  <div
                    key={issue.id}
                    className={`issue-card issue-card--${issue.severity}`}
                  >
                    <div className="issue-card__head">
                      <span className={`issue-badge issue-badge--${issue.severity}`}>
                        {SEVERITY_LABEL[issue.severity]}
                      </span>
                      <span className="issue-card__title">{issue.title}</span>
                      {issue.count > 0 && <span className="issue-card__count">{issue.count}</span>}
                      <span className="issue-card__spacer" />
                      {hasItems && (
                        <button
                          type="button"
                          className="issue-card__toggle"
                          onClick={() => toggleExpand(issue.id)}
                          aria-expanded={open}
                        >
                          {open ? '收起' : `明细 (${items.length}${issue.items_truncated ? '+' : ''})`}
                        </button>
                      )}
                      {issue.fix && (
                        <button
                          type="button"
                          className={`issue-fix-btn${
                            issue.fix.safety === 'safe'
                              ? ' issue-fix-btn--primary'
                              : ' issue-fix-btn--ghost'
                          }`}
                          onClick={() => void handleFix(issue)}
                          disabled={diagnoseLoading}
                        >
                          {issue.fix.label}
                        </button>
                      )}
                    </div>

                    {issue.detail && <p className="issue-card__detail">{issue.detail}</p>}

                    {hasItems && (
                      <div className={`issue-items${open ? ' is-open' : ''}`}>
                        <div className="issue-items__inner">
                          <ul className="issue-items__list">
                            {items.map((item, idx) => (
                              <li key={idx} className="issue-item">
                                <div className="issue-item__row">
                                  <code className="issue-item__mod">{item.mod || item.path || '—'}</code>
                                  {item.other && <span className="issue-item__other">↔ {item.other}</span>}
                                  {item.risk && (
                                    <span className={`issue-item__risk issue-item__risk--${item.risk}`}>
                                      {item.risk}
                                    </span>
                                  )}
                                </div>
                                {item.reason && <p className="issue-item__reason">{item.reason}</p>}
                                {item.advice?.text && (
                                  <p className="issue-item__advice">建议：{item.advice.text}</p>
                                )}
                              </li>
                            ))}
                          </ul>
                          {issue.items_truncated && (
                            <div className="issue-items__more">还有更多条目未展示…</div>
                          )}
                        </div>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </section>
        </div>

        {/* ── 系统状态 ── */}
        <aside className="home-side">
          <section className="home-panel">
            <div className="home-panel__head">
              <h2>系统</h2>
              <span className="home-panel__sub">System</span>
            </div>

            <div className="home-sys">
              <div className="home-sys__row">
                <span>addons 配置</span>
                <span className={report ? (report.addons_configured ? 'is-ok' : 'is-bad') : 'is-muted'}>
                  {report ? (report.addons_configured ? '已配置' : '未配置') : '—'}
                </span>
              </div>
              <div className="home-sys__row">
                <span>对照基线</span>
                <span className={report ? (report.baseline.available ? 'is-ok' : 'is-warn') : 'is-muted'}>
                  {report ? (report.baseline.available ? '可用' : '不可用') : '—'}
                </span>
              </div>
              {report && !report.baseline.available && report.baseline.message && (
                <p className="home-sys__note">{report.baseline.message}</p>
              )}
              <div className="home-sys__row">
                <span>游戏状态</span>
                <span className={gameDetected ? 'is-ok' : 'is-muted'}>
                  {gameDetected ? gameStateLabel : '未检测到'}
                </span>
              </div>
              <div className="home-sys__row">
                <span>扫描</span>
                <span className={scanning ? 'is-warn' : 'is-ok'}>{scanning ? '扫描中…' : '空闲'}</span>
              </div>
              <div className="home-sys__row">
                <span>版本</span>
                <span className="is-muted">{VERSION_LABEL || '—'}</span>
              </div>
            </div>
          </section>

          {/* ── 服务器 ── */}
          <section className="home-panel">
            <div className="home-panel__head">
              <h2>服务器</h2>
              <div className="home-server__toolbar">
                <button
                  className="home-server__tool"
                  onClick={() => void handleOpenImportModal()}
                  disabled={importingHistory}
                  aria-label="从 Steam 历史筛选导入服务器"
                >
                  导入历史
                </button>
                {serverFavorites.length > 0 && (
                  <button
                    className="home-server__tool home-server__tool--danger"
                    onClick={() => void handleClearServers()}
                    aria-label="清空所有服务器收藏"
                  >
                    清空
                  </button>
                )}
              </div>
            </div>

            <div className="home-server">
              <div className="home-server__form">
                <input
                  className="home-server__input home-server__input--name"
                  type="text"
                  placeholder="备注名（可选）"
                  value={serverName}
                  onChange={(e) => setServerName(e.target.value)}
                  spellCheck={false}
                />
                <input
                  className="home-server__input home-server__input--addr"
                  type="text"
                  placeholder="IP:端口 或 域名:端口"
                  value={serverAddress}
                  onChange={(e) => setServerAddress(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') void handleAddServer();
                  }}
                  spellCheck={false}
                />
                <button
                  className="home-server__add"
                  onClick={() => void handleAddServer()}
                  disabled={addingServer || !serverAddress.trim()}
                  aria-label="收藏这个服务器"
                >
                  {addingServer ? '…' : '+'}
                </button>
              </div>

              <div className="home-server__list">
                {serverFavorites.length === 0 ? (
                  <div className="home-server__empty">
                    还没有收藏的服务器。点「导入历史」可从 Steam 历史筛选导入玩过的服务器。
                  </div>
                ) : (
                  serverFavorites.map((srv) => {
                    const displayName = srv.server_name || srv.name || srv.address;
                    return (
                      <div key={srv.id} className="home-server__item">
                        <div className="home-server__meta">
                          <span className="home-server__name" title={displayName}>{displayName}</span>
                          <span className="home-server__addr" title={srv.address}>{srv.address}</span>
                          {(srv.map || (srv.players != null && srv.max_players != null) || srv.ping_ms != null) && (
                            <span className="home-server__status">
                              {srv.map && <span className="home-server__map">{srv.map}</span>}
                              {srv.players != null && srv.max_players != null && (
                                <span className="home-server__players">
                                  {srv.map ? ' · ' : ''}{srv.players}/{srv.max_players} 人
                                </span>
                              )}
                              {srv.ping_ms != null && (
                                <span
                                  className={`home-server__ping${
                                    srv.ping_ms < 80 ? ' is-good' : srv.ping_ms < 150 ? ' is-mid' : ' is-bad'
                                  }`}
                                >
                                  {(srv.map || (srv.players != null && srv.max_players != null)) ? ' · ' : ''}{srv.ping_ms}ms
                                </span>
                              )}
                            </span>
                          )}
                        </div>
                        <button
                          className="home-server__refresh"
                          onClick={() => void handleRefreshServer(srv.id)}
                          disabled={refreshingIds.has(srv.id)}
                          aria-label="刷新服务器信息"
                        >
                          {refreshingIds.has(srv.id) ? '…' : '⟳'}
                        </button>
                        <button
                          className="home-server__join"
                          onClick={() => void handleJoinServer(srv.address)}
                          aria-label="通过 Steam 加入这个服务器"
                        >
                          加入
                        </button>
                        <button
                          className="home-server__del"
                          onClick={() => void handleRemoveServer(srv.id)}
                          aria-label="删除收藏"
                        >
                          ✕
                        </button>
                      </div>
                    );
                  })
                )}
              </div>
            </div>
          </section>
        </aside>
      </div>

      {showImportModal && (
        <div
          className="modal-overlay"
          onClick={() => {
            if (importingHistory) return;
            setShowImportModal(false);
            setSelectedImport(new Set());
          }}
        >
          <div className="modal-content modal-content--wide" onClick={(e) => e.stopPropagation()}>
            <h3>从 Steam 历史导入服务器</h3>
            <input
              type="text"
              className="modal-input"
              placeholder="搜索服务器名或地址..."
              value={historySearch}
              onChange={(e) => setHistorySearch(e.target.value)}
              autoFocus
              spellCheck={false}
            />
            <div className="add-mods-list">
              {(() => {
                const q = historySearch.trim().toLowerCase();
                const filtered = historyEntries.filter((h) => {
                  if (!q) return true;
                  const name = historyNames[h.address] || '';
                  return h.address.toLowerCase().includes(q) || name.toLowerCase().includes(q);
                });
                if (filtered.length === 0) {
                  return (
                    <div className="add-mods-empty">
                      {historyEntries.length === 0 ? '没有读到 Steam 历史' : '没有匹配的服务器'}
                    </div>
                  );
                }
                return filtered.map((h) => {
                  const checked = selectedImport.has(h.address);
                  const name = historyNames[h.address];
                  return (
                    <label
                      key={h.address}
                      className={`add-mods-item${checked ? ' add-mods-item--checked' : ''}`}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => handleToggleImportSelect(h.address)}
                      />
                      <span className="add-mods-item__name" title={name ? `${name} · ${h.address}` : h.address}>
                        {name ? (
                          <>
                            <span className="add-mods-item__title">{name}</span>
                            <span className="add-mods-item__addr">{h.address}</span>
                          </>
                        ) : (
                          h.address
                        )}
                      </span>
                      <span className="add-mods-item__tag">
                        {new Date(h.last_played * 1000).toLocaleString('zh-CN', {
                          month: 'numeric',
                          day: 'numeric',
                          hour: '2-digit',
                          minute: '2-digit',
                        })}
                      </span>
                    </label>
                  );
                });
              })()}
            </div>
            <div className="modal-actions">
              <button
                className="modal-btn modal-btn-cancel"
                disabled={importingHistory}
                onClick={() => void handleClearServerHistory()}
                style={{ marginRight: 'auto' }}
              >
                清空历史
              </button>
              <button
                className="modal-btn modal-btn-cancel"
                disabled={importingHistory}
                onClick={() => {
                  setShowImportModal(false);
                  setSelectedImport(new Set());
                }}
              >
                取消
              </button>
              <button
                className="modal-btn modal-btn-primary"
                disabled={importingHistory || selectedImport.size === 0}
                onClick={() => void handleImportSelected()}
              >
                {importingHistory
                  ? '导入中…'
                  : `导入选中${selectedImport.size > 0 ? `（${selectedImport.size}）` : ''}`}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
