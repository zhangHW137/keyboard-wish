#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读回原理图器件表：designator -> {x, y, rotation, mirror, pins[{pinNumber,pinName,x,y}]}。

为什么需要它：
  sch_SourcePrimitiveComponent.get() 只能按 designator 单查，没有「列全部」接口；
  返回的 pins[].x/y 已是图纸绝对坐标（原理图 Y 轴向上），比「锚点 + getGeometry 相对坐标」
  更可靠——放置时若旋转/镜像，相对坐标法要自己做变换，而这里编辑器已算好。

多页（2026-12-09 #48）：
  --page 可给多个页名，按页依次读回并合并成一份（位号全工程唯一，合并不会撞）。
  每页读之前必须 ensure_sch_active：Source get 虽不要求打开文档，但跨页切换后
  「当前页」会漂移，读回前显式激活才稳。
  ⚠ 单页行为与旧版完全一致（旧命令不用改）。

用法：
  python read_sch.py --session <id> --designators U1,U2,R1 --out comps.json
  python read_sch.py --session <id> --designators-from 放置清单_P1.json --out 器件读回_P1.json
  python read_sch.py --session <id> --designators-from 放置清单_P1.json 放置清单_P2.json \
         --page P1 P2 --out 器件读回_全.json
      （--designators-from 给多份时按位号合并；--page 不给则取各清单顶层的 pageName）
退出码：0 全部读回；1 有器件读取失败；2 参数错误 / 图页未激活。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import CliError, find_cli, invoke  # noqa: E402
from ensure_sch_active import ensure_sch_active  # noqa: E402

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


def _plan_pages_and_des(paths) -> tuple[list[str], dict]:
    """从多份放置清单取（页名列表, {页名: [位号]}）。非清单 JSON（如逗号串）不在此处理。"""
    pages, by_page = [], {}
    for p in paths:
        d = json.loads(Path(p).read_text(encoding="utf-8"))
        if not isinstance(d, dict) or "items" not in d:
            raise ValueError(f"{p}：不是放置清单（缺 items）")
        pg = d.get("pageName")
        if not pg:
            raise ValueError(f"{p}：顶层缺 pageName")
        if pg not in by_page:
            pages.append(pg)
            by_page[pg] = []
        for it in d["items"]:
            des = it["designator"] if isinstance(it, dict) else it
            if des in by_page[pg]:
                raise ValueError(f"{p}：页 {pg} 内位号重复 {des}")
            by_page[pg].append(des)
    return pages, by_page


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--designators", help="逗号分隔，如 U1,U2,R1（单页）")
    g.add_argument("--designators-from", nargs="+", help="放置清单 JSON（可给多份，按页合并）")
    ap.add_argument("--out", required=True)
    ap.add_argument("--project", default=None)
    ap.add_argument("--page", nargs="+", default=None, help="页名，可多个；不给则取清单顶层的 pageName")
    ap.add_argument("--no-activate", action="store_true", help="不调 ensure_sch_active（仅调试用）")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)

    cli = find_cli(ns.cli)
    result, src = {}, {}
    project = ns.project
    schematic = "Schematic1"

    if ns.designators:
        # 单页旧用法
        pages = [ns.page[0] if ns.page else "P1"]
        by_page = {pages[0]: [s.strip() for s in ns.designators.split(",") if s.strip()]}
    else:
        try:
            pages, by_page = _plan_pages_and_des(ns.designators_from)
        except (ValueError, KeyError, json.JSONDecodeError) as exc:
            print(f"输入错误：{exc}", file=sys.stderr)
            return 2
        first = json.loads(Path(ns.designators_from[0]).read_text(encoding="utf-8"))
        project = project or first.get("projectId")
        schematic = first.get("schematicName", "Schematic1")
        if ns.page:
            missing = [p for p in ns.page if p not in by_page]
            if missing:
                print(f"输入错误：--page 里的 {missing} 不在清单页 {pages} 中", file=sys.stderr)
                return 2
            pages = list(ns.page)
    if not project:
        print("缺少 projectId：用 --project 或在清单 JSON 顶层提供", file=sys.stderr)
        return 2
    # 位号全工程唯一：跨页也不许重复，否则合并后互相覆盖
    seen = {}
    for pg in pages:
        for d in by_page[pg]:
            if d in seen:
                print(f"输入错误：位号 {d} 同时出现在页 {seen[d]} 与 {pg}", file=sys.stderr)
                return 2
            seen[d] = pg

    for pg in pages:
        if not ns.no_activate:
            try:
                ensure_sch_active(cli, ns.session, page_name=pg)
            except CliError as exc:
                print(f"页 {pg} 未激活：{exc}", file=sys.stderr)
                return 2
        args = {"projectId": project, "schematicName": schematic, "pageName": pg,
                "designators": by_page[pg]}
        res = invoke(cli, ns.session, JS, args=args, timeout_ms=180000)
        for d, v in res.items():
            if d in result:
                print(f"输入错误：位号 {d} 在多页读回里重复", file=sys.stderr)
                return 2
            result[d] = v
            src[d] = pg

    bad = {k: v for k, v in result.items() if "__err" in v}
    Path(ns.out).write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    total_pins = sum(len(v.get("pins", [])) for v in result.values() if "__err" not in v)
    print("读回 %d 颗器件，%d 个引脚（页 %s）→ %s" % (
        len(result), total_pins, {pg: len(by_page[pg]) for pg in pages}, ns.out))
    if bad:
        print(f"其中 {len(bad)} 颗读取失败：{list(bad)[:10]}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
