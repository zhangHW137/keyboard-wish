#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 pcb_route.py 的规划（route_plan.json）写进 PCB：Line + Via + GND 覆铜（4 层，挖天线净空区）。

幂等策略（2026-12-06 决定）：
  不依赖「上次写入的 id 清单」（重开会话就丢）。做法是**全量重建**：
    1. 读板上全部 Line / Via；网络 ∈ 规划网络集合的一律视为本脚本的旧产物 → 先删；
       覆铜：pourName 以 KW_ 开头的先删；**独立 Fill 图元（pcb_PrimitiveFill）网络 ∈ 规划集 ∪ {GND} 的也先删**
       （实测：早先 API 试验留下的 200×200 GND 方块压在 COL0 上，只删 KW_ 覆铜永远清不掉它 → DRC 残留 5 条）。
    2. 按规划逐条 create。
    3. 回读按距离配对核对（缺 / 多都报）；过孔还比 hole/dia（同坐标旧 10/20 不能冒充新 12/24）。
  4. 写入后触发 startCalculatingRatline 刷飞线缓存——**DRC 前必做**，否则每个过孔两端被报 No Connection。
  重跑任意次结果相同。前提：走线阶段信号线只有本脚本会写；人工改过的同网络线会被覆盖（dry-run 报告列出）。

覆铜：
  每层一块实心 GND 覆铜，轮廓 = 板框向内缩 INSET_MIL，并沿天线净空区（place.antenna_keepout_mil，
  贴板边矩形）绕出缺口（与 apply_pcb_layout.board_outline_points 同一思路：单多边形，不用拼块）。
  INSET 取 10mil（0.254mm）。嘉立创成品工艺：覆铜到板边按「铜到板边」规则自动让让，真 DRC 兜底。

API（`doc api` 实读，4.1.126）：
  eda.pcb_PrimitiveLine.create(net, layer, startX, startY, endX, endY, lineWidth, lock)
    · 走线与已有图元相交处会被原生分割（200 次调用可能得到 202 段）→ 回读校验按「端点被覆盖」而不是段数
  eda.pcb_PrimitiveVia.create(net, x, y, holeDiameter, diameter, viaType?, blindName?, maskExp?, lock)
  eda.pcb_PrimitivePour.create(net, layer, polygon, 'solid', preserveSilos, pourName, priority, lineWidth, lock)
    · net 不能传空；polygon = pcb_MathPolygon.createPolygon(source)
    · source 格式 x1 y1 'L' x2 y2 ...（不是 ['POLY',..]）；坐标与板框同一坐标系，Y 不取反（文档说 SVG 系，实测不取反）
    · lineWidth 按 mm 存（实测传 10 回读 0.2）→ 传 0.2；回读用 pour.getState_ComplexPolygon()
  eda.pcb_PrimitivePour.rebuildAllCopperRegions()   重建覆铜（ADD since v4.1.103）

用法：
  python apply_pcb_route.py --session <id> --route route_plan.json --place place.json --out report.json
                           [--dry-run] [--no-pour] [--pcb-uuid UUID] [--cli CLI]
退出码：0 成功；1 校验失败；2 参数错误。
前置：ensure_pcb_active.py（PCB 已激活就绪）。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import CliError, find_cli, invoke  # noqa: E402

POUR_PREFIX = "KW_"
GND_NET = "GND"
INSET_MIL = 10.0
CU_LAYERS = [1, 2, 15, 16]


