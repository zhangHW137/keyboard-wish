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

2026-12-10 独立审查修的 4 处：
  M-08 check_pages_in_plan 只查单向 —— 清单 2 页而 --page 只写 1 页时静默漏读一页并 exit 0。
       加反向检查（清单页必须都在 --page 里）。
  M-09 --designators 配多个 --page 时只取 ns.page[0] —— P2 完全没读而 exit 0。
       --designators 是「单页旧用法」，多页没有位号归属信息，猜不了分配，
       所以给多个 --page 直接 rc 2 报错，而不是静默只读第一页。
  M-10 只遍历 EDA 返回里【存在的】key 做 __err 检查 —— 请求 3 颗读回 1 颗时 bad 为空、exit 0。
       加「请求了但返回里根本没有」检查，归入读取失败 rc 1。
  L-05 schematicName 硬编码 "Schematic1" 且 --designators 路径下用户无手段修正 —— 加 --schematic。
  另顺手修同文件里的 M-16/M-17 同类问题（invoke CliError 冒泡、读文件异常冒泡、
  EDA 返回非 dict / value 非 dict 触发 TypeError、--out 写不出仍 exit 0）。
  删掉死代码 _designators()（全仓库无引用，--designators 走的是直接 split）。

用法：
  python read_sch.py --session <id> --designators U1,U2,R1 --out comps.json
  python read_sch.py --session <id> --designators-from 放置清单_P1.json --out 器件读回_P1.json
  python read_sch.py --session <id> --designators-from 放置清单_P1.json 放置清单_P2.json \
         --page P1 P2 --out 器件读回_全.json
      （--designators-from 给多份时按位号合并；--page 不给则取各清单顶层的 pageName）
退出码：0 全部读回；1 有器件读取失败（含 EDA 没返回的）；2 参数错误 / 输入错误 / 图页未激活。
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


