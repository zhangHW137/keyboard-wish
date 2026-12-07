#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""外壳规划：从 PCB 读数推导外壳参数（纯几何，不开 EDA 会话、不依赖 FreeCAD）。

为什么要这一步：
  PCB 定型后外壳尺寸全部由 PCB 决定：板框、24 个轴心、屏本体、USB-C 口部。
  以前外壳靠手抄尺寸，PCB 一改（本工程板高 78→75.2、封装画偏 7.8mm 两次返工）外壳就全错。
  本脚本只认 `read_pcb.py` 回读与 `pcb_layout.py` 规划，机械常数放 data/mechanical_stackup.json，
  每个尺寸都带来源；算完做断言，断言不过退出码 1，FreeCAD 建模脚本只消费本脚本的输出。

Z 向尺寸链（板面 = PCB 上表面 = z 0，向上为正）：
  PCB 上表面 z=0
  定位板面（Cherry：PCB 面 → 定位板面 5.0） z=5.0
  轴体上壳顶面 z=5.0+6.6=11.6，轴心（十字）顶 z=11.6+3.6=15.2
  顶盖 = 一体式定位板：上表面 = 定位板面；台阶 1.5 + 背面让位 → 顶盖总厚 = 5.0 - 板上贴片高 - 间隙

用法：
  python enclosure_plan.py --place pcb_place.json --comps pcb_comps.json --out enclosure_plan.json
  python enclosure_plan.py --selftest            # 正反例自检（不需要 EDA 数据）
退出码：0 通过；1 断言失败；2 输入错误
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data" / "mechanical_stackup.json"
MIL = 0.0254

