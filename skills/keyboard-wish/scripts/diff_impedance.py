#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按嘉立创公布的四层叠层计算差分/单端阻抗，给出 90 Ω 差分对的线宽/线距。

为什么要有这个脚本（ECR-005 §4 第 7 步 / 审计 04 项）：
  审计要求「D+/D− 按板厂实际层叠计算 90 Ω 差分线」，此前因「缺板厂层叠参数」一直未算。
  2026-12-12 取到两份数据，结论是【必须用板厂公布值，不能用 EDA 内部的 getStackup】：
    - eda.pcb_Layer.getStackup() 返回 Dielectric1=59.449 mil(1.510mm)、Dielectric2/3=0.465 mil(0.0118mm)，
      与嘉立创公布的 JLC04161H-7628（PP 0.2104mm、芯板 1.065mm）对不上——内层间介质只有 12 μm 在物理上不成立。
      该原始输出已留证于 Temp/.../pcb_stackup_raw.json 并标注疑点，本脚本不采用。
    - 嘉立创阻抗页公布的 JLC04161H-7628（本工程 1.6mm 四层默认叠构）才是阻抗计算的依据。

公式与适用边界（IPC-2141A 工程近似，非场求解）：
  1. 外层微带线（top）：
     Z0    = (87 / sqrt(Er + 1.41)) * ln(5.98h / (0.8w + t))            单端微带
     Zdiff = 2 * Z0 * (1 - 0.48 * exp(-0.96 * s / h))                    边缘耦合差分
  2. 内层带状线（inner）：
     Z0    = (60 / sqrt(Er)) * ln(1.9 * (h1 + h2 + t) / (0.8w + t))     仅适用于对称/弱非对称带状线
     适用边界：近/远参考面介质厚度比 max(h1, h2) / min(h1, h2) <= 3.0（MAX_STRIPLINE_ASYM_RATIO）。
     当 h2/h1 > 3.0 时，近参考面主导电容，把 h1 与 h2 直接相加会严重高估等效介质厚度与阻抗——
     本脚本强制拒绝计算并返回退出码 1，须改用 2D 场求解器或板厂阻抗计算器。
  精度约 ±5~10%，最终以下单时的阻抗计算器/板厂工程确认与 TDR 实测为准。

【2026-12-13 复审证伪记录（第 64 号教训）】：
  - 此前对 JLC04161H-7628 Inner1（h1=8.1 mil，h2=41.93 mil，比值 5.18 > 3.0）误用对称带状线公式，
    算出 w=13.5 mil / s=6.5 mil → Zdiff=90.93 Ω（+1.03%），该结论已证伪并废弃。
  - 经 2D 准静态场求解独立复核（见 examples/keyboard/reviews/USB侧地与过孔复核更正_2026-12-13.md）：
    Inner1 13.5/6.5 mil（同层地净距 0.25654 mm）实际约 68.42–68.52 Ω；
    90 Ω 候选为 9/11 mil（≈89.89–90.02 Ω）或 8.5/11.5 mil（≈92.72–92.86 Ω），
    最终线宽/线距须以板厂工程复算与 TDR 为准。

用法：
  python diff_impedance.py --target 90 --layer top          # 外层（参考 Inner1）
  python diff_impedance.py --target 90 --layer inner        # 内层带状线（仅对称/弱非对称叠层允许）
  python diff_impedance.py --selftest
