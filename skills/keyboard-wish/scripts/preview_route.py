#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 pcb_route.py 的布线规划画成分层 SVG，并做**独立几何复核**（不依赖 EDA、不依赖第三方库、不读 pcb_route 内部状态）。

为什么要有这个脚本（教训，会计键盘 v4 四层布线 2026-12-06）：
  ① 「问题 0 + 自检 0」只证明 A* 找到了路且线段两两不撞，**不证明线段真的连成一条链**——links 里写「LCD_SDA: LCD1_10→U1_33 5 段」，
     若其中一段起点偏离焊盘 20mil，自检照样 0。必须从焊盘出发沿「同网线段 + 过孔」做几何连通性搜索。
  ② 「显式铺线」（COL/信号主干，人定坐标直接登记）绕过了 A* 的栅格禁布检查——模组本体顶层禁布、天线区、板边 keepout
     只有 A* 的 passable() 在查；显式线段不经过 A*，self_check() 又只查线-线/线-焊盘/过孔/板边端点。
     十四跑二跑实测：信号线 TOP 竖上段穿过模组屏蔽罩投影区，问题 0 自检 0，看图才发现。
  ③ 规则「返回值说成功 ≠ 真成功，要看图」：布线图必须能一眼看出「哪根线走了哪层、在哪里换层」。

复核项（全部独立重算，输出 {类别: [违规]}，退出码 0 = 全部为空）：
  conn       每条 link 的 from/to 焊盘是否被同网线段+过孔几何连通（端点相接 ≤ TOL；过孔同点换层；SMD 焊盘只认其所在层）
  top_keep   顶层线段是否进入模组本体禁布区（由 U1 焊盘几何推算，与 pcb_route 同公式）
  keepout    线段采样点/过孔是否进入板框切割区/天线区（含 EDGE 余量）
  board      线段采样点/过孔是否进板边 keepout
  via_pad    过孔到异网焊盘铜间距（用各过孔自身 dia）
  via_trace  过孔到异网走线铜间距（过孔贯穿全层，不分层查）
  via_size   过孔孔径/外径 ≥ 工程 DRC 规则 viaSize（默认 孔 0.2mm / 外径 0.45mm = 嘉立创四/六层工艺值；--via-min 可覆盖）
  via_via    过孔-过孔孔缘距 ≥ hole2Hole 0.3mm（同网也算）

用法：
  python preview_route.py --route route_plan.json --comps comps.json --place pcb_place.json \
                          --out route.svg [--png route.png] [--layers top,bot,in1,in2|all] [--zoom x0,y0,x1,y1(mm)]
  --png 需要 Edge（headless --screenshot）。
退出码：0 复核全部为空；1 有违规；2 输入错误。
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

MIL = 0.0254
EDGE = 20.0          # 走线到板边（与 pcb_route 同值；复核器独立写死，不复用被复核者的常量）
THERMAL_STUB_MAX = 70.0   # 模组 GND 热焊盘 → GND 过孔的短引线长度上限（mil），与 pcb_route.GND_THERMAL_MAX 同值
CLEAR = 6.0
TOL = 12.0           # 连通性判定容差（mil）：栅格 10 + 焊盘中心取整误差
# 过孔尺寸下限 = **嘉立创《制造工艺要求》四/六层板能力**（jlc.com/portal/q7i35541.html，2026-12-07 查证）：
#   最小机械过孔 内径 0.2mm / 外径 0.45mm（0.40 为极限值，不采用）。工程 DRC 规则已由 set_drc_rules.py 切到同一组值。
#   教训（2026-12-07）：这里原来写死 0.3/0.5——那是工程 DRC 的「Two Layers Board」默认**模板**值，不是工艺极限；
#   把模板值当工艺极限，会让 J1（0.8mm 间距 USB-C）扇出被判「无解」。**设计规则模板 ≠ 工艺极限**，改规则必须同步改这里，
#   或用 --via-min 显式覆盖。DRC 报文里的 minDistance/clearance/position 单位是 mil/10，viaSize 的 radius/minRadius 才是 mm。
VIA_HOLE_MIN = 0.2 / MIL      # 7.87
VIA_DIA_MIN = 0.45 / MIL      # 17.72
# 过孔孔边-孔边 ≥0.3mm：与**工程 DRC 规则 hole2Hole 当前值**一致（用户只决定把过孔内外径改到工艺值，孔-孔间距没动，
#   真 DRC 仍按 0.3 裁 → 复核器必须同值，放宽到工艺 0.254 会比真 DRC 松、放过会被真 DRC 打回的板子）。
HOLE2HOLE_MIL = 0.3 / MIL
# 封装多层铜圆 ↔ 走线/过孔（规则 Safe Spacing：Slot Region×Track 0.3mm、Slot Region×Via 0.152mm）
FP_CU_TRACE = 0.3 / MIL
FP_CU_VIA = 0.152 / MIL     # 11.81
LCOL = {1: "#ff4040", 2: "#40a0ff", 15: "#ffd040", 16: "#40ff90"}
LNAME = {1: "TOP", 2: "BOT", 15: "IN1", 16: "IN2"}
EDGE_CANDIDATES = ["C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
                   "C:/Program Files/Microsoft/Edge/Application/msedge.exe"]


