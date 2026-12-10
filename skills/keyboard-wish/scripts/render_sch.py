#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把原理图页渲染成 PNG/SVG（证据留档）。不依赖屏幕，后台会话可用。

实测要点：
  - sch_Document.renderRegion 的 region 是 {minX,minY,maxX,maxY}，不是 x/y/w/h
  - 返回 {ok:true, value: File} 信封，必须取 .value；File 不能过 JSON 边界，在 JS 进程内转 base64 带回
  - 后台 CLI 会话 getCurrentRenderedAreaImage() 返回 {}，不能用

用法：
  python render_sch.py --netlist 网表.json --session <id> --out 原理图.png [--width 2340] [--format png|svg]
      [--min-x 0 --min-y 0 --max-x 1170 --max-y 825]   # 默认整张 A4 图框
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import find_cli, invoke  # noqa: E402
from eda_cli import CliError  # noqa: E402
from ensure_sch_active import ensure_sch_active  # noqa: E402

JS = r"""
const a = __CLI__.args;
await eda.sch_Document.waitForAllDocsConsistent();
const r = await eda.sch_Document.renderRegion({projectId:a.projectId, schematicName:a.schematicName, pageName:a.pageName,
  region:{minX:a.minX, minY:a.minY, maxX:a.maxX, maxY:a.maxY}, width:a.width, format:a.format});
if (!r || r.ok === false) return {error: r ? r.error : 'null'};
const f = r.value;
const buf = new Uint8Array(await f.arrayBuffer());
let bin = ''; for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
return {size: f.size, type: f.type, b64: btoa(bin)};
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--netlist", required=True, nargs="+",
                    help="网表 JSON，提供 projectId/schematicName/pageName。多页给多份，逐页渲染")
    ap.add_argument("--session", required=True)
    ap.add_argument("--out", required=True,
                    help="输出文件。多页时按 <out> 的扩展名前插入 _<页名>（如 原理图_P1.png）")
    ap.add_argument("--width", type=int, default=2340, help="渲染像素宽度，默认 2340（A4 约 2 倍）")
    ap.add_argument("--format", choices=["png", "svg"], default="png")
    ap.add_argument("--min-x", type=float, default=0); ap.add_argument("--min-y", type=float, default=0)
    ap.add_argument("--max-x", type=float, default=1170); ap.add_argument("--max-y", type=float, default=825)
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)

    cli = find_cli(ns.cli)
    out = Path(ns.out)
    ok_all = True
    for path in ns.netlist:
        nl = json.loads(Path(path).read_text(encoding="utf-8"))
        page = nl.get("pageName") or "(未给)"
        # renderRegion 按 pageName 渲染，但「当前激活页」仍须对：先激活，避免渲染到别的页
        try:
            ensure_sch_active(cli, ns.session, page_name=page)
        except CliError as exc:
            print(f"页 {page} 未激活：{exc}", file=sys.stderr)
            return 2
        args = {k: nl[k] for k in ("projectId", "schematicName", "pageName") if k in nl}
        args.update({"minX": ns.min_x, "minY": ns.min_y, "maxX": ns.max_x, "maxY": ns.max_y,
                     "width": ns.width, "format": ns.format})
        r = invoke(cli, ns.session, JS, args=args, timeout_ms=180000)
        if r.get("error") or not r.get("b64"):
            print(f"页 {page} 渲染失败：", r, file=sys.stderr)
            ok_all = False
            continue
        data = base64.b64decode(r["b64"])
        dst = out if len(ns.netlist) == 1 else out.with_name("%s_%s%s" % (out.stem, page, out.suffix))
        dst.write_bytes(data)
        print(f"页 {page}：渲染 {r.get('type')} {len(data)} 字节 → {dst}")
    return 0 if ok_all else 2

if __name__ == "__main__":
    sys.exit(main())
