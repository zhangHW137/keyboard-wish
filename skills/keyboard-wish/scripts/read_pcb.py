#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读取 PCB 当前状态：每颗器件的位置、旋转、层、封装、焊盘绝对坐标与网络。输出 JSON。

为什么要独立一步：
  布局脚本需要焊盘绝对坐标来算包围盒、核对轴心、检查重叠；器件对象上的 pads[] 只是引用
  （primitiveId + padNumber + net），没有几何。几何要用 pcb_PrimitiveComponent.getAllPinsByPrimitiveId 逐颗取。

pad 对象关键字段（实测 4.1.126）：x, y（mil，绝对坐标）, pad（["RECT",w,h,r] | ["ELLIPSE",w,h]）,
  hole（null 或 ["ROUND", d]）, metallization, net, padNumber, layer。

用法：
  python read_pcb.py --session <id> --out pcb_comps.json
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
const comps = await eda.pcb_PrimitiveComponent.getAll() || [];
const out = [];
for (const c of comps) {
  let pins = [];
  try { pins = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(c.primitiveId) || []; } catch (e) {}
  out.push({
    d: c.designator, id: c.primitiveId, x: c.x, y: c.y, rot: c.rotation, layer: c.layer,
    fp: c.footprint && c.footprint.name, fpUuid: c.footprint && c.footprint.uuid,
    supplierId: c.supplierId, addIntoBom: c.addIntoBom,
    pads: pins.map(p => ({n: p.padNumber, x: p.x, y: p.y, rot: p.rotation, net: p.net, pad: p.pad, hole: p.hole,
                          met: p.metallization, layer: p.layer, id: p.primitiveId}))
  });
}
out.sort((a,b) => a.d.localeCompare(b.d, undefined, {numeric:true}));
let nets = [];
try { nets = await eda.pcb_Net.getAllNetsName() || []; } catch (e) {}
return {components: out, nets};
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)
    r = invoke(find_cli(ns.cli), ns.session, JS, args={}, timeout_ms=240000)
    comps, nets = r.get("components", []), r.get("nets", [])
    Path(ns.out).write_text(json.dumps(comps, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"读回 {len(comps)} 颗器件，{sum(len(c['pads']) for c in comps)} 个焊盘，{len(nets)} 个网络 → {ns.out}")
    return 0 if comps else 1


if __name__ == "__main__":
    sys.exit(main())
