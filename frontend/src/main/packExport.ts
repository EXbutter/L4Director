/**
 * 整合包导出：主进程直接从后端流式拉取 ZIP 并**边收边写盘**，同时上报进度。
 *
 * 为什么不放在渲染层做（旧实现）：渲染层 `fetch(...).then(r => r.blob())` 必须先把
 * 整个 ZIP 收进内存，再交给浏览器 `<a download>` 落盘 —— 一个几 GB 的整合包会
 * ① 占满内存、② 全程零反馈（用户只看到界面卡住），③ 走的是浏览器下载而不是
 * 「另存为」对话框。这里改成主进程 `http.get` + `fs.createWriteStream` 管道，
 * 内存占用恒定在几十 KB，并能按已接收字节数推送进度。
 */
import * as fs from 'fs';
import * as path from 'path';
import * as http from 'http';

export interface PackExportResult {
  ok: boolean;
  canceled?: boolean;
  path?: string;
  error?: string;
}

export interface PackExportProgress {
  /** 已接收字节 */
  received: number;
  /** 预计总字节（后端 X-Export-Total-Bytes；未知时为 0） */
  total: number;
  /** 0~100；总字节未知时为 -1（前端显示不确定进度） */
  percent: number;
}

export interface PackExportOptions {
  /** 后端端口 */
  port: number;
  /** 整合包名（用作默认文件名） */
  packName: string;
  /** 已解析好的成员名列表 */
  modNames: string[];
  /** 目标文件路径（由调用方先弹「另存为」得到） */
  targetPath: string;
  onProgress?: (p: PackExportProgress) => void;
}

/**
 * 发起导出请求并把响应流写进 targetPath。
 *
 * 失败时会删掉写了一半的目标文件 —— 否则用户拿到一个看似完整、实际截断的 ZIP，
 * 导入时才报错，很难联想到是导出中断。
 */
export function exportPackToFile(opts: PackExportOptions): Promise<PackExportResult> {
  const { port, packName, modNames, targetPath, onProgress } = opts;

  return new Promise<PackExportResult>((resolve) => {
    let settled = false;
    let received = 0;
    let total = 0;
    let out: fs.WriteStream | null = null;

    const cleanupPartial = () => {
      try {
        out?.destroy();
      } catch {
        /* ignore */
      }
      try {
        if (fs.existsSync(targetPath)) fs.unlinkSync(targetPath);
      } catch {
        /* ignore */
      }
    };

    const fail = (message: string) => {
      if (settled) return;
      settled = true;
      cleanupPartial();
      resolve({ ok: false, error: message });
    };

    const payload = JSON.stringify({ packName, modNames });
    const req = http.request(
      {
        host: '127.0.0.1',
        port,
        path: '/api/packs/export',
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Content-Length': Buffer.byteLength(payload),
        },
      },
      (res) => {
        if (res.statusCode !== 200) {
          // 后端出错时返回的是 JSON {detail}，读出来给用户看
          const chunks: Buffer[] = [];
          res.on('data', (c: Buffer) => chunks.push(c));
          res.on('end', () => {
            let detail = `HTTP ${res.statusCode}`;
            try {
              const body = JSON.parse(Buffer.concat(chunks).toString('utf-8'));
              if (body?.detail) detail = String(body.detail);
            } catch {
              /* 非 JSON，保留状态码 */
            }
            fail(detail);
          });
          return;
        }

        total = Number(res.headers['x-export-total-bytes'] || 0) || 0;

        out = fs.createWriteStream(targetPath);
        out.on('error', (e) => fail(`写入文件失败：${e.message}`));

        res.on('data', (chunk: Buffer) => {
          received += chunk.length;
          const percent = total > 0 ? Math.min(100, Math.round((received / total) * 100)) : -1;
          try {
            onProgress?.({ received, total, percent });
          } catch {
            /* 进度回调不该影响导出 */
          }
        });

        res.on('error', (e) => fail(`接收数据失败：${e.message}`));

        res.pipe(out);

        out.on('finish', () => {
          if (settled) return;
          settled = true;
          // 收完再补一条 100%：ZIP_STORED 下实际字节与预估略有出入，这里以完成为准
          try {
            onProgress?.({ received, total: total || received, percent: 100 });
          } catch {
            /* ignore */
          }
          resolve({ ok: true, path: targetPath });
        });
      }
    );

    req.on('error', (e) => fail(`连接后端失败：${e.message}`));
    // 大整合包导出可能很久：不设整体超时，但连接/无响应要能失败退出
    req.setTimeout(120000, () => {
      req.destroy(new Error('后端响应超时'));
    });
    req.write(payload);
    req.end();
  });
}

/** 默认文件名：整合包名 + .zip，去掉 Windows 文件名非法字符 */
export function defaultExportName(packName: string): string {
  const safe = String(packName || '整合包')
    .replace(/[\\/:*?"<>|]/g, '_')
    .replace(/\s+/g, ' ')
    .trim();
  return `${safe || '整合包'}.zip`;
}

/** 默认保存目录：优先「下载」目录 */
export function defaultExportPath(downloadsDir: string, packName: string): string {
  return path.join(downloadsDir, defaultExportName(packName));
}
