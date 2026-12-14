#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从外壳规划/建模/核对产物生成「首件检验卡」（Markdown）。

为什么要脚本生成：检验卡上的每个标称值都必须和模型一致。手抄过一次就抄错过量纲
（把「地板顶→板托顶 1.8」写成「内净高 3.80」）——追这个数时才发现 plan 的算式漏加地板厚。
所以本脚本**不含任何尺寸决定**，全部读 plan / stackup / build_out / verify_step，读不到就报错退出。

用法：
  python enclosure_inspection_card.py --plan plan_v4.json --stackup data/mechanical_stackup.json \\
      --build-out build_out.json --build-log build_log.txt --verify verify/v4/verify_step.json --out 外壳首件检验卡_v4.md
退出码：0 生成；1 断言不符（不写盘）；2 输入缺失
"""
from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path


def load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def f(x, n=2):
    return ("%." + str(n) + "f") % x


def build(p, ms, b, n_mut, n_mut_all, vs, ver, plan_path_arg=None):
    fdm = ms["fdm"]
    fit = fdm["fit_clearance_mm"]
    mf = fdm["min_feature_mm"]
    z = p["z"]
    st = p["stops"]
    sc = p["mount"]["screw"]
    bp = ms["below_pcb"]

    # ---- 一致性断言：四份产物必须是同一个模型 ----
    assert bp["items"] == z["below_pcb_items"] and bp["reserve_mm"] == z["below_pcb_reserve"], "stackup 与 plan 的 below_pcb 不一致（plan 没重跑？）"
    assert n_mut == n_mut_all and n_mut > 0, ("变异行数不符", n_mut, n_mut_all)
    assert b["ok"] is True and all(v is True for k, v in b["results"].items() if k.startswith("S")), "建模自检未全过"
    assert vs["ok"] is True, "独立核对未通过"
    assert Path(vs["plan"]).name == Path(ver["plan"]).name, ("核对器用的 plan 不是本次输入", vs["plan"], ver["plan"])
    if plan_path_arg is not None:
        assert Path(plan_path_arg).name == Path(ver["plan"]).name, ("命令行 --plan 与 meta/verify 的 plan 不是同一版", plan_path_arg, ver["plan"])
    n_bars_plan = len((p.get("clamps") or {}).get("items") or [])
    assert n_bars_plan == b["results"]["_S12"]["n_bars"] == vs["n_bars"], ("压条数量三方不一致(plan/build/verify)", n_bars_plan, b["results"]["_S12"]["n_bars"], vs["n_bars"])
    if "_S17" in b["results"]:
        rz_plan = sorted(r_.get("part", "?") for r_ in (p.get("relief_zones") or []))
        rz_build = sorted(b["results"]["_S17"]["measured"].keys())
        assert rz_plan == rz_build, ("高件让位坑清单 plan 与建模 S17 不一致", rz_plan, rz_build)
    assert abs(vs["bars"][0]["bar_bottom_z"] - b["results"]["_S12"]["bar_z"][0]) < 1e-6, "核对器与建模的压条底 z 不一致"
    assert abs(vs["bars"][0]["pcb_top_z_under_bar"] - (z["pcb_bottom"] + z["eda_to_case"] - fit + p["board"]["thickness_total"])) < 1e-6, "核对器坐实板顶与 plan 推导不一致"

    L, W = p["outer"]["size"]
    Hb = z["base_height"]
    Ht = Hb + z["top_cover_relief_depth"] + p["plate"]["ledge"]
    s3 = b["results"]["_S3"]
    assert abs(Ht - s3["lid_body_z_at_corner_col"][1]) < 1e-6 and abs(Hb - s3["lid_body_z_at_corner_col"][0]) < 1e-6, ("总高/底壳高与建模 S3 不一致", Hb, Ht, s3)
    seat_bot = (z["pcb_bottom"] + z["eda_to_case"]) - fit
    seat_top = seat_bot + p["board"]["thickness_total"]
    assert abs(seat_bot - st["z"]["seated_board_bottom"]) < 1e-6 and abs(seat_top - st["z"]["seated_board_top"]) < 1e-6, "坐实板底/顶与 plan.stops.z 不一致"
    s16 = b["results"]["_S16"]
    free = z["free_under_seated_board"]
    assert abs(s16["free_under_seated_board_measured"] - free) < 0.05 and abs(s16["floor_top_measured"] - z["case_floor_t"]) < 0.05, ("S16 实体量测与 plan 不一致", s16, free)
    assert abs(seat_bot - z["case_floor_t"] - free) < 1e-6, "板托顶 − 地板顶 ≠ 板下净空间"
    need = z["below_pcb_deepest"] + z["below_pcb_reserve"]
    assert free >= need, ("板下净空间 < 实测最深 + 预留", free, need)

    # ---- v6 新增：USB 后壁贯通让位与键区下沉的自洽断言 ----
    # 为什么加（2026-12-13 ECR-006 独立复审 §4）：卡片上 5.1/5.2/5.4/5.7/2.5 五处量法
    # 写的是 v5 之前的几何（9.44 宽口、z=9.3 水平台肩、让位深 1.80、通道高 6.50、游隙 ≤0.30），
    # 而 v6 建模已改为「后壁 13.20 净宽 Z≥5.50 贯通」+「键区下沉 0.12」。脚本不改，下一版仍会重复抄错。
    # 断言只保证几何自洽，**不保证卡片写的是新口径**——后者由 selftest 对输出文本独立重算核对。
    u_a = p["usb"]
    pc_a = p["plug_channel"]
    ox_a, oy_a = p["outer"]["pcb_origin"]
    br = p.get("usb_boot_relief")
    if br:
        ux0, ux1 = u_a["center_x"] + ox_a - u_a["width"] / 2, u_a["center_x"] + ox_a + u_a["width"] / 2
        assert br["x"][0] <= ux0 + 1e-9 and br["x"][1] >= ux1 - 1e-9, \
            ("后壁让位未包住底壳连接器口（护套仍会顶后壁）", br["x"], [round(ux0, 3), round(ux1, 3)])
        px0, px1 = pc_a["x"][0] + ox_a, pc_a["x"][1] + ox_a
        assert br["x"][0] <= px0 + 1e-9 and br["x"][1] >= px1 - 1e-9, \
            ("后壁让位未包住顶盖贯通槽（外口收窄段仍在）", br["x"], [round(px0, 3), round(px1, 3)])
        assert br["z_bottom_case"] < Hb, ("后壁让位下沿不低于壁顶，底壳段开口不贯通", br["z_bottom_case"], Hb)
        assert abs((br["x"][1] - br["x"][0]) - br["width"]) < 1e-6, ("后壁让位 width 与 x 区间不自洽", br)
        assert abs(br["usb_center_x_case"] - (u_a["center_x"] + ox_a)) < 1e-3, \
            ("后壁让位中心与连接器口中心不一致", br["usb_center_x_case"], round(u_a["center_x"] + ox_a, 3))
        if "_S19" in b["results"]:
            s19 = b["results"]["_S19"]
            envs = s19.get("envelopes") or {}
            hit = {k: v for k, v in envs.items() if (v.get("base_mm3") or 0) or (v.get("lid_mm3") or 0)}
            assert not hit, ("建模 S19：护套包络与壳体相交，后壁让位不足", hit)
            assert abs(s19["center_xz"][0] - br["usb_center_x_case"]) < 1e-3, \
                ("建模 S19 护套中心与 plan 后壁让位中心不一致", s19.get("center_xz"), br["usb_center_x_case"])
        # ---- ECR-008（2026-12-13）两段式盲坑的几何自洽 ----
        lp_a = br.get("lid_pocket")
        if lp_a:
            zt_a = Hb + p["z"]["top_cover_relief_depth"] + p["plate"]["ledge"]
            assert abs((lp_a["y"][1]) - br["y"][0]) < 1e-6, \
                ("盲坑段后沿必须正好接贯通段起点（两段不能脱开或重叠）", lp_a["y"], br["y"])
            assert lp_a["y"][0] < lp_a["y"][1], ("盲坑段 y 区间反向", lp_a["y"])
            assert lp_a["conn_clearance"] >= p["outer"]["pcb_fit"] - 1e-9, \
                ("盲坑顶距连接器顶小于配合间隙（本体会顶进顶盖）", lp_a["conn_clearance"], p["outer"]["pcb_fit"])
            assert lp_a["roof_left"] >= p["outer"]["min_feature"] - 1e-9, \
                ("盲坑挖穿顶面 / 剩余顶厚 < 最小特征", lp_a["roof_left"], p["outer"]["min_feature"])
            assert abs((zt_a - lp_a["z_top_case"]) - lp_a["roof_left"]) < 1e-6, \
                ("剩余顶厚与 z_top_case 不自洽", round(zt_a - lp_a["z_top_case"], 4), lp_a["roof_left"])
            assert abs((lp_a["z_top_case"] - Hb) - lp_a["depth_from_lid_bottom"]) < 1e-6, \
                ("盲坑深与 z_top_case 不自洽", round(lp_a["z_top_case"] - Hb, 4), lp_a["depth_from_lid_bottom"])
            assert br["x"][0] <= lp_a["x"][0] + 1e-9 and br["x"][1] >= lp_a["x"][1] - 1e-9, \
                ("贯通段未包住盲坑段（护套进不去）", br["x"], lp_a["x"])
            if "_S20" in b["results"] and not b["results"]["_S20"].get("skipped"):
                s20 = b["results"]["_S20"]
                assert s20["conn_hit_should_0"] == 0, ("建模 S20(a)：连接器本体包络撞顶盖", s20["conn_hit_should_0"])
                assert abs(s20["roof_thickness_measured"] - lp_a["roof_left"]) < 0.01, \
                    ("建模 S20(c) 实测顶厚与 plan 不一致", s20["roof_thickness_measured"], lp_a["roof_left"])
                assert s20["thru_section_should_0"] == 0, ("建模 S20(d)：贯通段被封住，护套插不进", s20["thru_section_should_0"])
        elif "_S20" in b["results"] and b["results"]["_S20"].get("skipped"):
            pass                                              # v6 及以前：无盲坑，S20 跳过是预期
    drop = float(p["plate"].get("keyfield_drop", 0.0))
    # ---- v8 新增：lcd 倒角/托钩的几何自洽（生成前拦截旧 plan/参数错配） ----
    lch_a = (p.get("lcd") or {}).get("chamfer")
    lhk_a = (p.get("lcd") or {}).get("hooks")
    if lch_a:
        assert abs(lch_a["z_to"] - Ht) < 1e-6, ("倒角顶面 z_to ≠ 顶盖总高（外扩开口不在顶面）", lch_a["z_to"], Ht)
        assert Hb < lch_a["z_from"] < lch_a["z_to"], ("倒角 z 区间不在顶盖范围内", lch_a)
        # 悬挑角判据（2026-12-14 修正：初版误用 min_feature 比水平外扩量——外扩量是水平放样距离，
        # 斜面与顶盖实体连续相连非孤立薄墙，适用的是 FDM 悬挑角而非最小壁厚）：
        # 悬挑角（自竖直方向）= atan(expand / z_span)，≤ 50° 无需支撑。
        import math as _m
        _span = float(lch_a["z_to"]) - float(lch_a["z_from"])
        _ang = _m.degrees(_m.atan2(float(lch_a["expand"]), _span))
        assert _ang <= 50.0, ("倒角悬挑角 > 50°（FDM 需支撑，斜面会塌）", round(_ang, 1))
        assert float(lch_a["expand"]) > 0, ("外扩量必须为正（否则无倒角）", lch_a["expand"])
    if lhk_a:
        assert lhk_a["z_top"] > Hb + 0.05, ("托钩未深入顶盖底层（挂不住窗壁）", lhk_a)
        assert lhk_a["z_bot"] < Hb, ("托钩未凸出顶盖底面（无限位作用）", lhk_a)
        assert float(lhk_a["clearance_to_frame"]) > 0, ("托钩与屏框间隙为负（压框）", lhk_a)
        if "_S21" in b["results"] and not b["results"]["_S21"].get("skipped"):
            s21 = b["results"]["_S21"]
            assert s21.get("hooks_ok") is True, ("建模 S21：托钩缺失或 z 不符", s21.get("hooks_meas"))
            assert s21.get("aa_hit_should_0") == 0, ("建模 S21：托钩侵入屏 AA 显示区", s21.get("aa_hit_should_0"))
            assert all(v == 0 for v in s21.get("top_open_should_0") or [0]), ("建模 S21：顶面外扩开口被封", s21.get("top_open_should_0"))
    if drop > 0:
        kr, kp = p["plate"]["key_relief_top_case"], p["plate"]["key_plate_top_case"]
        assert abs((kr - Hb) - (z["top_cover_relief_depth"] - drop)) < 1e-6, \
            ("键区让位深 ≠ relief − drop", round(kr - Hb, 4), round(z["top_cover_relief_depth"] - drop, 4))
        assert abs((kp - kr) - p["plate"]["ledge"]) < 1e-6, \
            ("键区卡扣工作厚 ≠ 定位板厚", round(kp - kr, 4), p["plate"]["ledge"])
        if "_S18" in b["results"]:
            s18 = b["results"]["_S18"]
            assert abs(s18["ledge_thickness_measured"] - (kp - kr)) < 1e-6, \
                ("建模 S18 实测卡扣厚与 plan 不一致", s18.get("ledge_thickness_measured"), round(kp - kr, 4))
            assert abs(s18["rib_zmax_measured"] - kp) < 1e-6, \
                ("建模 S18 实测键面 z 与 plan 不一致", s18.get("rib_zmax_measured"), kp)
    n_chk = len([k for k in b["results"] if k.startswith("S")])

    L_ = []
    A = L_.append
    A("# 外壳首件检验卡 %s（键盘许愿式硬件设计 · 会计键盘）\n" % ver["version"])
    A("| 项 | 内容 |")
    A("|---|---|")
    A("| 文档目的 | 首件 3D 打印完成后，按本卡逐项量测并打勾；不合格项写实测值与处理意见，回写 stackup/plan |")
    A("| 对应交付物 | 底壳 `KWB_Base.stl`、顶盖 `KWB_Lid.stl`（`%s`） |" % ver["deliver_dir"])
    A("| 模型状态 | 建模自检 %d 项 PASS、变异 %d 项全部触发；独立核对（用户裸板 STEP）PASS；对照 %s |" % (n_chk, n_mut, ver["controls"]))
    A("| 数据来源 | 尺寸全部由 `scripts/enclosure_inspection_card.py` 从 plan / stackup / build_out / verify_step 读出生成（含跨产物一致性断言，产物不同版即拒写），不手抄 |")
    A("| 量具 | 数显卡尺（0.01）、深度尺、塞尺（0.02–1.0）、M2×6 自攻螺钉 5 颗、实物 PCB |")
    A("| 状态 | **未执行**（首件尚未打印） |\n")

    A("## 修订记录\n")
    A("| 版本 | 日期 | 修改 |")
    A("|---|---|---|")
    for r in ver["revisions"]:
        A("| %s | %s | %s |" % tuple(r))
    A("")

    A("## 1. 外形与总体尺寸\n")
    A("| # | 检查项 | 标称 (mm) | 公差 | 量法 | 判据 | 实测 | □ |")
    A("|---|---|---|---|---|---|---|---|")
    A("| 1.1 | 底壳外形 长×宽 | %s × %s | ±0.3 | 卡尺，四边中部各量一次 | 三次极差 ≤ 0.3 | | ☐ |" % (f(L, 1), f(W, 1)))
    A("| 1.2 | 底壳高（壁顶，不含螺柱） | %s | ±0.2 | 卡尺深度尺，从外底量到内壁顶，四角 | 均在公差内 | | ☐ |" % f(Hb, 1))
    A("| 1.3 | 装配后总高 | %s | ±0.3 | 顶盖扣上（不打螺钉），卡尺量四角 | 四角极差 ≤ 0.3（板托/壁顶共面） | | ☐ |" % f(Ht, 1))
    A("| 1.4 | 内腔 长×宽 | %s × %s | +0.3/−0 | 卡尺量内壁对边 | 不小于标称 | | ☐ |" % (f(p["outer"]["cavity"][2] - p["outer"]["cavity"][0], 1), f(p["outer"]["cavity"][3] - p["outer"]["cavity"][1], 1)))
    A("| 1.5 | 壁厚 / 地板厚 | %s / %s | −0.2 | 卡尺；地板在无特征处量 | ≥ 标称 − 0.2 | | ☐ |" % (f(p["outer"]["wall"], 1), f(z["case_floor_t"], 1)))
    A("| 1.6 | 最小特征：挡块/压条/筋 | ≥ %s | — | 目视 + 塞尺；重点看后挡块、压条根部 | 无缺失、无断裂 | | ☐ |" % f(mf, 1))
    A("")

    A("## 2. PCB 装配（底壳托+框 / 顶盖压）\n")
    A("| # | 检查项 | 标称 (mm) | 量法 | 判据 | 实测 | □ |")
    A("|---|---|---|---|---|---|---|")
    A("| 2.1 | 板放得进 | — | 板从上方放入底壳 | 不用力、不卡，自然落底 | | ☐ |")
    A("| 2.2 | **板底坐在板托上**（4 个板托顶 z） | %s | 板放入后目视四角板托与板底贴合；塞尺 0.05 试塞板底与板托之间 | 四处都塞不进 0.05 | | ☐ |" % f(seat_bot, 2))
    A("| 2.3 | **左右挡块-板缝** | %s（每侧） | 板推到底壳左壁，塞尺量右侧两段挡块与板边；再反向 | 四段缝 ∈ [%s, %s] | | ☐ |" % (f(fit, 2), f(fit - 0.05, 2), f(fit + 0.1, 2)))
    A("| 2.4 | **后挡块-板缝** | %s | 板推向后壁，塞尺量两段后挡块与板边 | 两段缝 ∈ [%s, %s] | | ☐ |" % (f(fit, 2), f(fit - 0.05, 2), f(fit + 0.1, 2)))
    # 2.5 游隙：必须写明是「单侧」还是「总行程」。旧卡写「游隙 ≤ 0.30」——而 fit 每侧 0.20，
    # x/y 两向总行程标称各 0.40（实测 plan：左/右/后/前单侧缝均 0.20）。按总行程 0.30 判会把
    # 合格品判不合格、按单侧 0.30 判则会把「单侧 0.30 的松板」误判合格。
    # 2026-12-13 ECR-006 复审 §4：现卡须明确单侧/总行程口径。
    # 判据口径：单侧 ∈ [fit−0.05, fit+0.1]（与 2.3/2.4 同源）；总行程 ≤ 标称 + 0.1。
    g_left = (p["pcb_rect"][0] + ox_a) - max(s_["rect_case"][2] for s_ in st["items"] if s_["edge"] == "left")
    g_right = min(s_["rect_case"][0] for s_ in st["items"] if s_["edge"] == "right") - (p["pcb_rect"][2] + ox_a)
    g_back = min(s_["rect_case"][1] for s_ in st["items"] if s_["edge"] == "back") - (p["pcb_rect"][3] + oy_a)
    g_front = (p["pcb_rect"][1] + oy_a) - p["outer"]["cavity"][1]
    for nm, gv in (("left", g_left), ("right", g_right), ("back", g_back), ("front", g_front)):
        assert abs(gv - fit) < 1e-6, ("%s 单侧缝 ≠ fit（挡块/内壁没按 fit 定位？）" % nm, nm, round(gv, 4), fit)
    tx, ty = g_left + g_right, g_front + g_back
    A("| 2.5 | **板不能平移**（x/y） | **单侧**缝 %s（x 向左 %s / 右 %s；y 向前 %s / 后 %s）；**总行程**标称 x %s、y %s | 手指推板四边；塞尺量单侧缝 | **单侧** ∈ [%s, %s]；**总行程** x ≤ %s、y ≤ %s（标称 + 0.1）。⚠ 若按总行程 ≤ 0.30 验收须先实测并调整挡块 | | ☐ |"
      % (f(fit, 2), f(g_left, 2), f(g_right, 2), f(g_front, 2), f(g_back, 2), f(tx, 2), f(ty, 2),
         f(fit - 0.05, 2), f(fit + 0.1, 2), f(tx + 0.1, 2), f(ty + 0.1, 2)))
    A("| 2.6 | 顶盖扣上后板被压住 | 间隙 %s | 顶盖扣上（不打钉），手指从屏窗/键孔下按板 | 板不下沉、不晃 | | ☐ |" % f(vs["bars"][0]["gap_mm"], 2))
    A("| 2.7 | 挡块 z 覆盖板厚 | 挡块顶 z %s = 坐实板顶 %s | 板放入后目视挡块顶面与板顶齐平 | 齐平或挡块略低 ≤ 0.1 | | ☐ |" % (f(st["z"]["top"], 3), f(seat_top, 3)))
    A("| 2.8 | 拆装可逆 | — | 取下顶盖，板应能直接取出（无卡扣） | 不需工具 | | ☐ |")
    A("")
    A("挡块明细（来自 plan.stops，外壳坐标）：\n")
    A("| 边 | # | x 范围 | y 范围 | 长 |")
    A("|---|---|---|---|---|---|")
    for it in st["items"]:
        r = it["rect_case"]
        A("| %s | %d | %s – %s | %s – %s | %s |" % (it["edge"], it["i"], f(r[0], 2), f(r[2], 2), f(r[1], 2), f(r[3], 2), f(it["len"], 3)))
    A("")
    A("板托（plan.supports.rects，EDA 坐标；外壳坐标 = EDA + pcb_origin %s）：%s\n" % (p["outer"]["pcb_origin"], [[round(v, 2) for v in r] for r in p["supports"]["rects"]]))

    A("## 3. 板下深度（用户决定：实测后登记，预留 %s mm）\n" % f(bp["reserve_mm"], 1))
    A("首件到手后用卡尺/深度尺量实物，把实测值回写 `mechanical_stackup.json → below_pcb._audit_first_article`。**实测大于登记值 → 必须改登记并重建外壳。**\n")
    A("| # | 件 | 登记 (mm) | 量法 | 判据 | 实测 | □ |")
    A("|---|---|---|---|---|---|---|")
    A("| 3.1 | MX 固定脚伸出板底 | %s | 轴体插到裸板（不焊），卡尺 depth 从板底量到脚尖，量 3 个键 | ≤ 登记 + 0.2 | | ☐ |" % f(bp["items"]["mx_switch_legs"], 2))
    A("| 3.2 | MX 中心导向柱伸出板底 | %s | 同上，量中心柱 | ≤ 登记 + 0.2 | | ☐ |" % f(bp["items"]["mx_switch_center_post"], 2))
    A("| 3.3 | MX 引脚伸出板底（焊后） | %s | 焊好的板，板底面到引脚尖端（含焊点） | ≤ 登记 + 0.2 | | ☐ |" % f(bp["items"]["mx_switch_pins"], 2))
    A("| 3.4 | USB-C 外壳脚 | %s | 焊好的板，目视外壳脚是否露出板底 | 不露出；露出则登记 | | ☐ |" % f(bp["items"]["usbc_shell_legs"], 2))
    A("| 3.5 | 贴片件焊锡圆角 | %s | 板底 SMD 焊点最高处 | ≤ 登记 | | ☐ |" % f(bp["items"]["smd_solder_fillet"], 2))
    A("| 3.6 | **净空复核**：最深 + 预留 + fit + 0.1 | %s | 3.1–3.5 最大值按公式重算 | = %s；若变大 → 底壳加高 | | ☐ |" % (f(z["under_pcb_clearance"], 2), f(z["under_pcb_clearance"], 2)))
    A("| 3.7 | **板下净空间**（地板顶 → 坐实板底） | %s | 深度尺量地板顶到板托顶（板放上后量不到）；建模 S16 实体量测 %s | ≥ %s（实测最深 + 预留）且 ≤ 标称 + 0.2 | | ☐ |" % (f(free, 2), f(s16["free_under_seated_board_measured"], 2), f(need, 2)))
    A("")

    A("## 4. 螺柱与螺钉（M2 自攻，%d 根，全在板外留边）\n" % len(p["mount"]["screws"]))
    A("| # | 检查项 | 标称 | 量法 | 判据 | 实测 | □ |")
    A("|---|---|---|---|---|---|---|")
    A("| 4.1 | 柱外径 | Ø%s | 卡尺 | ±0.2 | | ☐ |" % f(sc["boss_od"], 1))
    A("| 4.2 | 导向孔（柱内）/ 顶盖通孔 | Ø%s / Ø%s | 试拧 M2×6 | 能拧入、不滑丝、柱不裂 | | ☐ |" % (f(sc["pilot_d"], 2), f(sc["thru_d"], 2)))
    A("| 4.3 | 顶盖沉头 | Ø%s 深 %s | 螺钉拧紧后头面 | 齐平或低于顶面 ≤ 0.2 | | ☐ |" % (f(sc["cb_d"], 2), f(sc["cb_depth"], 2)))
    A("| 4.4 | 柱心位置（外壳坐标） | %s | 卡尺从左边/下边量 | ±0.3 | | ☐ |" % ", ".join("(%s, %s)" % (f(s["x"], 1), f(s["y"], 1)) for s in p["mount"]["screws"]))
    ox, oy = p["outer"]["pcb_origin"]
    bw, bh = p["board"]["size"]
    boss_gap = min(min(abs(s_["x"] - ox), abs(s_["x"] - (ox + bw)), abs(s_["y"] - oy), abs(s_["y"] - (oy + bh))) for s_ in p["mount"]["screws"]) - sc["boss_od"] / 2
    A("| 4.5 | 柱不穿板 | 柱面到板边最近 %s | 板放入后目视 5 柱与板边；卡尺量柱面到板边 | 全在板外，≥ %s | | ☐ |" % (f(boss_gap, 2), f(fdm["min_feature_mm"], 1)))
    A("")

    A("## 5. 开口与让位\n")
    u = p["usb"]
    A("| # | 检查项 | 标称 | 量法 | 判据 | 实测 | □ |")
    A("|---|---|---|---|---|---|---|")
    if br:
        # v6：USB 后壁局部贯通让位，取代 v5 的「底壳 9.44 宽口 + 顶盖 10.19 宽槽 + z=9.3 台肩」。
        # 实体探针（Temp/jlc_contest/card105/probe_v5.py，27/27 含 3 条阳性对照）已确认：
        #   底壳窗内 z5.50–9.30 无料、窗下沿 z5.30–5.48 有料、窗两侧有料；
        #   顶盖外口段 y≥78.00 为 13.20 无料；往内段 y<77.95 收窄为 10.194，两侧差集有料。
        A("| 5.1 | USB-C 后壁开口（底壳段） | 净宽 %s（x %s–%s），下沿 z %s，上至壁顶 z %s | 卡尺量后壁开口净宽与下沿高度；用实物 USB-C 线插头试插 | 净宽 ≥ %s；下沿 z = %s ± 0.2；插头能插到底、外壳不干涉 | | ☐ |"
          % (f(br["width"], 2), f(br["x"][0], 2), f(br["x"][1], 2), f(br["z_bottom_case"], 2), f(Hb, 2),
             f(br["width"] - 0.3, 2), f(br["z_bottom_case"], 2)))
        lp = br.get("lid_pocket")
        if lp:
            # ECR-008（2026-12-13）：顶盖 USB 槽改两段式——板上方段是**背面盲坑**（顶面无开口），
            #   只有后壁段贯通。v6 卡片的「往内 y<77.95 收窄至 10.194」是贯通槽口径，v7 已不成立。
            A("| 5.2 | USB-C 顶盖开口（**两段式**） | **贯通段**（后壁）宽 %s，y %s → 外壳后缘，贯穿顶盖；**盲坑段**（板上方）宽 %s，y %s–%s，**只挖背面**到 z %s，顶面保留厚 %s | **分两段量**：卡尺在 y ≥ %s 处量贯通口净宽；盲坑段在**顶面**应无开口——目视顶面连续，再用深度尺从背面量坑深 | 贯通口净宽 ≥ %s；顶面在 y %s–%s 段**必须连续无孔**；盲坑顶厚 ≥ %s（薄于此则强度不足） | | ☐ |"
              % (f(br["width"], 2), f(lp["y"][1], 2), f(lp["width"], 2), f(lp["y"][0], 2), f(lp["y"][1], 2),
                 f(lp["z_top_case"], 2), f(lp["roof_left"], 2),
                 f(lp["y"][1], 2), f(br["width"] - 0.3, 2),
                 f(lp["y"][0], 2), f(lp["y"][1], 2), f(lp["roof_left"] - 0.3, 2)))
        else:
            A("| 5.2 | USB-C 贯通槽（顶盖段） | **外口**宽 %s（y ≥ %s 到外壳后缘）；**往内** y < %s 收窄至 %s | **分截面量**：卡尺在 y ≥ %s 处量外口净宽，再在 y < %s 处量内段槽宽 | 外口净宽 ≥ %s；内段槽宽 = %s ± 0.2；插头护套不卡 y = %s 处的收窄台阶 | | ☐ |"
              % (f(br["width"], 2), f(br["y"][0], 2), f(br["y"][0], 2), f(p["plug_channel"]["width"], 2),
                 f(br["y"][0], 2), f(br["y"][0], 2), f(br["width"] - 0.3, 2),
                 f(p["plug_channel"]["width"], 2), f(br["y"][0], 2)))
    else:
        A("| 5.1 | USB-C 开口（底壳段） | 宽 %s，z %s–%s | 卡尺；用实物 USB-C 线插头试插 | 插头能插到底、外壳不干涉 | | ☐ |" % (f(u["width"], 2), f(z["eda_to_case"] + u["z_bottom"], 2), f(Hb, 2)))
        A("| 5.2 | USB-C 贯通槽（顶盖段） | 宽 %s，z %s–%s | 同上；注意 z=%s 处两侧各有 %s 的水平台肩 | 插头护套不卡台肩 | | ☐ |" % (f(p["plug_channel"]["width"], 2), f(Hb, 2), f(Ht, 2), f(Hb, 2), f((p["plug_channel"]["width"] - u["width"]) / 2, 2)))
    A("| 5.3 | 键孔 | %d 个 %s×%s（圆角 R%s） | 装 1 个 MX 轴试插（不放定位板） | 轴体能从顶盖上方插入 PCB，不被顶盖卡住 | | ☐ |" % (p["n_keys"], f(p["plate"]["cutout_model"], 2), f(p["plate"]["cutout_model"], 2), f(p["plate"]["cutout_corner_r"], 1)))
    if drop > 0:
        # v6 键区局部下沉 drop：键区让位深 = relief − drop，卡扣工作厚仍 = 定位板厚 ledge。
        # 实体探针确认：让位坑环 z9.35–10.96 无料、卡扣层同环 z11.00–12.46 有料、
        # z12.50–12.60 无料（键面 12.48）；非键区干净点 z12.50–12.60 有料（顶 12.60）。
        A("| 5.4 | 键帽间隙（**键区**） | 让位坑 %s×%s，**键区让位深 %s**（坑底 z %s → 坑顶 z %s）；键区顶面 z %s | 深度尺量键区让位坑深（从壁顶 z %s 量到坑顶）；装 1 个键帽按到底 | 让位深 = %s ± 0.15；键帽不刮顶盖；相邻键帽不干涉 | | ☐ |"
          % (f(p["plate"]["relief_size"], 2), f(p["plate"]["relief_size"], 2),
             f(p["plate"]["key_relief_top_case"] - Hb, 2), f(Hb, 2), f(p["plate"]["key_relief_top_case"], 2),
             f(p["plate"]["key_plate_top_case"], 2), f(Hb, 2), f(p["plate"]["key_relief_top_case"] - Hb, 2)))
        A("| 5.4b | **卡扣工作厚度**（键区定位板） | %s（坑顶 z %s → 键面 z %s） | 卡尺量键区定位板厚（键孔边缘到板面）；或量键区台阶高 = 非键区顶 %s − 键区顶 %s = %s | 厚度 = %s ± 0.1；< %s 则卡扣强度不足须复核 | | ☐ |"
          % (f(p["plate"]["key_plate_top_case"] - p["plate"]["key_relief_top_case"], 2),
             f(p["plate"]["key_relief_top_case"], 2), f(p["plate"]["key_plate_top_case"], 2),
             f(Ht, 2), f(p["plate"]["key_plate_top_case"], 2), f(drop, 2),
             f(p["plate"]["key_plate_top_case"] - p["plate"]["key_relief_top_case"], 2),
             f(p["plate"]["key_plate_top_case"] - p["plate"]["key_relief_top_case"] - 0.1, 2)))
        A("| 5.4c | 非键区顶面（屏侧/压条区） | z %s（不随键区下沉） | 卡尺量屏窗旁顶面高度 | = %s ± 0.2；低于 %s 则压条区余厚不足 | | ☐ |" % (f(Ht, 2), f(Ht, 2), f(Ht - 0.2, 2)))
    else:
        A("| 5.4 | 键帽间隙 | 让位坑 %s×%s 深 %s | 装 1 个键帽，按到底 | 键帽不刮顶盖；相邻键帽不干涉 | | ☐ |" % (f(p["plate"]["relief_size"], 2), f(p["plate"]["relief_size"], 2), f(z["top_cover_relief_depth"], 2)))
    if lch_a:
        # v8 屏窗两段口径：直壁段窗 = plan 窗口尺寸；顶面开口 = 窗口 + 2*expand（45° 外扩倒角）。
        # 检验员从顶面卡尺量会量到外扩开口——旧口径只写窗口尺寸会把合格品误判「开口偏大不合格」。
        w_straight = (p["lcd"]["window"][2] - p["lcd"]["window"][0], p["lcd"]["window"][3] - p["lcd"]["window"][1])
        w_top = (w_straight[0] + 2 * float(lch_a["expand"]), w_straight[1] + 2 * float(lch_a["expand"]))
        A("| 5.5 | 屏窗（**两段口径**） | **直壁段**（背面到 z %s）%s × %s；**顶面开口**（45° 外扩倒角）%s × %s | **分两段量**：卡尺从背面量直壁窗口（四边取中）；从顶面量外扩开口（每边应比直壁段大 %s） | 直壁段 = %s ± 0.2；顶面开口 = %s ± 0.3；倒角面连续无缺口 | | ☐ |"
          % (f(lch_a["z_from"], 2), f(w_straight[0], 2), f(w_straight[1], 2), f(w_top[0], 2), f(w_top[1], 2),
             f(lch_a["expand"], 1), f(w_straight[0], 2), f(w_top[0], 2)))
    else:
        A("| 5.5 | 屏窗 | %s | 卡尺；屏装上后目视 | 屏可视区全露出，边缘 ≥ 0.2 | | ☐ |" % " × ".join(f(v, 2) for v in (p["lcd"]["window"][2] - p["lcd"]["window"][0], p["lcd"]["window"][3] - p["lcd"]["window"][1])))
    if lhk_a:
        # v8 托钩：屏装上后从屏窗斜看钩尖应压住屏框上沿；钩体向下凸出顶盖底面，从背面可见 4 个小凸台
        A("| 5.5b | **屏幕框限位托钩 ×4** | 窗四角各 1 钩，长 %s 深 %s，z %s–%s（凸出顶盖底面 %s）；与屏框顶间隙 %s | 顶盖背面目视 4 个小凸台齐全；屏装上后斜看钩尖落在框上沿外侧；屏框向上推应被钩挡住 | 4 钩齐全不缺；框上移被挡；钩不入显示区（通电目视四角无遮挡） | | ☐ |"
          % (f(lhk_a["protrude"], 1), f(lhk_a["size_xy"], 1), f(lhk_a["z_bot"], 2), f(lhk_a["z_top"], 2),
             f(Hb - lhk_a["z_bot"], 2), f(lhk_a["clearance_to_frame"], 2)))
    rz = p.get("relief_zones") or []
    rz_txt = "；".join("%s 深 %s" % (r_.get("part", "?"), f(r_["depth"], 2)) for r_ in rz) or "（plan 无高件让位坑）"
    A("| 5.6 | 高件让位坑 | %s | 模块焊上后扣顶盖 | 不压模块及其屏蔽罩 | | ☐ |" % rz_txt)
    if br:
        # 旧卡 5.7 写「通道高 6.50」——6.50 是 plan 里**测试护套包络**的高度，不是壳体开口高度。
        # v6 后壁已开顶：从窗下沿 z %s 到外壳顶 z %s 的实际高差 = %s。
        env = br.get("test_envelopes_mm") or []
        env_txt = " / ".join("%s×%s" % (f(e[0], 2), f(e[1], 2)) for e in env) or "—"
        A("| 5.7 | 插头通道（后壁开顶） | 后壁开口高差 %s（下沿 z %s → 外顶 z %s）；建模核对的护套包络 %s 均 0 碰撞 | 插上 USB-C 线，量线头护套与开口的上下余量；插头插到底 | 插头能完全插入；护套上下不顶壳体 | | ☐ |"
          % (f(Ht - br["z_bottom_case"], 2), f(br["z_bottom_case"], 2), f(Ht, 2), env_txt))
    else:
        A("| 5.7 | 插头通道 | 高 %s | 插上 USB-C 线，线头护套不顶顶盖 | 能完全插入 | | ☐ |" % f(p["plug_channel"]["height"], 2))
    A("")

    A("## 6. 打印质量（FDM 通用）\n")
    A("| # | 检查项 | 判据 | 实测 | □ |")
    A("|---|---|---|---|---|")
    A("| 6.1 | 首层粘附 / 翘边 | 平面度 ≤ 0.3（塞尺在平板上试塞外底） | | ☐ |")
    A("| 6.2 | 悬垂（挡块/压条底面、沉头锥面） | 无明显塌陷、拉丝可修 | | ☐ |")
    A("| 6.3 | 小孔圆度（导向孔 Ø%s） | 通规：M2 螺钉能进 | | ☐ |" % f(sc["pilot_d"], 2))
    A("| 6.4 | `hole_comp` 试片 | 13.9/14.0/14.1/14.2 四孔试片——确定本机孔补偿值 | | ☐ |")
    A("| 6.5 | 材料与参数记录 | 耗材品牌/型号、层高、填充率、壁圈数、喷嘴、打印方向（**决定层间方向，对照 stackup.material.interlayer_factor**） | | ☐ |")
    A("")

    A("## 7. 判定与处置\n")
    A("- 全部 ☑ → 首件合格，外壳 %s 定版；在 `过程记录.md` 登记实测值与打印参数" % ver["version"])
    A("- 2.x 或 3.x 不合格 → **不得交付装配**：3.x 改 stackup 登记重建；2.x 调 fit/挡块后重跑 plan → build → 核对器 → 对照组，再打首件")
    A("- 1.x/4.x/5.x 不合格 → 评估是否影响功能：影响则重建；不影响（如外观）则记录偏差并放行")
    if lhk_a:
        A("- 9.x 不合格 → 键帽设计端问题：改键帽模型重打印，**不改外壳**")
    A("- 实测值回写位置：`mechanical_stackup.json`（below_pcb / fdm.hole_comp_mm）、本卡「实测」列\n")

    if lhk_a:
        # v8+ 才有切片指引节（托钩/倒角是 v8 特征）；v7 及以前首层风险条目在 meta limits 里
        A("## 8. 切片与支撑指引（顶盖打印前必读）\n")
        A("- 顶盖外表面朝下打印：键区下沉 %s mm 台阶若以 0.20 mm 层高可能被抹平 → **推荐 %s mm 层高**（恰为 1 层差）或先打试片确认卡扣贴合"
          % (f(drop, 2), f(drop, 2)))
        A("- 首层风险：外观面朝下时部分格栅区（屏窗倒角放样面）不接触热床 → 切片后**逐层预览前 3 层**，确认无孤岛悬空大区域；必要时对屏窗倒角区加支撑（随壳拆除后修面）")
        A("- 托钩 ×4 位于顶盖背面（凸出底面 %s）打印方向为顶面朝下时托钩朝上 → 不需要支撑；若翻面打印须在钩下加可剥支撑" % f(Hb - lhk_a["z_bot"], 2))
        if lp_a:
            A("- USB 盲坑顶厚 %s 是插拔施力区：打印时该区置于热床面（顶盖朝下）壁圈 ≥ 3 圈，防层间开裂" % f(lp_a["roof_left"], 2))
        A("")

    A("## 8b. 已知限制（如实登记）\n") if lhk_a else A("## 8. 已知限制（如实登记）\n")
    bar_h = Hb - vs["bars"][0]["bar_bottom_z"]
    for lim in ver["limits"]:
        A("- %s" % lim)
    # v8：USB 两段式/盲坑顶厚说明已入 meta limits（避免与 limits 重复）；此处只保留随几何自动推导的硬数字
    A("- 压条高 %s，贴 min_feature %s 红线（用户待定：gap 0.2→0.15 或对压条单独放宽）" % (f(bar_h, 3), f(mf, 1)))
    A("- 首件未打：挡块贴板缝 %s、压条间隙 %s、板厚实物（STEP 1.694）都是模型值，以本卡实测为准" % (f(fit, 2), f(vs["bars"][0]["gap_mm"], 2)))
    A("")

    # ---- 第 9 节：自打印键帽设计约束（v8 新增，2026-12-14 外壳复审决议；v8+ 才生成） ----
    # 键帽是用户自打印件，蹭壳风险在外壳端已核实无蹭（建模运动学），但键帽本身的设计参数必须
    # 受外壳几何约束——这些数字不由键帽设计者自由选择，故单列一节硬约束。
    # 数字全部引用 2026-12-14 复审登记口径（不得自造推导）：
    #   stem 顶(EDA 帧, plan.z.switch_stem_top=15.2) → 按到底 12.0（动程 3.2）；帽底(按到底)≈14.0；
    #   顶盖最高面(case) 12.60 = 复审对照面；按到底净空 ≥ 0.3 为登记的打印公差下限。
    if lhk_a:
        kcap = (p.get("keycap") or {})
        kc_pitch_v = float(kcap.get("pitch", 19.05))
        kc_maxw_v = float(kcap.get("max_width", 18.0))
        kc_clear_v = float(kcap.get("bottom_clearance", 0.3))
        kc_baset_v = float(kcap.get("max_base_t", 3.0))
        kc_stem_eda = float(p["z"].get("switch_stem_top", 0.0))
        if kc_stem_eda <= 0:
            raise AssertionError("plan.z.switch_stem_top 缺失，键帽约束无登记依据，拒写")
        kc_pitch, kc_maxw, kc_bot_clear, kc_bot_t = f(kc_pitch_v, 2), f(kc_maxw_v, 1), f(kc_clear_v, 1), f(kc_baset_v, 1)
        kc_basis = "复审登记运动学：stem 顶(EDA) %s→按到底 %s（动程 3.2）、帽底≈14.0 > 顶盖最高面(case) %s → 全程无蹭" \
            % (f(kc_stem_eda, 1), f(kc_stem_eda - 3.2, 1), f(Ht, 2))
        A("## 9. 自打印键帽设计约束（键帽端硬约束，违反即蹭壳/干涉）\n")
        A("键帽由用户自打印，以下参数由**外壳几何 + 复审登记值**决定，键帽设计必须逐条满足；首件装帽后按「判据」列逐项检查（判据为实物量测，不依赖坐标帧）。\n")
        A("| # | 约束项 | 限值 (mm) | 依据 | 判据 | 实测 | □ |")
        A("|---|---|---|---|---|---|---|")
        A("| 9.1 | 键帽外宽/长 | ≤ %s | 外圈 16 键不蹭（键区顶面比非键区低 %s，帽底全程高于顶盖）；相邻帽不互相挤 | 任意外姿态 ≤ 限值（含 XDA 等高帽边沿） | | ☐ |"
          % (kc_maxw, f(drop, 2)))
        A("| 9.2 | 键帽中心距 | %s（与轴距一致） | 外壳 24 键轴距 | 相邻帽侧壁间隙 ≥ 1.0（19.05−18.0，挤时不互相刮） | | ☐ |" % kc_pitch)
        A("| 9.3 | 帽底厚（帽底面包络最低点相对 stem 顶） | ≤ %s | %s；帽底厚越大按到底越低，0.3 净空下限由此守住 | 装帽按到底：帽不刮键区顶面 z %s 与非键区 z %s | | ☐ |"
          % (kc_bot_t, kc_basis, f(p["plate"]["key_plate_top_case"], 2), f(Ht, 2)))
        A("| 9.4 | 按到底净空（帽底−顶盖面） | ≥ %s | 登记的打印公差下限（复审值） | 塞尺 %s 试塞帽底边缘与键区/非键区顶面：应能塞入 | | ☐ |"
          % (kc_bot_clear, kc_bot_clear))
        A("| 9.5 | 帽型等高性 | XDA/等高类 | 键区顶面只下沉 %s（卡扣工作厚 %s 刚性），阶梯高帽会先碰顶盖 | 目视整面帽顶齐平；OEM/阶梯帽须先复核 9.3 | | ☐ |"
          % (f(drop, 2), f(p["plate"]["key_plate_top_case"] - p["plate"]["key_relief_top_case"], 2)))
        A("| 9.6 | 定位凸点（数字 5） | 帽顶中央 1 凸点 | 无视觉用户的触觉定位约定 | 目视 + 触检凸点在位 | | ☐ |")
        A("")
    return "\n".join(L_)


def main(argv=None):
    here = Path(__file__).resolve().parent
    ap = argparse.ArgumentParser(description="从外壳产物生成首件检验卡")
    ap.add_argument("--plan", required=True)
    ap.add_argument("--stackup", default=str(here.parent / "data" / "mechanical_stackup.json"))
    ap.add_argument("--build-out", required=True)
    ap.add_argument("--build-log", required=True)
    ap.add_argument("--verify", required=True, help="verify_step.json（与壳体 STEP 同一版）")
    ap.add_argument("--meta", required=True, help="检验卡元数据 JSON：version / deliver_dir / controls / revisions / limits")
    ap.add_argument("--out", required=True)
    ns = ap.parse_args(argv)
    for k in ("plan", "build_out", "build_log", "verify", "meta"):
        if not Path(getattr(ns, k)).exists():
            print("缺输入:", getattr(ns, k))
            return 2
    p, ms, b, vs, ver = load(ns.plan), load(ns.stackup), load(ns.build_out), load(ns.verify), load(ns.meta)
    log = io.open(ns.build_log, encoding="utf-8").read().split("\n")
    n_mut = sum(1 for l in log if l.startswith("M_") and l.rstrip().endswith("PASS"))
    n_mut_all = sum(1 for l in log if l.startswith("M_"))
    assert any(l.startswith("BUILD PASS") for l in log), "build_log 没有 BUILD PASS"
    missing = [k for k in b["results"] if k.startswith("S") and not any(l.startswith("%s PASS" % k) for l in log)]
    assert not missing, ("build_log 缺自检行", missing)
    assert n_mut == sum(1 for k, v in b["mutation"].items() if v is not False and v is not None), "build_out.mutation 与日志的变异行数不一致"
    try:
        text = build(p, ms, b, n_mut, n_mut_all, vs, ver, plan_path_arg=ns.plan)
        # ---- 输出文本校验：必须在【写盘前】跑完，否则失败会留下坏文件（违反「拒写」纪律） ----
        t = text
        heads = [l for l in t.split("\n") if l.startswith("## ")]
        assert t.count("\n# 外壳首件检验卡") + t.startswith("# 外壳首件检验卡") == 1, "标题数 != 1"
        assert "\ufffd" not in t, "乱码"
        # v7 及以前：修订记录 + 1~7 章 + 8 已知限制 = 9 个 ## 头
        # v8+：修订记录 + 1~7 章 + 8 切片指引 + 8b 已知限制 + 9 键帽约束 = 11 个 ## 头
        expect_heads = 11 if (p.get("lcd") or {}).get("hooks") else 9
        assert len(heads) == expect_heads, ("章节数", len(heads), heads)
        rows = [l for l in t.split("\n") if l.startswith("| ") and len(l) > 40]
        assert len(rows) == len(set(rows)), "有重复表格行"
        # ---- 输出文本独立重算（2026-12-13）：几何断言只保证「几何自洽」，不保证「卡片写的是新口径」。
        # 旧卡 5.1/5.2/5.4/5.7/2.5 五处量法是 v5 之前的几何，脚本不改下一版仍会重复抄错。
        # 这里对【将要写盘的文本】独立重算，br / drop 从磁盘重新读，不接 build() 的局部变量，避免「同源即恒真」。
        br_txt = p.get("usb_boot_relief")
        drop_txt = float(p["plate"].get("keyfield_drop", 0.0))
        Hb_txt = p["z"]["base_height"]
        Ht_txt = Hb_txt + p["z"]["top_cover_relief_depth"] + p["plate"]["ledge"]
        if br_txt:
            uw_t = p["usb"]["width"]
            pcw_t = p["plug_channel"]["width"]
            # 语义级判据：只看【标称列】（表格第 4 段）。
            # 2026-12-13 M11/M12 变异漏网教训：查「整行含关键词」会漏——量法列/判据列里
            # 本来就写著「外口净宽」「净宽 ≥」，把标称列退回 v5 的「宽 13.20」整行仍含这些词。
            # 同理，只查 "宽 9.44，z" 这种「旧数值 + 旧格式」字面组合也抓不到（参数仍是新值）。
            def spec_col(row):
                parts = row.split("|")
                return parts[3] if len(parts) > 3 else ""
            # 负向/正向判据一律只看【本行】，不扫全文（2026-12-13 两次同类教训）：
            #   · M15 漏网：5.7 的「高差 7.10」「护套包络」扫全文，被 v6.1 修订记录里的历史口径追溯满足；
            #   · 同理 5.4 的「键区让位深 1.68」也出现在修订记录里，扫全文等于恒真。
            # 修订记录引用旧写法是正当追溯，不是卡片还在用旧口径，所以判据必须限定到行。
            r51 = [l for l in t.split("\n") if l.startswith("| 5.1 |")]
            r52 = [l for l in t.split("\n") if l.startswith("| 5.2 |")]
            r57 = [l for l in t.split("\n") if l.startswith("| 5.7 |")]
            assert len(r51) == 1 and len(r52) == 1 and len(r57) == 1, \
                ("5.1/5.2/5.7 行数异常", len(r51), len(r52), len(r57))
            s51, s52 = spec_col(r51[0]), spec_col(r52[0])
            assert "净宽" in s51 and "下沿" in s51, \
                ("5.1 标称列未按 v6 后壁贯通窗给量法（须写净宽 + 下沿）", s51[:60])
            assert "宽 %s，z" % f(uw_t, 2) not in r51[0], "5.1 仍写 v5 底壳宽口（9.44）量法"
            lp_txt = br_txt.get("lid_pocket")
            if lp_txt:
                # ECR-008 两段式：5.2 必须写「贯通段 + 盲坑段」，且明确盲坑段顶面无开口。
                # 2026-12-13 M11 漏网教训：只判关键词「盲坑段」存在不够——参数里本来就带「**盲坑段**（板上方）宽…」
                # 字样，把标题改回单段写法后整列仍含该词。必须判【检查项名】位置（parts[2]，不是标称列 parts[3]）。
                name52 = r52[0].split("|")[2] if len(r52[0].split("|")) > 2 else ""
                assert "两段式" in name52, \
                    ("5.2 检查项名未标「两段式」（会被误读成单段贯通槽）", name52[:60])
                assert "贯通段" in s52 and "盲坑段" in s52, \
                    ("5.2 标称列未按 ECR-008 两段式给量法（须写贯通段 + 盲坑段）", s52[:80])
                assert "只挖背面" in s52, ("5.2 未写盲坑段只挖背面（会被误读成顶面也有开口）", s52[:80])
                assert "分两段量" in r52[0], "5.2 未要求分两段量"
                assert "必须连续无孔" in r52[0], "5.2 未判「盲坑段顶面必须连续无孔」（两段式的核心）"
                assert "往内" not in s52, ("5.2 仍写 v6「往内收窄槽」口径（v7 该段已是背面盲坑）", s52[:80])
            else:
                assert "外口" in s52 and "往内" in s52, \
                    ("5.2 标称列未区分外口与往内收窄段", s52[:60])
                assert "分截面量" in r52[0], "5.2 未要求分截面量（外口 13.20 / 往内 10.19）"
            assert "宽 %s，z %s–%s" % (f(pcw_t, 2), f(Hb_txt, 2), f(Ht_txt, 2)) not in r52[0], \
                "5.2 仍写 v5 顶盖槽（10.19 全高）量法，未分截面"
            sec5 = t.split("## 5.")[1].split("## 6.")[0]
            assert "水平台肩" not in sec5 or "不再有" in sec5, "第 5 节仍按「z=9.3 水平台肩」给量法"
            assert "高差 %s" % f(Ht_txt - br_txt["z_bottom_case"], 2) in r57[0], \
                "5.7 未写后壁开口实际高差"
            assert "护套包络" in r57[0], "5.7 未区分「护套包络高度」与「壳体开口高度」"
        if drop_txt > 0:
            r54 = [l for l in t.split("\n") if l.startswith("| 5.4 |")]
            r54b = [l for l in t.split("\n") if l.startswith("| 5.4b |")]
            r54c = [l for l in t.split("\n") if l.startswith("| 5.4c |")]
            assert len(r54) == 1 and len(r54b) == 1 and len(r54c) == 1, \
                ("5.4/5.4b/5.4c 行数异常", len(r54), len(r54b), len(r54c))
            assert "键区让位深 %s" % f(p["plate"]["key_relief_top_case"] - Hb_txt, 2) in r54[0], \
                "5.4 未写键区让位深（应为 relief − drop，不是整面 relief）"
            assert "卡扣工作厚度" in r54b[0], "5.4b 卡扣工作厚度缺失"
            assert "非键区顶面" in r54c[0] and "不随键区下沉" in r54c[0], \
                "5.4c 非键区顶面未标「不随键区下沉」（会被误读成整面下沉）"
            assert "**键区让位深 %s**" % f(p["z"]["top_cover_relief_depth"], 2) not in r54[0], \
                "5.4 仍把整面让位深当作键区让位深"
        # ---- v8 屏窗两段口径断言（与 5.2 两段式同类教训：必须钉住检查项名 + 标称列，防退回单段写法） ----
        lch_txt = (p.get("lcd") or {}).get("chamfer")
        lhk_txt = (p.get("lcd") or {}).get("hooks")
        r55 = [l for l in t.split("\n") if l.startswith("| 5.5 |") and "屏窗" in l]
        if lch_txt:
            w_str_t = (p["lcd"]["window"][2] - p["lcd"]["window"][0], p["lcd"]["window"][3] - p["lcd"]["window"][1])
            wt0_t = w_str_t[0] + 2 * float(lch_txt["expand"])
            assert len(r55) == 1, ("5.5 行数异常", len(r55))
            name55 = r55[0].split("|")[2] if len(r55[0].split("|")) > 2 else ""
            assert "两段口径" in name55, ("5.5 检查项名未标「两段口径」（顶面开口已外扩，单段写法会误判合格品）", name55[:60])
            s55 = spec_col(r55[0])
            assert "直壁段" in s55 and "顶面开口" in s55, ("5.5 标称列未分直壁段/顶面开口", s55[:80])
            assert "外扩倒角" in s55, ("5.5 未写 45° 外扩倒角（量法依据）", s55[:80])
            assert "分两段量" in r55[0], "5.5 未要求分两段量"
            # 退回 v7 单段写法的特征：标称列只有一组「A × B」且无外扩数
            assert "%s × %s |" % (f(w_str_t[0], 2), f(w_str_t[1], 2)) not in s55 or "顶面开口" in s55, \
                "5.5 仍写 v7 单段窗口口径（30.85×38.35）"
            r55b = [l for l in t.split("\n") if l.startswith("| 5.5b |")]
            assert len(r55b) == 1, ("5.5b 托钩行缺失", len(r55b))
            assert "托钩" in r55b[0] and "4 钩齐全" in r55b[0], "5.5b 未给托钩检查判据"
        else:
            assert len(r55) == 1 and "两段口径" not in r55[0], "v7 及以前不应出现两段口径写法"
        # 2.5 判据只看 2.5 这一行。2026-12-13 教训：写成扫全文会误伤——修订记录里引用旧写法
        # （「2.5 游隙 ≤ 0.30 → …」）是正当的追溯说明，不是卡片还在用旧口径。
        r25 = [l for l in t.split("\n") if l.startswith("| 2.5 |")]
        assert len(r25) == 1, ("2.5 行数异常", len(r25))
        assert "游隙 ≤" not in r25[0], "2.5 仍用未标明单侧/总行程的「游隙 ≤ x」写法"
        assert "**单侧**缝" in r25[0] and "**总行程**" in r25[0], "2.5 未同时写明单侧与总行程口径"
    except (AssertionError, KeyError, TypeError, IndexError) as e:
        # 字段缺失/类型不对同样说明产物不是同一版（如旧 build_out 没有 mutation 段）——一律不写盘
        print("断言不符，不写盘: %s: %s" % (type(e).__name__, e))
        return 1
    # 校验全过才写盘
    Path(ns.out).parent.mkdir(parents=True, exist_ok=True)
    io.open(ns.out, "w", encoding="utf-8", newline="\n").write(text)
    # 写后回读：落盘内容必须与校验过的文本逐字节一致（防写盘被截断/编码改写）
    try:
        assert io.open(ns.out, encoding="utf-8").read() == t, "写盘后回读与校验文本不一致"
    except AssertionError as e:
        print("写盘校验失败: %s" % e)
        return 1
    print("written %s  %d chars  %d lines  checks=%d mutations=%d" % (ns.out, len(t), t.count("\n"), len([k for k in b["results"] if k.startswith("S")]), n_mut))
    print("sections:", heads)
    return 0


if __name__ == "__main__":
    sys.exit(main())
