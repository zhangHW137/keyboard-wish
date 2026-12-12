#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ECR-005 §4 第 7 步：USB 串阻 R2/R3 布局检查器（方案 A4 水平并排）。

为什么要有这个脚本（教训，2026-12-12）：
  方案 A（竖放成对）用【焊盘包围盒】算间距得「R2↔R3 = 1.00 mm ✓」，实际 R0805 库 bodyBBox 是
  ±72.336 × ±39.106 mil（宽 3.67mm），按真实本体算只有 0.46 mm ✗ 不满足 DFM_SMD_GAP 1.0mm。
  → **间距判定必须用真实 bodyBBox，不能用焊盘框**。本脚本只认 footprint_bodies.json 的 body_mm。
  另一条教训：竖放时 R3 的 J1 侧焊盘被 R2 本体正上方遮挡、R2 的 MCU 侧焊盘被 R3 本体正下方遮挡，
  交换上下顺序也消不掉——「成对」不等于「可布线」。用户改 A4（水平并排）。

A4 推导（全部由常量推出，不手抄坐标）：
  右颗（R3，靠 U1 右列）中心 x = 板宽 − 本体距板边 − 本体半宽
  左颗（R2）中心 x       = 右颗 x − (2×本体半宽 + 贴片间距)
  y                      = U1 顶排焊盘上缘 + 大件间隙 + 本体半高

断言（每条都对应一个可变异项）：
  L1  本体距板边 ≥ DFM_BODY_TO_EDGE_MM
  L2  两颗本体间距 ≥ DFM_SMD_GAP_MM
  L3  两颗本体距 U1 本体 ≥ BIG_GAP_MM
  L4  两颗焊盘下缘距 U1 顶排焊盘上缘 ≥ DFM_SMD_GAP_MM
  L5  不侵入天线净空区
  L6  与板上其余全部器件本体间距 ≥ DFM_SMD_GAP_MM
  L7  走线通道 A：R2.pad2 右缘 ↔ R3.pad1 左缘 ≥ 走线宽 + 2×铜间距
  L8  走线通道 B：R3 两焊盘之间 ≥ 走线宽 + 2×铜间距
  L9  MCU 侧焊盘朝向 U1（右焊盘 = *_MCU 网络）——rot 错则判失败
  L10 与外壳压条 / 板底支撑 / 顶壳 relief 区不冲突
  L11 到 U1.13 / U1.14 的距离 ≤ 目标值（布局选型目标，非硬门禁；超出只报 WARN）
  L12 两颗到 U1 的距离差 ≤ 目标值（布局选型目标，非硬门禁；超出只报 WARN）

用法：
  python usb_pair_layout_check.py --comps pcb_comps.json --place pcb_place.json \
         --bodies footprint_bodies.json --enclosure enclosure_plan.json --out usb_pair_report.json
  python usb_pair_layout_check.py --selftest        # 正例 + 反向变异
退出码：0 全部硬断言通过；1 有硬断言失败；2 输入错误。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from pcb_layout import (BIG_GAP_MM, DFM_BODY_TO_EDGE_MM, DFM_SMD_GAP_MM, MIL,  # noqa: E402
                        _pad_abs_at, _pad_bbox_abs_at, rot_bbox)

TRACE_W = 10.0      # mil，主干线宽（与 pcb_route.py TRACE_W 一致）
CLEAR = 6.0         # mil，铜-铜间距（与 pcb_route.py CLEAR 一致）
TARGET_DIST_MM = 8.0     # L11：到 U1 USB 焊盘的布局选型目标（审计：距离指标不作硬门禁）
TARGET_BALANCE_MM = 2.0  # L12：两颗距离差的布局选型目标
USB_PAIR = ("R2", "R3")
MCU_PAD = {"R2": ("USB_DP_MCU", "U1", "14"), "R3": ("USB_DN_MCU", "U1", "13")}
J1_PAD = {"R2": "USB_DP", "R3": "USB_DN"}


def _rect_gap(a, b):
    """两个轴对齐矩形 (minX,minY,maxX,maxY) 的间距（mil，相交为负）。"""
    return max(a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3])


