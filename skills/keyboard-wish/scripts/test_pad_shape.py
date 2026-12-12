# -*- coding: utf-8 -*-
"""_pad_shape（焊盘形状 → 栅格障碍近似）的回归测试 + 变异测试。不连 EDA，纯几何。

背景（2026-12-07，route_v14 独立复核抓到）：POLYGON 焊盘的顶点是板上**绝对坐标**，偏移应 = 包围盒中心 − pad 中心。
  原实现写成 (p.x + min + max)/2 − p.x ≈ 3086mil → J1 的 4 个 POLYGON TH 脚在 A* 栅格里被登记到板外，
  14 个版本的布线里这 4 个脚「不存在」；自检与复核器都用了这个函数所以都没报（复核器 preview_route 用自己的 _pad_rect 才抓到）。
用法：python test_pad_shape.py → 退出码 0 = 全部通过
"""
import copy
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import pcb_route as R  # noqa: E402

fails = []


def ok(tag, cond, detail=""):
    print(("  ✓ " if cond else "  ✗ FAIL ") + tag + (f"  {detail}" if detail and not cond else ""))
    if not cond:
        fails.append(tag)


# 真实读数：J1 B1A12（comps_v6.json），中心 (6173.2286, 2697)，POLYGON 顶点为绝对坐标
B1A12 = {"n": "B1A12", "net": "GND", "x": 6173.2286, "y": 2697.0, "hole": ["ROUND", 14.1738], "layer": 1,
         "pad": ["POLYGON", [6185.0396, 2671.4498, "L", 6173.2286, 2671.4498, 6173.2276, 2671.4498, 6161.4166, 2671.4498,
                              6161.4166, 2722.6298, 6173.2276, 2722.6298, 6173.2286, 2722.6298, 6185.0396, 2722.6298,
                              6185.0396, 2671.4498]]}

print("== POLYGON 焊盘（J1 TH 脚）==")
s = R._pad_shape(B1A12)
ok("形状为 rect 近似", s[0] == "rect", str(s))
ok("宽 = 顶点 x 极差 23.62", abs(s[1] - 23.623) < 1e-3, f"w={s[1]:.4f}")
ok("高 = 顶点 y 极差 51.18", abs(s[2] - 51.18) < 1e-3, f"h={s[2]:.4f}")
ok("偏移 ox ≈ 0（包围盒中心与 pad 中心重合）", abs(s[3]) < 0.05, f"ox={s[3]:.3f}")
ok("偏移 oy ≈ 0", abs(s[4]) < 0.05, f"oy={s[4]:.3f}")
# 变异：把 pad 中心平移 1000mil，顶点不动 → 偏移应变成 −1000（相对量），绝对障碍位置不变
m1 = copy.deepcopy(B1A12); m1["x"] += 1000.0
s1 = R._pad_shape(m1)
ok("pad 中心平移 +1000 → ox = −1000（相对偏移）", abs(s1[3] + 1000.0) < 0.05, f"ox={s1[3]:.3f}")
ok("平移后绝对障碍中心不变", abs((m1["x"] + s1[3]) - (B1A12["x"] + s[3])) < 1e-6)
# 旧 bug 复现（变异体）：直接验证「旧公式」会产生巨大偏移 → 说明测试能区分新旧实现
v = [t for t in B1A12["pad"][1] if isinstance(t, (int, float))]
xs, ys = v[0::2], v[1::2]
old_ox = (B1A12["x"] + min(xs) + max(xs)) / 2 - B1A12["x"]
ok("旧公式确实产生 ~3086mil 的错误偏移（本测试能抓到该 bug）", abs(old_ox - 3086.6) < 1.0, f"old_ox={old_ox:.1f}")
# 障碍落点：过孔在 B1A12 左下角内 (6170,2670) 必须 self_check 报 via_copper
print("== self_check 对 POLYGON 脚的过孔违规 ==")
pads_all = [(B1A12["x"], B1A12["y"], s, "GND", [1, 2, 15, 16], "J1_B1A12")]
vias = [{"net": "VBUS", "x": 6170.0, "y": 2670.0, "hole": 12.0, "dia": 24.0}]
out = R.self_check([], vias, pads_all, [], 6850.4, 2960.6)
ok("VBUS 过孔压在 GND TH 脚上 → self_check 报 via_copper", bool(out["via_copper"]), str(out["via_copper"][:1]))
vias_ok = [{"net": "VBUS", "x": 6170.0, "y": 2610.0, "hole": 12.0, "dia": 24.0}]     # 焊盘下缘 2671.45 − 12 − 6 = 2653.4 以下合法
out = R.self_check([], vias_ok, pads_all, [], 6850.4, 2960.6)
ok("VBUS 过孔在 GND TH 脚下方 61mil → 不误报", not out["via_copper"], str(out["via_copper"][:1]))

