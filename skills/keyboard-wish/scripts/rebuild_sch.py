#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""重建原理图页（只做 Source 操作）：清空导线与器件（保留图框）→ 按放置清单重放。

什么时候用：
  - 分区布局调整后（zone_layout.py 产出新的放置清单）
  - 有器件被 update() 变成「空壳」（DRC 报 MISSDEVICE / MISSFOOTPRINT）
不要用 update 移动器件：它返回 ok:true 却会清空 component.uuid / footprint.uuid。

完整流程（顺序不能乱）：
  rebuild_sch.py → wire_sch.py → decorate_sch.py（标题+边框，旧图元 API，不能与 Source 写入同脚本）
  → verify_sch.py（几何）→ sch_drc.py（官方 DRC）→ render_sch.py（留档）
  几何校验 + DRC 都过才算完成。

用法：
  python rebuild_sch.py --session <id> --placement 放置清单.json [--out 返回.json]
      放置清单 = zone_layout.py 的输出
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
    ap.add_argument("--out", default=None, help="返回值存档")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)

    pl = json.loads(Path(ns.placement).read_text(encoding="utf-8"))
    items = pl["items"] if isinstance(pl, dict) else pl
    args = {k: pl[k] for k in ("projectId", "schematicName", "pageName") if k in pl}
    if "projectId" not in args:
        print("放置清单顶层缺 projectId/schematicName/pageName", file=sys.stderr); return 2
    args["items"] = [{k: it[k] for k in ("libraryUuid", "name", "symbolUuid", "x", "y", "designator")} for it in items]

    r = invoke(find_cli(ns.cli), ns.session, JS, args=args, timeout_ms=300000)
    if ns.out:
        Path(ns.out).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    if r.get("abort"):
        print("中止（未改动任何图元）：" + r["abort"], file=sys.stderr)
        return 2
    print(f"清除导线 {r.get('removedWires')}，清除器件 {r.get('removedParts')}；放置 {r.get('placed')}/{len(items)}")
    b = r.get("barriers") or {}
    def _ok(x): return "ok" if isinstance(x, dict) and x.get("ok") is True else "✗"
    p = b.get("persist")
    pst = "ok" if isinstance(p, dict) and (p.get("ok") is True or p.get("notApplicable") is True) else "✗"
    print(f"屏障：画布(清空后) {_ok(b.get('afterRemove'))}  画布(放置后) {_ok(b.get('afterAdd'))}  磁盘 {pst}")
    bad = r.get("failed") or []
    for x in bad[:10]: print("  失败：", json.dumps(x, ensure_ascii=False), file=sys.stderr)
    ok = (not bad and r.get("placed") == len(items)
          and pst == "ok" and _ok(b.get("afterRemove")) == "ok" and _ok(b.get("afterAdd")) == "ok")
    print("重建结果：", "成功 ✅（磁盘文件仍须用 md5 变化独立核验）" if ok else f"有 {len(bad)} 项失败或屏障未过 ❌")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
