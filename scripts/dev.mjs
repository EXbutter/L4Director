#!/usr/bin/env node
/**
 * L4Director 开发模式编排器 —— 替代 `concurrently + wait-on` 的脆弱链路。
 *
 * 解决用户反馈的「ld run / npm run dev 时前后端连接不稳定、前端打不开、
 * Electron 崩溃、打开后连不上后端」：
 *
 *  1. 单一 Node 进程统一编排，串行就绪，不再靠 wait-on 猜「端口能连就是就绪」。
 *  2. 顺序固定：清残留 → 起后端(等 /api/health 真正 200) → 起 Vite(等 HTML 含 #root)
 *     → 起 Electron（复用外部后端，不再自己 spawn 后端，端口绝不漂移）。
 *  3. 三色实时日志台：后端=黄、Vite=绿、Electron=蓝，带时间戳，一处看全。
 *  4. Ctrl+C / 任何子进程退出都按进程树完整收尾，不残留孤儿 node/vite/electron/python。
 *
 * 用法：
 *   node scripts/dev.mjs                 # 完整启动
 *   node scripts/dev.mjs --backend-only  # 只起后端（调试后端用）
 *   node scripts/dev.mjs --port 8288     # 指定后端端口（默认 8288，被占则 8289+）
 */
import { spawn, spawnSync } from 'node:child_process';
import { existsSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import process from 'node:process';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, '..');
const FRONTEND = path.join(ROOT, 'frontend');
const BACKEND = path.join(ROOT, 'backend');

// ── 参数解析 ─────────────────────────────────────────────
const args = process.argv.slice(2);
const BACKEND_ONLY = args.includes('--backend-only');
const PORT_ARG_INDEX = args.indexOf('--port');
const REQUESTED_PORT = PORT_ARG_INDEX >= 0 ? Number(args[PORT_ARG_INDEX + 1]) : 0;

// ── 终端颜色（Windows 10+ 支持 ANSI） ──
const C = {
  reset: '\x1b[0m', dim: '\x1b[2m', bold: '\x1b[1m',
  red: '\x1b[31m', green: '\x1b[32m', yellow: '\x1b[33m',
  blue: '\x1b[34m', magenta: '\x1b[35m', cyan: '\x1b[36m',
};

function ts() {
  return new Date().toLocaleTimeString('zh-CN', { hour12: false });
}

/** 把子进程输出按「来源 + 颜色」逐行打印；toBackendLog 时同时追加进文件 */
function pipeStream(label, color, stream, { toBackendLog = false, backendLogPath = '' } = {}) {
  let buf = '';
  stream.on('data', (chunk) => {
    buf += chunk.toString();
    const lines = buf.split(/\r?\n/);
    buf = lines.pop() ?? '';
    for (const line of lines) {
      if (!line.trim()) continue;
      process.stdout.write(`${C.dim}[${ts()}]${C.reset} ${color}${C.bold}[${label}]${C.reset} ${line}\n`);
      if (toBackendLog && backendLogPath) {
        try { writeFileSync(backendLogPath, `${line}\n`, { flag: 'a' }); } catch {}
      }
    }
  });
  return () => {
    if (buf.trim()) {
      process.stdout.write(`${C.dim}[${ts()}]${C.reset} ${color}${C.bold}[${label}]${C.reset} ${buf}\n`);
    }
  };
}

/** 启动一个子进程 */
function run(label, color, cmd, argsList, opts = {}) {
  const child = spawn(cmd, argsList, {
    cwd: opts.cwd || ROOT,
    stdio: ['ignore', 'pipe', 'pipe'],
    env: { ...process.env, ...(opts.env || {}) },
    shell: false,
    // Electron 必须 windowsHide:false（它要弹 GUI 窗口）；Vite/后端才用 true 隐藏控制台。
    // windowsHide:true 会注入 STARTF_USESHOWWINDOW+SW_HIDE，导致 Electron 窗口即使 show() 也不可见。
    windowsHide: opts.windowsHide !== false,
  });
  const flush = pipeStream(label, color, child.stdout, opts);
  pipeStream(label, color, child.stderr, opts);
  child.on('close', flush);
  return child;
}

