#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ECR-004 S5 键盘矩阵确定性布线模板（纯几何，不碰 EDA）。

为什么要有独立矩阵模板（ECR-002 / ECR-004 沉淀）：
  4×6 键盘矩阵的 24 条 K 网 + 6 条 COL 网 + 4 条 ROW 网具有完全周期对称性。
  交给通用 A* 栅格寻路会产生绕路、不对称、额外过孔，甚至偶发擦近 NPTH。
  ECR-004 定稿的 S5 列间敞开带方案（二极管在轴心 (+9.525, 0) mm、rot=270°）满足：
    - K00..K35（TOP，24 条）：D_rc.pad2(K) → SW_rc.pad2(K) 单段直线，24 键等长 5.775 mm，0 过孔
    - COL0..5（BOT，6 列×3 段=18 段）：SW_0c.pad1 → SW_1c.pad1 → SW_2c.pad1 → SW_3c.pad1 竖直干线，0 过孔
    - ROW0..3（TOP，4 行×(6 短引+5 横段)=44 段）：D_rc.pad1(ROW) 竖上至 y = axis_y + ROW_TRUNK_OFFSET_MM(4.5mm) 汇入横干线，0 过孔
  全部 86 段（24+18+44）、0 过孔、0 交叉，自带独立几何净空审计（NPTH ≥ 0.35mm / TH·SMD·同层线 ≥ 0.152mm / 板边 ≥ 0.5mm）。

可被 pcb_route.py (--matrix template) 直接导入，也可独立 CLI 与 --selftest 运行。
退出码：0 通过；1 审计违规或自检失败；2 输入错误。
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import sys
from pathlib import Path

MIL = 0.0254
TOP, BOT = 1, 2
TRACE_W_MIL = 10.0                  # 0.254 mm
ROW_TRUNK_OFFSET_MM = 4.5           # ECR-004 §1.3 实测最优：D_rc.pad1(+1.70) 向上 2.80mm 至轴心 +4.5mm 横干线
# 净空下限（mm，与 pcb_route.py / 嘉立创 DRC 对齐）
MIN_NPTH_MM = 0.35                  # 孔补偿 0.15 + 距线 0.20（pcb-rules R9）
MIN_CU_MM = 0.152                   # 6 mil 铜-铜间距（TRACE/PAD/TH）
MIN_EDGE_MM = 0.50                  # 20 mil 板边净空
K_LEN_MAX_SPREAD_MM = 0.05          # 24 条 K 线等长最大允许极差


def _seg_pt_dist(ax, ay, bx, by, px, py):
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    if l2 < 1e-12:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / l2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _seg_rect_dist(ax, ay, bx, by, r):
    x0, y0, x1, y1 = r
    t0, t1 = 0.0, 1.0
    dx, dy = bx - ax, by - ay
    for p, q in ((-dx, ax - x0), (dx, x1 - ax), (-dy, ay - y0), (dy, y1 - ay)):
        if abs(p) < 1e-12:
            if q < 0:
                t0 = 2.0
                break
        else:
            t = q / p
            if p < 0:
                t0 = max(t0, t)
            else:
                t1 = min(t1, t)
    if t0 <= t1:
        return 0.0

    def _pt_r(px, py):
        return math.hypot(px - min(max(px, x0), x1), py - min(max(py, y0), y1))

    best = min(_pt_r(ax, ay), _pt_r(bx, by))
    for cx in (x0, x1):
        for cy in (y0, y1):
            best = min(best, _seg_pt_dist(ax, ay, bx, by, cx, cy))
    return best


def _ccw(ax, ay, bx, by, cx, cy):
    return (cy - ay) * (bx - ax) - (by - ay) * (cx - ax)


def _seg_seg_dist(ax, ay, bx, by, cx, cy, dx, dy):
    d1, d2 = _ccw(ax, ay, bx, by, cx, cy), _ccw(ax, ay, bx, by, dx, dy)
    d3, d4 = _ccw(cx, cy, dx, dy, ax, ay), _ccw(cx, cy, dx, dy, bx, by)
    if ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0)) and ((d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0)):
        return 0.0
    return min(
        _seg_pt_dist(ax, ay, bx, by, cx, cy),
        _seg_pt_dist(ax, ay, bx, by, dx, dy),
        _seg_pt_dist(cx, cy, dx, dy, ax, ay),
        _seg_pt_dist(cx, cy, dx, dy, bx, by),
    )


