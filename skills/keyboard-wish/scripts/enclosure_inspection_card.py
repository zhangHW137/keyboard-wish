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
    n_chk = len([k for k in b["results"] if k.startswith("S")])

    L_ = []
    A = L_.append
    A("# 外壳首件检验卡 %s（键盘许愿式硬件设计 · 会计键盘）\n" % ver["version"])
    A("| 项 | 内容 |")
    A("|---|---|")
    A("| 文档目的 | 首件 3D 打印完成后，按本卡逐项量测并打勾；不合格项写实测值与处理意见，回写 stackup/plan |")
    A("| 对应交付物 | 底壳 `KWB_Base.stl`、顶盖 `KWB_Lid.stl`（`%s`） |" % ver["deliver_dir"])
    A("| 模型状态 | 建模自检 %d 项 PASS、变异 %d 项全部触发；独立核对（用户裸板 STEP）PASS；对照 %s |" % (n_chk, n_mut, ver["controls"]))
    A("| 数据来源 | 尺寸全部由 `scripts/enclosure_inspection_card.py` 从 plan / stackup / build_out / verify_step 读出生成（含 9 条跨产物一致性断言），不手抄 |")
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
    A("| 2.5 | **板不能平移**（x/y） | 游隙 ≤ %s | 手指推板四边 | 左/右/后各向手感无明显游隙；塞尺 ≤ fit+0.1 | | ☐ |" % f(fit + 0.1, 2))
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
    A("| 5.1 | USB-C 开口（底壳段） | 宽 %s，z %s–%s | 卡尺；用实物 USB-C 线插头试插 | 插头能插到底、外壳不干涉 | | ☐ |" % (f(u["width"], 2), f(z["eda_to_case"] + u["z_bottom"], 2), f(Hb, 2)))
    A("| 5.2 | USB-C 贯通槽（顶盖段） | 宽 %s，z %s–%s | 同上；注意 z=%s 处两侧各有 %s 的水平台肩 | 插头护套不卡台肩 | | ☐ |" % (f(p["plug_channel"]["width"], 2), f(Hb, 2), f(Ht, 2), f(Hb, 2), f((p["plug_channel"]["width"] - u["width"]) / 2, 2)))
    A("| 5.3 | 键孔 | %d 个 %s×%s | 装 1 个 MX 轴试插（不放定位板） | 轴体能从顶盖上方插入 PCB，不被顶盖卡住 | | ☐ |" % (p["n_keys"], f(p["plate"]["cutout_model"], 2), f(p["plate"]["cutout_model"], 2)))
    A("| 5.4 | 键帽间隙 | 让位坑 %s×%s 深 %s | 装 1 个键帽，按到底 | 键帽不刮顶盖；相邻键帽不干涉 | | ☐ |" % (f(p["plate"]["relief_size"], 2), f(p["plate"]["relief_size"], 2), f(z["top_cover_relief_depth"], 2)))
    A("| 5.5 | 屏窗 | %s | 卡尺；屏装上后目视 | 屏可视区全露出，边缘 ≥ 0.2 | | ☐ |" % " × ".join(f(v, 2) for v in (p["lcd"]["window"][2] - p["lcd"]["window"][0], p["lcd"]["window"][3] - p["lcd"]["window"][1])))
    rz = p.get("relief_zones") or []
    rz_txt = "；".join("%s 深 %s" % (r_.get("part", "?"), f(r_["depth"], 2)) for r_ in rz) or "（plan 无高件让位坑）"
    A("| 5.6 | 高件让位坑 | %s | 模块焊上后扣顶盖 | 不压模块及其屏蔽罩 | | ☐ |" % rz_txt)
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
    A("- 实测值回写位置：`mechanical_stackup.json`（below_pcb / fdm.hole_comp_mm）、本卡「实测」列\n")

    A("## 8. 已知限制（如实登记）\n")
    bar_h = Hb - vs["bars"][0]["bar_bottom_z"]
    for lim in ver["limits"]:
        A("- %s" % lim)
    A("- USB 开口上下两段宽度不同（%s / %s），z=%s 处有 %s/边 水平台肩；v3 同样存在，非本版新引入" % (f(u["width"], 2), f(p["plug_channel"]["width"], 2), f(Hb, 1), f((p["plug_channel"]["width"] - u["width"]) / 2, 2)))
    A("- 压条高 %s，贴 min_feature %s 红线（用户待定：gap 0.2→0.15 或对压条单独放宽）" % (f(bar_h, 3), f(mf, 1)))
    A("- 首件未打：挡块贴板缝 %s、压条间隙 %s、板厚实物（STEP 1.694）都是模型值，以本卡实测为准" % (f(fit, 2), f(vs["bars"][0]["gap_mm"], 2)))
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
    except (AssertionError, KeyError, TypeError) as e:
        # 字段缺失/类型不对同样说明产物不是同一版（如旧 build_out 没有 mutation 段）——一律不写盘
        print("断言不符，不写盘: %s: %s" % (type(e).__name__, e))
        return 1
    Path(ns.out).parent.mkdir(parents=True, exist_ok=True)
    io.open(ns.out, "w", encoding="utf-8", newline="\n").write(text)
    # 写后校验：标题 1 个、无替换字符、章节齐、无重复长行
    t = io.open(ns.out, encoding="utf-8").read()
    heads = [l for l in t.split("\n") if l.startswith("## ")]
    assert t.count("\n# 外壳首件检验卡") + t.startswith("# 外壳首件检验卡") == 1, "标题数 != 1"
    assert "\ufffd" not in t, "乱码"
    assert len(heads) == 9, ("章节数", len(heads), heads)
    rows = [l for l in t.split("\n") if l.startswith("| ") and len(l) > 40]
    assert len(rows) == len(set(rows)), "有重复表格行"
    print("written %s  %d chars  %d lines  checks=%d mutations=%d" % (ns.out, len(t), t.count("\n"), len([k for k in b["results"] if k.startswith("S")]), n_mut))
    print("sections:", heads)
    return 0


if __name__ == "__main__":
    sys.exit(main())
