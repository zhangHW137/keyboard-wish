#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BOM 交叉核对（放行门禁）：板上每颗器件的立创编号 ↔ 计划 BOM 逐颗对照；另可查计划是否写明选型依据。

为什么需要它（2026-12-07 真实事故）：
  原理图放置清单是手写的，R2/R3（USB D+/D- 串阻，当时计划 1kΩ C17513）被写成 10kΩ C17414。
  网表自检、几何校验、原理图 DRC、PCB 布局断言、PCB 真 DRC **全部通过**——
  因为这些检查只证明「接对了脚」，不证明「这颗料是计划里的那颗」。
  直到导出 BOM 与计划对照才发现：3 颗 10kΩ、0 颗 1kΩ。
  硬件工程师交付前会把 BOM 和选型表对一遍；这一步必须脚本化，放在「导出制造文件」之前。
  **后续（2026-12-08，ECR-001 v1.1）**：对照乐鑫设计指南后发现**计划值 1kΩ 本身就是错的**（应为 22/33Ω）。
  本脚本能抓「板 ≠ 计划」，抓不到「计划本身错」——后者是 --require-basis 要解决的问题（见 check_basis）。
  教训：交叉核对的两端里，如果「正确的一端」是无出处的人工输入，核对只能保证一致性，不能保证正确性。

检查项（三向）：
  1) 板上有、计划没有的料            → 「多出」
  2) 计划有、板上没有的料            → 「缺失」
  3) 两边都有但数量不一致            → 「数量」
  4) 计划里的料在板上被标 Add into BOM = No → 「不贴片」（计划要贴片的料不能被排除出 BOM）
  5) 自购料：计划 lcsc 为空、用 eda_symbol_from「Cxxx (封装名)」引用库封装 → 板上编号等于引用编号才算匹配
  6) --require-basis：计划每颗料须有 basis 字段（来源 + 定位）→ 「缺依据」（见 check_basis）

用法：
  python bom_check.py --comps pcb_comps.json --plan bom_v1.json [--out 报告.json]        # 板 ↔ 计划（G3）
  python bom_check.py --plan bom_v1.json --require-basis [--comps …] [--out 报告.json]  # 计划有无选型依据（G2）；板子不存在时可单跑
      pcb_comps.json = read_pcb.py 的输出（components[].supplierId / addIntoBom / d）
  python bom_check.py --selftest        # 变异测试，退出码 0 = 全部变异被抓住
退出码：0 一致；1 有不一致或缺依据；2 输入错误。
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from pathlib import Path


def _lcsc_of(plan_part: dict):
    """计划条目的立创编号；自购料（lcsc 空）从 eda_symbol_from「Cxxx (…)」里取库封装对应的编号。"""
    if plan_part.get("lcsc"):
        return str(plan_part["lcsc"]).strip()
    ref = plan_part.get("eda_symbol_from") or ""
    m = re.match(r"\s*(C\d+)\b", str(ref))
    return m.group(1) if m else None


def _intended_qty(plan_part: dict):
    """计划数量：优先 qty 字段；没有就数 designators；都没有返回 None（不查数量）。"""
    if plan_part.get("qty") not in (None, ""):
        return int(plan_part["qty"])
    ds = plan_part.get("designators")
    if ds:
        return len(ds)
    return None