def _collect_obstacles(comps):
    obs = []
    for c in comps:
        rot = c.get("rot") or 0
        for p in c["pads"]:
            px, py = p["x"] * MIL, p["y"] * MIL
            net = p.get("net") or ""
            layer = p.get("layer")
            hole = p.get("hole")
            pad = p.get("pad")
            if p.get("met") is False:
                if hole and hole[1]:
                    obs.append({"kind": "npth", "d": c["d"], "n": str(p.get("n", "")),
                                "net": "", "layer": 0, "cx": px, "cy": py, "r": hole[1] * MIL / 2.0})
                continue
            if not pad:
                continue
            if pad[0] == "POLYGON":
                pts = [v for v in pad[1] if isinstance(v, (int, float))]
                xs, ys = [v * MIL for v in pts[0::2]], [v * MIL for v in pts[1::2]]
                if xs and ys:
                    obs.append({"kind": "th" if (hole and hole[1]) else "smd",
                                "d": c["d"], "n": str(p.get("n", "")), "net": net,
                                "layer": layer, "rect": (min(xs), min(ys), max(xs), max(ys))})
                continue
            if pad[0] in ("RECT", "ELLIPSE", "OVAL") and len(pad) >= 3:
                w, h = pad[1] * MIL, pad[2] * MIL
                p_rot = p["rot"] if p.get("rot") is not None else rot
                if p_rot:
                    rad = math.radians(p_rot)
                    cr, sr = abs(math.cos(rad)), abs(math.sin(rad))
                    w, h = w * cr + h * sr, w * sr + h * cr
                is_th = bool(hole and hole[1])
                obs.append({"kind": "th" if is_th else "smd",
                            "d": c["d"], "n": str(p.get("n", "")), "net": net,
                            "layer": layer, "cx": px, "cy": py,
                            "r": max(w, h) / 2.0 if pad[0] == "ELLIPSE" else None,
                            "rect": (px - w / 2.0, py - h / 2.0, px + w / 2.0, py + h / 2.0)})
    return obs


def _sw_axis_mil(sw_comp):
    """由轴体中心 Ø4.0 NPTH 直接读轴心坐标（mil），不依赖外置常数。"""
    for p in sw_comp["pads"]:
        h = p.get("hole")
        if p.get("met") is False and h and abs(h[1] * MIL - 4.0) < 0.25:
            return p["x"], p["y"]
    raise ValueError(f"{sw_comp['d']} 找不到 Ø4.0 中心 NPTH 孔")


