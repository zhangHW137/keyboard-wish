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


def check(comps: list, plan_parts: list, self_buy_no_bom_ok: bool = True,
          non_bom_designators: set | None = None) -> dict:
    """返回 {ok, issues:[{kind, lcsc, detail}], board_by_lcsc:{lcsc:[designators]}, planned:{lcsc:int|None}}。
    kinds: extra / missing / qty / not_in_bom。

    non_bom_designators：计划里明确声明「不进贴片 BOM」的位号集合（如 TP1/TP2 测试焊盘）。
      【2026-12-12 修】这些器件板上 supplierId 为空 → 聚合到 "(none)" 键 → 原实现一律报
      extra「板上有 2 颗，计划里没有」，把 G5 门禁卡死，而它们本就不该进 BOM。
      计划 bom_v2.json 的 non_bom 段早已写明「不进贴片 BOM（库件 Add into BOM 默认 yes，实施时改 No）」
      —— 判定逻辑不知道 non_bom 的存在，是口径缺失，不是板子有问题。
      传入后：这些位号**跳过 extra 判定**，但仍留在 board_by_lcsc 里供人看，且照常参与
      not_in_bom 判定（若计划里某编号恰好要求进 BOM，仍会报）。
      不传（None）保持旧行为，现有调用点一字不改。
    """
    skip = set(non_bom_designators or ())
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
            # 计划声明不进 BOM 的位号（测试焊盘等）不判 extra；全被豁免则整键跳过
            rest = [d for d in ds if d not in skip]
            if not rest:
                continue
            issues.append({"kind": "extra", "lcsc": lcsc, "detail": f"板上有 {len(rest)} 颗，计划里没有: {rest[:8]}"})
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


# ---------------------------------------------------------------- 标称值对账
def parse_value(text: str):
    """从「厚膜电阻 180Ω ±1%」「电容 10uF」「电阻 18Ω」「100nF」这类文字里解析标称值，返回 (kind, si) 或 None。
    kind: 'R' 电阻（Ω）/ 'C' 电容（F）。认不出返回 None——认不出不算错，由调用方决定怎么处理。"""
    if not text:
        return None
    t = str(text).replace("µ", "u").replace("µF", "uF").replace("欧", "Ω")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(mΩ|MΩ|kΩ|KΩ|Ω|k|K|R|r|uF|UF|nF|NF|pF|PF|mF|MF)(?![a-zA-Z])", t)
    if not m:
        return None
    num, unit = float(m.group(1)), m.group(2)
    if unit in ("mΩ", "MΩ"):
        return "R", num * (1e-3 if unit == "mΩ" else 1e6)
    if unit in ("kΩ", "KΩ", "k", "K"):
        return "R", num * 1e3
    if unit in ("Ω", "R", "r"):
        return "R", num
    if unit in ("uF", "UF"):
        return "C", num * 1e-6
    if unit in ("nF", "NF"):
        return "C", num * 1e-9
    if unit in ("pF", "PF"):
        return "C", num * 1e-12
    if unit in ("mF", "MF"):
        return "C", num * 1e-3
    return None


