#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""preview_route._connected 的 T 型搭接测试（2026-12-12，ECR-005 §4 第 7 步）。

背景：USB 受控差分对的主干从 J1 汇合线的**中点**出发（T 型搭接）——
  汇合线 x 6269.7→6309.1，主干起于 6289.4。原 _connected 只比「端点对端点」，
  把这条物理上完全连通的链路判成「同网线段未几何连通」。
  误报比漏报更危险：它会逼着人去改本来正确的布线，或让人习惯性忽略 conn 告警。

必须同时满足：
  良性（不误报）：同层 T 型搭接 / 端点相接 / 过孔换层 / 端点落在焊盘上
  恶性（抓住）  ：真正断开（缺一段）/ T 型但错层（无线身重叠）/ 端点落在线身但线身有缺口
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import preview_route as P  # noqa: E402

results = []


def ok(tag, cond, info=""):
    results.append((tag, bool(cond)))
    print(("  ✓ " if cond else "  ✗ FAIL ") + tag + ("" if cond else "  " + str(info)[:200]))


def pad(name, x, y, net, w=20.0, h=50.0, layers=(1,)):
    return {name: {"x": x, "y": y, "rect": (x - w / 2, y - h / 2, x + w / 2, y + h / 2),
                   "shape": ("rect", w, h, 0.0, 0.0), "layers": list(layers), "net": net, "th": len(layers) > 1}}


def seg(x1, y1, x2, y2, layer=1, w=10.0, net="N"):
    return {"net": net, "layer": layer, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "w": w}


def via(x, y, net="N"):
    return {"net": net, "x": x, "y": y, "hole": 12.0, "dia": 24.0}


print("== 良性：不误报 ==")
# ① 同层 T 型搭接（USB 差分对真实形态）
pads = {**pad("A", 100, 1000, "N"), **pad("B", 700, 100, "N")}
lines = [seg(100, 1000, 100, 900),          # A 竖下
         seg(100, 900, 400, 900),           # 汇合横线
         seg(250, 900, 700, 900),           # 主干：起点 250 落在汇合线**中点**
         seg(700, 900, 700, 100)]           # 进 B
ok("同层 T 型搭接（主干起于汇合线中点）判连通", P._connected(pads, lines, [], "N", "A", "B"))

# ② 纯端点相接（L 形）
lines2 = [seg(100, 1000, 100, 900), seg(100, 900, 700, 900), seg(700, 900, 700, 100)]
ok("端点相接（L 形）判连通", P._connected(pads, lines2, [], "N", "A", "B"))

# ③ 过孔换层
pads3 = {**pad("A", 100, 1000, "N"), **pad("B", 700, 100, "N")}
lines3 = [seg(100, 1000, 100, 900), seg(100, 900, 400, 900, layer=15),
          seg(400, 900, 700, 900, layer=15), seg(700, 900, 700, 100, layer=1)]
vias3 = [via(100, 900), via(700, 900)]
ok("过孔换层判连通", P._connected(pads3, lines3, vias3, "N", "A", "B"))

# ④ 异层 T 型搭接 + 过孔（主干在 L15 起于 L1 汇合线中点，该点有过孔）
#   注意：B 焊盘是 SMD（layers=[1]），终点段必须回到 L1，否则 goals 为空——这是测试用例自身的坑，
#   不是 _connected 的问题（第一版就踩了：终点段留在 L15 → on_pad 判 False）。
lines4 = [seg(100, 1000, 100, 900), seg(100, 900, 400, 900),
          seg(250, 900, 700, 900, layer=15), seg(700, 900, 700, 100, layer=1)]
vias4 = [via(250, 900), via(700, 900)]
ok("异层 T 型搭接 + 该点有本网过孔 判连通", P._connected(pads3, lines4, vias4, "N", "A", "B"))

print("== 恶性：必须抓住 ==")
# ⑤ 真正缺一段
lines5 = [seg(100, 1000, 100, 900), seg(100, 900, 400, 900), seg(700, 900, 700, 100)]
ok("缺主干段 → 判未连通", not P._connected(pads, lines5, [], "N", "A", "B"))

# ⑥ T 型但错层且无过孔（线身重叠但层不同、无过孔）→ 物理断路
lines6 = [seg(100, 1000, 100, 900), seg(100, 900, 400, 900, layer=1),
          seg(250, 900, 700, 900, layer=15), seg(700, 900, 700, 100, layer=1)]
ok("T 型但错层且无过孔 → 判未连通（物理断路）",
   not P._connected(pads3, lines6, [], "N", "A", "B"))

# ⑦ 主干起点离汇合线太远（> TOL）→ 未连通
lines7 = [seg(100, 1000, 100, 900), seg(100, 900, 400, 900),
          seg(400 + P.TOL + 5, 900, 700, 900), seg(700, 900, 700, 100)]
ok(f"主干起点距汇合线端点 > TOL({P.TOL}) → 判未连通",
   not P._connected(pads, lines7, [], "N", "A", "B"))

# ⑧ 过孔属异网 → 不能当连通
lines8 = [seg(100, 1000, 100, 900), seg(100, 900, 400, 900, layer=15),
          seg(400, 900, 700, 900, layer=15), seg(700, 900, 700, 100, layer=1)]
ok("过孔属异网 → 判未连通", not P._connected(pads3, lines8, [via(100, 900, net="OTHER"), via(700, 900, net="OTHER")], "N", "A", "B"))

# ⑨ 端点不落在焊盘上 → 未连通
pads9 = {**pad("A", 100, 1000, "N"), **pad("B", 900, 900, "N")}
lines9 = [seg(100, 1000, 100, 900), seg(100, 900, 400, 900)]
ok("终点焊盘无任何线段 → 判未连通", not P._connected(pads9, lines9, [], "N", "A", "B"))

bad = [t for t, c in results if not c]
print(f"\n{len(results) - len(bad)}/{len(results)} 通过" + ("" if not bad else "；失败: " + ", ".join(bad)))
sys.exit(1 if bad else 0)