def derive_a4(comps, bodies, board_w_mil):
    """由常量推导 A4 位置。返回 ({R2:[x,y,rot], R3:[x,y,rot]}, 推导说明列表)。"""
    by = {c["d"]: c for c in comps}
    W = board_w_mil[0] if isinstance(board_w_mil, (list, tuple)) else board_w_mil
    body = bodies["by_fp"][by["R2"]["fp"]]["body_mm"]
    bx, by_h = (body[2] - body[0]) / 2 / MIL, (body[3] - body[1]) / 2 / MIL
    u1_top = max(_pad_bbox_abs_at(by["U1"], p, by["U1"])[3] for p in by["U1"]["pads"])
    xr = W - DFM_BODY_TO_EDGE_MM / MIL - bx
    xl = xr - (2 * bx + DFM_SMD_GAP_MM / MIL)
    y = math.ceil((u1_top + BIG_GAP_MM / MIL + by_h) / 10.0) * 10.0
    notes = [
        f"R0805 bodyBBox 半宽 {bx:.3f} mil / 半高 {by_h:.3f} mil（footprint_bodies.json by_fp）",
        f"右颗 x = 板宽 {W:.1f} − 本体距板边 {DFM_BODY_TO_EDGE_MM / MIL:.2f} − 半宽 {bx:.3f} = {xr:.2f}",
        f"左颗 x = {xr:.2f} − (2×{bx:.3f} + 贴片间距 {DFM_SMD_GAP_MM / MIL:.2f}) = {xl:.2f}",
        f"y = U1 顶排焊盘上缘 {u1_top:.2f} + 大件间隙 {BIG_GAP_MM / MIL:.2f} + 半高 {by_h:.3f} → 向上取 10mil 栅格 = {y:.1f}",
    ]
    return {"R2": [xl, y, 0], "R3": [xr, y, 0]}, notes


