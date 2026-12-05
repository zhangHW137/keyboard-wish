#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读回原理图器件表：designator → {x, y, rotation, mirror, pins[{pinNumber, pinName, x, y}]}。

为什么需要它：
  sch_SourcePrimitiveComponent.get() 只能按 designator 单查，没有「列全部」接口；
  返回的 pins[].x/y 已是图纸绝对坐标（原理图 Y 轴向上），比「锚点 + getGeometry 相对坐标」
  更可靠——放置时若旋转/镜像，相对坐标法要自己做变换，而这里编辑器已算好。

用法：
  python read_sch.py --session <id> --designators U1,U2,R1 --out comps.json
  python read_sch.py --session <id> --designators-from placement.json --out comps.json
      （placement.json 为 {"items":[{designator,...}]} 或 [designator,...]）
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
const base = {projectId:a.projectId, schematicName:a.schematicName, pageName:a.pageName};
const out = {};
for (const d of a.designators) {
  try {
    const r = await eda.sch_SourcePrimitiveComponent.get({...base, designator:d});
    out[d] = (r && r.ok) ? r.value : {__err: JSON.stringify(r).slice(0,200)};
  } catch (e) { out[d] = {__err: String(e && e.message || e).slice(0,200)}; }
}
return out;
"""


def _designators(src: str) -> list[str]:
    txt = Path(src).read_text(encoding="utf-8")
    if src.lower().endswith(".json"):
        d = json.loads(txt)
        items = d.get("items", d) if isinstance(d, dict) else d
        out = []
        for it in items:
            out.append(it["designator"] if isinstance(it, dict) else it)
        return out
    return [s.strip() for s in txt.split(",") if s.strip()]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--designators", help="逗号分隔，如 U1,U2,R1")
    g.add_argument("--designators-from", help="放置清单 JSON（place_parts 的 args 或其 items）")
    ap.add_argument("--out", required=True)
    ap.add_argument("--project", default=None)
    ap.add_argument("--page", default="P1")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)

    des = _designators(ns.designators or ns.designators_from)
    src = {}
    if ns.designators_from and ns.designators_from.lower().endswith(".json"):
        src = json.loads(Path(ns.designators_from).read_text(encoding="utf-8"))
    project = ns.project or src.get("projectId")
    if not project:
        print("缺少 projectId：用 --project 或在清单 JSON 顶层提供", file=sys.stderr)
        return 2

    cli = find_cli(ns.cli)
    args = {"projectId": project, "schematicName": src.get("schematicName", "Schematic1"),
            "pageName": ns.page, "designators": des}
    res = invoke(cli, ns.session, JS, args=args, timeout_ms=180000)
    bad = {k: v for k, v in res.items() if "__err" in v}
    Path(ns.out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    total_pins = sum(len(v.get("pins", [])) for v in res.values())
    print(f"读回 {len(res)} 颗器件，{total_pins} 个引脚 → {ns.out}")
    if bad:
        print(f"其中 {len(bad)} 颗读取失败：{list(bad)[:10]}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
