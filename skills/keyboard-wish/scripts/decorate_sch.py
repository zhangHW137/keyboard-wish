#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""原理图分区装饰：区块标题 + 区块边框（带样式）。在 rebuild_sch + wire_sch 之后单独跑。

为什么要单独一步（实测，2026-12-05）：
  Source API（sch_SourcePrimitive*.add/remove）故意不提供样式参数——
  sch_SourcePrimitiveRectangle.add 建的矩形 color/fillColor/lineWidth 全为 null 且【渲染不可见】；
  sch_SourcePrimitiveText.add 建的标题 fontSize/bold 为 null，默认小字整页渲染不可读。
  带样式要用旧图元 API（sch_PrimitiveText.create / sch_PrimitiveRectangle.create），
  但旧图元 API 改的是画布对象：同一脚本里只要有 Source 写入（删/放器件），画布重建时会把它建的图元整体丢弃。
  所以顺序必须是：rebuild_sch（Source）→ wire_sch（Source）→ 【本脚本】（画布）。

用法：
  python decorate_sch.py --session <id> --titles 区块标题.json --placement 放置清单.json [--out 返回.json]
  两个文件都由 zone_layout.py 产出。rect 在放置清单 zones[].rect，是左下角坐标；
  旧图元 API 的 create 要左上角且 y 不翻转，这里换算 topLeftY = y + height。
退出码：0 全部建成且回读数量一致；1 有失败或回读数量不符；2 调用失败。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import find_cli, invoke  # noqa: E402

JS = (HERE / "js" / "decorate_sch.js").read_text(encoding="utf-8")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--titles", required=True, help="zone_layout.py --titles-out 的输出")
    ap.add_argument("--placement", required=True, help="zone_layout.py --out 的输出（含 zones[].rect）")
    ap.add_argument("--out", default=None)
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)

    titles = json.loads(Path(ns.titles).read_text(encoding="utf-8"))
    pl = json.loads(Path(ns.placement).read_text(encoding="utf-8"))
    zones = pl.get("zones") or {}
    args = {
        "titles": [dict(t, kind=t.get("kind") or ("title" if i % 2 == 0 else "note")) for i, t in enumerate(titles)],
        "rects": [{"x": z["rect"]["x"], "y": z["rect"]["y"] + z["rect"]["height"],
                   "width": z["rect"]["width"], "height": z["rect"]["height"]}
                  for z in zones.values() if z.get("rect")],
    }
    if not args["rects"]:
        print("放置清单 zones 里没有 rect；请用新版 zone_layout.py 重新生成", file=sys.stderr); return 2

    r = invoke(find_cli(ns.cli), ns.session, JS, args=args, timeout_ms=180000)
    if r.get("titleListErr") or r.get("rectListErr") or "verify" not in r:
        print("装饰调用失败：", json.dumps(r, ensure_ascii=False)[:300], file=sys.stderr)
        if ns.out: Path(ns.out).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
        return 2
    v = r.get("verify", {})
    print(f"清除旧标题 {r.get('removedTitles')}，清除旧边框 {r.get('removedRects')}；"
          f"建标题 {r.get('titles')}/{len(args['titles'])}，建边框 {r.get('rects')}/{len(args['rects'])}；"
          f"回读 标题 {v.get('titles')}/{v.get('titlesExpected')} 边框 {v.get('rects')}/{v.get('rectsExpected')}")
    for b in (r.get("titleFailed") or [])[:6] + (r.get("rectFailed") or [])[:6]:
        print("  失败：", json.dumps(b, ensure_ascii=False)[:200], file=sys.stderr)
    ok = (not r.get("titleFailed") and not r.get("rectFailed")
          and v.get("titles") == len(args["titles"]) and v.get("rects") == len(args["rects"]))
    if ns.out: Path(ns.out).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    print("装饰结果：", "成功 ✅（回读一致）" if ok else "未完全成功 ❌")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
