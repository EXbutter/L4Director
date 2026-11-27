import { useEffect, useMemo, useRef, useState } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { useStore } from '../store/useStore';
import type { DiagnoseIssue, DiagnoseKpi } from '../store/useStore';
import { confirmDialog } from './ConfirmDialog';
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

export function HomePage() {
  const {
    diagnoseReport,
    diagnoseLoading,
    runDiagnose,
    fixIssue,
    fixAllSafe,
    scanning,
    status,
    gameState,
    setPage,
    launchGame,
    backendConnected,
    mods,
  } = useStore(
    useShallow((s) => ({
      diagnoseReport: s.diagnoseReport,
      diagnoseLoading: s.diagnoseLoading,
      runDiagnose: s.runDiagnose,
      fixIssue: s.fixIssue,
      fixAllSafe: s.fixAllSafe,
      scanning: s.scanning,
      status: s.status,
      gameState: s.gameState,
      setPage: s.setPage,
      launchGame: s.launchGame,
      backendConnected: s.backendConnected,
      mods: s.mods,
    }))
  );

  // 展开中的问题卡 id 集合
  const [expanded, setExpanded] = useState<Set<string>>(new Set());

  // ── 实时刷新 ─────────────────────────────────────────────────────────
  // 体检报告不能只在挂载时拉一次（否则启动扫描没跑完就抓、或从别的页改完再回来，
  // 数字永远是旧的）。这里用「Mod 列表轻量指纹」做事件触发 + 停留时定期复查：
  //   1) 扫描完成（scanning true→false）、启停/增删/冲突变化 → 指纹变 → 防抖重拉；
  //   2) 停留首页时每 8s 复查一次，接住 addonlist 漂移、游戏退出回写、外部文件变化。
  const modSig = useMemo(() => {
    let enabled = 0, conflict = 0, miss = 0, dup = 0, unread = 0;
    for (const m of mods) {
      if (m.enabled) enabled += 1;
      if (m.enabled && m.conflicts && m.conflicts.length > 0) conflict += 1;
      if (m.missing_addoninfo) miss += 1;
      if (m.duplicates && m.duplicates.length > 0) dup += 1;
      if (m.unreadable) unread += 1;
    }
    return `${mods.length}:${enabled}:${conflict}:${miss}:${dup}:${unread}`;
  }, [mods]);

  const lastSigRef = useRef('');
  const loadingRef = useRef(false);
  useEffect(() => {
    loadingRef.current = diagnoseLoading;
  }, [diagnoseLoading]);

  // 事件驱动：扫描完成 / Mod 指纹变化时防抖重拉（机器不变就不重拉，防抖动与自激）
  useEffect(() => {
    if (!backendConnected || scanning) return;
    if (lastSigRef.current === modSig) return;
    lastSigRef.current = modSig;
    const t = window.setTimeout(() => {
      if (!loadingRef.current) void runDiagnose();
    }, 300);
    return () => window.clearTimeout(t);
  }, [backendConnected, scanning, modSig, runDiagnose]);

  // 停留首页时定期复查，让控制台「活着」（静默：不点亮「重新体检」按钮）
  useEffect(() => {
    if (!backendConnected) return;
    let busy = false;
    const id = window.setInterval(() => {
      if (document.hidden || scanning || loadingRef.current || busy) return;
      busy = true;
      void runDiagnose(true).finally(() => {
        busy = false;
      });
    }, 8000);
    return () => window.clearInterval(id);
  }, [backendConnected, scanning, runDiagnose]);

  const report = diagnoseReport;
  const summary = report?.summary ?? { critical: 0, warning: 0, info: 0 };
  const totalIssues = summary.critical + summary.warning + summary.info;
  const conclusion = report
    ? totalIssues === 0
      ? '状态良好，未发现问题'
      : `发现 ${totalIssues} 个需处理的问题，其中 ${summary.critical} 个严重`
    : diagnoseLoading
      ? '正在体检…'
      : '尚未体检，点击右侧「重新体检」开始';

  const issues = report?.issues ?? [];
  const configIssue = issues.find((i) => i.id === 'no_addons');
  const safeCount = issues.filter((i) => i.fix && i.fix.safety === 'safe').length;

  const gameDetected = Boolean(status?.game_detected);
  const gameStateLabel =
    gameState === 'running' ? '游戏中' : gameState === 'launching' ? '正在启动…' : '游戏未运行';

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
      title: '全部处理安全项',
      tone: 'primary',
      description: (
        <>
          {'将依次处理 '}
          <strong>{safeCount}</strong>
          {' 个安全修复项。完成后会自动重新体检。'}
        </>
      ),
      confirmText: '开始处理',
    });
    if (!ok) return;
    await fixAllSafe();
  };

  return (
    <div className="content-area home-page">
      {/* ── Hero ── */}
      <header className="home-hero">
        <div className="home-hero__main">
          <div className="home-kicker">MOD CHECKUP</div>
          <h1 className="home-title">Mod 体检 · 控制台</h1>
          <p
            className={`home-conclusion${
              report && totalIssues === 0 ? ' home-conclusion--ok' : ''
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

        <div className="home-hero__acts">
          {safeCount > 0 && (
            <button
              type="button"
              className="home-btn home-btn--primary"
              onClick={() => void handleFixAll()}
              disabled={diagnoseLoading}
            >
              全部处理安全项
              <span className="home-btn__badge">{safeCount}</span>
            </button>
          )}
          <button
            type="button"
            className="home-btn home-btn--ghost"
            onClick={() => void runDiagnose()}
            disabled={diagnoseLoading}
          >
            {diagnoseLoading ? (
              <>
                <span className="home-btn__spin" />
                体检中…
              </>
            ) : (
              '重新体检'
            )}
          </button>
        </div>
      </header>

      <div className="home-body">
        <div className="home-main">
          {/* ── KPI ── */}
          <section className="home-panel">
            <div className="home-panel__head">
              <h2>健康指标</h2>
              <span className="home-panel__sub">KPI</span>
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
                  <p>{configIssue?.detail || '先在设置里指定 addons 路径，体检才能完整扫描。'}</p>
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
              <div className="home-issues-empty">还没有体检报告</div>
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

        {/* ── 系统 · 快捷 ── */}
        <aside className="home-side">
          <section className="home-panel">
            <div className="home-panel__head">
              <h2>系统 · 快捷</h2>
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
            </div>

            <div className="home-quick">
              <button type="button" className="home-quick__btn" onClick={() => setPage('my-mods')}>
                我的 Mod
              </button>
              <button type="button" className="home-quick__btn" onClick={() => setPage('packs')}>
                整合包
              </button>
              <button type="button" className="home-quick__btn" onClick={() => setPage('workshop')}>
                创意工坊
              </button>
              <button
                type="button"
                className="home-quick__btn home-quick__btn--accent"
                onClick={() => void launchGame()}
                disabled={gameState !== 'idle'}
              >
                {gameState === 'launching' ? '正在启动…' : gameState === 'running' ? '游戏中' : '启动游戏'}
              </button>
            </div>
          </section>
        </aside>
      </div>
    </div>
  );
}
