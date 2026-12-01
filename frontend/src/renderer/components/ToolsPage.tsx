/**
 * 工具页（v1.4.0）：第一个工具是「DXVK 一键安装」。
 *
 * 设计：工具以「卡片」形式排列，每个工具一张卡（标题 + 说明 + 状态 + 动作）。
 * DXVK 安装/卸载在后端后台线程执行，前端 1s 轮询一次状态，busy 时显示进度条，
 * 完成后根据 installed / error 刷新结论。
 */
import { useEffect, useMemo, useRef } from 'react';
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

function fmtBytes(n: number): string {
  if (!n || n < 0) return '';
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

/**
 * 版本选择 + 测速行（DXVK / SourceMod 共用）。
 * 有版本列表时渲染下拉；测速结果显示在右侧。
 */
function VersionSelect({
  versions,
  selected,
  onSelect,
  speedTesting,
  speedResult,
  onSpeedTest,
}: {
  versions: { version: string; tag: string; size: number }[];
  selected: string | null;
  onSelect: (version: string) => void;
  speedTesting: boolean;
  speedResult: { ok: boolean; speed_mbps: number; error: string | null } | null;
  onSpeedTest: () => void;
}) {
  if (versions.length === 0) return null;
  return (
    <div className="tool-version">
      <label className="tool-version__label">
        版本
        <select
          className="tool-version__select"
          value={selected || versions[0].version}
          onChange={(e) => onSelect(e.target.value)}
        >
          {versions.map((v) => (
            <option key={v.tag} value={v.version}>
              {v.version}
              {v.size ? `（${fmtBytes(v.size)}）` : ''}
            </option>
          ))}
        </select>
      </label>
      <button
        className="tool-version__speed"
        onClick={onSpeedTest}
        disabled={speedTesting}
        title="下载一小段测速，估一个平均速度"
      >
        {speedTesting ? '测速中…' : '测速'}
      </button>
      {speedResult && (
        <span className={`tool-version__result${speedResult.ok ? ' is-ok' : ' is-fail'}`}>
          {speedResult.ok
            ? `${speedResult.speed_mbps.toFixed(1)} MB/s`
            : speedResult.error || '测速失败'}
        </span>
      )}
    </div>
  );
}

function EightPlayersCard() {
  const {
    eightPlayersInfo, fetchEightPlayers, installEightPlayers, uninstallEightPlayers, cancelEightPlayers,
    fetchEightPlayersVersions, selectEightPlayersVersion, speedTestEightPlayers,
  } = useStore(
    useShallow((s) => ({
      eightPlayersInfo: s.eightPlayersInfo,
      fetchEightPlayers: s.fetchEightPlayers,
      installEightPlayers: s.installEightPlayers,
      uninstallEightPlayers: s.uninstallEightPlayers,
      cancelEightPlayers: s.cancelEightPlayers,
      fetchEightPlayersVersions: s.fetchEightPlayersVersions,
      selectEightPlayersVersion: s.selectEightPlayersVersion,
      speedTestEightPlayers: s.speedTestEightPlayers,
    })),
  );

  useEffect(() => {
    void fetchEightPlayers();
    void fetchEightPlayersVersions();
    const id = window.setInterval(() => void fetchEightPlayers(), 1000);
    return () => window.clearInterval(id);
  }, [fetchEightPlayers, fetchEightPlayersVersions]);

  const info = eightPlayersInfo;
  const busy = !!info?.busy;
  const installed = !!info?.installed;
  const configured = !!info?.cfg_configured;
  const smInstalled = !!info?.sourcemod_installed;
  const smVersion = info?.sourcemod_version;
  const phase = info?.phase || 'idle';
  const hasGame = !!info?.vpk_path;
  const progress = info && info.percent >= 0 ? Math.min(100, info.percent) : null;

  const handleInstall = async () => {
    if (busy) return;
    const ok = await confirmDialog({
      title: '安装 8 人插件',
      tone: 'warning',
      description: (
        <>
          会完成三步：① 下载创意工坊 <strong>Eight-person mod</strong>（ID {info?.workshop_id || '2539311505'}）；
          ② 从 GitHub 下载并安装 <strong>SourceMod 最新稳定版</strong>（含 MetaMod）；
          ③ 向 <code>autoexec.cfg</code> 写入 <code>sv_allow_lobby_connect_only 0</code> 等 8 人配置。
        </>
      ),
      note: 'SourceMod 默认取 GitHub Releases 最新稳定版，自动解压到 left4dead2/。写前会备份原文件，卸载可还原。',
      confirmText: '开始安装',
    });
    if (!ok) return;
    const err = await installEightPlayers();
    if (!err) void fetchEightPlayers();
  };

  const handleUninstall = async () => {
    if (busy) return;
    const ok = await confirmDialog({
      title: '卸载 8 人插件',
      tone: 'warning',
      description: '将移除 8 人 Mod VPK、SourceMod 与相关配置，并从 autoexec.cfg 删除本工具写入的区块（备份可还原）。',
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
            <p>8 人房间 Mod + SourceMod + 联机配置，一键装齐</p>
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
            <div className="tool-card__path" title={info?.vpk_path || ''}>
              {info?.vpk_path}
            </div>
            <div className="tool-card__path" title={info?.sourcemod_dir || ''}>
              SourceMod：{smInstalled ? (smVersion ? `已安装 ${smVersion}` : '已安装') : '未安装'}
            </div>
            <VersionSelect
              versions={info?.versions || []}
              selected={info?.selected_version || null}
              onSelect={(v) => void selectEightPlayersVersion(v)}
              speedTesting={!!info?.speed_testing}
              speedResult={info?.speed_result || null}
              onSpeedTest={() => void speedTestEightPlayers()}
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
      </div>

      <div className="tool-card__actions">
        {!installed ? (
          <button
            className="tool-btn tool-btn--primary"
            onClick={() => void handleInstall()}
            disabled={busy || !hasGame}
            title={!hasGame ? '请先配置 Addons 目录' : '下载并安装 8 人插件'}
          >
            一键安装
          </button>
        ) : (
          <button className="tool-btn" onClick={() => void handleUninstall()} disabled={busy}>
            卸载
          </button>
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
    fetchDxvkVersions, selectDxvkVersion, speedTestDxvk,
  } = useStore(
    useShallow((s) => ({
      dxvkInfo: s.dxvkInfo,
      fetchDxvk: s.fetchDxvk,
      installDxvk: s.installDxvk,
      uninstallDxvk: s.uninstallDxvk,
      cancelDxvk: s.cancelDxvk,
      fetchDxvkVersions: s.fetchDxvkVersions,
      selectDxvkVersion: s.selectDxvkVersion,
      speedTestDxvk: s.speedTestDxvk,
    })),
  );

  // 挂载时拉一次，之后 1s 轮询（后端状态是内存态，只有 busy 时才有变化，轮询开销极低）
  useEffect(() => {
    void fetchDxvk();
    void fetchDxvkVersions();
    const id = window.setInterval(() => void fetchDxvk(), 1000);
    return () => window.clearInterval(id);
  }, [fetchDxvk, fetchDxvkVersions]);

  const info = dxvkInfo;
  const busy = !!info?.busy;
  const installed = info?.installed;
  const phase = info?.phase || 'idle';
  const hasGame = !!info?.bin_dir;
  const progress = info && info.percent >= 0 ? Math.min(100, info.percent) : null;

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
          <div className="tool-card__path" title={info?.bin_dir || ''}>
            {info?.bin_dir}
          </div>
        )}

        <VersionSelect
          versions={info?.versions || []}
          selected={info?.selected_version || null}
          onSelect={(v) => void selectDxvkVersion(v)}
          speedTesting={!!info?.speed_testing}
          speedResult={info?.speed_result || null}
          onSpeedTest={() => void speedTestDxvk()}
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
            title={!hasGame ? '请先配置 Addons 目录' : '下载并安装 DXVK'}
          >
            一键安装
          </button>
        ) : (
          <button
            className="tool-btn"
            onClick={() => void handleUninstall()}
            disabled={busy}
          >
            卸载
          </button>
        )}
        <span className="tool-card__footnote">
          安装前自动备份原 DLL；卸载从备份还原，绝不删除你的文件。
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
      </div>
    </div>
  );
}