退出码：0 找到解；1 无解或公式不适用（需换叠层或改用 2D 场求解器）；2 输入错误。
"""
from __future__ import annotations

import argparse
import contextlib
import io
import math
import sys

MIL = 1 / 39.37007874015748
MAX_STRIPLINE_ASYM_RATIO = 3.0    # 对称带状线公式 b=h1+h2+t 的最大允许参考面非对称比

# ---- 嘉立创公布参数（来源：https://jlcpcb.com/hk/impedance/ ，2026-12-12 查证）----
STACKUPS = {
    # 1.6mm 四层默认叠构（阻抗页「1) No requirement」与「2) JLC04161H-7628」同参数）
    "JLC04161H-7628": {
        "outer_cu_mm": 0.035, "inner_cu_mm": 0.0152,
        "prepreg_mm": 0.21040, "prepreg_er": 4.4,      # 7628 介电常数 4.4（阻抗页表 1）
        "core_mm": 1.065, "core_er": 4.6,              # 磁芯介电常数 4.6（阻抗页表 3）
        "mask_over_substrate_mil": 1.2, "mask_over_trace_mil": 0.6, "mask_er": 3.8,
        # 下单页注明：0.2mm(7.87mil) 是 7628 标称厚；受控阻抗线在【外层】按 7.1mil 计、在【内层】按 8.1mil 计
        # 官方原文（https://cart.jlcpcb.com/client/template/placeOrder/impedance.html）：
        #   "Use 7.1 mil as the thickness when the controlled impedance tracks are on top/bottom,
        #    use 8.1 mil when tracks are inside."
        # 【2026-12-12 教训】内层介质厚口径必须取 h_inner_mil(8.1)，不能取 h_outer_mil(7.1)：
        #   口径由厂商按「线在哪一层」规定，不由「哪个数更好看」决定（见 selftest E8/E9）。
        # 【2026-12-13 补充】此前用对称带状线公式算出的 90.93 Ω（及 90.29 Ω）均已证伪废弃——
        #   JLC04161H-7628 内层 h2/h1=41.93/8.1=5.18 > 3.0，不适用对称公式，现由适用边界守卫拦截。
        "h_outer_mil": 7.1, "h_inner_mil": 8.1,
    },
    "JLC04161H-3313": {
        "outer_cu_mm": 0.035, "inner_cu_mm": 0.0152,
        "prepreg_mm": 0.09940, "prepreg_er": 4.1,
        "core_mm": 1.265, "core_er": 4.6,
        "mask_over_substrate_mil": 1.2, "mask_over_trace_mil": 0.6, "mask_er": 3.8,
        "h_outer_mil": 3.5, "h_inner_mil": 4.5,
    },
}
DEFAULT_STACKUP = "JLC04161H-7628"
# 嘉立创四层工艺下限：最小线宽/线隙 3.5mil（<6mil 加价 20%）。本工程取 5mil 起算，留蚀刻余量。
MIN_W_MIL, MIN_S_MIL = 3.5, 3.5
PRACTICAL_MIN_MIL = 5.0


def z0_microstrip(w, h, t, er):
    """单端微带线阻抗（mil 输入）。IPC-2141A 近似。"""
    return (87.0 / math.sqrt(er + 1.41)) * math.log(5.98 * h / (0.8 * w + t))


def zdiff_edge_coupled(w, s, h, t, er):
    """边缘耦合微带线差分阻抗（mil 输入）。IPC-2141A 近似。"""
    z0 = z0_microstrip(w, h, t, er)
    return 2.0 * z0 * (1.0 - 0.48 * math.exp(-0.96 * s / h))


def check_stripline_applicability(h1: float, h2: float, max_ratio: float = MAX_STRIPLINE_ASYM_RATIO):
    """检查对称带状线公式（b = h1 + h2 + t）的适用边界。

    返回 (ok, ratio, reason)。当 max(h1, h2) / min(h1, h2) > max_ratio 时判定不适用。
    """
    if h1 <= 0 or h2 <= 0:
        return False, float("inf"), f"参考面介质厚度必须为正（h1={h1}, h2={h2}）"
    ratio = max(h1, h2) / min(h1, h2)
    if ratio > max_ratio:
        return (
            False,
            ratio,
            f"近/远参考面厚度比 {ratio:.2f} > {max_ratio:.1f}（h1={h1:.2f}mil, h2={h2:.2f}mil），"
            f"对称带状线公式 b=h1+h2+t 不适用，请改用 2D 场求解器或板厂阻抗计算器",
        )
    return True, ratio, ""


def z0_stripline(w, h1, h2, t, er, *, max_asym_ratio=MAX_STRIPLINE_ASYM_RATIO):
    """对称/弱非对称带状线单端阻抗（mil 输入）。IPC-2141A 近似。

    注意：公式把 b = h1 + h2 + t 简单相加，仅在 max(h1, h2)/min(h1, h2) <= max_asym_ratio 时允许调用；
    强非对称叠层（如 4 层板内层 h1=8.1 / h2=41.93 mil，比值 5.18）会抛出 ValueError。
    """
    if max_asym_ratio is not None:
        ok, _ratio, reason = check_stripline_applicability(h1, h2, max_asym_ratio)
        if not ok:
            raise ValueError(reason)
    b = h1 + h2 + t
    return (60.0 / math.sqrt(er)) * math.log(1.9 * b / (0.8 * w + t))


def zdiff_stripline(w, s, h1, h2, t, er, *, max_asym_ratio=MAX_STRIPLINE_ASYM_RATIO):
    """对称/弱非对称带状线差分阻抗（mil 输入）。强非对称时抛 ValueError。"""
    z0 = z0_stripline(w, h1, h2, t, er, max_asym_ratio=max_asym_ratio)
    return 2.0 * z0 * (1.0 - 0.347 * math.exp(-2.9 * s / (h1 + h2)))


def solve(
    target,
    layer,
    stackup_name=DEFAULT_STACKUP,
    w_lo=MIN_W_MIL,
    w_hi=30.0,
    step=0.01,
    max_asym_ratio=MAX_STRIPLINE_ASYM_RATIO,
):
    """在给定线宽范围内搜索使 Zdiff=target 的线距。返回候选列表（按线宽升序）。

    内层带状线分支会先检查参考面非对称比：若 max(h1, h2)/min(h1, h2) > max_asym_ratio，
    拒绝套用对称公式并返回空列表 []。
    """
    sp = STACKUPS[stackup_name]
    t = sp["outer_cu_mm"] / MIL if layer == "top" else sp["inner_cu_mm"] / MIL
    er = sp["prepreg_er"] if layer == "top" else sp["core_er"]
    if layer == "top":
        h = sp["h_outer_mil"]
        fn = lambda w, s: zdiff_edge_coupled(w, s, h, t, er)
    else:
        h1 = sp["h_inner_mil"]
        h2 = sp["core_mm"] / MIL
        if max_asym_ratio is not None:
            ok, _ratio, _reason = check_stripline_applicability(h1, h2, max_asym_ratio)
            if not ok:
                return []
        fn = lambda w, s: zdiff_stripline(w, s, h1, h2, t, er, max_asym_ratio=max_asym_ratio)
    out = []
    w = w_lo
    while w <= w_hi:
        lo, hi = MIN_S_MIL, 60.0
        z_lo, z_hi = fn(w, lo), fn(w, hi)
        if (z_lo - target) * (z_hi - target) > 0:
            w += step
            continue
        for _ in range(80):                       # 二分
            mid = (lo + hi) / 2
            z = fn(w, mid)
            if (z - target) * (z_lo - target) > 0:
                lo, z_lo = mid, z
            else:
                hi = mid
        s = (lo + hi) / 2
        z0_val = (
            z0_microstrip(w, h, t, er)
            if layer == "top"
            else z0_stripline(w, h1, h2, t, er, max_asym_ratio=max_asym_ratio)
        )
        out.append({"w_mil": round(w, 2), "s_mil": round(s, 2),
                    "zdiff": round(fn(w, s), 2), "z0": round(z0_val, 2)})
        w += step
    return out


def selftest() -> int:
    """正例 + 反向变异。"""
    cases = []

    def chk(name, cond, detail=""):
        cases.append((name, cond, detail))

    # 正例：IPC 公式在已知点上应自洽
    z = z0_microstrip(10.0, 7.1, 1.378, 4.4)
    chk("E1 单端微带 10mil/7.1mil/Er4.4 落在 40-70Ω", 40 <= z <= 70, f"Z0={z:.2f}Ω")
    # E2：7628 的 PP 厚 0.2104mm（3313 只有 0.0994mm），介质越厚阻抗越高 →
    #   5/5mil 在 7628 外层必然【高于】90Ω，需更宽的线才降得下来。
    #   教训（2026-12-12）：初版把「5mil 间距/5.17mil 线宽 = 90Ω」这条 JLC2313/3313 结构的经验值
    #   直接当期望写进测试，实测 112.74Ω 判失败——错的是期望，不是公式。已改为按物理方向断言。
    zd = zdiff_edge_coupled(5.0, 5.0, 7.1, 1.378, 4.4)
    chk("E2 7628 外层 5/5mil 高于 90Ω（PP 较厚，需更宽线）", zd > 90, f"Zdiff={zd:.2f}Ω")
    # 耦合越强（线距越小）阻抗越低
    za, zb = zdiff_edge_coupled(5.0, 4.0, 7.1, 1.378, 4.4), zdiff_edge_coupled(5.0, 8.0, 7.1, 1.378, 4.4)
    chk("E3 线距越小阻抗越低（耦合更强）", za < zb, f"s=4→{za:.1f}Ω, s=8→{zb:.1f}Ω")
    # 线越宽阻抗越低
    za, zb = zdiff_edge_coupled(4.0, 5.0, 7.1, 1.378, 4.4), zdiff_edge_coupled(8.0, 5.0, 7.1, 1.378, 4.4)
    chk("E4 线越宽阻抗越低", za > zb, f"w=4→{za:.1f}Ω, w=8→{zb:.1f}Ω")
    # 求解器对 90Ω 确实收敛
    sols = solve(90.0, "top")
    chk("E5 外层 90Ω 有解且收敛", bool(sols) and all(abs(x["zdiff"] - 90) < 0.5 for x in sols),
        f"{len(sols)} 个候选")
    # 变异：把 7628 换成 3313（PP 更薄）→ 同样线宽下阻抗更低，90Ω 需要更窄的线
    s7628 = solve(90.0, "top", "JLC04161H-7628")
    s3313 = solve(90.0, "top", "JLC04161H-3313")
    if s7628 and s3313:
        w7628 = min(x["w_mil"] for x in s7628)
        w3313 = min(x["w_mil"] for x in s3313)
        chk("E6 变异 3313 叠层 90Ω 需更窄线（PP 更薄）", w3313 < w7628,
            f"7628 最窄 {w7628}mil vs 3313 最窄 {w3313}mil")
    else:
        chk("E6 变异 3313 叠层 90Ω 需更窄线（PP 更薄）", False, "某叠层无解")
    # E7–E9：在对称/弱非对称临时叠层上验证内层物理方向与字段口径守卫
    #   （真实 JLC04161H-7628 的 h2/h1=5.18 > 3.0 会被 E10 适用边界守卫拒绝，故此处临时把 core_mm 设为 0.30mm≈11.81mil）
    sp = STACKUPS[DEFAULT_STACKUP]
    t_in, er_in = sp["inner_cu_mm"] / MIL, sp["core_er"]
    keep_all = (sp["core_mm"], sp["h_inner_mil"], sp["h_outer_mil"])
    sp["core_mm"] = 0.30   # h2 ≈ 11.81 mil，与 h1=8.1 mil 之比 1.46 <= 3.0（合法弱非对称）
    try:
        h2_sym = sp["core_mm"] / MIL
        sin = solve(90.0, "inner")
        # E7：带状线介质总厚 b = h1+h2 = 19.91 mil（大于外层 h=7.1 mil），但同时有双参考面，
        #   检验的是合法弱非对称叠层下求解器能收敛到 90Ω
        chk("E7 弱非对称内层（h2/h1=1.46≤3）90Ω 有解且收敛",
            bool(sin) and all(abs(x["zdiff"] - 90.0) < 0.5 for x in sin),
            f"{len(sin)} 个候选" if sin else "无解")
        if sin:
            cand = min((x for x in sin if x["s_mil"] >= PRACTICAL_MIN_MIL), key=lambda v: v["w_mil"], default=sin[0])
            w_c, s_c = cand["w_mil"], cand["s_mil"]
            z_ok = zdiff_stripline(w_c, s_c, sp["h_inner_mil"], h2_sym, t_in, er_in)
            chk("E8 内层 solve 用 h_inner_mil（反代复算回到 90Ω）", abs(z_ok - 90.0) < 0.5,
                f"w={w_c}/s={s_c} 复算 {z_ok:.2f}Ω")
            # E9 反向变异（运行时字段守卫，哨兵法）：h_inner=12.0 vs h_outer=6.0（均满足与 h2=11.81 的非对称比 <=3）
            sp["h_inner_mil"], sp["h_outer_mil"] = 12.0, 6.0
            sent = solve(90.0, "inner")
            if sent:
                c2 = sent[0]
                z_sent_in = zdiff_stripline(c2["w_mil"], c2["s_mil"], 12.0, h2_sym, t_in, er_in)
                z_sent_out = zdiff_stripline(c2["w_mil"], c2["s_mil"], 6.0, h2_sym, t_in, er_in)
                chk("E9 变异 内层误取 h_outer_mil 会被哨兵守卫抓住（solve 实际取 h_inner_mil）",
                    abs(z_sent_in - 90.0) < 0.5 and abs(z_sent_out - 90.0) > 1.0,
                    f"哨兵 w={c2['w_mil']}/s={c2['s_mil']}：按 h_inner 复算 {z_sent_in:.2f}Ω / 按 h_outer 复算 {z_sent_out:.2f}Ω")
            else:
                chk("E9 变异 内层误取 h_outer_mil 会被哨兵守卫抓住（solve 实际取 h_inner_mil）", False, "哨兵下无解")
        else:
            chk("E8 内层 solve 用 h_inner_mil（反代复算回到 90Ω）", False, "内层无解")
            chk("E9 变异 内层误取 h_outer_mil 会被哨兵守卫抓住（solve 实际取 h_inner_mil）", False, "内层无解")
    finally:
        sp["core_mm"], sp["h_inner_mil"], sp["h_outer_mil"] = keep_all

    # E10–E13：公式适用边界守卫（2026-12-13 第 64 号教训：对称带状线公式禁止用于 h2/h1 > 3.0）
    s7628_in = solve(90.0, "inner", "JLC04161H-7628")
    s3313_in = solve(90.0, "inner", "JLC04161H-3313")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc_inner = main(["--target", "90", "--layer", "inner", "--stackup", "JLC04161H-7628"])
    direct_raised = False
    try:
        z0_stripline(13.5, sp["h_inner_mil"], sp["core_mm"] / MIL, t_in, er_in)
    except ValueError:
        direct_raised = True
    chk("E10 正例 真实 7628(比 5.18)/3313(比 11.07) 内层必须被适用边界守卫拒绝（rc=1）",
        (not s7628_in) and (not s3313_in) and rc_inner == 1 and direct_raised and ("不适用" in buf.getvalue()),
        f"7628_len={len(s7628_in)}, 3313_len={len(s3313_in)}, rc={rc_inner}, direct_ValueError={direct_raised}")

    # E11 反向变异：把真实 7628 的 core_mm 临时改小使 h2/h1 <= 3 → 必须放行（证明不是写死拒绝所有内层）
    keep_core = sp["core_mm"]
    sp["core_mm"] = 0.45   # h2 ≈ 17.72 mil，ratio = 2.19 <= 3.0
    try:
        buf_ok = io.StringIO()
        with contextlib.redirect_stdout(buf_ok):
            rc_sym = main(["--target", "90", "--layer", "inner", "--stackup", "JLC04161H-7628"])
        chk("E11 反向变异 core_mm=0.45mm(比 2.19≤3) 内层应放行并返回 rc=0",
            rc_sym == 0, f"rc={rc_sym}")
    finally:
        sp["core_mm"] = keep_core

    # E12 反向变异（守卫失效对照）：放宽 max_asym_ratio=10.0 后真实 7628 会放出假解（复现 90.93Ω 假结论），
    #   证明 E10 是适用边界守卫真实拦截，而非无解巧合
    s_bypass = solve(90.0, "inner", "JLC04161H-7628", max_asym_ratio=10.0)
    z_fake = zdiff_stripline(13.5, 6.5, sp["h_inner_mil"], sp["core_mm"] / MIL, t_in, er_in, max_asym_ratio=10.0)
    chk("E12 反向变异 拆除守卫(max_asym_ratio=10)会放出假解并复现 90.93Ω 误算",
        bool(s_bypass) and abs(z_fake - 90.93) < 0.2,
        f"拆除守卫候选={len(s_bypass)}，13.5/6.5 误算={z_fake:.2f}Ω（2D 真实约 68.4Ω）")

    # E13 阈值边界：恰好 3.0 放行，3.01 拒绝，非正数拒绝
    ok_at, _, _ = check_stripline_applicability(8.0, 24.0)
    ok_over, _, _ = check_stripline_applicability(8.0, 24.08)
    ok_zero, _, _ = check_stripline_applicability(0.0, 10.0)
    chk("E13 阈值边界 ratio=3.0 放行 / 3.01 拒绝 / h1<=0 拒绝",
        ok_at and (not ok_over) and (not ok_zero),
        f"3.0→{ok_at}, 3.01→{ok_over}, 0→{ok_zero}")

    ok = True
    for name, cond, detail in cases:
        print(("  ✓ " if cond else "  ✗ ") + name + (" → " + detail if detail else ""))
        ok = ok and cond
    print(f"selftest {'全部通过' if ok else '有失败'}（{len(cases)} 例）")
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", type=float, default=90.0)
    ap.add_argument("--layer", choices=("top", "inner"), default="top")
    ap.add_argument("--stackup", default=DEFAULT_STACKUP, choices=sorted(STACKUPS))
    ap.add_argument("--selftest", action="store_true")
    ns = ap.parse_args(argv)
    if ns.selftest:
        return selftest()
    sp = STACKUPS[ns.stackup]
    print(f"叠层 {ns.stackup}（嘉立创公布值）")
    print(f"  外层铜 {sp['outer_cu_mm']}mm | PP {sp['prepreg_mm']}mm Er={sp['prepreg_er']} | "
          f"芯板 {sp['core_mm']}mm Er={sp['core_er']} | 阻焊 Er={sp['mask_er']}")
    print(f"  受控阻抗线介质厚：外层 {sp['h_outer_mil']}mil / 内层 {sp['h_inner_mil']}mil（下单页注明值）")
    print(f"目标 {ns.target} Ω，{'外层微带（参考 Inner1）' if ns.layer == 'top' else '内层带状线'}：")
    if ns.layer == "inner":
        ok_app, _ratio, reason = check_stripline_applicability(sp["h_inner_mil"], sp["core_mm"] / MIL)
        if not ok_app:
            print(f"  ✗ 拒绝计算：{reason}")
            return 1
    sols = solve(ns.target, ns.layer, ns.stackup)
    if not sols:
        print("  ✗ 在 3.5–30 mil 线宽内无解（需换叠层）")
        return 1
    print(f"  {'线宽(mil)':>10} {'线距(mil)':>10} {'Zdiff(Ω)':>10} {'Z0(Ω)':>8}  工艺")
    for x in sols:
        if x["w_mil"] in (round(v, 2) for v in (5.0, 5.5, 6.0, 6.5, 7.0, 8.0, 10.0)) or abs(x["w_mil"] - round(x["w_mil"])) < 1e-9:
            flag = "✓ 不加价" if x["w_mil"] >= 6.0 and x["s_mil"] >= 6.0 else ("加价 20%" if x["w_mil"] < 6.0 or x["s_mil"] < 6.0 else "")
            print(f"  {x['w_mil']:>10.2f} {x['s_mil']:>10.2f} {x['zdiff']:>10.2f} {x['z0']:>8.2f}  {flag}")
    best = [x for x in sols if x["w_mil"] >= PRACTICAL_MIN_MIL and x["s_mil"] >= PRACTICAL_MIN_MIL]
    if best:
        b = min(best, key=lambda v: v["w_mil"])
        print(f"\n  推荐：线宽 {b['w_mil']} mil / 线距 {b['s_mil']} mil → Zdiff {b['zdiff']} Ω"
              f"（≥{PRACTICAL_MIN_MIL}mil，工艺余量最好）")
    else:
        print(f"\n  ⚠ 无 ≥{PRACTICAL_MIN_MIL}mil 的解：最小解 w={sols[0]['w_mil']} s={sols[0]['s_mil']}")
    print("\n  ⚠ IPC-2141A 工程近似（±5~10%）。定版前须用嘉立创阻抗计算器复核，"
          "并在下单时勾选阻抗管控，以 TDR 实测为准。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