def pour_outline(board, keepout, inset, cutouts=()):
    """覆铜轮廓：板框内缩 inset，沿贴板边的禁区（切割区 + 天线净空区）绕出缺口。返回 [(x,y)...] 闭合（逆时针）。

    只支持禁区贴底边（本板天线区/切割区都在底边）；贴其它边直接报错（不让画出说不清的轮廓）。
    相邻/重叠的禁区先合并成一个（切割区右边紧贴天线区时，两段之间没有可铺铜的窄条）。
    """
    W, H = board
    eps = 1.0
    rects = [list(r) for r in list(cutouts) + [list(keepout)]]
    for r in rects:
        if abs(r[1]) > eps:
            raise SystemExit(f"覆铜禁区 {r} 不贴底边，pour_outline 未实现这种情况")
    rects.sort(key=lambda r: r[0])
    merged = []
    for r in rects:
        if merged and r[0] <= merged[-1][2] + eps:      # 相邻或重叠 → 合并
            merged[-1][2] = max(merged[-1][2], r[2]); merged[-1][3] = max(merged[-1][3], r[3])
        else:
            merged.append(list(r))
    x0, y0, x1, y1 = inset, inset, W - inset, H - inset
    pts = [(x0, y0)]
    for k in merged:                       # 底边从左到右，每个禁区向上绕
        pts += [(k[0], y0), (k[0], k[3]), (k[2], k[3]), (k[2], y0)]
    pts += [(x1, y0), (x1, y1), (x0, y1), (x0, y0)]
    return pts


# ---------- JS ----------
JS_READ = r"""
const a = __CLI__.args;
const lines = (await eda.pcb_PrimitiveLine.getAll()) || [];
const vias = (await eda.pcb_PrimitiveVia.getAll()) || [];
const pours = (await eda.pcb_PrimitivePour.getAll()) || [];
const fills = (await eda.pcb_PrimitiveFill.getAll()) || [];
return {
  nLines: lines.length, nVias: vias.length, nPours: pours.length, nFills: fills.length,
  fills: fills.map(f => ({ id: f.getState_PrimitiveId(), net: f.getState_Net(), layer: f.getState_Layer() })),
  lines: lines.map(l => ({ id: l.getState_PrimitiveId(), net: l.getState_Net(), layer: l.getState_Layer(),
                          x1: l.getState_StartX(), y1: l.getState_StartY(), x2: l.getState_EndX(), y2: l.getState_EndY(), w: l.getState_LineWidth() })),
  vias: vias.map(v => ({ id: v.getState_PrimitiveId(), net: v.getState_Net(), x: v.getState_X(), y: v.getState_Y(),
                         hole: v.getState_HoleDiameter(), dia: v.getState_Diameter() })),
  pours: pours.map(p => ({ id: p.getState_PrimitiveId(), name: p.getState_PourName(), net: p.getState_Net(), layer: p.getState_Layer() })),
};
"""

