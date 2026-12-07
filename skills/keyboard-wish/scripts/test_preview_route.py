#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""preview_route.verify()（独立复核器）的变异测试。不连 EDA，纯几何。

为什么要有这个脚本：复核器是布线写入前的最后一道闸，「复核 0」必须可信。
规则「每加一条断言必须做变异测试」——此前复核器的变异只在会话里临时跑过，没沉淀；
2026-12-07 加「热焊盘引线豁免」「keepout 欧氏距离」两条规则时一并固化为脚本。

用法：python test_preview_route.py --route <route_plan.json> --comps <comps.json> --place <place.json>
退出码：0 全部通过；1 有失败。

每组测试 = 一个「恶性变异」（必须被抓住）+ 必要的「良性」（不得误报）。
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import preview_route as m  # noqa: E402


def total(out):
    return sum(len(v) for v in out.values())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--route", required=True)
    ap.add_argument("--comps", required=True)
    ap.add_argument("--place", required=True)
    ns = ap.parse_args(argv)
    route = json.loads(Path(ns.route).read_text(encoding="utf-8"))
    comps = json.loads(Path(ns.comps).read_text(encoding="utf-8"))
    place = json.loads(Path(ns.place).read_text(encoding="utf-8"))
    R0, V0 = route["lines"], route["vias"]
    results = []

    def ok(tag, cond, info=""):
        results.append((tag, bool(cond)))
        print(("  ✓ " if cond else "  ✗ FAIL ") + tag + ("" if cond else "  " + str(info)[:300]))

    def run(L, V):
        return m.verify({"lines": L, "vias": V}, comps, place)

    base = run(copy.deepcopy(R0), copy.deepcopy(V0))
    ok("基线（当前规划）复核 0", total(base) == 0, {k: v[:1] for k, v in base.items() if v})

    # ---------- 1) 模组本体顶层禁布：信号线横穿必须抓；热焊盘 GND 短引线豁免 ----------
    u1 = next(c for c in comps if c["d"] == "U1")
    xs = [p["x"] for p in u1["pads"]]; ys = [p["y"] for p in u1["pads"]]
    kx0, ky0, kx1, ky1 = min(xs) + 40, min(ys) + 40, max(xs) - 40, max(ys) - 40
    cx, cy = (kx0 + kx1) / 2, (ky0 + ky1) / 2
    L = copy.deepcopy(R0)
    L.append({"net": "3V3", "layer": 1, "x1": kx0 - 10, "y1": cy, "x2": kx1 + 10, "y2": cy, "w": 10})
    o = run(L, V0); ok("信号线横穿模组本体顶层 抓住", o["top_keep"], o["top_keep"][:1])
    L = copy.deepcopy(R0)
    L.append({"net": "GND", "layer": 1, "x1": kx0 - 10, "y1": cy, "x2": kx1 + 10, "y2": cy, "w": 10})
    o = run(L, V0); ok("GND 长线横穿模组本体（不是热焊盘引线）抓住", o["top_keep"], o["top_keep"][:1])
    # 热焊盘必须取 top_keep 矩形内的（pin41）。pin1/pin40 也是 SMD GND 但在矩形外，用它们构造的变异抓不到
    #   （第一版测试因此 3 项「失败」——是变异构造错，不是断言坏；同时暴露复核器把 pin1/40 也当热焊盘的漏洞，已收紧）。
    th = next(p for p in u1["pads"] if p.get("net") == "GND" and not p.get("hole")
              and kx0 <= p["x"] <= kx1 and ky0 <= p["y"] <= ky1)
    # 良性：热焊盘 → 旁 20mil 的 GND 过孔引线（不过孔，只看线；孔另放）→ 不报 top_keep
    L = copy.deepcopy(R0)
    stub = {"net": "GND", "layer": 1, "x1": th["x"], "y1": th["y"], "x2": th["x"] + 20, "y2": th["y"], "w": 10}
    L.append(stub)
    o = run(L, V0); ok("热焊盘 → 邻近 GND 过孔 短引线 不误报", not o["top_keep"], o["top_keep"][:1])
    # 恶性：同一条线但不是 GND（换成异网名）→ 抓
    L = copy.deepcopy(R0); L.append(dict(stub, net="3V3"))
    o = run(L, V0); ok("热焊盘位置但异网 短线 抓住", o["top_keep"], o["top_keep"][:1])
    # pin1/pin40 是 SMD GND 但在 top_keep 外（右下/左下角外侧）——它们**不得**被当成热焊盘。
    #   几何上从 pin1 出发的单段直线进不了 top_keep（x=6769 > 本体右缘 6729，y=300 < 下缘 340），无法用「线」做变异；
    #   改为直接断言豁免判定：一端在 pin1 的 GND 短线 is_thermal_stub 必须为 False（用横穿本体的长线不现实，故用间接法：
    #   把一条 GND 短线放在热焊盘旁但不接任何热焊盘 → 上面「GND 短线不接热焊盘 抓住」已覆盖同一路径）。
    #   这里补一条：GND 短线一端在 pin40 正上方 5mil（pin40 不算热焊盘）且伸进本体 → 必须抓。
    pin40 = next(p for p in u1["pads"] if p.get("net") == "GND" and not p.get("hole") and p["x"] < kx0)
    L = copy.deepcopy(R0); L.append({"net": "GND", "layer": 1, "x1": pin40["x"] + 45, "y1": pin40["y"] + 45, "x2": pin40["x"] + 45, "y2": pin40["y"] + 45 + 65, "w": 10})
    o = run(L, V0); ok("热焊盘阵列外、pin40 斜上方的 GND 竖线伸进本体 抓住", o["top_keep"], o["top_keep"][:1])
    # 恶性：GND 但两端都不在热焊盘上（平移 100）→ 抓
    L = copy.deepcopy(R0); L.append(dict(stub, x1=stub["x1"] + 100, x2=stub["x2"] + 100))
    o = run(L, V0); ok("GND 短线不接热焊盘 抓住", o["top_keep"], o["top_keep"][:1])
    # 恶性：GND 接热焊盘但超长（> THERMAL_STUB_MAX）→ 抓
    L = copy.deepcopy(R0); L.append(dict(stub, x2=stub["x1"] + m.THERMAL_STUB_MAX + 10))
    o = run(L, V0); ok("GND 接热焊盘但引线超长 抓住", o["top_keep"], o["top_keep"][:1])

    # ---------- 2) 切割区/天线区：欧氏距离 < EDGE 抓；凹角外对角 ≥ EDGE 不误报 ----------
    keep = [place["antenna_keepout_mil"]] + list(place.get("cutouts_mil", []))
    k = place.get("cutouts_mil", [[None]])[0] if place.get("cutouts_mil") else place["antenna_keepout_mil"]
    kx0, ky0, kx1, ky1 = k
    W, H = place["board_mil"]
    # 良性：从凹角外对角方向经过、中心线距角 = EDGE+8 的短线
    d = m.EDGE + 8
    L = copy.deepcopy(R0)
    L.append({"net": "3V3", "layer": 15, "x1": kx0 - d - 30, "y1": ky1 + d - 30, "x2": kx0 - d + 30, "y2": ky1 + d + 30, "w": 10})
    o = run(L, V0); ok("凹角外对角 距离 ≥ EDGE 的线 不误报（keepout）", not o["keepout"], o["keepout"][:1])
    # 恶性：同方向但距角 EDGE−6 → 抓
    d = m.EDGE - 6
    L = copy.deepcopy(R0)
    L.append({"net": "3V3", "layer": 15, "x1": kx0 - d - 30, "y1": ky1 + d - 30, "x2": kx0 - d + 30, "y2": ky1 + d + 30, "w": 10})
    o = run(L, V0); ok("凹角外对角 距离 < EDGE 的线 抓住", o["keepout"], o["keepout"][:1])
    # 恶性：线进天线区内部
    L = copy.deepcopy(R0)
    ak = place["antenna_keepout_mil"]
    L.append({"net": "3V3", "layer": 15, "x1": ak[0] + 30, "y1": ak[1] + 30, "x2": ak[2] - 30, "y2": ak[1] + 30, "w": 10})
    o = run(L, V0); ok("线进天线区 抓住", o["keepout"], o["keepout"][:1])
    V = copy.deepcopy(V0); V.append({"net": "3V3", "x": ak[0] + 50, "y": ak[1] + 50, "hole": 12, "dia": 24})
    o = run(R0, V); ok("过孔进天线区 抓住", o["keepout"], o["keepout"][:1])
    # 恶性：过孔在切割区凹角外、距角 EDGE−5
    V = copy.deepcopy(V0); V.append({"net": "3V3", "x": kx0 - (m.EDGE - 5) * 0.7071, "y": ky1 + (m.EDGE - 5) * 0.7071, "hole": 12, "dia": 24})
    o = run(R0, V); ok("过孔距切割区角 < EDGE 抓住", o["keepout"], o["keepout"][:1])

    # ---------- 3) 过孔尺寸（工程规则 孔 ≥0.2 / 外径 ≥0.45mm，嘉立创四/六层工艺值，2026-12-07）----------
    #   旧用例「10/20 抓住」在新阈值下合法（10>7.87、20>17.72）→ 改为「低于新阈值才抓」+「J1 小过孔不误报」两条边界用例。
    V = copy.deepcopy(V0); V[3] = dict(V[3], hole=7.0, dia=17.0)
    o = run(R0, V); ok("过孔 7/17（< 0.2/0.45mm）抓住", o["via_size"], o["via_size"][:1])
    V = copy.deepcopy(V0); V[3] = dict(V[3], hole=10.0, dia=24.0)       # 孔够、外径够 → 合法
    o = run(R0, V); ok("过孔 10/24（孔径达标外径达标）不误报", not o["via_size"], o["via_size"][:1])
    V = copy.deepcopy(V0); V[3] = dict(V[3], hole=12.0, dia=19.0)       # 孔够、外径 19 > 17.72 → 合法
    o = run(R0, V); ok("过孔 12/19 不误报（外径 19>17.72 工艺下限）", not o["via_size"], o["via_size"][:1])
    V = copy.deepcopy(V0); V[3] = dict(V[3], hole=12.0, dia=17.0)       # 孔够、外径不够 → 抓
    o = run(R0, V); ok("过孔 12/17 外径不足 抓住", o["via_size"], o["via_size"][:1])
    V = copy.deepcopy(V0)
    for v in V:
        v["hole"], v["dia"] = 12.0, 24.0
    o = run(R0, V); ok("过孔全部 12/24 不误报", not o["via_size"], o["via_size"][:1])
    V = copy.deepcopy(V0); V[3] = dict(V[3], hole=7.874, dia=17.717)    # J1 扇出小过孔（0.2/0.45mm 精确换算）
    o = run(R0, V); ok("J1 小过孔 0.2/0.45mm 不误报", not o["via_size"], o["via_size"][:1])
    # --via-min 覆盖：按旧模板值 0.3/0.5 复核 → J1 小过孔必须被抓
    V = copy.deepcopy(V0); V[3] = dict(V[3], hole=7.874, dia=17.717)
    o = m.verify({"lines": R0, "vias": V}, comps, place, None, 0.3 / m.MIL, 0.5 / m.MIL)
    ok("--via-min 0.3,0.5 时 J1 小过孔 抓住", o["via_size"], o["via_size"][:1])
    #   报文里的阈值文字必须随 --via-min 变（孔、外径各在一条报文里，分开查）
    ok("--via-min 0.3,0.5 时报文含正确阈值文字",
       any("0.30mm" in x for x in o["via_size"]) and any("0.50mm" in x for x in o["via_size"]), o["via_size"][:2])
    #   按旧模板值复核**整板**：v13 规划里本来就含 4 个 J1 小过孔（USB_DP/USB_DN，位于 J1 下方）→ 它们被抓是对的；
    #   其余过孔全是 12/24 → 必须一条不报。只放过「J1 四孔」这 4 处。
    V = copy.deepcopy(route["vias"])
    o = m.verify({"lines": R0, "vias": V}, comps, place, None, 0.3 / m.MIL, 0.5 / m.MIL)
    j1 = [x for x in o["via_size"] if "USB_D" in x]
    ok("--via-min 0.3,0.5 时 整板只剩 J1 四孔被抓", len(o["via_size"]) == 8 and len(j1) == 8, o["via_size"][:3])
    ok("--via-min 0.3,0.5 时 过孔 12/24 不误报", not [x for x in o["via_size"] if "USB_D" not in x], o["via_size"][:1])

    # ---------- 4) 过孔 ↔ 异网走线 ----------
    v0 = V0[0]
    L = copy.deepcopy(R0)
    L.append({"net": "COL5" if v0["net"] != "COL5" else "COL4", "layer": 15, "x1": v0["x"] - 100, "y1": v0["y"] + 8, "x2": v0["x"] + 100, "y2": v0["y"] + 8, "w": 10})
    o = run(L, V0); ok("异网走线距过孔中心 8mil 抓住（铜间距 8−12−5 <0）", o["via_trace"], o["via_trace"][:1])
    L = copy.deepcopy(R0)
    L.append({"net": "COL5" if v0["net"] != "COL5" else "COL4", "layer": 15, "x1": v0["x"] - 100, "y1": v0["y"] + 24, "x2": v0["x"] + 100, "y2": v0["y"] + 24, "w": 10})
    o = run(L, V0); ok("异网走线距过孔中心 24mil 抓住（铜间距 24−12−5=7 ≥6 实为合规，此处看是否误报）", not o["via_trace"], o["via_trace"][:1])

    # ---------- 5) 封装铜圆 ----------
    coppers = None
    cp = HERE.parent / "data" / "footprint_coppers.json"
    if cp.exists():
        coppers = json.loads(cp.read_text(encoding="utf-8"))
    if coppers and coppers.get("footprints"):
        fp = next(iter(coppers["footprints"].values()))
        if fp.get("circles") and fp.get("designators"):
            ref = fp["designators"][0]
            c = next((q for q in comps if q["d"] == ref), None)
            if c:
                import math
                rot = math.radians(c.get("rot", 0))
                o0 = fp["circles"][0]
                px = c["x"] + o0["cx"] * math.cos(rot) - o0["cy"] * math.sin(rot)
                py = c["y"] + o0["cx"] * math.sin(rot) + o0["cy"] * math.cos(rot)
                V = copy.deepcopy(V0); V.append({"net": "3V3", "x": px, "y": py, "hole": 12, "dia": 24})
                o = m.verify({"lines": R0, "vias": V}, comps, place, coppers); ok("过孔压封装铜圆 抓住", o["fp_cu"], o["fp_cu"][:1])
                L = copy.deepcopy(R0)
                L.append({"net": "3V3", "layer": 15, "x1": px - 200, "y1": py, "x2": px + 200, "y2": py, "w": 10})
                o = m.verify({"lines": L, "vias": V0}, comps, place, coppers); ok("走线穿封装铜圆 抓住", o["fp_cu"], o["fp_cu"][:1])
    bad = [t for t, c in results if not c]
    print(f"\n{len(results) - len(bad)}/{len(results)} 通过" + ("" if not bad else "；失败: " + ", ".join(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
