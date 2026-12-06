#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""给 24 颗 MX 轴补 3 个非金属化孔（中心定位 Ø4.0 + 两固定脚 Ø1.7），共 72 个 NPTH。

为什么要独立一步：
  库封装 SW-TH_MX1A-11NW 只有 2 个引脚孔，5 针 MX2A 插不进去；系统库不能改，所以在 PCB 上逐键放孔
  （方案 B）。孔位由 mx_axis.py 算（两圆交点求轴心 + KiCad 孔位常数 + 旋转），本脚本只负责写入和回读。

NPTH 的做法（实测 4.1.126）：
  eda.pcb_PrimitivePad.create(12, '', x, y, 0, ['ELLIPSE', d, d], '', ['ROUND', d], 0, 0, 0, /*metallization*/false, 0)
  - layer 12 = 多层；padNumber 空串；net 空串；焊盘直径 = 孔径（非金属化孔的「焊盘」只是阻焊开窗，同径即可）
  - 回读 getState_Metallization() 必须是 false，否则就是 PTH 了

幂等（自包含，不依赖外部报告）：板上所有「独立 NPTH 且不在本次目标位置/孔径上」的一律删除；目标位上已有同径孔则保留不重建。
  --prev-report 只做交叉校验。教训：旧版靠「上次报告的 id」删旧孔，两次实战都传错文件 → 删旧 0 → 板上 144 个孔。
用法：
  python add_mx_holes.py --session <id> --axis mx_axis.json --out mx_holes_report.json [--dry-run] [--prev-report 上次报告]
退出码：0 全部建成且回读一致；1 有问题；2 输入错误。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import find_cli, invoke  # noqa: E402

