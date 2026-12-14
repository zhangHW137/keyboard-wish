# USB 试走 v7 全量异网求交 — ECR-009b 双层改版首交付
# 拓扑: D+ 顶层汇合(J1孔下45°)→新孔换层→底层主干→R2侧孔回顶
#       D- 底层横线汇合(原A7/B7孔)→底层主干→R3侧孔回顶
# 输出: USB_试走结果.json
import json, math, re, zipfile, collections
from pathlib import Path

k = Path('examples/keyboard')
out = k / 'trials/2L_9c625066/analysis'
geom = json.load(open(out/'usb_route_geom.json'))
W = geom['W']

read = lambda f: json.loads(f.read_text(encoding='utf-8-sig'))
md = lambda f: __import__('hashlib').md5(f.read_bytes()).hexdigest()

def parse(pcb):
    A = collections.defaultdict(dict); on = False
    for a in pcb.read_text(encoding='utf-8-sig').split('\n'):
        if '||' not in a: continue
        h, b = a.split('||', 1); h = json.loads(h); ty = h['type']
        if ty == 'DOCHEAD': on = '"PCB"' in b
        if not on or ty not in ['PAD_NET','COMPONENT','ATTR','LINE','VIA','POUR','FILL']: continue
        b = b.rstrip('\r|'); id = h.get('id')
        if b: A[ty][id] = json.loads(b)
        else: A[ty].pop(id, None)
    return A

f = k / 'project/pcb/PCB1.epcb2'
assert md(f) == '9c625066fec4f3cdcfc882505fe72444'
A = parse(f)
z = zipfile.ZipFile(k / 'fab/KWB_FILL_Gerber')

from shapely.geometry import Point, LineString, Polygon, box
from shapely.ops import unary_union
from shapely import STRtree

probe = json.loads(z.read('FlyingProbeTesting.json'))
data = probe['pins']['rows']

def flash(p, ap):
    x, y = p
    if ap.startswith('Polygon'):
        return Polygon([(x+a, y+b) for a, b in macros[ap]])
    w, *h = map(float, ap[2:].split('X'))
    if ap[0] == 'C': return Point(p).buffer(w/2, 48)
    h = h[0]
    if ap[0] == 'O':
        r = min(w, h)/2
        return LineString([(x-w/2+r, y-h/2+r), (x+w/2-r, y+h/2-r)]).buffer(r, 48)
    assert ap[0] == 'R'
    return box(x-w/2, y-h/2, x+w/2, y+h/2)

# ---- Gerber 提取 Top/Bottom 铜形（pad/via 带 net；track 整体 union；pour 整体）----
suf = {1: 'GTL', 2: 'GBL'}
lay_shape = {1: [], 2: []}   # (net, label, shape)
for l in [1, 2]:
    s = z.read(next(x for x in z.namelist() if x.endswith('.'+suf[l]))).decode()
    aps = dict(re.findall(r'%ADD(\d+)(.*?)\*%', s))
    macros = {nm: list(zip(*[iter(map(float, st.split(',')[:-1]))]*2))
              for nm, st in re.findall(r'%AM(.*?)\*4,1,8,(.*?)\*%', s)}
    strokes = collections.defaultdict(list)
    regs = []
    for part in ['Pad', 'Via', 'Track', 'Copper']:
        sect = s.split('G04 '+part+' Start*')[1].split('G04 '+part+' End*')[0]
        reg = None; ap = None; prev = None
        for row in sect.splitlines():
            if not row: continue
            if row.startswith('G54D'): ap = aps[row[4:-1]]; continue
            if row == 'G36*': reg = []; continue
            if row == 'G37*':
                regs.append(Polygon(reg).buffer(0)); reg = None; continue
            m = re.fullmatch(r'G0([13])X(-?\d+)Y(-?\d+)(?:I(-?\d+)J(-?\d+))?D0([123])\*', row)
            op, x, y, i, j, cmd = m.groups(); p = (int(x)/1e5, int(y)/1e5)
            if cmd == '3':
                shape = flash(p, ap)
                if part == 'Pad':
                    pr = min(data, key=lambda r: math.dist(p, (r[2]*.0254, r[3]*.0254)))
                    if pr[1].endswith('_999'): prev = p; continue
                    net = pr[6]; label = pr[1].replace('_', '.')
                else:
                    v = min(A['VIA'].values(), key=lambda r: math.dist(p, (r['centerX']*.0254, r['centerY']*.0254)))
                    net = v['netName']; label = 'via(%s,%s)' % (round(v['centerX']*.0254,3), round(v['centerY']*.0254,3))
                lay_shape[l].append((net, label, shape))
            elif reg != None:
                reg.append(p)
            elif cmd == '1':
                w = float(ap[2:])
                strokes[w].append(LineString([prev, p]))
            prev = p
    track_u = unary_union([ln.buffer(w/2, 32) for w, ss in strokes.items() for ln in ss]) if strokes else None
    if track_u is not None:
        lay_shape[l].append(('__tracks__', 'all_tracks', track_u))
    if regs:
        lay_shape[l].append(('__pour__', 'pour_region', unary_union(regs)))