def build_matrix_template(comps, keymap, board_mil=(174.0 / MIL, 75.2 / MIL),
                          trace_w_mil=TRACE_W_MIL, row_trunk_off_mm=ROW_TRUNK_OFFSET_MM,
                          col_layer=BOT, row_layer=TOP, k_layer=TOP):
    """生成 S5 矩阵全部键区走线并做独立几何净空审计。

    返回 dict:
      lines: [{net, layer, x1, y1, x2, y2, w, direct: True, template: "S5"}]
      links: [{net, from, to, segs, vias: 0, direct: True, note}]
      merged_by_net: {net: [ref, ...]}      # 已被模板连通的内部端点（含 K 全网两端、COL 上 3 键、ROW 左 5 键）
      terminals_by_net: {net: ref}          # 留给外部接驳 U1 的代表端点（COL_c -> SW3c_1, ROW_r -> D_r5_1）
      audit: {min_npth_mm, min_th_mm, min_smd_mm, min_edge_mm, min_trace_mm, k_len_mm, issues}
    """
    by = {c["d"]: c for c in comps}
    rows, cols = keymap["rows"], keymap["cols"]
    W_mm, H_mm = board_mil[0] * MIL, board_mil[1] * MIL
    lines, links = [], []
    merged_by_net = {}
    terminals_by_net = {}
    k_lens = []

    def _pad_by_net(d, net_prefix_or_exact, exact=True):
        c = by[d]
        for p in c["pads"]:
            n = p.get("net") or ""
            if (n == net_prefix_or_exact) if exact else n.startswith(net_prefix_or_exact):
                return p
        raise ValueError(f"{d} 找不到网络 {net_prefix_or_exact} 的焊盘")

    def _add(net, layer, x1, y1, x2, y2):
        lines.append({
            "net": net, "layer": layer,
            "x1": round(x1, 3), "y1": round(y1, 3),
            "x2": round(x2, 3), "y2": round(y2, 3),
            "w": trace_w_mil, "direct": True, "template": "S5",
        })

    # 1. K00..K35（TOP 单段直线，24 键等长）
    for k in keymap["keys"]:
        r, c = k["row"], k["col"]
        sw, di, knet = f"SW{r}{c}", f"D{r}{c}", f"K{r}{c}"
        ps = _pad_by_net(sw, knet)
        pd = _pad_by_net(di, knet)
        _add(knet, k_layer, pd["x"], pd["y"], ps["x"], ps["y"])
        k_lens.append(math.hypot(ps["x"] - pd["x"], ps["y"] - pd["y"]) * MIL)
        merged_by_net[knet] = [f"{sw}_{ps['n']}", f"{di}_{pd['n']}"]
        links.append({"net": knet, "from": f"{di}_{pd['n']}", "to": f"{sw}_{ps['n']}",
                      "segs": 1, "vias": 0, "direct": True, "note": "S5 matrix K template"})

    # 2. COL0..5（BOT 竖直干线连接同列 4 键；留底行 SW_{rows-1,c} 接驳 U1）
    for c in range(cols):
        cnet = f"COL{c}"
        col_pads = []
        for r in range(rows):
            sw = f"SW{r}{c}"
            ps = _pad_by_net(sw, cnet)
            col_pads.append((f"{sw}_{ps['n']}", ps["x"], ps["y"]))
        for i in range(len(col_pads) - 1):
            a_ref, ax, ay = col_pads[i]
            b_ref, bx, by_ = col_pads[i + 1]
            _add(cnet, col_layer, ax, ay, bx, by_)
            links.append({"net": cnet, "from": a_ref, "to": b_ref,
                          "segs": 1, "vias": 0, "direct": True, "note": "S5 matrix COL template"})
        merged_by_net[cnet] = [ref for ref, _, _ in col_pads[:-1]]
        terminals_by_net[cnet] = col_pads[-1][0]

    # 3. ROW0..3（TOP：每键 D_rc.pad1 竖上短引至 y_trunk，再横干线串接 6 键；留最右 D_r{cols-1}_1 接驳 U1）
    for r in range(rows):
        rnet = f"ROW{r}"
        _, axis_y = _sw_axis_mil(by[f"SW{r}0"])
        y_trunk = axis_y + row_trunk_off_mm / MIL
        row_pads = []
        for c in range(cols):
            di = f"D{r}{c}"
            pd = _pad_by_net(di, rnet)
            row_pads.append((f"{di}_{pd['n']}", pd["x"], pd["y"]))
            # 竖向短引
            _add(rnet, row_layer, pd["x"], pd["y"], pd["x"], y_trunk)
        # 横向干线分段连接相邻列（便于后续与 A* 端点一致）
        for c in range(cols - 1):
            a_ref, ax, _ = row_pads[c]
            b_ref, bx, _ = row_pads[c + 1]
            _add(rnet, row_layer, ax, y_trunk, bx, y_trunk)
            links.append({"net": rnet, "from": a_ref, "to": b_ref,
                          "segs": 3, "vias": 0, "direct": True, "note": "S5 matrix ROW template"})
        merged_by_net[rnet] = [ref for ref, _, _ in row_pads[:-1]]
        terminals_by_net[rnet] = row_pads[-1][0]

    # 4. 独立几何净空审计（NPTH / TH / SMD / 板边 / 同层异网走线 / K 线等长）
    obs = _collect_obstacles(comps)
    half_mm = trace_w_mil * MIL / 2.0
    min_npth = (999.0, "")
    min_th = (999.0, "")
    min_smd = (999.0, "")
    min_edge = (999.0, "")
    min_trace = (999.0, "")
    issues = []

    mm_segs = [(l["net"], l["layer"], l["x1"] * MIL, l["y1"] * MIL, l["x2"] * MIL, l["y2"] * MIL) for l in lines]
    for net, lay, ax, ay, bx, by_ in mm_segs:
        e = min(ax, bx, W_mm - ax, W_mm - bx, ay, by_, H_mm - ay, H_mm - by_) - half_mm
        if e < min_edge[0]:
            min_edge = (e, net)
        if e < MIN_EDGE_MM - 1e-6:
            issues.append(f"EDGE {net} L{lay}: {e:.3f}mm < {MIN_EDGE_MM}mm")
        for o in obs:
            if o["kind"] == "npth":
                d = _seg_pt_dist(ax, ay, bx, by_, o["cx"], o["cy"]) - o["r"] - half_mm
                if d < min_npth[0]:
                    min_npth = (d, f"{net}->{o['d']}.npth")
                if d < MIN_NPTH_MM - 1e-6:
                    issues.append(f"NPTH {net} L{lay} -> {o['d']}.npth: {d:.3f}mm < {MIN_NPTH_MM}mm")
                continue
            if o["net"] == net:
                continue
            if o["kind"] == "smd" and o["layer"] != lay:
                continue
            if o.get("r") is not None:
                d = _seg_pt_dist(ax, ay, bx, by_, o["cx"], o["cy"]) - o["r"] - half_mm
            else:
                d = _seg_rect_dist(ax, ay, bx, by_, o["rect"]) - half_mm
            if o["kind"] == "th":
                if d < min_th[0]:
                    min_th = (d, f"{net}->{o['d']}.{o['n']}({o['net']})")
                if d < MIN_CU_MM - 1e-6:
                    issues.append(f"TH {net} L{lay} -> {o['d']}.{o['n']}({o['net']}): {d:.3f}mm < {MIN_CU_MM}mm")
            else:
                if d < min_smd[0]:
                    min_smd = (d, f"{net}->{o['d']}.{o['n']}({o['net']})")
                if d < MIN_CU_MM - 1e-6:
                    issues.append(f"SMD {net} L{lay} -> {o['d']}.{o['n']}({o['net']}): {d:.3f}mm < {MIN_CU_MM}mm")

    # 同层异网线段间距
    for i in range(len(mm_segs)):
        n1, l1, ax, ay, bx, by_ = mm_segs[i]
        for j in range(i + 1, len(mm_segs)):
            n2, l2, cx, cy, dx, dy = mm_segs[j]
            if l1 != l2 or n1 == n2:
                continue
            d = _seg_seg_dist(ax, ay, bx, by_, cx, cy, dx, dy) - 2.0 * half_mm
            if d < min_trace[0]:
                min_trace = (d, f"{n1}<->{n2}(L{l1})")
            if d < MIN_CU_MM - 1e-6:
                issues.append(f"TRACE {n1}<->{n2} L{l1}: {d:.3f}mm < {MIN_CU_MM}mm")

    # K 线等长一致性（防单颗二极管方向错或位置漂）
    k_min, k_max = (min(k_lens), max(k_lens)) if k_lens else (0.0, 0.0)
    if k_max - k_min > K_LEN_MAX_SPREAD_MM:
        issues.append(f"K_SPREAD 24 条 K 线长度极差 {k_max - k_min:.3f}mm > {K_LEN_MAX_SPREAD_MM}mm (min={k_min:.3f}, max={k_max:.3f})")

    audit = {
        "n_lines": len(lines),
        "n_vias": 0,
        "k_len_mm": [round(k_min, 3), round(k_max, 3)],
        "min_npth_mm": [round(min_npth[0], 3), min_npth[1]],
        "min_th_mm": [round(min_th[0], 3), min_th[1]],
        "min_smd_mm": [round(min_smd[0], 3), min_smd[1]],
        "min_edge_mm": [round(min_edge[0], 3), min_edge[1]],
        "min_trace_mm": [round(min_trace[0], 3), min_trace[1]],
        "issues": issues,
    }
    return {
        "lines": lines,
        "links": links,
        "merged_by_net": merged_by_net,
        "terminals_by_net": terminals_by_net,
        "audit": audit,
    }