JS = r"""
const a = __CLI__.args;
const out = { deleted: 0, created: [], errors: [] };
const isNpth = p => { try { return p.getState_Layer() === 12 && p.getState_Metallization() === false && !p.getState_Net() && !(p.getState_PadNumber?.() || '').length; } catch (e) { return false; } };
const onTarget = p => a.holes.some(h => Math.abs(p.getState_X() - h.x) < 0.5 && Math.abs(p.getState_Y() - h.y) < 0.5 && Math.abs(((p.getState_Hole() || [])[1] || 0) - h.d) < 0.5);
// 1. 幂等（自包含，2026-12-06 改）：板上所有「不在本次目标位置上」的独立 NPTH 一律视为旧孔删除。
//    旧逻辑 = 删 prevIds + 删落在目标位置上的 → 依赖调用方传对「上一次真实写入报告」。两次实战都传错（传了更早一轮的报告 /
//    预检文件）：旧孔 id 对不上 → 删旧 0 → 板上 144 个孔（新旧各 72）且 DRC 报重叠。现在不依赖外部文件；
//    prevIds 只用于交叉校验（报告里说上次建了这些，若它们仍在板上且不在目标位，必须都被删掉）。
const stale = [];
const kept = [];
if (!a.dryRun) {
  const del = new Set();
  for (const p of (await eda.pcb_PrimitivePad.getAll() || [])) {
    if (!isNpth(p)) continue;
    if (onTarget(p)) { kept.push(p.getState_PrimitiveId()); continue; }    // 已在目标位且孔径一致 → 保留，不重建
    const id = p.getState_PrimitiveId();
    del.add(id);
    if ((a.prevIds || []).includes(id)) stale.push(id);
  }
  if (del.size) { await eda.pcb_PrimitivePad.delete([...del]); out.deleted = del.size; }
  // 2. 只补目标位上还没有的孔
  const keptXY = [];
  for (const p of (await eda.pcb_PrimitivePad.getAll() || [])) if (kept.includes(p.getState_PrimitiveId())) keptXY.push([p.getState_X(), p.getState_Y(), (p.getState_Hole() || [])[1] || 0]);
  for (const h of a.holes) {
    if (keptXY.some(([x, y, d]) => Math.abs(x - h.x) < 0.5 && Math.abs(y - h.y) < 0.5 && Math.abs(d - h.d) < 0.5)) continue;
    try {
      const p = await eda.pcb_PrimitivePad.create(12, '', h.x, h.y, 0, ['ELLIPSE', h.d, h.d], '', ['ROUND', h.d], 0, 0, 0, false, 0);
      out.created.push(p.getState_PrimitiveId());
    } catch (e) { out.errors.push(`${h.key}: ${String(e && e.message || e)}`); }
  }
}
// 3. 回读
const after = (await eda.pcb_PrimitivePad.getAll() || []).filter(isNpth);
out.readback = after.map(p => ({ id: p.getState_PrimitiveId(), x: p.getState_X(), y: p.getState_Y(), d: (p.getState_Hole() || [])[1], met: p.getState_Metallization() }));
out.totalNpth = after.length;
out.staleFromPrev = stale;
return out;
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--axis", required=True, help="mx_axis.py 输出（须用布局后的 pcb_comps 生成）")
    ap.add_argument("--out", required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--prev-report", default=None, help="上次 add_mx_holes.py 的 --out 报告（仅做交叉校验；删除已自包含，不依赖此文件）")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)
    ax = json.loads(Path(ns.axis).read_text(encoding="utf-8"))
    holes = []
    for sw in ax["switches"]:
        for k, h in sw["holes_mil"].items():
            holes.append({"key": f"{sw['d']}.{k}", "x": h["x"], "y": h["y"], "d": h["drill_mm"] / 0.0254})
    if len(holes) != 72:
        print(f"孔数 {len(holes)} ≠ 72（24 键 × 3）", file=sys.stderr); return 2
    prev_ids = []
    if ns.prev_report and Path(ns.prev_report).exists():
        prev_ids = [p["id"] for p in json.loads(Path(ns.prev_report).read_text(encoding="utf-8")).get("readback", []) if p.get("id")]
    r = invoke(find_cli(ns.cli), ns.session, JS, args={"holes": holes, "dryRun": ns.dry_run, "prevIds": prev_ids}, timeout_ms=300000)
    bad = list(r.get("errors", []))
    # 最终态校验在下面（回读集合 == 目标集合）。这里只拦「删了旧孔但 create 全部报错」的真故障；
    # 「删旧 72 / 本次 create 0」是合法的（目标位孔上一轮已建好，走保留分支），曾误报过。
    if r.get("errors") and not r.get("created"):
        bad.append(f"删除了 {r.get('deleted')} 个旧孔且全部 create 失败（板上 NPTH 可能不足，检查 errors）")
    got = {(round(p["x"], 1), round(p["y"], 1), round(p["d"], 1)) for p in r.get("readback", [])}
    want = {(round(h["x"], 1), round(h["y"], 1), round(h["d"], 1)) for h in holes}
    missing = want - got
    extra = got - want
    if missing:
        bad.append(f"回读缺 {len(missing)} 个孔，例如 {sorted(missing)[:3]}")
    if extra:
        bad.append(f"回读多出 {len(extra)} 个非目标 NPTH，例如 {sorted(extra)[:3]}")
    if any(p["met"] for p in r.get("readback", [])):
        bad.append("有孔被金属化了（不是 NPTH）")
    rep = {"note": "add_mx_holes.py 写入并回读", "dry_run": ns.dry_run, "n_want": len(holes), "n_total_npth": r.get("totalNpth"),
           "deleted": r.get("deleted"), "created": len(r.get("created", [])), "errors": bad, "readback": r.get("readback")}
    Path(ns.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{'核对' if ns.dry_run else '写入'} NPTH：目标 {len(holes)}，板上有 {r.get('totalNpth')}，删旧 {r.get('deleted')}，问题 {len(bad)}")
    for b in bad[:10]:
        print("  ✗", b)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