def check(comps: list, plan_parts: list, self_buy_no_bom_ok: bool = True) -> dict:
    """返回 {ok, issues:[{kind, lcsc, detail}], board_by_lcsc:{lcsc:[designators]}, planned:{lcsc:int|None}}。
    kinds: extra / missing / qty / not_in_bom。"""
    board = {}
    for c in comps:
        key = (c.get("supplierId") or "").strip() or "(none)"
        board.setdefault(key, []).append(c.get("d") or c.get("designator") or "?")

    planned, order = {}, []
    issues = []
    seen_lcsc = set()
    for p in plan_parts:
        lcsc = _lcsc_of(p)
        if lcsc is None:
            issues.append({"kind": "plan_unresolved", "lcsc": None, "detail": f"计划条目无法解析编号: {p.get('role')}"})
            continue
        if lcsc in seen_lcsc:
            # 同一编号在计划里出现多次（如 C17414 既是 R1 又误写进 R2）→ 合并数量
            q = _intended_qty(p)
            if q is not None and planned[lcsc] is not None:
                planned[lcsc] += q
            continue
        seen_lcsc.add(lcsc)
        planned[lcsc] = _intended_qty(p)
        order.append(lcsc)

    # 1) 多出
    for lcsc, ds in sorted(board.items()):
        if lcsc not in planned:
            issues.append({"kind": "extra", "lcsc": lcsc, "detail": f"板上有 {len(ds)} 颗，计划里没有: {ds[:8]}"})
    # 2) 缺失 3) 数量
    for lcsc in order:
        want = planned[lcsc]
        if lcsc not in board:
            issues.append({"kind": "missing", "lcsc": lcsc, "detail": f"计划要 {want if want is not None else '?'} 颗，板上 0 颗"})
            continue
        have = len(board[lcsc])
        if want is not None and have != want:
            issues.append({"kind": "qty", "lcsc": lcsc, "detail": f"计划 {want} 颗，板上 {have} 颗: {board[lcsc]}"})

    # 4) 计划要贴片/要进 BOM 的料，板上却 Add into BOM = No
    for c in comps:
        key = (c.get("supplierId") or "").strip() or "(none)"
        if c.get("addIntoBom") is False and key in planned:
            # 自购料（计划 source != smt / lcsc 空）允许不进 BOM
            p = next((p for p in plan_parts if _lcsc_of(p) == key), None)
            # 自购料 = 计划里没有立创编号（靠 eda_symbol_from 引用库封装），允许不进贴片 BOM
            is_self_buy = bool(p) and not p.get("lcsc")
            if not (self_buy_no_bom_ok and is_self_buy):
                issues.append({"kind": "not_in_bom", "lcsc": key, "detail": f"{c.get('d')} 被标为不进 BOM，但计划要采购/贴片"})

    return {"ok": not issues, "issues": issues, "board_by_lcsc": board, "planned": planned}


BASIS_FIELD = "basis"


def check_basis(plan_parts: list, field: str = BASIS_FIELD) -> dict:
    """选型依据检查（G2 方案评审用）：计划里每颗料都必须写明「这个型号/这个值从哪来的」。

    为什么需要它（2026-12-08，ECR-001 v1.1 根因）：
      R2/R3 是 USB D+/D- 串阻，计划写 1kΩ——不是用户定的，是 Agent 选的，选的时候没对照原厂设计指南。
      乐鑫《ESP32-S3 硬件设计指南》§1.3.13 写明串阻「初始值可为 22/33Ω」。1kΩ 与板上的 10kΩ 一样不能工作。
      当时 bom_v1.json 的 13 颗料里，`source` 字段全是采购渠道（smt / user_buy），
      **没有一颗记了选型依据**——所以这个值能一路通行到投板前夜。同类教训：AW9364 每路 20mA。
      硬件工程师的选型表都有「依据」列（手册页码 / 设计指南章节 / 用户确认）；本检查把这一列变成门禁。

    依据的写法：非空字符串，且含「来源 + 定位」，例如
      "乐鑫 ESP32-S3 硬件设计指南 §1.3.13"  "ME6211 datasheet p.4 特性表"  "用户确认 2026-12-05"
    判据（三条都要满足，防「有字段就算」）：
      1) 非空；2) 含定位符（§ / 第..节 / p./页 / 行 / line / 确认 / 教训 / 按公式 / 公式 / 计算 / =）；
      3) 不是纯占位（"待定" "TBD" "无" "N/A" "?" "-"）。
    自购料（lcsc 为空）同样要写依据——「用户指定型号」也是依据。

    返回 {ok, missing:[{role, lcsc, basis}], n_parts, n_with}。
    """
    import re as _re
    PLACEHOLDER = _re.compile(r"^\s*(待定|待补|tbd|无|n/?a|\?|-|—|待确认)\s*$", _re.I)
    LOCATOR = _re.compile(r"(§|第\s*\d+[\.\d]*\s*[节章]|p\.?\s*\d|页|行|line|确认|教训|按公式|公式|计算|=|手册|datasheet|指南|规格书|用户)")
    missing = []
    n_with = 0
    for p in plan_parts:
        b = p.get(field)
        text = "" if b is None else str(b).strip()
        if text and not PLACEHOLDER.match(text) and LOCATOR.search(text):
            n_with += 1
            continue
        missing.append({"role": p.get("role"), "lcsc": p.get("lcsc") or "(自购)", "basis": text})
    return {"ok": not missing, "missing": missing, "n_parts": len(plan_parts), "n_with": n_with}


