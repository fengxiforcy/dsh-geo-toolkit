#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""geo_plan_icons 检测内核：从扫描版规划图纸中检测彩色设施图标（位置 + 类别 + 阶段）。

逻辑与已验证脚本 detect_v10 一致：
  1. 彩色图标检测（饱和度分割 + 分块连通域）
  2. OCR 文字配对（贪心一对一：每个图标找右侧 0-400px 文字，文字只用一次）
  3. 文字分类（生活垃圾/餐厨/建筑垃圾/应急填埋/环卫综合体）；无文字时形状兜底
  4. 阶段：色相（蓝=现状 红=新增 品红=在建 紫=扩建）
依赖：numpy、Pillow；OCR 结果需外部生成（RapidOCR JSON，可选）。
实测：07-4 图人工 25 图标 → 检出 21，分类 17。

用法：
  python plan_icons.py --image <图纸.jpg> [--ocr <ocr.json>] [--out <out.json>]
"""
import sys, os, json, argparse
import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
TPL_DIR = os.path.normpath(os.path.join(HERE, '..', 'vendor', 'templates2'))
BLOCK = 60

PHASE = {'blue': '现状', 'red': '新增', 'magenta': '在建', 'purple': '扩建'}
FACIL = [
    ('建筑垃圾', ['建筑垃圾']),
    ('餐厨', ['餐厨', '厨余', '餐饮废弃物']),
    ('应急填埋', ['应急填埋']),
    ('环卫综合体', ['综合体', '转运站']),
    ('生活垃圾', ['生活垃圾', '焚烧发电', '焚烧厂', '填埋场', '飞灰', '资源化']),
]
PLACE_END = ['市', '县', '区', '镇', '乡', '湖', '河', '江']
CELL2CAT = {
    'G00': '生活垃圾', 'G10': '生活垃圾', 'G20': '生活垃圾',
    'G01': '建筑垃圾', 'G02': '建筑垃圾',
    'G11': '应急填埋',
    'G30': '餐厨', 'G40': '餐厨',
    'G21': '环卫综合体', 'G31': '环卫综合体', 'G41': '环卫综合体', 'G12': '环卫综合体',
}


def color_mask(arr):
    mx = np.maximum(np.maximum(arr[:, :, 0], arr[:, :, 1]), arr[:, :, 2])
    mn = np.minimum(np.minimum(arr[:, :, 0], arr[:, :, 1]), arr[:, :, 2])
    return (mx - mn > 90) & (mx > 90)


def hue_of(arr, mask):
    px = arr[mask].astype(np.float64)
    r, g, b = px[:, 0], px[:, 1], px[:, 2]
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    diff = np.maximum(mx - mn, 1e-6)
    h = np.zeros_like(mx)
    mr = mx == r
    mg = (mx == g) & ~mr
    mb = (mx == b) & ~mr & ~mg
    h[mr] = ((g[mr] - b[mr]) / diff[mr]) % 6
    h[mg] = (b[mg] - r[mg]) / diff[mg] + 2
    h[mb] = (r[mb] - g[mb]) / diff[mb] + 4
    return h * 60.0


def hue_group(h):
    if h < 20 or h > 335:
        return 'red'
    if 185 <= h < 255:
        return 'blue'
    if 255 <= h < 290:
        return 'purple'
    if 290 <= h < 335:
        return 'magenta'
    return 'other'


def classify_text(t):
    for cat, kws in FACIL:
        for kw in kws:
            if kw in t:
                return cat
    return None


def is_place(t):
    return len(t) <= 4 and any(t.endswith(p) for p in PLACE_END)


def blobs_in(m):
    h, w = m.shape
    seen = np.zeros_like(m, dtype=bool)
    out = []
    for yy in range(h):
        for xx in range(w):
            if m[yy, xx] and not seen[yy, xx]:
                stack = [(yy, xx)]
                seen[yy, xx] = True
                pts = []
                while stack:
                    cy, cx = stack.pop()
                    pts.append((cy, cx))
                    for dy in (-1, 0, 1):
                        for dx in (-1, 0, 1):
                            ny, nx = cy + dy, cx + dx
                            if 0 <= ny < h and 0 <= nx < w and m[ny, nx] and not seen[ny, nx]:
                                seen[ny, nx] = True
                                stack.append((ny, nx))
                if len(pts) >= 50:
                    ys = [p[0] for p in pts]
                    xs = [p[1] for p in pts]
                    out.append((min(xs), min(ys), max(xs), max(ys)))
    return out


def shift_mask(m, dy, dx):
    out = np.zeros_like(m)
    h, w = m.shape
    out[max(0, dy):h + min(0, dy), max(0, dx):w + min(0, dx)] = m[max(0, -dy):h + min(0, -dy), max(0, -dx):w + min(0, -dx)]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--image', required=True)
    ap.add_argument('--ocr', default=None)
    ap.add_argument('--out', default=None)
    ap.add_argument('--templates', default=TPL_DIR)
    args = ap.parse_args()

    img = Image.open(args.image).convert('RGB')
    W, H = img.size
    rgb = np.asarray(img, dtype=np.int32)
    gray = np.asarray(img.convert('L'), dtype=np.float32)
    cm = color_mask(rgb)

    # 地图区：避开底部图例（约 89.5%）
    map_bottom = int(H * 0.895)
    blocks = []
    for y0 in range(0, map_bottom, BLOCK):
        for x0 in range(0, W, BLOCK):
            if int(cm[y0:y0 + BLOCK, x0:x0 + BLOCK].sum()) > 80:
                blocks.append((x0, y0))

    cands = []
    for (bx, by) in blocks:
        for (x0, y0, x1, y1) in blobs_in(cm[by:by + BLOCK, bx:bx + BLOCK]):
            cands.append([bx + (x0 + x1) // 2, by + (y0 + y1) // 2])
    merged = []
    for c in cands:
        if not any(abs(c[0] - m[0]) < 18 and abs(c[1] - m[1]) < 18 for m in merged):
            merged.append(c)

    # 模板（形状兜底用）
    tpls = []
    if os.path.isdir(args.templates):
        for f in sorted(os.listdir(args.templates)):
            if not f.startswith('G') or not f.endswith('.png'):
                continue
            try:
                timg = Image.open(os.path.join(args.templates, f)).convert('RGB')
            except Exception:
                continue
            tarr = np.asarray(timg, dtype=np.int32)
            tg = np.asarray(timg.convert('L'), dtype=np.float32)
            tmask = color_mask(tarr)
            if tmask.sum() < 40:
                continue
            grp = hue_group(float(np.median(hue_of(tarr, tmask))))
            if grp not in PHASE:
                continue
            tpls.append((f, tg, tmask, grp))

    # OCR（只取地图区文字）
    ocr = []
    if args.ocr and os.path.exists(args.ocr):
        try:
            with open(args.ocr, encoding='utf-8') as fh:
                ocr = json.load(fh)
            if not isinstance(ocr, list):
                ocr = []
        except Exception:
            ocr = []
    ocr = [l for l in ocr if l.get('box') and l['box'][0][1] < map_bottom * 0.98]

    def shape_fallback(wx, wy, grp):
        rgr = gray[wy:wy + 32, wx:wx + 60]
        region = rgb[wy:wy + 32, wx:wx + 60, :]
        rm = color_mask(region)
        best = None
        for (f, tg, tmask, tgrp) in tpls:
            if tgrp != grp or tmask.shape != rm.shape:
                continue
            ts = np.argwhere(tmask)
            rs = np.argwhere(rm)
            if len(ts) == 0 or len(rs) == 0:
                continue
            ty, tx = ts.mean(axis=0)
            ry, rx = rs.mean(axis=0)
            dy = max(-12, min(12, int(round(ry - ty))))
            dx = max(-20, min(20, int(round(rx - tx))))
            sm = shift_mask(tmask, dy, dx)
            m = np.logical_and(tmask, sm)
            if m.sum() < 20:
                continue
            d = float(np.sqrt(((tg[m] - rgr[m]) ** 2).mean()))
            if best is None or d < best[1]:
                best = (f, d)
        if best and best[1] < 70:
            return CELL2CAT.get(best[0][:3])
        return None

    dets = []
    used = set()
    for (cx, cy) in merged:
        wx, wy = cx - 30, cy - 16
        if wx < 0 or wy < 0 or wx + 60 > W or wy + 32 > map_bottom:
            continue
        region = rgb[wy:wy + 32, wx:wx + 60, :]
        rm = color_mask(region)
        if rm.sum() < 20:
            continue
        grp = hue_group(float(np.median(hue_of(region, rm))))
        if grp not in PHASE:
            continue
        # 文字配对：贪心一对一
        best = None
        for j, l in enumerate(ocr):
            if j in used:
                continue
            tx, ty = l['box'][0]
            dx = tx - cx
            dy = abs(ty - cy)
            if -60 < dx < 400 and dy < 45:
                d = max(0, dx) + dy * 2
                if best is None or d < best[0]:
                    best = (d, j, l['text'])
        txt = ''
        if best:
            used.add(best[1])
            txt = best[2]
        faci = None if is_place(txt) else classify_text(txt)
        src = 'text'
        if not faci:
            faci = shape_fallback(wx, wy, grp)
            src = 'shape' if faci else 'none'
        cat = (faci + '-' + PHASE[grp]) if faci else None
        dets.append({'x': cx, 'y': cy, 'hue': round(float(np.median(hue_of(region, rm))), 1),
                     'group': grp, 'facil': faci, 'cat': cat, 'text': txt, 'src': src})

    stats = {}
    for d in dets:
        if d['cat']:
            stats[d['cat']] = stats.get(d['cat'], 0) + 1
    out = {'image': args.image, 'icons': dets, 'stats': stats,
           'total': len(dets), 'classified': sum(stats.values())}
    if args.out:
        with open(args.out, 'w', encoding='utf-8') as fh:
            json.dump(out, fh, ensure_ascii=False, indent=2)
    else:
        print(json.dumps(out, ensure_ascii=False))


if __name__ == '__main__':
    main()
