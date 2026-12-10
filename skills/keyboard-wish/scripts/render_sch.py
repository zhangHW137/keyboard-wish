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
from sch_pages import dup_pages  # noqa: E402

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
    # 页名重复时两页渲染图会写到同一个路径互相覆盖，而命令照样 exit 0
    docs = [(p, json.loads(Path(p).read_text(encoding="utf-8"))) for p in ns.netlist]
    probs = dup_pages([nl.get("pageName") or "(未给)" for _, nl in docs])
    for x in probs:
        print("输入错误：" + x, file=sys.stderr)
    if probs:
        return 2
    multi = len(docs) > 1
    ok_all = True
    for path, nl in docs:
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
        dst = page_out_path(ns.out, page, multi)
        dst.write_bytes(data)
        print(f"页 {page}：渲染 {r.get('type')} {len(data)} 字节 → {dst}")
    return 0 if ok_all else 2

# ---------------------------------------------------------------------------
# 纯逻辑（可离线 selftest）：多页输出文件名
# ---------------------------------------------------------------------------
def page_out_path(out, page: str, multi: bool) -> Path:
    """多页渲染的输出路径：单页原样返回，多页在扩展名前插入 _<页名>。

    为什么必须区分（2026-12-09 #48）：
      两页各渲染一张图，若都写到 --out 给的同一个路径，后一张会【静默覆盖】前一张——
      命令照样打印「渲染成功」并 exit 0，证据目录里只剩最后一页的图。
    """
    p = Path(out)
    if not multi:
        return p
    return p.with_name("%s_%s%s" % (p.stem, page, p.suffix))


# ---------------------------------------------------------------------------
# selftest（登记式，分母 = 登记条数）
# ---------------------------------------------------------------------------
def _selftest() -> int:
    cases = []

    def case(name, fn):
        cases.append((name, fn))

    def expect(cond, msg=""):
        return (True, "") if cond else (False, msg or "条件为假")

    try:
        case("RN1 单页：原样返回 --out", lambda: expect(
            str(page_out_path("evidence/原理图.png", "P1", False)) == str(Path("evidence/原理图.png")),
            "得到 %s" % (page_out_path("evidence/原理图.png", "P1", False),)))

        case("RN2 多页：扩展名前插 _<页名>", lambda: expect(
            page_out_path("evidence/原理图.png", "P2", True).name == "原理图_P2.png",
            "得到 %s" % (page_out_path("evidence/原理图.png", "P2", True).name,)))

        case("RN3 多页：目录不变", lambda: expect(
            page_out_path("evidence/原理图.png", "P1", True).parent == Path("evidence"),
            "得到 %s" % (page_out_path("evidence/原理图.png", "P1", True).parent,)))

        case("RN4 多页两页输出名不同（不会互相覆盖）", lambda: expect(
            page_out_path("a.png", "P1", True) != page_out_path("a.png", "P2", True), ""))

        # 无扩展名时 suffix 为空，仍能插页名而不报错
        case("RN5 无扩展名：仍能插页名", lambda: expect(
            page_out_path("out", "P1", True).name == "out_P1",
            "得到 %s" % (page_out_path("out", "P1", True).name,)))

        # 扩展名是 .svg 时同样按扩展名前插入（不是追加在末尾）
        case("RN6 svg：插在 .svg 之前", lambda: expect(
            page_out_path("a.svg", "P1", True).name == "a_P1.svg",
            "得到 %s" % (page_out_path("a.svg", "P1", True).name,)))

        case("RN7 dup_pages 两页不同名：无问题", lambda: expect(
            dup_pages(["P1", "P2"]) == [], ""))
        case("RN8 dup_pages 页名重复：拦下（否则两页渲染图互相覆盖）", lambda: expect(
            len(dup_pages(["P1", "P1"])) == 1, ""))

        n_ok = 0
        for name, fn in cases:
            try:
                ok, msg = fn()
            except Exception as exc:                  # noqa: BLE001
                ok, msg = False, "异常 %s: %s" % (type(exc).__name__, exc)
            n_ok += bool(ok)
            print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name, ("  <- " + msg) if not ok else ""))
    finally:
        pass
    print("render_sch selftest %d/%d" % (n_ok, len(cases)))
    return 0 if n_ok == len(cases) else 1


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    sys.exit(main())
