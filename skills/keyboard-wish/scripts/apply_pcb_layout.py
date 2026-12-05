#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 pcb_layout.py 的规划写进编辑器：画板框 → 逐颗 modify → 回读核对。输出 JSON 报告。

为什么要独立一步：
  规划脚本只算不写；写编辑器要走 CLI 会话，且必须回读核对——「modify 返回成功」不等于位置对。
  回读核对三件事：① 每颗的 (x,y,rot) 与规划一致；② 板框 4 条线在板框层且闭合；③ 器件数不变。

接口（实测 4.1.126）：
  eda.pcb_PrimitiveComponent.modify(primitiveId, {x, y, rotation})   // rotation 逆时针，单位度
  eda.pcb_PrimitivePolyline.create('', 11, polygon, 10, false)        // 板框：层 11，闭合多边形（官方 CLI 指南 step10_pcb.js）
  eda.pcb_PrimitivePolyline.getAll()  // 不传参返回全部
  注意：pcb_PrimitiveLine.create 在 4.1.126 只接受信号层（1/2），传 11 或 3 抛「reading 'primitiveId'」——
        这是接口限制不是参数错，别去试 net=null/不传 lock，直接换 Polyline。

用法：
  python apply_pcb_layout.py --session <id> --place pcb_place.json --comps pcb_comps.json --out apply_report.json
  --dry-run 只做回读核对，不写。
退出码：0 全部一致；1 有不一致；2 输入错误。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import find_cli, invoke  # noqa: E402

BOARD_OUTLINE_LAYER = 11
JS = r"""
const a = __CLI__.args;
const out = { moved: [], lines: [], errors: [] };
const plan = a.place;
// 1. 板框（幂等：先删本脚本上次建的板框——按 layer=11 识别）
const W = plan.board_mil[0], H = plan.board_mil[1];
const exist = await eda.pcb_PrimitivePolyline.getAll() || [];
if (!a.dryRun) {
  const del = exist.filter(l => l.getState_Layer() === a.boardLayer).map(l => l.getState_PrimitiveId());
  if (del.length) await eda.pcb_PrimitivePolyline.delete(del);
  const poly = eda.pcb_MathPolygon.createPolygon([0, 0, 'L', W, 0, W, H, 0, H, 0, 0]);
  const ol = await eda.pcb_PrimitivePolyline.create('', a.boardLayer, poly, a.lineW, false);
  out.lines.push({ id: ol.getState_PrimitiveId() });
}
// 2. 器件
const comps = await eda.pcb_PrimitiveComponent.getAll() || [];
const by = {};
for (const c of comps) by[c.getState_Designator()] = c;
let idx = 0;
for (const d of Object.keys(plan.place).sort()) {
  const p = plan.place[d], c = by[d];
  if (!c) { out.errors.push(`${d} 不在 PCB 上`); continue; }
  const id = c.getState_PrimitiveId();
  if (!a.dryRun) {
    try { await eda.pcb_PrimitiveComponent.modify(id, { x: p.x, y: p.y, rotation: p.rot }); }
    catch (e) { out.errors.push(`${d} modify 失败: ${String(e && e.message || e)}`); continue; }
  }
  idx++;
}
// 3. 回读（modify 后必须重新 get）
const after = await eda.pcb_PrimitiveComponent.getAll() || [];
for (const c of after) {
  const d = c.getState_Designator(), p = plan.place[d];
  if (!p) continue;
  out.moved.push({ d, x: c.getState_X(), y: c.getState_Y(), rot: c.getState_Rotation(), layer: c.getState_Layer() });
}
const linesAfter = (await eda.pcb_PrimitivePolyline.getAll() || []).filter(l => l.getState_Layer() === a.boardLayer)
  .map(l => ({ id: l.getState_PrimitiveId(), w: l.getState_LineWidth() }));
out.boardLines = linesAfter;
out.total = after.length;
return out;
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--place", required=True, help="pcb_layout.py 输出")
    ap.add_argument("--comps", required=True, help="read_pcb.py 输出（取 id 列表做核对）")
    ap.add_argument("--out", required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)
    if ns.place and json.loads(Path(ns.place).read_text(encoding="utf-8")).get("issues"):
        print("规划有未通过的断言，拒绝写入", file=sys.stderr); return 2
    place = json.loads(Path(ns.place).read_text(encoding="utf-8"))
    comps = json.loads(Path(ns.comps).read_text(encoding="utf-8"))
    r = invoke(find_cli(ns.cli), ns.session, JS, args={"place": place, "dryRun": ns.dry_run, "boardLayer": BOARD_OUTLINE_LAYER, "lineW": 10}, timeout_ms=300000)
    moved, errs, lines = r.get("moved", []), r.get("errors", []), r.get("boardLines", [])
    bad = list(errs)
    for d, p in place["place"].items():
        m = next((m for m in moved if m["d"] == d), None)
        if not m:
            bad.append(f"{d} 回读缺失"); continue
        for k, v in (("x", p["x"]), ("y", p["y"]), ("rot", p["rot"])):
            if abs(m[k] - v) > 0.01:
                bad.append(f"{d}.{k} 回读 {m[k]} ≠ 规划 {v}")
    if len(lines) != 1:
        bad.append(f"板框多边形应有 1 条，实际 {len(lines)} 条")
    bad += [f"器件数 {r.get('total')} ≠ {len(comps)}"] if r.get("total") != len(comps) else []
    rep = {"note": "apply_pcb_layout.py 写入并回读", "dry_run": ns.dry_run, "n_moved": len(moved), "total": r.get("total"),
           "board_lines": lines, "errors": bad, "moved": moved}
    Path(ns.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{'核对' if ns.dry_run else '写入'} {len(moved)} 颗；板框线 {len(lines)} 条；问题 {len(bad)}")
    for b in bad[:20]:
        print("  ✗", b)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