JS_APPLY = r"""
const a = __CLI__.args;
const nets = new Set(a.nets);
const errs = [];
const lines0 = (await eda.pcb_PrimitiveLine.getAll()) || [];
const vias0 = (await eda.pcb_PrimitiveVia.getAll()) || [];
const pours0 = (await eda.pcb_PrimitivePour.getAll()) || [];
// 独立 Fill 图元（pcb_PrimitiveFill，不是 Pour）：板上任何网络属规划集或 GND 的都先删。
// 2026-12-06 实测：一个 200×200mil 的 GND 方块 (100,100)-(300,300) 是早先 API 试验留下的，
// 不属任何 KW_ 覆铜，apply 跑了 8 轮都没清它 → 真 DRC 一直报 5 条 Fill Region ↔ COL0/SW30_1。
const fills0 = (await eda.pcb_PrimitiveFill.getAll()) || [];
// ===== 孤儿铜清除（2026-12-12 ECR-005 真 DRC 抓到）=====
// 原实现只删「网络属规划集 nets」的图元。ECR-005 把背光改成「高侧恒流 + 低侧开关」后
// BL_SW 整网解散：焊盘上 BL_SW 已 0 颗，但板上还留着 5 段走线 + 2 个过孔（旧拓扑的铜）。
// BL_SW 不在规划集里 → 永远删不掉 → 真 DRC 报 28 条间距违规（全部与 BL_SW 相关）。
// 判据（纯几何，不依赖网表是否同步）：**该网络上没有任何焊盘**的走线/过孔 = 孤儿铜，一律删。
//   为什么不用「网表里没有该网」：那要另外读网表，且网表若没同步就又漏了。
//   「焊盘为 0」是板上自洽的事实——没有焊盘可连的铜，除了 DRC 违规没有任何用处。
// 教训：**拓扑变更后旧铜不会自动消失**，写入脚本必须自己清孤儿，不能假设「不在规划里就是别人的」。
const pads0 = (await eda.pcb_PrimitivePad.getAll()) || [];
const padNets = new Set();
for (const p of pads0) { const n = p.getState_Net(); if (n) padNets.add(n); }
const orphanL = lines0.filter(l => { const n = l.getState_Net(); return n && !padNets.has(n); });
const orphanV = vias0.filter(v => { const n = v.getState_Net(); return n && !padNets.has(n); });
const delF = fills0.filter(f => nets.has(f.getState_Net()) || f.getState_Net() === a.gndNet).map(f => f.getState_PrimitiveId());
const delL = lines0.filter(l => nets.has(l.getState_Net()) || orphanL.includes(l)).map(l => l.getState_PrimitiveId());
const delV = vias0.filter(v => nets.has(v.getState_Net()) || orphanV.includes(v)).map(v => v.getState_PrimitiveId());
const delP = pours0.filter(p => (p.getState_PourName() || '').startsWith(a.pourPrefix)).map(p => p.getState_PrimitiveId());
let nL = 0, nV = 0, nP = 0;
if (!a.dryRun) {
  if (delL.length) await eda.pcb_PrimitiveLine.delete(delL);
  if (delV.length) await eda.pcb_PrimitiveVia.delete(delV);
  if (delP.length) await eda.pcb_PrimitivePour.delete(delP);
  if (delF.length) await eda.pcb_PrimitiveFill.delete(delF);
  for (const l of a.lines) {
    try { await eda.pcb_PrimitiveLine.create(l.net, l.layer, l.x1, l.y1, l.x2, l.y2, l.w, false); nL++; }
    catch (e) { errs.push('line ' + JSON.stringify(l).slice(0, 140) + ' → ' + String(e && e.message || e).slice(0, 160)); }
  }
  for (const v of a.vias) {
    try { await eda.pcb_PrimitiveVia.create(v.net, v.x, v.y, v.hole, v.dia); nV++; }
    catch (e) { errs.push('via ' + JSON.stringify(v).slice(0, 120) + ' → ' + String(e && e.message || e).slice(0, 160)); }
  }
  if (a.pour) {
    for (const layer of a.layers) {
      // 源数组格式（doc api TPCB_PolygonSourceArray + 实测回读 getState_ComplexPolygon 原样返回）：
      //   x1 y1 'L' x2 y2 x3 y3 ...  —— 不是 ['POLY', ...]；坐标与板框 Polyline 同一坐标系，Y 不取反
      // lineWidth 实测传 10 回读 0.2（mm）：覆铜边框线宽按 mm 存，0.2mm 是嘉立创默认值
      const src = [].concat(...a.outline.map((p, i) => i === 0 ? [p[0], p[1]] : ['L', p[0], p[1]]));
      try {
        const poly = eda.pcb_MathPolygon.createPolygon(src);
        const pour = await eda.pcb_PrimitivePour.create(a.gndNet, layer, poly, 'solid', false, a.pourPrefix + 'GND_L' + layer, 0, 0.2, false);
        // 回读：getState_ComplexPolygon() 是包装对象（有 getSource），不是数组；EDA 会把顶点顺序规范化
        // （逆时针），所以不按序比，比「顶点集合（去闭合重复点）+ 面积」
        const nums = pour.getState_ComplexPolygon().getSource().filter(v => typeof v !== 'string');
        const pts = []; for (let i = 0; i + 1 < nums.length; i += 2) pts.push([nums[i], nums[i + 1]]);
        if (pts.length > 1 && Math.abs(pts[0][0] - pts[pts.length - 1][0]) < 1e-6 && Math.abs(pts[0][1] - pts[pts.length - 1][1]) < 1e-6) pts.pop();
        const key = q => Math.round(q[0] * 100) + ',' + Math.round(q[1] * 100);
        const want = a.outline.slice(0, -1);
        const setA = new Set(pts.map(key)), setB = new Set(want.map(key));
        const same = pts.length === want.length && [...setB].every(k => setA.has(k));
        const area = q => Math.abs(q.reduce((acc, p, i) => { const r = q[(i + 1) % q.length]; return acc + p[0] * r[1] - r[0] * p[1]; }, 0)) / 2;
        const dArea = Math.abs(area(pts) - area(want));
        if (!same) throw new Error('回读顶点集合不符: 板上 ' + JSON.stringify(pts.map(q => q.map(v => +v.toFixed(1)))));
        if (dArea > Math.max(1.0, area(want) * 1e-6)) throw new Error('回读面积差 ' + dArea.toFixed(3));
        if (pour.getState_Net() !== a.gndNet || pour.getState_Layer() !== layer) throw new Error('回读网络/层不符');
        nP++;
      } catch (e) { errs.push('pour L' + layer + ' → ' + String(e && e.message || e).slice(0, 200)); }
    }
  }
}
return { dryRun: !!a.dryRun,
         toDelete: { lines: delL.length, vias: delV.length, pours: delP.length, fills: delF.length },
         orphan: { lines: orphanL.length, vias: orphanV.length,
                   nets: [...new Set([...orphanL, ...orphanV].map(x => x.getState_Net()))] },
         created: { lines: nL, vias: nV, pours: nP }, errs };
"""

