# -*- coding: utf-8 -*-
"""【探针】思路 G：板【侧滑装入】——底壳做『上唇 + 板托』夹住板边，板沿 y 滑入。
无弹性件。关键量：
  ① 唇底 z 与板顶 z 的竖向间隙 = fit（板能滑但不翘）
  ② 板滑入方向前方必须有【挡头】（stop），否则板滑过头
  ③ 板滑入的入口侧，底壳壁必须开口（板从这里进），或者唇/托只在板的前后两边、左右两边不设 → 板从 x 侧滑入但左右内壁挡着（留边 7.6 板才能左右动）。
  ④ 上唇从哪长出来：内壁（留边 7.6 全跨）还是柱身（柱面距板边 2.4）。
  ⑤ 上唇 z 范围 [板顶 + fit, ?]：上方有压条底 7.494（只在前/后/右三条压条投影下）→ 唇只在【没有压条】的地方做。"""
import json, sys
p = json.load(open(sys.argv[1], encoding="utf-8"))
ox, oy = p["outer"]["pcb_origin"]; W, H = p["board"]["size"]
cx0, cy0, cx1, cy1 = p["outer"]["cavity"]
fit = p["outer"]["pcb_fit"]; mf = p["outer"]["min_feature"]
sb, st = p["clamps"]["z"]["seated_board_bottom_case"], p["clamps"]["z"]["seated_board_top_case"]
cz0 = p["clamps"]["z"]["bottom_case"]; Hb = p["z"]["base_height"]; floor_t = p["z"]["case_floor_t"]
def ov(a, b):
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
print(f"板 x[{ox},{ox+W}] y[{oy},{oy+H}] z[{sb},{st}]；内腔 x[{cx0},{cx1}] y[{cy0},{cy1}]；壁顶 {Hb}；地板顶 {floor_t}")
print(f"板边到内壁：左 {ox-cx0} 右 {cx1-(ox+W)} 前 {oy-cy0} 后 {cy1-(oy+H)}")
print()
print("== 压条（顶盖上）在【外壳坐标】占的 y / x 段 → 这些段上方 z≥7.494 被占 ==")
for c in p["clamps"]["items"]:
    r = c["rect_case"]; print(f"  {c['edge']:6s} x[{r[0]:.1f},{r[2]:.1f}] y[{r[1]:.1f},{r[3]:.1f}]")
print()
print("== USB 开口位置（后壁 y=cy1）==")
u = p["usb"]; print(f"  中心 x={u['center_x']+ox:.2f}，宽 {u['width']}，z [{p['z']['eda_to_case']+u['z_bottom']:.2f},{p['z']['eda_to_case']+u['z_top']:.2f}] → 板后边中段 x[{u['center_x']+ox-u['width']/2:.1f},{u['center_x']+ox+u['width']/2:.1f}]")
print(f"  USB-C 座 x 投影（EDA）: center {u['center_x']}，板后边缘 y={H}")
print()
print("== 方案 G 构型：板沿 -y（向前）滑入 ==")
print(f"  板托（底）：现有 4 个板托托住板底（S8），不动。")
print(f"  上唇：沿板【左右两边】从内壁伸出，唇内缘 x = 板边 + fit（左 {ox+fit:.1f} / 右 {ox+W-fit:.1f}），")
print(f"        唇底 z = 板顶 + fit = {st+fit:.3f}，唇厚 ≥ 2×min_feature = {2*mf} → 唇顶 {st+fit+2*mf:.3f}（< 壁顶 {Hb} ✔）")
print(f"        唇从内壁 x={cx0}/{cx1} 长到板边 + fit → 跨留边 {ox-cx0:.1f}，但左右 5 根螺柱在留边里（柱心距板边 5.0，柱面距板边 {5.0-p['mount']['screw']['boss_od']/2:.1f}）")
print(f"        → 柱 z 范围 [{floor_t},{Hb}]，唇 z [{st+fit:.3f},{st+fit+2*mf:.3f}] ⊂ 柱 z 范围 → 唇与柱【相交】，柱就是唇的根（唇 = 从柱身侧面伸出的凸台）✔ 可打印（柱是竖直实体）")
print(f"  唇在 y 方向只能覆盖没有压条投影的段：右压条 y[49.9,77.0] 上方 z≥7.494 被占 → 右唇只能 y∈[oy, 49.9)")
print(f"  后挡头：板后边（y={oy+H}）顶住后内壁 y={cy1}？ 板后边到后内壁 = {cy1-(oy+H)} → 不是 0，板能往后移 {cy1-(oy+H)}，前移 {oy-cy0}")
print(f"  → 需要在板后边加【挡头】：沿板后边一段竖墙从地板到板顶（板滑到位顶住它），或在板前边加挡头。")
print()
print("== 装配动作 ==")
print("  1. 板从上方放入内腔，左边滑入左唇下、右边对准右唇 → 板左右被『板托(底) + 上唇(顶)』夹住")
print("  2. 但上唇压住板顶 → 板无法【垂直放下】→ 必须倾斜：一边先进唇下（板倾斜 θ），再放平")
print("  → 又回到『斜插』：唇底到板托顶 = 板厚 + fit = %.3f，板倾斜时对角线 > 板厚 → 装不进" % (st - sb + fit))
print("  → 除非【一边】是上唇（固定）、另一边是开口（板从这边斜着先进去）：左唇固定、右边无唇 → 板右边先放到底，左边斜着滑入左唇下 ✔")
print("     板左边滑入左唇下所需：板绕右边旋转，左边缘抬起 h 后水平推入 → 左唇【悬挑长度】（伸到板上的 hook_len）要够短，板倾斜角 tanθ = h / 板宽 174 → h 很小")
print("     左唇伸到板上 hook_len = 0.8：板左边缘抬高 0.8·tanθ 量级即可滑入 ✔")
print("  3. 右边没有唇 → 右边板顶只靠顶盖压条压 → 底壳对右边没有上压。但板左边被夹 + 前后板托 + 板右边【侧挡】（右内壁距板边 7.6 太远 → 需要右边加侧挡块）")
print()
print("== 检查：斜插可行性（左唇固定、右边先进）==")
hook = 0.8
for tilt_deg in (2, 5, 10):
    th = __import__("math").radians(tilt_deg)
    rise = W * __import__("math").tan(th)
    print(f"  板倾斜 {tilt_deg}° → 左边比右边高 {rise:.2f} mm；左唇下沿到左板托顶 {st - sb + fit:.3f} → 板左边要【从侧面】滑进 0.8 宽的唇下，需要左边缘先越过唇内缘 x={ox+hook:.1f}")
print("  关键：板左边【高于】左唇顶时水平推入，推到板左边在唇【正上方】再放平 → 板左边【下落 hook_depth 量级】到板托上，唇压住 ✔ 这是『先放后滑』，可行")
print(f"  左唇顶 z = {st+fit+2*mf:.3f}；板左边缘放到 z ≥ {st+fit+2*mf:.3f} 时，板【右边】还在内腔里吗？板右边缘在 x={ox+W:.1f}，右内壁 x={cx1} → 右边留边 {cx1-(ox+W)}，板能左移 {ox-cx0}，右移 {cx1-(ox+W)}")
print(f"  板倾斜时左边抬高 2×mf+fit = {2*mf+fit} 后，板右边仍在原位附近，不碰右内壁 ✔（板倾斜只抬左边）")