# ---------------------------------------------------------------- selftest
def selftest() -> int:
    T = Path(__file__).resolve().parent
    plan_real = [
        {"role": "10k", "lcsc": "C17414", "qty": 1},
        {"role": "1k USB 串阻", "lcsc": "C17513", "qty": 2},
        {"role": "MX 轴 自购", "lcsc": None, "eda_symbol_from": "C3316924 (MX1A-11NW)", "qty": 24, "source": "self_buy"},
        {"role": "二极管", "lcsc": "C2892570", "qty": 24},
    ]
    good = ([{"d": "R1", "supplierId": "C17414", "addIntoBom": True}]
            + [{"d": f"R{i}", "supplierId": "C17513", "addIntoBom": True} for i in (2, 3)]
            + [{"d": f"SW{i:02d}", "supplierId": "C3316924", "addIntoBom": True} for i in range(24)]
            + [{"d": f"D{i:02d}", "supplierId": "C2892570", "addIntoBom": True} for i in range(24)])

    def mutate(label, comps, plan, expect_kinds):
        r = check(comps, plan)
        kinds = sorted({i["kind"] for i in r["issues"]})
        ok = r["ok"] == (not expect_kinds) and all(k in kinds for k in expect_kinds)
        print(f"  {'✓' if ok else '✗'} {label}: ok={r['ok']} kinds={kinds}"
              + ("" if ok else "\n     " + "\n     ".join(i["detail"] for i in r["issues"][:4])))
        return ok

    res = []
    print("bom_check 变异测试：")
    res.append(mutate("baseline（计划=板上）", good, plan_real, []))
    # 2026-12-07 真实事故：R2/R3 换成 10k。10k 本来就在计划里（R1），所以表现为「10k 数量多 2」+「1k 缺 2」，不是 extra
    m = copy.deepcopy(good)
    for c in m:
        if c["d"] in ("R2", "R3"): c["supplierId"] = "C17414"
    res.append(mutate("R2/R3 换成 10k（真实事故）", m, plan_real, ["qty", "missing"]))
    m = copy.deepcopy(good); m = [c for c in m if c["d"] != "D05"]
    res.append(mutate("少一颗 D05", m, plan_real, ["qty"]))
    m = copy.deepcopy(good); m.append({"d": "C9", "supplierId": "C99999", "addIntoBom": True})
    res.append(mutate("多一颗计划外 C9", m, plan_real, ["extra"]))
    m = copy.deepcopy(good)
    for c in m:
        if c["d"] == "R4" or c["d"] == "R1": c["addIntoBom"] = False
    res.append(mutate("R1 被标不进 BOM", m, plan_real, ["not_in_bom"]))
    # 自购料不进 BOM 是允许的
    m = copy.deepcopy(good)
    for c in m:
        if c["d"].startswith("SW"): c["addIntoBom"] = False
    res.append(mutate("自购 SW 不进 BOM（应放行）", m, plan_real, []))
    # 自购料引用解析
    m = copy.deepcopy(good)
    for c in m:
        if c["d"].startswith("SW"): c["supplierId"] = "C000000"
    res.append(mutate("自购料编号与 eda_symbol_from 不符", m, plan_real, ["extra", "missing"]))
    n = sum(res)
    print(f"\n{n}/{len(res)} 通过")

    # ---- 选型依据（--require-basis）变异：每条判据都要有一个「应被抓」的样本和一个「应放行」的样本
    print("\nbom_check 选型依据变异测试：")
    B = []
    all_ok = [{"role": "R1 10k EN 上拉", "lcsc": "C17414", "basis": "ESP32-S3 硬件设计指南 §1.3.3 EN RC 10k/1µF"},
              {"role": "R2 22R USB 串阻", "lcsc": "C17557", "basis": "乐鑫 ESP32-S3 硬件设计指南 §1.3.13 串阻 22/33Ω"},
              {"role": "MX 轴", "lcsc": None, "basis": "用户确认 2026-12-05 CHERRY MX2A-71NB"},
              {"role": "R4 18R 背光设定", "lcsc": "C25270", "basis": "BCR401U datasheet 公式 I=V/(Rint∥Rext)，计算 17.9Ω→18Ω"}]
    r = check_basis(all_ok)
    B.append(r["ok"] is True and r["n_with"] == 4)
    print(f"  {'✓' if B[-1] else '✗'} 全部有依据（应放行）: ok={r['ok']} n_with={r['n_with']}")
    for label, basis in (("空字符串", ""), ("None（字段缺失按 None 计）", None),
                         ("纯占位「待定」", "待定"), ("纯占位 TBD", "TBD"),
                         ("有字但无定位（「常用值」）", "常用值"), ("有字但无定位（「经验」）", "经验")):
        p = copy.deepcopy(all_ok); p[1]["basis"] = basis
        r = check_basis(p)
        B.append(r["ok"] is False and [m["role"] for m in r["missing"]] == [all_ok[1]["role"]])
        print(f"  {'✓' if B[-1] else '✗'} {label}: ok={r['ok']} missing={[m['role'] for m in r['missing']]}")
    p = copy.deepcopy(all_ok); p[1].pop("basis")
    r = check_basis(p)
    B.append(r["ok"] is False and len(r["missing"]) == 1)
    print(f"  {'✓' if B[-1] else '✗'} 整个字段不存在: ok={r['ok']} missing={len(r['missing'])}")
    res2 = [B]
    n2 = sum(res2[0])
    print(f"{n2}/{len(res2[0])} 通过")
    if n != len(res) or n2 != len(res2[0]):
        return 1
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="BOM 交叉核对（板上 ↔ 计划）")
    ap.add_argument("--comps", help="read_pcb.py 的输出 JSON")
    ap.add_argument("--plan", help="计划 BOM JSON（{\"parts\":[...]}）")
    ap.add_argument("--out", help="报告输出路径")
    ap.add_argument("--require-basis", action="store_true",
                    help="另查计划 BOM 每颗料是否写明选型依据（basis 字段，须含来源与定位）")
    ap.add_argument("--selftest", action="store_true")
    ns = ap.parse_args(argv)
    if ns.selftest:
        return selftest()
    if ns.require_basis and not ns.plan:
        ap.print_usage(); return 2
    if not ns.require_basis and not (ns.comps and ns.plan):
        ap.print_usage(); return 2
    try:
        comps = []
        if ns.comps:
            comps_doc = json.loads(Path(ns.comps).read_text(encoding="utf-8"))
            comps = comps_doc["components"] if isinstance(comps_doc, dict) and "components" in comps_doc else comps_doc
        plan = json.loads(Path(ns.plan).read_text(encoding="utf-8"))
        parts = plan["parts"] if isinstance(plan, dict) and "parts" in plan else plan
    except (OSError, ValueError, KeyError) as e:
        print(f"输入错误: {e}", file=sys.stderr); return 2
    # 只要依据、不给板子读回 → 只跑依据检查（G2 方案阶段板子还不存在，不能依赖 G3/S4 的产物）
    basis_only = ns.require_basis and not ns.comps
    r = {"ok": True, "issues": [], "board_by_lcsc": {}, "planned": {}} if basis_only else check(comps, parts)
    if ns.require_basis:
        r["basis"] = check_basis(parts)
    if ns.out:
        Path(ns.out).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    if not basis_only:
        for lcsc in sorted(set(list(r["board_by_lcsc"].keys()) + list(r["planned"].keys())), key=str):
            have = len(r["board_by_lcsc"].get(lcsc, [])); want = r["planned"].get(lcsc)
            mark = "✓" if (want is None or want == have) and (lcsc in r["planned"] or lcsc == "(none)") else "✗"
            print(f"  {mark} {lcsc:14s} 计划 {want if want is not None else '-':>4}  板上 {have:3d}")
        if r["ok"]:
            print("BOM 核对：一致 ✅")
        else:
            print(f"BOM 核对：{len(r['issues'])} 处不一致 ❌")
            for i in r["issues"]: print("  ✗", i["kind"], "-", i["detail"])
    if ns.require_basis:
        rb = r["basis"]
        print(f"选型依据：{rb['n_with']}/{rb['n_parts']} 颗有依据" + (" ✅" if rb["ok"] else " ❌"))
        for m in rb["missing"]:
            print(f"  ✗ {m['lcsc']} {m['role']} —— 依据: {m['basis'] or '(空)'}")
    ok = r["ok"] and (not ns.require_basis or r["basis"]["ok"])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
