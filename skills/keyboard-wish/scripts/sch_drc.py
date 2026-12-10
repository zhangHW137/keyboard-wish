#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""原理图 DRC：用官方 SCH_Drc.check 跑出违规清单，并按级别汇总。

实测要点（2026-12-05，4.1.126）：
  1) 参数是【位置参数】check(strict, userInterface, includeVerboseError)，
     不是对象。传对象 {strict, ui, verbose} 时字段名对不上，得到无意义结果。
  2) 调用前必须等画布落稳：sch_Document.waitForAllDocsConsistent()。
     DRC 依赖画布重建结果，紧随 Source API 写入就调会读到旧快照。
  3) includeVerboseError=true 返回违规数组 ISCH_DrcError[]；false 返回布尔门禁
     （strict=true 时 warn 也计为不通过）。
  4) 「只有 warn 却返回 false」是预期行为，不是缺陷。

DRC 是网表完备性的唯一自动把关：几何校验只证明「网表里有的引脚接对了」，
查不出「器件漏进网表」（C5/R2/R3 整颗悬空、BCR401U 的 VS 脚漏接都是 DRC CHECKFLOATPIN 抓出来的）。

用法：
  python sch_drc.py --netlist 网表.json --session <id> [--out 报告.json] [--allow-float-from 悬空豁免.json]
退出码：0 无 error/fatalError 且无未豁免 warn；1 有；2 调用失败。

豁免语义（2026-12-05 纠正）：
  DRC 把同类违规打包成一条：22 个悬空引脚只在一条 CHECKFLOATPIN 里。
  旧逻辑「命中一个豁免对象就整条放行」会把 22 个脚全部放过——其中真有漏接也看不见
  （COL5 接错脚那次就是这样被 --allow U1.9,U1.10 整条掩盖的）。
  现在：一条违规【所有】目标都在豁免清单内才放行，否则整条算未豁免。
  豁免清单用 check_netlist.py 同一份 悬空豁免.json，保证「网表阶段放行的」和「DRC 阶段放行的」是同一组脚。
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
from sch_pages import dup_pages  # noqa: E402

JS = r"""
const a = __CLI__.args;
const out = {};
try { out.consistent = await eda.sch_Document.waitForAllDocsConsistent(); }
catch (e) { out.consistentErr = String(e && e.message || e).slice(0,200); }
try {
  const v = await eda.sch_Drc.check(true, false, true);
  out.violations = Array.isArray(v) ? v : {__notArray: JSON.stringify(v).slice(0,300)};
} catch (e) { out.drcErr = String(e && e.message || e).slice(0,300); }
try { out.passed = await eda.sch_Drc.check(true, false, false); } catch (e) { out.passedErr = String(e.message).slice(0,200); }
return out;
"""


def _targets(v):
    out = []
    for p in v.get("primitives", []):
        des = p.get("designator") or p.get("name") or ""
        pin = p.get("name") if p.get("designator") else None
        out.append(f"{des}.{pin}" if pin else des)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--netlist", required=True, nargs="+",
                    help="网表 JSON，提供 projectId/schematicName/pageName。多页给多份，逐页跑 DRC 后汇总")
    ap.add_argument("--session", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--allow", action="append", default=[],
                    help="（兼容）允许的悬空引脚，形如 CHECKFLOATPIN:U1.9,U1.10。整条违规全部目标都在豁免内才放行")
    ap.add_argument("--allow-float-from", default=None,
                    help="悬空豁免清单 JSON（与 check_netlist.py 同一份），CHECKFLOATPIN 的豁免对象从这里来")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)

    allowed = set()
    for spec in ns.allow:
        rule, _, objs = spec.partition(":")
        for o in objs.split(","):
            if o.strip(): allowed.add((rule.strip(), o.strip()))
    if ns.allow_float_from:
        for row in json.loads(Path(ns.allow_float_from).read_text(encoding="utf-8")):
            for pn in str(row["pins"]).split(","):
                if pn.strip(): allowed.add(("CHECKFLOATPIN", f"{row['ref']}.{pn.strip()}"))

    cli = find_cli(ns.cli)
    # 多份网表页名重复会让报告互相覆盖（后一份静默顶掉前一份，命令照样 exit 0）
    docs = [(p, json.loads(Path(p).read_text(encoding="utf-8"))) for p in ns.netlist]
    probs = dup_pages([nl.get("pageName") or "(未给)" for _, nl in docs])
    for x in probs:
        print("输入错误：" + x, file=sys.stderr)
    if probs:
        return 2
    pages, all_pass = {}, True
    for path, nl in docs:
        page = nl.get("pageName") or "(未给)"
        # sch_Drc.check 作用于【当前激活的原理图】-> 每页必须先激活
        try:
            ensure_sch_active(cli, ns.session, page_name=page)
        except CliError as exc:
            print(f"页 {page} 未激活：{exc}", file=sys.stderr)
            return 2
        args = {k: nl[k] for k in ("projectId", "schematicName", "pageName") if k in nl}
        r = invoke(cli, ns.session, JS, args=args, timeout_ms=180000)
        if r.get("drcErr") or not isinstance(r.get("violations"), list):
            print(f"页 {page} DRC 调用失败：", r.get("drcErr") or r.get("violations"), file=sys.stderr)
            return 2

        report = judge_drc_page(r["violations"], r.get("passed"), allowed, page)
        pages[page] = report
        print(f"=== 页 {page} ===")
        print(f"违规 {report['total']} 条：{report['by_type']}；规则分布 {report['by_rule']}")
        print(f"  error/fatalError {report['hard_errors']} 条，未豁免 warn {report['unallowed_warnings']} 条，已豁免 {report['allowed_warnings']} 条"
              + (f"（其中部分豁免 {report['partially_allowed']} 条：整条算未豁免）"
                 if report["partially_allowed"] else ""))
        for x in report["violations"]:
            flag = "  [已豁免]" if x["fully_allowed"] else ("  ❌" if x["type"] in ("error", "fatalError") else "  ⚠")
            un = [t for t in x["targets"] if t not in x["allowed"]] if not x["fully_allowed"] else []
            tail = f"  未豁免：{', '.join(un[:10])}{' …' if len(un) > 10 else ''}" if un else ""
            print(f"{flag} {x['type']:10s} {x['rule']:18s} {len(x['targets'])} 个目标{tail}")
        print("  DRC 结果：", "通过 ✅" if report["pass"] else "未通过 ❌",
              "（布尔门禁 %s）" % report["gate_boolean"])
        if not report["pass"]:
            all_pass = False

    if ns.out:
        Path(ns.out).write_text(json.dumps({"pass": all_pass, "pages": pages}, ensure_ascii=False, indent=1),
                                encoding="utf-8")
    print("总结果：", "通过 ✅" if all_pass else "未通过 ❌")
    return 0 if all_pass else 1

