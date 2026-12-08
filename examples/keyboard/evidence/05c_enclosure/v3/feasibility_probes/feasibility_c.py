# -*- coding: utf-8 -*-
"""【探针】方案 C 可行性：柱顶弹性卡扣。数不心算。
构型：螺柱顶面（z=壁顶 Hb）起一根竖直悬臂（厚 t 沿 x=推向板的方向，宽 b 沿 y，长 L 沿 z 向上），
      臂顶折成水平卡舌伸向板上（长 hook_len 伸到板上 + gap 跨空气），舌底压进坐实板顶 hook_depth。
装配：板从上方放，板顶平面压在卡舌上表面的导入斜面 → 斜面把竖直力分解出水平分力 → 卡舌向外（离板）弯。
受力：卡舌被推开 = 悬臂「沿 x 弯」（臂是竖直板，弯曲平面 = xz 面）→ I = b·t³/12（t 是臂厚，沿推力方向）。"""
import json, math, sys

p = json.load(open(sys.argv[1], encoding="utf-8"))
lt = p["latches"]; E = lt["mech"]["E_MPa"]; sig_allow = lt["mech"]["sigma_allow_MPa"]
fit = p["outer"]["pcb_fit"]; mf = p["outer"]["min_feature"]
Hb = p["z"]["base_height"]; floor_t = p["z"]["case_floor_t"]; z0 = p["z"]["eda_to_case"]
seated_top = p["clamps"]["z"]["seated_board_top_case"]; t_tot = p["clamps"]["z"]["pcb_thickness_used"]
relief_d = p["z"]["top_cover_relief_depth"]; plate_t = p["plate"]["ledge"]
cz0 = p["clamps"]["z"]["bottom_case"]                       # 顶盖压条底
wall_top_eda = p["z"]["wall_top_eda"]
esp_top = p["z"]["esp32_top_max"]
ox, oy = p["outer"]["pcb_origin"]; W, H = p["board"]["size"]
boss_r = p["mount"]["screw"]["boss_od"] / 2

print("== 几何约束 ==")
print(f"壁顶/柱顶 z={Hb}；坐实板顶 z={seated_top}（板顶在柱顶下方 {Hb - seated_top:.3f}）")
print(f"顶盖：让位坑底 = 壁顶 {Hb}，让位深 {relief_d}，顶盖板体 [{Hb + relief_d}, {Hb + relief_d + plate_t}]，压条底 z={cz0}")
print(f"ESP32 顶(EDA {esp_top}) → 外壳 z={z0 + esp_top:.2f}；顶盖让位区局部坑底 EDA {p['z']['relief_zones'][0]['floor_eda']} → 外壳 z={z0 + p['z']['relief_zones'][0]['floor_eda']:.2f}")
print(f"柱心到板边 5.0，柱半径 {boss_r} → 柱面到板边 {5.0 - boss_r:.2f}；板边到内壁 = 留边 − 柱心偏 = {ox - 2.0:.1f}（内壁 x=2.0）")
print()
print("== 竖直悬臂可用的 z 范围 ==")
print(f"① 悬臂根可从柱顶 z={Hb} 起往上；卡舌必须在板顶 z={seated_top} 附近 → 悬臂要从板顶【往上】长，根在下方 → 根不能在柱顶（柱顶在板顶上方 {Hb - seated_top:.2f}）")
print(f"② 所以悬臂只能从【板顶以下】起：根从柱身 z ≤ {seated_top - 0.5:.2f} 起向上，臂顶到板顶上方 hook_t → 臂长 L ≤ {Hb - seated_top + 0.5:.2f} 量级，且必须绕过柱顶（柱顶 {Hb} 与顶盖让位坑底接触）")
print(f"③ 顶盖让位坑：卡舌顶 z 不得超过 {Hb + relief_d:.2f}（否则顶盖放不下）；卡舌若伸进让位层 [{Hb}, {Hb + relief_d}]，要避开让位坑外的肋")
print(f"④ 顶盖压条底 z={cz0}，压条投影在板上 [171.6..173.6]×[47.7..74.8] 等 → 卡舌若伸到板上 z>{cz0} 会撞压条")
print(f"⑤ 板上 ESP32 顶 z={z0 + esp_top:.2f}（EDA x 154–172，不在右边 1.2 带内）")

print()
print("== 悬臂竖直、根在柱身（z 从 r0 到板顶上方），梁轴核对 ==")
print("推力方向 x（离板）；臂截面 b(沿y)×t(沿x)，长 L(沿z)。弯曲平面 xz → I = b·t³/12，c = t/2 ✔（t 是沿推力方向的厚度）")
# 参数搜索
print("参数搜索：t(沿x厚) ∈ {0.8,1.0,1.2,1.6}，b(沿y宽) ∈ {3,4,5,6}，L(臂长) ∈ {4..8}，hook_len ∈ {0.6,0.8,1.0,1.2}")
need = 1.0 + 2 * fit   # 行程 = hook_len + 2×fit（卡舌尖退出板边面）
best = []
for t in (0.8, 1.0, 1.2, 1.6):
    for b in (3.0, 4.0, 5.0, 6.0):
        for L in (4.0, 5.0, 6.0, 7.0, 8.0):
            for hl in (0.6, 0.8, 1.0, 1.2):
                delta = hl + 2 * fit
                I = b * t ** 3 / 12
                k = 3 * E * I / L ** 3
                F = k * delta
                sig = F * L * (t / 2) / I
                if sig <= sig_allow and F <= 5.0:
                    best.append((sig, F, L, t, b, hl, k))
best.sort(key=lambda r: (r[0]))
print(f"可行解 {len(best)} 个；最软 12 个（σ 升序）：")
for sig, F, L, t, b, hl, k in best[:12]:
    print(f"  L={L} t={t} b={b} hook_len={hl}: σ={sig:5.1f} MPa  F_push={F:.2f} N  k={k:.2f} N/mm")
print()
print("约束过滤：臂长 L 受「根 z ≤ 板顶−0.3、臂顶 z ≤ 让位层内不撞顶盖」限制：")
for r0 in (3.0, 4.0, 5.0):
    Lmax = (Hb + relief_d - 0.5) - r0
    print(f"  根 z={r0} → 臂顶 ≤ {Hb + relief_d - 0.5:.2f}（让位层顶留 0.5）→ L_max={Lmax:.1f}；根 z 要 ≥ 地板 {floor_t} 且不碰板托/USB")
