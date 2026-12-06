#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""修正工程库 MX 轴封装 SW-TH_MX1A-11NW：器件外形/丝印方框归位到以轴心为中心 + 三个多层铜圆改成真正的 NPTH。

为什么要这一步（2026-12-06，真 DRC 揪出）：
  库封装的方框 POLY（48 器件外形 / 3 丝印）边长 15.600mm 没错，但中心画在 (25,-150) mil = 封装原点旁 (0.635,-3.81)mm，
  **不在轴心**；三个多层铜圆 FILL（Ø4.0 / Ø1.7 / Ø1.7，是 5 针 MX 的中心孔/固定脚占位）也以同一个错误中心画。
  真轴心（两引脚圆交点，mx_axis.py）相对封装原点 (-25,+150) mil。方框和铜圆整体偏了 7.8mm →
  v1–v4 布局全部建在偏框上；真 DRC 报底排 SW30–35 器件外形贴板底。详见 pcb-rules.md §12.2 / §14。

做法（在工程库的副本上改，不动系统库；全部走 EDA 自己的 API，id/ticket 由 EDA 维护）：
  1. lib_Footprint.openInEditor + dmt_EditorControl.waitForDocumentReady
  2. pcb_PrimitivePolyline.modify(方框, {polygon: 以轴心为中心的 15.63 方框})     ← 48 层与 3 层各一条
  3. pcb_PrimitiveFill.delete(三个多层铜圆)
  4. pcb_PrimitivePad.create(12, '', x, y, 0, ['ELLIPSE',d,d], '', ['ROUND',d], 0,0,0, /*metallization*/false, 0) × 3
  5. 回读校验（方框 4 角、NPTH 数量/位置/非金属化、铜圆为 0、两个引脚焊盘原样）
  6. sys_FileManager.getDocumentSource → lib_Footprint.updateDocumentSource（dry-run 到此为止不写回）
  7. dmt_EditorControl.closeDocument
写回之后（本脚本不做，调用方按顺序）——2026-12-06 实测的三个坑：
  a. PCB 上已放置的器件**不会**自动跟随封装更新（PCB 存的是放置时的图元拷贝）；
  b. `PCB_PrimitiveComponent.modify` 没有 footprint 字段，CLI 没有原地换封装接口；`create` 放出来的是无网络的游离器件 → 不要删了重放；
  c. 正解 `eda.pcb_Document.importChanges(undefined, true)`（原理图→PCB 强制全量导入）。返回 true 后文档数据已更新，**但同会话里
     getAllPins 仍是旧缓存**——必须 `session close --destroy` 重开会话再 `read_pcb` 验收（每颗 SW 5 pad），再跑 `add_mx_holes.py`
     清掉与封装孔重叠的独立 NPTH，再跑真 DRC。详见 pcb-rules.md §14.5。
用法：
  python fix_mx_footprint.py --session <id> --out report.json [--dry-run] [--body-mm 15.63]
退出码：0 修正成功且回读一致；1 回读不一致；2 输入/接口错误。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import find_cli, invoke  # noqa: E402
from ensure_pcb_active import ensure_pcb_active  # noqa: E402

MIL = 0.0254
SW_AXIS_MM = (-0.636, 3.811)          # 轴心相对封装原点（与 pcb_layout.SW_AXIS / mx_axis 一致）
# NPTH 相对轴心 (dx, dy, drill_mm)：KiCad 官方 MX 封装 4 个一致（data/mx_switch_5pin_holes.json 同源）
NPTH_REL_AXIS_MM = ((0.0, 0.0, 4.0), (5.08, 0.0, 1.7), (-5.08, 0.0, 1.7))

