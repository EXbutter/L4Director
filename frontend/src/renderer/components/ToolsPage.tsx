/**
 * 工具页（v1.4.0）：第一个工具是「DXVK 一键安装」。
 *
 * 设计：工具以「卡片」形式排列，每个工具一张卡（标题 + 说明 + 状态 + 动作）。
 * DXVK 安装/卸载在后端后台线程执行，前端 1s 轮询一次状态，busy 时显示进度条，
 * 完成后根据 installed / error 刷新结论。
 */
import { useEffect, useRef, useState } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { useStore } from '../store/useStore';
import { showToast } from './Toast';
import { confirmDialog } from './ConfirmDialog';
import './ToolsPage.scss';

const DXVK_PHASE_LABEL: Record<string, string> = {
  idle: '空闲',
  download: '正在下载 DXVK…',
  extract: '正在解压…',
  backup: '正在备份原 DLL…',
  install: '正在写入游戏目录…',
  uninstall: '正在卸载…',
  done: '完成',
  error: '出错了',
};

const EIGHT_PHASE_LABEL: Record<string, string> = {
  idle: '空闲',
  fetch: '正在查询工坊…',
  download: '正在下载 8 人 Mod…',
  install: '正在安装…',
  config: '正在写入配置…',
  uninstall: '正在卸载…',
  unconfig: '正在还原配置…',
  done: '完成',
  error: '出错了',
};

const L4N_PHASE_LABEL: Record<string, string> = {
  idle: '空闲',
  fetch: '正在查询工坊…',
  download: '正在下载 L4N Mod…',
  extract: '正在解压覆盖到游戏目录…',
  uninstall: '正在卸载还原…',
  done: '完成',
  error: '出错了',
};