def _pt_seg(px, py, x1, y1, x2, y2):
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    t = 0.0 if l2 == 0 else max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _rot_wh(w, h, p, comp_rot=0.0):
    rot = p["rot"] if p.get("rot") is not None else (comp_rot or 0.0)
    if rot:
        rad = math.radians(rot)
        cr, sr = abs(math.cos(rad)), abs(math.sin(rad))
        return w * cr + h * sr, w * sr + h * cr
    return w, h


def _pad_shape(p, comp_rot=0.0):
    """→ ('circle', cx, cy, r) 或 ('rect', x0, y0, x1, y1)。与 pcb_route._pad_shape 同规则（ELLIPSE = 内切圆包围；TH 孔径并入；RECT 按 p.rot 旋转）。
    教训（首次运行即误报）：ELLIPSE 焊盘按矩形包围盒算距离 → 角点比圆弧近，报「过孔 COL1 ↔ SW33_1 铜间距 -4」，
    真实圆-圆距离 10.6 合规。复核器自己也必须按真实形状算，否则会误导人去改合规的布线。"""
    pad = p.get("pad") or []
    hole = p.get("hole")
    if pad and pad[0] == "ELLIPSE":
        d = max(pad[1], pad[2]) if len(pad) > 2 else pad[1]
        if hole:
            d = max(d, hole[1] * (1 if hole[0] != "SLOT" else 1))
        return ("circle", p["x"], p["y"], d / 2)
    if pad and pad[0] == "POLYGON":
        v = [t for t in pad[1] if isinstance(t, (int, float))]
        return ("rect", min(v[0::2]), min(v[1::2]), max(v[0::2]), max(v[1::2]))
    w = pad[1] if len(pad) > 1 else 0.0
    h = pad[2] if len(pad) > 2 else 0.0
    if hole:
        if hole[0] == "SLOT":
            w, h = max(w, hole[1]), max(h, hole[2])
        else:
            w, h = max(w, hole[1]), max(h, hole[1])
    w, h = _rot_wh(w, h, p, comp_rot)
    return ("rect", p["x"] - w / 2, p["y"] - h / 2, p["x"] + w / 2, p["y"] + h / 2)


def _shape_dist(px, py, shp):
    """点到焊盘形状的最短距离（在焊盘内返回负值）。"""
    if shp[0] == "circle":
        return math.hypot(px - shp[1], py - shp[2]) - shp[3]
    return _pt_rect_dist(px, py, shp[1:])


def _pad_rect(p, comp_rot=0.0):
    pad = p.get("pad") or []
    hole = p.get("hole")
    if not pad:
        return (p["x"], p["y"], p["x"], p["y"])
    if pad[0] == "POLYGON":
        v = [t for t in pad[1] if isinstance(t, (int, float))]
        x0, y0, x1, y1 = min(v[0::2]), min(v[1::2]), max(v[0::2]), max(v[1::2])
    elif pad[0] == "ELLIPSE":
        w = max(pad[1], pad[2]) if len(pad) > 2 else pad[1]
        return (p["x"] - w / 2, p["y"] - w / 2, p["x"] + w / 2, p["y"] + w / 2)
    else:
        w = pad[1] if len(pad) > 1 else 0.0
        h = pad[2] if len(pad) > 2 else 0.0
        if hole:
            if hole[0] == "SLOT":
                w, h = max(w, hole[1]), max(h, hole[2])
            else:
                w, h = max(w, hole[1]), max(h, hole[1])
        w, h = _rot_wh(w, h, p, comp_rot)
        x0, y0, x1, y1 = p["x"] - w / 2, p["y"] - h / 2, p["x"] + w / 2, p["y"] + h / 2
    if hole and hole[0] != "SLOT":
        r = hole[1] / 2
        return (min(x0, p["x"] - r), min(y0, p["y"] - r), max(x1, p["x"] + r), max(y1, p["y"] + r))
    return (x0, y0, x1, y1)


