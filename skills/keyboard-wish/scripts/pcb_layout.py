#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PCB 布局规划：按机械约束算出每颗器件的 (x, y, rotation) + 板框，并做重叠/板框/栅格/净空断言。

为什么要独立一步（而不是在编辑器里拖）：
  导入变更后 64 颗器件堆在画布一角。摆位要同时满足：
    - 24 颗 MX 轴的【轴心】（= 中心定位孔 = 键帽中心）对齐 19.05mm 栅格，不是封装原点（差 3.86mm）
    - 轴体外壳 15.6mm 见方要落在板内；二极管放在轴心右下角外壳挑檐下（行业常规，SOD-123 高 1.1mm）
    - 屏幕在键区右方（用户决定）；屏体在焊盘上方 27mm（封装 bodyBBox 实测），焊盘在屏体投影内
    - 主控天线端（封装源码 3D 外框 y 到 +645mil、引脚只到 +368mil → 多出的 7mm 在 +y；丝印 y=408 处有分隔线）
      rot=180 后天线朝板下沿并齐平，净空区不铺铜、不放件、不走线
    - USB-C 口部（信号脚一侧，+y）与板边齐平
    - 板框 ≤ 239×86mm（需求 A6：小于 34 键数字小键盘）
  带旋转的坐标变换不心算，全部在这里算完并断言；结果 JSON 交给 apply_pcb_layout.py 写进编辑器。

坐标系（见项目记忆「嘉立创EDA坐标系约定」）：
  PCB 画布单位 mil，原点 = 板左下角，y 向上。
  器件 rotation 为【逆时针】（实测 4.1.126：R6 pad1 (−39.4,0) 转 90° 后到 (0,−39.4)），本脚本 _rot 同式并在启动时自检。

用法：
  python pcb_layout.py --comps pcb_comps.json --axis mx_axis.json \
      --bodies ../data/footprint_bodies.json --keymap examples/keyboard/keymap.json --out pcb_place.json
退出码：0 通过；1 有断言失败；2 输入错误。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

MIL = 0.0254
PITCH = 19.05 / MIL                      # 750 mil
BOARD_W_MM, BOARD_H_MM = 174.0, 80.0     # 板框（A6 上限 239×86）。高 80：底行二极管下沿 ≥ 1.9mm
KX0, KY0 = 10 / MIL, (BOARD_H_MM - 10) / MIL   # 键区轴心原点（左上角轴心）：左右上下各留 10mm（外壳 7.8 + 2.2）
SW_AXIS = (-0.636, 3.811)                # 轴心相对封装原点 (mm)，来自 mx_axis.py（两圆交点，反例验证）
SW_HOUSING_HALF = 7.8                    # CHERRY MX 外壳半宽（15.6mm 见方，围绕轴心）
SW_ROT = 0                               # rot=0：固定脚在轴心左右 (±5.08,0)，引脚朝 −y（朝用户）
# 二极管相对轴心 (mil)。库封装 SW-TH_MX1A-11NW 自带 3 个【多层铜圆 FILL】（无孔，Ø1.7×2 + Ø4.0）位于轴心
# (−3.81/1.27/6.35, −7.62)mm —— 不是孔、位置也不对应 CHERRY 固定脚，DRC 把它们当「Slot Region」。
# 二极管不能压它们：x 偏移 ≥ 378mil 才避开最右那个铜圆 (6.35+0.85=7.2mm)。取 400mil。
DIODE_OFF = (400.0, -390.0)              # 右下角：y −9.9 避开封装铜圆(−7.62)与右邻键外壳(y≤−11.25)，x 10.16 避开铜圆
DIODE_ROT = 180                          # D 的 K 脚（pad2）转向轴体 pad2
D_BODY_HALF = (90.552, 38.565)           # SOD-123 焊盘包围盒半宽（mil，实测 fp fullBBox）
LCD_X_MM, LCD_TOP_MM = 154.5, 67.0                 # 屏幕中心 x（152→154.5：布线教训，右移让 DC/CS/RST 脚靠近 U1 顶 pin 6024/6074/6124，三根线变成斜线不用换层）；屏顶 = 板顶 − USB-C 本体伸入(8.01+inset 1.0) − 间隙 2mm
MCU_X_MM, MCU_ROT = 160.0, 180           # 主控：rot=180 → 天线朝板下沿、ROW 朝键区、LCD 引脚朝屏幕（引脚朝向实测见 pad 表）
MCU_KEEPOUT_DEPTH_MM = 7.0               # 天线净空：本体多出的那一段（6.96mm）不铺铜、不放件、不走线
J1_X_MM = 160.0                          # USB-C 与主控同列
J1_FRONT_INSET_MM = 1.0                    # PCB DRC：板框到信号焊盘 ≥ 11.8mil(0.3mm)；inset 0.6 时实测 10.4mil 报错 → 1.0（余量 1.4mil）

