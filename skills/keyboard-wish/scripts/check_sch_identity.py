#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""原理图器件身份核对：读回的每颗器件，其属性 `Supplier Part`（立创料号）必须等于 BOM 计划为该位号登记的料号。

为什么需要（2026-12-09 事故）：
  放置靠 `name` 字符串，EDA 按 name 解析 Device。放置清单把新料的 name 写成型号名
  （`AMS1117-3.3` 而非库里的 `AMS1117-3.3_C6186`），结果 U2 放成了 C2891839——12-05 被否决、
  ECR-003 明确不用的那颗；同批 Q1→C700953、C6→C2980800、R7→C38522。
  放置成功、位号对、符号形状也对，「是哪颗料」全错。

依据怎么选（都试过）：
  ✗ `properties.Device` 16 位短码 ≠ 计划 32 位长码的前缀（实测 69/69 对不上，命名空间不同）
  ✗ `subPartName` 显示规则不统一（有的带 _C编号、有的不带；U2 为空串）
  ✓ `properties["Supplier Part"]` = 库写入器件属性的立创料号；`properties["Manufacturer Part"]` 可做第二旁证
  ✓ `properties["Add into BOM"]` —— 测试盘等 non_bom 件必须是 no
  系统库件（无料号）：只核 BOM 标志，报告里单列（weak_no_lcsc），不算强通过。

用法：
  python check_sch_identity.py --comps 器件读回.json --plan bom_v1.json
      --allow-deviation 放置偏差.json      已登记偏差（ref/lcsc/why），如 R2/R3 待 ECR-001
      [--out 报告.json]
退出码：0 全部一致；1 有不一致；2 输入错误。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _sup(c: dict) -> str | None:
    pr = c.get("properties") or {}
    v = pr.get("Supplier Part")
    return (v or "").strip() or None


def build_expect(plan: dict, deviation: dict | None = None) -> tuple[dict[str, str | None], dict[str, str]]:
    """返回 (ref -> 期望料号 或 None(=计划行无料号)，错误)。deviation 覆盖计划。"""
    expect: dict[str, str | None] = {}
    errs: dict[str, str] = {}
    for p in list(plan.get("parts", [])) + list(plan.get("non_bom", [])):
        des = p.get("designators")
        if not des:
            errs[str(p.get("id"))] = "计划项缺 designators，无法归属位号"
            continue
        for d in des:
            if d in expect:
                errs[d] = f"位号重复归属：{expect[d]} 与 {p.get('lcsc')}"
            expect[d] = p.get("lcsc")
    for ref, lcsc in (deviation or {}).items():
        if ref not in expect:
            errs[ref] = "偏差豁免指向计划里没有的位号"
        expect[ref] = lcsc
    return expect, errs