def _seg_rect_gap(x1, y1, x2, y2, r, grow):
    """线段到矩形（外扩 grow）的最短距离；相交返回 -grow（表示已侵入）。"""
    rx0, ry0, rx1, ry1 = r[0] - grow, r[1] - grow, r[2] + grow, r[3] + grow
    n = max(2, int(math.hypot(x2 - x1, y2 - y1) / 2.0) + 1)
    for i in range(n + 1):
        t = i / n
        if rx0 <= x1 + (x2 - x1) * t <= rx1 and ry0 <= y1 + (y2 - y1) * t <= ry1:
            return -grow
    return min(_pt_seg(cx, cy, x1, y1, x2, y2) for cx, cy in ((rx0, ry0), (rx1, ry0), (rx1, ry1), (rx0, ry1)))


def _pt_rect_dist(px, py, r):
    dx = max(r[0] - px, 0.0, px - r[2])
    dy = max(r[1] - py, 0.0, py - r[3])
    return math.hypot(dx, dy)


def _connected(pads, lines, vias, net, src, dst):
    """从 src 焊盘出发，沿「同网线段 + 过孔」做几何连通性搜索（BFS）。
    节点 = 线段端点 (layer, x, y)；边 ① 同层线段相接 ② 过孔：同网过孔位置上的端点可在任意层互通。

    【2026-12-12 修 T 型搭接盲区】原实现只比「端点对端点」，不认「一端落在另一段的中点上」。
    USB 受控差分对的主干从 J1 汇合线的**中点**出发（汇合线 x 6269.7→6309.1，主干起于 6289.4）——
    这是标准 T 型搭接，物理上完全连通，原实现却报「同网线段未几何连通」。
    教训：连通性判定必须覆盖「端点落在线段上」，否则任何 T 型/十字搭接都会被误判成断路，
    而误报会逼着人去改本来正确的布线（更坏的是让人习惯性忽略 conn 告警）。"""
    L = [l for l in lines if l["net"] == net]
    V = [(v["x"], v["y"]) for v in vias if v["net"] == net]
    p, q = pads[src], pads[dst]

    def on_pad(l, pad):
        if l["layer"] not in pad["layers"]:
            return False
        # 线段任一端落在焊盘矩形内（外扩 TOL）
        return (_seg_rect_gap(l["x1"], l["y1"], l["x1"], l["y1"], pad["rect"], TOL) <= 0 or
                _seg_rect_gap(l["x2"], l["y2"], l["x2"], l["y2"], pad["rect"], TOL) <= 0)

    def pt_on_seg(px, py, l):
        """点 (px,py) 是否落在线段 l 上（含端点，容差 TOL）。"""
        return _seg_seg_dist((l["x1"], l["y1"], l["x2"], l["y2"]), (px, py, px, py)) <= TOL

    starts = [i for i, l in enumerate(L) if on_pad(l, p)]
    goals = {i for i, l in enumerate(L) if on_pad(l, q)}
    if not starts or not goals:
        return False
    seen, stack = set(starts), list(starts)
    while stack:
        i = stack.pop()
        if i in goals:
            return True
        li = L[i]
        ends_i = [(li["layer"], li["x1"], li["y1"]), (li["layer"], li["x2"], li["y2"])]
        for j, lj in enumerate(L):
            if j in seen:
                continue
            ends_j = [(lj["layer"], lj["x1"], lj["y1"]), (lj["layer"], lj["x2"], lj["y2"])]
            ok = False
            # ① 端点对端点（原有）
            for (la, xa, ya) in ends_i:
                for (lb, xb, yb) in ends_j:
                    d = math.hypot(xa - xb, ya - yb)
                    if d > TOL:
                        continue
                    if la == lb:
                        ok = True                       # 同层端点相接
                    elif any(math.hypot(xa - vx, ya - vy) <= TOL for (vx, vy) in V):
                        ok = True                       # 异层：该点有本网过孔
                    if ok:
                        break
                if ok:
                    break
            # ② T 型搭接：i 的端点落在 j 的线身上，或 j 的端点落在 i 的线身上（同层）
            if not ok and li["layer"] == lj["layer"]:
                if any(pt_on_seg(xa, ya, lj) for (_la, xa, ya) in ends_i) or \
                   any(pt_on_seg(xb, yb, li) for (_lb, xb, yb) in ends_j):
                    ok = True
            # ③ 端点落在线身上 + 该点有本网过孔（异层 T 型搭接，两个方向都要查）
            if not ok:
                for (la, xa, ya) in ends_i:
                    if pt_on_seg(xa, ya, lj) and any(math.hypot(xa - vx, ya - vy) <= TOL for (vx, vy) in V):
                        ok = True
                        break
            if not ok:
                for (lb, xb, yb) in ends_j:
                    if pt_on_seg(xb, yb, li) and any(math.hypot(xb - vx, yb - vy) <= TOL for (vx, vy) in V):
                        ok = True
                        break
            if ok:
                seen.add(j)
                stack.append(j)
    return False


