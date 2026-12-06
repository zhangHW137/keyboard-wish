"""J1 USB-C 四脚扇出几何计算（2026-12-06）。

事实来源（焊盘读数，不手抄）：
  J1 @ (6299.2, 2794.4) rot 180；SMD 信号脚 RECT 11.8×51.2，y=2697.00002，间距 19.7，pad 下沿 2671.4。
  x：B5(CC2) 6230.3 | A8 6250.0 | B6(DP) 6269.7 | A7(DN) 6289.4 | A6(DP) 6309.1 | B7(DN) 6328.7 | A5(CC1) 6348.4 | B8 6368.1
  约束：线宽 10、过孔 Ø24/孔12、铜-铜 ≥ 6、孔-孔 ≥ 0.3mm(11.81) → 圆心距 ≥ 23.81，Board Outline×Track 0.3mm。
  J1 下方 y<2650 无器件（空旷区）。

结论（逐条由本脚本核过）：
  四脚交错 DP/DN/DP/DN，中间两脚 A7/A6 相邻 19.7——任一在列内打过孔都会贴着邻脚竖线（19.7 − 12 − 5 = 2.7 < 6），
  「四根都斜」不成立。可行解「三根斜拉向外 + A7 直下」（用户决定：斜扇出）：
    B6(DP)  竖 20 → 45° 左下 40  过孔 (6229.7, 2611.4)   汇合 IN1（L 形）
    A7(DN)  直下 60              过孔 (6289.4, 2611.4)   汇合 IN2（水平）
    A6(DP)  竖 40 → 45° 右下 60  过孔 (6369.1, 2571.4)
    B7(DN)  竖 20 → 45° 右下 40  过孔 (6368.7, 2611.4)   汇合 IN2（水平）
"""
import math

# 焊盘读数（mil）
PAD_Y, PAD_H, PAD_W = 2697.00002, 51.2, 11.8
X = {'B5': 6230.3, 'A8': 6250.0, 'B6': 6269.7, 'A7': 6289.4, 'A6': 6309.1, 'B7': 6328.7, 'A5': 6348.4, 'B8': 6368.1}
PB = PAD_Y - PAD_H / 2          # 信号脚下沿 2671.4
W, VR, CLEAR = 10.0, 12.0, 6.0
H2H = 12 + 0.3 / 0.0254          # 23.81：孔-孔圆心距下限


def pt_seg(px, py, x1, y1, x2, y2):
    dx, dy = x2 - x1, y2 - y1
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / L2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def seg_seg(s, t):
    """两线段最近距离（含端点）。相交返回 -1。"""
    (ax, ay, bx, by), (cx, cy, dx_, dy_) = s, t
    d1 = (bx - ax, by - ay); d2 = (dx_ - cx, dy_ - cy)
    den = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(den) > 1e-9:
        t_ = ((cx - ax) * d2[1] - (cy - ay) * d2[0]) / den
        u = ((cx - ax) * d1[1] - (cy - ay) * d1[0]) / den
        if 0 <= t_ <= 1 and 0 <= u <= 1:
            return -1.0
    return min(pt_seg(ax, ay, *t), pt_seg(bx, by, *t), pt_seg(cx, cy, *s), pt_seg(dx_, dy_, *s))


def pad_rect(name):
    x = X[name]
    return (x - PAD_W / 2, PB, x + PAD_W / 2, PAD_Y + PAD_H / 2)


# 候选方案：脚名 → (竖线伸出下沿 e, 斜段投影 s, 方向 dir)
PLAN = {'B6': (20, 40, -1), 'A7': (60, 0, +1), 'A6': (40, 60, +1), 'B7': (20, 40, +1)}
NET = {'B6': 'DP', 'A6': 'DP', 'A7': 'DN', 'B7': 'DN'}


def build(plan):
    segs, vias = [], []
    for n, (e, s, d) in plan.items():
        x = X[n]
        p0 = (x, PAD_Y); p1 = (x, PB - e)
        segs.append((NET[n], n + 'v', p0[0], p0[1], p1[0], p1[1]))
        cur = p1
        if s:
            p2 = (x + d * s, PB - e - s)
            segs.append((NET[n], n + 'd', p1[0], p1[1], p2[0], p2[1]))
            cur = p2
        vias.append((NET[n], n, cur[0], cur[1]))
    # 汇合：DN IN2 水平；DP IN1 L 形（高者先下到低者高度再横）
    out = {'segs': segs, 'vias': vias, 'join': []}
    for net in ('DN', 'DP'):
        (a, b) = sorted([v for v in vias if v[0] == net], key=lambda v: v[2])
        if abs(a[3] - b[3]) < 1e-6:
            out['join'].append((net, 'j', (a[2], a[3]), (b[2], b[3])))
        else:
            hi, lo = (a, b) if a[3] > b[3] else (b, a)
            out['join'].append((net, 'jv', (hi[2], hi[3]), (hi[2], lo[3])))
            out['join'].append((net, 'jh', (hi[2], lo[3]), (lo[2], lo[3])))
    return out