def check_nominal(plan_parts: list, parts_readback: dict, field_role: str = "role") -> dict:
    """标称值对账（G2/G3）：计划 role 文字里的数值 必须等于 该料号在 EDA 库里的真实标称值。

    为什么需要它（2026-12-08，ECR-003 真实事故）：
      R4 是背光恒流设定电阻，计划 role 写「18Ω」，但选的料号 C25270 是 **180Ω**（MPN 0805W8F1800T5E，四位码 1800 = 180Ω）。
      bom_check 只比「料号 ↔ 数量」：计划 C25270 ×1，板上 C25270 ×1 → 一致 → 放行。
      结果背光电流只有设计的 1/4（15mA vs 60mA）。选型时「算对了值、选错了料」，没人把 role 里的数字和料号的真实参数对一遍。
    数据来源的分工（刻意不让两端都是人工输入）：
      计划端 = role 文字（人写的**意图**）；
      真实端 = parts_readback，即「器件读回」JSON（ref → {"properties":{"LCSC Part Name":...}}），是 EDA 库读出的**事实**。
      注意 read_pcb.py 的输出**不含**料号名称——真实值只能从器件读回取，这是与 comps 相互独立的第二个输入。
    判据：role 里解析出 R/C 标称值 且 料号真实值也能解析 → 两者必须相等（相对误差 < 1%）。
          role 认不出数值（IC、连接器、屏等）→ 记 unparsed，不算错（避免为了通过而乱写 role）。
          **n_checked == 0 判为不通过**——没有任何一对被比对过，说明输入对不上（料号对不上 / 字段名变了），不能算通过。
    返回 {ok, mismatches:[{lcsc, role, intended, actual}], unparsed:[lcsc], n_checked, reason}。
    """
    real_by_lcsc: dict = {}
    for ref, c in (parts_readback or {}).items():
        if not isinstance(c, dict):
            continue
        prop = c.get("properties") or {}
        lc = (prop.get("Supplier Part") or "").strip()
        name = (prop.get("LCSC Part Name") or "").strip()
        if lc and name and lc not in real_by_lcsc:
            real_by_lcsc[lc] = name
    mismatches, unparsed, n_checked = [], [], 0
    for p in plan_parts:
        lc = _lcsc_of(p)
        if not lc or lc not in real_by_lcsc:
            continue
        want = parse_value(p.get(field_role))
        have = parse_value(real_by_lcsc[lc])
        if want is None or have is None:
            unparsed.append(lc); continue
        n_checked += 1
        if want[0] != have[0] or abs(want[1] - have[1]) > 0.01 * abs(have[1]):
            mismatches.append({"lcsc": lc, "role": p.get(field_role), "intended": want, "actual": have})
    reason = ""
    if n_checked == 0:
        reason = "没有任何一对标称值被比对过：计划里的料号在器件读回里都找不到，或 role/名称都解析不出数值——这是输入问题，不是通过"
    return {"ok": not mismatches and n_checked > 0, "mismatches": mismatches, "unparsed": unparsed,
            "n_checked": n_checked, "reason": reason}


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

    # ---- non_bom 位号豁免（2026-12-12 修）：正例 + 三个反向变异 ----
    #   真实场景：bom_v2.json 的 non_bom 段声明 TP1/TP2「不进贴片 BOM」，板上 supplierId 为空
    #   → 聚合到 "(none)" → 旧实现报 extra，G5 门禁被卡死。豁免后应放行。
    print("\nbom_check non_bom 豁免变异测试：")
    nb = {"TP1", "TP2"}
    base_nb = good + [{"d": "TP1", "supplierId": "", "addIntoBom": False},
                      {"d": "TP2", "supplierId": "", "addIntoBom": False}]

    def nbcase(label, comps, plan, skip, expect_ok, expect_kinds=()):
        r = check(comps, plan, non_bom_designators=skip)
        kinds = sorted({i["kind"] for i in r["issues"]})
        ok = r["ok"] == expect_ok and all(k in kinds for k in expect_kinds)
        print(f"  {'✓' if ok else '✗'} {label}: ok={r['ok']} kinds={kinds}"
              + ("" if ok else "\n     " + "\n     ".join(i["detail"] for i in r["issues"][:4])))
        return ok

    nb_res = []
    nb_res.append(nbcase("正例 TP1/TP2 声明不进 BOM → 放行", base_nb, plan_real, nb, True))
    # 变异 1：不传豁免（复现修复前的行为）→ 必须仍报 extra，证明豁免确实是新加的、旧行为可复现
    nb_res.append(nbcase("变异 不传豁免 → 复现旧行为报 extra", base_nb, plan_real, None, False, ("extra",)))
    # 变异 2：豁免集漏掉 TP2 → 只剩 TP1 仍须报 extra，证明豁免是**逐位号**判定而非整键放行
    nb_res.append(nbcase("变异 豁免集漏 TP2 → 仍报 extra", base_nb, plan_real, {"TP1"}, False, ("extra",)))
    # 变异 3：计划外器件与 TP 同键（都被豁免的位号不该连累别人，也不该被别人连累）
    m = copy.deepcopy(base_nb) + [{"d": "C9", "supplierId": "", "addIntoBom": True}]
    nb_res.append(nbcase("变异 同键混入真计划外 C9 → 报 extra", m, plan_real, nb, False, ("extra",)))
    # 变异 4：豁免位号的 supplierId 若真在计划里（说明它其实是采购料）→ 豁免不得掩盖 qty 判定
    m = copy.deepcopy(good) + [{"d": "TP1", "supplierId": "C17414", "addIntoBom": True}]
    nb_res.append(nbcase("变异 豁免位号用了计划内编号 → qty 仍须报（豁免不掩盖数量）",
                         m, plan_real, nb, False, ("qty",)))
    nb_n = sum(nb_res)
    print(f"{nb_n}/{len(nb_res)} 通过")
    n += nb_n
    res += nb_res

    # ---- 选型依据（--require-basis）变异：每条判据都要有一个「应被抓」的样本和一个「应放行」的样本
    print("\nbom_check 选型依据变异测试：")
    B = []
    all_ok = [{"role": "R1 10k EN 上拉", "lcsc": "C17414", "basis": "ESP32-S3 硬件设计指南 §1.3.3 EN RC 10k/1µF"},
              {"role": "R2 22R USB 串阻", "lcsc": "C17557", "basis": "乐鑫 ESP32-S3 硬件设计指南 §1.3.13 串阻 22/33Ω"},
              {"role": "MX 轴", "lcsc": None, "basis": "用户确认 2026-12-05 CHERRY MX2A-71NB"},
              {"role": "R4 18R 背光设定", "lcsc": "C_OK18", "basis": "BCR401U datasheet 公式 I=V/(Rint∥Rext)，计算 17.9Ω→18Ω"}]
    # 注：此条只测 basis 文字。料号本身对不对由 --check-nominal 测——2026-12-08 真实事故里 R4 写的就是 18R 却选了 C25270（180Ω）。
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
    # ---- 标称值对账（--check-nominal）变异：R4 真实事故 + 恒真 + 种类不同 + 解析器
    print("\nbom_check 标称值对账变异测试：")
    N = []
    plan_n = [{"role": "电阻 18Ω ±1%（背光设定）", "lcsc": "C_OK18"},
              {"role": "电阻 10kΩ 1%（EN 上拉）", "lcsc": "C17414"},
              {"role": "电容 10uF 10V", "lcsc": "C15850"},
              {"role": "主控", "lcsc": "C2913202"}]
    def rb(lcsc, name): return {"X": {"properties": {"Supplier Part": lcsc, "LCSC Part Name": name}}}
    good_rb = {"R4": {"properties": {"Supplier Part": "C_OK18", "LCSC Part Name": "厚膜电阻 18Ω ±1%"}},
               "R1": {"properties": {"Supplier Part": "C17414", "LCSC Part Name": "厚膜电阻 10kΩ ±1%"}},
               "C3": {"properties": {"Supplier Part": "C15850", "LCSC Part Name": "电容 10uF ±10% 25V"}},
               "U1": {"properties": {"Supplier Part": "C2913202", "LCSC Part Name": "通用型MCU模组"}}}
    def mut(label, plan, rbd, expect_ok, expect_n=None, expect_hit=None):
        r = check_nominal(plan, rbd)
        hit = [m["lcsc"] for m in r["mismatches"]]
        ok = r["ok"] is expect_ok and (expect_n is None or r["n_checked"] == expect_n) \
             and (expect_hit is None or hit == expect_hit)
        N.append(ok)
        print(f"  {'✓' if ok else '✗'} {label}: ok={r['ok']} n_checked={r['n_checked']} hit={hit}")
    mut("正例：role 与料号一致（应放行，比对 3 对）", plan_n, good_rb, True, expect_n=3)
    # 2026-12-08 真实事故：role 写 18Ω，料号 C25270 实为 180Ω
    p = copy.deepcopy(plan_n); p[0]["lcsc"] = "C25270"
    r_ = copy.deepcopy(good_rb); r_["R4"] = {"properties": {"Supplier Part": "C25270", "LCSC Part Name": "厚膜电阻 180Ω ±1%"}}
    mut("R4 role 18Ω 但料号 180Ω（真实事故）", p, r_, False, expect_n=3, expect_hit=["C25270"])
    # 恒真：读回里一个料号都对不上 → 0 对被比对 → 必须判不通过
    mut("读回为空（恒真陷阱，应判不通过）", plan_n, {}, False, expect_n=0)
    mut("读回料号全对不上（恒真陷阱，应判不通过）", plan_n, rb("C_NOPE", "厚膜电阻 18Ω"), False, expect_n=0)
    # 种类不同：role 说电阻、料号是电容
    p = copy.deepcopy(plan_n); p[0]["role"] = "电容 18Ω"
    r_ = copy.deepcopy(good_rb); r_["R4"] = {"properties": {"Supplier Part": "C_OK18", "LCSC Part Name": "电容 18pF"}}
    mut("role 写电阻、料号是电容（种类不同）", p, r_, False, expect_hit=["C_OK18"])
    # 10 倍错：18Ω vs 180Ω 之外的另一位数
    p = copy.deepcopy(plan_n); p[1]["role"] = "电阻 1kΩ"
    mut("10kΩ 料号被写成 1kΩ", p, good_rb, False, expect_hit=["C17414"])
    # 解析器：不该把电压/电流当阻容。浮点值用相对容差比较（100×1e-9 ≠ 字面量 1e-7，精确相等会误报——变异构造自己的坑）
    pv2 = parse_value
    def _eq(a, exp):
        if exp is None: return a is None
        return a is not None and a[0] == exp[0] and abs(a[1] - exp[1]) <= 1e-9 * max(abs(exp[1]), 1e-15)
    P = [pv2("100V 150mA") is None, pv2("LDO 3.3V 500mA") is None, pv2("输出65mA") is None,
         _eq(pv2("厚膜电阻 180Ω ±1%"), ("R", 180.0)), _eq(pv2("电阻 5.1kΩ 1%"), ("R", 5100.0)),
         _eq(pv2("电容 100nF 50V"), ("C", 1e-7)), _eq(pv2("电容 10uF"), ("C", 1e-5)),
         _eq(pv2("18Ω"), ("R", 18.0))]
    N.append(all(P))
    print(f"  {'✓' if all(P) else '✗'} 解析器 8 条（不误判 V/mA；Ω/kΩ/nF/uF 正确）")
    n3 = sum(N)
    print(f"{n3}/{len(N)} 通过")
    n2 = sum(B)
    if n != len(res) or n2 != len(B) or n3 != len(N):
        return 1
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="BOM 交叉核对（板上 ↔ 计划）")
    ap.add_argument("--comps", help="read_pcb.py 的输出 JSON")
    ap.add_argument("--plan", help="计划 BOM JSON（{\"parts\":[...]}）")
    ap.add_argument("--out", help="报告输出路径")
    ap.add_argument("--require-basis", action="store_true",
                    help="另查计划 BOM 每颗料是否写明选型依据（basis 字段，须含来源与定位）")
    ap.add_argument("--readback", help="器件读回 JSON（ref -> properties.LCSC Part Name）；--check-nominal 必需")
    ap.add_argument("--check-nominal", action="store_true",
                    help="标称值对账：计划 role 里的数值 == 料号在 EDA 库里的真实标称值（抓「算对值、选错料」）")
    ap.add_argument("--selftest", action="store_true")
    ns = ap.parse_args(argv)
    if ns.selftest:
        return selftest()
    if ns.require_basis and not ns.plan:
        ap.print_usage(); return 2
    if ns.check_nominal and not (ns.plan and ns.readback):
        ap.print_usage(); return 2
    if not ns.require_basis and not ns.check_nominal and not (ns.comps and ns.plan):
        ap.print_usage(); return 2
    try:
        comps = []
        if ns.comps:
            comps_doc = json.loads(Path(ns.comps).read_text(encoding="utf-8"))
            comps = comps_doc["components"] if isinstance(comps_doc, dict) and "components" in comps_doc else comps_doc
        plan = json.loads(Path(ns.plan).read_text(encoding="utf-8"))
        parts = plan["parts"] if isinstance(plan, dict) and "parts" in plan else plan
        # non_bom 段：计划明确声明「不进贴片 BOM」的位号（测试焊盘等），免被误判 extra。
        # 与 export_fab.check_bom 同一口径 —— 两处各读各的会漏，这里统一从 plan 读。
        non_bom_ds = ({d for e in (plan.get("non_bom") or []) for d in (e.get("designators") or [])}
                      if isinstance(plan, dict) else set())
        readback = json.loads(Path(ns.readback).read_text(encoding="utf-8")) if ns.readback else {}
    except (OSError, ValueError, KeyError) as e:
        print(f"输入错误: {e}", file=sys.stderr); return 2
    # 只要依据/标称值、不给板子读回 → 不跑板↔计划（G2 方案阶段板子还不存在，不能依赖 G3/S4 的产物）
    no_board = (ns.require_basis or ns.check_nominal) and not ns.comps
    r = {"ok": True, "issues": [], "board_by_lcsc": {}, "planned": {}} if no_board else check(comps, parts, non_bom_designators=non_bom_ds)
    if ns.require_basis:
        r["basis"] = check_basis(parts)
    if ns.check_nominal:
        r["nominal"] = check_nominal(parts, readback)
    if ns.out:
        Path(ns.out).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    if not no_board:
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
    if ns.check_nominal:
        rn = r["nominal"]
        print(f"标称值对账：比对 {rn['n_checked']} 对" + (" ✅" if rn["ok"] else " ❌"))
        for m in rn["mismatches"]:
            def _fmt(v): return f"{v[1]:g} {'Ω' if v[0]=='R' else 'F'}"
            print(f"  ✗ {m['lcsc']} role 写 {_fmt(m['intended'])}，料号实际 {_fmt(m['actual'])} —— {m['role']}")
        if rn["reason"]:
            print(f"  ✗ {rn['reason']}")
        if rn["unparsed"]:
            print(f"  （未解析出数值、未比对：{', '.join(rn['unparsed'])}）")
    ok = r["ok"] and (not ns.require_basis or r["basis"]["ok"]) and (not ns.check_nominal or r["nominal"]["ok"])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