JS_REBUILD = r"""
// 重建全部覆铜，并回读每层实际铺出的铜（块数 + 面积 + bbox）。
// 坑（实测）：pour.getCopperRegion() 是 async（不 await 拿到的是 Promise，序列化成 {}）；
//            Poured.getState_PourFills() 返回普通对象数组，每项 path.complexPolygon = [源数组...]，
//            其坐标单位是 mil/10（内部画布单位），面积要 ×100 才是 mil²。
const out = { pours: [] };
try {
  const r = await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
  out.n = Array.isArray(r) ? r.length : null;
  // 源数组要按模式解析，不能简单滤掉字符串：ARC/CARC 后面跟的是「弧角」不是坐标，
  // 把弧角（如 132.5）当 y 会把点全部错位（实测 bbox 被撑成正方形、面积大 100 倍，断言抓到）
  const ptsOf = src => {
    const pts = []; let i = 0, mode = 'L', x0 = null, y0 = null;
    while (i < src.length) {
      if (typeof src[i] === 'string') { mode = src[i]; i += 1; if (mode === 'R') { pts.push([src[i], src[i] + src[i + 2]]); pts.push([src[i] + src[i + 2], src[i] + src[i + 3]]); pts.push([src[i] + src[i + 2], src[i]]); pts.push([src[i], src[i]]); i += 6; } else if (mode === 'CIRCLE') { pts.push([src[i] - src[i + 2], src[i + 1]]); i += 3; } continue; }
      if (mode === 'ARC' || mode === 'CARC') { i += 1; mode = 'L'; continue; }   // 跳过弧角，后面 endX endY 当直线点
      if (x0 === null) { x0 = src[i]; y0 = src[i + 1]; pts.push([x0, y0]); i += 2; continue; }
      pts.push([src[i], src[i + 1]]); i += 2;
    }
    return pts;
  };
  for (const p of ((await eda.pcb_PrimitivePour.getAll()) || [])) {
    const rec = { name: p.getState_PourName(), layer: p.getState_Layer(), net: p.getState_Net() };
    try {
      const region = await p.getCopperRegion();
      const fills = region ? (region.getState_PourFills() || []) : [];
      let minX = 1e9, maxX = -1e9, minY = 1e9, maxY = -1e9, area = 0;
      for (const f of fills) {
        const src = f && f.path && f.path.complexPolygon;
        if (!src) continue;
        // complexPolygon[0] 是外轮廓，其后是洞（内环）——面积只算外轮廓，洞只参与 bbox。
        // 把洞也累加会让 TOP 层面积 ≥ 板面积（实测 77 fills × 洞，断言误报「轮廓不对」）。
        for (let pi = 0; pi < src.length; pi++) {
          const poly = src[pi];
          const pts = ptsOf(poly);
          if (pts.length < 3) continue;
          for (const q of pts) { minX = Math.min(minX, q[0]); maxX = Math.max(maxX, q[0]); minY = Math.min(minY, q[1]); maxY = Math.max(maxY, q[1]); }
          if (pi === 0) area += Math.abs(pts.reduce((acc, q, i) => { const rr = pts[(i + 1) % pts.length]; return acc + q[0] * rr[1] - rr[0] * q[1]; }, 0)) / 2;
        }
      }
      Object.assign(rec, { nFills: fills.length, area_mil2: Math.round(area * 100),
                          bbox_mil: fills.length ? [minX, minY, maxX, maxY].map(v => +(v * 10).toFixed(1)) : null });
    } catch (e) { rec.err = String(e && e.message || e).slice(0, 200); }
    out.pours.push(rec);
  }
  out.ok = true;
} catch (e) { out.ok = false; out.err = String(e && e.message || e).slice(0, 300); }
return out;
"""

