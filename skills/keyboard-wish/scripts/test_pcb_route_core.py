#!/usr/bin/env python3
"""pcb_route.py 核心算法回归测试（对应 #44-4 暴露并修复的 4 个 Skill 级根因缺陷）。

1. astar goal_dirs 方向：_exit_dirs 返回焊盘开口方向，走进目标的最后一步必须为其反方向（不打回头钩）
2. astar 45° 斜走防削角：斜走要求两个正交邻格均可通行（防止贴焊盘膨胀角削出 5.7<6.0）
3. astar init_k / prev_vias 与 _route_via 跨段过孔间距继承（杜绝路点衔接处 10mil 重叠加过孔）
4. _waypoints COL0..5 引路路点方向（键区→stub 须先 ya 后 yh，反向先 yh 后 ya）
"""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pcb_route as pr


CASES = []


def case(name):
    def deco(fn):
        CASES.append((name, fn))
        return fn
    return deco


def _make_grid(w=300, h=300, layers=(pr.TOP, pr.BOT)):
    pr.ALL_LAYERS = layers
    pr.HORIZ_LAYERS = {pr.TOP} if len(layers) == 2 else {pr.TOP, pr.IN1}
    g = pr.Grid(w, h, [])
    return g


@case("goal_dirs='L' 从左侧向右直进，不越过目标折返")
def test_goal_dirs_left():
    g = _make_grid()
    s = (pr.TOP, 10, 10)
    t = (pr.TOP, 16, 10)
    p = pr.astar(g, s, t, "NET_L", goal_dirs="L")
    assert p is not None, "未找到路径"
    dx = p[-1][1] - p[-2][1]
    assert dx > 0, f"末步移动方向应向右(dx>0)，实得 {p[-2]}->{p[-1]}"
    max_x = max(pt[1] for pt in p)
    assert max_x == 16, f"路径越过目标折返 max_x={max_x} > 16: {p}"


@case("goal_dirs='R' 从右侧向左直进，不越过目标折返")
def test_goal_dirs_right():
    g = _make_grid()
    s = (pr.TOP, 20, 10)
    t = (pr.TOP, 14, 10)
    p = pr.astar(g, s, t, "NET_R", goal_dirs="R")
    assert p is not None, "未找到路径"
    dx = p[-1][1] - p[-2][1]
    assert dx < 0, f"末步移动方向应向左(dx<0)，实得 {p[-2]}->{p[-1]}"
    min_x = min(pt[1] for pt in p)
    assert min_x == 14, f"路径越过目标折返 min_x={min_x} < 14: {p}"


@case("45度斜走禁止削障碍矩形尖角")
def test_diag_no_corner_cut():
    g = _make_grid()
    # 阻挡 (12, 12) 一格（模拟异网焊盘膨胀角）
    g.occ[pr.TOP][12][12] = {"OTHER"}
    p = pr.astar(g, (pr.TOP, 11, 12), (pr.TOP, 12, 11), "SIG")
    assert p is not None, "未找到绕行路径"
    for a, b in zip(p, p[1:]):
        if a[0] == b[0] == pr.TOP:
            dx, dy = b[1] - a[1], b[2] - a[2]
            if dx and dy:
                assert g.passable(pr.TOP, a[1] + dx, a[2], "SIG") and g.passable(pr.TOP, a[1], a[2] + dy, "SIG"), \
                    f"斜步 {a}->{b} 削过障碍角 (12,12)"
    assert len(p) > 2, f"不应 1 步斜削直达: {p}"


@case("astar init_k=0 + prev_vias 禁止距前过孔 < VIA_PITCH_MIN 处再换层")
def test_astar_prev_vias():
    g = _make_grid()
    p = pr.astar(g, (pr.TOP, 10, 10), (pr.BOT, 11, 10), "SIG", init_k=0, prev_vias=[(10, 10)])
    assert p is not None, "未找到绕行换层路径"
    _, vs = pr.compress(p)
    assert vs, "预期至少 1 个换层过孔"
    for (_l, vx, vy) in vs:
        d = math.hypot(vx - 100, vy - 100)
        assert d >= pr.VIA_PITCH_MIN - 1e-6, f"过孔 ({vx},{vy}) 距前过孔 (100,100) 仅 {d:.1f} < {pr.VIA_PITCH_MIN:.1f}"


