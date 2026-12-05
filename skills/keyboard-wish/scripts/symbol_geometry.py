#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""导出符号几何：designator → {bodyBBox, fullBBox, pins[{pinNumber, pinName, x, y, rotation, side, length}]}。

side 是布线方向的权威依据（见 schematic-rules 2.1）。放置后读回的器件表只给绝对坐标，
拉线方向仍需本脚本的 side。

用法：
  python symbol_geometry.py --session <id> --placement 放置清单.json --out 符号几何.json
      放置清单 = place_parts 的参数 {"items":[{designator, symbolUuid, libraryUuid, ...}]}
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
const out = {};
for (const it of a.items) {
  const g = await eda.lib_Symbol.getGeometry(it.symbolUuid, it.libraryUuid);
  out[it.designator] = g ? {
    bodyBBox: g.bodyBBox, fullBBox: g.fullBBox,
    pins: (g.pins||[]).map(p => ({pinNumber:String(p.pinNumber), pinName:p.pinName, x:p.x, y:p.y,
                                  rotation:p.rotation, side:p.side, length:p.length}))
  } : {__err:"getGeometry 返回 undefined（检查 symbolUuid 与库 UUID）"};
}
return out;
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--placement", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)
    pl = json.loads(Path(ns.placement).read_text(encoding="utf-8"))
    items = pl["items"] if isinstance(pl, dict) else pl
    r = invoke(find_cli(ns.cli), ns.session, JS, args={"items": items}, timeout_ms=180000)
    bad = {k: v for k, v in r.items() if "__err" in v}
    Path(ns.out).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"符号几何 {len(r)} 颗 → {ns.out}")
    if bad:
        print(f"{len(bad)} 颗读取失败：{list(bad)[:5]}", file=sys.stderr); return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