def check(comps, bodies, meta, enclosure, target):
    """按 target 位置跑全部断言。返回 (issues 硬失败, warns 目标超限, info 证据)。"""
    by = {c["d"]: c for c in comps}
    W, H = meta["board_mil"]
    keepout = meta.get("antenna_keepout_mil")
    issues, warns, info = [], [], []

    body_rel = {d: [v / MIL for v in bodies["by_fp"][by[d]["fp"]]["body_mm"]] for d in USB_PAIR}
    pl = {d: {"x": target[d][0], "y": target[d][1], "rot": target[d][2]} for d in USB_PAIR}

    def _abs_bbox(cx, cy, rel, rot):
        """相对包围盒 → 绝对轴对齐包围盒。x 分量加 cx、y 分量加 cy（不可都加 cx）。"""
        rb = rot_bbox(rel, rot)
        return [cx + rb[0], cy + rb[1], cx + rb[2], cy + rb[3]]

    bbox = {d: _abs_bbox(pl[d]["x"], pl[d]["y"], body_rel[d], pl[d]["rot"]) for d in USB_PAIR}
    pads = {d: [p for p in by[d]["pads"]] for d in USB_PAIR}

    # L1 本体距板边
    for d in USB_PAIR:
        b = bbox[d]
        for edge, v in (("左", b[0]), ("右", W - b[2]), ("下", b[1]), ("上", H - b[3])):
            if v * MIL < DFM_BODY_TO_EDGE_MM - 0.01:
                issues.append(f"L1 {d} 本体距{edge}边 {v * MIL:.2f}mm < {DFM_BODY_TO_EDGE_MM}mm")
        info.append(f"L1 {d} 本体 x[{b[0] * MIL:.2f},{b[2] * MIL:.2f}] y[{b[1] * MIL:.2f},{b[3] * MIL:.2f}] mm，"
                    f"距右板边 {(W - b[2]) * MIL:.2f}mm")

    # L2 两颗本体间距
    g = _rect_gap(bbox["R2"], bbox["R3"]) * MIL
    info.append(f"L2 R2↔R3 本体间距 {g:.3f}mm（按真实 bodyBBox，不是焊盘框）")
    if g < DFM_SMD_GAP_MM - 1e-6:
        issues.append(f"L2 R2↔R3 本体间距 {g:.3f}mm < {DFM_SMD_GAP_MM}mm")

    # L3 两颗本体距 U1 本体
    u1_body = [v / MIL for v in bodies["by_fp"][by["U1"]["fp"]]["body_mm"]]
    u1_bbox = _abs_bbox(by["U1"]["x"], by["U1"]["y"], u1_body, by["U1"]["rot"])
    for d in USB_PAIR:
        g = _rect_gap(bbox[d], u1_bbox) * MIL
        info.append(f"L3 {d} 本体距 U1 本体 {g:.3f}mm")
        if g < BIG_GAP_MM - 1e-6:
            issues.append(f"L3 {d} 本体距 U1 本体 {g:.3f}mm < {BIG_GAP_MM}mm")

    # L4 两颗焊盘下缘距 U1 顶排焊盘上缘
    u1_pad_top = max(_pad_bbox_abs_at(by["U1"], p, by["U1"])[3] for p in by["U1"]["pads"])
    for d in USB_PAIR:
        low = min(_pad_bbox_abs_at(by[d], p, pl[d])[1] for p in pads[d])
        g = (low - u1_pad_top) * MIL
        info.append(f"L4 {d} 焊盘下缘 y={low * MIL:.2f}mm 距 U1 顶排焊盘上缘 {u1_pad_top * MIL:.2f}mm 净缝 {g:.3f}mm")
        if g < DFM_SMD_GAP_MM - 1e-6:
            issues.append(f"L4 {d} 焊盘距 U1 顶排焊盘 {g:.3f}mm < {DFM_SMD_GAP_MM}mm")

    # L5 天线净空区
    if keepout:
        for d in USB_PAIR:
            if bbox[d][0] < keepout[2] and keepout[0] < bbox[d][2] and bbox[d][1] < keepout[3] and keepout[1] < bbox[d][3]:
                issues.append(f"L5 {d} 侵入天线净空区 {keepout}")

    # L6 与其余全部器件本体间距
    others = {c["d"]: c for c in comps if c["d"] not in USB_PAIR}
    worst = None
    for d in USB_PAIR:
        for o, c in others.items():
            fb = (bodies.get("by_fp") or {}).get(c.get("fp") or "")
            if fb:
                rb = [v / MIL for v in fb["body_mm"]]
                ob = _abs_bbox(c["x"], c["y"], rb, c["rot"])
            else:
                pb = [_pad_bbox_abs_at(c, p, c) for p in c["pads"]]
                ob = [min(b[0] for b in pb), min(b[1] for b in pb), max(b[2] for b in pb), max(b[3] for b in pb)]
            g = _rect_gap(bbox[d], ob) * MIL
            if worst is None or g < worst[2]:
                worst = (d, o, g)
            if g < DFM_SMD_GAP_MM - 1e-6:
                issues.append(f"L6 {d} 与 {o} 间距 {g:.3f}mm < {DFM_SMD_GAP_MM}mm")
    if worst:
        info.append(f"L6 最近邻：{worst[0]}↔{worst[1]} {worst[2]:.3f}mm")

    # L7 / L8 走线通道（决定「走线不遮挡」是否成立）
    def _pb(d, net):
        for p in pads[d]:
            if (p.get("net") or "") == net:
                return _pad_bbox_abs_at(by[d], p, pl[d])
        return None
    need = TRACE_W + 2 * CLEAR
    r2_mcu, r3_j1 = _pb("R2", "USB_DP_MCU"), _pb("R3", "USB_DN")
    r3_mcu = _pb("R3", "USB_DN_MCU")
    if r2_mcu and r3_j1:
        ga = r3_j1[0] - r2_mcu[2]
        info.append(f"L7 通道A R2.pad2 右缘 → R3.pad1 左缘 {ga:.2f} mil（需 ≥ {need:.0f}）")
        if ga < need:
            issues.append(f"L7 通道A {ga:.2f} mil < {need:.0f} mil（走线宽 {TRACE_W} + 2×间距 {CLEAR}）")
    if r3_j1 and r3_mcu:
        gb = r3_mcu[0] - r3_j1[2]
        info.append(f"L8 通道B R3 两焊盘之间 {gb:.2f} mil（需 ≥ {need:.0f}）")
        if gb < need:
            issues.append(f"L8 通道B {gb:.2f} mil < {need:.0f} mil")

    # L9 MCU 侧焊盘必须在右（朝 U1 右列），J1 侧焊盘必须在左
    for d in USB_PAIR:
        mcu_net, _, _ = MCU_PAD[d]
        mcu, j1n = _pb(d, mcu_net), _pb(d, J1_PAD[d])
        if not mcu or not j1n:
            issues.append(f"L9 {d} 找不到 {mcu_net} / {J1_PAD[d]} 焊盘")
            continue
        cx_mcu, cx_j1 = (mcu[0] + mcu[2]) / 2, (j1n[0] + j1n[2]) / 2
        info.append(f"L9 {d} rot={pl[d]['rot']}：{mcu_net} 焊盘 x={cx_mcu * MIL:.2f}mm，{J1_PAD[d]} 焊盘 x={cx_j1 * MIL:.2f}mm")
        if not cx_mcu > cx_j1:
            issues.append(f"L9 {d} rot={pl[d]['rot']}：{mcu_net} 焊盘未朝向 U1（应在 {J1_PAD[d]} 右侧）")

    # L10 外壳：压条 / 板底支撑 / 顶壳 relief
    if enclosure:
        for it in enclosure.get("clamps", {}).get("items", []):
            r = [v / MIL for v in it["rect"]]
            for d in USB_PAIR:
                if _rect_gap(bbox[d], r) < 0:
                    issues.append(f"L10 {d} 本体与外壳压条 {it['edge']} {it['rect']} 重叠")
        for r_mm in enclosure.get("supports", {}).get("rects", []):
            r = [v / MIL for v in r_mm]
            for d in USB_PAIR:
                if _rect_gap(bbox[d], r) < 0:
                    issues.append(f"L10 {d} 本体与板底支撑 {r_mm} 重叠（z 向在板下，x/y 不应重叠）")
        # 顶壳让位坑（relief_zone）不是障碍，是「顶盖背面抬高」的让位区——落在里面净空更大。
        #   判定方向（2026-12-12 修正）：原先把落入坑区报成 WARN，方向反了。
        #   正确判据 = 器件顶高 vs 该处顶盖背面高度：落在坑外用 relief_floor，落在坑内用 floor_eda（更高）。
        #   R0805 顶高 smd_top=1.0mm < 非坑区背面 relief_floor=1.7mm → 两种情况都安全。
        zz = enclosure.get("z", {})
        smd_top = zz.get("smd_top", 1.0)
        relief_floor = zz.get("relief_floor", 1.7)
        for d in USB_PAIR:
            floor_here = relief_floor
            # 注意：enclosure_plan 顶层 relief_zones[].rect 是【外壳坐标】（rect_case），
            #   EDA 坐标在 z.relief_zones[].rect（另有 floor_eda）。本脚本用 EDA 坐标判定，必须取后者。
            for z in zz.get("relief_zones", []):
                r = [v / MIL for v in z["rect"]]
                if _rect_gap(bbox[d], r) < 0:
                    floor_here = max(floor_here, z.get("floor_eda", relief_floor))
                    info.append(f"L10 {d} 落在顶壳让位坑 {z['part']} 内：坑底 floor_eda={z.get('floor_eda')}mm"
                                f"（坑外背面 {relief_floor}mm），净空更大")
            if smd_top >= floor_here - 1e-9:
                issues.append(f"L10 {d} 顶高 {smd_top}mm ≥ 该处顶盖背面 {floor_here}mm（顶进顶盖）")
            else:
                info.append(f"L10 {d} 顶高 {smd_top}mm < 该处顶盖背面 {floor_here}mm，净空 {floor_here - smd_top:.2f}mm")

    # L11 / L12 布局选型目标（非硬门禁）
    dist = {}
    for d in USB_PAIR:
        mcu_net, chip, pin = MCU_PAD[d]
        up = next((_pad_abs_at(by[chip], p, by[chip]) for p in by[chip]["pads"] if p["n"] == pin), None)
        mp = next((_pad_abs_at(by[d], p, pl[d]) for p in pads[d] if (p.get("net") or "") == mcu_net), None)
        if up is None or mp is None:
            issues.append(f"L11 {d} 找不到 {chip}.{pin} 或 {mcu_net} 焊盘")
            continue
        dd = math.hypot(up[0] - mp[0], up[1] - mp[1]) * MIL
        dist[d] = dd
        info.append(f"L11 {d}.{mcu_net} → {chip}.{pin}：{dd:.2f} mm（目标 ≤ {TARGET_DIST_MM}）")
        if dd > TARGET_DIST_MM:
            warns.append(f"L11 {d} 到 {chip}.{pin} {dd:.2f}mm > 目标 {TARGET_DIST_MM}mm（布局选型目标，非硬门禁）")
    if len(dist) == 2:
        diff = abs(dist["R2"] - dist["R3"])
        info.append(f"L12 两颗距离差 {diff:.2f} mm（目标 ≤ {TARGET_BALANCE_MM}）")
        if diff > TARGET_BALANCE_MM:
            warns.append(f"L12 两颗距离差 {diff:.2f}mm > 目标 {TARGET_BALANCE_MM}mm（布局选型目标，非硬门禁）")

    return issues, warns, info