def check(comps: dict, expect: dict, non_bom_refs: set | None = None) -> dict:
    non_bom_refs = non_bom_refs or set()
    checked, mism, extra, missing, weak, bom_flag = 0, [], [], [], 0, []
    for ref in sorted(expect):
        c = comps.get(ref)
        if c is None:
            missing.append(ref)
            continue
        want = expect[ref]
        got = _sup(c)
        pr = c.get("properties") or {}
        flag = (pr.get("Add into BOM") or "").strip().lower()
        if ref in non_bom_refs and flag not in ("no", "0", "false"):
            bom_flag.append({"ref": ref, "Add into BOM": pr.get("Add into BOM"), "why": "non_bom 件必须 Add into BOM=no"})
        if want is None:
            weak += 1                       # 无料号可对：只核了 BOM 标志
            continue
        checked += 1
        if got != want:
            mism.append({"ref": ref, "want": want, "got": got, "manufacturer_part": pr.get("Manufacturer Part")})
    extra = sorted(set(comps) - set(expect))
    return {"checked": checked, "weak_no_lcsc": weak, "mismatches": mism, "refs_not_in_plan": extra,
            "plan_refs_not_on_sheet": missing, "bom_flag_issues": bom_flag,
            "pass": checked > 0 and not mism and not extra and not missing and not bom_flag}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--comps")
    ap.add_argument("--plan")
    ap.add_argument("--allow-deviation", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--selftest", action="store_true")
    ns = ap.parse_args(argv)
    if ns.selftest:
        return _selftest()
    if not ns.comps or not ns.plan:
        ap.error("--comps 与 --plan 必填")
    comps = json.loads(Path(ns.comps).read_text(encoding="utf-8"))
    plan = json.loads(Path(ns.plan).read_text(encoding="utf-8"))
    dev = {}
    if ns.allow_deviation:
        for x in json.loads(Path(ns.allow_deviation).read_text(encoding="utf-8")):
            if not x.get("why"):
                print("偏差豁免必须写 why：", x, file=sys.stderr)
                return 2
            dev[x["ref"]] = x["lcsc"]
    expect, errs = build_expect(plan, dev)
    if errs:
        print("计划本身有问题：", json.dumps(errs, ensure_ascii=False)[:600], file=sys.stderr)
        return 2
    non_bom = {d for p in plan.get("non_bom", []) for d in (p.get("designators") or [])}
    rep = check(comps, expect, non_bom)
    for m in rep["mismatches"]:
        print(f"  ✗ {m['ref']:<5} Supplier Part={m['got']}  计划={m['want']}  (Manufacturer Part={m['manufacturer_part']})")
    for x in rep["bom_flag_issues"]:
        print(f"  ✗ {x['ref']:<5} Add into BOM={x['Add into BOM']!r}（{x['why']}）")
    if rep["refs_not_in_plan"]:
        print("  ✗ 图上有而计划无：", rep["refs_not_in_plan"])
    if rep["plan_refs_not_on_sheet"]:
        print("  ✗ 计划有而图上无：", rep["plan_refs_not_on_sheet"])
    print(f"身份核对 {rep['checked']} 颗（另 {rep['weak_no_lcsc']} 颗无料号仅核 BOM 标志）：料号不一致 {len(rep['mismatches'])}，"
          f"BOM 标志问题 {len(rep['bom_flag_issues'])}，多 {len(rep['refs_not_in_plan'])}，缺 {len(rep['plan_refs_not_on_sheet'])}"
          + ("  PASS" if rep["pass"] else "  FAIL"))
    if ns.out:
        Path(ns.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if rep["pass"] else 1


def _selftest() -> int:
    plan = {"parts": [{"id": "A", "lcsc": "C6186", "designators": ["U2"]},
                      {"id": "B", "lcsc": "C17414", "designators": ["R1", "R2"]}],
            "non_bom": [{"id": "TP", "lcsc": None, "designators": ["TP1"]}]}
    exp, errs = build_expect(plan)
    assert not errs and exp == {"U2": "C6186", "R1": "C17414", "R2": "C17414", "TP1": None}
    def C(sup, bom="yes"):
        return {"properties": {"Supplier Part": sup, "Add into BOM": bom}}
    good = {"U2": C("C6186"), "R1": C("C17414"), "R2": C("C17414"), "TP1": C(None, "no")}
    nb = {"TP1"}
    assert check(good, exp, nb)["pass"], "正例必须通过"
    bad = dict(good, U2=C("C2891839"))
    assert not check(bad, exp, nb)["pass"], "变异：U2 放成被否决的 C2891839 必须失败（12-09 真实事故）"
    bad = dict(good, TP1=C(None, "yes"))
    assert not check(bad, exp, nb)["pass"], "变异：测试盘 Add into BOM=yes 必须失败"
    assert not check(dict(good, R9=C("C17414")), exp, nb)["pass"], "变异：多一颗必须失败"
    assert not check({k: v for k, v in good.items() if k != "R2"}, exp, nb)["pass"], "变异：少一颗必须失败"
    assert not check({}, exp, nb)["pass"], "变异：空图必须失败（防恒真）"
    assert not check(dict(good, R2=C("C17513")), exp, nb)["pass"], "变异：料号错必须失败"
    exp2, _ = build_expect(plan, {"R2": "C17513"})
    assert exp2["R2"] == "C17513", "豁免应覆盖计划"
    e3, err3 = build_expect(plan, {"ZZ": "C1"})
    assert err3, "变异：豁免指向不存在的位号必须报错"
    print("check_sch_identity selftest: 9/9")
    return 0


if __name__ == "__main__":
    sys.exit(main())