# 右下区电源/背光（x, y 单位 mm）。全部依据引脚朝向：LDO 输入在 −y、输出在 +y；BCR401U VS 在 +y、REXT 在左上
POWER_ROW1_Y, POWER_ROW2_Y, POWER_ROW3_Y = 23.0, 17.0, 11.0
POWER_PLACE = {
    "U2": (135.0, POWER_ROW1_Y, 0), "C1": (139.0, POWER_ROW1_Y, 0), "C2": (143.0, POWER_ROW1_Y, 0), "C3": (147.0, POWER_ROW1_Y, 0),
    "C5": (135.0, POWER_ROW2_Y, 0), "R1": (139.0, POWER_ROW2_Y, 0), "C4": (143.0, POWER_ROW2_Y, 0), "U3": (147.0, POWER_ROW2_Y, 0),
    "R4": (147.0, POWER_ROW3_Y, 0),
}
# 电源区右界：最右器件本体 ≤ 149.0mm，与主控左缘 150.86 留 ≥ 1.8mm
# USB/CC 电阻列的「从上到下」顺序必须与 J1 脚「从左到右」顺序一致（走线从 J1 下方扇出向右下，不交叉）：
#   J1 脚：A5 CC1(6250) | B7/A7 DN | A6/B6 DP | B5 CC2(6368)  →  R 列：R5(CC1) 最上、R2(DP)、R3(DN)、R6(CC2) 最下
#   R2(DP) 必须在 R3(DN) 上方：U1_13(DN y900) 在 U1_14(DP y950) 下方，R 的 MCU 侧短线不交叉。
#   教训（布线 v2e）：原顺序 R2/R3/R5/R6 让 CC1 从最左脚跨过 DN/DP 到第三个电阻，两层无解（三层需求）。
USB_RES_ORDER = ("R5", "R2", "R3", "R6")                      # 对应 y 从上到下
USB_RES_X_MM, USB_RES_Y = 172.0, (30.0, 38.0, 46.0, 52.0)   # 屏幕右侧竖放
# 串联电阻朝向由「两侧信号从哪边来」决定，不是统一 90：
#   R2/R3（USB 串阻）USB 侧焊盘 pad1 在上（J1 在板顶）、MCU 侧 pad2 在下（主控在下方）→ rot=270
#   R5/R6（CC 下拉）pad1 CC 在下（走线从左侧进入）、pad2 GND 在上靠覆铜 → rot=90 保持
#   教训：rot=90 时 R2 pad2(MCU) 在上、pad1(USB) 在下，从 pad2 向主控走线必穿过 pad1
USB_RES_ROT = {"R2": 270, "R3": 270, "R5": 90, "R6": 90}


def _rot(x, y, deg):
    """逆时针旋转（与编辑器 rotation 实测一致）。"""
    r = math.radians(deg)
    return x * math.cos(r) - y * math.sin(r), x * math.sin(r) + y * math.cos(r)


def rot_bbox(b, deg):
    """把相对包围盒 (minX,minY,maxX,maxY) 旋转后取新的轴对齐包围盒。"""
    pts = [_rot(b[0], b[1], deg), _rot(b[2], b[1], deg), _rot(b[2], b[3], deg), _rot(b[0], b[3], deg)]
    return min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)


