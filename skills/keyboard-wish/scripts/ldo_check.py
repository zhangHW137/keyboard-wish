#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LDO 选型核对：热耗（Tj）与压差余量，两条都要过。

为什么要有这个脚本（2026-12-08，ECR-003 §1.4）：
  需求书写「ME6211 500 mA 够用」——只看了电流，没算 压差 × 电流 的热耗。
  SOT-23-5 封装 θJA 500 ℃/W，ESP32-S3 双核 240 MHz 跑起来 LDO 结温 140 ℃。
  这个脚本把「手册值 → Tj → 压差余量」串成一次机器判定，参数必须带来源。

用法：
  python ldo_check.py --ldo ldo.json --load load.json [--vbus-min 4.75] [--ta 40] [--json]
  python ldo_check.py --ldo 登记表.json --load load.json --pick AMS1117-3.3        # 登记表里选一颗
  python ldo_check.py --ldo 登记表.json --load load.json --from-plan bom_v1.json   # 按 BOM 计划自动选（门禁 G2-09）
  python ldo_check.py --selftest

ldo.json（每个值都要有 src）：
  {"name": "AMS1117-3.3", "lcsc": "C6186", "vout": 3.3, "dropout_v": {"max": 1.2, "at_ma": 100, "src": "..."},
   "theta_ja": {"value": 120, "src": "..."}, "pd_mw": {"value": null, "src": "...内部限制"},
   "iq_ma": {"typ": 5, "src": "..."}, "tj_max_c": {"value": 125, "src": "..."}}
load.json：
  {"LCD VDD": {"ma": 10, "src": "..."}, "ESP32-S3 240MHz 双核+外设全开": {"ma": 107.9, "src": "ESP32-S3 datasheet v1.8 Table 6-6 Typ2"}}

判定：
  每个工况  I_3V3 = Σ load ；P = (VBUS_nom − Vout) × I_3V3 ；Tj = Ta + θJA × P
  压差余量  m = VBUS_min − dropout_max − Vout ；m ≤ 0 → 不稳压（WARN，不是 FAIL：欠压不损坏）
  Tj > tj_max → FAIL；有 Pd 且 P > Pd → FAIL；无 Pd（内部热保护）→ 只看 Tj