print("== 其它形状不回归 ==")
r0805 = {"x": 100.0, "y": 200.0, "pad": ["RECT", 55.5, 53.1, 0], "hole": None}
s = R._pad_shape(r0805)
ok("RECT 0805 → rect 55.5×53.1 偏移 0", s == ("rect", 55.5, 53.1, 0.0, 0.0), str(s))
slot = {"x": 0.0, "y": 0.0, "pad": ["OVAL", 47.2, 78.7], "hole": ["SLOT", 31.496, 59.055]}
s = R._pad_shape(slot)
ok("SLOT 外壳脚 → rect 取 pad 与槽的 max（47.2×78.7）", s[1] == 47.2 and s[2] == 78.7, str(s))
ell = {"x": 0.0, "y": 0.0, "pad": ["ELLIPSE", 60.0, 40.0], "hole": None}
s = R._pad_shape(ell)
ok("ELLIPSE → circle d=max(w,h)=60", s[0] == "circle" and s[1] == 60.0, str(s))

print("== 旋转矩形焊盘（#44-5 真 DRC 暴露：Q1_3 / D35_2 rot=-90.00000000000001）==")
q1_3 = {"n": "3", "net": "BL_SW", "x": 5393.7, "y": 787.4, "rot": -90.00000000000001,
        "pad": ["RECT", 39.4, 25.6, 0], "hole": None, "layer": 1}
sq = R._pad_shape(q1_3)
ok("Q1_3 rot=-90 → 宽高互换为 25.6×39.4", abs(sq[1] - 25.6) < 1e-3 and abs(sq[2] - 39.4) < 1e-3, str(sq))
# 实测复现：VBUS 线在 y=760 距旋转后下缘 787.4-19.7=767.7 仅 2.7<6.0（真 DRC 报 2.7165）
pads_q1 = [(q1_3["x"], q1_3["y"], sq, "BL_SW", [1], "Q1_3")]
lines_q1 = [{"net": "VBUS", "layer": 1, "x1": 5350.0, "y1": 760.0, "x2": 5440.0, "y2": 760.0, "w": 10.0}]
out_q1 = R.self_check(lines_q1, [], pads_q1, [], 6850.4, 2960.6)
ok("旋转后 self_check 抓住 VBUS(y=760) ↔ Q1_3 间距 2.7<6.0", bool(out_q1["trace_pad"]), str(out_q1["trace_pad"]))
# 反向对比：若不旋转(rot=0)，旧模型把 h 错当 25.6 → 下缘 774.6 → 间距 9.6 漏报
q1_unrot = dict(q1_3); q1_unrot["rot"] = 0
out_q1_old = R.self_check(lines_q1, [], [(q1_3["x"], q1_3["y"], R._pad_shape(q1_unrot), "BL_SW", [1], "Q1_3")], [], 6850.4, 2960.6)
ok("旧模型(未旋转)确实漏报该违规（证明测试可区分新旧实现）", not out_q1_old["trace_pad"])
# 兼容旧 JSON（无 pad.rot 时退回 comp_rot）
q1_legacy = {k: v for k, v in q1_3.items() if k != "rot"}
sq_leg = R._pad_shape(q1_legacy, comp_rot=270)
ok("旧 JSON 无 pad.rot 时退回 comp_rot=270 → 25.6×39.4", abs(sq_leg[1] - 25.6) < 1e-3 and abs(sq_leg[2] - 39.4) < 1e-3, str(sq_leg))

n = len(fails)
print(f"\n{'ALL PASS' if not n else str(n) + ' 项失败'}")
sys.exit(1 if fails else 0)