// ── 残留进程清理（只清「可执行文件位于项目目录内」的 Electron/Python/node） ──
function projectProcesses() {
  const safeRoot = ROOT.replace(/'/g, "''");
  const ps = spawnSync('powershell', [
    '-NoProfile', '-Command',
    `Get-CimInstance Win32_Process -Filter "Name='electron.exe' OR Name='python.exe' OR Name='node.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith('${safeRoot}', [System.StringComparison]::OrdinalIgnoreCase) } | Select-Object -ExpandProperty ProcessId`,
  ], { encoding: 'utf8', windowsHide: true });
  if (ps.status !== 0) return [];
  return (ps.stdout || '').split(/\s+/).map((s) => s.trim()).filter((s) => /^\d+$/.test(s)).map(Number);
}

function killProjectProcesses() {
  const pids = projectProcesses();
  for (const pid of pids) { try { process.kill(pid, 'SIGKILL'); } catch {} }
  return pids.length;
}

// ── 端口探测 ─────────────────────────────────────────────
function portInUse(port) {
  const ps = spawnSync('powershell', [
    '-NoProfile', '-Command',
    `[bool](Get-NetTCPConnection -LocalPort ${port} -State Listen -ErrorAction SilentlyContinue)`,
  ], { encoding: 'utf8', windowsHide: true });
  return (ps.stdout || '').trim().toLowerCase() === 'true';
}

/**
 * 结束占用指定端口的进程（按端口精确定位，不误伤其它 node/python）。
 *
 * Vite 用 process.execPath（全局 node.exe，不在项目目录内）启动，projectProcesses()
 * 按 ExecutablePath 过滤时清不到它；上一次被强杀时残留的 Vite 会占住 5173，
 * 本次 `--strictPort` 直接绑定失败 → 白屏。所以起 Vite 前先按端口清一次。
 * 返回被结束的进程数。
 */
function killPortOccupant(port) {
  const ps = spawnSync('powershell', [
    '-NoProfile', '-Command',
    `$pids = Get-NetTCPConnection -LocalPort ${port} -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique; foreach ($p in $pids) { try { Stop-Process -Id $p -Force -ErrorAction Stop; Write-Output $p } catch {} }`,
  ], { encoding: 'utf8', windowsHide: true });
  return (ps.stdout || '').split(/\s+/).filter((s) => /^\d+$/.test(s.trim())).length;
}

function pickBackendPort() {
  if (REQUESTED_PORT && !portInUse(REQUESTED_PORT)) return REQUESTED_PORT;
  const start = REQUESTED_PORT || 8288;
  for (let p = start; p <= 8299; p++) {
    if (!portInUse(p)) return p;
  }
  throw new Error('8288~8299 端口全部被占用，无法启动后端');
}

// ── HTTP 就绪探测 ────────────────────────────────────────
function httpGet(url, timeoutMs = 2000) {
  return new Promise((resolve) => {
    const req = http.get(url, (res) => {
      let body = '';
      res.on('data', (d) => (body += d));
      res.on('end', () => resolve({ status: res.statusCode, body }));
    });
    req.on('error', () => resolve({ status: 0, body: '' }));
    req.setTimeout(timeoutMs, () => { req.destroy(); resolve({ status: 0, body: '' }); });
  });
}

async function waitFor(predicate, { timeoutMs = 60000, intervalMs = 300, label = 'ready' } = {}) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await predicate()) return true;
    await new Promise((r) => setTimeout(r, intervalMs));
  }
  process.stderr.write(`${C.red}[${label}] 等待超时（${timeoutMs}ms）${C.reset}\n`);
  return false;
}

// ── Python 定位 ─────────────────────────────────────────
function findPython() {
  const embedded = path.join(BACKEND, 'embedded_python', 'python.exe');
  if (existsSync(embedded)) return embedded;
  const venv = path.join(ROOT, '.venv', 'Scripts', 'python.exe');
  if (existsSync(venv)) return venv;
  return 'python';
}

