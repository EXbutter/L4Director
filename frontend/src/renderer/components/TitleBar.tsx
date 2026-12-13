import { useEffect, useRef, useState } from 'react';
import { useStore } from '../store/useStore';
import { BrandLogo } from './BrandLogo';
import { IS_BETA, CHANNEL_LABEL, VERSION_LABEL } from '../utils/appVersion';
import './TitleBar.scss';

/**
 * 标题栏实时 FPS 指示器（设置 → 调试 中开关）。
 *
 * 注意：内部用 requestAnimationFrame 统计，但**每 500ms 才 setState 一次**，
 * 避免显示 FPS 反而带来额外渲染（也刻意不放进全局 store，防止整树重渲）。
 */
function FpsMeter() {
  const [fps, setFps] = useState<number | null>(null);
  const framesRef = useRef(0);
  const windowStartRef = useRef<number>(typeof performance !== 'undefined' ? performance.now() : 0);

  useEffect(() => {
    let raf = 0;
    const tick = () => {
      framesRef.current += 1;
      const now = performance.now();
      const elapsed = now - windowStartRef.current;
      if (elapsed >= 500) {
        setFps(Math.round((framesRef.current * 1000) / elapsed));
        framesRef.current = 0;
        windowStartRef.current = now;
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, []);

  const color =
    fps === null ? 'var(--text-muted)' : fps >= 55 ? '#22c55e' : fps >= 30 ? '#f97316' : '#ef4444';

  return (
    <span className="titlebar-fps">
      <span className="titlebar-fps__dot" style={{ background: color }} />
      <span className="titlebar-fps__value" style={{ color }}>
        {fps === null ? '--' : fps}
      </span>
      <span className="titlebar-fps__unit">FPS</span>
    </span>
  );
}

export function TitleBar() {
  // 只订阅这几个字段（以前是 `useStore()` 整店订阅：扫描进度、工坊轮询、
  // Mod 列表变化都会重渲染标题栏）。这里全是原始值/稳定引用，无需 useShallow。
  const toggleTheme = useStore((s) => s.toggleTheme);
  const isMaximized = useStore((s) => s.isMaximized);
  const setMaximized = useStore((s) => s.setMaximized);
  const showFps = useStore((s) => s.showFps);

  // 日/夜图标必须跟随「实际显示的主题」（<html data-theme>），而不是 store.theme。
  // store.theme 在点击瞬间就更新；但 data-theme 要等主题切换过渡（快照交叉淡入）
  // 真正翻转时才更新。若图标直接绑 store.theme，会先闪成新图标 → 被旧主题快照
  // 盖回旧图标 → 随淡入又变回新图标，这就是点击时看到的「来回闪烁」。
  const [iconTheme, setIconTheme] = useState<'light' | 'dark'>(() =>
    document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light'
  );

  useEffect(() => {
    const root = document.documentElement;
    const sync = () =>
      setIconTheme(root.getAttribute('data-theme') === 'dark' ? 'dark' : 'light');
    sync();
    const observer = new MutationObserver(sync);
    observer.observe(root, { attributes: true, attributeFilter: ['data-theme'] });
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    window.electronAPI?.onMaximized((maximized: boolean) => {
      setMaximized(maximized);
    });
  }, [setMaximized]);

  return (
    <div className="titlebar">
      <div className="titlebar-drag">
        <div className="titlebar-title">
          {/* 应用图标：读取打包时放进 resources 的 icon.svg（开发时读 frontend/resources/icon.svg）。
              必须用相对路径 `./icon.svg`：打包后页面是 file:// 加载的，绝对路径 `/icon.svg`
              会被解析到盘符根目录（如 file:///C:/icon.svg）而 404，导致打包版标题栏图标缺失。
              resources/ 已配为 Vite 的 publicDir，会原样拷到 dist/renderer/icon.svg。 */}
          <img className="titlebar-icon" src="./icon.svg" alt="" />
          {/* 字标是画出来的 path，不是文字：两段不同字号并排时，字体自带的字面留白
              会让 D 的右边和 i 的左边贴在一起（上一版就是这样重叠的），转成 path
              后间距硬编码，任何机器上都不会变。生成脚本见 BrandLogo.tsx 顶部注释。 */}
          <BrandLogo className="titlebar-brand" />
          {IS_BETA && (
            <span className="titlebar-beta" title={`预发布版本 ${VERSION_LABEL}，可能有未完成的功能`}>
              {CHANNEL_LABEL}
            </span>
          )}
        </div>
      </div>

      <div className="titlebar-actions">
        {showFps && <FpsMeter />}
        <button
          className="titlebar-btn titlebar-theme"
          onClick={toggleTheme}
          aria-label={iconTheme === 'light' ? '切换到暗色主题' : '切换到亮色主题'}
        >
          {iconTheme === 'light' ? (
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <path d="M21 12.79A9 9 0 1111.21 3 7 7 0 0021 12.79z" />
            </svg>
          ) : (
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <circle cx="12" cy="12" r="5" />
              <line x1="12" y1="1" x2="12" y2="3" />
              <line x1="12" y1="21" x2="12" y2="23" />
              <line x1="4.22" y1="4.22" x2="5.64" y2="5.64" />
              <line x1="18.36" y1="18.36" x2="19.78" y2="19.78" />
              <line x1="1" y1="12" x2="3" y2="12" />
              <line x1="21" y1="12" x2="23" y2="12" />
              <line x1="4.22" y1="19.78" x2="5.64" y2="18.36" />
              <line x1="18.36" y1="5.64" x2="19.78" y2="4.22" />
            </svg>
          )}
        </button>

        <button
          className="titlebar-btn titlebar-minimize"
          onClick={() => window.electronAPI?.minimize()}
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <line x1="5" y1="12" x2="19" y2="12" />
          </svg>
        </button>

        <button
          className="titlebar-btn titlebar-maximize"
          onClick={() => window.electronAPI?.maximize()}
        >
          {isMaximized ? (
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <rect x="5" y="5" width="14" height="14" rx="2" />
              <line x1="5" y1="9" x2="19" y2="9" />
            </svg>
          ) : (
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <rect x="5" y="3" width="14" height="14" rx="2" />
            </svg>
          )}
        </button>

        <button
          className="titlebar-btn titlebar-close"
          onClick={() => window.electronAPI?.close()}
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <line x1="18" y1="6" x2="6" y2="18" />
            <line x1="6" y1="6" x2="18" y2="18" />
          </svg>
        </button>
      </div>
    </div>
  );
}
