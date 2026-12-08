# -*- coding: utf-8 -*-
"""【探针】不用悬臂梁的底壳卡板方案——几何可行性，数不心算。
思路 A：板上「穿板螺柱 + 顶盖压住」——板无安装孔，排除。
思路 B（真正候选）：**卡舌在板平面内**（z 在板厚范围），从内壁伸向板边，板【水平滑入】而非垂直按下。
   - 装配：板从上方放到底（卡舌在板边外侧、与板同高、不碰板），然后沿 x 推 → 板边顶卡舌导入斜面 → 卡舌被推开 → 板滑到位 → 卡舌回弹【卡在板边缺口里】。
   - 前提：板边要有缺口/让卡舌进的槽，或卡舌尖伸到板【上方】压住（那就是 B1）。
思路 C（真正候选）：**板边下方固定托 + 板边上方弹性压脚，压脚从内壁水平伸出，跨度 = 留边 7.6**。
   - 压脚 = 水平悬臂，根在内壁，沿 x 伸向板边，长 = 留边 − 缝 ≈ 6；受板顶【竖直】推力 → 面外弯曲 I = b·t³/12。
   - 这就是之前「竖直悬臂」的翻版：面外弯曲的 I 太小。验证数。
思路 D（真正候选）：**U 形弹片**——压脚做成双层的 U 形夹（两片水平臂 + 端部连接），行程靠两片臂同时弯，挠度翻倍。
思路 E：板【斜插】——先入一边固定唇下，再放平压下另一边弹性挡块。固定唇沿板一边整条（板边 z 范围内的固定悬挑）。"""
import json, math, sys
p = json.load(open(sys.argv[1], encoding="utf-8"))
E = p["latches"]["mech"]["E_MPa"]; sig_allow = p["latches"]["mech"]["sigma_allow_MPa"]
fit = p["outer"]["pcb_fit"]; mf = p["outer"]["min_feature"]
Hb = p["z"]["base_height"]; z0 = p["z"]["eda_to_case"]
seated_bot = p["clamps"]["z"]["seated_board_bottom_case"]; seated_top = p["clamps"]["z"]["seated_board_top_case"]
cz0 = p["clamps"]["z"]["bottom_case"]; cz1 = p["clamps"]["z"]["top_case"]
ox, oy = p["outer"]["pcb_origin"]; W, H = p["board"]["size"]; cx0 = p["outer"]["cavity"][0]
print(f"板 z [{seated_bot},{seated_top}]，板厚 {seated_top - seated_bot:.3f}；压条 z [{cz0},{cz1}]（高 {cz1-cz0:.3f}，底离板顶 {cz0 - seated_top:.3f}）；壁顶 {Hb}")
print(f"板边到内壁 {ox - cx0:.1f}（留边），板边到柱面 {ox - cx0 - 2.4:.1f}")

print("\n== 思路 C：从内壁水平伸出的压脚（面外弯曲），验证是否零解 ==")
for t in (0.8, 1.0, 1.2, 1.6, 2.0):
    for b in (4.0, 6.0, 8.0, 10.0):
        for L in (4.0, 5.0, 6.0):
            delta = 0.1 + 0.2   # 压脚只要退 hook_depth + 导入余量
            I = b * t ** 3 / 12; k = 3 * E * I / L ** 3; F = k * delta; sig = F * L * (t / 2) / I
            if sig <= sig_allow:
                print(f"  L={L} t={t} b={b}: σ={sig:.1f} F={F:.2f} N  OK")
print("  （上面没有 OK 行就是零解）")

print("\n== 思路 E：斜插 + 一边固定唇（非弹性）、一边弹性挡块 ==")
print(f"  固定唇：沿板【左边】整条，从内壁伸出唇_len 压在板上方，唇底 z = 板顶 + fit = {seated_top + fit:.3f}")
print(f"  装配：板左边先滑入唇下（板左边缘 x 进到 {ox - 0.0:.1f} 之前，唇底到板底高度 = 板厚 + fit = {seated_top - seated_bot + fit:.3f}），")
print(f"         板右边放下时右边板边【压】右边弹性挡块。挡块行程 = hook_len + 2fit（同 B1）但只需【右边】一个边有弹性 → 右边可用 y 只有 12.5 → 仍零解（见 feasibility_probe）")
print(f"  结论：斜插只解决了『一边』的问题；另一边还是要弹性挡块，而右边空间零解。→ 除非固定唇放右边、弹性放左边（左边有 41.25 可用）")

print("\n== 思路 E'：右边【固定唇】+ 左边【弹性挡块】（左带 41.25 长）==")
print(f"  装配动作：板右边先滑入右唇下，再放平左边 → 左边板边压下左边 2 个弹性挡块")
print(f"  右唇：从右内壁 x={cx0 + 189.2:.1f} 伸向板右边 x={ox + W:.1f}，唇长 = 伸到板上 hook_len（0.8–1.2）")
print(f"  右唇与右 3 柱：柱心 x=188.6，柱顶 z={Hb}，柱在板边外 2.4；唇 z = [板顶+fit, 板顶+fit+唇厚]，在柱身旁边 → 唇从【柱身】侧面长出（柱就是它的根）")
print(f"  右唇与右压条：压条底 z={cz0:.3f}，唇顶 z={seated_top + fit + 1.0:.3f} → 必须唇顶 ≤ {cz0:.3f}，即唇厚 ≤ {cz0 - seated_top - fit:.3f} ✘ 太薄")
print(f"  右唇避开压条 y 范围 [49.9,77.0] → 右唇只在 y∈[2.2,49.9] 段，取柱 #2(y11.2) 和 #3(y39.8) 之间的段")

print("\n== 思路 F：板边【开槽】让卡舌进（改 PCB）——用户硬性要求『不设安装孔』但没禁板边槽；需用户定 ==")
print("  板左边/右边各开 1–2 个 1.0×板厚 的 V 槽或方槽，卡舌尖伸进槽里 → 卡舌与板同高，受【板边水平推力】(板想往上走 → 槽的上沿顶卡舌)")
print("  问题：板往上走时槽上沿对卡舌是【竖直】力 → 卡舌要竖直退让 → 还是面外弯曲。零解同前。→ 排除")