// ── 主流程 ─────────────────────────────────────────────
async function main() {
  console.log(`${C.bold}${C.cyan}========================================${C.reset}`);
  console.log(`${C.bold}${C.cyan}  L4Director 开发模式${C.reset}`);
  console.log(`${C.bold}${C.cyan}========================================${C.reset}\n`);

  // 1. 清残留
  const killed = killProjectProcesses();
  if (killed) console.log(`${C.dim}[准备] 已清理残留进程 ${killed} 个${C.reset}`);
  if (process.env.ELECTRON_RUN_AS_NODE) {
    delete process.env.ELECTRON_RUN_AS_NODE;
    console.log(`${C.dim}[准备] 已清除 ELECTRON_RUN_AS_NODE${C.reset}`);
  }

  // 2. 后端端口
  const backendPort = pickBackendPort();
  const children = [];
  let shuttingDown = false;

  async function shutdown() {
    if (shuttingDown) return;
    shuttingDown = true;
    console.log(`\n${C.dim}正在停止所有服务…${C.reset}`);
    for (const c of children) { if (!c.killed) { try { c.kill('SIGKILL'); } catch {} } }
    killProjectProcesses();
    console.log(`${C.dim}全部停止，再见。${C.reset}\n`);
    process.exit(0);
  }

  process.on('SIGINT', shutdown);
  process.on('SIGTERM', shutdown);

  // 3. 启动后端
  const python = findPython();
  const backendLogPath = path.join(BACKEND, 'backend_output.log');
  try { writeFileSync(backendLogPath, ''); } catch {}
  const backend = run('backend', C.yellow, python, ['main.py', '--port', String(backendPort)], {
    cwd: BACKEND, toBackendLog: true, backendLogPath,
  });
  children.push(backend);

  const backendReady = await waitFor(
    () => httpGet(`http://127.0.0.1:${backendPort}/api/health`).then((r) => r.status === 200),
    { timeoutMs: 60000, label: '后端就绪' },
  );
  if (!backendReady) {
    console.error(`${C.red}后端启动失败，请查看上方 [backend] 日志${C.reset}`);
    await shutdown();
    return;
  }
  console.log(`${C.green}✓ 后端已就绪（${backendPort}）${C.reset}`);

  if (BACKEND_ONLY) {
    console.log(`${C.dim}--backend-only：只启动后端，Ctrl+C 停止${C.reset}`);
    return;
  }

  // 4. 起 Vite（等 HTML 含 #root 才算就绪，避免白屏竞态）
  //    先按端口清一次残留 Vite（全局 node 不在项目目录内，前面按路径清不掉）。
  const staleVite = killPortOccupant(5173);
  if (staleVite) console.log(`${C.dim}[准备] 已结束占用 5173 的残留进程 ${staleVite} 个${C.reset}`);
  const vite = run('vite', C.green, process.execPath, [
    path.join(FRONTEND, 'node_modules', 'vite', 'bin', 'vite.js'),
    '--port', '5173', '--strictPort',
  ], {
    cwd: FRONTEND,
    env: { L4DIRECTOR_DEV_BACKEND_PORT: String(backendPort) },
  });
  children.push(vite);

  const viteReady = await waitFor(async () => {
    const r = await httpGet('http://localhost:5173/');
    return r.status === 200 && r.body.includes('id="root"');
  }, { timeoutMs: 60000, label: 'Vite 就绪' });

  if (!viteReady) {
    console.error(`${C.red}Vite 启动失败或页面未含 #root，请查看上方 [vite] 日志${C.reset}`);
    await shutdown();
    return;
  }
  console.log(`${C.green}✓ Vite 已就绪（http://localhost:5173）${C.reset}`);

  // 5. 起 Electron（复用外部后端，不再自己 spawn）
  const electronBin = path.join(FRONTEND, 'node_modules', 'electron', 'dist', 'electron.exe');
  const electron = run('electron', C.blue, electronBin, ['.'], {
    cwd: FRONTEND,
    env: {
      L4DIRECTOR_DEV_BACKEND_PORT: String(backendPort),
      L4DIRECTOR_DEV_REUSE_BACKEND: '1',
    },
    windowsHide: false, // Electron 要弹 GUI 窗口，不能隐藏
  });
  children.push(electron);

  console.log(`\n${C.cyan}${C.bold}全部就绪。Ctrl+C 停止所有服务${C.reset}\n`);

  // 任一子进程退出 → 收尾
  for (const c of children) {
    const name = c === backend ? 'backend' : c === vite ? 'vite' : 'electron';
    c.on('exit', (code) => {
      if (!shuttingDown) {
        console.log(`${C.red}[${name}] 退出（code ${code}），正在收尾…${C.reset}`);
        shutdown();
      }
    });
  }
}

main().catch((e) => {
  console.error(`${C.red}${e.stack || e}${C.reset}`);
  process.exit(1);
});