JS_REFRESH = r"""
// 飞线缓存坑（2026-12-06 实测）：批量 create Line/Via 后 EDA 的连通图不刷新，DRC 把每个过孔两端报成
//   「No Connection」（96 过孔 → 168 条假报，几何完全重合）。DRC 前必须触发一次飞线计算。
await eda.pcb_Document.startCalculatingRatline();
return true;
"""


# ---------- 回读核对 ----------
def _dist(ax, ay, bx, by):
    return math.hypot(ax - bx, ay - by)


def verify(board, plan, tol=1.5, min_cover=0.99):
    """回读 vs 规划。返回 (problems, stats)。

    走线核对用**双向长度覆盖**，而不是比段数或端点：EDA 写入时会把相交/共线相邻的段原生分割或合并
    （实测 531 段 → 板上 528 段：3 处共线相邻段被并成一段），铜的形状不变，段数和端点都会变。
      · 板上每段同网络同层线，被规划段集合覆盖的长度占比 ≥ min_cover（抓旧线残留、偏移线）
      · 规划每段，被板上线集合覆盖的长度占比 ≥ min_cover（抓漏写、写短）
    过孔按坐标配对（缺 / 多都报）。
    """
    probs, st = [], {}
    bl, bv = board.get("lines", []), board.get("vias", [])
    plan_nets = {l["net"] for l in plan["lines"]} | {v["net"] for v in plan["vias"]}
    by_key = {}
    for p in plan["lines"]:
        by_key.setdefault((p["net"], p["layer"]), []).append(p)
    bk = {}
    for b in bl:
        bk.setdefault((b["net"], b["layer"]), []).append(b)
    # 1) 板上 → 规划
    bad_b = []
    for b in bl:
        if b["net"] not in plan_nets:
            continue
        cov = _coverage(b, by_key.get((b["net"], b["layer"]), []), tol)
        if cov < min_cover:
            bad_b.append((cov, b))
    if bad_b:
        probs.append(f"板上有 {len(bad_b)} 段同网络走线未被规划覆盖（旧线残留或位置偏差）: "
                     + "; ".join(f"{b['net']} L{b['layer']} ({b['x1']:.0f},{b['y1']:.0f})-({b['x2']:.0f},{b['y2']:.0f}) 覆盖 {c:.0%}" for c, b in sorted(bad_b, key=lambda t: t[0])[:5]))
    # 2) 规划 → 板上
    bad_p = []
    for l in plan["lines"]:
        cov = _coverage(l, bk.get((l["net"], l["layer"]), []), tol)
        if cov < min_cover:
            bad_p.append((cov, l))
    if bad_p:
        probs.append(f"规划有 {len(bad_p)} 段走线未落到板上（漏写或写短）: "
                     + "; ".join(f"{l['net']} L{l['layer']} ({l['x1']:.0f},{l['y1']:.0f})-({l['x2']:.0f},{l['y2']:.0f}) 覆盖 {c:.0%}" for c, l in sorted(bad_p, key=lambda t: t[0])[:5]))
    st.update(n_lines_board=len(bl), n_vias_board=len(bv), lines_matched=len(plan["lines"]) - len(bad_p))
    # 3) 过孔：按坐标配对，再比 hole/dia（板上旧 10/20 与规划 12/24 坐标相同——只配坐标会把「没写进去」当成「已写」）
    used, miss_v, size_v = set(), [], []
    for v in plan["vias"]:
        hit = next((i for i, b in enumerate(bv) if i not in used and b["net"] == v["net"] and _dist(b["x"], b["y"], v["x"], v["y"]) <= tol), None)
        if hit is None:
            miss_v.append(v)
        else:
            used.add(hit)
            b = bv[hit]
            if abs(b.get("hole", 0) - v["hole"]) > 0.5 or abs(b.get("dia", 0) - v["dia"]) > 0.5:
                size_v.append((v, b))
    if miss_v:
        probs.append(f"过孔缺失 {len(miss_v)}: " + "; ".join(f"{v['net']}@({v['x']:.0f},{v['y']:.0f})" for v in miss_v[:6]))
    if size_v:
        probs.append(f"过孔尺寸不符 {len(size_v)}（板上 孔/外径 ≠ 规划）: "
                     + "; ".join(f"{v['net']}@({v['x']:.0f},{v['y']:.0f}) 板 {b.get('hole'):.0f}/{b.get('dia'):.0f} 规划 {v['hole']:.0f}/{v['dia']:.0f}" for v, b in size_v[:6]))
    unused = [bv[i] for i in range(len(bv)) if i not in used and bv[i]["net"] in plan_nets]
    if unused:
        probs.append(f"板上有 {len(unused)} 个规划外过孔: " + "; ".join(f"{v['net']}@({v['x']:.0f},{v['y']:.0f})" for v in unused[:5]))
    st["vias_matched"] = len(used)
    return probs, st


