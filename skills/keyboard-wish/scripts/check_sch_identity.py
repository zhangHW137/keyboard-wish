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


def detect_renames(comps: dict, expect: dict, extra: list, missing: list) -> list:
    """把「计划有而图上无 X」+「图上有而计划无 Y」且 Y 的料号 == X 的计划料号，配成「疑似 X 被改名为 Y」。

    为什么需要（2026-12-09 探针实测）：第二页放 designator="SW00" 而 P1 上已有 SW00 时，
    sch_SourcePrimitiveComponent.add 返回 ok，器件被编辑器【静默改名成 SW1】，无任何报错；
    placed == n 这个判据抓不到。check() 本来就判 FAIL（多一颗 + 少一颗），但报错只写「多/缺」，
    看不出是同一颗料被改名——多页迁移时这是最常见的失败形态，报错应当直接点明。
    只做提示，不改变 pass 判据。料号为 None（系统库件）的位号不参与配对（无依据）。"""
    by_lcsc: dict[str, list] = {}
    for x in missing:
        want = expect.get(x)
        if want is not None:
            by_lcsc.setdefault(want, []).append(x)
    used, out = set(), []
    for y in extra:
        c = comps.get(y) or {}
        got = _sup(c)
        cands = [x for x in by_lcsc.get(got, []) if x not in used] if got else []
        # 候选不唯一（多颗同料号同时缺失，如 24 颗 SW 同料）时「谁改成谁」无依据，不猜
        if len(cands) == 1:
            used.add(cands[0])
            out.append({"from": cands[0], "to": y, "lcsc": got})
    return out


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
    renamed = detect_renames(comps, expect, extra, missing)
    return {"checked": checked, "weak_no_lcsc": weak, "mismatches": mism, "refs_not_in_plan": extra,
            "renamed": renamed,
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
    for x in rep.get("renamed", []):
        print(f"  ✗ 疑似改名的位号：{x['from']} -> {x['to']}（料号 {x['lcsc']} 相同。"
              f"编辑器在位号冲突时静默改名：放置返回 ok 但位号已不是你要的——先从源页删除再放，放后按位号读回")
    print(f"身份核对 {rep['checked']} 颗（另 {rep['weak_no_lcsc']} 颗无料号仅核 BOM 标志）：料号不一致 {len(rep['mismatches'])}，"
          f"BOM 标志问题 {len(rep['bom_flag_issues'])}，多 {len(rep['refs_not_in_plan'])}，缺 {len(rep['plan_refs_not_on_sheet'])}"
          + ("  PASS" if rep["pass"] else "  FAIL"))
    if ns.out:
        Path(ns.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if rep["pass"] else 1


def _selftest() -> int:
    """用例登记 -> 逐条 try -> 汇总。分母 = 登记数（不手抄）；单条失败记进 fails、不中断。

    2026-12-09 之前是 9 条裸 assert + 手写 "9/9"：一条崩后面全不跑，也数不出过了几条；
    另一处（zone_layout）分母手抄、与调用数对不上过。这里改成结构上不可能对不齐。"""
    plan = {"parts": [{"id": "A", "lcsc": "C6186", "designators": ["U2"]},
                      {"id": "B", "lcsc": "C17414", "designators": ["R1", "R2"]}],
            "non_bom": [{"id": "TP", "lcsc": None, "designators": ["TP1"]}]}
    exp, errs = build_expect(plan)
    nb = {"TP1"}

    def C(sup, bom="yes"):
        return {"properties": {"Supplier Part": sup, "Add into BOM": bom}}
    good = {"U2": C("C6186"), "R1": C("C17414"), "R2": C("C17414"), "TP1": C(None, "no")}
    exp_r, _ = build_expect({"parts": [{"id": "SW", "lcsc": "C3316924", "designators": ["SW00", "SW01"]}]})

    def must(cond, msg):
        if not cond:
            raise AssertionError(msg)

    def must_fail(rep, msg):
        must(not rep["pass"], msg + "（却通过了）")

    cases: list[tuple[str, object]] = []

    def case(name, fn):
        cases.append((name, fn))

    # ---- 既有 9 条（语义不变）
    case("计划展开",
         lambda: must(not errs and exp == {"U2": "C6186", "R1": "C17414", "R2": "C17414", "TP1": None},
                      "expect 键不符 %r / errs=%r" % (exp, errs)))
    case("正例通过", lambda: must(check(good, exp, nb)["pass"], "正例必须通过"))
    case("变异：U2 放成被否决的 C2891839（12-09 真实事故）",
         lambda: must_fail(check(dict(good, U2=C("C2891839")), exp, nb), "必须失败"))
    case("变异：测试盘 Add into BOM=yes",
         lambda: must_fail(check(dict(good, TP1=C(None, "yes")), exp, nb), "必须失败"))
    case("变异：多一颗", lambda: must_fail(check(dict(good, R9=C("C17414")), exp, nb), "必须失败"))
    case("变异：少一颗",
         lambda: must_fail(check({k: v for k, v in good.items() if k != "R2"}, exp, nb), "必须失败"))
    case("变异：空图（防恒真）", lambda: must_fail(check({}, exp, nb), "必须失败"))
    case("变异：料号错", lambda: must_fail(check(dict(good, R2=C("C17513")), exp, nb), "必须失败"))

    def _dev():
        exp2, _ = build_expect(plan, {"R2": "C17513"})
        must(exp2["R2"] == "C17513", "豁免应覆盖计划")
        e3, err3 = build_expect(plan, {"ZZ": "C1"})
        must(bool(err3), "变异：豁免指向不存在的位号必须报错")
    case("豁免覆盖 + 豁免指向不存在位号报错", _dev)

    # ---- 新增：静默改名（2026-12-09 探针真实行为）
    def _renamed():
        # 第二页放置时位号冲突 → 编辑器静默把 SW00 改成 SW1。必须 FAIL，且要点名是改名。
        renamed = {"SW1": C("C3316924"), "SW01": C("C3316924")}
        rr = check(renamed, exp_r, set())
        must_fail(rr, "变异：静默改名必须失败")
        must(rr["renamed"] == [{"from": "SW00", "to": "SW1", "lcsc": "C3316924"}], "改名要被点名：%r" % rr["renamed"])
    case("变异：静默改名 SW00->SW1 必须失败且点名", _renamed)

    def _not_rename_lcsc():
        # 多出的件料号与任何缺失位号都不同 → 不是改名，是单纯多放了一颗
        r2 = check({"SW1": C("C9999999"), "SW01": C("C3316924")}, exp_r, set())
        must_fail(r2, "多一颗必须失败")
        must(r2["renamed"] == [], "料号不同不得误报改名：%r" % r2["renamed"])
    case("反例：料号不同不误报改名", _not_rename_lcsc)

    def _not_rename_nolcsc():
        # 缺失位号在计划里没有料号（系统库件）→ 无依据配对
        exp_w, _ = build_expect({"parts": [{"id": "TP", "lcsc": None, "designators": ["TP1", "TP2"]}]})
        r3 = check({"TP9": C(None, "no"), "TP2": C(None, "no")}, exp_w, {"TP1", "TP2", "TP9"})
        must_fail(r3, "TP1 缺失必须失败")
        must(r3["renamed"] == [], "无料号不得配成改名：%r" % r3["renamed"])
    case("反例：无料号不配成改名", _not_rename_nolcsc)

    def _rename_good():
        r4 = check(good, exp, nb)
        must(r4["pass"] and r4["renamed"] == [], "正例不得有 renamed")
    case("正例无 renamed", _rename_good)

    def _rename_ambiguous():
        # 两颗同料号同时缺失、又多出两颗同料号 → 「谁改成谁」无依据，不得给顺序依赖的猜测
        r5 = check({"SW1": C("C3316924"), "SW2": C("C3316924")}, exp_r, set())
        must_fail(r5, "两颗都缺必须失败")
        must(r5["renamed"] == [], "多对多歧义不得报成确定的改名：%r" % r5["renamed"])
    case("反例：多对多歧义不报成确定改名", _rename_ambiguous)

    def _rename_no_reuse():
        # 1 缺 2 多同料号：恰好 1 条改名（SW00->SW1）；缺失的那颗不得被第二条改名再共用一次
        exp1, _ = build_expect({"parts": [{"id": "SW", "lcsc": "C3316924", "designators": ["SW00"]}]})
        r7 = check({"SW1": C("C3316924"), "SW2": C("C3316924")}, exp1, set())
        must_fail(r7, "SW2 是多放的必须失败")
        must(r7["renamed"] == [{"from": "SW00", "to": "SW1", "lcsc": "C3316924"}],
             "一缺失不被两条改名共用：%r" % r7["renamed"])
    case("反例：一缺失不被两条改名共用", _rename_no_reuse)

    fails = []
    for name, fn in cases:
        try:
            fn()
        except Exception as e:  # noqa: BLE001 —— 单条失败只记录，不中断
            fails.append((name, "%s: %s" % (type(e).__name__, str(e)[:160])))
    for name, msg in fails:
        print("  [失败] %s —— %s" % (name, msg), file=sys.stderr)
    print(f"check_sch_identity selftest: {len(cases) - len(fails)}/{len(cases)}")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
