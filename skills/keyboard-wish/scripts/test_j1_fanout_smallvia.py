# -*- coding: utf-8 -*-
"""_j1_fanout 定稿版：独立几何复核 + 变异测试。
独立复核：不复用 _j1_fanout 的自检代码，用 pcb-rules 里「过孔到异网线铜 ≥6、孔缘 ≥0.3mm」的原始定义重算。
变异：把几何/参数改坏，自检必须报；改对，自检必须不报。
用法：python test_j1_fanout_smallvia.py   → 退出码 0 = 全部符合预期
"""
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import pcb_route as R

PB = 2671.4
X = {"B6": 6269.7, "A7": 6289.4, "A6": 6309.1, "B7": 6328.7}
NET = {"B6": "USB_DP", "A7": "USB_DN", "A6": "USB_DP", "B7": "USB_DN"}
PINS = [("J1_" + k, v, 2697.0, NET[k]) for k, v in sorted(X.items(), key=lambda t: t[1])]
PAD_H = 51.2


def independent_check(segs, vias):
    """返回违规清单（空 = 合格）。定义：异网铜-铜 ≥ 6mil；孔缘-孔缘 ≥ 0.3mm。"""
    bad = []
    def psd(px, py, x1, y1, x2, y2):
        dx, dy = x2 - x1, y2 - y1
        t = 0.0 if dx * dx + dy * dy == 0 else max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy)))
        return math.hypot(px - x1 - t * dx, py - y1 - t * dy)
    # 异网 线-线（同层）
    for i in range(len(segs)):
        for j in range(i + 1, len(segs)):
            a, b = segs[i], segs[j]
            if a[0] == b[0] or a[1] != b[1]:
                continue
            d = R._seg_seg_dist(a[2:6], b[2:6]) - a[6] / 2 - b[6] / 2
            if d < 6 - 1e-6:
                bad.append(f"seg_seg {a[0]}~{b[0]} L{a[1]} {d:.2f}")
    # 过孔盘 - 异网线（盘是全层铜，不分层）
    for v in vias:
        for s in segs:
            if v[0] == s[0]:
                continue
            d = psd(v[1], v[2], *s[2:6]) - v[4] / 2 - s[6] / 2
            if d < 6 - 1e-6:
                bad.append(f"via_seg {v[0]}@({v[1]:.1f},{v[2]:.1f})~{s[0]} L{s[1]} {d:.2f}")
    # 过孔-过孔：孔缘 & 异网盘
    for i in range(len(vias)):
        for j in range(i + 1, len(vias)):
            a, b = vias[i], vias[j]
            cc = math.hypot(a[1] - b[1], a[2] - b[2])
            he = cc - a[3] / 2 - b[3] / 2
            if he < 0.3 / 0.0254 - 1e-6:
                bad.append(f"hole_edge {a[0]}~{b[0]} {he:.2f}")
            if a[0] != b[0]:
                d = cc - a[4] / 2 - b[4] / 2
                if d < 6 - 1e-6:
                    bad.append(f"via_via {a[0]}~{b[0]} {d:.2f}")
    return bad


results = []


def run(name, expect_selfcheck_raise, mutate=None, expect_indep_bad=None):
    """mutate(role, consts) → 修改后的 (role, consts)；返回是否全部符合预期。"""
    saved = (dict(R.J1_FANOUT_ROLE), R.VIA_DIA_J1, R.VIA_HOLE_J1, R.J1_TRACE_W)
    try:
        if mutate:
            mutate()
        raised, err = False, ""
        try:
            segs, vias, ties = R._j1_fanout(PINS, [], PAD_H)
        except AssertionError as e:
            raised, err = True, str(e)
        if raised != expect_selfcheck_raise:
            results.append((name, False, f"自检应报={expect_selfcheck_raise} 实际 raised={raised} {err[:120]}"))
            return
        if raised:
            results.append((name, True, f"自检按预期报错：{err[:110]}"))
            return
        bad = independent_check(segs, vias)
        if expect_indep_bad is None:
            expect_indep_bad = False
        ok = (bool(bad) == expect_indep_bad)
        results.append((name, ok, f"独立复核 {len(bad)} 条违规" + ("：" + "; ".join(bad[:3]) if bad else "（合格）")))
    finally:
        R.J1_FANOUT_ROLE.clear(); R.J1_FANOUT_ROLE.update(saved[0])
        R.VIA_DIA_J1, R.VIA_HOLE_J1, R.J1_TRACE_W = saved[1], saved[2], saved[3]


