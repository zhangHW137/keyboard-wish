# -*- coding: utf-8 -*-
"""【探针】v3 弹性挡块的装配可行性——用正确的梁轴重算（不心算）。
结论用于判断：当前登记的挡块（hook_len 1.2 / arm 3.0×0.8 / L 10）能否垂直装入。"""
import json, math, sys

p = json.load(open(sys.argv[1], encoding="utf-8"))
lt = p["latches"]; d = lt["dims"]; E = lt["mech"]["E_MPa"]; sig_allow = lt["mech"]["sigma_allow_MPa"]
fit = p["outer"]["pcb_fit"]; mf = p["outer"]["min_feature"]
Hb = p["z"]["base_height"]; seated_top = lt["z"]["seated_board_top"]; hook_bot = lt["z"]["hook_bottom"]
t_tot = p["clamps"]["z"]["pcb_thickness_used"]
L, w, t = d["arm_len"], d["arm_w"], d["arm_t"]
hl, hd, lead = d["hook_len"], d["hook_depth"], d["lead_in"]
tip_clear = fit                       # 卡钩尖端要退出板边面至少一个配合间隙
delta_req = hl + fit + tip_clear      # 垂直装入：板边必须从卡钩尖端下方通过 → 悬臂面内退让量

def beam(I, c, L):                    # 悬臂梁：k = 3EI/L^3, δ_allow = σ L^2/(3Ec)
    k = 3 * E * I / L ** 3
    return k, sig_allow * L ** 2 / (3 * E * c)

Ix = t * w ** 3 / 12; Iz = w * t ** 3 / 12          # 面内(x 向弯，绕 z 轴) / 面外(z 向弯，绕 x 轴)
kx, dx_allow = beam(Ix, w / 2, L, )
kz, dz_allow = beam(Iz, t / 2, L)
sx = 3 * E * (w / 2) * delta_req / L ** 2           # 退让 delta_req 时的面内应力

print("== 登记值 ==")
print(f"arm L={L} w(x)={w} t(z)={t}; hook_len={hl} hook_depth={hd} lead_in={lead}; board_fit={fit}")
print(f"需要面内退让 δ_req = hook_len + fit + tip_clear = {delta_req:.2f} mm（板边要从卡钩尖端下方过去）")
print("== plan 里用的 I（面外，绕 x 轴）vs 真正需要的面内 I（绕 z 轴）==")
print(f"plan I = {lt['mech']['I']}  (= w*t^3/12 → 面外 z 向弯曲)")
print(f"面内 Ix = t*w^3/12 = {Ix:.3f} mm^4   → k_x = {kx:.2f} N/mm, δ_x允许(σ≤{sig_allow}) = {dx_allow:.3f} mm")
print(f"面外 Iz = w*t^3/12 = {Iz:.3f} mm^4 → k_z = {kz:.2f} N/mm, δ_z允许 = {dz_allow:.3f} mm")
print(f"→ 退让 {delta_req} 时面内应力 σ_x = {sx:.0f} MPa（许用 {sig_allow}）→ {'FAIL' if sx > sig_allow else 'OK'}")
print(f"→ 装入时每挡块推力 F = k_x·δ = {kx * delta_req:.1f} N（3 个 {3 * kx * delta_req:.1f} N）")

print("== 导入斜面方向 ==")
it = lt["items"][0]; hk = it["hook_case"]; left = it["bend_dir"][0] < 0
ox, oy = p["outer"]["pcb_origin"]; W = p["board"]["size"][0]
edge = ox if left else ox + W
tip = hk[2] if left else hk[0]
print(f"卡钩尖端 x={tip}，板边 x={edge}，伸到板上 {abs(tip - edge):.2f}；卡钩底 z={hook_bot}，坐实板顶 z={seated_top}")
print("楔切在卡钩【端面】下沿（朝板内那侧）——只有板沿 -x/+x 水平滑入才会碰到；板是从上方垂直按下的，")
print("板顶平面先碰到卡钩的【水平底面】(面对面，法向竖直)→ 没有水平分力推卡钩 → 卡不住也装不进。")

print("== 可行截面搜索（左带可用 L / 右带可用 L）==")
runs = {e: lt["bands"][e]["runs_y_root"] for e in ("left", "right")}
for e, n in (("left", 2), ("right", 1)):
    longest = max(runs[e], key=lambda r: r[1] - r[0]); band = longest[1] - longest[0]
    L_max = (band - n * t - (n - 1) * 2 * mf) / n if n else 0
    print(f"-- {e}: 最长可用 y 区间 {band:.2f}，{n} 个 → 单臂 L_max ≈ {L_max:.2f}")
    for w_try in (0.8, 1.0, 1.2, 1.6, 2.0, 3.0):
        for hl_try in (0.4, 0.8, 1.2):
            need = hl_try + 2 * fit
            okL = math.sqrt(3 * E * (w_try / 2) * need / sig_allow)
            print(f"   arm_w={w_try} hook_len={hl_try}: 需要 L ≥ {okL:5.2f}  → {'OK' if okL <= L_max else 'FAIL'}", end="")
            if okL <= L_max:
                Luse = L_max
                Ixx = t * w_try ** 3 / 12; kxx = 3 * E * Ixx / Luse ** 3
                print(f"  (k_x={kxx:.2f} N/mm, 装入推力 {kxx * need:.2f} N/个)")
            else:
                print()
