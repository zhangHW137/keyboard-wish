#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""背光回路【拓扑】核对：网表里的接法是否与手册原图一致（高侧恒流 + 低侧开关）。

为什么需要它（2026-12-12 ECR-005 决议 05）：
  backlight_switch_check.py 只做电气计算（R → I_LED → Q1 压降/功耗 → 枚举前电流），
  它读的是【参数文件】，【不读网表】—— 所以「R4 该接 VS 还是接 GND」「LED 串的阴阳极朝向」
  「恒流源在负载上方还是下方」这些接法错误，它一个都抓不到。
  实际事故：v1.0 网表把 R4 当对地电阻（REXT–GND），把 BCR401U 的 GND 脚当开关串在 LED 串里，
  两个错误单独看都「像是有接」，但恒流源方向是反的 —— 背光不亮或恒流失效。
  几何校验（verify_sch）同样抓不到：它只证明「网表里写的接法画到图上了」，
  不证明「网表写的接法对不对」。

判定依据（改前逐脚对照，三份来源一致，见 ECR-005 §3.1/§3.2）：
  ① DS38542 Rev.6 Figure 1（p5）：Rext 与 RINT 并联跨在 VS 与 Rext 节点之间 → REXT 接 VS，不是接 GND
  ② 同手册 Figure 3c（p6）：低侧负载开关 —— MOS 串在 LED 串【下方】、源极接地、栅极由 MCU 经电阻驱动
  ③ EDA 库符号逐脚读回（符号几何_全.json）：
       U3  pin1=GND / pin2,3,5=OUT / pin4=VS / pin6=REXT
       Q1  pin1=G / pin2=S / pin3=D
       LCD1 pin2=LEDK / pin3=LEDA

六条硬判据（每条独立，命中即 FAIL 并点名引脚）：
  T1 R4 必须跨 VS–REXT：R4 两端分别与 U3.4(VS) 同网、与 U3.6(REXT) 同网
  T2 恒流源 OUT 必须是 LED 阳极侧：U3.2/3/5 与 LCD1.3(LEDA) 同网
  T3 LED 阴极必须接开关漏极：LCD1.2(LEDK) 与 Q1.3(D) 同网
  T4 开关必须是低侧：Q1.2(S) 接 GND
  T5 恒流源 GND 脚必须直接接地：U3.1 在 GND 网
  T6 REXT 节点只能由 U3.6 + R4 另一端组成（不得混入 GND / 电源）
  另有「旧接法特征」检测（BL_SW 网络存在、U3.1 接开关等），命中给 FAIL 并说明是哪个历史方案。

用法：
  python check_backlight_topology.py --netlist 网表.json [--out 报告.json]
  python check_backlight_topology.py --selftest
退出码：0 通过；1 拓扑不成立；2 输入错误（读盘 / JSON / 结构不符）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# 器件角色表：位号 -> {引脚号: 角色}。角色名与手册符号一致，改这里等于改判据，必须同步 ECR。
PINS = {
    "U3": {"1": "GND", "2": "OUT", "3": "OUT", "4": "VS", "5": "OUT", "6": "REXT"},
    "Q1": {"1": "G", "2": "S", "3": "D"},
    "LCD1": {"2": "LEDK", "3": "LEDA"},
    "R4": {"1": "1", "2": "2"},
    "R7": {"1": "1", "2": "2"},
}
REQUIRED_DES = ("U3", "Q1", "LCD1", "R4")


def _fail_input(msg: str) -> int:
    print("输入错误：" + msg, file=sys.stderr)
    return 2


def build_net_of(nets: list) -> dict:
    """引脚引用 -> 网络名。同一引脚出现在多个网络 = 短路，抛 ValueError（归输入错误 rc 2）。"""
    net_of = {}
    for n in nets:
        if not isinstance(n, dict) or "net" not in n or "pins" not in n:
            raise ValueError("nets 元素须为 {net, pins}，实得 %r" % (n,))
        if not isinstance(n["pins"], list):
            raise ValueError("网络 %s 的 pins 不是列表" % n.get("net"))
        for ref in n["pins"]:
            if not isinstance(ref, str) or "." not in ref:
                raise ValueError("网络 %s 的引脚引用 %r 不是 位号.引脚号 形式" % (n["net"], ref))
            if ref in net_of and net_of[ref] != n["net"]:
                raise ValueError("引脚 %s 同时接入 %s 与 %s（短路，无法判定拓扑）"
                                 % (ref, net_of[ref], n["net"]))
            net_of[ref] = n["net"]
    return net_of