def _plan_pages_and_des(paths) -> tuple[list[str], dict, dict]:
    """从多份放置清单取（页名列表, {页名: [位号]}, 第一份清单的顶层键）。

    非清单 JSON（如逗号串）不在此处理。
    返回第一份清单的顶层键，是为了 main() 不必为拿 projectId/schematicName 再读一遍文件
    （旧写法读两遍，第二遍不在 try 里 —— 文件在两次读之间没了就抛未捕获异常）。
    """
    pages, by_page, first = [], {}, {}
    for i, p in enumerate(paths):
        d = json.loads(Path(p).read_text(encoding="utf-8"))
        if not isinstance(d, dict) or "items" not in d:
            raise ValueError(f"{p}：不是放置清单（缺 items）")
        if not isinstance(d["items"], list):
            raise ValueError(f"{p}：items 不是数组（实际 {type(d['items']).__name__}）")
        pg = d.get("pageName")
        if not pg or not isinstance(pg, str):
            raise ValueError(f"{p}：顶层缺 pageName")
        if i == 0:
            first = {k: v for k, v in d.items() if k != "items"}
        if pg not in by_page:
            pages.append(pg)
            by_page[pg] = []
        for it in d["items"]:
            des = it["designator"] if isinstance(it, dict) else it
            if not isinstance(des, str) or not des:
                raise ValueError(f"{p}：页 {pg} 有 item 的 designator 不是非空字符串：{it!r}")
            if des in by_page[pg]:
                raise ValueError(f"{p}：页 {pg} 内位号重复 {des}")
            by_page[pg].append(des)
    return pages, by_page, first


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--designators", help="逗号分隔，如 U1,U2,R1（单页）")
    g.add_argument("--designators-from", nargs="+", help="放置清单 JSON（可给多份，按页合并）")
    ap.add_argument("--out", required=True)
    ap.add_argument("--project", default=None)
    ap.add_argument("--schematic", default=None,
                    help="原理图名；不给则取清单顶层 schematicName，再不给退回 Schematic1")
    ap.add_argument("--page", nargs="+", default=None, help="页名，可多个；不给则取清单顶层的 pageName")
    ap.add_argument("--no-activate", action="store_true", help="不调 ensure_sch_active（仅调试用）")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)

    cli = find_cli(ns.cli)
    result, src = {}, {}
    project = ns.project
    schematic = ns.schematic or "Schematic1"

    if ns.designators:
        # 单页旧用法。--designators 只是一串位号，没有页归属信息，
        # 所以给多个 --page 时无法分配位号到页 —— 报错而不是静默只读第一页（M-09）。
        if ns.page and len(ns.page) > 1:
            print("输入错误：--designators 是单页用法，给了多个 --page %s 无法确定位号归属；"
                  "多页请改用 --designators-from（清单顶层带 pageName）" % (ns.page,),
                  file=sys.stderr)
            return 2
        pages = [ns.page[0] if ns.page else "P1"]
        by_page = {pages[0]: [s.strip() for s in ns.designators.split(",") if s.strip()]}
        if not by_page[pages[0]]:
            print("输入错误：--designators 没有给出任何位号", file=sys.stderr)
            return 2
    else:
        try:
            pages, by_page, first = _plan_pages_and_des(ns.designators_from)
        except (ValueError, KeyError, TypeError, OSError, json.JSONDecodeError) as exc:
            print(f"输入错误：{exc}", file=sys.stderr)
            return 2
        project = project or first.get("projectId")
        schematic = ns.schematic or first.get("schematicName") or "Schematic1"
        if ns.page:
            probs = check_pages_in_plan(ns.page, by_page)
            for x in probs:
                print("输入错误：" + x, file=sys.stderr)
            if probs:
                return 2
            pages = list(ns.page)
    if not project:
        print("缺少 projectId：用 --project 或在清单 JSON 顶层提供", file=sys.stderr)
        return 2
    # 位号全工程唯一：跨页也不许重复，否则合并后互相覆盖
    probs = check_cross_page_dup(pages, by_page)
    for x in probs:
        print("输入错误：" + x, file=sys.stderr)
    if probs:
        return 2

    for pg in pages:
        if not ns.no_activate:
            try:
                ensure_sch_active(cli, ns.session, page_name=pg)
            except CliError as exc:
                print(f"页 {pg} 未激活：{exc}", file=sys.stderr)
                return 2
        want = by_page[pg]
        args = {"projectId": project, "schematicName": schematic, "pageName": pg,
                "designators": want}
        try:
            res = invoke(cli, ns.session, JS, args=args, timeout_ms=180000)
        except CliError as exc:
            # 调用失败必须 rc 2：与「有器件读取失败」rc 1 区分开，调用方才知道该重试会话
            print(f"页 {pg} 读取调用失败：{exc}", file=sys.stderr)
            return 2
        if not isinstance(res, dict):
            print("输入错误：页 %s 的 EDA 返回不是对象（实际 %s）：%r"
                  % (pg, type(res).__name__, str(res)[:200]), file=sys.stderr)
            return 2
        for d, v in res.items():
            if d in result:
                print(f"输入错误：位号 {d} 在多页读回里重复", file=sys.stderr)
                return 2
            if not isinstance(v, dict):
                # 旧写法直接做 `"__err" in v` —— v 是字符串/None 时抛 TypeError
                print("输入错误：页 %s 器件 %s 的返回值不是对象（实际 %s）：%r"
                      % (pg, d, type(v).__name__, str(v)[:200]), file=sys.stderr)
                return 2
            result[d] = v
            src[d] = pg
        # M-10：请求了但返回里根本没有的位号。旧写法只遍历 res.items()，
        # 这些位号连 key 都没有，bad 为空、exit 0 —— 读回「成功」但少了器件。
        for d in want:
            if d not in result:
                result[d] = {"__err": "EDA 未返回该器件（请求了但返回里没有这个 key）"}
                src[d] = pg

    bad = {k: v for k, v in result.items() if "__err" in v}
    try:
        Path(ns.out).write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError as exc:
        print("写不出（--out %s）：%s" % (ns.out, exc), file=sys.stderr)
        return 2
    total_pins = sum(len(v.get("pins", [])) for v in result.values() if "__err" not in v)
    print("读回 %d 颗器件，%d 个引脚（页 %s）→ %s" % (
        len(result), total_pins, {pg: len(by_page[pg]) for pg in pages}, ns.out))
    if bad:
        print(f"其中 {len(bad)} 颗读取失败：{list(bad)[:10]}", file=sys.stderr)
        return 1
    return 0


