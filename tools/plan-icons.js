// dsh-geo-toolkit / tools/plan-icons.js
// geo_plan_icons：从扫描版规划图纸中检测彩色设施图标（位置 + 类别 + 阶段）。
//
// 检测内核是 tools/plan_icons.py（numpy + Pillow；逻辑与已验证脚本 detect_v10 一致：
// 饱和度分割找图标 → OCR 文字配对分类 → 形状兜底 → 色相判阶段）。
// 本文件负责：找 python、调内核、把 JSON 结果转成可读报告。
//
// 环境要求：python3 + numpy + Pillow。OCR 结果 JSON 可选（RapidOCR 格式）。
// 06-4 图实测：人工 25 个图标 → 检出 21、分类 17。
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PY_SCRIPT = path.resolve(__dirname, 'plan_icons.py');

function findPython(explicit) {
  const cands = [];
  if (explicit) cands.push(explicit);
  if (process.env.DSH_PYTHON) cands.push(process.env.DSH_PYTHON);
  const home = process.env.DSH_HOME || 'C:\\dsh-home';
  cands.push(path.join(home, 'ocr-venv', 'Scripts', 'python.exe'));
  cands.push(path.join(home, 'dsh-runtimes', 'dsh-primary-runtime', 'dependencies', 'python', 'python.exe'));
  cands.push('python3');
  cands.push('python');
  return cands;
}

export async function execute(args) {
  const file = String(args.path || '').trim();
  if (!file) throw new Error('path 必填（图纸图片路径，jpg/png）');
  if (!fs.existsSync(file)) throw new Error('文件不存在：' + file);

  // 模式 1：直接读预生成的检测结果（不需要 python，插件环境最稳）
  if (args.iconsJson) {
    const p = String(args.iconsJson);
    if (!fs.existsSync(p)) throw new Error('iconsJson 文件不存在：' + p);
    return report(JSON.parse(fs.readFileSync(p, 'utf8')), file, args.outDir);
  }

  const ocr = args.ocr ? String(args.ocr) : '';
  const pythonPath = args.pythonPath ? String(args.pythonPath) : '';
  const tmpOut = path.join(os.tmpdir(), 'plan-icons-' + Date.now() + '.json');

  let lastErr = null;
  let ran = false;
  for (const py of findPython(pythonPath)) {
    try {
      const argv = [PY_SCRIPT, '--image', file, '--out', tmpOut];
      if (ocr) argv.push('--ocr', ocr);
      execFileSync(py, argv, { timeout: 120000, stdio: ['ignore', 'pipe', 'pipe'] });
      ran = true;
      break;
    } catch (e) {
      lastErr = e;
      // 找不到 python 时换下一个候选；脚本报错则直接抛出
      if (e && e.code === 'ENOENT') continue;
      throw new Error('检测脚本执行失败：' + (e.stderr ? e.stderr.toString().slice(-800) : e.message));
    }
  }
  if (!ran) {
    throw new Error('找不到可用的 python（需要 numpy + Pillow），或插件环境不允许起子进程。'
      + '可改用 iconsJson 模式：先在工作区运行 tools/plan_icons.py --image <图> --ocr <ocr.json> --out <icons.json>，再传 iconsJson。'
      + ' 最后错误：' + (lastErr?.message ?? '?'));
  }

  const data = JSON.parse(fs.readFileSync(tmpOut, 'utf8'));
  try { fs.unlinkSync(tmpOut); } catch { /* ignore */ }
  return report(data, file, args.outDir);
}

function report(data, file, outDir) {
  const icons = data.icons || [];
  const stats = data.stats || {};
  const lines = [];
  lines.push('检测到图标 ' + icons.length + ' 个，已分类 ' + (data.classified ?? Object.values(stats).reduce((a, b) => a + b, 0)) + ' 个');
  lines.push('');
  lines.push('| 类别-阶段 | 数量 |');
  lines.push('|---|---|');
  const rows = Object.entries(stats).sort((a, b) => b[1] - a[1]);
  if (!rows.length) lines.push('| （无） | 0 |');
  for (const [k, v] of rows) lines.push('| ' + k + ' | ' + v + ' |');
  lines.push('');
  lines.push('明细（坐标 / 类别-阶段 / 来源 / 右侧文字）：');
  for (const d of icons) {
    lines.push('  (' + d.x + ',' + d.y + ') ' + (d.cat || '未分类') + ' / ' + (d.src || '-') + (d.text ? ' / ' + d.text : ''));
  }
  lines.push('');
  lines.push('注：灰色图标（规划未实施）颜色分割检测不到，本工具跳过。');

  if (outDir) {
    const dir = String(outDir);
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(path.join(dir, 'plan-icons.json'), JSON.stringify({ image: file, icons, stats }, null, 2), 'utf8');
  }

  return { text: lines.join('\n') };
}
