#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MX 轴：从库封装的两引脚反推轴心，算出每颗键的 3 个补孔位置（PCB 坐标，mil）。

为什么需要它：
  键帽中心 = 轴心 = 中心定位孔，不是封装原点。19.05mm 键距对齐的是轴心。
  库封装 SW-TH_MX1A-11NW 只有 2 个引脚孔；5 针 MX 还需要中心定位孔 Ø4.0 + 两固定脚孔 Ø1.7（均 NPTH）。

方法（两圆交点 + 物理判据，不抄带符号的常数）：
  KiCad 官方 MX 封装（4 个封装一致，ai03 交叉验证）：引脚相对轴心
    pin1 = (+2.54, -5.08)，pin2 = (-3.81, -2.54)   → 轴心到 pin1 = 5.680、到 pin2 = 4.579（物理常数）
  以库封装的 pad1、pad2 为圆心，5.680 / 4.579 为半径作两圆，交点即轴心候选（两个解）。
  两个解对应「pin1/pad1 对应」与「pin1/pad2 对调」两种配对；用物理事实选解：
    MX 轴的【固定脚与引脚分居轴心两侧】（固定脚孔相对轴心 (±5.08, 0)，与引脚同一直线法向的另一边）。
    取「轴心到两引脚中点的向量」与「轴心到固定脚中点的向量」方向相反的那个解。
  实测：解 = (-0.635, +3.810)，与 轴体选型记录 §4.2 一致。
  —— 我第一版用「pad1↔pin2 对调 + y 镜像」手推，得到 (+0.634, -3.809)（关于原点点对称的错解），
     被两引脚反推不一致的断言拦住；第二版按距离作圆才定下来。这类带旋转/镜像的坐标变换不要心算。

用法：
  python mx_axis.py --comps pcb_comps.json --out mx_axis.json
  pcb_comps.json = read_pcb.py 的输出（每颗器件的焊盘绝对坐标、封装名、旋转）
退出码：0 通过；1 几何不自洽。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

MIL = 0.0254  # mm per mil
# KiCad MX：引脚相对轴心（mm）。只用它算距离（物理常数），不用它算方向
KICAD_PIN1 = (2.54, -5.08)
KICAD_PIN2 = (-3.81, -2.54)
D1 = math.hypot(*KICAD_PIN1)   # 轴心→pin1 = 5.680
D2 = math.hypot(*KICAD_PIN2)   # 轴心→pin2 = 4.579
# 固定脚相对轴心 (±5.08, 0)，中心孔 (0,0)（KiCad，y 向下为正）
KICAD_HOLES = {"center": ((0.0, 0.0), 4.0), "fixA": ((5.08, 0.0), 1.7), "fixB": ((-5.08, 0.0), 1.7)}


def _rot(x, y, deg):
    r = math.radians(deg)
    return x * math.cos(r) - y * math.sin(r), x * math.sin(r) + y * math.cos(r)


# 库封装 SW-TH_MX1A-11NW 的焊盘常量（mm，相对封装原点，y 向上）。
# 用途：校验传入的确实是这个封装、pad1/pad2 没有对调。
# 为什么不能用几何判据区分对调：对调 pad1/pad2 等价于绕引脚中点点对称，两个候选解在那种变换下互换，
# 任何只看「两引脚 + 轴心」的判据都分不开（实测：叉积判据在对调后同样翻转）。
# 唯一可靠的依据是封装本身——pad1 的位置是封装常量，不是几何推论。
LIB_PAD1 = (-3.175, -1.27)
LIB_PAD2 = (3.175, 1.27)
LIB_TOL = 0.05


