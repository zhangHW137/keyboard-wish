#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""原理图布线校验：用编辑器实际读回的导线与引脚，对照网表逐引脚核对。

为什么需要它：
  引脚图元不携带网络名，sch_Net.getAllNets 在 CLI 会话里返回空，
  所以「每个引脚是否接到了正确网络」只能用几何法证明：
    每个引脚的连接点 (x,y) 必须恰好是一根 net==N 的导线的端点，N 为网表指定的网络。
  导线是编辑器读回的（不是布线器的计划），所以这是对 EDA 真实状态的校验。

读接口的坑（实测）：
  sch_Primitive*.getAll() 不传参数才返回全部；传 {} 会被当成过滤条件返回 0 条。
  sch_PrimitiveComponent.getAll() 含图框(componentType=="sheet")，要过滤 componentType=="part"。

用法：
  python verify_sch.py netlist.json --session <id>
退出码：0 全部通过；1 有不一致；2 读取失败。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import find_cli, invoke  # noqa: E402
from eda_cli import CliError  # noqa: E402
from ensure_sch_active import ensure_sch_active  # noqa: E402

JS = r"""
const a = __CLI__.args;
const out = {wires:[], pins:{}, errors:[]};
const id = {projectId:a.projectId, schematicName:a.schematicName, pageName:a.pageName};
try {
  const ws = await eda.sch_PrimitiveWire.getAll();
  out.wires = (ws||[]).map(w => ({primitiveId:w.primitiveId, line:w.line, net:w.net}));
} catch (e) { out.errors.push('wire:'+String(e.message).slice(0,150)); }
try {
  const comps = await eda.sch_PrimitiveComponent.getAll();
  for (const c of (comps||[])) {
    if (c.componentType !== 'part' || !c.designator) continue;
    try {
      const ps = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(c.primitiveId);
      out.pins[c.designator] = (ps||[]).map(p => ({pinNumber:String(p.pinNumber), x:p.x, y:p.y}));
    } catch (e) { out.errors.push('pin:'+c.designator+':'+String(e.message).slice(0,100)); }
  }
} catch (e) { out.errors.push('comp:'+String(e.message).slice(0,150)); }
return out;
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("netlist", nargs="+",
                    help="网表 JSON。多页给多份（每页一份，sch_pages --netlist-out-dir 的产物）")
    ap.add_argument("--session", required=True)
    ap.add_argument("--out", default=None, help="校验报告 JSON（多页时含 pages 段）")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)
    cli = find_cli(ns.cli)

    reports, all_pass = {}, True
    for path in ns.netlist:
        nl = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(nl, dict) or not isinstance(nl.get("nets"), list):
            print(f"输入错误：{path} 应是含 nets 的网表对象（实际顶层键 "
                  f"{list(nl)[:6] if isinstance(nl, dict) else type(nl).__name__}）", file=sys.stderr)
            return 2
        page = nl.get("pageName") or "(未给)"
        # 读接口无页参数、取当前激活页 -> 每页必须先激活
        try:
            ensure_sch_active(cli, ns.session, page_name=page)
        except CliError as exc:
            print(f"页 {page} 未激活：{exc}", file=sys.stderr)
            return 2
        args = {k: nl[k] for k in ("projectId", "schematicName", "pageName") if k in nl}
        r = invoke(cli, ns.session, JS, args=args, timeout_ms=180000)
        if r.get("errors"):
            print(f"页 {page} 读取失败：", r["errors"][:5], file=sys.stderr)
            return 2

        wires, pins = r["wires"], r["pins"]
        endpoint: dict[tuple, list] = {}
        for w in wires:
            x1, y1, x2, y2 = w["line"]
            endpoint.setdefault((x1, y1), []).append(w["net"])
            endpoint.setdefault((x2, y2), []).append(w["net"])

        want = {ref: n["net"] for n in nl["nets"] for ref in n["pins"]}
        mism, no_pin = [], []
        for ref, net in want.items():
            d, pn = ref.split(".", 1)
            ps = pins.get(d)
            if ps is None:
                no_pin.append(ref); continue
            p = next((q for q in ps if q["pinNumber"] == pn), None)
            if p is None:
                no_pin.append(ref); continue
            nets_at = endpoint.get((p["x"], p["y"]), [])
            if nets_at.count(net) != 1:
                mism.append({"ref": ref, "want": net, "wires_at_pin": nets_at})

        # 每网络导线数：多页下只对【本页】成立（跨页网络在两页各有一份，同名网标并网），
        # 所以这里比的是「本页网表里该网络的引脚数」与「本页读回的该网络导线数」。
        wire_count = Counter(w["net"] for w in wires)
        want_count = {n["net"]: len(n["pins"]) for n in nl["nets"]}
        count_diff = {k: (want_count.get(k, 0), v) for k, v in wire_count.items() if want_count.get(k, 0) != v}
        missing_nets = [k for k in want_count if k not in wire_count]
        unnamed = wire_count.get("", 0) + wire_count.get(None, 0)

        report = {
            "pageName": page,
            "wires_in_schematic": len(wires),
            "parts_read": len(pins),
            "refs_expected": len(want),
            "pin_net_mismatches": mism,
            "refs_without_pin": no_pin,
            "wire_count_per_net_diff": count_diff,
            "nets_missing_in_schematic": missing_nets,
            "wires_without_net": unnamed,
            "pass": not (mism or no_pin or count_diff or missing_nets or unnamed),
        }
        reports[page] = report
        print(f"=== 页 {page} ===")
        print(f"导线 {len(wires)} 根，器件 {len(pins)} 颗，网表引脚引用 {len(want)} 个")
        print(f"  引脚-网络不一致：{len(mism)}   引脚不存在：{len(no_pin)}   每网络导线数差异：{len(count_diff)}")
        print(f"  网表有而图中无的网络：{len(missing_nets)}   无网络名的导线：{unnamed}")
        for k in ("pin_net_mismatches", "refs_without_pin", "wire_count_per_net_diff", "nets_missing_in_schematic"):
            if report[k]:
                print("   ", k, json.dumps(report[k], ensure_ascii=False)[:600])
        print("  校验结果：", "通过 ✅" if report["pass"] else "未通过 ❌")
        if not report["pass"]:
            all_pass = False

    if ns.out:
        Path(ns.out).write_text(json.dumps({"pass": all_pass, "pages": reports}, ensure_ascii=False, indent=1),
                                encoding="utf-8")
    print("总结果：", "通过 ✅" if all_pass else "未通过 ❌")
    return 0 if all_pass else 1

if __name__ == "__main__":
    sys.exit(main())
