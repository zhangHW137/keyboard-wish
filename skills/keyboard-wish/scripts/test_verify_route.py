#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply_pcb_route.verify() 的变异测试（不连 EDA，纯几何）。每改 verify / _coverage 必须跑，退出码 0 才算过。

用法：python test_verify_route.py --route <route_plan.json>
覆盖的变异（每条都必须被抓住；「不误报」项必须无 problem）：
  良性（不误报）：理想回读 / 原生合并（共线相邻段并成一段）/ 原生分割（每段从中点劈开）/ 段方向颠倒
  恶性（抓住）  ：缺一段 / 线偏移 50mil / 线偏移 12mil（刚超 tol）/ 写短 30% / 旧线残留 / 并列覆盖率 / 平行偏移 10mil 旧线 / 写错层
                  缺过孔 / 多余过孔 / 过孔偏移 20mil
历史：2026-12-06 这组测试抓到 3 个真 bug——sorted(dict) 崩溃、共线判定用了「到线段距离」、方向容差 1e-6 过严。
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import apply_pcb_route as m  # noqa: E402


def board_of(L, vias):
    return {"lines": [dict(l, id=f"l{i}") for i, l in enumerate(L)],
            "vias": [dict(v, id=f"v{i}") for i, v in enumerate(vias)]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--route", required=True)
    ns = ap.parse_args(argv)
    route = json.loads(Path(ns.route).read_text(encoding="utf-8"))
    R, V0 = route["lines"], route["vias"]
    results = []

    def ok(tag, cond, info=""):
        results.append((tag, bool(cond)))
        print(("  ✓ " if cond else "  ✗ FAIL ") + tag + ("" if cond else "  " + str(info)[:300]))

    p, _ = m.verify(board_of(R, V0), route); ok("理想回读 不误报", not p, p)
    # 原生合并：找一对同网络同层**共线**相邻段（端点相接且方向相同）并成一段。
    # 只挑共线的：L 形拐角的两段 EDA 不会合并，把它们连成斜线不是合法回读形态（第一版测试挑到拐角对，误以为是 verify 的 bug）。
    merged = None
    for i, a in enumerate(R):
        La = m._dist(a["x1"], a["y1"], a["x2"], a["y2"])
        if La < 20:
            continue
        ua = ((a["x2"] - a["x1"]) / La, (a["y2"] - a["y1"]) / La)
        for j, b in enumerate(R):
            if i >= j or a["net"] != b["net"] or a["layer"] != b["layer"]:
                continue
            Lb = m._dist(b["x1"], b["y1"], b["x2"], b["y2"])
            if Lb < 20:
                continue
            ub = ((b["x2"] - b["x1"]) / Lb, (b["y2"] - b["y1"]) / Lb)
            if abs(abs(ua[0] * ub[0] + ua[1] * ub[1]) - 1.0) > 1e-4:
                continue                                   # 不共线
            touching = any(m._dist(p[0], p[1], q[0], q[1]) < 0.5 for p in ((a["x1"], a["y1"]), (a["x2"], a["y2"]))
                           for q in ((b["x1"], b["y1"]), (b["x2"], b["y2"])))
            if touching:
                merged = (i, j, a, b); break
        if merged: break
    if not merged:
        ok("原生合并 用例存在", False, "规划里找不到共线相邻段对（测试数据问题）")
    else:
        i, j, a, b = merged
        far = lambda p, q: m._dist(*p, *q)
        pts = [(a["x1"], a["y1"]), (a["x2"], a["y2"]), (b["x1"], b["y1"]), (b["x2"], b["y2"])]
        e1, e2 = max(((p, q) for p in pts for q in pts if p is not q), key=lambda pq: far(*pq))
        L = [l for k, l in enumerate(R) if k not in (i, j)] + [{"net": a["net"], "layer": a["layer"], "x1": e1[0], "y1": e1[1], "x2": e2[0], "y2": e2[1], "w": a["w"]}]
        p, _ = m.verify(board_of(L, V0), route); ok(f"原生合并 不误报（{a['net']} L{a['layer']} 段{i}+{j}）", not p, p)
    L = []
    for l in R:
        mx, my = (l["x1"] + l["x2"]) / 2, (l["y1"] + l["y2"]) / 2
        L += [dict(l, x2=mx, y2=my), dict(l, x1=mx, y1=my)]
    p, _ = m.verify(board_of(L, V0), route); ok("原生分割（全部劈开）不误报", not p, p)
    L = copy.deepcopy(R); l = L[40]; L[40] = dict(l, x1=l["x2"], y1=l["y2"], x2=l["x1"], y2=l["y1"])
    p, _ = m.verify(board_of(L, V0), route); ok("段方向颠倒 不误报", not p, p)

    L = copy.deepcopy(R); L.pop(10); p, _ = m.verify(board_of(L, V0), route); ok("缺一段 抓住", any("未落到板上" in x for x in p), p[:1])
    L = copy.deepcopy(R); L[20]["y1"] += 50; L[20]["y2"] += 50; p, _ = m.verify(board_of(L, V0), route); ok("线偏移 50mil 抓住", bool(p), p[:1])
    L = copy.deepcopy(R); L[21]["y1"] += 12; L[21]["y2"] += 12; p, _ = m.verify(board_of(L, V0), route); ok("线偏移 12mil 抓住", bool(p), p[:1])
    L = copy.deepcopy(R); l = L[30]; L[30] = dict(l, x2=l["x1"] + (l["x2"] - l["x1"]) * 0.7, y2=l["y1"] + (l["y2"] - l["y1"]) * 0.7)
    p, _ = m.verify(board_of(L, V0), route); ok("写短 30% 抓住", any("未落到板上" in x for x in p), p[:1])
    L = copy.deepcopy(R); L.append({"net": "3V3", "layer": 1, "x1": 100.0, "y1": 2800.0, "x2": 900.0, "y2": 2800.0, "w": 10.0})
    p, _ = m.verify(board_of(L, V0), route); ok("旧线残留 抓住", any("未被规划覆盖" in x for x in p), p[:1])
    L = copy.deepcopy(R); L += [{"net": "3V3", "layer": 1, "x1": 100.0, "y1": 2800.0, "x2": 900.0, "y2": 2800.0, "w": 10.0},
                              {"net": "3V3", "layer": 1, "x1": 100.0, "y1": 2700.0, "x2": 900.0, "y2": 2700.0, "w": 10.0}]
    p, _ = m.verify(board_of(L, V0), route); ok("并列覆盖率不崩", any("未被规划覆盖" in x for x in p), p[:1])
    L = copy.deepcopy(R); L.append({"net": "COL0", "layer": 2, "x1": 6140.0, "y1": 460.0, "x2": 6820.0, "y2": 460.0, "w": 10.0})
    p, _ = m.verify(board_of(L, V0), route); ok("平行偏移 10mil 旧线 抓住", any("未被规划覆盖" in x for x in p), p[:1])
    L = copy.deepcopy(R); L[50] = dict(L[50], layer=16 if L[50]["layer"] != 16 else 1); p, _ = m.verify(board_of(L, V0), route); ok("线写错层 抓住", bool(p), p[:1])
    for tag, mut in (("缺过孔", lambda bv: bv.pop(5)),
                     ("多余过孔", lambda bv: bv.append(dict(bv[0], id="zz", x=bv[0]["x"] + 300))),
                     ("过孔偏移 20mil", lambda bv: bv.__setitem__(7, dict(bv[7], x=bv[7]["x"] + 20)))):
        V = copy.deepcopy(V0); mut(V); p, _ = m.verify(board_of(R, V), route); ok(tag + " 抓住", any("过孔" in x for x in p), p[:1])
    # 过孔尺寸（板上旧 10/20 与规划同坐标——实战：板上过孔是旧版，只配坐标会把「没写进去」当成「已写」）
    for tag, mut in (("过孔孔径 10 冒充 12", lambda bv: bv.__setitem__(3, dict(bv[3], hole=10.0))),
                     ("过孔外径 20 冒充 24", lambda bv: bv.__setitem__(3, dict(bv[3], dia=20.0))),
                     ("全部过孔 10/20 冒充", lambda bv: [bv.__setitem__(i, dict(v, hole=10.0, dia=20.0)) for i, v in enumerate(bv)])):
        V = copy.deepcopy(V0); mut(V); p, _ = m.verify(board_of(R, V), route)
        ok(tag + " 抓住", any("尺寸不符" in x for x in p), p[:1])
    V = copy.deepcopy(V0)
    for v in V:                       # 回读抖动 0.3mil 不算尺寸不符（容差 0.5）
        v["hole"] += 0.3; v["dia"] -= 0.3
    p, _ = m.verify(board_of(R, V), route); ok("过孔尺寸回读抖动 0.3mil 不误报", not p, p)

    bad = [t for t, c in results if not c]
    print(f"\n{len(results) - len(bad)}/{len(results)} 通过" + ("" if not bad else "；失败: " + ", ".join(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