def _rect_dist(px, py, k):
    """点到矩形 k=[x0,y0,x1,y1] 的欧氏距离（在矩形内为 0）。keepout 判定用它，不用「矩形±EDGE 包围盒」：
    包围盒在凹角处把角外对角区域也算进去（实测 COL0 IN1 斜线过切割区上角：中心线距角 26.9 ≥ EDGE 20，
    铜边 21.9，物理合规却被报「进切割区」）。板边到铜的规则本来就是欧氏距离。"""
    dx = max(k[0] - px, 0.0, px - k[2])
    dy = max(k[1] - py, 0.0, py - k[3])
    return math.hypot(dx, dy)


def _seg_seg_dist(a, b):
    """两条线段的最小距离（解析；相交为 0）。a/b = (x1,y1,x2,y2)。"""
    ax1, ay1, ax2, ay2 = a; bx1, by1, bx2, by2 = b
    def _pt_seg(px, py, x1, y1, x2, y2):
        dx, dy = x2 - x1, y2 - y1
        L2 = dx * dx + dy * dy
        if L2 == 0:
            return math.hypot(px - x1, py - y1)
        t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / L2))
        return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))
    def _ccw(px, py, qx, qy, rx, ry):
        return (qy - py) * (rx - px) - (qx - px) * (ry - py)
    d1, d2 = _ccw(ax1, ay1, ax2, ay2, bx1, by1), _ccw(ax1, ay1, ax2, ay2, bx2, by2)
    d3, d4 = _ccw(bx1, by1, bx2, by2, ax1, ay1), _ccw(bx1, by1, bx2, by2, ax2, ay2)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and d1 and d2 and d3 and d4:
        return 0.0
    return min(_pt_seg(ax1, ay1, bx1, by1, bx2, by2), _pt_seg(ax2, ay2, bx1, by1, bx2, by2),
               _pt_seg(bx1, by1, ax1, ay1, ax2, ay2), _pt_seg(bx2, by2, ax1, ay1, ax2, ay2))


def _seg_rect_dist(x1, y1, x2, y2, k):
    """线段到轴对齐矩形 k 的最小距离（解析，不采样）。端点在矩形内 → 0；否则 = 线段到 4 条边的最小距离。
    为什么不采样：10mil 采样步长会漏「贴边 ≤0.5mil」——变异测试实测：过切割区上角的 45° 斜线中点距角 19.8 < 20，
    两个相邻采样点却是 20.2 / 20.3 → 漏报。keepout 判定必须解析。"""
    for (px, py) in ((x1, y1), (x2, y2)):
        if k[0] <= px <= k[2] and k[1] <= py <= k[3]:
            return 0.0
    edges = [(k[0], k[1], k[2], k[1]), (k[2], k[1], k[2], k[3]), (k[2], k[3], k[0], k[3]), (k[0], k[3], k[0], k[1])]
    # 线段穿过矩形内部（两端都在外）时 4 条边距离仍为 0（与边相交）→ 正确
    return min(_seg_seg_dist((x1, y1, x2, y2), e) for e in edges)