def pad_bbox(p, cx, cy):
    """焊盘包围盒（mil，相对器件原点）。RECT/OVAL/ELLIPSE 用 w/h；POLYGON 用顶点；孔径取大。"""
    pad = p.get("pad") or []
    if pad and pad[0] == "POLYGON":
        pts = [v for v in pad[1] if isinstance(v, (int, float))]
        xs, ys = pts[0::2], pts[1::2]
        return min(xs) - cx, min(ys) - cy, max(xs) - cx, max(ys) - cy
    w = pad[1] if len(pad) > 1 else 0.0
    h = pad[2] if len(pad) > 2 else 0.0
    hole = p.get("hole")
    if hole:
        if hole[0] == "SLOT":
            w, h = max(w, hole[1]), max(h, hole[2])
        else:
            w, h = max(w, hole[1]), max(h, hole[1])
    hw, hh = w / 2, h / 2
    return p["x"] - cx - hw, p["y"] - cy - hw * 0 - hh, p["x"] - cx + hw, p["y"] - cy + hh


def pads_bbox(c):
    """器件焊盘包围盒（mil，相对器件原点，rot=0）。"""
    xs, ys = [], []
    for p in c["pads"]:
        b = pad_bbox(p, c["x"], c["y"])
        xs += [b[0], b[2]]
        ys += [b[1], b[3]]
    return min(xs), min(ys), max(xs), max(ys)


def self_test():
    """旋转方向自检：用 4.1.126 实测点（R6 rot=90）。"""
    x, y = _rot(-39.4, 0.0, 90)
    assert abs(x) < 0.01 and abs(y + 39.4) < 0.01, "rotation 方向自检失败：编辑器若是顺时针，改 _rot 符号"