def solve_axis(p1, p2):
    """p1/p2 = 库封装 pad 1/2 相对封装原点（mm，y 向上）。返回轴心相对封装原点（mm）。
    先校验封装身份（pad1/pad2 位置 = 库封装常量），再做两圆交点。"""
    if abs(p1[0] - LIB_PAD1[0]) > LIB_TOL or abs(p1[1] - LIB_PAD1[1]) > LIB_TOL \
            or abs(p2[0] - LIB_PAD2[0]) > LIB_TOL or abs(p2[1] - LIB_PAD2[1]) > LIB_TOL:
        raise ValueError(f"焊盘位置 ({p1[0]:+.3f},{p1[1]:+.3f})/({p2[0]:+.3f},{p2[1]:+.3f}) 不是 SW-TH_MX1A-11NW 的 "
                         f"pad1{LIB_PAD1}/pad2{LIB_PAD2}（±{LIB_TOL}）：封装被换了，或 pad1/pad2 对调")
    D = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
    if abs(D - math.hypot(KICAD_PIN1[0] - KICAD_PIN2[0], KICAD_PIN1[1] - KICAD_PIN2[1])) > 0.05:
        raise ValueError(f"库封装两引脚间距 {D:.3f} 与 KiCad MX 6.350 不符")
    a = (D1 ** 2 - D2 ** 2 + D ** 2) / (2 * D)
    h2 = D1 ** 2 - a ** 2
    if h2 < 0:
        raise ValueError("两圆不相交：引脚位置与 MX 物理尺寸不符")
    h = math.sqrt(h2)
    ux, uy = (p2[0] - p1[0]) / D, (p2[1] - p1[1]) / D
    xm, ym = p1[0] + a * ux, p1[1] + a * uy
    cands = [(xm + h * uy, ym - h * ux), (xm - h * uy, ym + h * ux)]

    # 选解：两个候选解关于引脚连线对称。封装身份已由上面的常量校验保证（pad1/pad2 未对调），
    # 所以直接用 KiCad 的手性定解：KiCad（y 向下）里 (pin1→pin2)×(pin1→轴心) = -25.806；
    # 库坐标是 KiCad 的 y 镜像 → 符号翻转为 +25.806。这是常量间的运算，不是心算。
    kmid = ((KICAD_PIN1[0] + KICAD_PIN2[0]) / 2, (KICAD_PIN1[1] + KICAD_PIN2[1]) / 2)
    want_cross = -((KICAD_PIN2[0] - KICAD_PIN1[0]) * (0 - KICAD_PIN1[1]) - (KICAD_PIN2[1] - KICAD_PIN1[1]) * (0 - KICAD_PIN1[0]))
    best = None
    for c in cands:
        cross = (p2[0] - p1[0]) * (c[1] - p1[1]) - (p2[1] - p1[1]) * (c[0] - p1[0])
        if abs(cross - want_cross) < 0.05:
            if best is not None:
                raise ValueError("两个候选解都满足判据，无法唯一确定轴心")
            best = c
    if best is None:
        raise ValueError(f"没有候选解满足手性判据（期望叉积 {want_cross:.3f}）：{cands}")
    return best


def holes_abs(comp, axis_off_mm, rot_deg):
    """3 个 NPTH 的 PCB 绝对坐标（mil）。KiCad 孔位相对轴心（y 向下为正）→ 翻 y → 按封装旋转 → 加旋转后的轴心偏移。"""
    ax, ay = _rot(axis_off_mm[0], axis_off_mm[1], rot_deg)
    out = {}
    for k, ((hx, hy), drill) in KICAD_HOLES.items():
        rx, ry = _rot(hx, -hy, rot_deg)
        out[k] = {"x": comp["x"] + (ax + rx) / MIL, "y": comp["y"] + (ay + ry) / MIL,
                  "drill_mm": drill, "plated": False}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--comps", required=True, help="read_pcb.py 输出")
    ap.add_argument("--out", default=None)
    ap.add_argument("--switch-prefix", default="SW", help="按键 designator 前缀")
    ns = ap.parse_args(argv)

    comps = json.loads(Path(ns.comps).read_text(encoding="utf-8"))
    sws = [c for c in comps if c["d"].startswith(ns.switch_prefix)]
    if not sws:
        print("没有前缀为", ns.switch_prefix, "的器件", file=sys.stderr); return 1

    c0 = sws[0]
    pads = {p["n"]: p for p in c0["pads"]}
    p1 = ((pads["1"]["x"] - c0["x"]) * MIL, (pads["1"]["y"] - c0["y"]) * MIL)
    p2 = ((pads["2"]["x"] - c0["x"]) * MIL, (pads["2"]["y"] - c0["y"]) * MIL)
    try:
        axis_mm = solve_axis(p1, p2)
    except ValueError as e:
        print("几何不自洽：", e, file=sys.stderr); return 1
    print(f"封装 {c0['fp']}：pad1 {p1[0]:+.3f},{p1[1]:+.3f}  pad2 {p2[0]:+.3f},{p2[1]:+.3f} (mm, 相对原点)")
    print(f"轴心相对封装原点：({axis_mm[0]:+.3f}, {axis_mm[1]:+.3f}) mm  ← 19.05 栅格对齐这个点")
    for k in ("center", "fixA", "fixB"):
        print(f"  轴心→{k} 距离 {math.hypot(*KICAD_HOLES[k][0]):.3f} mm")

    rows = []
    for c in sws:
        ax, ay = _rot(axis_mm[0], axis_mm[1], c.get("rot", 0))
        rows.append({"d": c["d"], "x": c["x"], "y": c["y"], "rot": c.get("rot", 0),
                     "axis_mil": {"x": c["x"] + ax / MIL, "y": c["y"] + ay / MIL},
                     "holes_mil": holes_abs(c, axis_mm, c.get("rot", 0))})
    if ns.out:
        Path(ns.out).write_text(json.dumps({"axis_offset_mm": list(axis_mm), "switches": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{len(rows)} 颗按键 → {ns.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