def verify(route: dict, comps: list, place: dict, coppers=None, via_hole_min=None, via_dia_min=None):
    """via_hole_min / via_dia_min（mil）：过孔尺寸下限，缺省取模块常量（= 工程规则当前值）。见 set_drc_rules.py。"""
    vh_min = VIA_HOLE_MIN if via_hole_min is None else via_hole_min
    vd_min = VIA_DIA_MIN if via_dia_min is None else via_dia_min
    out = {"conn": [], "top_keep": [], "keepout": [], "board": [], "via_pad": [], "via_trace": [], "via_via": [], "via_size": [], "fp_cu": []}
    W, H = place["board_mil"]
    lines, vias = route["lines"], route["vias"]
    pads = {}
    for c in comps:
        for p in c["pads"]:
            th = bool(p.get("hole") or p.get("layer") == 12)
            pads[f"{c['d']}_{p['n']}"] = {"x": p["x"], "y": p["y"], "rect": _pad_rect(p, c.get("rot") or 0.0), "shape": _pad_shape(p, c.get("rot") or 0.0),
                                           "layers": [1, 2, 15, 16] if th else [1], "net": p.get("net") or "", "th": th}
    u1 = next((c for c in comps if c["d"] == "U1"), None)
    top_keep = None
    if u1:
        xs = [p["x"] for p in u1["pads"]]; ys = [p["y"] for p in u1["pads"]]
        top_keep = (min(xs) + 40, min(ys) + 40, max(xs) - 40, max(ys) - 40)
    # 模组 GND 热焊盘（U1 pin41，SMD、GND）本身在 top_keep 里。「热焊盘 → 邻近 GND 过孔」的短引线豁免
    #   （Espressif 硬件设计指南：模块底部 GND 焊盘下方放过的过孔阵列入地；信号线横穿模组本体才是要禁的）。
    #   豁免三条件同时满足才放行：net==GND、至少一端落在热焊盘上、长度 ≤ THERMAL_STUB_MAX。变异测试见 test_verify_route.py。
    # 热焊盘 = **落在 top_keep 矩形内**的 GND SMD 焊盘（U1 pin41）。pin1/pin40 也是 SMD GND，但在 pin 列上、
    #   top_keep 之外——若也算进去，从 pin1 出发的 70mil GND 线能伸进模组本体 30mil 而被豁免（变异测试抓到）。
    thermal = [(p["x"], p["y"]) for p in (u1["pads"] if u1 else [])
               if p.get("net") == "GND" and not p.get("hole") and top_keep and top_keep[0] <= p["x"] <= top_keep[2] and top_keep[1] <= p["y"] <= top_keep[3]]
    keep_all = [place["antenna_keepout_mil"]] + list(place.get("cutouts_mil", []))
    for a in lines:
        x1, y1, x2, y2, L, net = a["x1"], a["y1"], a["x2"], a["y2"], a["layer"], a["net"]
        is_thermal_stub = (net == "GND" and bool(thermal) and math.hypot(x2 - x1, y2 - y1) <= THERMAL_STUB_MAX
                           and (any(math.hypot(x1 - tx, y1 - ty) <= 1.0 for tx, ty in thermal)
                                or any(math.hypot(x2 - tx, y2 - ty) <= 1.0 for tx, ty in thermal)))
        n = max(2, int(math.hypot(x2 - x1, y2 - y1) / 10.0) + 1)
        # keepout 用整段解析距离（与采样无关）→ 在循环外算一次。之前放在采样循环里，每个采样点重复算 min(...)，白耗时间。
        kd = min(_seg_rect_dist(x1, y1, x2, y2, k) for k in keep_all)
        for i in range(n + 1):
            t = i / n
            px, py = x1 + (x2 - x1) * t, y1 + (y2 - y1) * t
            tag = f"{net} L{L} ({x1:.0f},{y1:.0f})-({x2:.0f},{y2:.0f})"
            if px < EDGE or py < EDGE or px > W - EDGE or py > H - EDGE:
                out["board"].append(f"{tag} 采样点 ({px:.0f},{py:.0f}) 进板边 keepout"); break
            if kd < EDGE:
                out["keepout"].append(f"{tag} 距切割区/天线区边 {kd:.1f} < {EDGE}"); break
            if L == 1 and top_keep and top_keep[0] <= px <= top_keep[2] and top_keep[1] <= py <= top_keep[3] and not is_thermal_stub:
                out["top_keep"].append(f"{tag} 采样点 ({px:.0f},{py:.0f}) 进模组本体顶层禁布区"); break
    for v in vias:
        tag = f"过孔 {v['net']} ({v['x']:.0f},{v['y']:.0f})"
        if v["x"] < EDGE or v["y"] < EDGE or v["x"] > W - EDGE or v["y"] > H - EDGE:
            out["board"].append(f"{tag} 进板边 keepout")
        if any(_rect_dist(v["x"], v["y"], k) < EDGE for k in keep_all):
            out["keepout"].append(f"{tag} 进切割区/天线区")
        for ref, q in pads.items():
            if q["net"] == v["net"]:
                continue
            gap = _shape_dist(v["x"], v["y"], q["shape"]) - v["dia"] / 2
            if gap < CLEAR - 0.01:
                out["via_pad"].append(f"{tag} ↔ {ref}({q['net'] or '无网'}) 铜间距 {gap:.1f} < {CLEAR}")
        # 过孔尺寸 ≥ 工程 DRC 规则 viaSize（下限见模块常量 / --via-min）。
        #   教训（2026-12-06 布线写入后真 DRC）：规划用 孔10/外20，自检 0 问题，真 DRC 报 96 条 Via Diameter。
        #   受控实验（r6/via_drc_experiment2.json）：10/20、11/24 报；12/24 起不报（当时规则 0.3/0.5）。这里按规则值断言，不按「实验没报」。
        if v["hole"] < vh_min - 0.01:
            out["via_size"].append(f"{tag} 孔径 {v['hole']:.1f}mil < 规则最小 {vh_min * MIL:.2f}mm({vh_min:.1f}mil)")
        if v["dia"] < vd_min - 0.01:
            out["via_size"].append(f"{tag} 外径 {v['dia']:.1f}mil < 规则最小 {vd_min * MIL:.2f}mm({vd_min:.1f}mil)")
    # 过孔-过孔孔缘距 ≥ hole2Hole 0.3mm（规则 Other Spacing；同网也算——真 DRC 不区分网络）。
    #   教训：A* 在 10mil 栅格留下「过孔 → 同层走 1 格 → 过孔」的锯齿，两孔圆心 10mil、孔缘距 <0，自检当时没有这条断言。
    for i in range(len(vias)):
        for j in range(i + 1, len(vias)):
            a, b = vias[i], vias[j]
            edge = math.hypot(a["x"] - b["x"], a["y"] - b["y"]) - a["hole"] / 2 - b["hole"] / 2
            if edge < HOLE2HOLE_MIL - 0.01:
                out["via_via"].append(f"过孔 {a['net']}({a['x']:.0f},{a['y']:.0f}) ↔ 过孔 {b['net']}({b['x']:.0f},{b['y']:.0f}) "
                                      f"孔缘距 {edge:.1f} < {HOLE2HOLE_MIL:.1f}mil(0.3mm)")
    for lk in route.get("links", []):
        a, b = lk["from"], lk["to"]
        if a in pads and b in pads and not _connected(pads, lines, vias, lk["net"], a, b):
            out["conn"].append(f"{lk['net']} {a}→{b} 同网线段未几何连通")
    # 过孔 ↔ 异网走线（铜间距 ≥ CLEAR）。教训（2026-12-06 route_v4）：via_pad 只查焊盘不查走线，
    #   J1 汇合过孔压在异网竖线上（铜间距 2.6 / −16.4）时本复核器报 0——盲区。过孔贯穿所有层，所以不分层查。
    for v in vias:
        for l in lines:
            if l["net"] == v["net"]:
                continue
            gap = _pt_seg(v["x"], v["y"], l["x1"], l["y1"], l["x2"], l["y2"]) - v["dia"] / 2 - l["w"] / 2
            if gap < CLEAR - 0.01:
                out["via_trace"].append(f"过孔 {v['net']} ({v['x']:.0f},{v['y']:.0f}) ↔ 走线 {l['net']} L{l['layer']} "
                                        f"({l['x1']:.0f},{l['y1']:.0f})-({l['x2']:.0f},{l['y2']:.0f}) 铜间距 {gap:.1f} < {CLEAR}")
    # 走线/过孔 ↔ 封装内「无网络多层铜圆」（layerId 12 的 FILL CIRCLE，data/footprint_coppers.json）。
    #   教训（2026-12-06 route_v5 真 DRC）：USB-C 两个中间固定脚孔是这样画的，不是 PAD，getAllPins 列不出、comps 里没有；
    #   规划器没登记 → VBUS 过孔/竖线压上去 → 真 DRC 报 Slot Region to Track/Via、Hole to Slot Region 10 条，本复核器报 0——盲区。
    #   铜圆贯穿全层、无网络 → 不分层、不分网查。规则：Slot Region to Track 0.3mm（11.81）/ to Via 0.152（6）。
    fp_cus = []
    for c in comps:
        fp = coppers.get("footprints", {}).get(c.get("fp")) if coppers else None
        if not fp:
            continue
        rot = math.radians(c.get("rot", 0))
        for o in fp["circles"]:
            rx, ry = o["cx"] * math.cos(rot) - o["cy"] * math.sin(rot), o["cx"] * math.sin(rot) + o["cy"] * math.cos(rot)
            fp_cus.append({"ref": c["d"], "x": c["x"] + rx, "y": c["y"] + ry, "r": o["r"]})
    for l in lines:
        for q in fp_cus:
            gap = _pt_seg(q["x"], q["y"], l["x1"], l["y1"], l["x2"], l["y2"]) - q["r"] - l["w"] / 2
            if gap < FP_CU_TRACE - 0.01:
                out["fp_cu"].append(f"走线 {l['net']} L{l['layer']} ({l['x1']:.0f},{l['y1']:.0f})-({l['x2']:.0f},{l['y2']:.0f}) ↔ {q['ref']} 封装铜圆"
                                    f"({q['x']:.0f},{q['y']:.0f} r{q['r']:.1f}) 铜间距 {gap:.1f} < {FP_CU_TRACE:.1f}")
    for v in vias:
        for q in fp_cus:
            gap = math.hypot(v["x"] - q["x"], v["y"] - q["y"]) - q["r"] - v["dia"] / 2
            if gap < FP_CU_VIA - 0.01:
                out["fp_cu"].append(f"过孔 {v['net']} ({v['x']:.0f},{v['y']:.0f}) ↔ {q['ref']} 封装铜圆({q['x']:.0f},{q['y']:.0f}) 铜间距 {gap:.1f} < {FP_CU_VIA:.1f}")
    return out