@case("_route_via 跨路点段自动继承过孔间距，不产生近距重叠加过孔")
def test_route_via_cross_leg_spacing():
    g = _make_grid(400, 400, layers=(pr.TOP, pr.BOT, pr.IN1, pr.IN2))
    pr.GEO["board"] = (400, 400)
    # 起点 (TOP, 10, 10) -> 路点 (100, 100, BOT) 强制原地换层 -> 终点 (IN1, 11, 10) 仅 1 格远
    p = pr._route_via(g, (pr.TOP, 10, 10), (pr.IN1, 11, 10), "ROW_TEST", [(100, 100, pr.BOT)], None, None)
    assert p is not None, "_route_via 未找到路径"
    _, vs = pr.compress(p)
    assert len(vs) >= 2, f"预期至少 2 个过孔(TOP->BOT->IN1)，实得 {vs}"
    for i in range(len(vs)):
        for j in range(i + 1, len(vs)):
            d = math.hypot(vs[i][1] - vs[j][1], vs[i][2] - vs[j][2])
            assert d >= pr.VIA_PITCH_MIN - 1e-6, f"跨段过孔 {vs[i]} ↔ {vs[j]} 间距 {d:.1f} < {pr.VIA_PITCH_MIN:.1f}"


@case("_waypoints COL 引路顺序：键区→stub 先 ya 后 yh，反向先 yh 后 ya")
def test_col_waypoint_order():
    pr.ALL_LAYERS = (pr.TOP, pr.BOT, pr.IN1, pr.IN2)
    pr.U1V = 6820
    pr.U1P = {
        2: (6769, 350), 3: (6769, 400), 4: (6769, 450), 5: (6769, 500),
        6: (6769, 550), 7: (6769, 600), 8: (6769, 650), 9: (6769, 700),
        10: (6769, 750), 13: (6769, 900), 14: (6769, 950),
        34: (6080, 600), 35: (6080, 550), 38: (6080, 400), 39: (6080, 350),
    }
    pr.GEO["board"] = (6850, 2960)
    pr.GEO["j1"] = [6150, 2700, 6450, 2900]
    pr.GEO["u1"] = {"pads": [
        {"x": 6080, "y": 350, "pad": ["RECT", 59.1, 35.4, 0]},
        {"x": 6769, "y": 350, "pad": ["RECT", 59.1, 35.4, 0]},
    ]}
    pr.GEO["place"] = {"cutouts_mil": [[5470, 0, 6850, 236]], "antenna_keepout_mil": [5960, 0, 6850, 275.6]}
    pr.GEO["pads"] = {
        "J1_A5": (6350, 2705), "J1_B5": (6250, 2705), "J1_A6": (6290, 2705),
        "J1_B6": (6310, 2705), "J1_A7": (6270, 2705), "J1_B7": (6330, 2705),
        "J1_B4A9": (6380, 2705), "R2_1": (6670, 1535), "R3_1": (6670, 1850),
        "R5_1": (6370, 2480), "R6_1": (6200, 2480), "U2_1": (4760, 866),
        "D05_1": (4480, 2672), "D15_1": (4480, 1922), "D25_1": (4480, 1172), "D35_1": (4480, 422),
        "U1_39": (6080, 350), "U1_38": (6080, 400), "U1_34": (6080, 600), "U1_35": (6080, 550),
    }
    fwd = pr._waypoints("COL2", "SW32_1", "U1_COL2_stub", None)
    assert len(fwd) == 2 and fwd[0][1] < fwd[1][1], f"正向(键区→stub)应先低后高(ya<yh)，实得 {fwd}"
    rev = [w for w in pr._waypoints("COL2", "U1_COL2_stub", "SW32_1", None) if w is not None]
    assert len(rev) == 2 and rev[0][1] > rev[1][1], f"反向(stub→键区)应先高后低(yh>ya)，实得 {rev}"


def main():
    ok = 0
    for name, fn in CASES:
        try:
            fn()
            print(f"  ✓ {name}")
            ok += 1
        except AssertionError as e:
            print(f"  ✗ {name}: {e}")
    print(f"\n{ok}/{len(CASES)} 通过")
    sys.exit(0 if ok == len(CASES) else 1)


if __name__ == "__main__":
    main()