JS = r"""
const a = __CLI__.args;
const out = { steps: [], errors: [] };
const tabId = await eda.lib_Footprint.openInEditor(a.fp, a.lib);
out.steps.push("openInEditor " + (tabId ? "ok" : "null"));
if (!tabId) { out.errors.push("openInEditor 返回空"); return out; }
const ready = await eda.dmt_EditorControl.waitForDocumentReady(tabId, 30000);
out.ready = ready;
if (!ready) { out.errors.push("封装文档未就绪"); await eda.dmt_EditorControl.closeDocument(tabId); return out; }
const isNpth = p => { try { return p.getState_Layer() === 12 && p.getState_Metallization() === false && !p.getState_Net() && !(p.getState_PadNumber?.() || '').length; } catch (e) { return false; } };
const polyVerts = p => { const s = p.getState_Polygon().getSource(); return s.filter(v => typeof v !== 'string'); };
try {
  const padsBefore = (await eda.pcb_PrimitivePad.getAll()) || [];
  out.before = {
    pads: padsBefore.map(p => ({ id: p.getState_PrimitiveId(), num: p.getState_PadNumber(), x: p.getState_X(), y: p.getState_Y(), met: p.getState_Metallization() })),
    polys: ((await eda.pcb_PrimitivePolyline.getAll()) || []).map(p => ({ id: p.getState_PrimitiveId(), layer: p.getState_Layer(), verts: polyVerts(p) })),
    fills: ((await eda.pcb_PrimitiveFill.getAll()) || []).map(p => ({ id: p.getState_PrimitiveId(), layer: p.getState_Layer() })),
  };
  // --- 2. 方框归位：48 层器件外形 + 3 层丝印（各 1 条、5 点闭合矩形）
  const box = a.box;
  for (const p of (await eda.pcb_PrimitivePolyline.getAll()) || []) {
    const L = p.getState_Layer();
    if (L !== 48 && L !== 3) continue;
    if (polyVerts(p).length !== 10) { out.errors.push(`方框 ${p.getState_PrimitiveId()} 不是 5 点矩形，跳过`); continue; }
    const poly = eda.pcb_MathPolygon.createPolygon(box);
    await eda.pcb_PrimitivePolyline.modify(p.getState_PrimitiveId(), { polygon: poly });
    out.steps.push(`方框 ${p.getState_PrimitiveId()} L${L} 归位`);
  }
  // --- 3. 删三个多层铜圆
  const fills = (await eda.pcb_PrimitiveFill.getAll()) || [];
  const del = fills.filter(p => p.getState_Layer() === 12).map(p => p.getState_PrimitiveId());
  if (del.length !== 3) out.errors.push(`多层铜圆数 ${del.length} ≠ 3`);
  if (del.length) { const ok = await eda.pcb_PrimitiveFill.delete(del); out.steps.push(`删铜圆 ${del.join(",")} ok=${ok}`); }
  // --- 4. 放 3 个 NPTH（板上已有同位 NPTH 不重复放）
  const have = ((await eda.pcb_PrimitivePad.getAll()) || []).filter(isNpth).map(p => [p.getState_X(), p.getState_Y(), (p.getState_Hole() || [])[1] || 0]);
  for (const h of a.holes) {
    if (have.some(([x, y, d]) => Math.abs(x - h.x) < 0.5 && Math.abs(y - h.y) < 0.5 && Math.abs(d - h.d) < 0.5)) { out.steps.push(`NPTH (${h.x},${h.y}) 已存在，跳过`); continue; }
    const p = await eda.pcb_PrimitivePad.create(12, '', h.x, h.y, 0, ['ELLIPSE', h.d, h.d], '', ['ROUND', h.d], 0, 0, 0, false, 0);
    out.steps.push(`NPTH ${p.getState_PrimitiveId()} (${h.x},${h.y}) Ø${h.d}`);
  }
  // --- 5. 回读
  const padsAfter = (await eda.pcb_PrimitivePad.getAll()) || [];
  out.after = {
    pads: padsAfter.map(p => ({ id: p.getState_PrimitiveId(), num: p.getState_PadNumber(), x: p.getState_X(), y: p.getState_Y(), met: p.getState_Metallization(), hole: (p.getState_Hole() || [])[1] })),
    polys: ((await eda.pcb_PrimitivePolyline.getAll()) || []).map(p => ({ id: p.getState_PrimitiveId(), layer: p.getState_Layer(), verts: polyVerts(p) })),
    fills: ((await eda.pcb_PrimitiveFill.getAll()) || []).map(p => ({ id: p.getState_PrimitiveId(), layer: p.getState_Layer() })),
  };
  // --- 6. 写回库
  const src = await eda.sys_FileManager.getDocumentSource();
  out.srcLen = src ? src.length : 0;
  if (!a.dryRun) {
    out.updated = await eda.lib_Footprint.updateDocumentSource(a.fp, a.lib, src);
    out.steps.push("updateDocumentSource " + out.updated);
  } else {
    out.steps.push("dry-run：未写回");
  }
  out.src = src;
} catch (e) { out.errors.push(String(e && e.message || e).slice(0, 300)); }
try { out.closed = await eda.dmt_EditorControl.closeDocument(tabId); } catch (e) { out.errors.push("close: " + String(e.message).slice(0, 100)); }
return out;
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--body-mm", type=float, default=15.63, help="轴体本体边长（Cherry MX 数据表 15.63）")
    ap.add_argument("--pcb-uuid", default=None, help="PCB 文档 uuid（不传取工程第一个）")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)
    cli = find_cli(ns.cli)
    # 图元遍历只对「已激活的文档」生效：先激活 PCB（之前打开过封装编辑器标签时当前文档不是 PCB，getAll() 为空）
    st = ensure_pcb_active(cli, ns.session, ns.pcb_uuid)
    # ---- 先从板上器件取工程库封装 uuid（data/footprint_bodies.json 里 SW00 的 uuid 是器件 uuid，不是封装 uuid）
    fp_js = r"""