退出码：0 全过 / 1 有 FAIL / 2 调用错误（含 --from-plan 找不到 LDO、料号未登记）。
"""
from __future__ import annotations

import argparse
import json
import sys


def _num(x, key):
    """从 {"value": v, "src": ...} 或 {"max": v, ...} 取数；缺 src 判错——没有来源的参数不许进计算。"""
    if not isinstance(x, dict) or key not in x:
        return None
    if not x.get("src"):
        raise ValueError(f"参数缺 src：{x}")
    return float(x[key])


def check(ldo: dict, load: dict, cases: dict, vbus_nom: float, vbus_min: float, ta: float) -> dict:
    vout = float(ldo["vout"])
    theta = _num(ldo["theta_ja"], "value")
    drop = _num(ldo["dropout_v"], "max")
    tj_max = _num(ldo["tj_max_c"], "value")
    pd = None
    if ldo.get("pd_mw") and ldo["pd_mw"].get("value") is not None:
        pd = _num(ldo["pd_mw"], "value")          # value 为 None = 手册写「内部限制」，只走 Tj 判据
    for k in ("vout", "theta_ja", "dropout_v", "tj_max_c"):
        if ldo.get(k) is None:
            raise ValueError(f"ldo 缺 {k}")

    out = {"ldo": ldo["name"], "lcsc": ldo.get("lcsc"), "ok": True, "thermal": [], "dropout": {}, "fails": []}
    # ---- 热 ----
    n_checked = 0
    for case, names in cases.items():
        ma = sum(float(load[n]["ma"]) for n in names)
        if ma <= 0:
            raise ValueError(f"工况 {case} 电流为 0，检查无意义")
        n_checked += 1
        p_mw = (vbus_nom - vout) * ma
        dt = theta * p_mw / 1000.0
        tj = ta + dt
        row = {"case": case, "i3v3_ma": round(ma, 1), "p_mw": round(p_mw, 1), "dt_c": round(dt, 1),
               "tj_c": round(tj, 1), "p_over_pd": round(p_mw / pd, 2) if pd else None, "fail": []}
        if tj > tj_max:
            row["fail"].append(f"Tj {tj:.0f} ℃ > {tj_max:.0f} ℃")
        if pd and p_mw > pd:
            row["fail"].append(f"P {p_mw:.0f} mW > Pd {pd:.0f} mW")
        if row["fail"]:
            out["ok"] = False
            out["fails"].append(case + ": " + "; ".join(row["fail"]))
        out["thermal"].append(row)
    # ---- 被检查工况数 = 0 → 不通过（恒真陷阱：空 cases 会让 ok 保持 True）----
    out["n_cases"] = n_checked
    if n_checked == 0:
        out["ok"] = False
        out["fails"].append("被检查工况数为 0（输入对不上，不是通过）")
    # ---- 压差 ----
    margin_mv = (vbus_min - drop - vout) * 1000.0
    out["dropout"] = {"vbus_min": vbus_min, "dropout_max_v": drop, "margin_mv": round(margin_mv),
                      "regulates": margin_mv > 0,
                      "note": None if margin_mv > 0 else "USB 最低电压下不能稳压（欠压，不损坏；输出 ≈ VBUS_min − dropout）"}
    # 反推
    out["i3v3_max_for_tj_ma"] = round((tj_max - ta) / theta * 1000.0 / (vbus_nom - vout), 1)
    if pd:
        out["i3v3_max_for_pd_ma"] = round(pd / (vbus_nom - vout), 1)
    return out


def pick_from_plan(plan_doc: dict, registry: dict) -> tuple[str, str]:
    """从 BOM 计划里找到 LDO 那颗料，按立创编号回到登记表里挑出对应条目。

    为什么不把型号硬编码进门禁清单：计划用哪颗 LDO 是 BOM 的事实，换料后门禁要自动跟着变。
    返回 (登记表键名, 计划里的 lcsc)。找不到就抛 ValueError——「没找到」不是通过。
    """
    parts = plan_doc.get("parts") if isinstance(plan_doc, dict) else plan_doc
    if not isinstance(parts, list):
        raise ValueError("BOM 计划里没有 parts 列表")
    by_lcsc = {str(v.get("lcsc")): k for k, v in registry.items() if not k.startswith("_")}
    hits = []
    for p in parts:
        role = str(p.get("role", "")).strip()
        # 只认 role 的【类别词】：以 LDO / 稳压 开头。括号里的用途说明不算——
        # 2026-12-09 事故：电容 role「电容 10uF 10V 0805（LDO 输入 / 3V3 储能）」被子串匹配当成 LDO，
        # 门禁 G2-09 报「LDO 料号 C15850 不在登记表」，真 LDO（AMS1117 C6186）根本没被核到。
        if not (role.upper().startswith("LDO") or role.startswith("稳压")):
            continue                                   # 料号只用来回登记表查，不参与「是不是 LDO」
        lcsc = str(p.get("lcsc"))
        if lcsc not in by_lcsc:
            raise ValueError(f"BOM 计划里 LDO 料号 {lcsc}（{role}）不在 ldo_candidates.json 登记表——换料后必须先登记手册值")
        hits.append((by_lcsc[lcsc], lcsc))
    if not hits:
        raise ValueError("BOM 计划里没找到 LDO 条目（role 含「LDO」或「稳压」）")
    if len({h[1] for h in hits}) > 1:
        raise ValueError(f"BOM 计划里有多个 LDO 料号：{hits}，请用 --pick 指定")
    return hits[0]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="LDO 热耗与压差核对")
    ap.add_argument("--ldo"); ap.add_argument("--load"); ap.add_argument("--cases", help="JSON：工况名 → 负载名列表；默认每个负载单独一工况")
    ap.add_argument("--pick", help="--ldo 是登记表（多颗字典）时按名字选一颗；省略 = 全部逐颗跑")
    ap.add_argument("--from-plan", help="BOM 计划（bom_v1.json）：按计划里的 LDO 料号到 --ldo 登记表里选一颗，覆盖 --pick")
    ap.add_argument("--vbus-nom", type=float, default=5.0); ap.add_argument("--vbus-min", type=float, default=4.75,
                    help="USB 最低电压：主机口 4.75；线缆末端最坏 4.40")
    ap.add_argument("--ta", type=float, default=40.0); ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    ns = ap.parse_args(argv)
    if ns.selftest:
        return selftest()
    if not (ns.ldo and ns.load):
        ap.error("需要 --ldo 与 --load，或 --selftest")
    ldo_doc = json.load(open(ns.ldo, encoding="utf-8"))
    load_doc = json.load(open(ns.load, encoding="utf-8"))
    # 登记表形态：{名: {...}}；单颗形态：{name: ...}
    if "name" in ldo_doc or "vout" in ldo_doc:
        ldos = {ldo_doc.get("name", "?"): ldo_doc}
    else:
        ldos = {k: dict(v, name=k) for k, v in ldo_doc.items() if not k.startswith("_")}
    if ns.from_plan:
        try:
            key, lcsc = pick_from_plan(json.load(open(ns.from_plan, encoding="utf-8")), ldo_doc)
        except ValueError as e:
            # 「找不到 / 没登记」是输入对不上，退出码 2 —— 不能用 1，否则门禁会把输入错误当成「LDO 热不通过」
            print(f"[from-plan] 输入错误：{e}", file=sys.stderr)
            return 2
        ldos = {key: ldos[key]}
        print(f"[from-plan] BOM 计划里的 LDO = {lcsc} → 登记表「{key}」")
    elif ns.pick:
        if ns.pick not in ldos:
            ap.error(f"--pick {ns.pick} 不在登记表；可选：{list(ldos)}")
        ldos = {ns.pick: ldos[ns.pick]}
    cases = json.loads(ns.cases) if ns.cases else load_doc.get("_cases") or {k: [k] for k in load_doc if not k.startswith("_")}
    results = {n: check(l, load_doc, cases, ns.vbus_nom, ns.vbus_min, ns.ta) for n, l in ldos.items()}
    all_ok = all(r["ok"] for r in results.values())
    if ns.json:
        print(json.dumps(results if len(results) > 1 else next(iter(results.values())), ensure_ascii=False, indent=1))
    else:
        for n, r in results.items():
            print(f"\nLDO {r['ldo']} ({r['lcsc']})  Ta={ns.ta} ℃  VBUS nom {ns.vbus_nom} / min {ns.vbus_min} V")
            print(f"{'工况':40} {'I3V3':>8} {'P':>8} {'ΔT':>8} {'Tj':>8}  判定")
            for row in r["thermal"]:
                print(f"{row['case']:40} {row['i3v3_ma']:6.1f}mA {row['p_mw']:6.0f}mW {row['dt_c']:6.1f}℃ {row['tj_c']:6.1f}℃  {'FAIL ' + '; '.join(row['fail']) if row['fail'] else 'ok'}")
            d = r["dropout"]
            print(f"压差余量 @ {d['vbus_min']} V: {d['margin_mv']:+.0f} mV  {'OK' if d['regulates'] else 'WARN ' + d['note']}")
            print(f"Tj≤上限 允许 I3V3 ≤ {r['i3v3_max_for_tj_ma']} mA" + (f"   Pd 允许 ≤ {r['i3v3_max_for_pd_ma']} mA" if 'i3v3_max_for_pd_ma' in r else ""))
            print("结论：", "通过" if r["ok"] else "不通过 → " + " | ".join(r["fails"]))
    return 0 if all_ok else 1


# ---------------- selftest：每条变异对应一条判据 ----------------
AMS = {"name": "AMS1117-3.3", "lcsc": "C6186", "vout": 3.3,
       "dropout_v": {"max": 1.2, "at_ma": 100, "src": "拓锋 AMS1117 手册"},
       "theta_ja": {"value": 120, "src": "拓锋 AMS1117 手册 SOT223-3L"},
       "pd_mw": {"value": None, "src": "内部限制（热保护）"}, "iq_ma": {"typ": 5, "src": "手册"},
       "tj_max_c": {"value": 125, "src": "手册"}}
ME = dict(AMS, name="ME6211C33", lcsc="C82942", dropout_v={"max": 0.1, "src": "V20"}, theta_ja={"value": 500, "src": "V20"},
          pd_mw={"value": 250, "src": "V20"})
LOAD = {"ESP": {"ma": 107.9, "src": "Table 6-6"}, "LCD": {"ma": 10, "src": "p7"}}
CASES = {"HID 最坏": ["ESP", "LCD"]}


def selftest() -> int:
    rows = []
    def t(name, got, want):
        rows.append((name, got == want, got))
    # 正例：AMS1117 HID 最坏 → 过，Tj 64.1
    r = check(AMS, LOAD, CASES, 5.0, 4.75, 40)
    t("正例 AMS1117 通过", r["ok"], True)
    t("正例 Tj=64.1（117.9mA×1.7V=200mW×0.12=24.1）", r["thermal"][0]["tj_c"], 64.1)
    # 真实事故：ME6211 同工况 Tj 140 → FAIL
    r = check(ME, LOAD, CASES, 5.0, 4.75, 40)
    t("真实事故 ME6211 Tj 140 判不通过", r["ok"], False)
    t("事故 Tj=140.2", r["thermal"][0]["tj_c"], 140.2)
    # Pd 判据：把负载加到让 P>250mW（150mA×1.7=255mW）
    r = check(ME, {"X": {"ma": 150, "src": "s"}}, {"big": ["X"]}, 5.0, 4.75, 25)
    t("Pd 判据 255mW>250mW 被抓", any("Pd" in f for f in r["fails"]), True)
    # 压差：4.40V 下 AMS1117 不稳压，但不是 FAIL
    r = check(AMS, LOAD, CASES, 5.0, 4.40, 40)
    t("AMS1117 @4.40V 压差 −100mV 判不稳压", r["dropout"]["regulates"], False)
    t("压差不足只 WARN 不 FAIL", r["ok"], True)
    t("余量 = (4.40−1.2−3.3)×1000 = −100", r["dropout"]["margin_mv"], -100.0)
    # 无 Pd 的 LDO 不走 Pd 判据（恒真陷阱）
    t("AMS1117 无 Pd → p_over_pd 为 None", check(AMS, LOAD, CASES, 5, 4.75, 40)["thermal"][0]["p_over_pd"], None)
    # 缺 src 必须报错（不许无来源参数进计算）
    try:
        check(dict(AMS, theta_ja={"value": 120}), LOAD, CASES, 5, 4.75, 40); raised = False
    except ValueError:
        raised = True
    t("缺 src 报错", raised, True)
    # 反推：ME6211 Tj≤125@40 → 100mA
    r = check(ME, LOAD, CASES, 5.0, 4.75, 40)
    t("ME6211 反推 I3V3≤100mA", r["i3v3_max_for_tj_ma"], 100.0)
    # 空工况：ok 必须为 False（恒真陷阱——首版 selftest 这一条写成了 `not raised or True`）
    r = check(ME, LOAD, {}, 5, 4.75, 40)
    t("空工况判不通过（恒真陷阱）", r["ok"], False)
    t("空工况 n_cases=0", r["n_cases"], 0)
    # 电流为 0 的工况报错
    try:
        check(ME, {"Z": {"ma": 0, "src": "s"}}, {"z": ["Z"]}, 5, 4.75, 40); raised = False
    except ValueError:
        raised = True
    t("电流 0 的工况报错", raised, True)
    # 负载名对不上（cases 引用了 load 里没有的键）必须抛，不许静默
    try:
        check(ME, LOAD, {"x": ["NOPE"]}, 5, 4.75, 40); raised = False
    except KeyError:
        raised = True
    t("工况引用不存在的负载名 → KeyError", raised, True)
    # ---- pick_from_plan：BOM 计划 → 登记表（门禁 G2-09 用，不把型号硬编码进清单）----
    REG = {"AMS1117-3.3": AMS, "ME6211C33M5G-N": ME,
           "_note": "x", "XC6220B331MR": dict(AMS, name="XC6220B331MR", lcsc="C54539941")}
    plan = lambda *parts: {"parts": list(parts)}
    R3 = {"role": "LDO 3.3V 500mA", "lcsc": "C82942"}            # 现计划：ME6211
    R4b = {"role": "电阻 18Ω", "lcsc": "C25270"}                 # 非 LDO 条目
    t("计划 ME6211 → 登记表 ME6211C33M5G-N", pick_from_plan(plan(R3, R4b), REG), ("ME6211C33M5G-N", "C82942"))
    t("计划换 AMS1117 → 自动跟着变", pick_from_plan(plan({"role": "LDO 3.3V 1A", "lcsc": "C6186"}), REG), ("AMS1117-3.3", "C6186"))
    for label, p, exc in (
        ("计划里没有 LDO 条目 → 报错（不恒真）", plan(R4b), ValueError),
        ("LDO 料号未登记（换了料没登手册值）→ 报错", plan({"role": "LDO 3.3V", "lcsc": "C999999"}), ValueError),
        ("计划里有两个不同 LDO 料号 → 报错", plan(R3, {"role": "LDO 5V", "lcsc": "C6186"}), ValueError),
        ("parts 不是列表 → 报错", {"parts": {}}, ValueError),
    ):
        try:
            pick_from_plan(p, REG); raised = False
        except exc:
            raised = True
        t(label, raised, True)
    # 反向变异：一颗非 LDO 的料，料号恰好在登记表里也不得被当成 LDO
    t("料号在登记表但 role 不是 LDO → 不被选中", pick_from_plan(plan({"role": "电阻 10kΩ", "lcsc": "C6186"}, R3), REG)[1], "C82942")
    # 真实 BOM 形态：电容 role 的括号说明里含「LDO」——不得被当成 LDO 候选（2026-12-09 G2-09 事故）
    try:   # 判定退回子串匹配时会抛 ValueError（把电容当 LDO → 料号未登记）；包一层让它体现为一条失败而不是整个 selftest 崩
        got_cap = pick_from_plan(plan({"role": "电容 10uF 10V 0805（LDO 输入 / 3V3 储能）", "lcsc": "C15850"},
                                      {"role": "LDO 3.3V 1A SOT-223", "lcsc": "C6186"}), REG)
    except ValueError as e:
        got_cap = "EXC:" + str(e)[:80]
    t("电容 role 括号里含 LDO（真实 BOM 写法）→ 不被当成 LDO", got_cap, ("AMS1117-3.3", "C6186"))
    bad = [x for x in rows if not x[1]]
    for n, okk, got in rows:
        print(f"[{'通过' if okk else '失败'}] {n}: {got}")
    print(f"\n{len(rows) - len(bad)}/{len(rows)} 通过")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