def check(g):
    """返回 [(类别, 说明, 铜净距或圆心距)]，只列 < 阈值的。"""
    bad = []
    top = [tuple(s) for s in g['segs']]
    # 同层异网线-线
    for i, a in enumerate(top):
        for b in top[i + 1:]:
            if a[0] == b[0]:
                continue
            d = seg_seg(a[2:6], b[2:6])
            gap = -1 if d < 0 else d - W
            if gap < CLEAR - 1e-6:
                bad.append(('trace_trace', f'{a[1]}~{b[1]}', round(d, 2), round(gap, 2)))
    # 线-异网焊盘（全部 8 个信号脚）
    for a in top:
        for pn, r in ((k, pad_rect(k)) for k in X):
            if NET.get(pn) == a[0]:
                continue
            x0, y0, x1, y1 = r
            corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
            d = min(pt_seg(cx, cy, *a[2:6]) for (cx, cy) in corners)
            # 线段穿入矩形
            inside = any(x0 <= px <= x1 and y0 <= py <= y1 for px, py in ((a[2], a[3]), (a[4], a[5])))
            if inside:
                d = 0.0
            if d - W / 2 < CLEAR - 1e-6:
                bad.append(('trace_pad', f'{a[1]}~J1_{pn}', round(d, 2), round(d - W / 2, 2)))
    # 过孔-异网走线（过孔贯穿，TOP 线也查）
    for v in g['vias']:
        for a in top:
            if a[0] == v[0]:
                continue
            d = pt_seg(v[2], v[3], *a[2:6])
            if d - VR - W / 2 < CLEAR - 1e-6:
                bad.append(('via_trace', f'{v[1]}~{a[1]}', round(d, 2), round(d - VR - W / 2, 2)))
        for pn, r in ((k, pad_rect(k)) for k in X):
            if NET.get(pn) == v[0]:
                continue
            x0, y0, x1, y1 = r
            d = min(pt_seg(v[2], v[3], cx, cy, cx, cy) for (cx, cy) in [(x0, y0), (x1, y0), (x1, y1), (x0, y1)])
            if d - VR < CLEAR - 1e-6:
                bad.append(('via_pad', f'{v[1]}~J1_{pn}', round(d, 2), round(d - VR, 2)))
    # 过孔-过孔（同网也算）
    for i, a in enumerate(g['vias']):
        for b in g['vias'][i + 1:]:
            d = math.hypot(a[2] - b[2], a[3] - b[3])
            if d < H2H - 1e-6 or d - 2 * VR < CLEAR - 1e-6:
                bad.append(('via_via', f'{a[1]}~{b[1]}', round(d, 2), round(d - 2 * VR, 2)))
    # 汇合线（内层）-异网过孔
    for (net, nm, p, q) in g['join']:
        for v in g['vias']:
            if v[0] == net:
                continue
            d = pt_seg(v[2], v[3], p[0], p[1], q[0], q[1])
            if d - VR - W / 2 < CLEAR - 1e-6:
                bad.append(('join_via', f'{nm}~{v[1]}', round(d, 2), round(d - VR - W / 2, 2)))
    return bad


if __name__ == '__main__':
    g = build(PLAN)
    print('pad bottom', PB)
    for s_ in g['segs']:
        net, nm, x1_, y1_, x2_, y2_ = s_
        print(f'  {net} {nm:3s} ({x1_:.1f},{y1_:.1f}) -> ({x2_:.1f},{y2_:.1f})')
    for v in g['vias']:
        print(f'  VIA {v[0]} {v[1]} ({v[2]:.1f},{v[3]:.1f})')
    for (net, nm, p, q) in g['join']:
        print(f'  JOIN {net} {nm} ({p[0]:.1f},{p[1]:.1f}) -> ({q[0]:.1f},{q[1]:.1f})')
    bad = check(g)
    print('violations:', len(bad))
    for b in bad:
        print('  ', b)
    # 变异：四根都斜（同对同向平行 45°）必须被抓
    mut = dict(PLAN); mut['A7'] = (20, 40, -1); mut['A6'] = (20, 40, +1)
    mb = check(build(mut))
    print('mutation "all-diagonal" violations:', len(mb), '(expect > 0)')
    # 变异：A6 斜段缩短到 40 → 与 B7 过孔圆心 28/铜 4
    mut2 = dict(PLAN); mut2['A6'] = (40, 40, +1)
    mb2 = check(build(mut2))
    print('mutation "A6 s=40" violations:', len(mb2), '(expect > 0)', mb2[:2])
    import sys
    sys.exit(0 if (not bad and mb and mb2) else 1)