def _coverage(seg, others, tol):
    """seg 被 others 中与它共线的段覆盖的长度占比（区间并集，区间裁剪到 [0, L]）。

    共线判定 = 方向相同（单位向量点积 ≈ 1，容差 1e-4）且对方起点到 seg 所在无限直线的垂距（叉积）≤ tol。
    不能要求「对方两端点都在 seg 上」——合并段比 seg 长、分割段比 seg 短，端点都会落在 seg 之外，
    那样会把良性合并/分割误判成 0%（变异测试抓到过）。
    """
    L = _dist(seg["x1"], seg["y1"], seg["x2"], seg["y2"])
    if L <= tol:
        return 1.0 if any(min(_seg_dist(seg["x1"], seg["y1"], o), _seg_dist(seg["x2"], seg["y2"], o)) <= tol for o in others) else 0.0
    ux, uy = (seg["x2"] - seg["x1"]) / L, (seg["y2"] - seg["y1"]) / L
    iv = []
    for o in others:
        oL = _dist(o["x1"], o["y1"], o["x2"], o["y2"])
        if oL <= tol:
            if _seg_dist(o["x1"], o["y1"], seg) <= tol:
                t = (o["x1"] - seg["x1"]) * ux + (o["y1"] - seg["y1"]) * uy
                iv.append((max(0.0, min(t, L)), max(0.0, min(t, L))))
            continue
        vx, vy = (o["x2"] - o["x1"]) / oL, (o["y2"] - o["y1"]) / oL
        if abs(abs(vx * ux + vy * uy) - 1.0) > 1e-4:      # 规划段因焊盘坐标有 0.1~0.4mil 的斜度，方向容差不能太严
            continue                                    # 方向不同 = 不共线
        t1 = (o["x1"] - seg["x1"]) * ux + (o["y1"] - seg["y1"]) * uy
        t2 = (o["x2"] - seg["x1"]) * ux + (o["y2"] - seg["y1"]) * uy
        a, b = max(0.0, min(t1, t2)), min(L, max(t1, t2))
        if b <= a:
            continue                                    # 与 seg 无重叠
        # 垂距只在**重叠区间内**度量（取重叠区间两端点处对方线相对 seg 直线的偏离）。
        # 不能在对方起点处度量：合并段的起点在 seg 延长线上几百 mil 外，0.29° 的角差会在那里放大成
        # 3mil 垂距（> tol），把良性合并判成违规（实测 LEDK 段：规划 80mil 偏 0.4mil，合并段 700mil）。
        s1 = (o["x1"] - seg["x1"]) * ux + (o["y1"] - seg["y1"]) * uy
        h1 = (o["x1"] - seg["x1"]) * uy - (o["y1"] - seg["y1"]) * ux
        slope = ((o["x2"] - seg["x1"]) * uy - (o["y2"] - seg["y1"]) * ux - h1) / (t2 - t1) if abs(t2 - t1) > 1e-9 else 0.0
        if max(abs(h1 + slope * (a - s1)), abs(h1 + slope * (b - s1))) > tol:
            continue                                    # 平行但偏开
        iv.append((a, b))
    if not iv:
        return 0.0
    iv.sort()
    cov, cur_a, cur_b = 0.0, iv[0][0], iv[0][1]
    for a, b in iv[1:]:
        if a > cur_b:
            cov += cur_b - cur_a; cur_a, cur_b = a, b
        else:
            cur_b = max(cur_b, b)
    cov += cur_b - cur_a
    return cov / L