# ---------------------------------------------------------------------------
# 纯逻辑（可离线 selftest）：跨页位号唯一性 + --page 与清单页的双向一致性
# ---------------------------------------------------------------------------
def check_cross_page_dup(pages, by_page) -> list:
    """位号全工程唯一：跨页也不许重复。返回问题列表（空 = 通过）。

    为什么要查：多页读回会合并成一份 {位号: ...}，跨页同名会互相覆盖——
    后读的那页把前页的坐标/引脚悄悄顶掉，而读回颗数照样对得上。
    """
    probs, seen = [], {}
    for pg in pages:
        for d in by_page[pg]:
            if d in seen:
                probs.append("位号 %s 同时出现在页 %s 与 %s" % (d, seen[d], pg))
            seen[d] = pg
    return probs


def check_pages_in_plan(want_pages, by_page) -> list:
    """--page 与清单页必须【双向】一致，返回问题列表（空 = 通过）。

    单向（--page ⊆ 清单页）不够（2026-12-10 独立审查 M-08）：
      旧写法只查「--page 里的页是否都在清单页里」。给了 2 份清单而 --page 只写 1 页（漏写）时
      检查通过，只读 1 页、缺的那页器件坐标/引脚全部缺失，而命令 exit 0 并打印「读回 N 颗器件」。
      下游 wire_sch 会因缺件报错，但 attr_text_offsets / zone_layout 会静默按少一份算。
    反向（清单页 ⊆ --page）：清单里有、--page 没写的页一律报出来。
    """
    probs = ["--page 里的 %s 不在清单页 %s 中" % (p, sorted(by_page))
             for p in want_pages if p not in by_page]
    want_set = set(want_pages)
    for pg in by_page:
        if pg not in want_set:
            probs.append("清单里有页 %s 但 --page 没写 —— 该页会完全不被读回" % pg)
    return probs