# ---------------------------------------------------------------------------
# 纯逻辑（可离线 selftest）：单页 DRC 报告判定
# ---------------------------------------------------------------------------
def judge_drc_page(violations, gate, allowed, page) -> dict:
    """由「本页违规数组 + 布尔门禁 + 豁免集合」判定本页，返回报告 dict。

    豁免语义（2026-12-05 纠正，多页未改）：
      DRC 把同类违规打包成一条（22 个悬空引脚只在一条 CHECKFLOATPIN 里）。
      「命中一个豁免对象就整条放行」会把 22 个脚全部放过——其中真有漏接也看不见。
      所以：一条违规【所有】目标都在豁免内才放行，命中一部分仍算未豁免。
    """
    rows = []
    for v in violations:
        tg = _targets(v)
        hits = [t for t in tg if (v["rule"], t) in allowed]
        fully = bool(tg) and len(hits) == len(tg)
        rows.append({"type": v.get("type"), "rule": v.get("rule"), "targets": tg,
                     "allowed": hits, "fully_allowed": fully})
    hard = [x for x in rows if x["type"] in ("error", "fatalError")]
    warn_unallowed = [x for x in rows if x["type"] == "warn" and not x["fully_allowed"]]
    partially = [x for x in rows if x["allowed"] and not x["fully_allowed"]]
    by_type = Counter(x["type"] for x in rows)
    by_rule = Counter(x["rule"] for x in rows)
    passed = len(hard) == 0 and len(warn_unallowed) == 0
    return {"pageName": page, "gate_boolean": gate, "total": len(rows),
            "by_type": dict(by_type), "by_rule": dict(by_rule),
            "hard_errors": len(hard), "unallowed_warnings": len(warn_unallowed),
            "allowed_warnings": sum(1 for x in rows if x["type"] == "warn" and x["fully_allowed"]),
            "partially_allowed": len(partially), "pass": passed, "violations": rows}