def _load(ns):
    comps = json.loads(Path(ns.comps).read_text(encoding="utf-8"))
    bodies = json.loads(Path(ns.bodies).read_text(encoding="utf-8"))
    meta = json.loads(Path(ns.place).read_text(encoding="utf-8"))
    enclosure = json.loads(Path(ns.enclosure).read_text(encoding="utf-8")) if ns.enclosure else None
    return comps, bodies, meta, enclosure


def selftest(ns) -> int:
    """正例 + 反向变异（纪律：加断言必加变异）。"""
    comps, bodies, meta, enclosure = _load(ns)
    target, _ = derive_a4(comps, bodies, meta["board_mil"])
    cases = []

    def run(name, tgt, expect_fail_kw, expect_ok):
        iss, wrn, _ = check(comps, bodies, meta, enclosure, tgt)
        cases.append((name, iss, wrn, expect_fail_kw, expect_ok))

    run("正例 A4 推导位置", target, [], True)
    # 变异 1：竖放成对（方案 A）——间距按真实本体不足 + 通道遮挡
    run("变异 竖放成对(方案A)", {"R2": [6760.0, 1291.3, 270], "R3": [6760.0, 1128.5, 270]},
        ["L2"], False)
    # 变异 2：rot=180 → MCU 焊盘朝左
    run("变异 rot=180 MCU焊盘反向", {"R2": [target["R2"][0], target["R2"][1], 180],
                                     "R3": [target["R3"][0], target["R3"][1], 180]}, ["L9"], False)
    # 变异 3：右颗贴板边
    run("变异 右颗贴板边", {"R2": [target["R2"][0], target["R2"][1], 0],
                            "R3": [meta["board_mil"][0] - 20.0, target["R3"][1], 0]}, ["L1"], False)
    # 变异 4：两颗压近（间距不足）
    run("变异 两颗压近", {"R2": [target["R3"][0] - 100.0, target["R2"][1], 0],
                          "R3": [target["R3"][0], target["R3"][1], 0]}, ["L2", "L7", "L8"], False)
    # 变异 5：下移压 U1 顶排
    run("变异 下移压U1顶排", {"R2": [target["R2"][0], 1040.0, 0], "R3": [target["R3"][0], 1040.0, 0]},
        ["L3", "L4"], False)
    # 变异 6：侵入天线净空区
    run("变异 落入天线净空区", {"R2": [6300.0, 150.0, 0], "R3": [6600.0, 150.0, 0]}, ["L5"], False)

    ok = True
    for name, iss, wrn, kw, expect_ok in cases:
        hard = len(iss) == 0
        hit = [i for i in iss if any(k in i for k in kw)]
        if expect_ok:
            good = hard
            detail = "0 条硬失败" if good else "; ".join(iss)
        else:
            good = (not hard) and len(hit) > 0
            detail = f"命中 {len(hit)} 条期望关键词" if good else f"未命中 {kw}（实际 {len(iss)} 条：{iss[:3]}）"
        print(("  ✓ " if good else "  ✗ ") + name + " → " + detail)
        ok = ok and good
    print(f"selftest {'全部通过' if ok else '有失败'}（{len(cases)} 例）")
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--comps")
    ap.add_argument("--place")
    ap.add_argument("--bodies")
    ap.add_argument("--enclosure")
    ap.add_argument("--out")
    ap.add_argument("--selftest", action="store_true")
    ns = ap.parse_args(argv)
    if ns.selftest:
        return selftest(ns)
    if not (ns.comps and ns.place and ns.bodies and ns.out):
        print("缺少 --comps / --place / --bodies / --out", file=sys.stderr)
        return 2
    try:
        comps, bodies, meta, enclosure = _load(ns)
    except (OSError, KeyError, json.JSONDecodeError) as exc:
        print(f"输入错误：{exc}", file=sys.stderr)
        return 2
    target, notes = derive_a4(comps, bodies, meta["board_mil"])
    issues, warns, info = check(comps, bodies, meta, enclosure, target)
    rep = {"note": "ECR-005 §4 第7步 USB 串阻布局检查（方案 A4 水平并排）",
           "target_mil": target, "derive_notes": notes, "hard_issues": issues, "warnings": warns, "evidence": info,
           "dfm": {"body_to_edge_mm": DFM_BODY_TO_EDGE_MM, "smd_gap_mm": DFM_SMD_GAP_MM, "big_gap_mm": BIG_GAP_MM,
                   "trace_w_mil": TRACE_W, "clear_mil": CLEAR}}
    Path(ns.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    for n in notes:
        print("  ℹ", n)
    for i in info:
        print("  ·", i)
    for w in warns:
        print("  ⚠", w)
    for i in issues:
        print("  ✗", i)
    print(f"硬断言：{'全部通过' if not issues else str(len(issues)) + ' 条失败'}；目标超限 {len(warns)} 条 → {ns.out}")
    return 1 if issues else 0


if __name__ == "__main__":
    sys.exit(main())
