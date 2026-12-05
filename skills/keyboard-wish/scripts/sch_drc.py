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
  python sch_drc.py --netlist 网表.json --session <id> [--out 报告.json] [--allow 规则:对象,规则:对象]
退出码：0 无 error/fatalError；1 有 error/fatalError；2 调用失败。
--allow 形如 "CHECKFLOATPIN:U1.9,U1.10"（未用 GPIO 悬空属预期），被允许的条目不计入失败但仍列在报告里。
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
    ap.add_argument("--netlist", required=True, help="提供 projectId/schematicName/pageName")
    ap.add_argument("--session", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--allow", action="append", default=[],
                    help="允许的悬空引脚，形如 CHECKFLOATPIN:U1.9,U1.10（可重复）")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)

    allowed = set()
    for spec in ns.allow:
        rule, _, objs = spec.partition(":")
        for o in objs.split(","):
            if o.strip(): allowed.add((rule.strip(), o.strip()))

    nl = json.loads(Path(ns.netlist).read_text(encoding="utf-8"))
    args = {k: nl[k] for k in ("projectId", "schematicName", "pageName") if k in nl}
    r = invoke(find_cli(ns.cli), ns.session, JS, args=args, timeout_ms=180000)
    if r.get("drcErr") or not isinstance(r.get("violations"), list):
        print("DRC 调用失败：", r.get("drcErr") or r.get("violations"), file=sys.stderr); return 2

    rows, blocked = [], []
    for v in r["violations"]:
        tg = _targets(v)
        allowed_hits = [t for t in tg if (v["rule"], t) in allowed]
        row = {"type": v.get("type"), "rule": v.get("rule"), "targets": tg, "allowed": allowed_hits}
        rows.append(row)
        if v.get("type") in ("error", "fatalError") or not allowed_hits:
            blocked.append(row)
    hard = [x for x in rows if x["type"] in ("error", "fatalError")]
    warn_unallowed = [x for x in rows if x["type"] == "warn" and not x["allowed"]]

    by_type = Counter(x["type"] for x in rows)
    by_rule = Counter(x["rule"] for x in rows)
    passed = len(hard) == 0 and len(warn_unallowed) == 0
    report = {"gate_boolean": r.get("passed"), "total": len(rows), "by_type": dict(by_type), "by_rule": dict(by_rule),
              "hard_errors": len(hard), "unallowed_warnings": len(warn_unallowed),
              "allowed_warnings": sum(1 for x in rows if x["type"] == "warn" and x["allowed"]),
              "pass": passed, "violations": rows}
    print(f"违规 {len(rows)} 条：{dict(by_type)}；规则分布 {dict(by_rule)}")
    print(f"  error/fatalError {len(hard)} 条，未豁免 warn {len(warn_unallowed)} 条，已豁免 {report['allowed_warnings']} 条")
    for x in rows:
        flag = "  [已豁免]" if x["allowed"] else ("  ❌" if x["type"] in ("error", "fatalError") else "  ⚠")
        print(f"{flag} {x['type']:10s} {x['rule']:18s} {', '.join(x['targets'][:8])}{' …' if len(x['targets']) > 8 else ''}")
    print("DRC 结果：", "通过 ✅" if passed else "未通过 ❌", "（布尔门禁 %s）" % r.get("passed"))
    if ns.out:
        Path(ns.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