def selftest(comps, keymap):
    """正反例变异自检（规则：加断言必加变异）。"""
    cases = []

    # 1. 正例 S5
    r0 = build_matrix_template(comps, keymap)
    ok0 = (len(r0["audit"]["issues"]) == 0 and r0["audit"]["n_lines"] == 86 and r0["audit"]["n_vias"] == 0)
    cases.append(("正例 S5 (row_off=4.5, COL=BOT, K/ROW=TOP)", ok0, r0["audit"]))

    # 2. 变异 1: ROW 干线压低到 y=+0.5mm（穿入中心 Ø4.0 NPTH 孔）
    r1 = build_matrix_template(comps, keymap, row_trunk_off_mm=0.5)
    ok1 = any("NPTH" in i for i in r1["audit"]["issues"])
    cases.append(("变异1 ROW干线压低 y=+0.5mm 穿NPTH", ok1, r1["audit"]))

    # 3. 变异 2: ROW 干线抬高到 y=+16.5mm（撞上一排轴体引脚 TH 焊盘 y=-2.54 relative to next row）
    r2 = build_matrix_template(comps, keymap, row_trunk_off_mm=16.5)
    ok2 = any(("TH " in i or "EDGE " in i or "TRACE " in i) for i in r2["audit"]["issues"])
    cases.append(("变异2 ROW干线过高 y=+16.5mm 撞上排/板边", ok2, r2["audit"]))

    # 4. 变异 3: COL 放错到 TOP 层（与 ROW 横干线/K 线同层交叉）
    r3 = build_matrix_template(comps, keymap, col_layer=TOP)
    ok3 = any("TRACE " in i for i in r3["audit"]["issues"])
    cases.append(("变异3 COL 放 TOP 层与 ROW 同层交叉", ok3, r3["audit"]))

    # 5. 变异 4: 单颗 D00 焊盘翻反（模拟 rot=90，K 脚与 ROW 脚对调）
    comps_flip = copy.deepcopy(comps)
    for c in comps_flip:
        if c["d"] == "D00":
            p1, p2 = c["pads"][0], c["pads"][1]
            p1["y"], p2["y"] = p2["y"], p1["y"]
    r4 = build_matrix_template(comps_flip, keymap)
    ok4 = any("K_SPREAD" in i for i in r4["audit"]["issues"]) and any(("NPTH" in i or "SMD" in i or "TRACE" in i) for i in r4["audit"]["issues"])
    cases.append(("变异4 D00 翻转(模拟rot=90) 抓等长+干涉", ok4, r4["audit"]))

    n_ok = 0
    for name, ok, aud in cases:
        n_ok += bool(ok)
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}: lines={aud['n_lines']} issues={len(aud['issues'])} "
              f"npth={aud['min_npth_mm'][0]} th={aud['min_th_mm'][0]} smd={aud['min_smd_mm'][0]} tr={aud['min_trace_mm'][0]}")
        if not ok:
            for i in aud["issues"][:5]:
                print("       ·", i)
    print(f"matrix_template selftest {n_ok}/{len(cases)}")
    return 0 if n_ok == len(cases) else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ECR-004 S5 键盘矩阵确定性布线模板")
    ap.add_argument("--comps", required=True, help="read_pcb.py 输出（布局后焊盘坐标）")
    ap.add_argument("--keymap", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--selftest", action="store_true")
    ns = ap.parse_args(argv)
    comps = json.loads(Path(ns.comps).read_text(encoding="utf-8"))
    keymap = json.loads(Path(ns.keymap).read_text(encoding="utf-8"))
    if ns.selftest:
        return selftest(comps, keymap)
    res = build_matrix_template(comps, keymap)
    aud = res["audit"]
    if ns.out:
        Path(ns.out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"S5 矩阵模板：{aud['n_lines']} 段，{aud['n_vias']} 过孔，K 等长 {aud['k_len_mm']}mm，"
          f"min(NPTH={aud['min_npth_mm'][0]}, TH={aud['min_th_mm'][0]}, SMD={aud['min_smd_mm'][0]}, "
          f"EDGE={aud['min_edge_mm'][0]}, TRACE={aud['min_trace_mm'][0]}) mm，违规 {len(aud['issues'])}")
    for i in aud["issues"][:20]:
        print("  ✗", i)
    return 0 if not aud["issues"] else 1


if __name__ == "__main__":
    sys.exit(main())
