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

板怎么固定（用户 2026-12-08 选方案 A，v1 的教训）：
  板无安装孔。底壳 4 个板托从下面托住板底；顶盖背面 2 条压条从上面压住板顶（落在板边无器件带）；
  5 根螺柱全部在板外的留边里。**PCB 本体是所有底壳/顶盖特征的禁区**——v1 的右区 3 柱全部贯穿 PCB，
  21 条断言无一覆盖（禁区只有键帽/屏窗/USB/高件坑，没有板本身）。现在：plan_mount 的 forbid 含板矩形，
  断言 P1/P2 独立再查「柱 ∩ 板 = 0」「压条 ∩ 板 > 0」。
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
BODIES = HERE.parent / "data" / "footprint_bodies.json"
MIL = 0.0254

LCD_BODY_REL = [-15.126, -10.425, 15.126, 27.325]     # 库 bodyBBox，rot=0（data/footprint_bodies.json）
USB_BODY_REL = [-4.596, -5.221, 4.598, 2.789]
SMD_HEIGHT = 1.0          # 0805 / SOT-23-5 / SC-74-6 本体高 ≤1.0（保守常数）；坑内最高件在 plan() 里按 stackup 取 max
# 顶面器件高度（mm，相对板顶）：压条要避开的「有高度」的东西。按封装名前缀匹配；没登记的按 SMD_HEIGHT
#   2026-12-12 增补 ECR-003 新封装（均按官方规格书 A max 保守取值）：SOT-223(AMS1117 1.80)、SOT-26(BCR401UW6-7 1.45)、SOT-23-3(AO3400A 1.15)、Test-Point(0.10)
TOP_HEIGHT_BY_FP = {"SOD-123": 1.5, "WIRELM-SMD_ESP32": 3.25, "USB-C_SMD": 3.26, "LCD-SMD": 1.66,
                    "SOT-223": 1.80, "SOT-26": 1.45, "SOT-23-3": 1.15, "Test-Point": 0.10}
# data/footprint_bodies.json 里每个封装只存了一个代表位号；用「位号 → 封装名」从 comps 现查，并合并 by_fp 索引
BODY_REP_DESIGNATORS = ["R1", "C1", "D00", "U1", "U2", "U3", "Q1", "TP1", "J1", "LCD1", "SW00"]


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def body_table(comps, bodies_doc):
    """封装名 → 库 bodyBBox（rot=0，相对封装原点，mm）。优先加载 footprint_bodies.json 的 by_fp 索引，
    再以代表位号到 comps 查到的封装名补全（兼容旧版无 by_fp 的 JSON）。缺的封装在 top_obstacles() 里用焊盘外廓兜底。"""
    out = {}
    for fp_name, entry in (bodies_doc.get("by_fp") or {}).items():
        if isinstance(entry, dict) and "body_mm" in entry:
            out[fp_name] = entry["body_mm"]
    fp = bodies_doc.get("footprints", {})
    for d in BODY_REP_DESIGNATORS:
        c = comps.get(d)
        if c and d in fp and c.get("fp") and c["fp"] not in out:
            out[c["fp"]] = fp[d]["body_mm"]
    return out


def pad_rects(comp):
    """一颗器件的全部金属焊盘在 EDA 坐标里的外接矩形列表（mm）。焊盘坐标是绝对值（已含器件旋转）；
    焊盘自身 w/h 不随器件旋转的情况：器件旋转 90° 时再把矩形绕器件原点转一次取并集（宁可大不可小）。"""
    out = []
    rot = comp.get("rot") or 0
    cx, cy = comp["x"] * MIL, comp["y"] * MIL
    a = math.radians(rot)
    ca, sa = math.cos(a), math.sin(a)
    for p in comp["pads"]:
        if p.get("met") is False or not p.get("pad"):
            continue                                            # NPTH 不是顶面障碍（孔里是塑料脚）
        s = p["pad"]
        if s[0] == "POLYGON":
            # 【12-08 纠错】点列格式是 [x0,y0,"L",x1,y1,...]：每段前面有段类型标记（"L"/"ARC"…）。
            # 曾按 s[1][2::2]/s[1][3::2] 取值 → 从 "L" 后隔一个取，x/y 整体对调（J1 外壳焊盘被登记到板外）。
            # 正确做法：遇到非数值就跳过，其余按 x,y 成对读
            pts = [v for v in s[1] if isinstance(v, (int, float))]
            xs = [v * MIL for v in pts[0::2]]
            ys = [v * MIL for v in pts[1::2]]
            if xs and ys:
                out.append([min(xs), min(ys), max(xs), max(ys)])
            continue
        if s[0] in ("RECT", "ELLIPSE", "OVAL") and len(s) >= 3:
            w, h = s[1] * MIL, s[2] * MIL
            x, y = p["x"] * MIL, p["y"] * MIL
            boxes = [[x - w / 2, y - h / 2, x + w / 2, y + h / 2]]
            if abs(rot % 180) > 1:                             # 旋转过的器件：焊盘矩形可能也转了，取旋转后的并集
                pts = [(bx - cx, by - cy) for bx, by in ((x - w/2, y - h/2), (x + w/2, y - h/2), (x + w/2, y + h/2), (x - w/2, y + h/2))]
                rx = [px * ca - py * sa + cx for px, py in pts]
                ry = [px * sa + py * ca + cy for px, py in pts]
                boxes.append([min(rx), min(ry), max(rx), max(ry)])
            out.extend(boxes)
    return out


def top_obstacles(comps, body_tbl, skip=("SW",)):
    """板顶面有高度的东西（EDA 坐标矩形 + 顶高），压条/顶盖实心区的禁区。
    每颗器件 = 库 body 矩形（有登记）∪ 全部金属焊盘矩形。MX 轴体跳过：它在键孔让位坑里，由 relief 矩形守。
    返回 [(designator, rect, top_h)]；body 来源写进每项（缺 body 的只有焊盘，标 'pads'）。"""
    out = []
    for d, c in comps.items():
        if d.startswith(skip):
            continue
        fp = c.get("fp") or ""
        h = SMD_HEIGHT
        for k, v in TOP_HEIGHT_BY_FP.items():
            if fp.startswith(k):
                h = v
                break
        rel = body_tbl.get(fp) if fp else None
        if rel:
            out.append((d, body_bbox_mm(c, rel), h, "body+pads"))
        pr = pad_rects(c)
        if not rel and not pr:
            continue                                           # 没 body 没金属焊盘（合成数据里的空器件）——不算障碍
        for r in pr:
            out.append((d, r, max(h, 0.1), "body+pads" if rel else "pads"))
    return out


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