# ---------------------------------------------------------------------------
# selftest（登记式，分母 = 登记条数）
# ---------------------------------------------------------------------------
def _selftest() -> int:
    cases = []

    def case(name, fn):
        cases.append((name, fn))

    def expect(cond, msg=""):
        return (True, "") if cond else (False, msg or "条件为假")

    import shutil
    import tempfile
    td = Path(tempfile.mkdtemp(prefix="read_sch_selftest_"))

    def w(name, obj):
        p = td / name
        p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        return str(p)

    def raises(fn):
        try:
            fn()
        except ValueError as exc:
            return str(exc)
        return None

    def plan(page="P1", items=None, with_items=True, **extra):
        d = {"projectId": "PID", "schematicName": "Schematic1", "pageName": page}
        if with_items:
            d["items"] = items if items is not None else [{"designator": "U1"}]
        d.update(extra)
        return d

    def ok_val(n_pins=1):
        return {"x": 1, "y": 2, "pins": [{"pinNumber": str(i), "x": i, "y": 0}
                                         for i in range(n_pins)]}

    try:
        p1 = w("P1.json", plan("P1", [{"designator": "U1"}, {"designator": "R1"}]))
        p2 = w("P2.json", plan("P2", [{"designator": "SW00"}, {"designator": "D00"}]))
        no_items = w("noitems.json", plan("P1", with_items=False))
        no_page = w("nopage.json", {"projectId": "PID", "schematicName": "S",
                                    "items": [{"designator": "U1"}]})
        dup_in_page = w("dup.json", plan("P1", [{"designator": "U1"}, {"designator": "U1"}]))
        same_page_twice = w("P1b.json", plan("P1", [{"designator": "R2"}]))
        items_not_list = td / "notlist.json"
        items_not_list.write_text(json.dumps({"projectId": "PID", "pageName": "P1",
                                              "items": {"a": 1}}, ensure_ascii=False),
                                  encoding="utf-8")
        items_not_list = str(items_not_list)
        bad_des = w("baddes.json", plan("P1", [{"designator": 123}]))
        other_sch = w("other.json", plan("P1", [{"designator": "U1"}], schematicName="电源页"))

        def _rd1():
            pages, by, first = _plan_pages_and_des([p1, p2])
            return expect(pages == ["P1", "P2"] and by == {"P1": ["U1", "R1"], "P2": ["SW00", "D00"]},
                          "pages=%s by=%s" % (pages, by))
        case("RD1 两页清单：页序与位号正确", _rd1)

        def _rd2():
            pages, by, _ = _plan_pages_and_des([p1, same_page_twice])
            return expect(pages == ["P1"] and by["P1"] == ["U1", "R1", "R2"],
                          "pages=%s by=%s" % (pages, by))
        case("RD2 同页两份清单：合并到同一页", _rd2)

        case("RD3 缺 items：拦下", lambda: expect(
            raises(lambda: _plan_pages_and_des([no_items])) is not None, ""))
        case("RD4 缺 pageName：拦下", lambda: expect(
            raises(lambda: _plan_pages_and_des([no_page])) is not None
            and "pageName" in raises(lambda: _plan_pages_and_des([no_page])), ""))
        case("RD5 页内位号重复：拦下", lambda: expect(
            raises(lambda: _plan_pages_and_des([dup_in_page])) is not None, ""))

        def _rd5b():
            for label, path in (("items 不是数组", items_not_list), ("designator 不是字符串", bad_des)):
                msg = raises(lambda: _plan_pages_and_des([path]))
                if msg is None:
                    return (False, "%s 未被拦下" % label)
            return (True, "")
        case("RD5b items 非数组 / designator 非字符串：拦下不抛别的异常", _rd5b)

        by = {"P1": ["U1", "R1"], "P2": ["SW00", "D00"]}
        case("RD6 跨页无重复：无问题", lambda: expect(
            check_cross_page_dup(["P1", "P2"], by) == [],
            "得到 %s" % (check_cross_page_dup(["P1", "P2"], by),)))

        def _rd7():
            pr = check_cross_page_dup(["P1", "P2"], {"P1": ["U1"], "P2": ["U1"]})
            return expect(len(pr) == 1 and "U1" in pr[0] and "P1" in pr[0] and "P2" in pr[0],
                          "得到 %s" % (pr,))
        case("RD7 跨页位号重复：拦下并点名两页", _rd7)

        def _rd8():
            pr = check_cross_page_dup(["P1", "P2", "P3"], {"P1": ["U1"], "P2": ["U1"], "P3": ["U1"]})
            return expect(len(pr) == 2, "得到 %s" % (pr,))
        case("RD8 三页同名：两两各报一条", _rd8)

        case("RD9 --page 都在清单里：无问题", lambda: expect(
            check_pages_in_plan(["P1", "P2"], by) == [],
            "得到 %s" % (check_pages_in_plan(["P1", "P2"], by),)))
        case("RD10 --page 给了清单里没有的页：拦下", lambda: expect(
            any("P9" in x for x in check_pages_in_plan(["P1", "P9"], by)),
            "得到 %s" % (check_pages_in_plan(["P1", "P9"], by),)))

        # ---- M-08：反向检查 ----
        def _rd11():
            pr = check_pages_in_plan(["P1"], by)
            # 子串断言陷阱（2026-12-10 第二次踩）：报文是「该页会完全不被读回」，
            # 查 "不会" 不命中 —— 断言必须用报文里真实存在的片段「不被读回」。
            return expect(len(pr) == 1 and "P2" in pr[0] and "不被读回" in pr[0],
                          "得到 %s" % (pr,))
        case("RD11 --page 是清单页子集：拦下并点名漏读的页（M-08）", _rd11)

        case("RD12 --page 与清单页完全一致：无问题", lambda: expect(
            check_pages_in_plan(["P2", "P1"], by) == [],
            "得到 %s" % (check_pages_in_plan(["P2", "P1"], by),)))

        # ---- main() 层端到端 ----
        import e2e_stub
        mod = sys.modules[__name__]

        def _rd13():
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--session", "S", "--designators", "U1,U2", "--page", "P1", "P2",
                      "--project", "PID", "--out", str(td / "o13.json")],
                invoke_ret={"U1": ok_val(), "U2": ok_val()})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 2 and "多页" in err and not calls,
                          "rc=%s calls=%s err=%s" % (rc, calls, err[-300:]))
        case("RD13 main() --designators 配多 --page：rc=2 且一次 EDA 都不调（M-09）", _rd13)

        def _rd14():
            outp = str(td / "o14.json")
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--session", "S", "--designators", "U1,U2,R1",
                      "--project", "PID", "--out", outp],
                invoke_ret={"U1": ok_val()})          # 只回 1 颗，请求 3 颗
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            doc = json.loads(Path(outp).read_text(encoding="utf-8")) if Path(outp).exists() else {}
            return expect(rc == 1 and sorted(doc) == ["R1", "U1", "U2"]
                          and "__err" in doc.get("U2", {}) and "__err" in doc.get("R1", {})
                          and "2" in err,
                          "rc=%s doc=%s err=%s" % (rc, sorted(doc), err[-300:]))
        case("RD14 main() EDA 返回 key 少于请求：rc=1 并点名缺失位号（M-10）", _rd14)

        def _rd15():
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--session", "S", "--designators", "U1", "--project", "PID",
                      "--schematic", "电源页", "--out", str(td / "o15.json")],
                invoke_ret={"U1": ok_val()})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            got = [c for c in calls if "args" in c]
            return expect(rc == 0 and got and got[0]["args"]["schematicName"] == "电源页",
                          "rc=%s args=%s" % (rc, got[0]["args"] if got else None))
        case("RD15 main() --schematic 生效（L-05）", _rd15)

        def _rd15b():
            # 不给 --schematic 时取清单顶层的 schematicName（不是恒为 Schematic1）
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--session", "S", "--designators-from", other_sch,
                      "--out", str(td / "o15b.json")],
                invoke_ret={"U1": ok_val()})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            got = [c for c in calls if "args" in c]
            return expect(rc == 0 and got and got[0]["args"]["schematicName"] == "电源页",
                          "rc=%s args=%s" % (rc, got[0]["args"] if got else None))
        case("RD15b main() 不给 --schematic：取清单顶层 schematicName", _rd15b)

        def _rd16():
            # 正常两页：两页各调一次，位号合并，rc=0
            outp = str(td / "o16.json")
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--session", "S", "--designators-from", p1, p2, "--out", outp],
                invoke_rets=[{"U1": ok_val(2), "R1": ok_val(1)},
                             {"SW00": ok_val(1), "D00": ok_val(1)}])
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            doc = json.loads(Path(outp).read_text(encoding="utf-8")) if Path(outp).exists() else {}
            pages_called = [c["args"]["pageName"] for c in calls if "args" in c]
            return expect(rc == 0 and pages_called == ["P1", "P2"]
                          and sorted(doc) == ["D00", "R1", "SW00", "U1"],
                          "rc=%s pages=%s doc=%s err=%s" % (rc, pages_called, sorted(doc), err[-300:]))
        case("RD16 main() 两页正常：各调一次并合并，rc=0", _rd16)

        def _rd17():
            for label, argv in (("清单不存在", ["--session", "S", "--designators-from",
                                              str(td / "没有.json"), "--out", str(td / "o17.json")]),
                                ("清单是坏 JSON", ["--session", "S", "--designators-from",
                                                 w("bad.json", {"a": 1}), "--out", str(td / "o17b.json")])):
                if label == "清单是坏 JSON":
                    Path(td / "bad.json").write_text("{ 不是 JSON", encoding="utf-8")
                rc, out, err, calls, exc = e2e_stub.run_main(mod, argv)
                if exc is not None:
                    return (False, "%s 却抛异常 %s: %s" % (label, type(exc).__name__, exc))
                if rc != 2 or "输入错误" not in err:
                    return (False, "%s：rc=%s err=%s" % (label, rc, err[-200:]))
            return (True, "")
        case("RD17 main() 清单不存在/坏 JSON：rc=2 不冒泡（M-17）", _rd17)

        def _rd18():
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--session", "S", "--designators", "U1", "--project", "PID",
                      "--out", str(td / "o18.json")],
                invoke_exc=CliError("会话断了"))
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 2 and "调用失败" in err, "rc=%s err=%s" % (rc, err[-200:]))
        case("RD18 main() invoke 抛 CliError：rc=2 而非冒泡（M-16）", _rd18)

        def _rd19():
            # EDA 返回非 dict / value 非 dict：都 rc 2，不抛 TypeError
            for label, ret in (("返回是数组", [{"U1": ok_val()}]),
                               ("value 是字符串", {"U1": "oops"}),
                               ("value 是 None", {"U1": None})):
                rc, out, err, calls, exc = e2e_stub.run_main(
                    mod, ["--session", "S", "--designators", "U1", "--project", "PID",
                          "--out", str(td / "o19.json")], invoke_ret=ret)
                if exc is not None:
                    return (False, "%s 却抛异常 %s: %s" % (label, type(exc).__name__, exc))
                if rc != 2 or "输入错误" not in err:
                    return (False, "%s：rc=%s err=%s" % (label, rc, err[-200:]))
            return (True, "")
        case("RD19 main() EDA 返回非对象 / value 非对象：rc=2 不抛 TypeError", _rd19)

        def _rd20():
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--session", "S", "--designators", "U1", "--project", "PID",
                      "--out", str(td / "没有这个目录" / "o20.json")],
                invoke_ret={"U1": ok_val()})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 2 and "写不出" in err, "rc=%s err=%s" % (rc, err[-200:]))
        case("RD20 main() --out 写不出：rc=2 而非 exit 0", _rd20)

        def _rd21():
            # 单页旧用法回归：不给 --page，缺省 P1，行为不变
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--session", "S", "--designators", "U1,R1", "--project", "PID",
                      "--out", str(td / "o21.json")],
                invoke_ret={"U1": ok_val(), "R1": ok_val()})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            got = [c for c in calls if "args" in c]
            return expect(rc == 0 and got and got[0]["args"]["pageName"] == "P1"
                          and got[0]["args"]["designators"] == ["U1", "R1"],
                          "rc=%s args=%s" % (rc, got[0]["args"] if got else None))
        case("RD21 main() 单页旧用法回归：缺省 P1", _rd21)

        def _rd22():
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--session", "S", "--designators", " , , ", "--project", "PID",
                      "--out", str(td / "o22.json")],
                invoke_ret={})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 2 and "没有给出任何位号" in err and not calls,
                          "rc=%s calls=%s err=%s" % (rc, calls, err[-200:]))
        case("RD22 main() --designators 全是空：rc=2 且不调 EDA", _rd22)

        def _rd23():
            # M-08 的 main() 层（补自 MRD2 漏网）：纯函数 RD11 只测 check_pages_in_plan 本身，
            # main() 里那段调用被删掉 RD11 照样全绿 —— 必须有一条 main() 层用例钉住。
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--session", "S", "--designators-from", p1, p2, "--page", "P1",
                      "--out", str(td / "o23.json")],
                invoke_ret={"U1": ok_val()})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 2 and "不被读回" in err and not [c for c in calls if "args" in c],
                          "rc=%s calls=%s err=%s" % (rc, calls, err[-300:]))
        case("RD23 main() --page 是清单页子集：rc=2 且不调 EDA（M-08 的 main() 层）", _rd23)

        def _rd24():
            # 跨页位号重复的 main() 层（补自 MRD13 漏网）：RD7/RD8 只测纯函数，
            # main() 里 check_cross_page_dup 的调用被删掉它们照样全绿。
            d1 = w("dupA.json", plan("P1", [{"designator": "U1"}, {"designator": "R1"}]))
            d2 = w("dupB.json", plan("P2", [{"designator": "U1"}]))     # U1 跨页重复
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--session", "S", "--designators-from", d1, d2,
                      "--out", str(td / "o24.json")],
                invoke_ret={"U1": ok_val(), "R1": ok_val()})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 2 and "U1" in err and "P1" in err and "P2" in err
                          and not [c for c in calls if "args" in c],
                          "rc=%s calls=%s err=%s" % (rc, calls, err[-300:]))
        case("RD24 main() 跨页位号重复：rc=2 且不调 EDA", _rd24)

        n_ok = 0
        for name, fn in cases:
            try:
                ok, msg = fn()
            except Exception as exc:                  # noqa: BLE001
                ok, msg = False, "异常 %s: %s" % (type(exc).__name__, exc)
            n_ok += bool(ok)
            print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name, ("  <- " + msg) if not ok else ""))
    finally:
        shutil.rmtree(td, ignore_errors=True)
    print("read_sch selftest %d/%d" % (n_ok, len(cases)))
    return 0 if n_ok == len(cases) else 1


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    sys.exit(main())