def plan(comps, keymap, bodies):
    """返回 (place{d: {x,y,rot,group,bbox_mil,kind}}, issues[list[str]], meta)。bbox 为绝对 mil 轴对齐包围盒。"""
    by = {c["d"]: c for c in comps}
    place, issues = {}, []
    W, H = BOARD_W_MM / MIL, BOARD_H_MM / MIL

    def body_of(d, fallback):
        fb = bodies.get("footprints", {}).get(d)
        if fb:
            return [fb["body_mm"][0] / MIL, fb["body_mm"][1] / MIL, fb["body_mm"][2] / MIL, fb["body_mm"][3] / MIL]
        return fallback

    def put(d, x, y, rot, group, rel_bbox, kind):
        b = rot_bbox(rel_bbox, rot)
        place[d] = {"x": x, "y": y, "rot": rot % 360, "group": group, "kind": kind,
                    "bbox_mil": [x + b[0], y + b[1], x + b[2], y + b[3]]}

    # ---- ① 键区 4×6：轴心对齐 19.05 栅格。rot=0 时轴心 = 原点 + SW_AXIS → 原点 = 轴心 − SW_AXIS
    sw_axis = _rot(SW_AXIS[0] / MIL, SW_AXIS[1] / MIL, SW_ROT)
    for k in keymap["keys"]:
        axis_x = KX0 + k["col"] * PITCH
        axis_y = KY0 - k["row"] * PITCH
        d = f"SW{k['row']}{k['col']}"
        ox, oy = axis_x - sw_axis[0], axis_y - sw_axis[1]
        hb = SW_HOUSING_HALF / MIL
        place[d] = {"x": ox, "y": oy, "rot": SW_ROT, "group": "matrix", "kind": "switch", "axis_mil": [axis_x, axis_y],
                    "bbox_mil": [axis_x - hb, axis_y - hb, axis_x + hb, axis_y + hb]}
        # 二极管：轴心右下角，外壳挑檐下；K 脚朝轴体 pad2
        doff = _rot(*DIODE_OFF, 0)
        put(f"D{k['row']}{k['col']}", axis_x + doff[0], axis_y + doff[1], DIODE_ROT, "matrix",
            [-D_BODY_HALF[0], -D_BODY_HALF[1], D_BODY_HALF[0], D_BODY_HALF[1]], "diode")

    # ---- ⑤ 屏幕：屏体在焊盘上方（rot=0），焊盘在屏体投影内。屏顶距板顶 7mm
    lcd_body = body_of("LCD1", pads_bbox(by["LCD1"]))
    lcd_y = LCD_TOP_MM / MIL - lcd_body[3]
    put("LCD1", LCD_X_MM / MIL, lcd_y, 0, "lcd", lcd_body, "lcd")

    # ---- ③ 主控：rot=180，天线朝板下沿且与板边齐平
    u1_body = body_of("U1", pads_bbox(by["U1"]))
    rb = rot_bbox(u1_body, MCU_ROT)
    put("U1", MCU_X_MM / MIL, -rb[1], MCU_ROT, "mcu", u1_body, "mcu")
    keepout = [place["U1"]["x"] + rb[0], place["U1"]["y"] + rb[1], place["U1"]["x"] + rb[2], place["U1"]["y"] + rb[1] + MCU_KEEPOUT_DEPTH_MM / MIL]

    # ---- ② 电源 / ④ 背光 / USB 电阻
    for d, (x, y, r) in POWER_PLACE.items():
        put(d, x / MIL, y / MIL, r, "backlight" if d in ("U3", "R4") else "power", body_of(d, pads_bbox(by[d])), "passive")
    for d, y in zip(USB_RES_ORDER, USB_RES_Y):
        put(d, USB_RES_X_MM / MIL, y / MIL, USB_RES_ROT[d], "usb", body_of(d, pads_bbox(by[d])), "passive")

    # ---- ① USB-C：口部（+y）与板顶齐平
    j1_body = body_of("J1", pads_bbox(by["J1"]))
    put("J1", J1_X_MM / MIL, H - j1_body[3] - J1_FRONT_INSET_MM / MIL, 0, "usb", j1_body, "connector")

    # ================= 断言 =================
    names = sorted(place)
    # A. 全部在板框内
    for d in names:
        b = place[d]["bbox_mil"]
        if b[0] < 0 or b[1] < 0 or b[2] > W + 0.5 or b[3] > H + 0.5:
            issues.append(f"{d} 超出板框：bbox mm x[{b[0]*MIL:.1f},{b[2]*MIL:.1f}] y[{b[1]*MIL:.1f},{b[3]*MIL:.1f}]，板 {BOARD_W_MM}×{BOARD_H_MM}")
    # B. 两两不重叠。豁免：二极管只允许压在自己那颗轴的外壳挑檐下
    def key_of(dd):
        return "SW" + dd[1:] if dd.startswith("D") and dd[1:].isdigit() else None
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a, b = place[names[i]], place[names[j]]
            if key_of(names[i]) == names[j] or key_of(names[j]) == names[i]:
                continue
            if a["bbox_mil"][0] < b["bbox_mil"][2] and b["bbox_mil"][0] < a["bbox_mil"][2] and \
               a["bbox_mil"][1] < b["bbox_mil"][3] and b["bbox_mil"][1] < a["bbox_mil"][3]:
                issues.append(f"{names[i]} 与 {names[j]} 包围盒重叠")
    # B2. 最小间隙：非豁免对之间至少 MIN_GAP（轴体与轴体之间天然 3.45mm，不查；只查「有源/接插件/屏」）
    MIN_GAP_MM = 1.0
    big = [d for d in names if place[d]["kind"] in ("lcd", "mcu", "connector")]
    for d in big:
        for e in names:
            if e == d or key_of(e) == d or key_of(d) == e:
                continue
            a, b = place[d]["bbox_mil"], place[e]["bbox_mil"]
            gap = max(a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3]) * MIL
            if gap < MIN_GAP_MM:
                issues.append(f"{d} 与 {e} 间隙 {gap:.2f}mm < {MIN_GAP_MM}mm")
    # C. 24 个轴心落在 19.05 栅格上，且键数 = rows×cols
    n_keys = 0
    for k in keymap["keys"]:
        d = f"SW{k['row']}{k['col']}"
        if d not in place:
            issues.append(f"{d} 不在布局里"); continue
        n_keys += 1
        ax, ay = place[d]["axis_mil"]
        if abs((ax - KX0) / PITCH - k["col"]) > 1e-6 or abs((KY0 - ay) / PITCH - k["row"]) > 1e-6:
            issues.append(f"{d} 轴心 ({ax:.1f},{ay:.1f}) 不在 19.05 栅格")
    if n_keys != keymap["rows"] * keymap["cols"]:
        issues.append(f"键数 {n_keys} ≠ {keymap['rows']}×{keymap['cols']}")
    # D. 板框 ≤ A6
    if BOARD_W_MM > 239 or BOARD_H_MM > 86:
        issues.append(f"板框 {BOARD_W_MM}×{BOARD_H_MM} 超过 A6 上限 239×86")
    # E. 天线净空区无其他器件
    for d in names:
        if d == "U1":
            continue
        b = place[d]["bbox_mil"]
        if b[0] < keepout[2] and keepout[0] < b[2] and b[1] < keepout[3] and keepout[1] < b[3]:
            issues.append(f"{d} 侵入主控天线净空区")
    # F. USB-C 口部与板边齐平
    jb = place["J1"]["bbox_mil"]
    if abs(jb[3] - (H - J1_FRONT_INSET_MM / MIL)) > 1:
        issues.append(f"J1 口部 y={jb[3]*MIL:.2f} 未在板顶边内缩 {J1_FRONT_INSET_MM}mm")
    # F2. USB-C 全部焊盘（含外壳）不得越出板边：用 read_pcb 实测的 pad 几何
    j1_pad_top = place["J1"]["y"] + max(pad_bbox(p_, by["J1"]["x"], by["J1"]["y"])[3] for p_ in by["J1"]["pads"])
    if j1_pad_top > H + 0.5:
        issues.append(f"J1 最高焊盘 y={j1_pad_top*MIL:.2f}mm 越出板顶 {BOARD_H_MM}mm（口部再内缩）")
    # G. 屏幕在键区右方、焊盘在屏体投影内
    lb = place["LCD1"]["bbox_mil"]
    kmax = max(place[f"SW{k['row']}{k['col']}"]["axis_mil"][0] for k in keymap["keys"]) + SW_HOUSING_HALF / MIL
    if lb[0] <= kmax:
        issues.append(f"屏体左缘 {lb[0]*MIL:.1f} 未在键区右缘 {kmax*MIL:.1f} 右侧")
    # G2. 屏体右缘必须在 USB/CC 电阻列（R2/R3/R5/R6，x=USB_RES_X_MM 竖放）左侧留 ≥ 0.5mm
    #     （布线教训：想让 LCD 右移让 DC/CS/RST 脚对齐 U1 顶部 pin，右移上限就是这排电阻）
    r_left = min(place[d]["bbox_mil"][0] for d in ("R2", "R3", "R5", "R6") if d in place)
    if lb[2] + 0.5 / MIL > r_left:
        issues.append(f"屏体右缘 {lb[2]*MIL:.1f} 与电阻列左缘 {r_left*MIL:.1f} 间距 < 0.5mm")
    # H. 所有器件都有位置
    for c in comps:
        if c["d"] not in place:
            issues.append(f"{c['d']} 未规划位置")
    meta = {"board_mil": [W, H], "board_mm": [BOARD_W_MM, BOARD_H_MM], "key_origin_mil": [KX0, KY0],
            "antenna_keepout_mil": keepout, "sw_rot": SW_ROT, "sw_axis_rot_mil": list(sw_axis)}
    return place, issues, meta


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--comps", required=True, help="read_pcb.py 输出")
    ap.add_argument("--axis", required=True, help="mx_axis.py 输出（校验轴心常量一致）")
    ap.add_argument("--bodies", required=True, help="data/footprint_bodies.json")
    ap.add_argument("--keymap", required=True)
    ap.add_argument("--out", required=True)
    ns = ap.parse_args(argv)
    try:
        self_test()
    except AssertionError as e:
        print(e, file=sys.stderr); return 2

    comps = json.loads(Path(ns.comps).read_text(encoding="utf-8"))
    axis = json.loads(Path(ns.axis).read_text(encoding="utf-8"))
    bodies = json.loads(Path(ns.bodies).read_text(encoding="utf-8"))
    keymap = json.loads(Path(ns.keymap).read_text(encoding="utf-8"))
    if abs(axis["axis_offset_mm"][0] - SW_AXIS[0]) > 0.01 or abs(axis["axis_offset_mm"][1] - SW_AXIS[1]) > 0.01:
        print("mx_axis 与 pcb_layout 的轴心常量不一致", file=sys.stderr); return 2
    place, issues, meta = plan(comps, keymap, bodies)
    out = {"note": "pcb_layout.py 规划（mil，原点=板左下角，rotation 逆时针）", **meta, "place": place, "issues": issues}
    Path(ns.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"规划 {len(place)} 颗，板框 {BOARD_W_MM}×{BOARD_H_MM} mm → {ns.out}")
    for i in issues:
        print("  ✗", i)
    print("断言：", "全部通过" if not issues else f"{len(issues)} 条失败")
    return 1 if issues else 0


if __name__ == "__main__":
    sys.exit(main())