def plan(place, comps, ms, inputs=None, bodies_doc=None, via_list=None):
    """返回 (plan, issues)。issues 非空 = 断言失败。坐标全部 mm、EDA 坐标（原点=板左下角，y 向上）。

    inputs（可选）：{"place": 路径, "comps": 路径} 写进输出做溯源；不要把它塞进 place/comps 数据本身
    （曾因 comps["_path"]=... 把字符串混进器件字典，遍历 pads 时 TypeError）。
    bodies_doc（可选）：data/footprint_bodies.json 的内容，给压条规划提供器件本体；不给则只有焊盘。
    via_list（可选）：pcb_route.py 输出的 vias 列表（mil，含 x/y/dia），压条避开过孔。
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
        # 【ECR-008 2026-12-13】开口顶余量从硬编码 0.25 提为可登记常数 plug_top_margin_mm：
        #   它同时决定底壳开口顶与顶盖盲坑顶（同一个 z 上界），是 J6a 的唯一可变异杠杆——
        #   留在代码里写死，断言就没法用变异证伪（改任何 stackup 键都改变不了 conn_clearance）。
        usb_win = {"center_x": round((usb_bb[0] + usb_bb[2]) / 2, 3),
                   "width": round(usb["width_mm"] + 0.5, 3),
                   "z_bottom": 0.0, "z_top": round(usb["height_mm"] + usb.get("plug_top_margin_mm", 0.25), 3),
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
    body_tbl = body_table(comps, bodies_doc or {"footprints": {}})
    relief_zones = []
    tall = []                                                   # (名字, 顶高, 本体矩形 EDA)
    if "U1" in comps:
        u1 = comps["U1"]
        ew, eh = esp["module_mm"]
        tall.append(("U1", z["esp32_top_max"], body_bbox_mm(u1, [-ew / 2, -eh / 2, ew / 2, eh / 2])))
    # 2026-12-12 泛化断言 R（#44-5 教训）：除 U1/LCD1/J1/SW* 外，遍历其余所有顶面器件，
    # 凡按 TOP_HEIGHT_BY_FP 查得高度 > relief_floor（如 AMS1117 SOT-223 1.80 > 1.70）者全部纳入 tall 核查，
    # 不再硬编码只查 U1（避免换高封装时静默撞顶盖内底面）。
    for d, c in sorted(comps.items()):
        if d in ("U1", "LCD1", "J1") or d.startswith("SW"):
            continue
        fp = c.get("fp") or ""
        h_part = SMD_HEIGHT
        for k_fp, v_h in TOP_HEIGHT_BY_FP.items():
            if fp.startswith(k_fp):
                h_part = v_h
                break
        if h_part > relief_floor - 1e-9:
            rel = body_tbl.get(fp) if fp else None
            if rel:
                bb_p = body_bbox_mm(c, rel)
            else:
                prs = pad_rects(c)
                if not prs:
                    continue
                bb_p = [min(r[0] for r in prs), min(r[1] for r in prs), max(r[2] for r in prs), max(r[3] for r in prs)]
            tall.append((d, h_part, bb_p))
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
    # 板下净空 = stackup.below_pcb 最深朝下件 + 预留（用户决定的设计余量）+ 间隙 + 0.1。底壳内高由此推导，
    # 所以「净空不足」在本脚本里不会发生——失效模式是「新加朝下件忘了登记 below_pcb」，纯几何查不出来，
    # 靠规则（enclosure-rules.md）守，不设恒真断言。
    # 【12-08】reserve 与器件深度分开登记：器件深度是物理量（图纸/模型实测），reserve 是设计决定（用户 2.0）
    below = ms["below_pcb"]
    deepest = max(below["items"].values())
    reserve = below.get("reserve_mm", 0.0)
    under_pcb = deepest + reserve + fdm["fit_clearance_mm"] + 0.1   # 地板内顶面 → nominal 板底（板下净空层厚度）
    # 【12-08 v4 纠错】首版 eda_to_case = under_pcb − pcb_bottom，把 nominal 板底放在 z = under_pcb，
    # 没加地板厚 → 板下实际空间 = under_pcb − floor，比登记少一个地板厚（2.0）。
    # v1–v3 没出事是因为当时登记 5.5 比实测 1.7 偏大 3.8，两个错方向相反互相掩盖；
    # 12-08 把登记改准后板下只剩 2.0，用户要的 2.0 预留丢了（引脚 1.7 + 0.1 刚好占满）。
    floor_t = fdm["floor_mm"]
    z["eda_to_case"] = round(floor_t + under_pcb - z["pcb_bottom"], 3)   # EDA z → 外壳 z：z_case = z_eda + eda_to_case
    # 板下净空层：建模 S10 / S15 消费。各朝下件的实际深度（相对板底）单独给出
    z["under_pcb_clearance"] = round(under_pcb, 3)
    z["below_pcb_deepest"] = deepest
    z["below_pcb_reserve"] = round(reserve, 3)
    z["below_pcb_items"] = {k: v for k, v in below["items"].items()}
    z["case_floor_t"] = floor_t
    # 坐实板下的净空间（登记值，供建模 S16 对照）。这里不设断言：净空间就是从 eda_to_case 推的，
    # 在本脚本内任何「净空间 ≥ …」都恒真。真正能抓「预留没落到板下」的是建模层对实体量的 S16
    # （enclosure_build.py：地板顶 / 板托顶从底壳实体量，不信 plan）。12-08 v4 教训。
    z["free_under_seated_board"] = round(under_pcb - fdm["fit_clearance_mm"], 3)
    # 底壳壁顶 = 顶盖让位坑底（顶盖整块坐在壁上；让位层不是壁的一部分）。
    # 【12-07 教训】曾把壁顶算到板底，壁与顶盖让位层整圈重叠 2350 mm³，靠 overlap 自检抓出
    z["wall_top_eda"] = z["relief_floor"]                            # 壁顶 = 让位坑底（EDA）
    z["base_height"] = round(z["wall_top_eda"] + z["eda_to_case"], 3)
    # 【12-08 v4】删断言 Z「底壳内高 < 3」：内高 = relief_floor + under_pcb − pcb_bottom，两项都有物理下限
    #   （≥ 1.3 与 ≥ 0.3 + 1.6），新算式下恒 ≥ 3.2，没有任何 stackup 常数能让它触发 → 恒真断言，删。
    #   「壁太矮」改由建模层对实体量的 S7（总高/底壳高）+ S16（板下净空间）守。
    z["cavity_height"] = round(z["base_height"] - z["case_floor_t"], 3)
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

    # 断言 V：留边若 > 配合间隙，说明要放贴壁柱 → 至少容得下 Ø boss_od 柱身 + 柱到板边一道最小特征宽的缝。
    # 【12-08】左右两边分别查。v1 右留边 0.2 却把 3 根柱放进板投影里——留边放不下柱，柱就只能穿板
    lm_ = ms["lid_mount"]
    for side in ("left", "right"):
        need = lm_["screw"]["boss_od"] + fdm["min_feature_mm"] if em[side] > fit + 1e-9 else 0.0
        if em[side] < need - 1e-9:
            issues.append(f"V {side} 留边 {em[side]:.2f} 放不下 Ø{lm_['screw']['boss_od']} 螺柱（需 {need:.2f} = 柱身 + 柱到板的缝）")

    # ---- PCB 本体（EDA 坐标）：所有底壳/顶盖特征的禁区。柱、筋、桥、压条都要对它做几何判断 ----
    pcb_rect = [0.0, 0.0, W, H]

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

    # ---- 顶盖固定点（用户决定 2026-12-07：左侧留边 2 柱 + 右区 3 柱，无卡扣；2026-12-08 改：3 柱也挪到留边里，板外）。位置由脚本找，不写死 ----
    outer_d = {"rect": [round(v, 3) for v in outer], "size": [round(outer[2], 3), round(outer[3], 3)],
               "pcb_origin": [round(v, 3) for v in pcb_origin],
               "cavity": [round(v, 3) for v in cavity]}          # 挡块规划要知道内壁位置
    obstacles = top_obstacles(comps, body_tbl) if (lcd_bb and usb_bb and n_keys) else []
    mount = (plan_mount(axes, key_cap, lcd_win, usb_bb, plug_channel, outer_d, cap, fdm, lm, mx, em, issues,
                        [rz["rect"] for rz in relief_zones], pcb_rect, W, H)
             if (lcd_bb and usb_bb and n_keys) else {"screws": [], "left_screws": []})

    # ---- 断言 P1/P2：柱 ∩ PCB。v1 右 3 柱全部贯穿 PCB（35.97 / 35.97 / 11.79 mm³），规划禁区与 21 条断言无一覆盖。
    #      这里不看 forbid（那是「怎么选点」），直接对板量（「选出来对不对」）。独立成函数，变异直接喂 ----
    sc_ = lm["screw"]
    pcb_c = [pcb_rect[0] + pcb_origin[0], pcb_rect[1] + pcb_origin[1], pcb_rect[2] + pcb_origin[0], pcb_rect[3] + pcb_origin[1]]
    boss_hits = check_boss_vs_pcb(mount["screws"], pcb_c, sc_["boss_od"], issues)
    # ---- 顶盖压条（板托托底 + 压条压顶 = 板被夹住）。落在板边顶面无器件带；z 由本脚本推导 ----
    # 板厚用「实测总厚」thickness_total_mm（用户 12-08 导出的 STEP：1.694 = 板基 1.6 + 两面阻焊）：
    # 板托托板底、压条压板的上表面，中间是真实总厚。用板基 1.6 会把坐实板顶算低 0.094 → 间隙虚大 0.094。
    # （不设「总厚 ≈ 板基」断言：两者差 = 阻焊层，是预期值；真正要守的是压条高 P4c，它会随总厚自动变）
    pcb_t_total = pcb.get("thickness_total_mm") or pcb["thickness_mm"]
    lid_holes = [key_cap] + ([list(lcd_win)] if lcd_win else []) + ([list(usb_bb)] if usb_bb else [])
    if plug_channel:
        lid_holes.append([plug_channel["x"][0], plug_channel["y"][0], plug_channel["x"][1], outer[3] - pcb_origin[1]])
    lid_holes += [list(rz["rect"]) for rz in relief_zones]
    # 过孔：压条不压过孔。【未核实】本工程过孔是否盖油——仓库里没有盖油/开窗设置记录，保守按「可能露铜」处理：
    # 过孔按外径 + 两侧 fit 外扩成方块进禁区（成本为零：带被切短一点而已）。走线不避（线宽 0.2–0.25 必有阻焊）。
    via_blockers = []
    for v in (via_list or []):
        rr = v["dia"] * MIL / 2 + fit
        via_blockers.append([v["x"] * MIL - rr, v["y"] * MIL - rr, v["x"] * MIL + rr, v["y"] * MIL + rr])
    clamps = (plan_clamps(W, H, obstacles, lid_holes, mx, fdm, lm, z, pcb_t_total, pcb_origin, issues,
                          extra_blockers=via_blockers)
              if (lcd_bb and usb_bb and n_keys) else {"items": [], "n": 0})
    # 断言 P3：每条压条必须真的压在板上（∩ 板 ≥ 面积的 95%）、两两不相交；至少 min_count 条且至少压两条不同板边
    #（全在同一条边上，板绕那条边还能翘）。独立成函数，变异直接喂
    cl = lm.get("pcb_clamp", {})
    clamp_hits = check_clamps(clamps["items"], pcb_rect, cl.get("min_count", 2), issues)
    # ---- 底壳刚性侧挡块（用户 2026-12-08 定：底壳固定、上壳压板；弹性挡块 pcb_latch 已被可行性探针证伪）----
    stops = (plan_stops(W, H, clamps, fdm, lm, z, pcb_t_total, pcb_origin, outer_d, mount, usb_win, issues)
             if (lcd_bb and usb_bb and n_keys) else {"items": [], "n": 0})
    stop_hits = check_stops(stops["items"], W, H, pcb_origin, outer_d, [it["rect_case"] for it in clamps.get("items", [])],
                            usb_win, lm.get("pcb_stop", {"n": {}}), fit, fdm["min_feature_mm"], issues) if stops["items"] else []

    # ---- v6 改动 1：键区定位面局部下沉（消除 24 颗轴肩 0.106 mm 高差，保留 1.50 mm 卡扣厚，不压 U1/U2 与压条）----
    seated_board_top_case = round((z["pcb_bottom"] + z["eda_to_case"]) - fit + pcb_t_total, 3)
    keyfield_drop = float(mx.get("keyfield_drop_mm", 0.0))
    keyfield_drop_margin = float(mx.get("keyfield_drop_margin_mm", 0.6))
    key_drop_rect = [round(key_body[0] - keyfield_drop_margin, 3), round(key_body[1] - keyfield_drop_margin, 3),
                     round(key_body[2] + keyfield_drop_margin, 3), round(key_body[3] + keyfield_drop_margin, 3)]
    key_drop_rect_case = [round(key_drop_rect[0] + pcb_origin[0], 3), round(key_drop_rect[1] + pcb_origin[1], 3),
                          round(key_drop_rect[2] + pcb_origin[0], 3), round(key_drop_rect[3] + pcb_origin[1], 3)]
    key_plate_top_case = round(z["base_height"] + z["top_cover_relief_depth"] + mx["plate_thickness_mm"] - keyfield_drop, 3)
    key_relief_top_case = round(z["base_height"] + z["top_cover_relief_depth"] - keyfield_drop, 3)
    seated_plate_to_board = round(key_plate_top_case - seated_board_top_case, 3)
    # 断言 K_DROP：键区定位面到坐实板顶必须在 Cherry 5.00 mm 允许区 [4.90, 5.05]（v5 为 5.106 压 24 轴肩 → 必报）
    if keyfield_drop < 0 or (z["top_cover_relief_depth"] - keyfield_drop) < 0.5:
        issues.append(f"K_DROP 键区下沉量 {keyfield_drop:.3f} 非法（剩余让位深 {z['top_cover_relief_depth'] - keyfield_drop:.3f} < 0.5）")
    if not (mx["plate_top_to_pcb_top_mm"] - 0.10 - 1e-6 <= seated_plate_to_board <= mx["plate_top_to_pcb_top_mm"] + 0.05 + 1e-6):
        issues.append(f"K_DROP 键区定位面到坐实板顶 {seated_plate_to_board:.3f} mm 超出 [4.90, 5.05]（v5 为 5.106 压轴肩）")
    if keyfield_drop > 0:
        for it in clamps.get("items", []):
            if overlap2d(key_drop_rect_case, it["rect_case"]) > 0:
                issues.append(f"K_DROP 键区下沉范围与压条 {it['edge']} 重叠")
        for rz in relief_zones:
            rz_case = [rz["rect"][0] + pcb_origin[0], rz["rect"][1] + pcb_origin[1],
                       rz["rect"][2] + pcb_origin[0], rz["rect"][3] + pcb_origin[1]]
            if overlap2d(key_drop_rect_case, rz_case) > 0:
                issues.append(f"K_DROP 键区下沉范围与高件让位坑 {rz['part']} 重叠")
        cb_r = lm["screw"]["cb_d"] / 2.0 + 0.5
        for i_s, s_ in enumerate(mount.get("screws", [])):
            sb_ = [s_["x"] - cb_r, s_["y"] - cb_r, s_["x"] + cb_r, s_["y"] + cb_r]
            if overlap2d(key_drop_rect_case, sb_) > 0:
                issues.append(f"K_DROP 键区下沉范围侵入螺柱 #{i_s} 沉头区")

    # ---- v6 改动 2：USB-C 后壁护套局部贯通让位（消除 10×5 与 12.35×6.50 护套顶后壁）----
    usb_boot_relief = None
    br_cfg = usb.get("plug_boot_relief")
    if usb_win and br_cfg:
        ux_case = usb_win["center_x"] + pcb_origin[0]
        bw_boot = float(br_cfg["width_mm"])
        y0_boot = round(pcb_origin[1] + H + float(br_cfg["y_start_from_board_back_mm"]), 3)
        z0_boot = float(br_cfg["z_bottom_case_mm"])
        envs = br_cfg.get("test_envelopes_mm") or [[10.0, 5.0], [12.35, 6.50]]
        usb_center_z_case = round(seated_board_top_case + usb["center_height_mm"], 3)
        usb_boot_relief = {
            "x": [round(ux_case - bw_boot / 2.0, 3), round(ux_case + bw_boot / 2.0, 3)],
            "y": [y0_boot, round(outer[3], 3)],
            "width": round(bw_boot, 3),
            "z_bottom_case": round(z0_boot, 3),
            "usb_center_x_case": round(ux_case, 3),
            "usb_center_z_case": usb_center_z_case,
            "test_envelopes_mm": envs,
            "test_y_front_case_mm": float(br_cfg.get("test_y_front_case_mm", 78.25)),
        }
        # ---- ECR-008（2026-12-13，用户目视「留出的空间太多」）：顶盖 USB 槽改两段式 ----
        # 板上方那段（连接器本体所在）不必切穿顶面：改成背面盲坑，只有后壁段（护套所在）贯通。
        #   盲坑顶 = 坐实板顶 + usb_win.z_top（= 本体高 + plug_top_margin_mm）——基准是【坐实】板顶不是 nominal，
        #   因为板实际坐在板托上（7.494 比 nominal 7.60 低 0.106）；用 nominal 会把间隙算大 0.106。
        #   护套必须贯通：大护套顶 z=12.374 距顶面 12.60 只剩 0.226 < min_feature 0.80，封口横梁打不出来。
        z_top_case = round(z["base_height"] + z["top_cover_total"], 3)
        conn_top_case = round(seated_board_top_case + usb_win["connector_h"], 3)
        pocket_top_case = round(seated_board_top_case + usb_win["z_top"], 3)
        pocket_x = [round(plug_channel["x"][0] + pcb_origin[0], 3), round(plug_channel["x"][1] + pcb_origin[0], 3)]
        usb_boot_relief["lid_pocket"] = {
            "x": pocket_x,
            "y": [round(plug_channel["y"][0] + pcb_origin[1], 3), y0_boot],
            "width": plug_channel["width"],
            "z_top_case": pocket_top_case,
            "conn_top_case": conn_top_case,
            "conn_clearance": round(pocket_top_case - conn_top_case, 3),
            "roof_left": round(z_top_case - pocket_top_case, 3),
            "depth_from_lid_bottom": round(pocket_top_case - z["base_height"], 3),
        }
        lp = usb_boot_relief["lid_pocket"]
        # J6a 盲坑必须让开连接器本体：坑顶 − 本体顶 ≥ 配合间隙（变异 J6a：margin 改 0 → 必触发）
        if lp["conn_clearance"] < fdm["fit_clearance_mm"] - 1e-9:
            issues.append(f"J6a 顶盖 USB 盲坑顶 z={lp['z_top_case']:.2f} 距连接器顶 {lp['conn_top_case']:.2f} 只剩 "
                          f"{lp['conn_clearance']:.3f} < 配合间隙 {fdm['fit_clearance_mm']:.2f}（本体顶进顶盖）")
        # J6b 盲坑不能挖穿顶面：剩余顶厚 ≥ min_feature（变异 J6b：margin 改 2.0 → 必触发）
        if lp["roof_left"] < fdm["min_feature_mm"] - 1e-9:
            issues.append(f"J6b 顶盖 USB 盲坑挖到 z={lp['z_top_case']:.2f}，顶面 z={z_top_case:.2f} 只剩 "
                          f"{lp['roof_left']:.3f} < 最小特征 {fdm['min_feature_mm']:.2f}（薄皮/挖穿）")
        # J6c 盲坑段必须有长度（分界点必须在连接器尾端之后），否则两段式退化成全贯通
        if lp["y"][1] - lp["y"][0] < fdm["min_feature_mm"] - 1e-9:
            issues.append(f"J6c 顶盖 USB 盲坑段长 {lp['y'][1] - lp['y'][0]:.3f} < 最小特征 "
                          f"{fdm['min_feature_mm']:.2f}（分界点 {y0_boot:.2f} 太靠前，两段式退化）")
        # J6d 盲坑与护套包络前沿：护套前沿必须落在贯通段内，否则护套会撞盲坑顶
        y_front_boot = float(br_cfg.get("test_y_front_case_mm", 78.25))
        if y_front_boot < y0_boot - 1e-9:
            issues.append(f"J6d 护套前沿 y={y_front_boot:.2f} 早于贯通段起点 {y0_boot:.2f}（护套伸进盲坑段会撞盲坑顶）")
        max_ew = max(e[0] for e in envs)
        max_eh = max(e[1] for e in envs)
        if bw_boot < max_ew + 0.4 - 1e-6:
            issues.append(f"J5 USB 后壁让位宽 {bw_boot:.2f} < 最大护套宽 {max_ew:.2f} + 0.4")
        if z0_boot > usb_center_z_case - max_eh / 2.0 - 0.2 + 1e-6:
            issues.append(f"J5 USB 后壁让位底 z={z0_boot:.2f} 高于最大护套底 {usb_center_z_case - max_eh / 2.0:.2f} - 0.2")
        if y0_boot <= pcb_origin[1] + H + 0.1:
            issues.append(f"J5 USB 后壁让位起始 y={y0_boot:.2f} 侵入 PCB 后边 {pcb_origin[1] + H:.2f}")
        boot_rect = [usb_boot_relief["x"][0], usb_boot_relief["y"][0], usb_boot_relief["x"][1], usb_boot_relief["y"][1]]
        for it in clamps.get("items", []):
            if overlap2d(boot_rect, it["rect_case"]) > 0:
                issues.append(f"J5 USB 后壁让位与压条 {it['edge']} 重叠")
        for it in stops.get("items", []):
            if overlap2d(boot_rect, it["rect_case"]) > 0:
                issues.append(f"J5 USB 后壁让位与侧挡块 {it['edge']} 重叠")

    out = {
        "note": "enclosure_plan.py 规划（mm，EDA 坐标：原点=板左下角，y 向上）。外壳坐标 = EDA 坐标 + pcb_origin。",
        # 【12-07 教训】板框来自 place 文件：误用中间版本 v4（板高 75.4）而非正式 v5b（75.2），外壳宽 0.2mm 全错。
        # 输入路径与板框写进 plan，让「这个数从哪来」可追溯；验收时核对 place 文件版本 = 正式工程
        "inputs": {"place": (inputs or {}).get("place"), "comps": (inputs or {}).get("comps"),
                   "board_mm": [round(W, 3), round(H, 3)]},
        "mount": mount,
        "pcb_rect": [round(v, 3) for v in pcb_rect],
        "clamps": clamps,
        "top_obstacles": [{"d": d, "rect": [round(v, 3) for v in r], "top": h, "src": s} for d, r, h, s in obstacles[:400]],
        "board": {"size": [round(W, 3), round(H, 3)], "thickness": pcb["thickness_mm"],
                  "thickness_total": pcb_t_total,
                  "_thickness_note": "thickness = 板基（EDA 坐标系板顶 0 / 板底 −1.6）；thickness_total = 实测总厚含阻焊（坐实板顶用）"},
        "n_keys": n_keys, "key_axes": axes,
        "key_cap_1u": cap, "key_body": body,
        "keyfield_cap": [round(v, 3) for v in key_cap], "keyfield_body": [round(v, 3) for v in key_body],
        "plate": {"cutout": mx["plate_cutout_mm"], "cutout_model": round(mx["plate_cutout_mm"] + 2 * fdm["hole_comp_mm"], 3),
                  "ledge": mx["plate_thickness_mm"], "relief_size": mx["relief_size_mm"],
                  "cutout_corner_r": 0.5,
                  "keyfield_drop": round(keyfield_drop, 3),
                  "keyfield_drop_rect": key_drop_rect,
                  "keyfield_drop_rect_case": key_drop_rect_case,
                  "key_plate_top_case": key_plate_top_case,
                  "key_relief_top_case": key_relief_top_case,
                  "seated_plate_to_board_mm": seated_plate_to_board},
        "z": z,
        "lcd": {"body": [round(v, 3) for v in lcd_bb] if lcd_bb else None,
                "window": [round(v, 3) for v in lcd_win] if lcd_win else None,
                "aa": [round(v, 3) for v in lcd_aa] if lcd_aa else None,
                "orient": orient if l is not None else None,
                "fpc": lcd_fpc, "thickness": lcd["thickness_mm"], "fit": lcd_fit if lcd_bb else None},
        "usb": usb_win, "usb_body": [round(v, 3) for v in usb_bb] if usb_bb else None,
        "usb_boot_relief": usb_boot_relief,
        "outer": {**outer_d,
                  "wall": wall, "pcb_origin": [round(v, 3) for v in pcb_origin],
                  "cavity": [round(v, 3) for v in cavity], "pcb_fit": fit, "min_feature": fdm["min_feature_mm"],
                  # 【12-08 v3】沿内壁的 PCB 卡槽取消：v1/v2 的卡槽上不封口、只托不卡；v3 = 板托托底 + 刚性侧挡块框住 x/y（pcb_stop）+ 顶盖压条压顶。
                  # 侧挡块从内壁伸到板边、穿过卡槽所在位置。设 true 可恢复旧几何（enclosure_build.build_base 消费）
                  "slot": False,
                  "_slot_note": "v1/v2 遗留：槽深 1.0、槽高 = 板厚 + fit、上不封口 → 板只被托住，什么都卡不住（用户看 v2 实物：『只垫起来了』）。v3 取消"},
        "plug_channel": plug_channel,
        "edge_margin": {k: round(v, 3) for k, v in em.items()},
        "supports": supports, "below_pts": below_pts,
        "boss_vs_pcb": {"pcb_rect_case": [round(v, 3) for v in pcb_c], "boss_r": lm["screw"]["boss_od"] / 2, "hits": boss_hits},
        "clamp_check": {"problems": clamp_hits, "min_count": lm.get("pcb_clamp", {}).get("min_count", 2)},
        "stops": stops,
        "stop_check": {"problems": stop_hits, "want": lm.get("pcb_stop", {}).get("n", {})},
        "relief_zones": [{"part": rz["part"], "rect": [round(rz["rect"][0] + pcb_origin[0], 3), round(rz["rect"][1] + pcb_origin[1], 3),
                                                      round(rz["rect"][2] + pcb_origin[0], 3), round(rz["rect"][3] + pcb_origin[1], 3)],
                          "depth": rz["depth"], "floor_z": round(rz["floor_eda"] + z["eda_to_case"], 3)} for rz in relief_zones],
        "issues": issues,
    }
    return out, issues


def check_boss_vs_pcb(screws, pcb_rect, boss_od, issues):
    """断言 P1/P2（独立函数，变异直接喂）：
    P1 每根柱的 Ø boss_od 外接方 ∩ PCB 板矩形 = 0（口径保守：外接方不碰板 ⇒ 圆柱更不碰；柱含贴壁桥、筋都从柱心长出）。
    P2 柱心不在板投影内。返回命中列表 [{"i", "xy", "overlap_mm2"}]。"""
    br = boss_od / 2
    hits = []
    for i, s in enumerate(screws):
        box = [s["x"] - br, s["y"] - br, s["x"] + br, s["y"] + br]
        a = overlap2d(box, pcb_rect)
        if a > 0:
            hits.append({"i": i, "xy": [s["x"], s["y"]], "overlap_mm2": round(a, 3)})
    if hits:
        issues.append(f"P1 {len(hits)} 根螺柱贯穿 PCB 本体（外接方口径）：{[(h['i'], h['xy'], h['overlap_mm2']) for h in hits]}")
    in_board = [i for i, s in enumerate(screws)
                if pcb_rect[0] <= s["x"] <= pcb_rect[2] and pcb_rect[1] <= s["y"] <= pcb_rect[3]]
    if in_board:
        issues.append(f"P2 螺柱轴心落在 PCB 投影内：{in_board}")
    return hits


def check_clamps(items, pcb_rect, min_count, issues):
    """断言 P3（独立函数，变异直接喂）：
    P3 压条数 ≥ min_count（板只被托住没被压住 → 上翻/翘动）；
    P3b 至少压两条**相邻**板边（两条对边只能限制一个方向，板绕平行于它们的轴仍能翘；一条边更不行）；
    P3c 每条压条 ≥ 95% 面积落在板上（真压到板）；P3d 压条两两不重叠。返回问题列表。"""
    bad = []
    if len(items) < min_count:
        issues.append(f"P3 压条只有 {len(items)} 条 < {min_count}：板只被托住没被压住，上翻/翘动"); bad.append("P3")
    edges = sorted({c["edge"] for c in items})
    opp = {frozenset(("left", "right")), frozenset(("front", "back"))}
    adjacent = any(frozenset((edges[i], edges[j])) not in opp
                   for i in range(len(edges)) for j in range(i + 1, len(edges)))
    if items and not adjacent:
        issues.append(f"P3b 压条 {edges} 没有压在两条相邻板边上（只有一条边或只有两条对边）：板仍能翘，至少压两条相邻边"); bad.append("P3b")
    for i, c in enumerate(items):
        r_ = c["rect"]
        frac = overlap2d(r_, pcb_rect) / max((r_[2] - r_[0]) * (r_[3] - r_[1]), 1e-9)
        if frac < 0.95:
            issues.append(f"P3c 压条 {i} 只有 {frac:.0%} 落在板上"); bad.append("P3c")
        for j in range(i + 1, len(items)):
            if overlap2d(r_, items[j]["rect"]) > 0:
                issues.append(f"P3d 压条 {i}/{j} 相互重叠"); bad.append("P3d")
    return bad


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


def plan_mount(axes, key_cap, lcd_win, usb_bb, plug_channel, outer, cap, fdm, lm, mx, em, issues, tall_rects=(),
               pcb_rect=None, W=None, H=None):
    """顶盖固定点。在 EDA 坐标里算（外壳框 outer 原点 = EDA 原点，pcb_origin 已含在 outer 里），输出外壳坐标。
    柱只能放在 **PCB 本体之外**（板在柱的 z 区间内：板底 z=5.6、板顶 7.4，柱从地板顶 2.0 长到壁顶 9.1）。
    【12-08 教训】v1 右区 3 柱全在板投影里、全部贯穿 PCB：forbid 只有键帽/屏窗/USB/高件坑，没有板。
    现在：板矩形是 forbid 的第一项；左右留边里贴内壁各放柱；还需要更多柱时只在板外环带（留边/前后边）找。
    卡扣：用户 2026-12-07 改为『扩大外壳』，不再做卡扣（左侧内壁到轴体 1.40 放不下 2.0 厚悬臂，已算过）。
    """
    ox, oy = outer["pcb_origin"]
    ow, oh = outer["size"]
    wall = fdm["wall_mm"]
    mf = fdm["min_feature_mm"]
    sc = lm["screw"]

    def to_case(b):
        return [b[0] + ox, b[1] + oy, b[2] + ox, b[3] + oy]
    key_cap_c = to_case(key_cap)
    forbid = [key_cap_c, to_case(lcd_win), to_case(usb_bb),
              [plug_channel["x"][0] + ox, usb_bb[1] + oy, plug_channel["x"][1] + ox, oh + 1]]
    forbid += [to_case(r) for r in tall_rects]            # 高件让位坑（ESP32）：顶盖在此是空的，不能放柱
    # PCB 本体：板贯穿柱的整个 z 区间 → 柱（含 pad 凸台）必须整体在板外。板矩形按 fit 外扩，柱也不许顶死板边
    pcb_c = to_case(pcb_rect) if pcb_rect else None
    if pcb_c:
        forbid.append([pcb_c[0] - fdm["fit_clearance_mm"], pcb_c[1] - fdm["fit_clearance_mm"],
                       pcb_c[2] + fdm["fit_clearance_mm"], pcb_c[3] + fdm["fit_clearance_mm"]])

    # 左右留边柱：x 贴内壁。左留边 2 根（y = 首行/末行轴心）；右留边（用户 2026-12-08 方案 A）= 其余全部，
    # 沿 y 均布、含两端。留边宽 7.6 只容得下 Ø boss_od 柱身（Ø pad_od 凸台是顶盖沉头处的选点口径，
    # 顶盖整块厚不建凸台实体，所以留边柱按 boss_od 核对间距与边界，不走 circle_ok）。
    left, right = [], []
    strip = None
    ys = sorted({round(v[1], 3) for v in axes.values()})
    n_left = 2 if em["left"] > fdm["fit_clearance_mm"] + 1e-9 else 0
    n_right_fixed = max(sc["n"] - n_left, 0) if em.get("right", 0) > fdm["fit_clearance_mm"] + 1e-9 else 0
    r_b = sc["boss_od"] / 2
    if n_left:
        cx = wall + r_b
        # 左端整条加厚（x 从内壁到键帽左缘），代替 Ø9 圆凸台：留边里没有键孔，条状更简单且不碰键帽
        strip = {"x0": wall, "x1": round(key_cap_c[0], 3), "t": sc["pad_t"]}
        y_lo, y_hi = ys[0] + oy, ys[-1] + oy
        for cy in (y_lo, y_hi):
            if cx + r_b > key_cap_c[0] + 1e-9:
                issues.append(f"V2 左柱右缘 {cx + r_b:.2f} 越过键帽外廓左缘 {key_cap_c[0]:.2f}")
            if cx - r_b < wall - 1e-9:
                issues.append("V2 左柱伸出内壁")
            left.append({"x": round(cx, 3), "y": round(cy, 3)})
    if n_right_fixed:
        cx = ow - wall - r_b
        y_lo, y_hi = ys[0] + oy, ys[-1] + oy
        # n 根沿 [y_lo, y_hi] 均布（两端都放）；间距不足时 U4 报
        pts = [y_lo + (y_hi - y_lo) * i / max(n_right_fixed - 1, 1) for i in range(n_right_fixed)]
        for cy in pts:
            if cx + r_b > ow - wall + 1e-9:
                issues.append("V3 右柱伸出内壁")
            if pcb_c and cx - r_b - pcb_c[2] < mf - 1e-9:
                issues.append(f"V3b 右柱左缘 {cx - r_b:.2f} 到 PCB 右边 {pcb_c[2]:.2f} 的缝 {cx - r_b - pcb_c[2]:.2f} < 最小特征 {mf:.2f}（留边 {em['right']:.2f} 不够：需 ≥ boss_od + min_feature = {sc['boss_od'] + mf:.2f}）")
            right.append({"x": round(cx, 3), "y": round(cy, 3)})
        for i in range(len(pts)):
            for j in range(i + 1, len(pts)):
                d = abs(pts[i] - pts[j])
                if d < sc["boss_od"] + mf - 1e-9:
                    issues.append(f"U4 右留边 {n_right_fixed} 根柱间距 {d:.2f} < boss_od + min_feature {sc['boss_od'] + mf:.2f}（柱子粘成一坨）")

    pad_r = sc["pad_od"] / 2

    def circle_ok(cx, cy):
        if min(cx - pad_r - wall, ow - wall - cx - pad_r, cy - pad_r - wall, oh - wall - cy - pad_r) < mf:
            return False
        c = [cx - pad_r, cy - pad_r, cx + pad_r, cy + pad_r]
        return all(gap(c, fb) >= mf for fb in forbid)

    # 留边里已放的柱优先；还差 n_right 根 → 只在板外环带找（forbid 已含板矩形，候选点天然在板外）
    step = 0.5
    cand = [(round(x * step, 2), round(y * step, 2))
            for x in range(int(wall / step), int(ow / step) + 1)
            for y in range(int(wall / step), int(oh / step) + 1)
            if circle_ok(x * step, y * step)]
    chosen = []
    fixed = left + right
    n_right = max(sc["n"] - len(fixed), 0)
    if cand and n_right > 0:
        first = max(cand, key=lambda c: min(c[0] - wall, ow - wall - c[0]) + min(c[1] - wall, oh - wall - c[1]))
        chosen = [first]
        min_d = sc["pad_od"] + mf
        while len(chosen) < n_right:
            far = [c for c in cand
                   if all(math.hypot(c[0] - s[0], c[1] - s[1]) >= min_d for s in chosen + fixed)]
            if not far:
                break
            chosen.append(max(far, key=lambda c: min(math.hypot(c[0] - s[0], c[1] - s[1]) for s in chosen + fixed)))
    if len(chosen) < max(n_right, 0):
        issues.append(f"U 板外环带放不下 {n_right} 个 Ø{sc['pad_od']} 螺柱凸台（只找到 {len(chosen)}）")
    allpts = fixed + [{"x": c[0], "y": c[1]} for c in chosen]
    for i in range(len(allpts)):
        for j in range(i + 1, len(allpts)):
            d = math.hypot(allpts[i]["x"] - allpts[j]["x"], allpts[i]["y"] - allpts[j]["y"])
            if d < sc["pad_od"] + mf:
                issues.append(f"U2 螺柱凸台 {i}/{j} 间距 {d:.2f} < {sc['pad_od'] + mf}")
    return {"screws": [{"x": p["x"], "y": p["y"]} for p in allpts],
            "left_screws": left, "right_screws": [{"x": round(c[0], 3), "y": round(c[1], 3)} for c in chosen],
            "edge_screws_right": right,
            "screw_pad_od": sc["pad_od"], "screw_pad_t": sc["pad_t"],
            "screw": {k: sc[k] for k in ("boss_od", "pilot_d", "thru_d", "cb_d", "cb_depth")},
            "forbid": {"key_cap": [round(v, 3) for v in forbid[0]], "lcd_window": [round(v, 3) for v in forbid[1]],
                       "usb": [round(v, 3) for v in forbid[2]],
                       "plug_channel": [round(v, 3) for v in forbid[3][:3]] + [round(oh, 3)],
                       "pcb": [round(v, 3) for v in pcb_c] if pcb_c else None},
            "n_candidates": len(cand), "edge_margin": em, "left_strip": strip,
            "coords": "外壳坐标（原点 = 外壳左下角）"}


def plan_clamps(W, H, obstacles, lid_holes, mx, fdm, lm, z, pcb_t, pcb_origin, issues, extra_blockers=()):
    """顶盖压条：沿板边顶面「无器件带」放矩形压条，板被夹在板托（托底）与压条（压顶）之间。

    做法：四条边各取一条「离板边 edge_inset、宽 width」的带，沿边以 0.1 mm 栅格扫，找出既不碰板上顶面东西、
    又落在顶盖实心区的连续空段；每条边取最长的一段（≥ min_len 才要），两端再各退 fit 不贴死器件。
    各边按候选长度**降序**依次放，放一条就把它（外扩 fit）加进禁区让后面的边重扫 → 角落归长压条，
    压条两两不可能重叠（【12-08】首版四边各取各的最长段，合成板右带/前带在板角重叠，被变异抓出）。
      板上顶面要避开的（obstacles）：器件本体 body + 金属焊盘（top_obstacles()）
      顶盖要是实心的（lid_holes）：键帽外廓（含全部键孔让位坑）、屏窗、USB 本体与贯通槽、高件让位坑
    左边通常被键孔让位坑占满（取不到）；右 + 前（或后）两条成对角即可限制板的 x/y/z。
    z：压条顶 = 顶盖背面（让位坑底）；压条底 = 坐实板顶 + gap。坐实板顶 = 板托顶 + 板厚 = 板底 − fit + 板厚。
    返回 {"items": [{edge, rect(EDA), rect_case, len, z_bottom_case, z_top_case}], "z": {...}, "bands": {...}}
    """
    cl = lm["pcb_clamp"]
    w, ins, min_len, gp = cl["width_mm"], cl["edge_inset_mm"], cl["min_len_mm"], cl["gap_to_board_mm"]
    fit, mf = fdm["fit_clearance_mm"], fdm["min_feature_mm"]
    if w < 2 * mf - 1e-9:
        issues.append(f"P4 压条宽 {w:.2f} < 2×最小特征 {2 * mf:.2f}（FDM 打不实）")
    if ins < fit - 1e-9:
        issues.append(f"P4b 压条离板边 {ins:.2f} < 配合间隙 {fit:.2f}（压到板边毛刺/倒角）")
    z_lid_bot = z["relief_floor"] + z["eda_to_case"]                     # 顶盖背面（外壳 z）
    seated_top = (z["pcb_bottom"] + z["eda_to_case"]) - fit + pcb_t       # 坐实板顶（外壳 z）
    z_bot = round(seated_top + gp, 3)
    h = round(z_lid_bot - z_bot, 3)
    if h < 2 * mf - 1e-9:
        issues.append(f"P4c 压条高 {h:.2f} < 2×最小特征 {2 * mf:.2f}（薄片，一压就断）")
    base_blockers = [o[1] for o in obstacles] + [list(r) for r in lid_holes] + [list(r) for r in extra_blockers]
    ox, oy = pcb_origin
    res = 0.1

    def band_of(edge):
        # 带的范围：沿边方向覆盖整条板边（0..L），垂直边方向 = [ins, ins + w]（从板边往板内量）
        if edge == "right":
            return (W - ins - w, 0.0, W - ins, H), H
        if edge == "left":
            return (ins, 0.0, ins + w, H), H
        if edge == "front":
            return (0.0, ins, W, ins + w), W
        return (0.0, H - ins - w, W, H - ins), W

    def _len(rect, edge):
        return (rect[3] - rect[1]) if edge in ("right", "left") else (rect[2] - rect[0])

    def best_run(edge, blockers):
        """这条带上最长的可用段 → rect(EDA)；没有 ≥ min_len 的返回 None。bands 诊断用 diag[edge] 回传。"""
        band, L = band_of(edge)
        vert = edge in ("right", "left")
        m = int(round(L / res))
        free = bytearray([1]) * m
        for i in range(m):
            a, b = i * res, (i + 1) * res
            cell = [band[0], a, band[2], b] if vert else [a, band[1], b, band[3]]
            if a < ins or b > L - ins:                                   # 压条不越过板角的 ins 区
                free[i] = 0
                continue
            for r in blockers:
                if overlap2d(cell, r) > 0:
                    free[i] = 0
                    break
        runs, s = [], None
        for i, f in enumerate(free):
            if f and s is None:
                s = i
            if (not f) and s is not None:
                runs.append((s, i)); s = None
        if s is not None:
            runs.append((s, m))
        cands = [(a, b) for a, b in runs if (b - a) * res - 2 * fit >= min_len]
        diag[edge] = [{"from": round(a * res, 3), "to": round(b * res, 3), "len": round((b - a) * res, 3),
                       "long_enough": (b - a) * res - 2 * fit >= min_len} for a, b in runs]
        if not cands:
            return None
        a, b = max(cands, key=lambda t: t[1] - t[0])
        a2, b2 = a * res, b * res
        if a2 > ins + 1e-9:                               # 段两端不是板角 → 与最近障碍之间留 fit
            a2 += fit
        if b2 < L - ins - 1e-9:
            b2 -= fit
        if (b2 - a2) < min_len:
            return None
        rect = [band[0], a2, band[2], b2] if vert else [a2, band[1], b2, band[3]]
        return [round(v, 3) for v in rect]

    # 第一轮：每条边在「只有板上东西」的禁区下各算一次最长段；按长度降序放，放一条就把它的矩形（外扩 fit）
    # 加进禁区重扫后面的边——角落归长压条，后面的边要么缩短要么放弃
    diag, first = {}, {}
    for edge in ("right", "front", "back", "left"):
        first[edge] = best_run(edge, base_blockers)
    order = sorted((e for e in first if first[e]), key=lambda e: -_len(first[e], e))
    items, placed = [], []
    for edge in order:
        rect = best_run(edge, base_blockers + placed)
        if rect is None:
            continue
        placed.append([rect[0] - fit, rect[1] - fit, rect[2] + fit, rect[3] + fit])
        items.append({"edge": edge, "rect": rect,
                      "rect_case": [round(v + d, 3) for v, d in zip(rect, (ox, oy, ox, oy))],
                      "len": round(_len(rect, edge), 3), "width": w})
    # 输出顺序固定 right → front → back → left（不随长度变），消费方好对照；没放进去的边 diag 保留第一轮结果
    rank = {e: i for i, e in enumerate(("right", "front", "back", "left"))}
    items.sort(key=lambda it: rank[it["edge"]])
    return {"items": items, "n": len(items), "width": w, "edge_inset": ins, "min_len": min_len, "gap_to_board": gp,
            "z": {"top_case": round(z_lid_bot, 3), "bottom_case": z_bot, "height": h, "seated_board_top_case": round(seated_top, 3),
                  "pcb_thickness_used": round(pcb_t, 3), "seated_board_bottom_case": round(seated_top - pcb_t, 3)},
            "bands": diag,
            "coords": "rect = EDA 坐标（原点=板左下角）；rect_case = 外壳坐标；z = 外壳坐标"}




def plan_stops(W, H, clamps, fdm, lm, z, pcb_t, pcb_origin, outer, mount, usb, issues):
    """底壳刚性侧挡块（用户 2026-12-08 定：『底壳固定、上壳压电路板』；弹性挡块 pcb_latch 已被可行性探针证伪，见 stackup）。

    分工：底壳 = 托（板托）+ 框（本函数的侧挡块，定位 x/y）；上壳 = 压（压条压顶）。
    侧挡块 = 刚性凸台，从内壁伸到板边 + fit，z 盖住板厚；无弹性件、可打印。
      左右侧挡：x 从内壁 cx0/cx1 到板边 ∓ fit（跨整个留边，穿过 5 根柱身——柱就是它的根）；沿 y 取 n 段，避开柱身圆柱面与桥
      后挡：y 从后内壁 cy1 向前凸出（留边 − fit），顶住板后边；沿 x 取 n 段，避开 USB 开口 keepout
      前边：前留边 0.2 = fit，前内壁天然限位，不做挡块
    断言 check_stops（独立函数，变异直接喂）：N1 数量 = 登记；N2 挡块贴板面到板边 = fit（±0.01）；N3 挡块 ∩ 压条投影 = 0（z 上限 = 板顶，仍要求 xy 不叠，防 z 登记漂移）；
    N4 后挡不堵 USB 开口（含 usb_wall_keep）；N5 左右后三向都有（板不能平移）；N6 挡块长 ∈ [min_len, max_len]；N7 挡块不碰板托（板托在板内，天然不碰；显式断言防漂移）。
    """
    st = lm["pcb_stop"]
    fit, mf = fdm["fit_clearance_mm"], fdm["min_feature_mm"]
    n, min_l, max_l = st["n"], st["min_len_mm"], st["max_len_mm"]
    ox, oy = pcb_origin
    cx0, cy0, cx1, cy1 = outer["cavity"]
    seated_bot = (z["pcb_bottom"] + z["eda_to_case"]) - fit
    seated_top = seated_bot + pcb_t
    floor_t = z["case_floor_t"]
    below = st["stop_below_mm"]
    bosses = [(s["x"], s["y"]) for s in mount.get("screws", [])]
    boss_r = mount["screw"]["boss_od"] / 2
    # 可打印性
    if cy1 - (oy + H) - fit < mf - 1e-9:
        issues.append(f"N0 后挡块凸出高 {cy1 - (oy + H) - fit:.2f} < min_feature {mf}（壁肋打不实）")
    # z：左右从地板起（穿柱身、柱为根）；后挡也从地板起（与后壁一体）
    z_lo = floor_t if st.get("edge_stop_from_floor", True) else round(seated_bot - below, 3)
    z_hi = seated_top
    items = []

    # ---- 左右侧挡：沿 y 找不碰柱身（外接方 + mf）的区间，取 n 段 ----
    def runs_along(lo, hi, blocked):
        """[lo,hi] 里去掉 blocked 区间后的自由区间列表。"""
        free, cur = [], [lo, hi]
        for b0, b1 in sorted(blocked):
            if b1 <= cur[0] or b0 >= cur[1]:
                continue
            if b0 > cur[0]:
                free.append([cur[0], b0])
            cur = [max(cur[0], b1), cur[1]]
        if cur[1] - cur[0] > 1e-9:
            free.append(cur)
        return free

    for edge in ("left", "right"):
        want = n.get(edge, 0)
        blocked = [[sy - boss_r - mf, sy + boss_r + mf] for sx, sy in bosses
                   if (edge == "left" and sx < ox) or (edge == "right" and sx > ox + W)]
        # 前后各让 mf 给圆角/壁
        free = [r for r in runs_along(oy - fit + mf, oy + H + fit - mf, blocked) if r[1] - r[0] >= min_l]
        if not free:
            issues.append(f"N1 {edge} 边找不到 ≥{min_l} 的放挡块区间（柱身/圆角占满）"); continue
        # 【12-08 纠错】首版把 want 个全塞进最长段：右 2 段各 10.088 中间只隔 0.53 —— FDM 会粘成一块，等于 1 个挡块。
        # 改：每段最多放 (段长 + 2mf) // (max_len + 2mf) 个（按满长算，保证段内相邻挡块间隔 ≥ 2mf），不够的分散到别的段
        free.sort(key=lambda r: r[1] - r[0], reverse=True)
        plan_alloc, left = [], want
        for r in free:
            cap = max(1, int((r[1] - r[0] + 2 * mf) // (max_l + 2 * mf)))
            take = min(cap, left)
            if take > 0:
                plan_alloc.append((r, take)); left -= take
            if left <= 0:
                break
        if left > 0:
            room = free[0][1] - free[0][0]
            issues.append(f"N1 {edge} 边可用段 {[round(r[1]-r[0],1) for r in free]} 放不下 {want} 个 ≥{min_l} 的挡块"); continue
        x0, x1 = (cx0, ox - fit) if edge == "left" else (ox + W + fit, cx1)
        i = 0
        for (f0, f1), take in plan_alloc:
            room = f1 - f0
            # 段内：两端与块间各留 ≥ 2mf；seg = min(max_l, (room − (take+1)·2mf)/take)，保证 N8（间隔 ≥ 2mf）不报
            seg = round(min(max_l, (room - (take + 1) * 2 * mf) / take), 3)
            gap = round((room - take * seg) / (take + 1), 3)
            for k in range(take):
                y0 = round(f0 + gap * (k + 1) + seg * k, 3)
                items.append({"edge": edge, "i": i, "rect_case": [round(x0, 3), y0, round(x1, 3), round(y0 + seg, 3)], "len": seg,
                              "z": [z_lo, round(z_hi, 3)], "dir": "x" if edge == "left" else "-x", "band": [round(f0, 3), round(f1, 3)]})
                i += 1

    # ---- 后挡：从后内壁 cy1 向前凸出，沿 x 避开 USB 开口 keepout ----
    want = n.get("back", 0)
    ux = usb["center_x"] + ox
    keep = st.get("usb_wall_keep_mm", mf)
    usb_k = [ux - usb["width"] / 2 - keep, ux + usb["width"] / 2 + keep]
    # 也避开左右侧挡块（它们贴到内壁，后挡与左右挡在角落相交是允许的——都是底壳料；但 USB 开口必须避）
    free = [r for r in runs_along(cx0 + mf, cx1 - mf, [usb_k]) if r[1] - r[0] >= min_l]
    if not free:
        issues.append(f"N1 后边找不到 ≥{min_l} 的放挡块区间（USB 开口占满）")
    else:
        # 按可用段长度比例分配 want 个：至少 1 个在最长段；其余放到够长的段
        free.sort(key=lambda r: r[1] - r[0], reverse=True)
        placed, left = [], want
        for k, r in enumerate(free):
            take = min(left, max(1, int((r[1] - r[0] + 2 * mf) // (min_l + 2 * mf))) if k == 0 else max(0, int((r[1] - r[0] + 2 * mf) // (min_l + 2 * mf))))
            take = min(take, left)
            if take <= 0:
                continue
            room = r[1] - r[0]
            seg = round(min(max_l, (room - (take - 1) * 2 * mf) / take), 3)
            gap = round((room - take * seg) / (take + 1), 3)
            for i in range(take):
                x0 = round(r[0] + gap * (i + 1) + seg * i, 3)
                placed.append({"edge": "back", "i": len(placed), "rect_case": [x0, round(oy + H + fit, 3), round(x0 + seg, 3), cy1],
                               "len": seg, "z": [z_lo, round(z_hi, 3)], "dir": "-y"})
            left -= take
            if left <= 0:
                break
        if left > 0:
            issues.append(f"N1 后边放不下 {want} 个挡块（USB 开口 keepout 切断后只剩 {want - left} 个位置）")
        items += placed
    return {"items": items, "n": len(items), "want": dict(n),
            "z": {"bottom": z_lo, "top": round(z_hi, 3), "seated_board_top": round(seated_top, 3), "seated_board_bottom": round(seated_bot, 3)},
            "fit": fit, "usb_keepout_x": [round(v, 3) for v in usb_k], "back_stop_depth": round(cy1 - (oy + H + fit), 3),
            "coords": "_case = 外壳坐标（mm）"}


def check_stops(items, W, H, pcb_origin, outer, clamps, usb, st, fit, mf, issues):
    """断言 N（独立于 plan_stops 的选点；变异直接喂）。"""
    ox, oy = pcb_origin
    cx0, cy0, cx1, cy1 = outer["cavity"]
    min_l, max_l = st["min_len_mm"], st["max_len_mm"]
    cnt, bad = {}, []
    for it in items:
        e = it["edge"]; cnt[e] = cnt.get(e, 0) + 1
        r = it["rect_case"]
        L = r[3] - r[1] if e in ("left", "right") else r[2] - r[0]
        # N2 贴板面：left → r[2] = ox − fit；right → r[0] = ox + W + fit；back → r[1] = oy + H + fit
        face = {"left": r[2] - (ox - fit), "right": r[0] - (ox + W + fit), "back": r[1] - (oy + H + fit)}[e]
        if abs(face) > 0.01:
            issues.append(f"N2 {e}#{it['i']} 挡块贴板面偏离板边+fit {face:+.3f}（不是 fit {fit}）"); bad.append("N2")
        if not (min_l - 1e-6 <= L <= max_l + 1e-6):
            issues.append(f"N6 {e}#{it['i']} 挡块长 {L:.2f} ∉ [{min_l}, {max_l}]"); bad.append("N6")
        # N3 ∩ 压条投影 = 0
        for c in clamps:
            if overlap2d(r, c) > 1e-9:
                issues.append(f"N3 {e}#{it['i']} 挡块与压条投影重叠"); bad.append("N3")
        # N4 后挡不堵 USB 开口
        if e == "back":
            ux = usb["center_x"] + ox; keep = st.get("usb_wall_keep_mm", 0.8)
            if overlap2d(r, [ux - usb["width"] / 2 - keep, cy1 - 5, ux + usb["width"] / 2 + keep, cy1]) > 1e-9:
                issues.append(f"N4 后挡 #{it['i']} 伸进 USB 开口 keepout"); bad.append("N4")
        # N7 板托在板内，挡块在板外：显式断言防漂移（挡块伸到板上就会压到板边器件）
        if overlap2d(r, [ox, oy, ox + W, oy + H]) > 1e-9:
            issues.append(f"N7 {e}#{it['i']} 挡块伸进板投影（应在板边外侧）"); bad.append("N7")
    for e, k in st["n"].items():
        if cnt.get(e, 0) != k:
            issues.append(f"N1 {e} 边挡块 {cnt.get(e, 0)} 个 ≠ 登记 {k}"); bad.append("N1")
    if not (cnt.get("left") and cnt.get("right") and cnt.get("back")):
        issues.append(f"N5 挡块没有覆盖 左/右/后 三向 {cnt}（板能平移）"); bad.append("N5")
    # N8 同边相邻挡块间隔 ≥ 2×min_feature（间隔太小 FDM 粘成一块，等于 1 个挡块；12-08 右边 0.53 的教训）
    for e in ("left", "right", "back"):
        rs = sorted([it["rect_case"] for it in items if it["edge"] == e], key=lambda r: r[1] if e != "back" else r[0])
        for a, b in zip(rs, rs[1:]):
            g = (b[0] - a[2]) if e == "back" else (b[1] - a[3])
            if 0 < g < 2 * mf - 1e-9:
                issues.append(f"N8 {e} 边相邻挡块间隔 {g:.2f} < 2×min_feature {2*mf:.2f}（会粘成一块）"); bad.append("N8")
    return bad

def main(argv=None):
    ap = argparse.ArgumentParser(description="外壳规划：从 PCB 读数推导外壳参数并断言")
    ap.add_argument("--place", help="pcb_layout.py 输出（取板框）")
    ap.add_argument("--comps", help="read_pcb.py 输出（取轴心/屏/USB 实际读数）")
    ap.add_argument("--out", help="输出 enclosure_plan.json")
    ap.add_argument("--bodies", default=str(BODIES), help="data/footprint_bodies.json（器件本体，压条规划用）")
    ap.add_argument("--route", default=None, help="pcb_route.py 输出（取过孔位置，压条避开；不给则不避）")
    ap.add_argument("--selftest", action="store_true")
    ns = ap.parse_args(argv)
    ms = load(DATA)
    if ns.selftest:
        return selftest(ms)
    if not (ns.place and ns.comps and ns.out):
        ap.error("需要 --place --comps --out，或 --selftest")
    place, comps = load(ns.place), comps_index(load(ns.comps))
    bodies_doc = load(ns.bodies) if ns.bodies and Path(ns.bodies).exists() else {}
    via_list = load(ns.route).get("vias", []) if ns.route else None
    out, issues = plan(place, comps, ms, inputs={"place": ns.place, "comps": ns.comps, "route": ns.route},
                       bodies_doc=bodies_doc, via_list=via_list)
    out["inputs"]["bodies"] = ns.bodies
    out["inputs"]["n_vias"] = len(via_list) if via_list is not None else None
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
    print("外壳规划：%d 键，外形 %.1f×%.1f，顶盖总厚 %.2f（台阶 %.1f + 让位 %.2f），螺柱 %d，压条 %d，issues=%d → %s" % (
        out["n_keys"], out["outer"]["size"][0], out["outer"]["size"][1],
        out["z"]["top_cover_total"], out["plate"]["ledge"], out["z"]["top_cover_relief_depth"],
        len(out["mount"]["screws"]), out["clamps"]["n"], len(issues), ns.out))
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
           "C_b": False, "R": False, "U": False, "V": False, "V2": False, "Y": False, "X": False,
           "Z2a": False, "Z2b": False, "Z2c": False, "W2": False,
           # 12-08 方案 A 新增（v1 缺陷：右 3 柱穿板 + 板只托不压）
           "U4": False, "P1": False, "P2": False, "P1_pass": False, "V_right": False, "V3b": False,
           "P3": False, "P3b": False, "P3c": False, "P3d": False, "P4": False, "P4b": False, "P4c": False,
           "clamp_hit_component": False, "clamp_pass": False, "pad_poly": False}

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
    # 变异 R2（#44-5 泛化断言 R）：非 U1 器件换 SOT-223（1.80 > relief_floor 1.70）→ 必须自动检出 U2 让位坑
    c_u2 = copy.deepcopy(comps)
    c_u2["U2"] = {"d": "U2", "x": 121.0 / MIL, "y": 22.0 / MIL, "rot": 0, "fp": "SOT-223-3_L6.5-W3.4-P2.30-LS7.0-BR",
                  "pads": [{"n": "1", "x": 121.0 / MIL, "y": 22.0 / MIL, "pad": ["RECT", 98.4, 43.3, 0], "met": True}]}
    p_u2, _ = plan(place, c_u2, ms)
    rz_parts = {rz["part"]: rz["depth"] for rz in p_u2["relief_zones"]}
    res["R2_sot223"] = ("U2" in rz_parts) and abs(rz_parts["U2"] - 0.3) < 0.02
    # 变异 U：【复现 v1 真实故障场景】右留边退回 0.2（柱没法贴右壁）→ 3 根要进板外环带贪心；环带只有前/后 0.2 宽、
    # 左留边已被 2 柱占满，Ø9 凸台 + 两侧 0.8 放不下 → U。v1 在这个场景下把柱放进了板投影里（穿板）；
    # 现在板是 forbid，贪心找不到就报 U 而不是穿板
    m12 = copy.deepcopy(ms); m12["fdm"]["edge_margin_mm"]["right"] = 0.2
    i13 = plan(place, comps, m12)[1]; res["U"] = any(s.startswith("U ") for s in i13)
    # 变异 U4：右留边 7.6 里要放 38 根（n=40）→ 间距 1.54 < boss_od+min_feature 6.0 → U4（柱粘成一坨）。
    # 注：旧变异 n=40 曾归 U；现在留边固定柱走 U4，U 只管贪心环带
    m12b = copy.deepcopy(ms); m12b["lid_mount"]["screw"]["n"] = 40
    i13b = plan(place, comps, m12b)[1]; res["U4"] = any(s.startswith("U4") for s in i13b)
    # 变异 P1/P2：【复现 v1 缺陷】直接把 v1 的 3 根右柱坐标（外壳系 128.5,25.0 / 178.5,65.0 / 158.0,7.5）喂给独立断言
    # 板矩形（外壳系）= [9.6, 2.2, 183.6, 77.4]。外接方口径：R1 35.97→方 27.04 mm²、R3 轴心在板外但外接方入板 → 都要抓到
    v1_screws = [{"x": 128.5, "y": 25.0}, {"x": 178.5, "y": 65.0}, {"x": 158.0, "y": 7.5},
                 {"x": 4.6, "y": 11.214}, {"x": 4.6, "y": 68.365}]
    iss_p = []; hits_p = check_boss_vs_pcb(v1_screws, [9.6, 2.2, 183.6, 77.4], 5.2, iss_p)
    res["P1"] = any(s.startswith("P1 ") for s in iss_p) and {h["i"] for h in hits_p} == {0, 1, 2}
    res["P2"] = any(s.startswith("P2 ") for s in iss_p)
    # 正例对照：当前真实柱位喂进去必须 0 命中（否则断言恒真）
    iss_ok = []; good_p, _ = plan(place, comps, ms)
    hits_ok = check_boss_vs_pcb(good_p["mount"]["screws"], good_p["boss_vs_pcb"]["pcb_rect_case"],
                                ms["lid_mount"]["screw"]["boss_od"], iss_ok)
    res["P1_pass"] = (not hits_ok) and (not iss_ok)
    # 变异 V（左留边 3.0 < boss_od 5.2 + min_feature 0.8 = 6.0 → 放不下柱）
    m13 = copy.deepcopy(ms); m13["fdm"]["edge_margin_mm"]["left"] = 3.0
    i14 = plan(place, comps, m13)[1]; res["V"] = any(s.startswith("V ") for s in i14)
    # 变异 V_right：右留边退到 3.0 → V right（新；v1 是 0.2）
    m13b = copy.deepcopy(ms); m13b["fdm"]["edge_margin_mm"]["right"] = 3.0
    i14b = plan(place, comps, m13b)[1]; res["V_right"] = any(s.startswith("V right") for s in i14b)
    # 变异 V3b：右留边 5.5（柱贴壁 2.0+5.2=7.2，柱到板缝 5.5−5.2=0.3 < min_feature 0.8）→ V3b（新）
    m13c = copy.deepcopy(ms); m13c["fdm"]["edge_margin_mm"]["right"] = 5.5
    i14c = plan(place, comps, m13c)[1]; res["V3b"] = any(s.startswith("V3b") for s in i14c)

    # ================= 压条（板托托底 + 压条压顶）=================
    def r0805(d, x, y, rot=0):
        """合成 0805：本体 2.0×1.25（库 R0805 的 body 近似）+ 两个 1.15×1.45 焊盘，中心距 1.9。带 fp 才能吃 body。"""
        return {"d": d, "x": round(x / MIL, 4), "y": round(y / MIL, 4), "rot": rot, "layer": 1, "fp": "R0805",
                "pads": [{"n": "1", "x": round((x - 0.95) / MIL, 4), "y": round(y / MIL, 4), "pad": ["RECT", 45.3, 57.1, 0], "met": True},
                         {"n": "2", "x": round((x + 0.95) / MIL, 4), "y": round(y / MIL, 4), "pad": ["RECT", 45.3, 57.1, 0], "met": True}]}

    def fill(c, edge, xs):
        """沿 edge 的带放一排 0805（前带 y=1.4、后带 y=73.8、右带 x=172.6 rot 90）。"""
        for i, t in enumerate(xs):
            if edge == "front":
                c[f"RF{i}"] = r0805(f"RF{i}", t, 1.4)
            elif edge == "back":
                c[f"RB{i}"] = r0805(f"RB{i}", t, 73.8)
            else:
                c[f"RR{i}"] = r0805(f"RR{i}", 172.6, t, rot=90)

    # 正例对照：合成板（四边全空）压条 ≥ 2 且 ≥ 95% 在板上；真实板的 3 条在 plan() 里已过 check_clamps
    g_cl, g_is = plan(place, comps, ms)
    res["clamp_pass"] = g_cl["clamps"]["n"] >= 2 and not any(s.startswith("P3") for s in g_is)
    # 变异 clamp_hit_component：前带 y∈[0.4,2.4] 放一排 0805（中心 y=1.4）→ 前带被切短到 21.5（器件后那段），右/后不变。
    # 断言口径：压条矩形与任何器件障碍 overlap2d 必须 = 0（规划器真避开了，不是只报个数）
    mc = copy.deepcopy(comps); fill(mc, "front", [float(v) for v in range(114, 150, 4)])
    pc, _ = plan(place, mc, ms)
    hits_c = []
    for it in pc["clamps"]["items"]:
        for ob in pc["top_obstacles"]:
            if ob["d"].startswith("RF") and overlap2d(it["rect"], ob["rect"]) > 0:
                hits_c.append((it["edge"], ob["d"]))
    res["clamp_hit_component"] = (not hits_c) and any(it["edge"] == "front" and it["len"] < 30 for it in pc["clamps"]["items"])
    # （探针：前带放 9 颗 0805 后前带压条从 59.8 缩到 25.5，与任何 RF 障碍 overlap=0。首版条件写 < 22 没触发——变异错不是断言坏）
    # 变异 P3：前带 + 右带全填满 → 只剩后带 1 条 → P3
    mp = copy.deepcopy(comps); fill(mp, "front", [float(v) for v in range(0, 174, 4)]); fill(mp, "right", [float(v) for v in range(0, 76, 4)])
    ip = plan(place, mp, ms)[1]; res["P3"] = any(s.startswith("P3 ") for s in ip)
    # 变异 P3b：前带 + 右带 + 左带全填满 → 只剩后带；但左带本来就被键孔坑占着，所以 1 条 → P3 先触发。
    #      P3b 真正要抓的是「2 条对边」（右 + 左，或前 + 后）——规划器一条边只放 1 条，对边场景只能直接喂：
    iss_b = []; check_clamps([{"edge": "front", "rect": [20, 0.4, 80, 2.4]}, {"edge": "back", "rect": [20, 72.8, 80, 74.8]}],
                             [0, 0, 174, 75.2], 2, iss_b)
    res["P3b"] = any(s.startswith("P3b") for s in iss_b)
    # 变异 P3c/P3d：直接喂 check_clamps——压条伸到板外（x 到 180 > 板宽 174 → 只有 70% 在板上）/ 两条压条在板角重叠
    # （首版喂的 [160,20,173.6,40] 完全在板内 = 100%，断言正确地没报——变异错）
    iss_cd = []
    check_clamps([{"edge": "right", "rect": [160, 20, 180, 40]}, {"edge": "front", "rect": [100, 0.4, 120, 2.4]}],
                 [0, 0, 174, 75.2], 2, iss_cd)
    res["P3c"] = any(s.startswith("P3c") for s in iss_cd)
    check_clamps([{"edge": "right", "rect": [171.6, 0.6, 173.6, 42.8]}, {"edge": "front", "rect": [151.8, 0.4, 173.3, 2.4]}],
                 [0, 0, 174, 75.2], 2, iss_cd)
    res["P3d"] = any(s.startswith("P3d") for s in iss_cd)
    # 变异 P4/P4b/P4c：常数改坏（宽 1.0 < 1.6 / 离边 0.1 < fit 0.2 / 间隙 0.4 → 高 1.5 < 1.6）
    for key, path, val in (("P4", ("width_mm",), 1.0), ("P4b", ("edge_inset_mm",), 0.1), ("P4c", ("gap_to_board_mm",), 0.4)):
        mq = copy.deepcopy(ms); mq["lid_mount"]["pcb_clamp"][path[0]] = val
        iq = plan(place, comps, mq)[1]; res[key] = any(s.startswith(key + " ") or s.startswith(key + "压条") for s in iq)
    # 变异 pad_poly：【12-08 纠错】POLYGON 焊盘点列 [x0,y0,"L",x1,y1,...] 曾按 [2::2]/[3::2] 取 → x/y 对调。
    #      正确解析的矩形必须包含焊盘中心；按旧写法得到的矩形不包含（它被翻到了板外）
    #      正确解析的矩形必须包含多边形自己的顶点重心（J1 这个外壳焊盘的多边形不以 pad xy 为中心：pad x=6425.2 mil，
    #      顶点 x 范围 6413.38–6425.19；拿 pad xy 当中心会差 1e-7 mm 判不进——探针确认是数据不对称，不是解析错）
    poly = {"d": "T", "x": 0, "y": 0, "rot": 0, "pads": [{"n": "1", "x": round(163.2 / MIL, 4), "y": round(68.5 / MIL, 4),
                                                              "pad": ["POLYGON", [6413.38, 2722.63, "L", 6425.19, 2722.63, "L", 6425.19, 2671.46, "L", 6413.38, 2671.46]], "met": True}]}
    pr = pad_rects(poly)[0]
    gx = (6413.38 + 6425.19) / 2 * MIL; gy = (2722.63 + 2671.46) / 2 * MIL
    res["pad_poly"] = ((pr[0] <= gx <= pr[2]) and (pr[1] <= gy <= pr[3])          # 重心在矩形内
                       and abs((pr[2] - pr[0]) - (6425.19 - 6413.38) * MIL) < 1e-6   # 宽 = 顶点 x 极差（没对调）
                       and abs((pr[3] - pr[1]) - (2722.63 - 2671.46) * MIL) < 1e-6)
    # 变异 V2：柱外径改成 9.0（柱右缘 2.0+9.0 = 11.0 > 键帽左缘 9.61 → 越界）
    m14 = copy.deepcopy(ms); m14["lid_mount"]["screw"]["boss_od"] = 9.0
    i15 = plan(place, comps, m14)[1]; res["V2"] = any(s.startswith("V2") for s in i15)
    # 变异 Y：板托改成 120×120（板 75.2 高放不下 → 找不到）
    m15 = copy.deepcopy(ms); m15["fdm"]["support_size_mm"] = 120.0
    i16 = plan(place, comps, m15)[1]; res["Y"] = any(s.startswith("Y ") for s in i16)
    # 变异 X：从 below_pcb 删掉 mx_switch_legs（固定脚没登记 → 底壳会矮）
    m16 = copy.deepcopy(ms); m16["below_pcb"]["items"].pop("mx_switch_legs", None)
    i17 = plan(place, comps, m16)[1]; res["X"] = any(s.startswith("X ") for s in i17)
    # 变异 Z 已删（恒真断言，见 plan() 内注释）。占位保留编号，避免证据文件里的「变异 Z」行失去对应
    # 变异 Z2a：筋顶离板底 0.0（< 配合间隙 0.2 → 筋顶板）
    m18 = copy.deepcopy(ms); m18["fdm"]["rib_gap_under_pcb_mm"] = 0.0
    i19 = plan(place, comps, m18)[1]; res["Z2a"] = any(s.startswith("Z2") for s in i19)
    # 变异 Z2b：筋厚 1.0（≠ 2×最小特征 1.6 → 打不实）
    m19 = copy.deepcopy(ms); m19["fdm"]["rib_w_mm"] = 1.0
    i20 = plan(place, comps, m19)[1]; res["Z2b"] = any(s.startswith("Z2") for s in i20)
    # 变异 Z2c：筋太矮。【12-08 v4】旧构造「地板 4.3」已失效（地板不再吃掉筋高）。
    #   新构造：rib_gap_under_pcb 改 3.0（筋顶离板底 3.0 → 筋贴柱侧高 = under_pcb − 3.0 = 1.0 < 1.6 → 薄片）
    m20 = copy.deepcopy(ms); m20["fdm"]["rib_gap_under_pcb_mm"] = 3.0
    i21 = plan(place, comps, m20)[1]; res["Z2c"] = any("薄片" in s for s in i21)
    # ---- 底壳刚性侧挡块变异（用户 2026-12-08 定：底壳固定、上壳压板）。正例对照 = 上面 g_cl ----
    st_ok = g_cl["stops"]["items"]
    res["stop_pass"] = (sum(1 for it in st_ok if it["edge"] == "left") == 2 and sum(1 for it in st_ok if it["edge"] == "back") == 2
                        and not any(s.startswith("N") for s in g_is))
    st_par = ms["lid_mount"]["pcb_stop"]
    def _chk(items, st_, cl=None, usb=None):
        iss = []; check_stops(items, W, H, g_cl["outer"]["pcb_origin"], {"cavity": g_cl["outer"]["cavity"]},
                              cl if cl is not None else [c["rect_case"] for c in g_cl["clamps"]["items"]],
                              usb or g_cl["usb"], st_, 0.2, ms["fdm"]["min_feature_mm"], iss); return iss
    # N1 数量：只给左边 1 个
    res["N1"] = any(s.startswith("N1 ") for s in _chk([it for it in st_ok if it["edge"] == "left"][:1], st_par))
    # N2 贴板面偏了 0.3（挡块伸到板上 → 会压板边器件；离板边远 → 板能晃）
    bad = copy.deepcopy(st_ok[:1]); bad[0]["rect_case"][2] += 0.3
    res["N2"] = any(s.startswith("N2") for s in _chk(bad, st_par))
    # N3 与压条投影重叠：直接喂一个落在右压条里的挡块
    bad = copy.deepcopy(st_ok[:1]); bad[0]["rect_case"] = [181.2, 50.0, 183.2, 58.0]
    res["N3"] = any(s.startswith("N3") for s in _chk(bad, st_par))
    # N4 后挡伸进 USB keepout：直接喂
    ux_ = g_cl["usb"]["center_x"] + g_cl["outer"]["pcb_origin"][0]
    bad = [{"edge": "back", "i": 0, "rect_case": [ux_ - 3.0, g_cl["outer"]["pcb_origin"][1] + H + 0.2, ux_ + 3.0, g_cl["outer"]["cavity"][3]], "len": 6.0, "z": [2.0, 7.0]}]
    res["N4"] = any(s.startswith("N4") for s in _chk(bad, st_par))
    # N5 没有后挡（板 y 向能晃）：登记 back 2，只喂 left/right
    res["N5"] = any(s.startswith("N5") for s in _chk([it for it in st_ok if it["edge"] != "back"], st_par))
    # N6 太短：直接喂长 3 的挡块
    bad = copy.deepcopy(st_ok[:1]); bad[0]["rect_case"][3] = bad[0]["rect_case"][1] + 3.0; bad[0]["len"] = 3.0
    res["N6"] = any(s.startswith("N6") for s in _chk(bad, st_par))
    # N7 伸进板投影：直接喂
    bad = copy.deepcopy(st_ok[:1]); bad[0]["rect_case"][2] = g_cl["outer"]["pcb_origin"][0] + 2.0
    res["N7"] = any(s.startswith("N7") for s in _chk(bad, st_par))
    # N8 相邻挡块间隔太小（0.5 < 1.6）：把左 #1 往左 #0 挪到只隔 0.5
    bad = [copy.deepcopy(it) for it in st_ok if it["edge"] == "left"]
    if len(bad) >= 2:
        bad[1]["rect_case"][1] = bad[0]["rect_case"][3] + 0.5; bad[1]["rect_case"][3] = bad[1]["rect_case"][1] + bad[1]["len"]
    res["N8"] = any(s.startswith("N8") for s in _chk(bad, st_par))
    # N0 后挡凸出太薄：后留边 = edge_margin.back(fit) + usb.mouth_protrude → 把 mouth_protrude 改 −0.4（后留边 1.2 → 0.8；− fit 0.2 = 0.6 < 0.8）
    #   （第一次改 edge_margin.back=0.6 没触发：后留边不只由它决定，变异构造错——「变异没触发先怀疑变异构造」）
    m0 = copy.deepcopy(ms); m0["usbc_16p"]["mouth_protrude_mm"] = -0.4
    res["N0"] = any(s.startswith("N0") for s in plan(place, comps, m0)[1])
    # N1 规划器放不下：左边登记 6 个（柱身把 y 切成 3 段，放不下 6 个 ≥8）
    m1 = copy.deepcopy(ms); m1["lid_mount"]["pcb_stop"]["n"] = {"left": 6, "right": 2, "back": 2}
    res["N1b"] = any(s.startswith("N1 left") for s in plan(place, comps, m1)[1])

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
    # v6 变异 K_DROP（复现 v5 轴肩高差 0.106 mm）：keyfield_drop_mm 改回 0.0 → seated_plate_to_board = 5.106 必触发 K_DROP
    mkd = copy.deepcopy(ms); mkd["mx_switch"]["keyfield_drop_mm"] = 0.0
    res["K_DROP_v5_replay"] = any(s.startswith("K_DROP") for s in plan(place, comps, mkd)[1])
    # v6 变异 J5a/J5b（复现 v5 USB 后壁顶护套）：让位宽改回 10.194 / 让位底改回 7.60 → 必触发 J5
    mj5a = copy.deepcopy(ms); mj5a["usbc_16p"]["plug_boot_relief"]["width_mm"] = 10.194
    res["J5a_boot_too_narrow"] = any(s.startswith("J5 ") for s in plan(place, comps, mj5a)[1])
    mj5b = copy.deepcopy(ms); mj5b["usbc_16p"]["plug_boot_relief"]["z_bottom_case_mm"] = 7.60
    res["J5b_boot_z_too_high"] = any(s.startswith("J5 ") for s in plan(place, comps, mj5b)[1])
    # ---- ECR-008 J6 变异（顶盖 USB 盲坑）：每条都必须被【对应的】断言抓到，不是被别的断言顺带拦下 ----
    # J6a 开口顶余量归零 → 盲坑顶 = 连接器本体顶，间隙 0 < fit 0.2 → J6a 必触发
    mj6a = copy.deepcopy(ms); mj6a["usbc_16p"]["plug_top_margin_mm"] = 0.0
    res["J6a_pocket_hits_connector"] = any(s.startswith("J6a") for s in plan(place, comps, mj6a)[1])
    # J6b 开口顶余量放大到 2.0 → 盲坑顶 12.754 > 顶面 12.60，剩余顶厚为负 → J6b 必触发
    mj6b = copy.deepcopy(ms); mj6b["usbc_16p"]["plug_top_margin_mm"] = 2.0
    res["J6b_pocket_through_roof"] = any(s.startswith("J6b") for s in plan(place, comps, mj6b)[1])
    # J6c 贯通段起点推到板后边之前（y_start = -8.0 → y0_boot = 69.40，早于连接器尾端 70.39）→ 盲坑段长度变负 → J6c 必触发
    #   （首版写 -5.0 不会触发：y0_boot=72.40，盲坑段长 2.01 仍 ≥ 0.8。变异没触发先怀疑变异构造）
    mj6c = copy.deepcopy(ms); mj6c["usbc_16p"]["plug_boot_relief"]["y_start_from_board_back_mm"] = -8.0
    res["J6c_pocket_len_negative"] = any(s.startswith("J6c") for s in plan(place, comps, mj6c)[1])
    # J6d 护套前沿退到盲坑段内（y_front = 75.0 < 77.95）→ 护套会撞盲坑顶 → J6d 必触发
    mj6d = copy.deepcopy(ms); mj6d["usbc_16p"]["plug_boot_relief"]["test_y_front_case_mm"] = 75.0
    res["J6d_boot_enters_pocket"] = any(s.startswith("J6d") for s in plan(place, comps, mj6d)[1])
    # J6 正例对照：真实配置下盲坑必须真的成立（4 个量都在界内），否则 J6a–J6d 全是恒真
    lp_ok = g_cl["usb_boot_relief"]["lid_pocket"]
    res["J6_pass"] = (lp_ok["conn_clearance"] >= ms["fdm"]["fit_clearance_mm"]
                      and lp_ok["roof_left"] >= ms["fdm"]["min_feature_mm"]
                      and lp_ok["y"][1] - lp_ok["y"][0] >= ms["fdm"]["min_feature_mm"])
    # 正例本身必须 0 issues；每条变异都必须被对应断言抓到
    for k, ok in res.items():
        print("[变异 %s] 触发=%s" % (k, "是" if ok else "否"))
    # 正例必须 0 issues（侧挡块在板边外侧，与板上压条天然不叠；合成板右压条铺满不影响）
    all_ok = (not gi) and all(res.values())
    print("[自检] %d 条断言全部可被触发：%s；正例 issues=%d" % (len(res), "是" if all(res.values()) else "否", len(gi)))
    print("[自检]", "通过" if all_ok else "失败")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