LCD_BODY_REL = [-15.126, -10.425, 15.126, 27.325]     # 库 bodyBBox，rot=0（data/footprint_bodies.json）
USB_BODY_REL = [-4.596, -5.221, 4.598, 2.789]
SMD_HEIGHT = 1.0          # 0805 / SOT-23-5 / SC-74-6 本体高 ≤1.0（保守常数）；坑内最高件在 plan() 里按 stackup 取 max


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def body_bbox_mm(comp, rel_mm, rot=None):
    """库 bodyBBox（相对封装原点、rot=0）随器件旋转/平移到 EDA 坐标（mm，y 向上）。rotation 逆时针。"""
    rot = comp.get("rot", 0) if rot is None else rot
    x0, y0, x1, y1 = rel_mm
    a = math.radians(rot or 0)
    ca, sa = math.cos(a), math.sin(a)
    pts = [(x * ca - y * sa, x * sa + y * ca) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    ox, oy = comp["x"] * MIL, comp["y"] * MIL
    xs = [px + ox for px, _ in pts]
    ys = [py + oy for _, py in pts]
    return [min(xs), min(ys), max(xs), max(ys)]


def switch_axes_mm(comps, npth_drill=4.0):
    """每颗 SW 的轴心 = 直径 4.0 的 NPTH 中心（= 中心定位孔 = 键帽中心）。缺孔或多孔的 SW 不计入。"""
    out = {}
    for d, c in comps.items():
        if not d.startswith("SW"):
            continue
        hits = [p for p in c["pads"]
                if p.get("met") is False and not (p.get("n") or "")
                and p.get("hole") and abs(p["hole"][1] * MIL - npth_drill) < 0.2]
        if len(hits) == 1:
            out[d] = [round(hits[0]["x"] * MIL, 4), round(hits[0]["y"] * MIL, 4)]
    return out


def overlap2d(a, b):
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return max(w, 0.0) * max(h, 0.0)


def gap(a, b):
    """两矩形净间隙（mm）；负数 = 重叠深度。"""
    dx = max(b[0] - a[2], a[0] - b[2])
    dy = max(b[1] - a[3], a[1] - b[3])
    if dx < 0 and dy < 0:
        return max(dx, dy)
    return max(dx, dy)


def plan(place, comps, ms, inputs=None):
    """返回 (plan, issues)。issues 非空 = 断言失败。坐标全部 mm、EDA 坐标（原点=板左下角，y 向上）。

    inputs（可选）：{"place": 路径, "comps": 路径} 写进输出做溯源；不要把它塞进 place/comps 数据本身
    （曾因 comps["_path"]=... 把字符串混进器件字典，遍历 pads 时 TypeError）。
    """
    mx, pcb, lcd, usb, fdm, lm = (ms[k] for k in ("mx_switch", "pcb", "lcd_zjy169t", "usbc_16p", "fdm", "lid_mount"))
    issues = []
    W, H = [v * MIL for v in place["board_mil"]]
    fit = fdm["fit_clearance_mm"]

    # 1 轴心与键区
    axes = switch_axes_mm(comps)
    xs = sorted({round(v[0], 2) for v in axes.values()})
    ys = sorted({round(v[1], 2) for v in axes.values()})
    pitch = 19.05
    n_keys = len(axes)
    grid_ok = (len(xs) >= 2 and len(ys) >= 2
               and all(abs((xs[i + 1] - xs[i]) - pitch) < 0.05 for i in range(len(xs) - 1))
               and all(abs((ys[i + 1] - ys[i]) - pitch) < 0.05 for i in range(len(ys) - 1))
               and n_keys == len(xs) * len(ys))
    if not grid_ok:
        issues.append(f"B 轴心不在 19.05 矩形栅格：cols={xs} rows={ys} n={n_keys}")
    cap, body = mx["keycap_1u_mm"], mx["body_mm"]
    key_cap = [min(xs) - cap / 2, min(ys) - cap / 2, max(xs) + cap / 2, max(ys) + cap / 2]
    key_body = [min(xs) - body / 2, min(ys) - body / 2, max(xs) + body / 2, max(ys) + body / 2]

    # 2 Z 向尺寸链
    z = {"pcb_top": 0.0, "pcb_bottom": -pcb["thickness_mm"],
         "plate_top": mx["plate_top_to_pcb_top_mm"],
         "switch_housing_top": mx["plate_top_to_pcb_top_mm"] + mx["housing_above_plate_mm"],
         "switch_stem_top": (mx["plate_top_to_pcb_top_mm"] + mx["housing_above_plate_mm"]
                             + mx["stem_above_housing_mm"]),
         "switch_pin_bottom": -pcb["thickness_mm"] - mx["pins_below_pcb_mm"],
         "smd_top": SMD_HEIGHT,
         "lcd_top": lcd["thickness_mm"], "lcd_top_max": lcd["thickness_mm"] + lcd["thickness_tol_mm"]}
    # 顶盖总厚 = 定位板面 − 坑内最高件 − 间隙（见下）
    # 【12-07 纠错】坑内最高件 = SOD-123（D00–D35 在让位坑内），顶盖总厚必须按它算，不能只按 0805 的 1.0
    sod_h = ms["sod123_1n4148w"]["height_max_mm"]
    in_relief_max = max(SMD_HEIGHT, sod_h)
    top_total = z["plate_top"] - in_relief_max - fit
    relief = top_total - mx["plate_thickness_mm"]
    z["top_cover_total"] = round(top_total, 3)
    z["top_cover_relief_depth"] = round(relief, 3)
    relief_floor = z["plate_top"] - top_total                # 坑底 / 让位层底（EDA）= 定位板面 − 顶盖总厚
    z["relief_floor"] = round(relief_floor, 3)
    z["in_relief_tallest"] = in_relief_max
    # （不设「坑底 ≥ 坑内最高件」断言：顶盖总厚就是按坑内最高件推的，恒真。
    #   失效模式 = 坑内新加更高的器件没登记进 sod123_1n4148w / SMD_HEIGHT，靠规则守，见 enclosure-rules.md）
    if relief <= 0:
        issues.append("C 顶盖让位深度 ≤0：坑内最高件 + 板厚 > 定位板面到板面 5.0")
    if z["lcd_top_max"] > top_total:
        issues.append("C2 屏厚超过顶盖总厚：屏会高出定位板面，顶盖压不住/盖不平")

    # 3 屏（LCD1）
    l = comps.get("LCD1")
    if l is None:
        issues.append("D 没有 LCD1")
        lcd_bb = lcd_win = lcd_aa = lcd_fpc = None
    else:
        lcd_bb = body_bbox_mm(l, LCD_BODY_REL)
        w, h = lcd["lcm_mm"]
        bw, bh = lcd_bb[2] - lcd_bb[0], lcd_bb[3] - lcd_bb[1]
        # 屏的朝向由本体包围盒判定，不写死：长边（37.43）落在哪个轴上。0°/180° → 长边沿 x；90°/270° → 沿 y
        if abs(bw - w) <= 0.6 and abs(bh - h) <= 0.6:
            orient = "landscape"
        elif abs(bw - h) <= 0.6 and abs(bh - w) <= 0.6:
            orient = "portrait"
        else:
            orient = "unknown"
            issues.append(f"D2 屏库本体 {bw:.2f}×{bh:.2f} 与规格书 {w}×{h}（或转置）都不符")
        lcd_fit = 0.3
        lcd_win = [lcd_bb[0] - lcd_fit, lcd_bb[1] - lcd_fit, lcd_bb[2] + lcd_fit, lcd_bb[3] + lcd_fit]
        # 显示区：沿长边 32.63，一端留 1.00、另一端留 3.80（规格书：1.00 标在远离 FPC 的一端）；
        # 沿短边 27.97，居中（30.07-27.97=2.10 → 两侧各 1.05）。
        # FPC 从屏体「靠焊盘的那条边」引出（焊盘行在屏体范围之外或边上），所以 1.00 边 = 远离焊盘的那一端。
        aa_l, aa_s = lcd["aa_mm"]
        border_far, border_near = lcd["aa_border_mm"]["far_end_to_lcm"], lcd["aa_border_mm"]["fpc_end_to_lcm"]
        side = lcd["aa_border_mm"]["short_side_a_to_lcm"]
        pads_y = l["pads"][0]["y"] * MIL
        if orient == "portrait":
            top_is_far = pads_y < lcd_bb[1] + bh / 2          # 焊盘在下半 → FPC 在下端，1.00 边在上端
            if top_is_far:
                lcd_aa = [lcd_bb[0] + side, lcd_bb[3] - border_far - aa_l, lcd_bb[2] - side, lcd_bb[3] - border_far]
            else:
                lcd_aa = [lcd_bb[0] + side, lcd_bb[1] + border_far, lcd_bb[2] - side, lcd_bb[1] + border_far + aa_l]
        else:
            pads_x = sorted(p["x"] * MIL for p in l["pads"])[len(l["pads"]) // 2]
            left_is_far = pads_x > lcd_bb[0] + bw / 2
            if left_is_far:
                lcd_aa = [lcd_bb[2] - border_far - aa_l, lcd_bb[1] + side, lcd_bb[2] - border_far, lcd_bb[3] - side]
            else:
                lcd_aa = [lcd_bb[0] + border_far, lcd_bb[1] + side, lcd_bb[0] + border_far + aa_l, lcd_bb[3] - side]
        lcd_aa = [round(v, 3) for v in lcd_aa]
        px = sorted(p["x"] * MIL for p in l["pads"])
        pl = lcd["fpc"]["pad_len_mm"]
        lcd_fpc = {"pads_x": [round(px[0] - pl / 2, 3), round(px[-1] + pl / 2, 3)],
                   "pads_y": round(l["pads"][0]["y"] * MIL, 3), "pad_len": pl,
                   "bend_h_max": lcd["fpc"]["bend_height_max_mm"], "bend_zone_len": lcd["fpc"]["bend_zone_len_mm"]}

    # 4 USB-C（J1）
    u = comps.get("J1")
    if u is None:
        issues.append("E 没有 J1")
        usb_bb = usb_win = None
    else:
        usb_bb = body_bbox_mm(u, USB_BODY_REL)
        usb_win = {"center_x": round((usb_bb[0] + usb_bb[2]) / 2, 3),
                   "width": round(usb["width_mm"] + 0.5, 3),
                   "z_bottom": 0.0, "z_top": round(usb["height_mm"] + 0.25, 3),
                   "connector_h": usb["height_mm"], "mouth_edge": round(max(usb_bb[1], usb_bb[3]), 3)}
        if not (usb_bb[3] > H):
            issues.append(f"F USB-C 口部 y={usb_bb[3]:.2f} 未伸出板顶 {H:.2f}")

    # 5 外形与内腔。PCB 边到内壁的距离 em 分边（左/右/前/后），默认 = 配合间隙；
    #    用户 2026-12-07：『可以适当扩大外壳，只要能包容下电路板』→ 左侧留边放螺丝柱，其余三边贴着板
    wall = fdm["wall_mm"]
    em = {"left": fit, "right": fit, "front": fit, "back": fit}
    em.update({k: v for k, v in fdm.get("edge_margin_mm", {}).items() if not k.startswith("_")})
    # 外形 = 壁 + 留边 + 板 + 留边 + 壁（后边再加 USB 口部伸出量）；pcb_origin = 板左下角在外壳坐标里的位置
    outer = [0.0, 0.0, 2 * wall + em["left"] + W + em["right"],
             2 * wall + em["front"] + H + em["back"] + usb["mouth_protrude_mm"]]
    pcb_origin = [wall + em["left"], wall + em["front"]]
    cavity = [wall, wall, outer[2] - wall, outer[3] - wall]
    # （不设「PCB 到内壁 = 留边」断言：outer/pcb_origin/cavity 由同一组常数推出，恒真；真实失效靠建模探针 S8 守）
    # 顶盖上「USB 插头通道」：连接器本体 + 插头外被，从外壳顶边贯通到连接器尾端
    # （顶盖下表面 z=plate_top=5.0 高于 USB 口 3.51 → 插头外被(高≈6.5)上半部会被顶盖挡住，必须在顶盖上开槽）
    plug_w, plug_h = usb_win["width"] if usb_win else 9.4, 6.5
    plug_channel = None
    if usb_bb:
        y_tail = min(usb_bb[1], usb_bb[3])                      # 连接器尾端（板内侧）
        plug_channel = {"x": [round(usb_bb[0] - 0.5, 3), round(usb_bb[2] + 0.5, 3)],
                        "y": [round(y_tail, 3), round(outer[3], 3)],
                        "width": round(usb_bb[2] - usb_bb[0] + 1.0, 3), "height": plug_h}

    # 断言
    if mx["relief_size_mm"] >= pitch - 1.0:
        issues.append("G 让位方坑边长过大，相邻坑相通")
    if lcd_bb:
        g = gap(key_body, lcd_bb)
        if g < 0.5:
            issues.append(f"H 屏本体与键区（轴体本体范围）净间隙 {g:.2f} < 0.5")
        if overlap2d(lcd_win, key_cap) > 0:
            issues.append("I 屏窗与键帽外廓重叠")
        if not (lcd_aa[0] > lcd_win[0] and lcd_aa[1] > lcd_win[1] and lcd_aa[2] < lcd_win[2] and lcd_aa[3] < lcd_win[3]):
            issues.append("K 显示区超出屏窗")
        if key_cap[2] > lcd_bb[0]:
            issues.append(f"I2 键帽外廓右缘 {key_cap[2]:.2f} 越过屏本体左缘 {lcd_bb[0]:.2f}")
    if usb_bb:
        if abs(usb_win["center_x"] - u["x"] * MIL) > 0.05:
            issues.append("J USB 开口中心与连接器原点 x 不一致")
        if overlap2d([usb_bb[0], usb_bb[1], usb_bb[2], usb_bb[3]], key_cap) > 0:
            issues.append("J2 USB-C 本体与键帽外廓重叠")
        if usb_win["z_top"] > z["plate_top"]:
            issues.append("J3 USB-C 开口顶高于定位板面：顶盖须为 USB 开贯通槽")
        if lcd_bb and overlap2d(usb_bb, lcd_win) > 0:
            issues.append("J4 USB-C 本体与屏窗重叠")
    # 断言 Q：顶盖上非键区、非屏窗、非 USB 通道的地方，到最近一个键孔/屏窗的「肋宽」≥ 最小特征
    if lcd_bb and usb_bb:
        rib = gap(lcd_win, [usb_bb[0], usb_bb[1], usb_bb[2], usb_bb[3]])
        if 0 <= rib < fdm["min_feature_mm"]:
            issues.append(f"Q 屏窗与 USB-C 本体之间肋宽 {rib:.2f} < {fdm['min_feature_mm']}")
    # 断言 R：顶盖在「非坑区」是整块从让位坑底 (relief_floor) 到定位板面 —— 板上任何高于 relief_floor 的器件，
    # 所在位置顶盖必须挖坑（或开窗），坑底 = 器件顶 + fit，且坑深 ≤ 顶盖总厚 − 板厚（板要留住）。
    # 【12-07 教训】ESP32 3.25 > 坑底 1.7，之前 R 只比定位板面 5.0 没抓到，顶进顶盖 1.55
    esp = ms["esp32s3_wroom1"]
    z["esp32_top_max"] = round(esp["height_mm"] + esp["height_tol_mm"], 3)
    relief_zones = []
    tall = []                                                   # (名字, 顶高, 本体矩形 EDA)
    if "U1" in comps:
        u1 = comps["U1"]
        ew, eh = esp["module_mm"]
        tall.append(("U1", z["esp32_top_max"], body_bbox_mm(u1, [-ew / 2, -eh / 2, ew / 2, eh / 2])))
    max_depth = top_total - mx["plate_thickness_mm"]
    for name, top_h, bb in tall:
        if top_h > relief_floor - 1e-9:
            depth = top_h + fit - relief_floor
            if depth > max_depth + 1e-9:
                issues.append(f"R {name} 顶 {top_h:.2f} 需要让位深 {depth:.2f} > 可用 {max_depth:.2f}（顶盖板厚 {mx['plate_thickness_mm']} 留不住）")
            else:
                relief_zones.append({"part": name, "rect": [round(v, 3) for v in bb], "floor_eda": round(top_h + fit, 3),
                                     "depth": round(depth, 3)})
    z["relief_zones"] = relief_zones
    # 屏：在屏窗里（窗贯穿顶盖），不算；但屏厚必须 ≤ 顶盖总厚（否则高出定位板面）—— C2 已守
    # 板下净空 = stackup.below_pcb 最深朝下件 + 间隙。底壳内高由此推导，所以「净空不足」在本脚本里不会发生——
    # 失效模式是「新加朝下件忘了登记 below_pcb」，纯几何查不出来，靠规则（enclosure-rules.md）守，不设恒真断言
    below = ms["below_pcb"]
    deepest = max(below["items"].values())
    under_pcb = deepest + fdm["fit_clearance_mm"] + 0.1          # 板底 → 底板内顶面
    z["eda_to_case"] = round(-(z["pcb_bottom"] - under_pcb), 3)   # EDA z → 外壳 z：z_case = z_eda + eda_to_case
    # 底壳壁顶 = 顶盖让位坑底（顶盖 3.8 厚整块坐在壁上；让位层不是壁的一部分）。
    # 【12-07 教训】曾把壁顶算到板底，壁与顶盖让位层整圈重叠 2350 mm³，靠 overlap 自检抓出
    z["wall_top_eda"] = z["relief_floor"]                            # 壁顶 = 让位坑底（EDA）
    z["base_height"] = round(z["wall_top_eda"] + z["eda_to_case"], 3)
    z["under_pcb_clearance"] = round(under_pcb, 3)
    z["below_pcb_deepest"] = deepest
    z["case_floor_t"] = fdm["floor_mm"]
    if z["base_height"] - z["case_floor_t"] < 3.0:
        issues.append(f"Z 底壳内高 {z['base_height'] - z['case_floor_t']:.2f} < 3.0（壁太矮）")
    # 孤立螺柱三角筋（建模 _boss_ribs 消费）：尺寸从 stackup 读，筋顶 = 板底 − rib_gap
    z["rib_len"] = fdm["rib_len_mm"]
    z["rib_w"] = fdm["rib_w_mm"]
    z["rib_gap_under_pcb"] = fdm["rib_gap_under_pcb_mm"]
    z["rib_top"] = round(z["eda_to_case"] + z["pcb_bottom"] - z["rib_gap_under_pcb"], 3)   # 外壳 z
    # 断言 Z2：筋要可打印——筋顶离板底 ≥ 配合间隙（不顶板）；筋贴柱侧高度 ≥ 2×min_feature（否则是薄片）；
    # 筋厚 = 2×min_feature 整（喷嘴 0.4 打 2 道线，否则内部有空隙）
    if z["rib_gap_under_pcb"] < fdm["fit_clearance_mm"] - 1e-9:
        issues.append(f"Z2 筋顶离板底 {z['rib_gap_under_pcb']:.2f} < 配合间隙 {fdm['fit_clearance_mm']:.2f}（筋顶板）")
    if z["rib_top"] - z["case_floor_t"] < 2 * fdm["min_feature_mm"]:
        issues.append(f"Z2 筋贴柱侧高 {z['rib_top'] - z['case_floor_t']:.2f} < {2 * fdm['min_feature_mm']:.2f}（薄片）")
    if abs(z["rib_w"] - 2 * fdm["min_feature_mm"]) > 1e-9:
        issues.append(f"Z2 筋厚 {z['rib_w']:.2f} ≠ 2×最小特征 {2 * fdm['min_feature_mm']:.2f}（打不实）")

    # 断言 V：左侧留边若 > 配合间隙，说明要放柱子 → 至少容得下 Ø boss_od 柱子 + 两边各 min_feature
    lm_ = ms["lid_mount"]
    need_left = lm_["screw"]["boss_od"] + 2 * fdm["min_feature_mm"] if em["left"] > fit + 1e-9 else 0.0
    if em["left"] < need_left - 1e-9:
        issues.append(f"V 左留边 {em['left']:.2f} 放不下 Ø{lm_['screw']['boss_od']} 螺柱（需 {need_left:.2f} 含两侧肋）")

    # ---- 板下朝下件足迹：所有带通孔的 pad（PTH 引脚 + NPTH 固定脚）。板托/底壳特征必须避开 ----
    below_pts = []
    for d, cmp_ in comps.items():
        for pd in cmp_["pads"]:
            h = pd.get("hole")
            if h and h[1] and h[1] * MIL > 0.3:
                below_pts.append({"d": d, "x": round(pd["x"] * MIL, 3), "y": round(pd["y"] * MIL, 3),
                                  "r": round(max(h[1] * MIL, (pd["pad"][1] * MIL if isinstance(pd.get("pad"), list) and len(pd["pad"]) > 1
                                                                  and isinstance(pd["pad"][1], (int, float)) else 0)) / 2, 3),
                                  "npth": pd.get("met") is False})
    # 断言 X：MX 固定脚（Ø1.7 NPTH）比引脚长 → 必须登记进 below_pcb，否则底壳高度算少
    n_mx_npth = sum(1 for b in below_pts if b["d"].startswith("SW") and b["npth"] and abs(b["r"] * 2 - 1.7) < 0.1)
    if n_mx_npth and "mx_switch_legs" not in ms["below_pcb"]["items"]:
        issues.append(f"X MX 固定脚 ×{n_mx_npth} 朝下伸出但 below_pcb 未登记 mx_switch_legs")
    supports = plan_supports(W, H, below_pts, fdm, issues)

    # ---- 顶盖固定点（用户决定 2026-12-07：左侧留边放 2 柱 + 右区 3 柱，无卡扣）。位置由脚本找，不写死 ----
    outer_d = {"rect": [round(v, 3) for v in outer], "size": [round(outer[2], 3), round(outer[3], 3)],
               "pcb_origin": [round(v, 3) for v in pcb_origin]}
    mount = (plan_mount(axes, key_cap, lcd_win, usb_bb, plug_channel, outer_d, cap, fdm, lm, mx, em, issues,
                        [rz["rect"] for rz in relief_zones])
             if (lcd_bb and usb_bb and n_keys) else {"screws": [], "left_screws": []})

    out = {
        "note": "enclosure_plan.py 规划（mm，EDA 坐标：原点=板左下角，y 向上）。外壳坐标 = EDA 坐标 + pcb_origin。",
        # 【12-07 教训】板框来自 place 文件：误用中间版本 v4（板高 75.4）而非正式 v5b（75.2），外壳宽 0.2mm 全错。
        # 输入路径与板框写进 plan，让「这个数从哪来」可追溯；验收时核对 place 文件版本 = 正式工程
        "inputs": {"place": (inputs or {}).get("place"), "comps": (inputs or {}).get("comps"),
                   "board_mm": [round(W, 3), round(H, 3)]},
        "mount": mount,
        "board": {"size": [round(W, 3), round(H, 3)], "thickness": pcb["thickness_mm"]},
        "n_keys": n_keys, "key_axes": axes,
        "key_cap_1u": cap, "key_body": body,
        "keyfield_cap": [round(v, 3) for v in key_cap], "keyfield_body": [round(v, 3) for v in key_body],
        "plate": {"cutout": mx["plate_cutout_mm"], "cutout_model": round(mx["plate_cutout_mm"] + 2 * fdm["hole_comp_mm"], 3),
                  "ledge": mx["plate_thickness_mm"], "relief_size": mx["relief_size_mm"],
                  "cutout_corner_r": 0.5},
        "z": z,
        "lcd": {"body": [round(v, 3) for v in lcd_bb] if lcd_bb else None,
                "window": [round(v, 3) for v in lcd_win] if lcd_win else None,
                "aa": [round(v, 3) for v in lcd_aa] if lcd_aa else None,
                "orient": orient if l is not None else None,
                "fpc": lcd_fpc, "thickness": lcd["thickness_mm"], "fit": lcd_fit if lcd_bb else None},
        "usb": usb_win, "usb_body": [round(v, 3) for v in usb_bb] if usb_bb else None,
        "outer": {**outer_d,
                  "wall": wall, "pcb_origin": [round(v, 3) for v in pcb_origin],
                  "cavity": [round(v, 3) for v in cavity], "pcb_fit": fit, "min_feature": fdm["min_feature_mm"]},
        "plug_channel": plug_channel,
        "edge_margin": {k: round(v, 3) for k, v in em.items()},
        "supports": supports, "below_pts": below_pts,
        "relief_zones": [{"part": rz["part"], "rect": [round(rz["rect"][0] + pcb_origin[0], 3), round(rz["rect"][1] + pcb_origin[1], 3),
                                                      round(rz["rect"][2] + pcb_origin[0], 3), round(rz["rect"][3] + pcb_origin[1], 3)],
                          "depth": rz["depth"], "floor_z": round(rz["floor_eda"] + z["eda_to_case"], 3)} for rz in relief_zones],
        "issues": issues,
    }
    return out, issues


def plan_supports(W, H, pts, fdm, issues):
    """PCB 板托（板无安装孔，靠底壳卡槽 + 板托固定）。在板投影内找 4 个方托（EDA 坐标），
    离所有朝下件中心 ≥ r + clr、离板边 ≥ edge。每象限取最靠角的可行点；找不到报 Y。"""
    s = fdm.get("support_size_mm", 6.0)
    clr = fdm.get("support_clearance_mm", 1.0)
    edge = fdm.get("support_edge_mm", 1.5)
    step = 0.5

    placed = []

    def ok(x0, y0):
        x1, y1 = x0 + s, y0 + s
        if x0 < edge or y0 < edge or x1 > W - edge or y1 > H - edge:
            return False
        if any(overlap2d([x0, y0, x1, y1], r) > 0 for r in placed):      # 板托互不重叠
            return False
        for q in pts:
            cx = min(max(q["x"], x0), x1); cy = min(max(q["y"], y0), y1)
            if math.hypot(q["x"] - cx, q["y"] - cy) < q["r"] + clr:
                return False
        return True

    out = []
    for qx, qy in ((0, 0), (1, 0), (0, 1), (1, 1)):
        best = None
        xs = [round(x * step, 2) for x in range(int(edge / step), int((W - edge - s) / step) + 1)]
        ys = [round(y * step, 2) for y in range(int(edge / step), int((H - edge - s) / step) + 1)]
        if qx: xs = xs[::-1]
        if qy: ys = ys[::-1]
        for x0 in xs:
            for y0 in ys:
                if ok(x0, y0):
                    best = [x0, y0, x0 + s, y0 + s]
                    break
            if best: break
        if best is None:
            issues.append(f"Y 象限 ({qx},{qy}) 找不到 {s}×{s} 板托位置（朝下件太密/离边太近/与已放板托重叠）")
        else:
            out.append(best); placed.append(best)
    return {"size": s, "clearance": clr, "edge": edge, "rects": out,
            "note": "EDA 坐标；板托从地板顶到 PCB 槽底，顶住板底。离朝下件中心 ≥ r + clearance"}


def plan_mount(axes, key_cap, lcd_win, usb_bb, plug_channel, outer, cap, fdm, lm, mx, em, issues, tall_rects=()):
    """顶盖固定点。在 EDA 坐标里算（外壳框 outer 原点 = EDA 原点，pcb_origin 已含在 outer 里），输出外壳坐标。
    左侧：若左留边 > 配合间隙，在左留边里贴内壁放 2 根柱（x = −pcb_origin.x + wall + boss_od/2，y 靠两端、避开让位坑行）；
    右区：自由区内能放下 Ø pad_od 凸台的点（到键帽/屏窗/USB 槽/外壁 ≥ min_feature），贪心选最分散的 n 个。
    卡扣：用户 2026-12-07 改为『扩大外壳』，不再做卡扣（左侧内壁到轴体 1.40 放不下 2.0 厚悬臂，已算过）。
    """
    ox, oy = outer["pcb_origin"]
    ow, oh = outer["size"]
    wall = fdm["wall_mm"]
    mf = fdm["min_feature_mm"]
    relief = mx["relief_size_mm"]
    sc = lm["screw"]

    def to_case(b):
        return [b[0] + ox, b[1] + oy, b[2] + ox, b[3] + oy]
    key_cap_c = to_case(key_cap)
    forbid = [key_cap_c, to_case(lcd_win), to_case(usb_bb),
              [plug_channel["x"][0] + ox, usb_bb[1] + oy, plug_channel["x"][1] + ox, oh + 1]]
    forbid += [to_case(r) for r in tall_rects]            # 高件让位坑（ESP32）：顶盖在此是空的，不能放柱

    # 左留边柱：x 贴内壁；y 取键帽外廓两端（第一行轴心 y、最后一行轴心 y）——左留边里没有让位坑
    left = []
    strip = None
    if em["left"] > fdm["fit_clearance_mm"] + 1e-9:
        ys = sorted({round(v[1], 3) for v in axes.values()})
        cx = wall + sc["boss_od"] / 2
        # 左端整条加厚（x 从内壁到键帽左缘），代替 Ø9 圆凸台：留边里没有键孔，条状更简单且不碰键帽
        strip = {"x0": wall, "x1": round(key_cap_c[0], 3), "t": sc["pad_t"]}
        for cy in (ys[0] + oy, ys[-1] + oy):
            boss_r_edge = cx + sc["boss_od"] / 2
            if boss_r_edge > key_cap_c[0] + 1e-9:
                issues.append(f"V2 左柱右缘 {boss_r_edge:.2f} 越过键帽外廓左缘 {key_cap_c[0]:.2f}")
            if cx - sc["boss_od"] / 2 < wall - 1e-9:
                issues.append("V2 左柱伸出内壁")
            left.append({"x": round(cx, 3), "y": round(cy, 3)})

    pad_r = sc["pad_od"] / 2

    def circle_ok(cx, cy):
        if min(cx - pad_r - wall, ow - wall - cx - pad_r, cy - pad_r - wall, oh - wall - cy - pad_r) < mf:
            return False
        c = [cx - pad_r, cy - pad_r, cx + pad_r, cy + pad_r]
        return all(gap(c, fb) >= mf for fb in forbid)

    step = 0.5
    cand = [(round(x * step, 2), round(y * step, 2))
            for x in range(int(wall / step), int(ow / step) + 1)
            for y in range(int(wall / step), int(oh / step) + 1)
            if circle_ok(x * step, y * step)]
    chosen = []
    n_right = sc["n"] - len(left)
    if cand and n_right > 0:
        first = max(cand, key=lambda c: min(c[0] - wall, ow - wall - c[0]) + min(c[1] - wall, oh - wall - c[1]))
        chosen = [first]
        min_d = sc["pad_od"] + mf
        while len(chosen) < n_right:
            far = [c for c in cand
                   if all(math.hypot(c[0] - s[0], c[1] - s[1]) >= min_d for s in chosen)]
            if not far:
                break
            chosen.append(max(far, key=lambda c: min(math.hypot(c[0] - s[0], c[1] - s[1]) for s in chosen)))
    if len(chosen) < max(n_right, 0):
        issues.append(f"U 右区自由区放不下 {n_right} 个 Ø{sc['pad_od']} 螺柱凸台（只找到 {len(chosen)}）")
    allpts = left + [{"x": c[0], "y": c[1]} for c in chosen]
    for i in range(len(allpts)):
        for j in range(i + 1, len(allpts)):
            d = math.hypot(allpts[i]["x"] - allpts[j]["x"], allpts[i]["y"] - allpts[j]["y"])
            if d < sc["pad_od"] + mf:
                issues.append(f"U2 螺柱凸台 {i}/{j} 间距 {d:.2f} < {sc['pad_od'] + mf}")
    return {"screws": [round(v, 3) for v in ()] or [{"x": p["x"], "y": p["y"]} for p in allpts],
            "left_screws": left, "right_screws": [{"x": round(c[0], 3), "y": round(c[1], 3)} for c in chosen],
            "screw_pad_od": sc["pad_od"], "screw_pad_t": sc["pad_t"],
            "screw": {k: sc[k] for k in ("boss_od", "pilot_d", "thru_d", "cb_d", "cb_depth")},
            "forbid": {"key_cap": [round(v, 3) for v in forbid[0]], "lcd_window": [round(v, 3) for v in forbid[1]],
                       "usb": [round(v, 3) for v in forbid[2]],
                       "plug_channel": [round(v, 3) for v in forbid[3][:3]] + [round(oh, 3)]},
            "n_candidates": len(cand), "edge_margin": em, "left_strip": strip,
            "coords": "外壳坐标（原点 = 外壳左下角）"}


def main(argv=None):
    ap = argparse.ArgumentParser(description="外壳规划：从 PCB 读数推导外壳参数并断言")
    ap.add_argument("--place", help="pcb_layout.py 输出（取板框）")
    ap.add_argument("--comps", help="read_pcb.py 输出（取轴心/屏/USB 实际读数）")
    ap.add_argument("--out", help="输出 enclosure_plan.json")
    ap.add_argument("--selftest", action="store_true")
    ns = ap.parse_args(argv)
    ms = load(DATA)
    if ns.selftest:
        return selftest(ms)
    if not (ns.place and ns.comps and ns.out):
        ap.error("需要 --place --comps --out，或 --selftest")
    place, comps = load(ns.place), comps_index(load(ns.comps))
    out, issues = plan(place, comps, ms, inputs={"place": ns.place, "comps": ns.comps})
    # 断言 W2：板框 = stackup.pcb.size_mm 登记的正式板框。【12-07 教训】误用中间版本 place（75.4）→ 外壳宽 0.2 全错
    reg = ms["pcb"].get("size_mm")
    if reg:
        bw, bh = (round(v * MIL, 2) for v in place["board_mil"])
        if abs(bw - reg[0]) > 0.05 or abs(bh - reg[1]) > 0.05:
            issues.append("W2 板框 %.1f×%.1f ≠ stackup.pcb.size_mm %.1f×%.1f（place 文件版本错？）" % (bw, bh, reg[0], reg[1]))
    Path(ns.out).parent.mkdir(parents=True, exist_ok=True)     # --out 的父目录不存在时自动建，不要让用户看 traceback
    Path(ns.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    for i in issues:
        print("FAIL", i)
    print("外壳规划：%d 键，外形 %.1f×%.1f，顶盖总厚 %.2f（台阶 %.1f + 让位 %.2f），issues=%d → %s" % (
        out["n_keys"], out["outer"]["size"][0], out["outer"]["size"][1],
        out["z"]["top_cover_total"], out["plate"]["ledge"], out["z"]["top_cover_relief_depth"],
        len(issues), ns.out))
    return 0 if not issues else 1


def comps_index(comps):
    return {c["d"]: c for c in comps}


def selftest(ms):
    """正反例：用合成 PCB（6×4 轴心、屏、USB）跑 plan()，再逐项做变异，确认每条断言都能被触发。"""
    import copy
    W, H = 174.0, 75.2
    place = {"board_mil": [W / MIL, H / MIL], "cutouts_mil": []}

    def sw(d, x, y):
        mm = lambda v: round(v / MIL, 4)
        return {"d": d, "x": mm(x + 0.636), "y": mm(y - 3.811), "rot": 0, "layer": 1, "pads": [
            {"n": "1", "x": mm(x - 2.54), "y": mm(y - 5.08), "pad": ["ELLIPSE", 86.6, 86.6], "hole": ["ROUND", 59.056], "met": True},
            {"n": "2", "x": mm(x + 3.81), "y": mm(y - 2.54), "pad": ["ELLIPSE", 86.6, 86.6], "hole": ["ROUND", 59.056], "met": True},
            {"n": "", "x": mm(x), "y": mm(y), "pad": ["ELLIPSE", 157.5, 157.5], "hole": ["ROUND", 157.48], "met": False},
            {"n": "", "x": mm(x + 5.08), "y": mm(y), "pad": ["ELLIPSE", 66.9, 66.9], "hole": ["ROUND", 66.929], "met": False},
            {"n": "", "x": mm(x - 5.08), "y": mm(y), "pad": ["ELLIPSE", 66.9, 66.9], "hole": ["ROUND", 66.929], "met": False},
        ]}

    comps = {}
    for r, y in enumerate((9.015, 28.065, 47.115, 66.165)):
        for c_, x in enumerate((9.015, 28.065, 47.115, 66.165, 85.215, 104.265)):
            d = f"SW{r}{c_}"
            comps[d] = sw(d, x, y)
    comps["LCD1"] = {"d": "LCD1", "x": round(134.0 / MIL, 4), "y": round(38.865 / MIL, 4), "rot": 0,
                     "pads": [{"x": round((130.15 + 0.7 * i) / MIL, 4), "y": round(38.865 / MIL, 4)} for i in range(12)]}
    comps["J1"] = {"d": "J1", "x": round(160.0 / MIL, 4), "y": round(70.979 / MIL, 4), "rot": 180, "pads": []}
    comps["U1"] = {"d": "U1", "x": round(163.183 / MIL, 4), "y": round(16.522 / MIL, 4), "rot": 180, "pads": []}

    good, gi = plan(place, comps, ms)
    print("[正例] issues =", gi)
    res = {"B": False, "C": False, "H": False, "I": False, "K": False, "F": False, "J4": False, "G": False, "D": False,
           "C_b": False, "R": False, "U": False, "V": False, "V2": False, "Y": False, "X": False, "Z": False,
           "Z2a": False, "Z2b": False, "Z2c": False, "W2": False}

    # 变异 B：挪歪一个轴心 1mm（破坏栅格）
    m = copy.deepcopy(comps); k = next(iter(k for k in m if k.startswith("SW")))
    for p in m[k]["pads"]:
        p["x"] += 1.0 / MIL
    i2 = plan(place, m, ms)[1]; res["B"] = any(s.startswith("B ") for s in i2)
    # 变异 C：屏厚改成 6.0（超过顶盖总厚）
    m2 = copy.deepcopy(ms); m2["lcd_zjy169t"]["thickness_mm"] = 6.0
    i3 = plan(place, comps, m2)[1]; res["C"] = any(s.startswith("C2") for s in i3)
    # 变异 H/I：屏往左挪 20mm 压到键区
    m3 = copy.deepcopy(comps); m3["LCD1"]["x"] -= 20.0 / MIL
    i4 = plan(place, m3, ms)[1]; res["H"] = any(s.startswith("H ") for s in i4); res["I"] = any(s.startswith("I ") or s.startswith("I2") for s in i4)
    # 变异 F：USB 口部没伸出板顶（J1 下移 2mm）
    m4 = copy.deepcopy(comps); m4["J1"]["y"] -= 2.0 / MIL
    i5 = plan(place, m4, ms)[1]; res["F"] = any(s.startswith("F ") for s in i5)
    # 变异 J4：USB-C 本体挪进屏窗（J1 左移 22、下移 10）。只挪 x 不行：
    # USB 本体 y≥68.19、屏窗顶 66.49，y 永不相交（第一轮就这样没触发，变异错不是断言坏）
    m5 = copy.deepcopy(comps); m5["J1"]["x"] -= 22.0 / MIL; m5["J1"]["y"] -= 10.0 / MIL
    i6 = plan(place, m5, ms)[1]; res["J4"] = any(s.startswith("J4") for s in i6)
    # 变异 K：显示区常数改大（超出屏窗）
    m6 = copy.deepcopy(ms); m6["lcd_zjy169t"]["aa_mm"] = [40.0, 27.97]
    i7 = plan(place, comps, m6)[1]; res["K"] = any(s.startswith("K ") for s in i7)
    # 变异 G：让位坑边长改到 19.0（相邻坑相通）
    m7 = copy.deepcopy(ms); m7["mx_switch"]["relief_size_mm"] = 19.0
    i8 = plan(place, comps, m7)[1]; res["G"] = any(s.startswith("G ") for s in i8)
    # 变异 D：删掉 LCD1
    m8 = {k: v for k, v in comps.items() if k != "LCD1"}
    i9 = plan(place, m8, ms)[1]; res["D"] = any(s.startswith("D ") for s in i9)
    # 变异 C（第二种）：SOD-123 高度改成 3.6（顶盖总厚 = 5.0−3.6−0.2 = 1.2 < 板厚 1.5 → 让位深度 ≤0）
    m9 = copy.deepcopy(ms); m9["sod123_1n4148w"]["height_max_mm"] = 3.6
    i10 = plan(place, comps, m9)[1]; res["C_b"] = any(s.startswith("C ") for s in i10)
    # 变异 R：ESP32 高度改成 4.8（需让位深 3.3 > 可用 1.8 → R）
    m10 = copy.deepcopy(ms); m10["esp32s3_wroom1"]["height_mm"] = 4.8
    i11 = plan(place, comps, m10)[1]; res["R"] = any(s.startswith("R ") for s in i11)
    # 变异 U：螺柱数改成 40（自由区两两间距 ≥ 9.8，放不下那么多 → U）
    # 注：曾用「键帽 60」做变异，不触发——右条 x[134,178] 仍放得下 3 个，变异错不是断言坏
    m12 = copy.deepcopy(ms); m12["lid_mount"]["screw"]["n"] = 40
    i13 = plan(place, comps, m12)[1]; res["U"] = any(s.startswith("U ") for s in i13)
    # 变异 V：左留边 3.0（< boss_od 5.2 + 2×0.8 − wall 2.0 = 4.8 → 放不下柱）
    m13 = copy.deepcopy(ms); m13["fdm"]["edge_margin_mm"]["left"] = 3.0
    i14 = plan(place, comps, m13)[1]; res["V"] = any(s.startswith("V ") for s in i14)
    # 变异 V2：柱外径改成 9.0（柱右缘 2.0+9.0 = 11.0 > 键帽左缘 9.61 → 越界）
    m14 = copy.deepcopy(ms); m14["lid_mount"]["screw"]["boss_od"] = 9.0
    i15 = plan(place, comps, m14)[1]; res["V2"] = any(s.startswith("V2") for s in i15)
    # 变异 Y：板托改成 120×120（板 75.2 高放不下 → 找不到）
    m15 = copy.deepcopy(ms); m15["fdm"]["support_size_mm"] = 120.0
    i16 = plan(place, comps, m15)[1]; res["Y"] = any(s.startswith("Y ") for s in i16)
    # 变异 X：从 below_pcb 删掉 mx_switch_legs（固定脚没登记 → 底壳会矮）
    m16 = copy.deepcopy(ms); m16["below_pcb"]["items"].pop("mx_switch_legs", None)
    i17 = plan(place, comps, m16)[1]; res["X"] = any(s.startswith("X ") for s in i17)
    # 变异 Z：地板厚 10（内高 = 12.4+... < 3 → Z）
    m17 = copy.deepcopy(ms); m17["fdm"]["floor_mm"] = 9.5
    i18 = plan(place, comps, m17)[1]; res["Z"] = any(s.startswith("Z ") for s in i18)
    # 变异 Z2a：筋顶离板底 0.0（< 配合间隙 0.2 → 筋顶板）
    m18 = copy.deepcopy(ms); m18["fdm"]["rib_gap_under_pcb_mm"] = 0.0
    i19 = plan(place, comps, m18)[1]; res["Z2a"] = any(s.startswith("Z2") for s in i19)
    # 变异 Z2b：筋厚 1.0（≠ 2×最小特征 1.6 → 打不实）
    m19 = copy.deepcopy(ms); m19["fdm"]["rib_w_mm"] = 1.0
    i20 = plan(place, comps, m19)[1]; res["Z2b"] = any(s.startswith("Z2") for s in i20)
    # 变异 Z2c：地板厚 4.3（筋贴柱侧高 = 5.5−4.3 = 1.2 < 1.6 → 薄片；内高 12.4−4.3 仍 ≥ 3 不触发 Z，隔离出 Z2 的高度条）
    m20 = copy.deepcopy(ms); m20["fdm"]["floor_mm"] = 4.3
    i21 = plan(place, comps, m20)[1]; res["Z2c"] = any("薄片" in s for s in i21)
    # 变异 W2：place 板框高度 +0.4（模拟误用中间版本）→ 走 main() 路径必须 exit 1 且报 W2
    import tempfile
    bad_place = dict(place); bad_place["board_mil"] = [W / MIL, (H + 0.4) / MIL]
    with tempfile.TemporaryDirectory() as td:
        pp_, cc_, oo_ = (os.path.join(td, n) for n in ("place.json", "comps.json", "out.json"))
        Path(pp_).write_text(json.dumps(bad_place), encoding="utf-8")
        Path(cc_).write_text(json.dumps(list(comps.values())), encoding="utf-8")
        rc = main(["--place", pp_, "--comps", cc_, "--out", oo_])
        got = json.loads(Path(oo_).read_text(encoding="utf-8"))
        res["W2"] = (rc == 1) and any(s.startswith("W2") for s in got["issues"]) and got["inputs"]["board_mm"][1] > H
    # 正例本身必须 0 issues；每条变异都必须被对应断言抓到
    for k, ok in res.items():
        print("[变异 %s] 触发=%s" % (k, "是" if ok else "否"))
    all_ok = (not gi) and all(res.values())
    print("[自检] %d 条断言全部可被触发：%s；正例 issues=%d" % (len(res), "是" if all(res.values()) else "否", len(gi)))
    print("[自检]", "通过" if all_ok else "失败")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