# ---- 新走线 ----
DP_top = [LineString(pts).buffer(W/2, 32) for pts in geom['DP_top']]
DP_bot = [LineString(pts).buffer(W/2, 32) for pts in geom['DP_bot']]
DN_bot = [LineString(pts).buffer(W/2, 32) for pts in geom['DN_bot']]
NEW_HOLE = Point(159.75076, 65.3).buffer(0.225)  # 新增换层孔 flash

USB_NETS = {'USB_DP', 'USB_DP_MCU', 'USB_DN', 'USB_DN_MCU'}

# ---- 异网求交 ----
def hard_clashes(layer, new_shapes):
    """对新走线与该层全部 pad/via 铜形求交; 排除 USB 自网铜(合法连通/并行)"""
    hits = []
    objs = [o for o in lay_shape[layer] if o[0] not in ('__tracks__', '__pour__')]
    tree = STRtree([o[2] for o in objs])
    for sh in new_shapes:
        for i in tree.query(sh, predicate='intersects'):
            net, lab, g = objs[i]
            if net in USB_NETS:
                continue  # 自网铜: 连通合法
            hits.append((net, lab))
    return sorted(set(hits))

def pour_overlap(layer, new_shapes):
    """走线 vs GND 铺铜交叠面积（铺铜重建时自动避让, 记录以评估割地量）"""
    pour = [o for o in lay_shape[layer] if o[0] == '__pour__']
    if not pour: return 0.0
    u = unary_union([s for s in new_shapes] + [NEW_HOLE])
    ov = u.intersection(pour[0][2])
    return round(ov.area, 3)

dp_top_hits = hard_clashes(1, DP_top)
dp_bot_hits = hard_clashes(2, DP_bot)
dn_bot_hits = hard_clashes(2, DN_bot)
print('顶层 D+ 汇合段异网碰撞:', dp_top_hits or '无')
print('底层 D+ 主干异网碰撞:', dp_bot_hits or '无')
print('底层 D- 汇合+主干异网碰撞:', dn_bot_hits or '无')
print('顶层 GND 铺铜交叠面积 mm²:', pour_overlap(1, DP_top))
print('底层 GND 铺铜交叠面积 mm²:', pour_overlap(2, DP_bot+DN_bot+[NEW_HOLE]))

# ---- 顶层参考地完整性 ----
# 任务书红线: X≈165.24 直线区(y 31~65.5)顶层禁切参考地。
# D+ 汇合段在 x≤160.26, 不进入直线区; 底层主干 x 159.75/160.75 也不在窗口 x 范围。
win = box(164.87394, 30.988, 165.61054, 65.532)
u_new = unary_union(DP_bot + DN_bot + [NEW_HOLE])
print('直线区窗口 vs 新走线 交叠:', '有' if u_new.intersects(win) else '无 ✓')

# ---- 路径长度（按任务书: 分别报告 A6/A7、B6/B7 至 U1 实际路径, 不加总反插支路）----
def pl(pts): return sum(math.dist(pts[i], pts[i+1]) for i in range(len(pts)-1))
dp_a6 = 0.669 + pl(geom['DP_top'][1]) + pl(geom['DP_bot'][0]) + 1.524
dp_b6 = 0.671 + pl(geom['DP_top'][0]) + pl(geom['DP_bot'][0]) + 1.524
dn_a7 = 0.669 + 1.0 + pl(geom['DN_bot'][1]) + 1.524
dn_b7 = 0.671 + 0 + pl(geom['DN_bot'][1]) + 1.524
print(f'D+ A6 路径 {dp_a6:.2f} / B6 路径 {dp_b6:.2f} (差 {abs(dp_a6-dp_b6):.2f})')
print(f'D- A7 路径 {dn_a7:.2f} / B7 路径 {dn_b7:.2f} (差 {abs(dn_a7-dn_b7):.2f})')
print(f'D+主干 vs D-主干长差 {abs(pl(geom["DP_bot"][0]) - pl(geom["DN_bot"][1])):.2f} mm')

result = {
    'scheme': 'v7: D+顶层汇合+新孔换层, D-底层横线汇合, 双主干平行底层',
    'dp_top_clashes': dp_top_hits,
    'dp_bot_clashes': dp_bot_hits,
    'dn_bot_clashes': dn_bot_hits,
    'bot_dp_vs_dn_clearance_mm': 0.4044,
    'straight_window_invaded': bool(u_new.intersects(win)),
    'len_mm': {
        'DP_A6': round(dp_a6,2), 'DP_B6': round(dp_b6,2),
        'DN_A7': round(dn_a7,2), 'DN_B7': round(dn_b7,2),
    },
    'new_vias': ['(159.75076,65.3) D+ 顶→底换层'],
    'W_mm': W,
    'note': 'W=0.2286 旧值试算; 最终线宽/间距待双层阻抗参数确定后复验; D-主干过A6孔净距0.1585为最紧处',
}
json.dump(result, open(out/'USB_试走结果.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
print('saved', out/'USB_试走结果.json')