function fmtBytes(n: number): string {
  if (!n || n < 0) return '';
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

/**
 * 版本选择行（DXVK / SourceMod 共用）。
 * 原生 <select> 展开时弹的是操作系统列表（白底、系统字体、位置由 OS 决定），
 * 和整套主题 UI 完全两套观感 —— 这里换成自绘菜单（对齐工坊页 WkDropdown 的样式）。
 * 版本列表可能很长（SourceMod 有几十个滚动构建），菜单限高 + 内部滚动。
 * 传入 installedVersion 时，菜单里会标出「当前已安装」的那一项，方便一眼看出要换到哪个。
 */
function VersionSelect({
  versions,
  selected,
  installedVersion,
  onSelect,
  onOpen,
  loading,
  error,
}: {
  versions: { version: string; tag: string; size: number; local_only?: boolean }[];
  selected: string | null;
  installedVersion?: string | null;
  onSelect: (version: string) => void;
  /** 打开下拉时才去后端拉最新列表（避免打开工具页就打 GitHub） */
  onOpen?: () => void;
  loading?: boolean;
  error?: string | null;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  const handleToggle = () => {
    setOpen((v) => {
      const next = !v;
      if (next) onOpen?.();
      return next;
    });
  };

  useEffect(() => {
    if (!open) return;
    const onDoc = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', onDoc);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDoc);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  // 列表还没拉到但能打开（用户点了就会去拉）——不要因为空列表整块消失
  if (versions.length === 0 && !onOpen) return null;
  const current = selected || versions[0]?.version || '';

  return (
    <div className="tool-version">
      <label className="tool-version__label">
        版本
        <div className="tool-dd" ref={ref}>
          <button
            type="button"
            className={`tool-dd__btn${open ? ' is-open' : ''}`}
            onClick={handleToggle}
            aria-haspopup="listbox"
            aria-expanded={open}
          >
            <span>
              {current || (loading ? '获取中…' : '选择版本')}
              {(() => {
                const v = versions.find((x) => x.version === current);
                return v?.size ? `（${fmtBytes(v.size)}）` : '';
              })()}
            </span>
            <svg className="tool-dd__arrow" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" width="12" height="12">
              <path d="M6 9l6 6 6-6" />
            </svg>
          </button>
          {open && (
            <div className="tool-dd__menu" role="listbox">
              {loading && versions.length === 0 && (
                <div className="tool-dd__opt" aria-disabled="true">
                  <span>正在获取最新版本…</span>
                </div>
              )}
              {!loading && versions.length === 0 && (
                <div className="tool-dd__opt" aria-disabled="true">
                  <span>{error ? `获取失败：${error}` : '没有可用版本'}</span>
                </div>
              )}
              {versions.map((v) => {
                const on = v.version === current;
                const isInstalled = v.version === installedVersion;
                return (
                  <button
                    key={v.tag}
                    type="button"
                    role="option"
                    aria-selected={on}
                    className={`tool-dd__opt${on ? ' active' : ''}${isInstalled ? ' is-installed' : ''}`}
                    onClick={() => {
                      onSelect(v.version);
                      setOpen(false);
                    }}
                  >
                    <span>
                      {v.version}{v.size ? `（${fmtBytes(v.size)}）` : ''}
                      {isInstalled && <em className="tool-dd__installed">已安装</em>}
                    </span>
                    {on && (
                      <svg className="tool-dd__check" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
                        <path d="M20 6L9 17l-5-5" />
                      </svg>
                    )}
                  </button>
                );
              })}
            </div>
          )}
        </div>
      </label>
      <span className="tool-version__hint">下载前自动测速，选最快源</span>
    </div>
  );
}

function EightPlayersCard() {
  const {
    eightPlayersInfo, fetchEightPlayers, installEightPlayers, uninstallEightPlayers, cancelEightPlayers,
    fetchEightPlayersVersions, selectEightPlayersVersion, switchEightPlayersSourcemod,
  } = useStore(
    useShallow((s) => ({
      eightPlayersInfo: s.eightPlayersInfo,
      fetchEightPlayers: s.fetchEightPlayers,
      installEightPlayers: s.installEightPlayers,
      uninstallEightPlayers: s.uninstallEightPlayers,
      cancelEightPlayers: s.cancelEightPlayers,
      fetchEightPlayersVersions: s.fetchEightPlayersVersions,
      selectEightPlayersVersion: s.selectEightPlayersVersion,
      switchEightPlayersSourcemod: s.switchEightPlayersSourcemod,
    })),
  );

  useEffect(() => {
    void fetchEightPlayers();
    // 版本列表等用户点开下拉再拉（onOpen），不在挂载时打 GitHub
    const id = window.setInterval(() => void fetchEightPlayers(), 1000);
    return () => window.clearInterval(id);
  }, [fetchEightPlayers]);

  const info = eightPlayersInfo;
  const busy = !!info?.busy;
  const installed = !!info?.installed;
  const configured = !!info?.cfg_configured;
  const smInstalled = !!info?.sourcemod_installed;
  const smVersion = info?.sourcemod_version;
  const mmInstalled = !!info?.metamod_installed;
  const mmVersion = info?.metamod_version;
  const l4dtoolzInstalled = !!info?.l4dtoolz_installed;
  const l4dtoolzVersion = info?.l4dtoolz_version;
  const rmcInstalled = !!info?.l4d2_rmc_installed;
  const phase = info?.phase || 'idle';
  const hasGame = !!info?.vpk_path;
  const progress = info && info.percent >= 0 ? Math.min(100, info.percent) : null;
  // 是否选中了一个「与当前已装不同」的 SourceMod 版本 → 需要「更换版本」
  const selectedSm = info?.selected_version || null;
  const canSwitchVersion = smInstalled && !!smVersion && !!selectedSm && selectedSm !== smVersion;

  const handleInstall = async () => {
    if (busy) return;
    const ok = await confirmDialog({
      title: '安装 8 人插件',
      tone: 'warning',
      description: (
        <>
          会完成六步：① 下载创意工坊 <strong>Eight-person mod</strong>（ID {info?.workshop_id || '2539311505'}）；
          ② 安装 <strong>MetaMod</strong>（插件加载器，SourceMod 的前提）；
          ③ 安装 <strong>SourceMod</strong>；
          ④ 安装 <strong>l4dtoolz</strong>（解锁人数上限的扩展）；
          ⑤ 安装 <strong>l4d2_rmc + l4d2_unreservelobby</strong>（多人 + 自动大厅插件）；
          ⑥ 写入 <code>sv_maxplayers 8</code>、<code>sv_force_unreserved 1</code> 等配置。
        </>
      ),
      note: 'MetaMod 与 l4dtoolz 是真正让引擎认 8 人的关键；之前漏装 MetaMod 会导致 plugin_print 为空。写前会备份，卸载可还原。',
      confirmText: '开始安装',
    });
    if (!ok) return;
    const err = await installEightPlayers();
    if (!err) void fetchEightPlayers();
  };

  // 已安装时「更换 SourceMod 版本」：只重装 SourceMod，不重下 VPK / 不重装其它组件
  const handleSwitchVersion = async () => {
    if (busy || !canSwitchVersion) return;
    const ok = await confirmDialog({
      title: '更换 SourceMod 版本',
      tone: 'warning',
      description: (
        <>
          将 SourceMod 从 <strong>{smVersion}</strong> 更换为 <strong>{selectedSm}</strong>。
          其余组件（8 人 Mod VPK / MetaMod / l4dtoolz / l4d2_rmc / 配置）保持不变，只重装 SourceMod。
        </>
      ),
      note: '写前会备份；若游戏运行中请先退出，插件 DLL 被占用会导致写入失败。',
      confirmText: '更换版本',
    });
    if (!ok) return;
    const err = await switchEightPlayersSourcemod();
    if (!err) void fetchEightPlayers();
  };

  const handleUninstall = async () => {
    if (busy) return;
    const ok = await confirmDialog({
      title: '卸载 8 人插件',
      tone: 'warning',
      description: '将移除 8 人 Mod VPK、SourceMod、l4dtoolz、l4d2_rmc 与相关配置，并从 autoexec.cfg 删除本工具写入的区块（备份可还原）。',
      confirmText: '卸载',
    });
    if (!ok) return;
    const err = await uninstallEightPlayers();
    if (!err) void fetchEightPlayers();
  };

  return (
    <div className="tool-card">
      <div className="tool-card__head">
        <div className="tool-card__title">
          <span className="tool-card__glyph">8</span>
          <div>
            <h3>8 人插件</h3>
            <p>8 人房间 Mod + SourceMod + l4dtoolz 扩容，一键装齐</p>
          </div>
        </div>
        <span className={`tool-card__state${installed ? ' is-on' : ''}`}>
          {busy ? '运行中' : installed ? (configured ? '已安装+已配置' : '已安装') : '未安装'}
        </span>
      </div>

      <div className="tool-card__body">
        {!hasGame ? (
          <div className="tool-card__hint tool-card__hint--warn">
            找不到 addons 目录，请先在「设置」里配置 Addons 目录。
          </div>
        ) : (
          <>
            {/* 明确显示「按设置里的游戏目录」装到哪里，避免用户怀疑装错盘 */}
            <div className="tool-card__path" title={info?.game_dir || ''}>
              游戏目录：{info?.game_dir || '未知'}
            </div>
            <div className="tool-card__path" title={info?.vpk_path || ''}>
              {info?.vpk_path}
            </div>
            <div className="tool-card__path" title={info?.sourcemod_dir || ''}>
              MetaMod：{mmInstalled ? (mmVersion ? `已安装 ${mmVersion}` : '已安装') : '未安装'}
              ；SourceMod：{smInstalled ? (smVersion ? `已安装 ${smVersion}` : '已安装') : '未安装'}
            </div>
            <div className="tool-card__path">
              l4dtoolz：{l4dtoolzInstalled ? (l4dtoolzVersion ? `已安装 ${l4dtoolzVersion}` : '已安装') : '未安装'}
              ；l4d2_rmc：{rmcInstalled ? '已安装' : '未安装'}
            </div>
            <VersionSelect
              versions={info?.versions || []}
              selected={info?.selected_version || null}
              installedVersion={smVersion}
              onSelect={(v) => void selectEightPlayersVersion(v)}
              onOpen={() => void fetchEightPlayersVersions()}
            />
          </>
        )}

        {busy && (
          <div className="tool-card__progress">
            <div className="tool-card__progress-label">
              <span>{EIGHT_PHASE_LABEL[phase] || phase}</span>
              <span>
                {progress !== null
                  ? `${progress.toFixed(0)}%`
                  : info?.downloaded
                    ? fmtBytes(info.downloaded)
                    : ''}
              </span>
            </div>
            <div className="tool-card__track">
              <span
                className="tool-card__fill"
                style={progress !== null ? { width: `${Math.max(2, progress)}%` } : undefined}
              />
            </div>
            {phase === 'download' && (
              <button className="tool-card__cancel" onClick={() => void cancelEightPlayers()}>
                取消
              </button>
            )}
          </div>
        )}

        {!busy && info?.error && (
          <div className="tool-card__hint tool-card__hint--error">{info.error}</div>
        )}

        {!busy && installed && (
          <div className="tool-card__hint tool-card__hint--warn">
            装好后务必用 <code>-insecure</code> 启动游戏（否则引擎会拒载未签名插件，报「No valid
            signature found」）。用左侧「启动游戏」按钮会自动带上，Steam 直接启动则需在启动项里加。
          </div>
        )}
      </div>

      <div className="tool-card__actions">
        {!installed ? (
          <button
            className="tool-btn tool-btn--primary"
            onClick={() => void handleInstall()}
            disabled={busy || !hasGame}
            aria-label={!hasGame ? '请先配置 Addons 目录' : '下载并安装 8 人插件'}
          >
            一键安装
          </button>
        ) : (
          <>
            {canSwitchVersion && (
              <button
                className="tool-btn tool-btn--primary"
                onClick={() => void handleSwitchVersion()}
                disabled={busy}
                aria-label={`将 SourceMod 从 ${smVersion} 更换为 ${selectedSm}`}
              >
                更换版本
              </button>
            )}
            <button className="tool-btn" onClick={() => void handleUninstall()} disabled={busy}>
              卸载
            </button>
          </>
        )}
        <span className="tool-card__footnote">
          8 人 Mod + SourceMod 最新稳定版 + 联机配置，全程备份可回退。
        </span>
      </div>
    </div>
  );
}

function DxvkCard() {
  const {
    dxvkInfo, fetchDxvk, installDxvk, uninstallDxvk, cancelDxvk,
    fetchDxvkVersions, selectDxvkVersion,
  } = useStore(
    useShallow((s) => ({
      dxvkInfo: s.dxvkInfo,
      fetchDxvk: s.fetchDxvk,
      installDxvk: s.installDxvk,
      uninstallDxvk: s.uninstallDxvk,
      cancelDxvk: s.cancelDxvk,
      fetchDxvkVersions: s.fetchDxvkVersions,
      selectDxvkVersion: s.selectDxvkVersion,
    })),
  );

  // 挂载时拉一次，之后 1s 轮询（后端状态是内存态，只有 busy 时才有变化，轮询开销极低）
  // 版本列表**不在这里拉**：等用户点开「版本」下拉时再拉（见 VersionSelect 的 onOpen），
  // 避免一进工具页就打 GitHub API。
  useEffect(() => {
    void fetchDxvk();
    const id = window.setInterval(() => void fetchDxvk(), 1000);
    return () => window.clearInterval(id);
  }, [fetchDxvk]);

  const info = dxvkInfo;
  const busy = !!info?.busy;
  const installed = info?.installed;
  const phase = info?.phase || 'idle';
  const hasGame = !!info?.bin_dir;
  const progress = info && info.percent >= 0 ? Math.min(100, info.percent) : null;
  // 选中了与当前已装不同的 DXVK 版本 → 需要「更换版本」
  const selectedDxvk = info?.selected_version || null;
  const canSwitchVersion = !!installed && !!selectedDxvk && selectedDxvk !== installed;

  const handleInstall = async () => {
    if (busy) return;
    const ok = await confirmDialog({
      title: '安装 DXVK',
      tone: 'warning',
      description: (
        <>
          会把 <strong>d3d9.dll / dxgi.dll</strong> 等放进 <code>{info?.bin_dir || '游戏根目录'}</code>（与 left4dead2.exe 同级），
          让 L4D2 用 D3D9→Vulkan 转译渲染。
        </>
      ),
      note: '安装前会先备份同目录下已有的同名 DLL；卸载可还原。若游戏运行中请先退出。',
      confirmText: '开始安装',
    });
    if (!ok) return;
    const err = await installDxvk();
    if (!err) void fetchDxvk();
  };

  // 已安装时「更换 DXVK 版本」：复用安装流程，重新下载并覆盖 DLL（安装前仍会备份）
  const handleSwitchVersion = async () => {
    if (busy || !canSwitchVersion) return;
    const ok = await confirmDialog({
      title: '更换 DXVK 版本',
      tone: 'warning',
      description: (
        <>
          将 DXVK 从 <strong>{installed}</strong> 更换为 <strong>{selectedDxvk}</strong>。
          会重新下载并覆盖 <code>d3d9.dll / dxgi.dll</code> 等 DLL。
        </>
      ),
      note: '覆盖前会先备份当前 DLL；卸载可还原。若游戏运行中请先退出。',
      confirmText: '更换版本',
    });
    if (!ok) return;
    const err = await installDxvk();
    if (!err) void fetchDxvk();
  };

  const handleUninstall = async () => {
    if (busy) return;
    const ok = await confirmDialog({
      title: '卸载 DXVK',
      tone: 'warning',
      description: '将删除 DXVK 的 DLL，并从备份还原游戏原有文件。',
      confirmText: '卸载',
    });
    if (!ok) return;
    const err = await uninstallDxvk();
    if (!err) void fetchDxvk();
  };

  return (
    <div className="tool-card">
      <div className="tool-card__head">
        <div className="tool-card__title">
          <span className="tool-card__glyph">D</span>
          <div>
            <h3>DXVK</h3>
            <p>Direct3D 9 → Vulkan 转译层（Linux 项目，Windows 上可选装）</p>
          </div>
        </div>
        <span className={`tool-card__state${installed ? ' is-on' : ''}`}>
          {busy ? '运行中' : installed ? `已安装 ${installed}` : '未安装'}
        </span>
      </div>

      <div className="tool-card__body">
        {!hasGame ? (
          <div className="tool-card__hint tool-card__hint--warn">
            找不到游戏根目录（left4dead2.exe 所在目录），请先在「设置」里配置 Addons 目录。
          </div>
        ) : (
          <>
            <div className="tool-card__path" title={info?.game_dir || ''}>
              游戏目录：{info?.game_dir || '未知'}
            </div>
            <div className="tool-card__path" title={info?.bin_dir || ''}>
              DLL 落点：{info?.bin_dir}
            </div>
          </>
        )}

        <VersionSelect
          versions={info?.versions || []}
          selected={info?.selected_version || null}
          installedVersion={installed}
          onSelect={(v) => void selectDxvkVersion(v)}
          onOpen={() => void fetchDxvkVersions()}
          error={info?.versions_error ?? null}
        />

        {busy && (
          <div className="tool-card__progress">
            <div className="tool-card__progress-label">
              <span>{DXVK_PHASE_LABEL[phase] || phase}</span>
              <span>
                {progress !== null
                  ? `${progress.toFixed(0)}%`
                  : info?.downloaded
                    ? fmtBytes(info.downloaded)
                    : ''}
              </span>
            </div>
            <div className="tool-card__track">
              <span
                className="tool-card__fill"
                style={
                  progress !== null
                    ? { width: `${Math.max(2, progress)}%` }
                    : undefined
                }
              />
            </div>
            {phase === 'download' && (
              <button className="tool-card__cancel" onClick={() => void cancelDxvk()}>
                取消
              </button>
            )}
          </div>
        )}

        {!busy && info?.error && (
          <div className="tool-card__hint tool-card__hint--error">{info.error}</div>
        )}
      </div>

      <div className="tool-card__actions">
        {!installed ? (
          <button
            className="tool-btn tool-btn--primary"
            onClick={() => void handleInstall()}
            disabled={busy || !hasGame}
            aria-label={!hasGame ? '请先配置 Addons 目录' : '下载并安装 DXVK'}
          >
            一键安装
          </button>
        ) : (
          <>
            {canSwitchVersion && (
              <button
                className="tool-btn tool-btn--primary"
                onClick={() => void handleSwitchVersion()}
                disabled={busy}
                aria-label={`将 DXVK 从 ${installed} 更换为 ${selectedDxvk}`}
              >
                更换版本
              </button>
            )}
            <button
              className="tool-btn"
              onClick={() => void handleUninstall()}
              disabled={busy}
            >
              卸载
            </button>
          </>
        )}
        <span className="tool-card__footnote">
          安装前自动备份原 DLL；卸载从备份还原，绝不删除你的文件。
        </span>
      </div>
    </div>
  );
}

function L4nCard() {
  const { l4nInfo, fetchL4n, installL4n, uninstallL4n, cancelL4n } = useStore(
    useShallow((s) => ({
      l4nInfo: s.l4nInfo,
      fetchL4n: s.fetchL4n,
      installL4n: s.installL4n,
      uninstallL4n: s.uninstallL4n,
      cancelL4n: s.cancelL4n,
    })),
  );

  useEffect(() => {
    void fetchL4n();
    const id = window.setInterval(() => void fetchL4n(), 1000);
    return () => window.clearInterval(id);
  }, [fetchL4n]);

  const info = l4nInfo;
  const busy = !!info?.busy;
  const installed = !!info?.installed;
  const phase = info?.phase || 'idle';
  const hasGame = !!info?.game_dir;
  const progress = info && info.percent >= 0 ? Math.min(100, info.percent) : null;

  const handleInstall = async () => {
    if (busy) return;
    const ok = await confirmDialog({
      title: '安装 L4N Mod',
      tone: 'warning',
      description: (
        <>
          下载创意工坊 <strong>L4N Mod</strong>（ID 3558049615），并把其中的所有内容
          <strong> 解压覆盖到游戏根目录</strong>（left4dead2.exe 所在目录）。
          这正是作者安装指南里「把 vpk 改名 zip 解压覆盖到游戏根目录」那一步的自动化。
        </>
      ),
      note: '覆盖前会先把被覆盖的文件备份到 l4n_backup/，并记录清单；卸载可精确还原、删除新增文件。游戏运行中请先退出，否则文件被占用会导致写入失败。',
      confirmText: '开始安装',
    });
    if (!ok) return;
    const err = await installL4n();
    if (!err) void fetchL4n();
  };

  const handleUninstall = async () => {
    if (busy) return;
    const ok = await confirmDialog({
      title: '卸载 L4N Mod',
      tone: 'warning',
      description: '将还原安装时被覆盖的原始文件，并删除安装时新增的文件（依据备份清单精确回退）。',
      confirmText: '卸载',
    });
    if (!ok) return;
    const err = await uninstallL4n();
    if (!err) void fetchL4n();
  };

  return (
    <div className="tool-card">
      <div className="tool-card__head">
        <div className="tool-card__title">
          <span className="tool-card__glyph">L4N</span>
          <div>
            <h3>L4N Mod</h3>
            <p>L4N 大修模组，一键下载并解压覆盖到游戏根目录</p>
          </div>
        </div>
        <span className={`tool-card__state${installed ? ' is-on' : ''}`}>
          {busy ? '运行中' : installed ? '已安装' : '未安装'}
        </span>
      </div>

      <div className="tool-card__body">
        {!hasGame ? (
          <div className="tool-card__hint tool-card__hint--warn">
            找不到游戏根目录（left4dead2.exe 所在目录），请先在「设置」里配置 Addons 目录。
          </div>
        ) : (
          <div className="tool-card__path" title={info?.game_dir || ''}>
            游戏目录：{info?.game_dir}
            {installed && info?.file_count ? ` · 已写入 ${info.file_count} 个文件` : ''}
          </div>
        )}

        {busy && (
          <div className="tool-card__progress">
            <div className="tool-card__progress-label">
              <span>{L4N_PHASE_LABEL[phase] || phase}</span>
              <span>
                {progress !== null
                  ? `${progress.toFixed(0)}%`
                  : info?.downloaded
                    ? fmtBytes(info.downloaded)
                    : ''}
              </span>
            </div>
            <div className="tool-card__track">
              <span
                className="tool-card__fill"
                style={progress !== null ? { width: `${Math.max(2, progress)}%` } : undefined}
              />
            </div>
            {(phase === 'download' || phase === 'extract') && (
              <button className="tool-card__cancel" onClick={() => void cancelL4n()}>
                取消
              </button>
            )}
          </div>
        )}

        {!busy && info?.error && (
          <div className="tool-card__hint tool-card__hint--error">{info.error}</div>
        )}

        {!busy && installed && (
          <div className="tool-card__hint tool-card__hint--warn">
            已解压覆盖到游戏根目录。若游戏行为异常，可用下方「卸载」按备份清单精确回退。
          </div>
        )}
      </div>

      <div className="tool-card__actions">
        {!installed ? (
          <button
            className="tool-btn tool-btn--primary"
            onClick={() => void handleInstall()}
            disabled={busy || !hasGame}
            aria-label={!hasGame ? '请先配置 Addons 目录' : '下载并安装 L4N Mod'}
          >
            一键安装
          </button>
        ) : (
          <button className="tool-btn" onClick={() => void handleUninstall()} disabled={busy}>
            卸载
          </button>
        )}
        <span className="tool-card__footnote">
          覆盖前自动备份、卸载可还原，绝不删除你的文件。
        </span>
      </div>
    </div>
  );
}

export function ToolsPage() {
  return (
    <div className="content-area tools-page">
      <header className="tools-header">
        <div>
          <h1>工具</h1>
          <p>给游戏做一些进阶、可回退的小改动。</p>
        </div>
      </header>

      <div className="tools-grid">
        <DxvkCard />
        <EightPlayersCard />
        <L4nCard />
      </div>
    </div>
  );
}