def render_svg(route: dict, comps: list, place: dict, layers, scale: float = 6.0, zoom=None) -> str:
    W, H = [v * MIL for v in place["board_mil"]]
    zx0, zy0 = (0.0, 0.0) if not zoom else (zoom[0], zoom[1])
    X = lambda x: (x * MIL - zx0) * scale
    Y = lambda y: (H - y * MIL + 4.0) * scale if not zoom else (zoom[3] - y * MIL) * scale
    vw = (W + 8) if not zoom else (zoom[2] - zoom[0])
    vh = (H + 12) if not zoom else (zoom[3] - zoom[1])
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{vw * scale:.0f}" height="{vh * scale:.0f}" font-family="sans-serif">',
         f'<rect width="100%" height="100%" fill="#111"/>',
         f'<rect x="{X(0):.1f}" y="{Y(place["board_mil"][1]):.1f}" width="{W * scale:.1f}" height="{H * scale:.1f}" fill="#0a1a2a" stroke="#d020f0" stroke-width="2"/>']
    for c in comps:                      # 焊盘（全部层叠加，浅色）
        for p in c["pads"]:
            r = _pad_rect(p, c.get("rot") or 0.0)
            o.append(f'<rect x="{X(r[0]):.1f}" y="{Y(r[3]):.1f}" width="{(r[2] - r[0]) * MIL * scale:.1f}" '
                     f'height="{(r[3] - r[1]) * MIL * scale:.1f}" fill="#888" fill-opacity="0.55"/>')
    for k in [place["antenna_keepout_mil"]] + list(place.get("cutouts_mil", [])):
        o.append(f'<rect x="{X(k[0]):.1f}" y="{Y(k[3]):.1f}" width="{(k[2] - k[0]) * MIL * scale:.1f}" '
                 f'height="{(k[3] - k[1]) * MIL * scale:.1f}" fill="none" stroke="orange" stroke-width="1.5" stroke-dasharray="5,4"/>')
    for l in route["lines"]:
        if l["layer"] not in layers:
            continue
        o.append(f'<line x1="{X(l["x1"]):.1f}" y1="{Y(l["y1"]):.1f}" x2="{X(l["x2"]):.1f}" y2="{Y(l["y2"]):.1f}" '
                 f'stroke="{LCOL.get(l["layer"], "#fff")}" stroke-width="{max(0.8, l["w"] * MIL * scale):.2f}" '
                 f'stroke-opacity="{0.95 if l["layer"] in layers else 0.25}" stroke-linecap="round"><title>{l["net"]} {LNAME.get(l["layer"])}</title></line>')
    for v in route["vias"]:
        o.append(f'<circle cx="{X(v["x"]):.1f}" cy="{Y(v["y"]):.1f}" r="{v["dia"] / 2 * MIL * scale:.2f}" fill="#fff" stroke="#000" stroke-width="0.5"><title>via {v["net"]}</title></circle>')
    for c in comps:                      # 位号
        if c["d"].startswith(("SW", "D")):
            continue
        o.append(f'<text x="{X(c["x"]):.1f}" y="{Y(c["y"]) - 14:.1f}" font-size="10" fill="#fff" text-anchor="middle" paint-order="stroke" stroke="#000" stroke-width="2.5">{c["d"]}</text>')
    for x in (range(0, int(W) + 1, 20) if not zoom else []):
        o.append(f'<text x="{X(x / MIL):.1f}" y="{(H + 10) * scale:.1f}" font-size="11" fill="#ccc" text-anchor="middle">{x}</text>')
    for y in (range(0, int(H) + 1, 20) if not zoom else []):
        o.append(f'<text x="{X(0) - 16:.1f}" y="{Y(y / MIL) + 4:.1f}" font-size="11" fill="#ccc" text-anchor="end">{y}</text>')
    o.append(f'<text x="10" y="18" font-size="14" fill="#fff">pcb_route {W:.1f}×{H:.1f} mm  '
             + "  ".join(f'<tspan fill="{LCOL[L]}">{LNAME[L]}</tspan>' for L in layers)
             + f'  线 {len(route["lines"])} 段  过孔 {len(route["vias"])}  单位 mm</text>')
    o.append("</svg>")
    return "\n".join(o)