# ---- 基线 ----
segs, vias, ties = R._j1_fanout(PINS, [], PAD_H)
print("基线过孔：", [(v[0], round(v[1], 1), round(v[2], 1), round(v[3], 2), round(v[4], 2)) for v in vias])
print("基线段数：", len(segs), " 汇合点：", {k: (round(v[0], 1), round(v[1], 1), v[2]) for k, v in ties.items()})
dn_join = [s for s in segs if s[0] == "USB_DN" and s[3] == s[5] and s[2] != s[4]]
dp_join = [s for s in segs if s[0] == "USB_DP" and s[3] == s[5] and s[2] != s[4]]
print("汇合线长度 DN/DP：", [round(abs(s[4] - s[2]), 1) for s in dn_join + dp_join], "mil（规范 <138）")
run("baseline", False)

# ---- 变异 1：换回全局 Ø24 过孔 → 过孔正下方到邻脚竖线 2.7 → 必报 ----
def m1(): R.VIA_DIA_J1 = R.VIA_DIA
run("mut_global_via_24", True, m1)

# ---- 变异 2：线宽 10（0.45 过孔配 10mil 只有 5.8）→ 必报 ----
def m2(): R.J1_TRACE_W = 10.0
run("mut_trace_w_10", True, m2)

# ---- 变异 3：两网同高（DP 也 40）→ 相邻列过孔同高盘距 19.7−17.7 = 2.0 → 必报 ----
def m3(): R.J1_FANOUT_ROLE["USB_DP"] = 40.0
run("mut_same_height", True, m3)

# ---- 变异 4：错开 15（DP 55）→ 过孔↔过孔盘距 7.0 ✓，但 **DN 汇合线（IN2, y=pb−40）到 DP 过孔盘（y=pb−55）**：
#        15 − 8.86 − 5 = 1.14 < 6 → 必报。教训：我手算时只查了过孔↔过孔和过孔↔竖线，漏了「汇合线 ↔ 异网过孔盘」——
#        汇合线横穿另一网过孔的 x，盘是全层铜。最小错开 = dia/2 + 线半宽 + CLEAR = 19.86 → 栅格上取 20。----
def m4(): R.J1_FANOUT_ROLE["USB_DP"] = 55.0
run("mut_stagger_15_bad", True, m4)

# ---- 变异 4b：错开 20（DP 60）→ 仍必报：A6-DP 过孔 y = pb−60 = 2611.4（过孔不取整），DN 汇合线取整后 yj=2630（上移 1.4），
#        2630 − 2611.4 − 8.86 − 5 = 4.74 < 6。教训：汇合线「对齐栅格」会移动 0~5mil，过孔↔汇合线的余量要把这段取整算进去；
#        只算「汇合线↔汇合线」会漏（两条都取整后 6.14 看着够，实际紧的是过孔↔异网汇合线）。基线错开 30 余量 16.1 ✓。----
def m4b(): R.J1_FANOUT_ROLE["USB_DP"] = 60.0
run("mut_stagger_20_bad_rounding", True, m4b)

# ---- 变异 4c：错开 30 但 DP 汇合线被钉到更靠上（模拟取整方向变化）→ 用 baseline 验证余量足够：不另造，baseline 即是 ----

# ---- 变异 5：错开 10（DP 50）→ 盘距 √(19.7²+10²)−17.7 = 4.3 → 必报 ----
def m5(): R.J1_FANOUT_ROLE["USB_DP"] = 50.0
run("mut_stagger_10_bad", True, m5)

# ---- 变异 6：极限过孔 0.40 + 10mil 线：正下方 6.8 ✓，但同高不行、错开 30 → 盘距 √(19.7²+900)−15.7 = 19.7 ✓ → 不应报 ----
def m6():
    R.VIA_DIA_J1 = 0.40 / 0.0254; R.J1_TRACE_W = 10.0
run("mut_limit_via_040_w10_ok", False, m6)

# ---- 变异 7：汇合层同层（DP 也 IN2）→ IN2 上 DP 汇合线穿过 A7-DN 过孔？ DP 汇合 y=pb−70，A7 孔 y=pb−40 → 异层高度差 30，线不穿孔；但 DN 汇合线与 DP 汇合线同层不同高 → 应不报（几何仍合法，层分配是 EMC 偏好）----
def m7(): R.J1_JOIN_LAYER["USB_DP"] = R.IN2
run("mut_same_join_layer_geometric_ok", False, m7)

print()
n_ok = sum(1 for r in results if r[1])
for name, ok, msg in results:
    print(("✓" if ok else "✗"), name, "—", msg)
print(f"\n{ n_ok }/{ len(results) } 符合预期")
sys.exit(0 if n_ok == len(results) else 1)