# ---------------------------------------------------------------------------
# selftest（登记式，分母 = 登记条数）
# ---------------------------------------------------------------------------
def _selftest() -> int:
    cases = []

    def case(name, fn):
        cases.append((name, fn))

    def expect(cond, msg=""):
        return (True, "") if cond else (False, msg or "条件为假")

    def vio(t, rule, targets):
        """targets = ["U1.9", "R7", ...] -> primitives 形态（designator + 可选 name）。
        无点号的整体目标（整颗器件）不能强拆成 designator.name，否则 split 会 ValueError。"""
        prims = []
        for x in targets:
            if "." in x:
                d, p = x.split(".", 1)
                prims.append({"designator": d, "name": p})
            else:
                prims.append({"designator": x})
        return {"type": t, "rule": rule, "primitives": prims}

    def allow(pairs):
        return set(pairs)

    try:
        case("D1 无违规：通过", lambda: expect(
            judge_drc_page([], True, set(), "P1")["pass"], ""))

        def _d2():
            vs = [vio("warn", "CHECKFLOATPIN", ["U1.9", "U1.10"])]
            rep = judge_drc_page(vs, False, allow([("CHECKFLOATPIN", "U1.9"), ("CHECKFLOATPIN", "U1.10")]), "P1")
            return expect(rep["pass"] and rep["allowed_warnings"] == 1 and rep["unallowed_warnings"] == 0,
                          "得到 %s" % ({k: rep[k] for k in ("pass", "allowed_warnings", "unallowed_warnings")},))
        case("D2 整条目标全在豁免内：放行", _d2)

        # 核心：22 个脚打包成一条，只豁免 2 个 -> 必须仍算未豁免（COL5 接错脚那次就是这样被掩盖的）
        def _d3():
            tg = ["U1.%d" % i for i in range(1, 23)]
            vs = [vio("warn", "CHECKFLOATPIN", tg)]
            rep = judge_drc_page(vs, False, allow([("CHECKFLOATPIN", "U1.9"), ("CHECKFLOATPIN", "U1.10")]), "P1")
            return expect((not rep["pass"]) and rep["unallowed_warnings"] == 1
                          and rep["partially_allowed"] == 1 and rep["allowed_warnings"] == 0,
                          "得到 %s" % ({k: rep[k] for k in ("pass", "unallowed_warnings", "partially_allowed")},))
        case("D3 只豁免 22 个里的 2 个：整条仍算未豁免（不得掩盖漏接）", _d3)

        def _d4():
            vs = [vio("warn", "CHECKFLOATPIN", ["U1.9"])]
            rep = judge_drc_page(vs, False, allow([("CHECKFLOATPIN", "U1.10")]), "P1")
            return expect((not rep["pass"]) and rep["partially_allowed"] == 0,
                          "得到 %s" % (rep["partially_allowed"],))
        case("D4 豁免清单里没有这条违规的对象：未豁免", _d4)

        def _d5():
            vs = [vio("error", "MISSDEVICE", ["R7"])]
            rep = judge_drc_page(vs, False, allow([("MISSDEVICE", "R7")]), "P1")
            return expect((not rep["pass"]) and rep["hard_errors"] == 1,
                          "得到 %s" % (rep["hard_errors"],))
        case("D5 error 即使目标全在豁免内：仍不通过（豁免只管 warn）", _d5)

        def _d6():
            vs = [vio("fatalError", "X", ["U1"])]
            rep = judge_drc_page(vs, False, set(), "P1")
            return expect((not rep["pass"]) and rep["hard_errors"] == 1, "")
        case("D6 fatalError：不通过", _d6)

        def _d7():
            # 目标为空的违规：不能因为「没有未豁免目标」而放行
            vs = [{"type": "warn", "rule": "CHECKFLOATPIN", "primitives": []}]
            rep = judge_drc_page(vs, False, set(), "P1")
            return expect((not rep["pass"]) and rep["unallowed_warnings"] == 1,
                          "得到 %s" % (rep["unallowed_warnings"],))
        case("D7 目标为空的 warn：不得放行", _d7)

        def _d8():
            vs = [vio("warn", "CHECKFLOATPIN", ["U1.9"]), vio("warn", "CHECKFLOATPIN", ["R2.1"])]
            rep = judge_drc_page(vs, False, allow([("CHECKFLOATPIN", "U1.9")]), "P1")
            return expect((not rep["pass"]) and rep["allowed_warnings"] == 1 and rep["unallowed_warnings"] == 1,
                          "得到 %s" % (rep,))
        case("D8 两条违规一条全豁免一条未豁免：整体不通过", _d8)

        def _d9():
            rep = judge_drc_page([vio("warn", "A", ["U1.1"]), vio("warn", "B", ["U1.2"])], False, set(), "P2")
            return expect(rep["pageName"] == "P2" and rep["by_type"] == {"warn": 2}
                          and rep["by_rule"] == {"A": 1, "B": 1}, "得到 %s" % (rep,))
        case("D9 报告带页名与分类计数", _d9)

        def _d10():
            return expect(_targets(vio("warn", "R", ["U1.9"])) == ["U1.9"], "")
        case("D10 _targets：designator.name", _d10)

        def _d11():
            v = {"type": "warn", "rule": "R", "primitives": [{"name": "整块"}]}
            return expect(_targets(v) == ["整块"], "得到 %s" % (_targets(v),))
        case("D11 _targets：无 designator 时退回 name（不拼成 None.x）", _d11)

        case("D12 dup_pages 两页不同名：无问题", lambda: expect(
            dup_pages(["P1", "P2"]) == [], ""))
        case("D13 dup_pages 页名重复：拦下", lambda: expect(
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
    print("sch_drc selftest %d/%d" % (n_ok, len(cases)))
    return 0 if n_ok == len(cases) else 1


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    sys.exit(main())