def svg_to_png(svg: Path, png: Path, width: int, height: int) -> bool:
    edge = next((p for p in EDGE_CANDIDATES if Path(p).exists()), None)
    if not edge:
        return False
    url = "file:///" + str(svg.resolve()).replace("\\", "/")
    subprocess.run([edge, "--headless", "--disable-gpu", "--hide-scrollbars", f"--window-size={width},{height}",
                    f"--screenshot={png}", url], capture_output=True, timeout=60)
    return png.exists()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--route", required=True, help="pcb_route.py 输出")
    ap.add_argument("--comps", required=True, help="pcb_route.py 同一份 comps")
    ap.add_argument("--place", required=True, help="pcb_route.py 同一份 place")
    ap.add_argument("--out", required=True, help="输出 .svg")
    ap.add_argument("--png", default=None, help="可选：同时输出 .png（需 Edge）")
    ap.add_argument("--layers", default="all", help="top,bot,in1,in2 逗号分隔，或 all")
    ap.add_argument("--scale", type=float, default=6.0)
    ap.add_argument("--zoom", default=None, help="x0,y0,x1,y1（mm）：只画这个窗口")
    ap.add_argument("--no-verify", action="store_true", help="只画图不复核")
    ap.add_argument("--via-min", default=None,
                    help="过孔下限 覆盖，格式 孔mm,外径mm（须与工程 DRC 规则当前值一致；缺省=模块常量 0.2,0.45）")
    ap.add_argument("--coppers", default=str(Path(__file__).resolve().parent.parent / "data" / "footprint_coppers.json"),
                    help="封装多层铜圆数据（scan_footprint_coppers.py 生成）")
    ns = ap.parse_args(argv)
    route = json.loads(Path(ns.route).read_text(encoding="utf-8"))
    comps = json.loads(Path(ns.comps).read_text(encoding="utf-8"))
    place = json.loads(Path(ns.place).read_text(encoding="utf-8"))
    m = {"top": 1, "bot": 2, "in1": 15, "in2": 16}
    layers = [1, 2, 15, 16] if ns.layers == "all" else [m[s.strip().lower()] for s in ns.layers.split(",")]
    zoom = [float(v) for v in ns.zoom.split(",")] if ns.zoom else None
    Path(ns.out).write_text(render_svg(route, comps, place, layers, ns.scale, zoom), encoding="utf-8")
    print(f"SVG → {ns.out}")
    if ns.png:
        W, H = [v * MIL for v in place["board_mil"]]
        if zoom:
            W, H = zoom[2] - zoom[0], zoom[3] - zoom[1]
        ok = svg_to_png(Path(ns.out), Path(ns.png), int((W + 8) * ns.scale), int((H + 12) * ns.scale))
        print(("PNG → " + ns.png) if ok else "[warn] 未找到 Edge，未生成 PNG")
    if ns.no_verify:
        return 0
    # 封装多层铜圆数据：与 pcb_route.py 同一份 data/footprint_coppers.json（scan_footprint_coppers.py 生成）
    coppers = json.loads(Path(ns.coppers).read_text(encoding="utf-8")) if ns.coppers and Path(ns.coppers).exists() else None
    vh = vd = None
    if ns.via_min:
        try:
            vh_mm, vd_mm = (float(s) for s in ns.via_min.split(","))
        except ValueError:
            ap.error("--via-min 格式应为 孔mm,外径mm，例如 0.2,0.45")
        vh, vd = vh_mm / MIL, vd_mm / MIL
        print(f"过孔下限（--via-min 覆盖）：孔 {vh_mm}mm / 外径 {vd_mm}mm")
    res = verify(route, comps, place, coppers, vh, vd)
    nbad = sum(len(v) for v in res.values())
    print(f"独立复核：连通 {len(res['conn'])}  模组顶层禁布 {len(res['top_keep'])}  切割/天线区 {len(res['keepout'])}  "
          f"板边 {len(res['board'])}  过孔-焊盘 {len(res['via_pad'])}  过孔-走线 {len(res['via_trace'])}  过孔尺寸 {len(res['via_size'])}  过孔-过孔 {len(res['via_via'])}  封装铜圆 {len(res['fp_cu'])}  → 违规 {nbad}")
    for k, v in res.items():
        for i in v[:15]:
            print(f"  ! [{k}] {i}")
    return 0 if nbad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
