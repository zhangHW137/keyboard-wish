# -*- coding: utf-8 -*-
"""【探针】思路 G'：板沿 y（前后）滑入 —— 前后两边做『板托(底)+上唇(顶)』，左右不设唇。
为什么前后：前后留边 0.2 / 1.2（上唇从内壁伸出跨留边即到板边），而 USB 口在后壁、板要【向前 -y】滑入则后壁是入口。
严格化装配序列 + 检查每一处会不会撞。"""
import json, sys, math
p = json.load(open(sys.argv[1], encoding="utf-8"))
ox, oy = p["outer"]["pcb_origin"]; W, H = p["board"]["size"]
cx0, cy0, cx1, cy1 = p["outer"]["cavity"]
fit = p["outer"]["pcb_fit"]; mf = p["outer"]["min_feature"]
sb, st = p["clamps"]["z"]["seated_board_bottom_case"], p["clamps"]["z"]["seated_board_top_case"]
cz0 = p["clamps"]["z"]["bottom_case"]; Hb = p["z"]["base_height"]; floor_t = p["z"]["case_floor_t"]; z0 = p["z"]["eda_to_case"]
def ov(a, b):
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
obs = p["top_obstacles"]
print(f"板 x[{ox},{ox+W}] y[{oy},{oy+H}] z[{sb},{st}]  内腔 y[{cy0},{cy1}]  前留边 {oy-cy0:.1f} 后留边 {cy1-(oy+H):.1f}")
lip_z0 = round(st + fit, 3); lip_z1 = round(lip_z0 + 2 * mf, 3)
print(f"上唇 z [{lip_z0},{lip_z1}]，唇底离板顶 {fit}，唇厚 {lip_z1-lip_z0:.3f}，壁顶 {Hb}（唇顶到壁顶 {Hb-lip_z1:.3f}）")
print()
print("== ① 前后唇在 x 方向哪些段可以做（避开顶盖压条投影、板上下方件、USB）==")
for edge, y_edge in (("front", oy), ("back", oy + H)):
    # 压条（顶盖上，z ≥ cz0 = 7.494 = 唇底）→ 唇与压条在同一 z 层 → x 段不能重叠
    blocked = []
    for c in p["clamps"]["items"]:
        r = c["rect_case"]
        if (edge == "front" and c["edge"] == "front") or (edge == "back" and c["edge"] == "back"):
            blocked.append(("clamp", r[0], r[2]))
    # 板下器件（z < 0，板托/唇根从地板升起会撞）—— 唇根从内壁伸出，在内腔里、留边只有 0.2/1.2 → 根在留边里，不在板下 ✔
    # 板上器件（唇伸到板上 hook_len 压住板顶 → 不能压在器件上）
    print(f"-- {edge} 边 y={y_edge:.1f}：压条占用 x 段 {[(b[0], round(b[1],1), round(b[2],1)) for b in blocked]}")
print()
print("== ② 关键矛盾：前后唇都压住板顶 → 板【怎么放进去】？==")
print("   板沿 y 滑入需要前后唇【都在】→ 板必须从前/后【某一侧】水平进入，但那一侧的唇挡着板顶")
print("   → 入口侧的唇必须【短】（只压板边一小段 hook_len），板【斜着】先进入口侧唇下：")
print(f"   板倾斜角 θ，绕另一边旋转：板【入口边】抬高 h = W_board_along_slide × tanθ 才能越过入口唇【内缘】；")
print(f"   唇压板 hook_len（y 向）= hl，唇底到板托顶 = {st-sb+fit:.3f}；板斜着下滑时，板【顶面】要与唇底【平行】才能进 → θ 必须极小")
print()
print("== ③ 换装配序列：【垂直放入 + 侧向卡扣只在左右】 vs 【斜插入前后唇】——哪种不要弹性件？==")
print("   前后唇夹住板：板竖直方向被夹（fit 0.2 间隙）→ 板翘不起来 → 【这就是底壳单独卡板】✔ 不需要弹性")
print("   代价：装配要斜插。前后唇间距（y 向）= 板长 75.2 + 2fit → 板斜插时投影变长 → 需要前后留边之和 ≥ 板长×(1/cosθ − 1)")
print(f"   前后留边之和 = {oy-cy0 + cy1-(oy+H):.1f}；板斜 θ 后 y 向投影增量 = {H}×(1/cosθ−1)：")
for deg in (3, 5, 8, 10):
    th = math.radians(deg); inc = H * (1 / math.cos(th) - 1)
    print(f"     θ={deg:2d}° → 投影增量 {inc:.2f} mm {'≤' if inc <= oy-cy0 + cy1-(oy+H) else '>'} 留边和 {oy-cy0 + cy1-(oy+H):.1f} → {'放得下' if inc <= oy-cy0 + cy1-(oy+H) else '放不下'}")
print()
print("== ④ 板下有东西吗？板斜插时【板后边】要先下去再翘前面 → 板下 5.8 净空层里的板托/螺柱位置 ==")
for r in p["supports"]["rects"]:
    print(f"   板托 x[{r[0]+ox:.1f},{r[2]+ox:.1f}] y[{r[1]+oy:.1f},{r[3]+oy:.1f}]")
print(f"   板托顶 z={sb}；板斜插时板前边抬起 → 板前边下方【悬空】→ 不碰板托 ✔；板后边落到板托上 → 板托在后边的有 {[r for r in p['supports']['rects'] if r[3]+oy > oy+H-10]}")
print()
print("== ⑤ USB-C 座子（板上后边）与后壁开口 ==")
u = p["usb"]; print(f"   USB 开口 x[{u['center_x']+ox-u['width']/2:.1f},{u['center_x']+ox+u['width']/2:.1f}] z[{z0+u['z_bottom']:.2f},{z0+u['z_top']:.2f}]")
print(f"   usb_body: {p['usb_body']}")
print("   板沿 y 滑入时 USB 座子【跟板一起】从后壁开口【穿出】→ 座子要先伸进开口再滑 → 开口 y 向贯穿壁厚 2.0，座子长 ~7 → 斜插时座子端部会撞开口上沿！")
