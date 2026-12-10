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
    pages, all_pass = {}, True
    for path in ns.netlist:
        nl = json.loads(Path(path).read_text(encoding="utf-8"))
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

        rows, blocked = [], []
        for v in r["violations"]:
            tg = _targets(v)
            allowed_hits = [t for t in tg if (v["rule"], t) in allowed]
            # 整条放行：目标非空且全部命中豁免。命中一部分 = 仍有未预期的违规，不得放行。
            fully = bool(tg) and len(allowed_hits) == len(tg)
            row = {"type": v.get("type"), "rule": v.get("rule"), "targets": tg,
                   "allowed": allowed_hits, "fully_allowed": fully}
            rows.append(row)
            if v.get("type") in ("error", "fatalError") or not fully:
                blocked.append(row)
        hard = [x for x in rows if x["type"] in ("error", "fatalError")]
        warn_unallowed = [x for x in rows if x["type"] == "warn" and not x["fully_allowed"]]
        partially = [x for x in rows if x["allowed"] and not x["fully_allowed"]]
        by_type = Counter(x["type"] for x in rows)
        by_rule = Counter(x["rule"] for x in rows)
        passed = len(hard) == 0 and len(warn_unallowed) == 0
        report = {"pageName": page, "gate_boolean": r.get("passed"), "total": len(rows),
                  "by_type": dict(by_type), "by_rule": dict(by_rule),
                  "hard_errors": len(hard), "unallowed_warnings": len(warn_unallowed),
                  "allowed_warnings": sum(1 for x in rows if x["type"] == "warn" and x["fully_allowed"]),
                  "partially_allowed": len(partially), "pass": passed, "violations": rows}
        pages[page] = report
        print(f"=== 页 {page} ===")
        print(f"违规 {len(rows)} 条：{dict(by_type)}；规则分布 {dict(by_rule)}")
        print(f"  error/fatalError {len(hard)} 条，未豁免 warn {len(warn_unallowed)} 条，已豁免 {report['allowed_warnings']} 条"
              + (f"（其中部分豁免 {len(partially)} 条：整条算未豁免）" if partially else ""))
        for x in rows:
            flag = "  [已豁免]" if x["fully_allowed"] else ("  ❌" if x["type"] in ("error", "fatalError") else "  ⚠")
            un = [t for t in x["targets"] if t not in x["allowed"]] if not x["fully_allowed"] else []
            tail = f"  未豁免：{', '.join(un[:10])}{' …' if len(un) > 10 else ''}" if un else ""
            print(f"{flag} {x['type']:10s} {x['rule']:18s} {len(x['targets'])} 个目标{tail}")
        print("  DRC 结果：", "通过 ✅" if passed else "未通过 ❌", "（布尔门禁 %s）" % r.get("passed"))
        if not passed:
            all_pass = False

    if ns.out:
        Path(ns.out).write_text(json.dumps({"pass": all_pass, "pages": pages}, ensure_ascii=False, indent=1),
                                encoding="utf-8")
    print("总结果：", "通过 ✅" if all_pass else "未通过 ❌")
    return 0 if all_pass else 1

if __name__ == "__main__":
    sys.exit(main())