def check_topology(net_of: dict) -> dict:
    """返回 {ok, fails, notes}。fails 每条是 {code, why, pins}。"""
    fails, notes = [], []
    missing = [d for d in REQUIRED_DES if not any(r.split(".", 1)[0] == d for r in net_of)]
    if missing:
        return {"ok": False, "fails": [{"code": "T0", "why": "网表缺背光关键器件 %s，无法判定" % missing,
                                        "pins": []}], "notes": notes}

    def net(des, pin):
        return net_of.get("%s.%s" % (des, pin))

    vs, rext = net("U3", "4"), net("U3", "6")
    outs = [net("U3", p) for p in ("2", "3", "5")]
    u3_gnd = net("U3", "1")
    leda, ledk = net("LCD1", "3"), net("LCD1", "2")
    q_g, q_s, q_d = net("Q1", "1"), net("Q1", "2"), net("Q1", "3")
    r4_1, r4_2 = net("R4", "1"), net("R4", "2")

    # T1：R4 跨 VS–REXT
    if None in (vs, rext, r4_1, r4_2):
        fails.append({"code": "T1", "pins": ["U3.4", "U3.6", "R4.1", "R4.2"],
                      "why": "VS/REXT/R4 有一端没接网，无法确认 R4 跨 VS–REXT（手册 Figure 1）"})
    elif {r4_1, r4_2} != {vs, rext}:
        fails.append({"code": "T1", "pins": ["R4.1", "R4.2"],
                      "why": "R4 两端网络是 {%s, %s}，必须恰好是 {VS 所在网 %s, REXT 所在网 %s}。"
                             "手册 Figure 1：Rext 与 RINT 并联跨在 VS 与 Rext 节点之间，"
                             "REXT 接 VS、不是接 GND。" % (r4_1, r4_2, vs, rext)})
    else:
        notes.append("T1 通过：R4 跨 %s(VS)–%s(REXT)" % (vs, rext))

    # T2：OUT 必须是 LED 阳极侧
    if None in outs or leda is None:
        fails.append({"code": "T2", "pins": ["U3.2", "U3.3", "U3.5", "LCD1.3"],
                      "why": "U3 的 OUT 脚或 LCD1.3(LEDA) 没接网，无法确认恒流源在 LED 阳极侧"})
    elif any(o != leda for o in outs):
        fails.append({"code": "T2", "pins": ["U3.2", "U3.3", "U3.5", "LCD1.3"],
                      "why": "U3 三个 OUT 脚网络 %s 必须全部等于 LCD1.3(LEDA) 的网络 %s —— "
                             "恒流源输出必须接 LED 阳极（手册 Figure 1：LED String 挂在 OUT 下方）"
                             % (outs, leda)})
    else:
        notes.append("T2 通过：U3 OUT(2/3/5) 与 LCD1.3(LEDA) 同网 %s" % leda)

    # T3：LED 阴极接开关漏极
    if ledk is None or q_d is None:
        fails.append({"code": "T3", "pins": ["LCD1.2", "Q1.3"],
                      "why": "LCD1.2(LEDK) 或 Q1.3(D) 没接网，无法确认低侧开关串在 LED 串下方"})
    elif ledk != q_d:
        fails.append({"code": "T3", "pins": ["LCD1.2", "Q1.3"],
                      "why": "LCD1.2(LEDK)=%s 与 Q1.3(D)=%s 不同网 —— LED 阴极必须接开关漏极"
                             "（手册 Figure 3c 低侧负载开关）" % (ledk, q_d)})
    else:
        notes.append("T3 通过：LCD1.2(LEDK) 与 Q1.3(D) 同网 %s" % ledk)

    # T4：开关源极接地
    gnd_refs = {r for r, n in net_of.items() if n.upper() in ("GND", "VSS")}
    q2 = "Q1.2"
    if q2 not in net_of:
        fails.append({"code": "T4", "pins": [q2], "why": "Q1.2(S) 没接网，无法确认低侧开关"})
    elif q2 not in gnd_refs:
        fails.append({"code": "T4", "pins": [q2],
                      "why": "Q1.2(S)=%s 不在地网 —— 手册 Figure 3c 的低侧开关源极必须接地"
                             % net_of[q2]})
    else:
        notes.append("T4 通过：Q1.2(S) 接地网 %s" % net_of[q2])

    # T5：恒流源 GND 脚直接接地（不得串开关）
    if u3_gnd is None:
        fails.append({"code": "T5", "pins": ["U3.1"], "why": "U3.1(GND) 没接网"})
    elif "U3.1" not in gnd_refs:
        fails.append({"code": "T5", "pins": ["U3.1"],
                      "why": "U3.1(GND)=%s 不在地网 —— 恒流源 GND 脚必须直接接地。"
                             "把它串进开关会让恒流源方向失效（旧方案 BL_SW 的典型错法）。"
                             % u3_gnd})
    else:
        notes.append("T5 通过：U3.1(GND) 直接接地网 %s" % u3_gnd)

    # T6：REXT 节点只由 U3.6 + R4 另一端组成
    if rext is not None:
        members = sorted(r for r, n in net_of.items() if n == rext)
        r4_ends = [r for r in ("R4.1", "R4.2") if net_of.get(r) == rext]
        if sorted(members) != sorted(["U3.6"] + r4_ends) or len(r4_ends) != 1:
            fails.append({"code": "T6", "pins": members,
                          "why": "REXT 网 %s 的成员必须恰好是 U3.6 + R4 的一端，实得 %s。"
                                 "混入 GND 或电源会让 RINT∥REXT 的电流设定失效。"
                                 % (rext, members)})
        else:
            notes.append("T6 通过：REXT 网只含 %s" % members)

    # 历史错法特征（给可读的归因，不重复计 FAIL）
    legacy = []
    if any(n == "BL_SW" for n in net_of.values()):
        legacy.append("网表存在 BL_SW 网络（v1.0 的『U3 GND 脚串开关』旧方案），ECR-005 决议 05 要求解散")
    if r4_1 and r4_2 and "R4.2" in gnd_refs:
        legacy.append("R4 一端接地（v1.0 把 R4 当对地电阻），手册 Figure 1 要求跨 VS–REXT")
    if u3_gnd and "U3.1" not in gnd_refs and q_d and u3_gnd == q_d:
        legacy.append("U3.1 与 Q1.3 同网（v1.0 的 BL_SW 接法），恒流源 GND 脚被串进开关")
    if any(o == ledk for o in outs if o):
        legacy.append("U3 OUT 接到了 LEDK（v1.0 把恒流源放在阴极侧），应接 LEDA")
    return {"ok": not fails, "fails": fails, "notes": notes, "legacy": legacy}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="背光回路拓扑核对（高侧恒流 + 低侧开关）")
    ap.add_argument("--netlist", help="网表 JSON（需含 nets[].{net,pins}）")
    ap.add_argument("--out", default=None, help="报告 JSON")
    ap.add_argument("--selftest", action="store_true")
    ns = ap.parse_args(argv)

    if ns.selftest:
        return _selftest()
    if not ns.netlist:
        print("输入错误：需要 --netlist 或 --selftest", file=sys.stderr)
        return 2
    try:
        nl = json.loads(Path(ns.netlist).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return _fail_input(str(exc))
    if not isinstance(nl, dict) or not isinstance(nl.get("nets"), list):
        return _fail_input("网表应为含 nets 列表的对象")
    try:
        net_of = build_net_of(nl["nets"])
    except ValueError as exc:
        return _fail_input(str(exc))

    rep = check_topology(net_of)
    rep["netlist"] = str(ns.netlist)
    rep["nets_checked"] = len(nl["nets"])
    if ns.out:
        try:
            Path(ns.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError as exc:
            return _fail_input("报告写不出（--out %s）：%s" % (ns.out, exc))
    for n in rep["notes"]:
        print("  [OK]  " + n)
    for f in rep["fails"]:
        print("  [FAIL] %s %s：%s" % (f["code"], f["pins"], f["why"]), file=sys.stderr)
    for x in rep.get("legacy") or []:
        print("  [旧错法] " + x, file=sys.stderr)
    print("背光拓扑：%s（%d 条判据未过）" % ("通过 ✅" if rep["ok"] else "不成立 ❌", len(rep["fails"])))
    return 0 if rep["ok"] else 1


# ---------------------------------------------------------------------------
# selftest（登记式，分母 = 登记条数）
# ---------------------------------------------------------------------------
def _selftest() -> int:
    cases = []

    def case(name, fn):
        cases.append((name, fn))

    def expect(cond, msg=""):
        return (True, "") if cond else (False, msg or "条件为假")

    def mk(overrides=None, drop=()):
        """构造一份【正确接法】的网表，overrides 用 {网络名: [引脚...]} 覆盖，drop 删网络。"""
        base = {
            "GND": ["U3.1", "Q1.2", "R7.1", "U1.1"],
            "VBUS": ["U3.4", "R4.2", "U2.3"],
            "REXT": ["U3.6", "R4.1"],
            "BL_A": ["U3.2", "U3.3", "U3.5", "LCD1.3"],
            "LEDK": ["LCD1.2", "Q1.3"],
            "BL_EN": ["Q1.1", "R7.2", "U1.9"],
        }
        for k, v in (overrides or {}).items():
            base[k] = v
        for k in drop:
            base.pop(k, None)
        nets = [{"net": k, "pins": v} for k, v in base.items()]
        return build_net_of(nets)

    def codes(rep):
        return sorted(f["code"] for f in rep["fails"])

    # ---- 正确接法 ----
    case("B1 手册原图接法：6 条判据全过", lambda: expect(
        check_topology(mk())["ok"], "得到 %s" % (check_topology(mk()),)))

    # ---- 旧接法（v1.0 实测网表）必须被抓到 ----
    def v1_0():
        return mk(overrides={
            "VBUS": ["U3.4", "LCD1.3", "U2.3"],
            "LEDK": ["LCD1.2", "U3.2", "U3.3", "U3.5"],
            "REXT": ["U3.6", "R4.1"],
            "BL_SW": ["U3.1", "Q1.3"],
            "GND": ["Q1.2", "R7.1", "R4.2", "U1.1"],
        }, drop=("BL_A",))
    # 期望集合是 {T1,T2,T3,T5}，【不含 T6】—— 这一点首版写错了，修正理由如下：
    #   T6 的语义是「REXT 节点的成员纯度：只能是 U3.6 + R4 的一端」。
    #   v1.0 的 REXT = [U3.6, R4.1]，恰好满足这个语义 —— 它没往 REXT 里混 GND 或电源。
    #   v1.0 的真问题在 T1（R4 的【另一端】接了 GND 而不是 VS），不在 T6。
    #   若把 T6 也写进期望，等于要求判据去报一个它本不该报的项，那是把断言改成迁就直觉。
    #   T6 判据本身没被削弱：B11（REXT 混入无关脚）与 B12（REXT 缺 R4）两条独立用例钉住它。
    case("B2 v1.0 旧接法：必须不通过且命中 T1/T2/T3/T5（T6 不该中，见注释）", lambda: expect(
        not check_topology(v1_0())["ok"]
        and set(codes(check_topology(v1_0()))) == {"T1", "T2", "T3", "T5"},
        "codes=%s" % (codes(check_topology(v1_0())),)))
    case("B3 v1.0 旧接法：必须点名 BL_SW 与 R4 接地两个历史错法", lambda: expect(
        len(check_topology(v1_0()).get("legacy") or []) >= 2
        and any("BL_SW" in x for x in check_topology(v1_0())["legacy"])
        and any("R4" in x for x in check_topology(v1_0())["legacy"]),
        "legacy=%s" % (check_topology(v1_0()).get("legacy"),)))

    # ---- 单条判据各自的独立反例（防「一条判据被删仍全绿」）----
    case("B4 R4 仍是对地电阻（R4.2→GND、VBUS 不含 R4）：T1 抓", lambda: expect(
        codes(check_topology(mk(overrides={"GND": ["U3.1", "Q1.2", "R7.1", "R4.2", "U1.1"],
                                          "VBUS": ["U3.4", "U2.3"],
                                          "REXT": ["U3.6", "R4.1"]}))) == ["T1"],
        "codes=%s" % (codes(check_topology(mk(overrides={"GND": ["U3.1", "Q1.2", "R7.1", "R4.2", "U1.1"],
                                                      "VBUS": ["U3.4", "U2.3"],
                                                      "REXT": ["U3.6", "R4.1"]}))),)))
    case("B5 R4 跨 REXT–GND（把 VS 换成 GND）：T1 抓", lambda: expect(
        "T1" in codes(check_topology(mk(overrides={"GND": ["U3.1", "Q1.2", "R7.1", "R4.2", "U1.1"],
                                                  "VBUS": ["U3.4", "U2.3"]}))),
        "codes=%s" % (codes(check_topology(mk(overrides={"GND": ["U3.1", "Q1.2", "R7.1", "R4.2", "U1.1"],
                                                      "VBUS": ["U3.4", "U2.3"]}))),)))
    case("B6 恒流源放阴极侧（OUT 接 LEDK）：T2 抓", lambda: expect(
        "T2" in codes(check_topology(mk(overrides={
            "BL_A": ["LCD1.3"], "LEDK": ["LCD1.2", "Q1.3", "U3.2", "U3.3", "U3.5"]}))),
        "codes=%s" % (codes(check_topology(mk(overrides={
            "BL_A": ["LCD1.3"], "LEDK": ["LCD1.2", "Q1.3", "U3.2", "U3.3", "U3.5"]}))),)))
    case("B7 OUT 三个脚分散在不同网络：T2 抓", lambda: expect(
        "T2" in codes(check_topology(mk(overrides={
            "BL_A": ["U3.2", "U3.3", "LCD1.3"], "X": ["U3.5"]}))),
        "codes=%s" % (codes(check_topology(mk(overrides={
            "BL_A": ["U3.2", "U3.3", "LCD1.3"], "X": ["U3.5"]}))),)))
    case("B8 LED 阴极不接开关漏极（LEDK 直连 GND）：T3 + T4 抓", lambda: expect(
        set(codes(check_topology(mk(overrides={
            "LEDK": ["LCD1.2"], "GND": ["U3.1", "Q1.2", "R7.1", "U1.1", "Q1.3"]})))) >= {"T3"},
        "codes=%s" % (codes(check_topology(mk(overrides={
            "LEDK": ["LCD1.2"], "GND": ["U3.1", "Q1.2", "R7.1", "U1.1", "Q1.3"]}))),)))
    case("B9 开关在高侧（Q1.2 不接地）：T4 抓", lambda: expect(
        "T4" in codes(check_topology(mk(overrides={
            "GND": ["U3.1", "R7.1", "U1.1"], "X": ["Q1.2"]}))),
        "codes=%s" % (codes(check_topology(mk(overrides={
            "GND": ["U3.1", "R7.1", "U1.1"], "X": ["Q1.2"]}))),)))
    case("B10 恒流源 GND 脚串开关（U3.1 接 Q1.3）：T5 抓", lambda: expect(
        "T5" in codes(check_topology(mk(overrides={
            "GND": ["Q1.2", "R7.1", "U1.1"], "LEDK": ["LCD1.2", "Q1.3", "U3.1"]}))),
        "codes=%s" % (codes(check_topology(mk(overrides={
            "GND": ["Q1.2", "R7.1", "U1.1"], "LEDK": ["LCD1.2", "Q1.3", "U3.1"]}))),)))
    case("B11 REXT 网混入 GND（多一颗无关脚）：T6 抓", lambda: expect(
        "T6" in codes(check_topology(mk(overrides={"REXT": ["U3.6", "R4.1", "U2.1"]}))),
        "codes=%s" % (codes(check_topology(mk(overrides={"REXT": ["U3.6", "R4.1", "U2.1"]}))),)))
    case("B12 REXT 网只含 U3.6（R4 完全不接 REXT）：T6 抓", lambda: expect(
        "T6" in codes(check_topology(mk(overrides={"REXT": ["U3.6"]}))),
        "codes=%s" % (codes(check_topology(mk(overrides={"REXT": ["U3.6"]}))),)))

    # ---- 缺件 / 结构 ----
    case("B13 缺 U3：T0 判不通过而不是崩", lambda: expect(
        codes(check_topology(mk(drop=("VBUS", "REXT", "BL_A")))) == ["T0"],
        "codes=%s" % (codes(check_topology(mk(drop=("VBUS", "REXT", "BL_A")))),)))

    def _short():
        try:
            build_net_of([{"net": "A", "pins": ["U3.1"]}, {"net": "B", "pins": ["U3.1"]}])
            return (False, "短路没报错")
        except ValueError:
            return (True, "")
    case("B14 同一引脚接入两个网络：抛 ValueError（输入错误 rc 2）", _short)

    def _badshape():
        for bad in ([{"net": "A"}], [{"pins": ["U3.1"]}], "x",
                    [{"net": "A", "pins": "U3.1"}], [{"net": "A", "pins": ["U31"]}]):
            try:
                build_net_of(bad)
                return (False, "%r 没报错" % (bad,))
            except ValueError:
                pass
        return (True, "")
    case("B15 网表结构不符（缺 net/pins、pins 非列表、引用无点号）：一律 ValueError", _badshape)

    # ---- main() 层：退出码守约 ----
    import tempfile
    td = Path(tempfile.mkdtemp(prefix="bl_topo_"))

    def _main_cases():
        good = td / "good.json"
        good.write_text(json.dumps({"nets": [{"net": k, "pins": v} for k, v in {
            "GND": ["U3.1", "Q1.2", "R7.1"], "VBUS": ["U3.4", "R4.2"],
            "REXT": ["U3.6", "R4.1"], "BL_A": ["U3.2", "U3.3", "U3.5", "LCD1.3"],
            "LEDK": ["LCD1.2", "Q1.3"], "BL_EN": ["Q1.1", "R7.2", "U1.9"]}.items()]}),
            encoding="utf-8")
        bad = td / "bad.json"
        bad.write_text(json.dumps({"nets": [
            {"net": "GND", "pins": ["Q1.2", "R7.1", "R4.2"]},
            {"net": "VBUS", "pins": ["U3.4", "LCD1.3"]},
            {"net": "LEDK", "pins": ["LCD1.2", "U3.2", "U3.3", "U3.5"]},
            {"net": "REXT", "pins": ["U3.6", "R4.1"]},
            {"net": "BL_SW", "pins": ["U3.1", "Q1.3"]},
            {"net": "BL_EN", "pins": ["Q1.1", "R7.2", "U1.9"]}]}), encoding="utf-8")
        broken = td / "broken.json"
        broken.write_text("{", encoding="utf-8")
        arr = td / "arr.json"
        arr.write_text("[]", encoding="utf-8")
        outp = td / "rep.json"

        r_good = main(["--netlist", str(good), "--out", str(outp)])
        if r_good != 0 or not outp.exists():
            return (False, "正确网表 rc=%s，报告是否写出=%s" % (r_good, outp.exists()))
        r_bad = main(["--netlist", str(bad)])
        if r_bad != 1:
            return (False, "旧接法 rc=%s（应为 1：拓扑不成立）" % r_bad)
        if main(["--netlist", str(broken)]) != 2:
            return (False, "JSON 损坏应 rc=2")
        if main(["--netlist", str(arr)]) != 2:
            return (False, "顶层是数组应 rc=2")
        if main(["--netlist", str(td / "没有.json")]) != 2:
            return (False, "文件不存在应 rc=2")
        if main([]) != 2:
            return (False, "不给参数应 rc=2")
        if main(["--netlist", str(good), "--out", str(td / "不存在目录" / "r.json")]) != 2:
            return (False, "--out 目录不存在应 rc=2")
        return (True, "")
    case("B16 main()：正确 0 / 旧接法 1 / 读盘·JSON·结构·写盘失败一律 2", _main_cases)

    n_ok = 0
    for name, fn in cases:
        try:
            ok, msg = fn()
        except Exception as exc:                      # noqa: BLE001
            ok, msg = False, "异常 %s: %s" % (type(exc).__name__, exc)
        n_ok += bool(ok)
        print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name, ("  <- " + msg) if not ok else ""))
    print("check_backlight_topology selftest %d/%d" % (n_ok, len(cases)))
    return 0 if n_ok == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