const c = ((await eda.pcb_PrimitiveComponent.getAll()) || []).find(c => c.getState_Designator() === "SW00");
if (!c) return null;
const f = c.getState_Footprint();
return { fp: f.uuid, lib: f.libraryUuid, name: f.name };
"""
    fp = invoke(cli, ns.session, fp_js, args={}, timeout_ms=60000)
    if not fp or not fp.get("fp"):
        print("板上找不到 SW00 或其封装", file=sys.stderr); return 2
    # ---- 几何全部用脚本算（mil）
    ax = (SW_AXIS_MM[0] / MIL, SW_AXIS_MM[1] / MIL)
    h = round(ns.body_mm / 2 / MIL, 3)
    box = [ax[0] - h, ax[1] - h, "L", ax[0] - h, ax[1] + h, ax[0] + h, ax[1] + h, ax[0] + h, ax[1] - h, ax[0] - h, ax[1] - h]
    box = [round(v, 3) if isinstance(v, float) else v for v in box]
    holes = [{"x": round(ax[0] + dx / MIL, 3), "y": round(ax[1] + dy / MIL, 3), "d": round(drill / MIL, 3)} for (dx, dy, drill) in NPTH_REL_AXIS_MM]
    r = invoke(cli, ns.session, JS, args={"fp": fp["fp"], "lib": fp["lib"], "box": box, "holes": holes, "dryRun": ns.dry_run}, timeout_ms=180000)
    src = r.pop("src", None)
    bad = list(r.get("errors", []))
    after = r.get("after") or {}
    # 校验：方框 4 角 = box（回读 verts 是纯数字；box 含 'L' 分隔符，先过滤）
    box_num = [v for v in box if not isinstance(v, str)]
    for p in after.get("polys", []):
        if p["layer"] in (48, 3):
            v = p["verts"]
            if len(v) != len(box_num) or any(abs(a_ - b_) > 0.01 for a_, b_ in zip(v, box_num)):
                bad.append(f"方框 L{p['layer']} 回读 {v} ≠ 规划 {box_num}")
    # 校验：多层铜圆 = 0；非多层铜圆（锡膏/阻焊）保持原数
    n12 = [f for f in after.get("fills", []) if f["layer"] == 12]
    if n12:
        bad.append(f"多层铜圆仍有 {len(n12)} 个")
    n12_before = [f for f in (r.get("before") or {}).get("fills", []) if f["layer"] == 12]
    # 校验：NPTH 3 个、位置、非金属化
    npth = [p for p in after.get("pads", []) if p["met"] is False]
    if len(npth) != 3:
        bad.append(f"NPTH 数 {len(npth)} ≠ 3")
    for h_ in holes:
        if not any(abs(p["x"] - h_["x"]) < 0.5 and abs(p["y"] - h_["y"]) < 0.5 and abs((p["hole"] or 0) - h_["d"]) < 0.5 for p in npth):
            bad.append(f"NPTH ({h_['x']},{h_['y']} Ø{h_['d']}) 回读缺")
    # 校验：两个引脚焊盘原样
    sig_before = sorted((p["num"], round(p["x"], 1), round(p["y"], 1)) for p in (r.get("before") or {}).get("pads", []) if p["met"])
    sig_after = sorted((p["num"], round(p["x"], 1), round(p["y"], 1)) for p in after.get("pads", []) if p["met"])
    if sig_before != sig_after:
        bad.append(f"引脚焊盘被改动：{sig_before} → {sig_after}")
    rep = {"note": "fix_mx_footprint.py 修正工程库 MX 封装并回读", "dry_run": ns.dry_run, "footprint": fp, "body_mm": ns.body_mm,
           "box_mil": box, "holes_mil": holes, "n_fills12_before": len(n12_before), "n_fills12_after": len(n12),
           "signal_pads": sig_after, "npth": npth, "updated": r.get("updated"), "closed": r.get("closed"), "srcLen": r.get("srcLen"),
           "steps": r.get("steps", []), "errors": bad}
    Path(ns.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    if src:
        Path(ns.out).with_suffix(".source.json").write_text(src, encoding="utf-8")
    print(f"{'核对' if ns.dry_run else '修正'} 封装 {fp['name']}：方框边长 {ns.body_mm}mm 以轴心为中心；铜圆 {len(n12_before)}→{len(n12)}；NPTH {len(npth)}；"
          f"{'已写回' if r.get('updated') else '未写回'}；问题 {len(bad)}")
    for b in bad:
        print("  ✗", b)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
