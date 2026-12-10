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
        rule, sep, objs = spec.partition(":")
        if not sep or not rule.strip() or not objs.strip():
            # 旧写法静默失效：--allow U1.9,U1.10（漏写规则名）时 objs 为空串，
            # allowed 保持空集，用户以为放行了实际一条都没豁免。必须当输入错误拦下。
            print("输入错误：--allow %r 格式应为 规则名:对象,对象（漏了冒号或规则名/对象为空）" % spec,
                  file=sys.stderr)
            return 2
        for o in objs.split(","):
            if o.strip(): allowed.add((rule.strip(), o.strip()))
    if ns.allow_float_from:
        try:
            raw_allow = json.loads(Path(ns.allow_float_from).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print("输入错误：--allow-float-from %s" % exc, file=sys.stderr)
            return 2
        # 顶层可能是 list，也可能是 {"items": [...]}（与其它清单同形态）。
        # 旧写法假定 list，dict 形态直接 TypeError: string indices must be integers。
        if isinstance(raw_allow, dict):
            raw_allow = raw_allow.get("items", raw_allow.get("rows"))
        if not isinstance(raw_allow, list):
            print("输入错误：--allow-float-from 顶层应是数组或 {\"items\": [...]}（实际 %s）"
                  % type(raw_allow).__name__, file=sys.stderr)
            return 2
        for row in raw_allow:
            if not isinstance(row, dict) or "ref" not in row or "pins" not in row:
                print("输入错误：--allow-float-from 的条目缺 ref 或 pins：%r" % (row,), file=sys.stderr)
                return 2
            for pn in str(row["pins"]).split(","):
                if pn.strip(): allowed.add(("CHECKFLOATPIN", f"{row['ref']}.{pn.strip()}"))

    cli = find_cli(ns.cli)
    # 多份网表页名重复会让报告互相覆盖（后一份静默顶掉前一份，命令照样 exit 0）
    try:
        docs = [(p, load_netlist_doc(p)) for p in ns.netlist]
    except (ValueError, json.JSONDecodeError, OSError) as exc:
        print("输入错误：%s" % exc, file=sys.stderr)
        return 2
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
        try:
            r = invoke(cli, ns.session, JS, args=args, timeout_ms=180000)
        except CliError as exc:
            # 调用失败必须 rc 2：与「设计不通过」rc 1 区分开，调用方才知道该重试会话
            print(f"页 {page} DRC 调用失败：{exc}", file=sys.stderr)
            return 2
        if not isinstance(r, dict):
            print(f"页 {page} DRC 返回不是对象：{r!r}", file=sys.stderr)
            return 2
        if r.get("drcErr") or not isinstance(r.get("violations"), list):
            print(f"页 {page} DRC 调用失败：", r.get("drcErr") or r.get("violations"), file=sys.stderr)
            return 2
        if r.get("passedErr"):
            # 布尔门禁是独立于违规数组的第二证据源。调用抛异常时它给不出结论，
            # 这时不能当「门禁通过」，必须 rc 2（少一道把关不能装作有）。
            print(f"页 {page} 布尔门禁调用失败：{r['passedErr']}", file=sys.stderr)
            return 2

        report = judge_drc_page(r["violations"], r.get("passed"), allowed, page)
        pages[page] = report
        print(f"=== 页 {page} ===")
        print(f"违规 {report['total']} 条：{report['by_type']}；规则分布 {report['by_rule']}")
        print(f"  error/fatalError {report['hard_errors']} 条，未豁免 warn {report['unallowed_warnings']} 条，"
              f"已豁免 {report['allowed_warnings']} 条"
              + (f"（其中部分豁免 {report['partially_allowed']} 条：整条算未豁免）"
                 if report["partially_allowed"] else "")
              + (f"  ⚠ 级别不明 {report['unknown_type']} 条（按硬错处理）" if report["unknown_type"] else ""))
        for x in report["violations"]:
            if x["type"] in ("error", "fatalError"):
                flag = "  ❌"
            elif x["type"] == "warn":
                flag = "  [已豁免]" if x["fully_allowed"] else "  ⚠"
            else:
                flag = "  ❓"
            un = [t for t in x["targets"] if t not in x["allowed"]] if not x["fully_allowed"] else []
            tail = f"  未豁免：{', '.join(un[:10])}{' …' if len(un) > 10 else ''}" if un else ""
            print(f"{flag} {str(x['type']):10s} {str(x['rule']):18s} {len(x['targets'])} 个目标{tail}")
        print("  DRC 结果：", "通过 ✅" if report["pass"] else "未通过 ❌",
              "（布尔门禁 %s）" % report["gate_boolean"])
        if not report["pass"]:
            all_pass = False

    if ns.out:
        try:
            Path(ns.out).write_text(json.dumps({"pass": all_pass, "pages": pages}, ensure_ascii=False, indent=1),
                                    encoding="utf-8")
        except OSError as exc:
            print("报告写不出（--out %s）：%s" % (ns.out, exc), file=sys.stderr)
            return 2
    print("总结果：", "通过 ✅" if all_pass else "未通过 ❌")
    return 0 if all_pass else 1


# ---------------------------------------------------------------------------
# 纯逻辑（可离线 selftest）：输入结构校验 + 单页 DRC 报告判定
# ---------------------------------------------------------------------------
def load_netlist_doc(path: str) -> dict:
    """读一份网表并校验结构。非法抛 ValueError（调用方 rc 2，区别于「设计不通过」rc 1）。"""
    nl = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(nl, dict) or not isinstance(nl.get("nets"), list):
        top = list(nl)[:6] if isinstance(nl, dict) else type(nl).__name__
        raise ValueError("%s 应是含 nets 的网表对象（实际顶层键 %s）" % (path, top))
    return nl


HARD_TYPES = ("error", "fatalError")
WARN_TYPE = "warn"


def judge_drc_page(violations, gate, allowed, page) -> dict:
    """由「本页违规数组 + 布尔门禁 + 豁免集合」判定本页，返回报告 dict。

    豁免语义（2026-12-05 纠正，多页未改）：
      DRC 把同类违规打包成一条（22 个悬空引脚只在一条 CHECKFLOATPIN 里）。
      「命中一个豁免对象就整条放行」会把 22 个脚全部放过——其中真有漏接也看不见。
      所以：一条违规【所有】目标都在豁免内才放行，命中一部分仍算未豁免。

    两条必须「白名单外从严」的规则（2026-12-10 独立审查 S-06 / S-07）：
      ① type 不在 {error, fatalError, warn} 内的违规，旧写法既不进 hard 也不进
         warn_unallowed -> 计入 total 却完全不影响 pass，DRC 判「通过 ✅」。
         大小写差异（Warning/WARN）、新增级别、null 都可能撞上。未知级别一律按硬错。
      ② 官方布尔门禁 gate 是独立于违规数组的第二证据源。旧写法只把它写进报告，
         pass 完全由 violations 重算 -> 数组为空而门禁为 false 时脚本判通过。

    为什么 gate 不能无条件否决（首版写错的地方）：
      门禁是 sch_Drc.check(strict=true)，warn 也计为不通过，而它【不知道】Python 侧的豁免。
      一条 warn 被我们显式豁免时门禁照样是 false。若「gate is False 即不通过」，
      整个豁免机制作废（D2 因此回归失败）。
      所以 gate 只在【违规数组给不出任何解释】时作独立否决 —— 即数组为空（或全是非对象）。
      数组非空时，任何真实违规都已在数组里被判定，pass 由数组决定。
    """
    rows = []
    for i, v in enumerate(violations):
        if not isinstance(v, dict):
            rows.append({"type": None, "rule": "(非对象 #%d)" % i, "targets": [],
                         "allowed": [], "fully_allowed": False})
            continue
        tg = _targets(v)
        rule = v.get("rule")
        if rule is None:
            # 缺 rule 不能 KeyError（未捕获异常 rc=1，与「设计不通过」同码）
            rule = "(缺 rule #%d)" % i
        hits = [t for t in tg if (rule, t) in allowed]
        fully = bool(tg) and len(hits) == len(tg)
        rows.append({"type": v.get("type"), "rule": rule, "targets": tg,
                     "allowed": hits, "fully_allowed": fully})
    hard = [x for x in rows if x["type"] in HARD_TYPES]
    warn_unallowed = [x for x in rows if x["type"] == WARN_TYPE and not x["fully_allowed"]]
    unknown = [x for x in rows if x["type"] not in HARD_TYPES and x["type"] != WARN_TYPE]
    partially = [x for x in rows if x["allowed"] and not x["fully_allowed"]]
    by_type = Counter(str(x["type"]) for x in rows)
    by_rule = Counter(str(x["rule"]) for x in rows)
    # 门禁独立否决只在数组给不出解释时生效（见 docstring）
    gate_veto = (gate is False) and not rows
    passed = (len(hard) == 0 and len(warn_unallowed) == 0 and len(unknown) == 0
              and not gate_veto)
    return {"pageName": page, "gate_boolean": gate, "gate_veto": gate_veto, "total": len(rows),
            "by_type": dict(by_type), "by_rule": dict(by_rule),
            "hard_errors": len(hard), "unallowed_warnings": len(warn_unallowed),
            "unknown_type": len(unknown),
            "allowed_warnings": sum(1 for x in rows if x["type"] == WARN_TYPE and x["fully_allowed"]),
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

        # ---- S-06：type 白名单外必须从严（2026-12-10 独立审查）----
        def _d14():
            # 审查逐个投喂的五个白名单外 type：旧写法全部 pass=True（计入 total 却不影响 pass）
            bad = []
            for t in ("warning", "Warning", "info", None, "WARN"):
                rep = judge_drc_page([vio(t, "CHECKFLOATPIN", ["U1.9"])], True, set(), "P1")
                if rep["pass"] or rep["unknown_type"] != 1:
                    bad.append("%r -> pass=%s unknown=%s" % (t, rep["pass"], rep["unknown_type"]))
            return expect(not bad, "白名单外仍放行：%s" % (bad,))
        case("D14 type 白名单外（warning/Warning/info/None/WARN）：一律按硬错（S-06）", _d14)

        def _d15():
            # 白名单外的违规即使目标全在豁免内也不放行——豁免只管 warn
            rep = judge_drc_page([vio("warning", "CHECKFLOATPIN", ["U1.9"])], True,
                                 allow([("CHECKFLOATPIN", "U1.9")]), "P1")
            return expect((not rep["pass"]) and rep["unknown_type"] == 1, "得到 %s" % (rep,))
        case("D15 白名单外 type 即使目标全豁免：仍不通过", _d15)

        # ---- S-07：官方布尔门禁必须参与判定 ----
        def _d16():
            # 违规数组为空但门禁为 false —— 旧写法 pass=True，官方门禁判不通过而脚本判通过
            rep = judge_drc_page([], False, set(), "P1")
            return expect((not rep["pass"]) and rep["gate_boolean"] is False and rep["gate_veto"],
                          "得到 pass=%s gate=%s veto=%s" % (rep["pass"], rep["gate_boolean"], rep["gate_veto"]))
        case("D16 违规数组空但布尔门禁 false：不通过（S-07）", _d16)

        def _d17():
            # gate 为 None（未取到）时不猜，由 violations 决定
            rep = judge_drc_page([], None, set(), "P1")
            return expect(rep["pass"] and not rep["gate_veto"],
                          "gate=None 且无违规却判不通过：%s" % (rep["pass"],))
        case("D17 布尔门禁未取到（None）：不猜，由违规数组决定", _d17)

        def _d18():
            # gate=True 且无违规：通过（正向，确认门禁没把正常情况误伤）
            return expect(judge_drc_page([], True, set(), "P1")["pass"], "")
        case("D18 布尔门禁 true 且无违规：通过", _d18)

        def _d29():
            # 门禁否决的边界：数组非空时 gate false 不得否决 —— 否则豁免机制作废
            # （strict=true 的门禁不知道 Python 侧豁免，一条已豁免的 warn 也会让门禁 false）
            vs = [vio("warn", "CHECKFLOATPIN", ["U1.9"])]
            rep = judge_drc_page(vs, False, allow([("CHECKFLOATPIN", "U1.9")]), "P1")
            return expect(rep["pass"] and not rep["gate_veto"],
                          "已豁免的 warn 被门禁否决了：pass=%s veto=%s" % (rep["pass"], rep["gate_veto"]))
        case("D29 数组非空且已豁免：gate false 不否决（否则豁免机制失效）", _d29)

        def _d30():
            # 数组非空且有未豁免违规：gate false 也不额外否决（数组已经判不通过）
            vs = [vio("warn", "CHECKFLOATPIN", ["U1.9"])]
            rep = judge_drc_page(vs, False, set(), "P1")
            return expect((not rep["pass"]) and not rep["gate_veto"],
                          "pass=%s veto=%s" % (rep["pass"], rep["gate_veto"]))
        case("D30 数组非空且未豁免：不通过由数组给出，门禁不重复否决", _d30)

        # ---- M-19：违规对象缺 rule 不能 KeyError ----
        def _d19():
            rep = judge_drc_page([{"type": "warn", "primitives": [{"designator": "U1", "name": "9"}]}],
                                 True, set(), "P1")
            return expect((not rep["pass"]) and "缺 rule" in str(rep["by_rule"]),
                          "得到 %s" % (rep["by_rule"],))
        case("D19 违规缺 rule：不抛 KeyError，记为结构问题（M-19）", _d19)

        def _d20():
            rep = judge_drc_page(["不是对象"], True, set(), "P1")
            return expect((not rep["pass"]) and rep["unknown_type"] == 1, "得到 %s" % (rep,))
        case("D20 违规数组里混入非对象：不抛异常，按级别不明处理", _d20)

        # ---- main() 层端到端（selftest 只测纯函数时 main() 零覆盖）----
        import json as _json
        import shutil as _shutil
        import tempfile as _tempfile
        import e2e_stub
        mod = sys.modules[__name__]
        td = Path(_tempfile.mkdtemp(prefix="sch_drc_selftest_"))

        def dump(name, obj):
            p = td / name
            p.write_text(_json.dumps(obj, ensure_ascii=False), encoding="utf-8")
            return str(p)

        nl_ok = {"projectId": "PID", "schematicName": "Schematic1", "pageName": "P1", "nets": []}

        def _d21():
            p = dump("nl.json", nl_ok)
            outp = str(td / "rep.json")
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--netlist", p, "--session", "S", "--out", outp],
                invoke_ret={"violations": [], "passed": True})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            if not Path(outp).exists():
                return (False, "rc=%s 但 --out 报告没写出" % rc)
            doc = _json.loads(Path(outp).read_text(encoding="utf-8"))
            return expect(rc == 0 and doc["pass"] is True, "rc=%s doc=%s" % (rc, doc.get("pass")))
        case("D21 main() 端到端：无违规 -> rc=0 且 --out 写出", _d21)

        def _d22():
            # S-06 在 main() 层：白名单外 type 必须让 main() 返回 1
            p = dump("nl2.json", nl_ok)
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--netlist", p, "--session", "S"],
                invoke_ret={"violations": [vio("warning", "CHECKFLOATPIN", ["U1.9"])], "passed": True})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 1 and "级别不明" in out, "rc=%s out=%s" % (rc, out[-300:]))
        case("D22 main() 白名单外 type：rc=1 并打印「级别不明」（S-06）", _d22)

        def _d23():
            # S-07 在 main() 层：门禁 false 必须让 main() 返回 1
            p = dump("nl3.json", nl_ok)
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--netlist", p, "--session", "S"],
                invoke_ret={"violations": [], "passed": False})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 1 and "布尔门禁 False" in out, "rc=%s out=%s" % (rc, out[-300:]))
        case("D23 main() 违规空但门禁 false：rc=1（S-07）", _d23)

        def _d24():
            # 布尔门禁调用抛异常（passedErr）：少一道把关不能装作有 -> rc=2
            p = dump("nl4.json", nl_ok)
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--netlist", p, "--session", "S"],
                invoke_ret={"violations": [], "passedErr": "boom"})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 2 and "布尔门禁调用失败" in err, "rc=%s err=%s" % (rc, err[-300:]))
        case("D24 main() passedErr：rc=2（门禁拿不到结论不算通过）", _d24)

        def _d25():
            # M-20：--allow 漏冒号必须 rc=2，不能静默失效
            p = dump("nl5.json", nl_ok)
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--netlist", p, "--session", "S", "--allow", "U1.9"],
                invoke_ret={"violations": [], "passed": True})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 2 and "漏了冒号" in err and len(calls) == 0,
                          "rc=%s calls=%d err=%s" % (rc, len(calls), err[-300:]))
        case("D25 main() --allow 漏冒号：rc=2 而非静默失效（M-20）", _d25)

        def _d26():
            # M-20：--allow-float-from 顶层是 dict（{"items": [...]}）要能吃，不能 TypeError。
            # 豁免成功 -> rc=0（不是 1）：门禁 false 也不得否决，因为数组非空且已全豁免（D29 同理）
            p = dump("nl6.json", nl_ok)
            fa = dump("fa.json", {"items": [{"ref": "U1", "pins": "9,10"}]})
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--netlist", p, "--session", "S", "--allow-float-from", fa],
                invoke_ret={"violations": [vio("warn", "CHECKFLOATPIN", ["U1.9", "U1.10"])],
                            "passed": False})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 0 and "已豁免 1 条" in out and "通过" in out,
                          "rc=%s out=%s err=%s" % (rc, out[-400:], err[-300:]))
        case("D26 main() --allow-float-from 是 {\"items\":[...]}：能吃并正确豁免（M-20）", _d26)

        def _d27():
            # M-16：invoke 抛 CliError -> rc=2
            p = dump("nl7.json", nl_ok)
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--netlist", p, "--session", "S"], invoke_exc=CliError("会话超时"))
            if exc is not None:
                return (False, "CliError 冒泡了（应转 rc 2）：%s" % (exc,))
            return expect(rc == 2 and "调用失败" in err, "rc=%s err=%s" % (rc, err[-300:]))
        case("D27 main() invoke 抛 CliError：rc=2 而非冒泡（M-16）", _d27)

        def _d28():
            # M-17：网表文件不存在 / 顶层是数组 -> rc=2
            arr = dump("arr.json", [{"net": "A", "pins": ["U1.1"]}])
            for label, arg in (("文件不存在", str(td / "没有.json")), ("顶层是数组", arr)):
                rc, out, err, calls, exc = e2e_stub.run_main(mod, ["--netlist", arg, "--session", "S"])
                if exc is not None:
                    return (False, "%s 却抛异常 %s: %s" % (label, type(exc).__name__, exc))
                if rc != 2 or "输入错误" not in err:
                    return (False, "%s：rc=%s err=%s" % (label, rc, err[-200:]))
            return (True, "")
        case("D28 main() 网表不存在/顶层是数组：rc=2 不冒泡（M-17）", _d28)

        n_ok = 0
        for name, fn in cases:
            try:
                ok, msg = fn()
            except Exception as exc:                  # noqa: BLE001
                ok, msg = False, "异常 %s: %s" % (type(exc).__name__, exc)
            n_ok += bool(ok)
            print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name, ("  <- " + msg) if not ok else ""))
        _shutil.rmtree(td, ignore_errors=True)
    finally:
        pass
    print("sch_drc selftest %d/%d" % (n_ok, len(cases)))
    return 0 if n_ok == len(cases) else 1


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    sys.exit(main())
