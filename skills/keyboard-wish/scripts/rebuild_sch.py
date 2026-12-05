#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""重建原理图页：清空导线与器件（保留图框）→ 按放置清单重放 → 写区块标题。

什么时候用：
  - 分区布局调整后（zone_layout.py 产出新的放置清单）
  - 有器件被 update() 变成「空壳」（DRC 报 MISSDEVICE / MISSFOOTPRINT）
不要用 update 移动器件：它返回 ok:true 却会清空 component.uuid / footprint.uuid。

用法：
  python rebuild_sch.py --session <id> --placement 放置清单.json [--titles 区块标题.json]
      放置清单 = zone_layout.py 的输出（或 place_parts 的参数）；重建后须重跑 read_sch → wire_sch → verify_sch → sch_drc
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import find_cli, invoke  # noqa: E402

JS = (HERE / "js" / "rebuild_sch.js").read_text(encoding="utf-8")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--placement", required=True)
    ap.add_argument("--titles", default=None)
    ap.add_argument("--out", default=None, help="返回值存档")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)

    pl = json.loads(Path(ns.placement).read_text(encoding="utf-8"))
    items = pl["items"] if isinstance(pl, dict) else pl
    titles = json.loads(Path(ns.titles).read_text(encoding="utf-8")) if ns.titles else []
    args = {k: pl[k] for k in ("projectId", "schematicName", "pageName") if k in pl}
    if "projectId" not in args:
        print("放置清单顶层缺 projectId/schematicName/pageName", file=sys.stderr); return 2
    args["items"] = [{k: it[k] for k in ("libraryUuid", "name", "symbolUuid", "x", "y", "designator")} for it in items]
    args["titles"] = titles

    r = invoke(find_cli(ns.cli), ns.session, JS, args=args, timeout_ms=300000)
    if ns.out:
        Path(ns.out).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"清除导线 {r.get('removedWires')}，清除器件 {r.get('removedParts')}；放置 {r.get('placed')}，标题 {r.get('titles')}")
    bad = (r.get("failed") or []) + (r.get("titleFailed") or [])
    for b in bad[:10]: print("  失败：", json.dumps(b, ensure_ascii=False), file=sys.stderr)
    print("重建结果：", "成功 ✅" if not bad else f"有 {len(bad)} 项失败 ❌")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