def _seg_dist(px, py, s):
    ax, ay, bx, by = s["x1"], s["y1"], s["x2"], s["y2"]
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    if L2 == 0:
        return _dist(px, py, ax, ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    return _dist(px, py, ax + t * dx, ay + t * dy)


# ---------- main ----------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--route", required=True, help="pcb_route.py 输出")
    ap.add_argument("--place", required=True, help="pcb_layout.py 输出（板框、天线净空区）")
    ap.add_argument("--out", required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-pour", action="store_true", help="只写线/过孔，不建覆铜")
    ap.add_argument("--pcb-uuid", default=None)
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)
    route = json.loads(Path(ns.route).read_text(encoding="utf-8"))
    place = json.loads(Path(ns.place).read_text(encoding="utf-8"))
    lines = [{k: l[k] for k in ("net", "layer", "x1", "y1", "x2", "y2", "w")} for l in route["lines"]]
    vias = [{k: v[k] for k in ("net", "x", "y", "hole", "dia")} for v in route["vias"]]
    nets = sorted({l["net"] for l in lines} | {v["net"] for v in vias})
    outline = pour_outline(place["board_mil"], place["antenna_keepout_mil"], INSET_MIL, place.get("cutouts_mil", []))
    rep = {"route": ns.route, "place": ns.place, "n_plan_lines": len(lines), "n_plan_vias": len(vias), "n_nets": len(nets),
           "dry_run": ns.dry_run, "pour": not ns.no_pour, "pour_outline": outline}
    try:
        before = invoke(find_cli(ns.cli), ns.session, JS_READ, timeout_ms=120000)
        r = invoke(find_cli(ns.cli), ns.session, JS_APPLY,
                   args={"nets": nets, "lines": lines, "vias": vias, "dryRun": ns.dry_run, "pour": not ns.no_pour,
                         "layers": CU_LAYERS, "outline": [[round(x, 3), round(y, 3)] for x, y in outline],
                         "gndNet": GND_NET, "pourPrefix": POUR_PREFIX}, timeout_ms=900000)
        after = invoke(find_cli(ns.cli), ns.session, JS_READ, timeout_ms=120000)
        if not ns.dry_run and not ns.no_pour:
            rep["rebuild"] = invoke(find_cli(ns.cli), ns.session, JS_REBUILD, timeout_ms=600000)
        if not ns.dry_run:
            invoke(find_cli(ns.cli), ns.session, JS_REFRESH, timeout_ms=120000)   # 刷飞线缓存（见 JS_REFRESH 注释）
            time.sleep(2.0)
    except CliError as e:
        print(f"EDA 调用失败: {e}", file=sys.stderr)
        return 1
    rep["before"] = {k: before.get(k) for k in ("nLines", "nVias", "nPours", "nFills")}
    rep["apply"] = r
    rep["after"] = {"nLines": after.get("nLines"), "nVias": after.get("nVias"), "nPours": after.get("nPours"), "nFills": after.get("nFills")}
    if ns.dry_run:
        orp = r.get("orphan") or {}
        rep["problems"] = [f"dry-run：将删 线 {r['toDelete']['lines']} / 过孔 {r['toDelete']['vias']} / 覆铜 {r['toDelete']['pours']} / 独立Fill {r['toDelete'].get('fills', 0)}，将写 线 {len(lines)} / 过孔 {len(vias)}"
                           + (f"；其中孤儿铜（无焊盘可连）线 {orp.get('lines', 0)} / 过孔 {orp.get('vias', 0)}，网络 {orp.get('nets', [])}" if orp.get("lines") or orp.get("vias") else "")]
        Path(ns.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
        print("dry-run：" + rep["problems"][0])
        return 0
    probs, st = verify(after, route)
    # 独立 Fill 必须清零：板上残留的 GND/信号 Fill 会压在焊盘和走线上，真 DRC 报 Fill Region 冲突
    if (after.get("nFills") or 0) > 0:
        probs.append(f"板上仍有 {after['nFills']} 个独立 Fill 图元未被清理: "
                     + "; ".join(f"{f['net']} L{f['layer']} {f['id'][:8]}" for f in (after.get("fills") or [])[:4]))
    rb = rep.get("rebuild") or {}
    if not ns.no_pour:
        if not rb.get("ok"):
            probs.append(f"覆铜重建失败: {rb.get('err')}")
        else:
            W, H = place["board_mil"]
            board_area = W * H
            got = {p["layer"]: p for p in rb.get("pours", []) if p.get("name", "").startswith(POUR_PREFIX)}
            if sorted(got) != sorted(CU_LAYERS):
                probs.append(f"覆铜层数不符: 有 {sorted(got)} 期望 {sorted(CU_LAYERS)}")
            for ly, pr in got.items():
                a = pr.get("area_mil2", 0)
                if pr.get("err") or not a:
                    probs.append(f"覆铜 L{ly} 没有铺出铜（面积 0 / {pr.get('err')}）")
                elif a >= board_area:
                    probs.append(f"覆铜 L{ly} 面积 {a} ≥ 板面积 {board_area:.0f}，轮廓不对")
                bb = pr.get("bbox_mil")
                if bb and (bb[0] < -1 or bb[1] < -1 or bb[2] > W + 1 or bb[3] > H + 1):
                    probs.append(f"覆铜 L{ly} 填充超出板框: {bb}")
            st["pour_area_mm2"] = {ly: round(pr.get("area_mil2", 0) * 0.0254 ** 2, 1) for ly, pr in got.items()}
            st["pour_fills"] = {ly: pr.get("nFills") for ly, pr in got.items()}
    rep["problems"] = probs
    rep["problems"], rep["verify"] = probs, st
    rep["apply"]["errs"] = r.get("errs", [])
    if r.get("errs"):
        probs.append(f"写入报错 {len(r['errs'])} 条（见 apply.errs）")
    rep["problems"] = probs
    Path(ns.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"写入 线 {r['created']['lines']}/{len(lines)} 过孔 {r['created']['vias']}/{len(vias)} 覆铜 {r['created']['pours']}/4；"
          f"板上 线 {after.get('nLines')} 过孔 {after.get('nVias')} 覆铜 {after.get('nPours')} 独立Fill {after.get('nFills')}；"
          f"核对：过孔配对 {st.get('vias_matched')}，走线覆盖 {st.get('lines_matched')}；问题 {len(probs)}")
    print(("；".join(probs)[:800]) if probs else "核对通过")
    return 1 if probs else 0


if __name__ == "__main__":
    sys.exit(main())
