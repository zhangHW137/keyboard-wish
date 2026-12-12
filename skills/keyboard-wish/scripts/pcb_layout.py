#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PCB 布局规划：按机械约束 + DFM 规范算出每颗器件的 (x, y, rotation) + 板框，并做板边/重叠/间距/栅格/朝向断言。

为什么要独立一步（而不是在编辑器里拖）：
  导入变更后 64 颗器件堆在画布一角。摆位要同时满足：
    - 24 颗 MX 轴的【轴心】（= 中心定位孔 = 键帽中心）对齐 19.05mm 栅格，不是封装原点（差 3.86mm）
    - 轴体【封装轮廓】相对轴心 x −6.66…+9.20、y −15.55…+0.31mm（footprint_bodies.json，不是 ±7.8 见方），
      整块轮廓距板边 ≥ 1.2mm（R4）；但轮廓内部并非全被占：真实障碍 = 2 个引脚焊盘 + 3 个多层铜圆 + 中心孔
    - 二极管放轴体轮廓内的「空带」：引脚焊盘下方、铜圆下方（用户决定 2026-12-06），与任何焊盘/铜圆不相交
    - 屏幕在键区右方（用户决定）；屏体在焊盘上方 27mm（封装 bodyBBox 实测），焊盘在屏体投影内
    - 主控天线端 rot=180 后朝板下沿，净空区不铺铜、不放件、不走线
    - USB-C 口部朝板外：TYPE-C-31-M-12 口部在本体 −y 侧、信号脚在 +y → rot=180，口部伸出板顶 J1_MOUTH_EXT_MM
    - 贴片本体间距 ≥ 1.0mm（R5，用户要求「好焊」；JLC 最小 0.25）
    - 板框 ≤ 239×86mm（需求 A6）
  带旋转的坐标变换不心算，全部在这里算完并断言；结果 JSON 交给 apply_pcb_layout.py 写进编辑器。
  规则表与来源：references/pcb-rules.md §12。

坐标系（见项目记忆「嘉立创EDA坐标系约定」）：
  PCB 画布单位 mil，原点 = 板左下角，y 向上。
  器件 rotation 为【逆时针】（实测 4.1.126：R6 pad1 (−39.4,0) 转 90° 后到 (0,−39.4)），本脚本 _rot 同式并在启动时自检。

用法：
  python pcb_layout.py --comps pcb_comps.json --axis mx_axis.json \
      --bodies ../data/footprint_bodies.json --coppers ../data/footprint_coppers.json \
      --keymap examples/keyboard/keymap.json --out pcb_place.json
退出码：0 通过；1 有断言失败；2 输入错误。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pcb_route import J1_FANOUT_MAX_STUB  # noqa: E402  单一真源：J1 信号脚最长竖出（mil），断言 N 用它算 CC 电阻到最低过孔的间隙

MIL = 0.0254
PITCH = 19.05 / MIL                      # 750 mil
BOARD_W_MM = 174.0                       # 板宽（A6 上限 239×86）
BOARD_H_MM = 75.2                       # 板高：由轴体本体推导（见 _derive_key_origin）= 15.63 + 3×19.05 + 2×1.2 = 75.18，向上取 0.2 栅格。用户决定 2026-12-06

# ===================== DFM 规范常量（来源见 pcb-rules.md §12.1） =====================
DFM_BODY_TO_EDGE_MM = 1.5       # R1  IPC-2221A 4.1.2 元件本体距板边
DFM_CONN_TO_EDGE_MM = 1.2       # R4  接插件/按键本体距板边（行业 DFA）
DFM_SMD_GAP_MM = 1.0            # R5  贴片本体间距（JLC 最小 0.25；可焊性取 1.0，用户要求）
DFM_SMD_TO_TH_GAP_MM = 1.27     # R7  贴片 ↔ 插件焊盘（IPC-7351B）
DFM_D_TO_PAD_MM = 1.0           # 二极管焊盘 ↔ 轴体引脚焊盘/铜圆（本 Skill 取值，≥ R5）
DFM_COPPER_TO_EDGE_MM = 0.3     # R2  嘉立创锣边：焊盘/铜距板边
DFM_HOLE_TO_EDGE_MM = 1.18      # R9  孔缘（含 NPTH）距板边：嘉立创 DRC 规则实测 need 值（2026-12-06，真 DRC 抓出轴体中心孔 Ø4.0 超板顶）
BIG_GAP_MM = 1.0                # LCD / MCU / 接插件 ↔ 任意器件
VIA_DIA_FOR_CHECK = 20.0        # L 断言用：布线器常规过孔外径（mil）
# ==========================================================================================

SW_AXIS = (-0.636, 3.811)                # 轴心相对封装原点 (mm)，来自 mx_axis.py（两圆交点，反例验证）
SW_ROT = 0                               # rot=0：固定脚在轴心左右 (±5.08,0)，引脚朝 −y（朝用户）
# 轴体真实本体：CHERRY MX 数据表 Width/Depth 15.63mm × 15.63mm（以轴心为中心的正方形；KiCad 官方封装 F.Fab 同样以轴心 ±6.35 画顶盖）。
# 教训（2026-12-06，真 DRC 抓出）：立创库封装 SW-TH_MX1A-11NW 的 bodyBBox 是以「封装原点」为基准画的 15.85mm 方框，
#   中心在轴心外 (1.27, −7.62)mm → 用它推「顶行轮廓顶边离板顶 1.2mm」会让轴心落到离板顶仅 1.5mm，Ø4.0 中心孔超出板顶 19.5mil。
#   v1–v4 全部建立在这个偏框上。结论：库 bodyBBox 只能当「存在性/焊盘范围」参考，与机械本体相关的边距一律用厂商规格。
SW_BODY_MM = 15.63                       # 厂商规格（datasheets/MX2A 数据表 Dimensions）
# 二极管相对轴心 (mm)。
#   【第 50 号教训 / I-017，2026-12-11 3D 实体量测证伪旧方案】
#   旧 v5 (1.0, 3.5) r180 与 ECR-002 v7 (0.0, 3.5) r0 均把二极管放在轴体 15.63×15.63 投影内：
#   立创库 MX1A-11NW 轴体塑料下壳底面离板顶仅 0.49 mm（靠屏一侧低台 0.22 mm），二极管实测高 1.45 mm → 24/24 机械干涉无法装轴。
#   2D 封装「上方无铜」≠ 3D 无塑料壳体占位；断言 B 旧有的 is_pair 豁免已彻底废除。
#   【ECR-004，用户批准 2026-12-12】采用 S5 列间右侧敞开带 (+9.525, 0.0) mm、rot=270°：
#   - 24 键位置完全一致（5 条列间带 + 最右列外侧），距相邻轴体壳体双侧净缝 0.73 mm ≥ 0.30 mm；
#   - rot=270° 由 comps 实测焊盘经 _rot() 推导并探针实测（严禁口算）：pad2(阳极/K网) 在下方 (axis+(9.525,-1.70))
#     正对轴体 pad2（K 线一段直线 5.775 mm，min NPTH +1.351 mm）；pad1(阴极/ROW网) 在上方 (axis+(9.525,+1.70))
#     向上短引 2.80 mm 汇入 y=+4.5 ROW 横干线（min NPTH +2.374、ROW↔K +3.145）；
#   - 外壳 v4 实跑 enclosure_plan.py：8 项核心结构逐字节一致、issues=0（1.45 < relief_floor 1.70）。
DIODE_OFF_MM = (9.525, 0.0)
DIODE_ROT = 270                         # pad2(K网) 朝 -y、pad1(ROW网) 朝 +y；断言 Q 强制
DFM_D_TO_SW_BODY_MM = 0.30              # 断言 O：二极管焊盘框 ↔ 任意轴体塑料壳体（15.63 方框）最小净缝
DFM_D_TO_NPTH_MM = 0.5                  # 断言 P：二极管焊盘 ↔ 任意轴体 NPTH 孔缘（嘉立创孔到铜 ≥0.3；本 Skill 取 0.5）
D_PAD_HALF_MM = (90.552 * MIL, 38.565 * MIL)   # SOD-123 焊盘包围盒半宽（mil→mm，实测 fp fullBBox）
LCD_X_MM = 134.0                         # 屏幕中心 x（布线教训：右移让 DC/CS/RST 脚靠近 U1 顶 pin）
LCD_TOP_GAP_MM = 2.0                     # 屏顶距 J1 本体后端
MCU_ROT = 180                            # 主控：rot=180 → 天线朝板下沿、ROW 朝键区、LCD 引脚朝屏幕
MCU_KEEPOUT_DEPTH_MM = 7.0               # 天线净空：本体多出的那一段（6.96mm）不铺铜、不放件、不走线
# 乐鑫 ESP32-S3 硬件设计指南「Keepout Zone for ESP32-S3 Module's Antenna」（官方图数值，2026-12-06 下载核对）：
#   天线不能伸出板边时：馈点贴板边（模组侧缘距板边 Max 2、天线顶端距板边 Max 1），
#   切掉天线【另一侧】Min 15mm 宽、天线【下方】6mm 深的底板；模组不得放在板中心四面挖空。
#   用户决定（2026-12-06）：板内 + 切割净空区。
MCU_EDGE_GAP_MM = 1.69                   # 模组馈点侧缘（本体右缘）距板右边：官方 Max 2 ✓。
                                         # 用户决定 2026-12-06（方案 A）：1.0 时右列 20 pin 无出线通道（焊盘右缘距板边 0.63mm 放不下过孔），
                                         # 1.69 让「焊盘右缘 + 6 + 过孔半径 10 + 6 + 板边 20mil」刚好放一列过孔（由 _u1_via_channel_ok 断言）
ANT_CUT_SIDE_MM = 15.0                   # 官方 Min 15：天线另一侧切割宽度
ANT_CUT_DEPTH_MM = 6.0                   # 官方 6：天线下方切割深度
J1_X_MM = 160.0                          # USB-C 与主控同列
J1_ROT = 180                             # 口部朝板外（TYPE-C-31-M-12：口部在 −y，信号脚在 +y）
J1_MOUTH_EXT_MM = 1.0                    # 口部伸出板顶（用户决定 2026-12-06）
J1_MOUTH_Y_MM = -5.221                   # 口部相对本体原点 y（bodyBBox minY，rot=0）
J1_BACK_Y_MM = 2.789                     # 本体后端相对原点 y
J1_SIG_PAD_Y_MM = 2.475                  # 信号脚列相对原点 y（rot=0）

# 右下区电源 / 背光 / 复位 / 调试测试盘（x, y 单位 mm；ECR-003 + ECR-004 #44 定稿，2026-12-12）
# 约束：
#   - 左界 x_min ≥ 115.8mm（ECR-004 S5 col5 二极管右缘 114.77 + 1.0，断言 R 守）
#   - 网格：相邻器件满足 |dx| ≥ 5mm 或 |dy| ≥ 5mm（用户决定 2026-12-06，断言 J 守）；
#     同行两颗 C0805 真实 bodyBBox 宽 4.08mm → 水平中心距取 6.0mm（净缝 1.92mm ≥ 1.0）
#   - 信号流零交叉：左块 U2(AMS1117)+C1/C6(VBUS)+C2/C3(3V3)；中块 U3(BCR401UW6)+R4(18Ω)+Q1(AO3400A)+R7(10k)；
#     右块 R1/C4/TP2(EN)+C5(U1去耦)+TP1(BOOT 正对 U1.27)
POWER_GRID_MM = 5.0
POWER_ROW_Y = (25.0, 19.0, 14.0)         # 参考行高（从上到下）
POWER_PLACE = {
    "U2":  (121.0, 22.0, 0),             # AMS1117-3.3 SOT-223: p3 VBUS(+2.97,+2.30), p2/p4 3V3, p1 GND
    "C1":  (130.0, 25.0, 0),             # VBUS 100nF (p1 VBUS 朝左对 U2.3)
    "C6":  (130.0, 20.0, 0),             # VBUS 10uF  (p1 VBUS 朝左对 U2.3，ECR-003)
    "C2":  (119.0, 14.0, 0),             # 3V3 100nF  (p1 3V3 正对 U2.4)
    "C3":  (125.0, 14.0, 0),             # 3V3 10uF   (p1 3V3 正对 U2.2；距 C2 6.0mm 留缝 1.92mm)
    "U3":  (137.0, 25.0, 0),             # BCR401UW6-7 SOT-26（正对 LCD1 LEDK/VBUS x 136.45–137.15）
    "R4":  (143.0, 25.0, 0),             # 18Ω REXT (ECR-003)
    "Q1":  (137.0, 19.0, 270),           # AO3400A SOT-23: p3 BL_SW 朝上对 U3.1，p1 BL_EN 在左下（断言 S）
    "R7":  (137.0, 14.0, 180),           # 10k BL_EN 下拉: p2 BL_EN 在左对 Q1.1，p1 GND 在右对 Q1.2（断言 S）
    "R1":  (143.0, 19.0, 0),             # 10k EN 上拉: p1 3V3 在左，p2 EN 在右
    "C4":  (143.0, 14.0, 180),           # 100nF EN 电容: p1 EN 在右对齐 R1.2，p2 GND 在左
    "C5":  (148.0, 10.0, 0),             # U1 3V3 去耦（天线切割区 y=6 上方，距切边 ≥ 2.5mm）
    "TP1": (150.0, 24.14, 0),            # BOOT 裸板测试盘（正对 U1.27 BOOT 154.43,24.14，ECR-003）
    "TP2": (143.0, 9.0, 0),              # EN 裸板测试盘（C4 正下方，切割区 y=6 上方，ECR-003）
}
BACKLIGHT_PARTS = ("U3", "R4", "Q1", "R7")
DEBUG_PARTS = ("TP1", "TP2")
# USB/CC 电阻列的「从上到下」顺序必须与 J1 脚「从左到右」顺序一致（走线从 J1 下方扇出向右下，不交叉）：
#   J1 脚：A5 CC1 | B7/A7 DN | A6/B6 DP | B5 CC2  →  R 列：R5(CC1) 最上、R2(DP)、R3(DN)、R6(CC2) 最下
#   教训（布线 v2e）：原顺序 R2/R3/R5/R6 让 CC1 从最左脚跨过 DN/DP 到第三个电阻，两层无解。
USB_RES_ORDER = ("R5", "R2", "R3", "R6")
USB_RES_X_MM, USB_RES_Y = 169.5, (30.0, 38.0, 46.0, 54.0)   # 屏幕右侧竖放，间距 8mm
USB_RES_ROT = {"R2": 270, "R3": 270, "R5": 90, "R6": 90}
# USB 串联电阻（R2 DP / R3 DN）留在芯片侧列：Espressif 硬件设计指南要求串阻靠近芯片。
USB_SERIES = ("R2", "R3")
# CC 下拉（R5 CC1 / R6 CC2，5.1k）放到 J1 正下方（用户决定 2026-12-07「布线前先改布局」）：
#   规范一致要求 CC 走线短、5.1k 就近接口（捷配/小迈/pcbwiki/pcbeditor）；原在 y 30/54mm 离 J1 15–38mm。
#   x 与各自 CC 脚对齐（由 J1 焊盘读数推导，见 _cc_res_place），CC 脚在左 CC 电阻就在左 → 走线不交叉。
#   rot=270：pad1(CC) 在上接 J1 扇出过孔、pad2(GND) 在下（rot=90 时 pad1 在下，comps 实测 rel −39.4）。
#   y：电阻 pad1 上缘距 J1 扇出最低过孔（DP 孔 y=66.07mm）≥ 1mm；下方 y<62mm 无器件。
CC_RES_Y_MM = 62.5  # 下移 0.5mm 使 R0805 真实 bodyBBox 上缘(64.34)距 J1 扇出过孔下缘(65.77)留缝 1.43mm ≥ 1.0
CC_RES_ROT = 270
CC_RES_TOP_GAP_MM = 1.0         # CC 电阻 pad 上缘到 J1 扇出最低过孔盘下缘（两颗最小中心距由 pad 包围盒宽 + DFM_SMD_GAP 推导）


def _rot(x, y, deg):
    """逆时针旋转（与编辑器 rotation 实测一致）。"""
    r = math.radians(deg)
    return x * math.cos(r) - y * math.sin(r), x * math.sin(r) + y * math.cos(r)


def rot_bbox(b, deg):
    """把相对包围盒 (minX,minY,maxX,maxY) 旋转后取新的轴对齐包围盒。"""
    pts = [_rot(b[0], b[1], deg), _rot(b[2], b[1], deg), _rot(b[2], b[3], deg), _rot(b[0], b[3], deg)]
    return min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)


def pad_bbox(p, cx, cy):
    """焊盘包围盒（mil，相对器件原点）。RECT/OVAL/ELLIPSE 用 w/h；POLYGON 用顶点；孔径取大。

    【2026-12-12 修复】必须计入焊盘自身的旋转角 p["rot"]。
      教训（ECR-005 A4 布局）：U1 顶排焊盘在封装里 rot=90（局部 59.05×35.43），器件 rot=180 → 读数 rot=-90，
      实际占位是 35.43(x) × 59.05(y)。旧实现只按局部 w/h 当轴对齐处理，给出 59.10×35.40，
      使 U1 顶排焊盘上缘从 1030.23 少算成 1018.40（差 11.82 mil = 0.300 mm）——A4 的 y 位置会整体偏低，
      按旧值摆放两颗 R0805 会压到 U1 顶排焊盘上缘。pcb_route.py::_pad_shape 早已用三角外接矩形公式
      处理过同类问题（2026-12-12 真 DRC 抓到 Q1_3 / D35_2），本函数当时漏改，这里补齐。
      注意：p["rot"] 已含「封装内旋转 + 器件旋转」，不能再叠加 c["rot"]。"""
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
    rot = p.get("rot")
    if rot:
        rad = math.radians(rot)
        cr, sr = abs(math.cos(rad)), abs(math.sin(rad))
        w, h = w * cr + h * sr, w * sr + h * cr
    hw, hh = w / 2, h / 2
    return p["x"] - cx - hw, p["y"] - cy - hh, p["x"] - cx + hw, p["y"] - cy + hh


def pads_bbox(c):
    """器件焊盘包围盒（mil，相对器件原点，**rot=0**）。

    读数 comps 里的焊盘坐标是器件**当时** rot 下的状态（约定传布局前读回，但那时器件可能带着上一轮布局的 rot≠0）。
    这里先按 −c["rot"] 把每个焊盘转回 rot=0（中心按点旋转、RECT/OVAL/ELLIPSE 的 w/h 在 90° 奇数倍时互换），
    再取轴对齐包围盒。调用方统一 `rot_bbox(bbox, 目标rot)`。
    【2026-12-07 bug 修复】此前直接用读数坐标、docstring 却声称 rot=0：R5/R6 读数 rot=90 → 得到「上下排」bbox，
    再 rot_bbox(…,270) 转成「左右排」宽 133mil → 误判两颗 0805 最小中心距 172mil > A5/B5 脚距 118 → 各外推 27mil，
    CC 直落线被迫斜出 27mil 擦到相邻宽 TH 脚（route_v14/v15 自检抓到 4.8 < 6）。真实最小中心距 = 44.6 + 39.4 = 84mil，不需要外推。
    """
    xs, ys = [], []
    rot = c.get("rot", 0) or 0
    for p in c["pads"]:
        b = pad_bbox(p, c["x"], c["y"])
        if rot % 360 == 0:
            xs += [b[0], b[2]]; ys += [b[1], b[3]]; continue
        # 焊盘中心的相对坐标按 −rot 转回 rot=0；尺寸按 90° 奇数倍互换
        cxr, cyr = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        hw, hh = (b[2] - b[0]) / 2, (b[3] - b[1]) / 2
        if round(rot / 90) % 2 == 1:
            hw, hh = hh, hw
        px, py = _rot(cxr, cyr, -rot)
        xs += [px - hw, px + hw]; ys += [py - hh, py + hh]
    return min(xs), min(ys), max(xs), max(ys)


def _pad_rel0(c, p):
    """焊盘中心相对器件原点的坐标（mil，**归一化到 rot=0**）。
    教训（#44 importChanges）：importChanges 后 SW00 在读数里带 rot=180°，直接用 (p.x - c.x) 会把引脚坐标整体反号。
    所有依赖输入 comps 焊盘相对坐标的逻辑一律经本函数归一化，保证全量规划对输入 rot 幂等。"""
    rot = c.get("rot", 0) or 0
    dx, dy = p["x"] - c["x"], p["y"] - c["y"]
    return (dx, dy) if rot % 360 == 0 else _rot(dx, dy, -rot)


def _pad_bbox0(c, p):
    """单个焊盘的相对包围盒（mil，**归一化到 rot=0**）。"""
    b = pad_bbox(p, c["x"], c["y"])
    rot = c.get("rot", 0) or 0
    if rot % 360 == 0:
        return b
    cxr, cyr = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    hw, hh = (b[2] - b[0]) / 2, (b[3] - b[1]) / 2
    if round(rot / 90) % 2 == 1:
        hw, hh = hh, hw
    px, py = _rot(cxr, cyr, -rot)
    return px - hw, py - hh, px + hw, py + hh


def _pad_abs_at(c, p, pl):
    """按规划结果 pl={x,y,rot} 计算焊盘的绝对中心坐标（mil）。"""
    r0x, r0y = _pad_rel0(c, p)
    rx, ry = _rot(r0x, r0y, pl["rot"])
    return pl["x"] + rx, pl["y"] + ry


def _pad_bbox_abs_at(c, p, pl):
    """按规划结果 pl={x,y,rot} 计算焊盘的绝对轴对齐包围盒（mil）。"""
    rb = rot_bbox(_pad_bbox0(c, p), pl["rot"])
    return pl["x"] + rb[0], pl["y"] + rb[1], pl["x"] + rb[2], pl["y"] + rb[3]


def self_test():
    """旋转方向自检：用 4.1.126 实测点（R6 rot=90）。"""
    x, y = _rot(-39.4, 0.0, 90)
    assert abs(x) < 0.01 and abs(y + 39.4) < 0.01, "rotation 方向自检失败：编辑器若是顺时针，改 _rot 符号"


def _derive_key_origin(bodies):
    """轴体本体相对轴心的包围盒 (xmin, ymin, xmax, ymax) mm，rot=0。
    用厂商规格 SW_BODY_MM（以轴心为中心）。不再用库 bodyBBox 推机械边距（它以封装原点为基准，中心偏轴心 7.8mm，见 SW_BODY_MM 注释）；
    但仍回读库 bodyBBox 并把「框中心相对轴心偏移」写进返回值，供调用方报警与留证。"""
    h = SW_BODY_MM / 2
    fb = (bodies.get("footprints", {}) or {}).get("SW00") or {}
    sw = fb.get("body_mm") or [0, 0, 0, 0]
    lib_center_rel_axis = ((sw[0] + sw[2]) / 2 - SW_AXIS[0], (sw[1] + sw[3]) / 2 - SW_AXIS[1])
    return (-h, -h, h, h), lib_center_rel_axis


def npth_rel_axis(holes_spec):
    """NPTH 相对轴心 [(dx, dy, drill_mm)]，几何从 data/mx_switch_5pin_holes.json 读（孔位是相对立创封装原点的 mm）。"""
    c = holes_spec["holes_mm"]["center"]
    out = []
    for k in ("center", "fixA", "fixB"):
        hh = holes_spec["holes_mm"][k]
        if hh.get("plated"):
            continue
        out.append((hh["x"] - c["x"], hh["y"] - c["y"], hh["drill"]))
    return out


def plan(comps, keymap, bodies, coppers, holes_spec, freeze=None):
    """返回 (place{d: {x,y,rot,group,bbox_mil,kind}}, issues[list[str]], meta)。bbox 为绝对 mil 轴对齐包围盒。

    freeze（ECR-002）：{位号: comps 条目} —— 这些器件【不动】，直接沿用板上现值 x/y/rot，bbox 由 comps 焊盘重新算。
      用于「只动某几颗、其余保持」的变更单（用户约束「只重新布局二极管」）。
      好处：① 不依赖「布局前读数」这种易错前提（教训：拿布局后读数当输入，R5/R6 推导反了 3 条断言失败）；
            ② 变更范围由代码显式列出，diff 可逐项解释。
      冻结件仍参与全部间距/板框断言（挪了邻居要能抓到）。"""
    by = {c["d"]: c for c in comps}
    place, issues = {}, []
    W, H = BOARD_W_MM / MIL, BOARD_H_MM / MIL
    mm = lambda v: v / MIL
    notes = []
    freeze = dict(freeze or {})

    def _body_entry(d):
        """查封装本体条目：优先按封装名查 bodies['by_fp']（避免 C2..C6/R2..R7 退化为焊盘框），再按位号查 bodies['footprints']。"""
        fp_name = (by.get(d) or {}).get("fp") or ""
        if fp_name:
            fb = (bodies.get("by_fp") or {}).get(fp_name)
            if fb:
                return fb
        return (bodies.get("footprints") or {}).get(d)

    def body_of(d, fallback):
        fb = _body_entry(d)
        if fb:
            return [fb["body_mm"][0] / MIL, fb["body_mm"][1] / MIL, fb["body_mm"][2] / MIL, fb["body_mm"][3] / MIL]
        return fallback

    def put(d, x, y, rot, group, rel_bbox, kind):
        b = rot_bbox(rel_bbox, rot)
        place[d] = {"x": x, "y": y, "rot": rot % 360, "group": group, "kind": kind,
                    "bbox_mil": [x + b[0], y + b[1], x + b[2], y + b[3]]}

    def put_frozen(d, c, group, kind):
        """冻结件：x/y/rot 沿用 comps 现值；bbox 优先用库 bodyBBox（本体，含 J1 口部），没有本体条目的用焊盘绝对坐标包围盒。
        教训（selftest 正例抓到）：第一版只用焊盘包围盒 → J1 口部（在本体上、不是焊盘）丢了，断言 F 报「口部未伸出板顶」。
        焊盘绝对坐标由 read_pcb 给出、已含器件当前 rotation（eda_cli docstring）。
        轴体不在这里放：它需要 axis_mil/obstacles_mil/npth_mil，见下方键区循环对 freeze 的分支。"""
        fb = _body_entry(d)
        if fb:
            b = rot_bbox([fb["body_mm"][0] / MIL, fb["body_mm"][1] / MIL, fb["body_mm"][2] / MIL, fb["body_mm"][3] / MIL], c["rot"])
        else:
            xs, ys = [], []
            for p_ in c["pads"]:
                bb = pad_bbox(p_, c["x"], c["y"])
                xs += [c["x"] + bb[0], c["x"] + bb[2]]; ys += [c["y"] + bb[1], c["y"] + bb[3]]
            b = [min(xs) - c["x"], min(ys) - c["y"], max(xs) - c["x"], max(ys) - c["y"]]
        place[d] = {"x": c["x"], "y": c["y"], "rot": c["rot"] % 360, "group": group, "kind": kind, "frozen": True,
                    "bbox_mil": [c["x"] + b[0], c["y"] + b[1], c["x"] + b[2], c["y"] + b[3]]}

    # ---- 键区几何（全部从数据推导）----
    sw_rel, lib_center_rel_axis = _derive_key_origin(bodies)    # (xmin, ymin, xmax, ymax) 相对轴心 mm（厂商规格）
    if math.hypot(*lib_center_rel_axis) > 0.5:
        notes.append(f"库封装 bodyBBox 中心偏离轴心 {lib_center_rel_axis[0]:.2f},{lib_center_rel_axis[1]:.2f} mm（不可用于机械边距，已改用厂商规格 {SW_BODY_MM}mm）")
    rows, cols = keymap["rows"], keymap["cols"]
    KX0 = DFM_CONN_TO_EDGE_MM - sw_rel[0]                        # 左列轮廓左边 = DFM_CONN_TO_EDGE
    KY0 = DFM_CONN_TO_EDGE_MM - sw_rel[1] + (rows - 1) * 19.05   # 底行轮廓底边 = DFM_CONN_TO_EDGE
    H_expected = KY0 + sw_rel[3] + DFM_CONN_TO_EDGE_MM            # 顶行轮廓顶边 + 边距
    if not (0 <= BOARD_H_MM - H_expected <= 0.25):
        issues.append(f"BOARD_H_MM={BOARD_H_MM} 与键区推导值 {H_expected:.2f} 不一致（板高应 = 顶行本体顶边 + 边距，向上取到 0.2mm 栅格；改常量，不要手调）")
    sw_axis = _rot(SW_AXIS[0] / MIL, SW_AXIS[1] / MIL, SW_ROT)     # mm → mil（曾漏除 MIL：原点偏 25/150mil，轴心离栅格）
    # 轴体真实障碍（相对轴心，单位 mil）：2 个引脚焊盘（圆）+ 3 个多层铜圆（圆，坐标从 coppers 数据换算）。
    # 教训：这里曾 mm − mil 混算（pads 相对坐标转了 mm，sw_axis 却是 mil），obstacles 全飞到板外，
    # 断言 I 拿假障碍比较自然「全过」。本脚本内几何量统一用 mil，mm 只在常量声明处出现。
    sw_pads_rel = []
    for p_ in by["SW00"]["pads"]:
        if p_.get("met") is False and not (p_.get("n") or ""):
            continue        # 封装内 NPTH 不是铜障碍（孔的净空由 npth_rel / 断言 M 管，布线时 pcb_route 按 NPTH_EXTRA 登记）
        r0x, r0y = _pad_rel0(by["SW00"], p_)
        px = r0x - sw_axis[0]
        py = r0y - sw_axis[1]
        dia = max(p_["pad"][1], p_["pad"][2])
        sw_pads_rel.append((px, py, dia / 2))
    # 封装内多层铜圆：封装修正（fix_mx_footprint.py）后 SW 封装已无 FILL 铜圆，circles 应为空。
    # 数据文件里若还留着旧铜圆，这里会继续把它当障碍画在旧位置（假轴心），所以下面断言：封装已修正（有 NPTH pad）时 circles 必须为空。
    cu = coppers["footprints"]["SW-TH_MX1A-11NW"]["circles"]
    has_npth_in_fp = any(p_.get("met") is False and not (p_.get("n") or "") for p_ in by["SW00"]["pads"])
    if has_npth_in_fp and cu:
        issues.append(f"SW 封装已含 NPTH（已修正），但 --coppers 里仍有 {len(cu)} 个旧铜圆——请把 data/footprint_coppers.json 的 SW circles 清空后重跑（旧铜圆画在假轴心位置，是假障碍）")
    sw_cu_rel = [(c["cx"] - sw_axis[0], c["cy"] - sw_axis[1], c["r"]) for c in cu]
    sw_obstacles_rel = sw_pads_rel + sw_cu_rel            # [(cx, cy, r)] 相对轴心，mil
    npth_rel = npth_rel_axis(holes_spec)                  # [(dx, dy, drill_mm)] NPTH 相对轴心，mm

    # ---- ① 键区 rows×cols：轴心对齐 19.05 栅格。rot=0 时轴心 = 原点 + SW_AXIS → 原点 = 轴心 − SW_AXIS
    sw_bbox_rel_mil = [mm(sw_rel[0]), mm(sw_rel[1]), mm(sw_rel[2]), mm(sw_rel[3])]
    for k in keymap["keys"]:
        axis_x, axis_y = KX0 / MIL + k["col"] * PITCH, KY0 / MIL - k["row"] * PITCH
        d = f"SW{k['row']}{k['col']}"
        ox, oy = axis_x - sw_axis[0], axis_y - sw_axis[1]
        if d in freeze:
            # 冻结轴体：原点/旋转沿用板上现值；轴心由「原点 + SW_AXIS 经当前 rot」反推（与断言 C2 同式）。
            # 必须用反推值而不是栅格公式值——两者若不一致说明板上的轴体不在栅格上，断言 C 会报。
            c = freeze[d]
            axis_x = c["x"] + _rot(sw_axis[0], sw_axis[1], c["rot"])[0]
            axis_y = c["y"] + _rot(sw_axis[0], sw_axis[1], c["rot"])[1]
            ox, oy = c["x"], c["y"]
            sw_rot = c["rot"] % 360
        else:
            sw_rot = SW_ROT
        place[d] = {"x": ox, "y": oy, "rot": sw_rot, "group": "matrix", "kind": "switch",
                    "axis_mil": [axis_x, axis_y],
                    "bbox_mil": [axis_x + sw_bbox_rel_mil[0], axis_y + sw_bbox_rel_mil[1],
                                 axis_x + sw_bbox_rel_mil[2], axis_y + sw_bbox_rel_mil[3]],
                    "obstacles_mil": [[axis_x + _rot(o[0], o[1], sw_rot)[0], axis_y + _rot(o[0], o[1], sw_rot)[1], o[2]] for o in sw_obstacles_rel],
                    "npth_mil": [[axis_x + _rot(mm(o[0]), mm(o[1]), sw_rot)[0], axis_y + _rot(mm(o[0]), mm(o[1]), sw_rot)[1], o[2]] for o in npth_rel]}
                    # npth_mil: [[cx, cy, drill_mm]] 轴体 NPTH 绝对 mil（断言 M 用；几何来自 data/mx_switch_5pin_holes.json）
        put(f"D{k['row']}{k['col']}", axis_x + mm(DIODE_OFF_MM[0]), axis_y + mm(DIODE_OFF_MM[1]), DIODE_ROT, "matrix",
            [-D_PAD_HALF_MM[0] / MIL, -D_PAD_HALF_MM[1] / MIL, D_PAD_HALF_MM[0] / MIL, D_PAD_HALF_MM[1] / MIL], "diode")

    # ---- 冻结件（ECR-002）：非轴体、非二极管的器件若在 freeze 里，直接沿用现值，跳过下面 ②–⑤ 的推导
    def _frozen_group(d):
        return {"U1": ("mcu", "mcu"), "LCD1": ("lcd", "lcd"), "J1": ("usb", "connector")}.get(d, ("power", "passive"))

    # ---- ② USB-C：rot=180，口部（−y → +y）伸出板顶 J1_MOUTH_EXT_MM
    j1_body = body_of("J1", pads_bbox(by["J1"]))
    jy = H + mm(J1_MOUTH_EXT_MM) - mm(-J1_MOUTH_Y_MM)          # rot180 后口部 y = 原点 + 5.221
    if "J1" in freeze:
        put_frozen("J1", freeze["J1"], "usb", "connector")
    else:
        put("J1", J1_X_MM / MIL, jy, J1_ROT, "usb", j1_body, "connector")

    # ---- ③ 主控：rot=180，天线朝板下沿；馈点侧缘距板右边 MCU_EDGE_GAP_MM（官方 Max 2），天线顶端齐板底（官方 Max 1）
    u1_body = body_of("U1", pads_bbox(by["U1"]))
    rb = rot_bbox(u1_body, MCU_ROT)
    if "U1" in freeze:
        put_frozen("U1", freeze["U1"], "mcu", "mcu")
        rb = [place["U1"]["bbox_mil"][0] - place["U1"]["x"], place["U1"]["bbox_mil"][1] - place["U1"]["y"],
              place["U1"]["bbox_mil"][2] - place["U1"]["x"], place["U1"]["bbox_mil"][3] - place["U1"]["y"]]
    else:
        put("U1", (BOARD_W_MM - MCU_EDGE_GAP_MM - rb[2] * MIL) / MIL, -rb[1], MCU_ROT, "mcu", u1_body, "mcu")
    keepout = [place["U1"]["x"] + rb[0], place["U1"]["y"] + rb[1], place["U1"]["x"] + rb[2], place["U1"]["y"] + rb[1] + mm(MCU_KEEPOUT_DEPTH_MM)]
    # 天线净空切割区（官方图）：天线另一侧（左）ANT_CUT_SIDE_MM 宽、板底起 ANT_CUT_DEPTH_MM 深。板框在此挖掉。
    cutouts = [[keepout[0] - mm(ANT_CUT_SIDE_MM), 0.0, keepout[0], mm(ANT_CUT_DEPTH_MM)]]

    # ---- ④ 屏幕：屏体在焊盘上方（rot=0）；屏顶 = J1 本体后端 − LCD_TOP_GAP_MM
    lcd_body = body_of("LCD1", pads_bbox(by["LCD1"]))
    lcd_top = (place["J1"]["bbox_mil"][1]) - mm(LCD_TOP_GAP_MM)
    if "LCD1" in freeze:
        put_frozen("LCD1", freeze["LCD1"], "lcd", "lcd")
    else:
        put("LCD1", LCD_X_MM / MIL, lcd_top - lcd_body[3], 0, "lcd", lcd_body, "lcd")

    # ---- ⑤ 电源 / 背光 / 复位 / 调试测试盘 / USB 电阻
    for d, (x, y, r) in POWER_PLACE.items():
        if d not in by:
            continue
        grp = "backlight" if d in BACKLIGHT_PARTS else ("debug" if d in DEBUG_PARTS else "power")
        if d in freeze:
            put_frozen(d, freeze[d], grp, "passive")
        else:
            put(d, x / MIL, y / MIL, r, grp, body_of(d, pads_bbox(by[d])), "passive")
    for d, y in zip(USB_RES_ORDER, USB_RES_Y):
        if d in USB_SERIES and d in by:
            if d in freeze:
                put_frozen(d, freeze[d], "usb", "passive")
            else:
                put(d, USB_RES_X_MM / MIL, y / MIL, USB_RES_ROT[d], "usb", body_of(d, pads_bbox(by[d])), "passive")
    # CC 下拉 R5/R6：J1 正下方，x 与各自 CC 脚对齐（从 J1 焊盘读数经 _pad_rel0 归一化后推导）。
    #   两颗若靠得太近（本体/焊盘包围盒宽 + DFM_SMD_GAP），围绕中点对称推开——保持与 J1 中心对称，走线仍不交叉。
    cc_pin = {}
    if "R5" in freeze and "R6" in freeze:
        for d in ("R5", "R6"):
            put_frozen(d, freeze[d], "usb", "passive")
        cc_pin_delta = 0.0
        notes.append("R5/R6 冻结（沿用板上现值，不从 J1 焊盘重推）")
    else:
        for p_ in by["J1"]["pads"]:
            if p_.get("n") in ("A5", "B5"):
                px_, _py_ = _pad_abs_at(by["J1"], p_, place["J1"])
                cc_pin["R5" if p_.get("n") == "A5" else "R6"] = px_
        assert len(cc_pin) == 2, f"J1 封装里找不到 A5/B5（CC1/CC2）焊盘：{sorted(cc_pin)}"
        _rb = rot_bbox(body_of("R5", pads_bbox(by["R5"])), CC_RES_ROT)
        cc_min_pitch = (_rb[2] - _rb[0]) + mm(DFM_SMD_GAP_MM + 0.01)   # 旋转后真实本体宽 + 贴片间距（+0.01mm 消浮点擦边）
        _lo, _hi = ("R6", "R5") if cc_pin["R6"] < cc_pin["R5"] else ("R5", "R6")
        cc_pin_delta = 0.0
        if cc_pin[_hi] - cc_pin[_lo] < cc_min_pitch:
            _mid = (cc_pin[_hi] + cc_pin[_lo]) / 2
            cc_pin_delta = (cc_min_pitch - (cc_pin[_hi] - cc_pin[_lo])) / 2
            cc_pin[_lo], cc_pin[_hi] = _mid - cc_min_pitch / 2, _mid + cc_min_pitch / 2
        for d in ("R5", "R6"):
            put(d, cc_pin[d], CC_RES_Y_MM / MIL, CC_RES_ROT, "usb", body_of(d, pads_bbox(by[d])), "passive")
        if cc_pin_delta:
            notes.append(f"CC 下拉 R5/R6 放 J1 正下方 y={CC_RES_Y_MM}mm rot={CC_RES_ROT}（CC 脚朝上）；"
                         f"两脚距小于最小中心距 {cc_min_pitch:.1f}mil → 围绕中点各外推 {cc_pin_delta:.1f}mil")
        else:
            notes.append(f"CC 下拉 R5/R6 放 J1 正下方 y={CC_RES_Y_MM}mm rot={CC_RES_ROT}，与 CC 脚 x 对齐")

    # ================= 断言（清单见 pcb-rules.md §12.4）=================
    names = sorted(place)
    def gap(a, b):
        """两个轴对齐矩形的间距（相交为负）。"""
        return max(a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3]) * MIL
    # A. 全部在板框内
    for d in names:
        b = place[d]["bbox_mil"]
        # 左/下也留 0.5mil 容差（与右/上对称）。教训（ECR-002 冻结模式）：板上 y 由 mm 换算而来，回算有 1e-6mm 残差，
        #   U1 天线顶端「齐板底」被 −1e-06 判成超出板框——浮点擦边，不是几何问题。
        if d != "J1" and (b[0] < -0.5 or b[1] < -0.5 or b[2] > W + 0.5 or b[3] > H + 0.5):
            issues.append(f"{d} 超出板框：bbox mm x[{b[0]*MIL:.1f},{b[2]*MIL:.1f}] y[{b[1]*MIL:.1f},{b[3]*MIL:.1f}]，板 {BOARD_W_MM}×{BOARD_H_MM}")
    # A2. 本体距板边：接插件/按键 DFM_CONN_TO_EDGE_MM，其余 DFM_BODY_TO_EDGE_MM；J1 只查左右下三边（口部伸出板顶）；
    #     U1 不走这里，按乐鑫官方摆法单独断言（K）
    for d in names:
        if d == "U1":
            continue
        b = place[d]["bbox_mil"]
        lim = DFM_CONN_TO_EDGE_MM if place[d]["kind"] in ("switch", "connector") else DFM_BODY_TO_EDGE_MM
        edges = {"左": b[0] * MIL, "右": (W - b[2]) * MIL, "下": b[1] * MIL}
        if d != "J1":
            edges["上"] = (H - b[3]) * MIL
        for e, v in edges.items():
            if v < lim - 0.01:
                issues.append(f"{d} 本体距{e}边 {v:.2f}mm < {lim}mm")
    # B. 本体两两不重叠（R8 无豁免；ECR-004 废除旧的 diode↔switch 豁免——轴体塑料下壳离板仅 0.22/0.49mm < 二极管高 1.45mm）
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a, b = names[i], names[j]
            if gap(place[a]["bbox_mil"], place[b]["bbox_mil"]) < 0:
                issues.append(f"{a} 与 {b} 本体重叠")
    # B2. 贴片间距：SMD↔SMD ≥ DFM_SMD_GAP_MM（含轴体时按 DFM_SMD_TO_TH，但轴体不在此查，见 I）；大件 ↔ 任意 ≥ BIG_GAP
    smd = [d for d in names if place[d]["kind"] in ("passive", "diode")]
    for i in range(len(smd)):
        for j in range(i + 1, len(smd)):
            a, b = smd[i], smd[j]
            g = gap(place[a]["bbox_mil"], place[b]["bbox_mil"])
            if g < DFM_SMD_GAP_MM - 1e-6:
                issues.append(f"{a} 与 {b} 贴片间距 {g:.2f}mm < {DFM_SMD_GAP_MM}mm")
    big = [d for d in names if place[d]["kind"] in ("lcd", "mcu", "connector")]
    for d in big:
        for e in names:
            if e == d:
                continue
            g = gap(place[d]["bbox_mil"], place[e]["bbox_mil"])
            if g < BIG_GAP_MM - 1e-6:
                issues.append(f"{d} 与 {e} 间隙 {g:.2f}mm < {BIG_GAP_MM}mm")
    # C. 轴心在 19.05 栅格上，键数 = rows×cols
    n_keys = 0
    for k in keymap["keys"]:
        d = f"SW{k['row']}{k['col']}"
        if d not in place:
            issues.append(f"{d} 不在布局里"); continue
        n_keys += 1
        ax, ay = place[d]["axis_mil"]
        if abs((ax - KX0 / MIL) / PITCH - k["col"]) > 1e-6 or abs((KY0 / MIL - ay) / PITCH - k["row"]) > 1e-6:
            issues.append(f"{d} 轴心 ({ax:.1f},{ay:.1f}) 不在 19.05 栅格")
        # C2. 从「写入 EDA 的原点 + 封装内轴心偏移」反推轴心，必须与 axis_mil 一致（教训：sw_axis 曾漏除 MIL，
        #     axis_mil 由 KX0/KY0 直接算出所以 C 抓不到，但写进 EDA 的原点错了 25/150mil）
        fx = place[d]["x"] + _rot(SW_AXIS[0] / MIL, SW_AXIS[1] / MIL, place[d]["rot"])[0]
        fy = place[d]["y"] + _rot(SW_AXIS[0] / MIL, SW_AXIS[1] / MIL, place[d]["rot"])[1]
        if abs(fx - ax) > 0.01 or abs(fy - ay) > 0.01:
            issues.append(f"{d} 原点+SW_AXIS 反推轴心 ({fx:.1f},{fy:.1f}) ≠ axis_mil ({ax:.1f},{ay:.1f})")
    if n_keys != rows * cols:
        issues.append(f"键数 {n_keys} ≠ {rows}×{cols}")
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
    # F. USB-C 朝外（pcb-rules §12.3）：rot / 信号脚在板内 / 外壳孔距板边 / 口部伸出
    if place["J1"]["rot"] != 180:
        issues.append(f"J1 rot={place['J1']['rot']} ≠ 180（口部朝板内）")
    for p_ in by["J1"]["pads"]:
        pb_ = _pad_bbox_abs_at(by["J1"], p_, place["J1"])
        top = pb_[3]
        kind = "外壳孔" if (p_["hole"] and p_["hole"][0] == "SLOT") else "焊盘"
        if top > H - mm(DFM_COPPER_TO_EDGE_MM):
            issues.append(f"J1 {kind}上缘 y={top*MIL:.2f} 距板顶 {(H-top)*MIL:.2f}mm < {DFM_COPPER_TO_EDGE_MM}mm")
    mouth_y = place["J1"]["bbox_mil"][3]
    if mouth_y < H - 0.5:
        issues.append(f"J1 口部 y={mouth_y*MIL:.2f} 未伸出板顶 {BOARD_H_MM}mm")
    if place["J1"]["bbox_mil"][1] * MIL < DFM_BODY_TO_EDGE_MM:
        issues.append(f"J1 本体后端距板底 {place['J1']['bbox_mil'][1]*MIL:.2f}mm < {DFM_BODY_TO_EDGE_MM}mm")
    # G. 屏幕在键区右方、焊盘在屏体投影内；屏体右缘与电阻列留 ≥ 0.5mm
    lb = place["LCD1"]["bbox_mil"]
    kmax = max(place[f"SW{k['row']}{k['col']}"]["axis_mil"][0] for k in keymap["keys"]) + mm(sw_rel[2])
    if lb[0] <= kmax:
        issues.append(f"屏体左缘 {lb[0]*MIL:.1f} 未在键区右缘 {kmax*MIL:.1f} 右侧")
    r_left = min(place[d]["bbox_mil"][0] for d in USB_SERIES if d in place)
    if lb[2] + 0.5 / MIL > r_left:
        issues.append(f"屏体右缘 {lb[2]*MIL:.1f} 与电阻列左缘 {r_left*MIL:.1f} 间距 < 0.5mm")
    # N. CC 下拉 R5/R6 在 J1 正下方（用户决定 2026-12-07）：① x 与各自 CC 脚对齐且左右顺序一致（CC 脚左 → 电阻左，不交叉）
    #    ② 电阻 pad 上缘到 J1 扇出最低过孔盘下缘 ≥ CC_RES_TOP_GAP_MM
    #    ③ 两颗本体间距 ≥ DFM_SMD_GAP_MM
    #    ⑤ 朝向：CC 脚（接 J1）必须在 GND 脚上方（经 _pad_abs_at 统一换算，与输入 comps 旋转解耦）
    _j1_frozen = "J1" in freeze
    for d, pin in (("R5", "A5"), ("R6", "B5")):
        if d not in place:
            continue
        px = next((_pad_abs_at(by["J1"], p_, place["J1"])[0] for p_ in by["J1"]["pads"] if p_.get("n") == pin), None)
        _tol = cc_pin_delta + 0.5 if not _j1_frozen else 0.5
        if px is None or abs(place[d]["x"] - px) > _tol:
            issues.append(f"{d}({pin}) x={place[d]['x']*MIL:.2f}mm 未与 J1 {pin} 脚 x={(px or 0)*MIL:.2f}mm 对齐（允许外推 {_tol:.1f}mil）")
    if "R5" in place and "R6" in place:
        _a5x = next((_pad_abs_at(by["J1"], p_, place["J1"])[0] for p_ in by["J1"]["pads"] if p_.get("n") == "A5"), 0.0)
        _b5x = next((_pad_abs_at(by["J1"], p_, place["J1"])[0] for p_ in by["J1"]["pads"] if p_.get("n") == "B5"), 0.0)
        if (place["R5"]["x"] - place["R6"]["x"]) * (_a5x - _b5x) <= 0:
            issues.append("R5(CC1)/R6(CC2) 左右顺序与 J1 A5/B5 不一致")
        g = (place["R5"]["bbox_mil"][0] - place["R6"]["bbox_mil"][2]) * MIL
        if g < DFM_SMD_GAP_MM - 1e-6:
            issues.append(f"R5/R6 本体间距 {g:.2f}mm < {DFM_SMD_GAP_MM}mm")
    _sig = [p_ for p_ in by["J1"]["pads"] if p_.get("n") in ("A5", "A6", "A7", "B5", "B6", "B7")]
    if _sig:
        _sig_b = _pad_bbox_abs_at(by["J1"], _sig[0], place["J1"])
        _via_bot = _sig_b[1] - J1_FANOUT_MAX_STUB - 12.0
        for d in ("R5", "R6"):
            if d in place and (_via_bot - place[d]["bbox_mil"][3]) * MIL < CC_RES_TOP_GAP_MM:
                issues.append(f"{d} pad 上缘 y={place[d]['bbox_mil'][3]*MIL:.2f}mm 距 J1 扇出最低过孔下缘 {_via_bot*MIL:.2f}mm < {CC_RES_TOP_GAP_MM}mm")
    for d, cc_net in (("R5", "CC1"), ("R6", "CC2")):
        if d not in place:
            continue
        _rel = {(p_.get("net") or ""): _pad_abs_at(by[d], p_, place[d])[1] for p_ in by[d]["pads"]}
        if cc_net in _rel and "GND" in _rel and not _rel[cc_net] > _rel["GND"]:
            issues.append(f"{d} rot={place[d]['rot']}：{cc_net} 脚不在 GND 脚上方（CC 脚应朝上接 J1 扇出）")
    # H. 所有器件都有位置
    for c in comps:
        if c["d"] not in place:
            issues.append(f"{c['d']} 未规划位置")
    # I0. 障碍表自检：每个轴体的 obstacles 必须全部落在板框内，且焊盘圆 == 原点 + comps 焊盘相对坐标（经 _pad_rel0 归一化与目标旋转）。
    for d in [n for n in names if place[n]["kind"] == "switch"]:
        for (cx, cy, r) in place[d]["obstacles_mil"]:
            if not (0 <= cx <= W and 0 <= cy <= H):
                issues.append(f"{d} 障碍 ({cx:.0f},{cy:.0f}) 不在板框内（坐标换算错）")
        _sw_cu = [p_ for p_ in by["SW00"]["pads"] if not (p_.get("met") is False and not (p_.get("n") or ""))]
        exp = sorted((round(_pad_abs_at(by["SW00"], p_, place[d])[0], 1),
                      round(_pad_abs_at(by["SW00"], p_, place[d])[1], 1))
                     for p_ in _sw_cu)
        got = sorted((round(cx, 1), round(cy, 1)) for (cx, cy, r) in place[d]["obstacles_mil"][:len(sw_pads_rel)])
        if exp != got:
            issues.append(f"{d} 障碍表焊盘 {got} ≠ 由 comps 推导 {exp}")
    # I. 二极管 ↔ 轴体铜障碍：D 焊盘矩形与本键铜障碍 ≥ DFM_D_TO_PAD_MM，与其他键铜障碍 ≥ DFM_SMD_TO_TH_GAP_MM
    #    （塑料壳体不重叠由断言 B 守，壳体留缝 ≥ DFM_D_TO_SW_BODY_MM 由断言 O 守）
    for d in [n for n in names if place[n]["kind"] == "diode"]:
        key = "SW" + d[1:]
        db = place[d]["bbox_mil"]
        for (cx, cy, r) in place[key]["obstacles_mil"]:
            nx = min(max(cx, db[0]), db[2]); ny = min(max(cy, db[1]), db[3])
            dist = math.hypot(cx - nx, cy - ny) * MIL - r * MIL
            if dist < DFM_D_TO_PAD_MM - 1e-6:
                issues.append(f"{d} 与 {key} 障碍(圆心 {cx*MIL:.1f},{cy*MIL:.1f} r{r*MIL:.1f}) 间距 {dist:.2f}mm < {DFM_D_TO_PAD_MM}mm")
        for k in keymap["keys"]:
            sw = f"SW{k['row']}{k['col']}"
            if sw == key:
                continue
            for (cx, cy, r) in place[sw]["obstacles_mil"]:
                nx = min(max(cx, db[0]), db[2]); ny = min(max(cy, db[1]), db[3])
                dist = math.hypot(cx - nx, cy - ny) * MIL - r * MIL
                if dist < DFM_SMD_TO_TH_GAP_MM - 1e-6:
                    issues.append(f"{d} 与 {sw} 焊盘/铜圆 间距 {dist:.2f}mm < {DFM_SMD_TO_TH_GAP_MM}mm")
    # O/P/Q（ECR-004，用户批准 2026-12-12：二极管移至 S5 列间右侧 (+9.525, 0) rot=270°）。
    #   O：二极管焊盘框 ↔ 全板任意轴体塑料壳体（SW_BODY_MM=15.63）净缝 ≥ DFM_D_TO_SW_BODY_MM（防 I-017 下壳压件）
    #   P：二极管焊盘框 ↔ 全板任意轴体 NPTH 孔缘 ≥ DFM_D_TO_NPTH_MM
    #   Q：引脚朝向（K 网脚在 ROW 网脚下方）且 K 脚 → 本键 pad2 直线段距本键全部 NPTH 孔缘 ≥ 0.35mm（抓 rot=90 踩 fixA 孔与 ROW 穿 K 焊盘）
    all_sw = [f"SW{k['row']}{k['col']}" for k in keymap["keys"]]
    for d in [n for n in names if place[n]["kind"] == "diode"]:
        key = "SW" + d[1:]
        db = place[d]["bbox_mil"]
        # O. 二极管 ↔ 全部 24 颗轴体塑料壳体净缝 ≥ DFM_D_TO_SW_BODY_MM
        min_sw_g, min_sw_name = 999.0, ""
        for sw in all_sw:
            g_sw = gap(db, place[sw]["bbox_mil"])
            if g_sw < min_sw_g:
                min_sw_g, min_sw_name = g_sw, sw
        if min_sw_g < DFM_D_TO_SW_BODY_MM - 1e-6:
            issues.append(f"{d} 距 {min_sw_name} 轴体塑料壳体净缝 {min_sw_g:.3f}mm < {DFM_D_TO_SW_BODY_MM}mm（下壳离板仅 0.22/0.49mm，机械干涉风险）")
        # P. 二极管焊盘 ↔ 全板任意轴体 NPTH 孔缘 ≥ DFM_D_TO_NPTH_MM（圆-矩真实距离）
        for sw in all_sw:
            for (cx, cy, drill) in place[sw]["npth_mil"]:
                r_ = mm(drill) / 2
                nx = min(max(cx, db[0]), db[2]); ny = min(max(cy, db[1]), db[3])
                dist = math.hypot(cx - nx, cy - ny) * MIL - r_ * MIL
                if dist < DFM_D_TO_NPTH_MM - 1e-6:
                    issues.append(f"{d} 焊盘 ↔ {sw} NPTH Ø{drill} 孔缘 {dist:.3f}mm < {DFM_D_TO_NPTH_MM}mm")
        # Q. 引脚朝向（K 网脚在 ROW 网脚下方）+ K 脚 → pad2 直线段到本键全部 NPTH 孔缘净空 ≥ 0.35mm（扣线半宽 0.127）
        _dc = by[d]
        _k_rel = next(((p_["x"] - _dc["x"], p_["y"] - _dc["y"]) for p_ in _dc["pads"] if (p_.get("net") or "").startswith("K")), None)
        _r_rel = next(((p_["x"] - _dc["x"], p_["y"] - _dc["y"]) for p_ in _dc["pads"] if (p_.get("net") or "").startswith("ROW")), None)
        if _k_rel is None or _r_rel is None:
            issues.append(f"{d} comps 里找不到 K/ROW 网焊盘")
        else:
            _drot_src = _dc.get("rot", 0) or 0
            k0 = _rot(_k_rel[0], _k_rel[1], -_drot_src)
            r0 = _rot(_r_rel[0], _r_rel[1], -_drot_src)
            kx, ky = _rot(k0[0], k0[1], place[d]["rot"])
            rx, ry = _rot(r0[0], r0[1], place[d]["rot"])
            k_abs = (place[d]["x"] + kx, place[d]["y"] + ky)
            r_abs = (place[d]["x"] + rx, place[d]["y"] + ry)
            _pads_rel = sorted(place[key]["obstacles_mil"][:2], key=lambda o: -o[0])     # x 最大的是 pad2（网 K）
            px_, py_, pr_ = _pads_rel[0]
            vx_, vy_ = px_ - k_abs[0], py_ - k_abs[1]
            L2 = vx_ * vx_ + vy_ * vy_
            min_npth_clear = 999.0
            for (cx_, cy_, drill_) in place[key]["npth_mil"]:
                t_ = 0.0 if L2 == 0 else max(0.0, min(1.0, ((cx_ - k_abs[0]) * vx_ + (cy_ - k_abs[1]) * vy_) / L2))
                nearest = math.hypot(k_abs[0] + t_ * vx_ - cx_, k_abs[1] + t_ * vy_ - cy_)
                c_val = nearest * MIL - drill_ / 2.0 - 0.127
                if c_val < min_npth_clear:
                    min_npth_clear = c_val
            if not (k_abs[1] < r_abs[1] - 1e-3 and min_npth_clear >= 0.35):
                issues.append(
                    f"{d} rot={place[d]['rot']}：K 脚 y={k_abs[1]*MIL:.2f} / ROW 脚 y={r_abs[1]*MIL:.2f}，"
                    f"K 线距 {key} NPTH 孔缘最小 {min_npth_clear:.3f}mm（需 K 脚在 ROW 脚下方且 ≥0.35mm）"
                )
    # M. 孔缘到板边：轴体全部 NPTH（中心孔 Ø4.0 + 两固定脚 Ø1.7，几何从 holes_spec 读）孔缘距板边 ≥ DFM_HOLE_TO_EDGE_MM。
    #    教训（2026-12-06）：A2 只查器件 bbox（焊盘+铜圆）到板边 ≥1.2，没查 NPTH 孔缘；真 DRC 抓出顶排 6 个中心孔超板顶 19.5mil。
    #    任何「器件带 NPTH/槽孔」的布局都要单独查孔缘——bbox 不含 NPTH。
    for d in [n for n in names if place[n]["kind"] == "switch"]:
        for (cx, cy, drill) in place[d]["npth_mil"]:
            r = mm(drill) / 2
            edge = min(cx - r, W - (cx + r), cy - r, H - (cy + r)) * MIL
            if edge < DFM_HOLE_TO_EDGE_MM - 0.01:
                issues.append(f"{d} NPTH Ø{drill} ({cx*MIL:.1f},{cy*MIL:.1f}) 孔缘距板边 {edge:.2f}mm < {DFM_HOLE_TO_EDGE_MM}mm")
    # J. 电源区网格：POWER_PLACE 在板上的器件相邻 ≥ POWER_GRID_MM（用户决定 5mm）
    pp = [(d, xy) for d, xy in POWER_PLACE.items() if d in place]
    for i in range(len(pp)):
        for j in range(i + 1, len(pp)):
            (da, (xa, ya, _)), (db_, (xb, yb, _)) = pp[i], pp[j]
            if abs(xa - xb) < POWER_GRID_MM - 1e-6 and abs(ya - yb) < POWER_GRID_MM - 1e-6:
                issues.append(f"电源区 {da}({xa},{ya}) 与 {db_}({xb},{yb}) 网格间距 < {POWER_GRID_MM}mm")
    # L. U1 右列引脚出线通道：旋转后 x 最大的那列焊盘，其右缘 → 板右边 必须放下一列过孔（Ø20）+ 两侧间距 + 板边 keepout
    u1_abs = [_pad_bbox_abs_at(by["U1"], p_, place["U1"])[2] for p_ in by["U1"]["pads"]]
    pad_r = max(u1_abs)
    channel = (W - pad_r) * MIL
    need = (6 + VIA_DIA_FOR_CHECK / 2 + 6) * MIL + 0.5           # 6mil 间距 + 过孔半径 + 6mil + 板边 0.5mm
    if channel < need:
        issues.append(f"U1 右列出线通道 {channel:.2f}mm < 需要 {need:.2f}mm（过孔 Ø{VIA_DIA_FOR_CHECK} + 间距 + 板边）")
    # K. 天线切割区（边缘即板边）：非 U1 器件本体距切割区 ≥ DFM_BODY_TO_EDGE_MM（1.5mm），规划后焊盘不落入切割区；
    #    模组馈点侧缘距板边 ≤ 2（官方 Max 2）、天线顶端距板底 ≤ 1（官方 Max 1）
    for c in cutouts:
        for d in names:
            if d == "U1":
                continue
            b = place[d]["bbox_mil"]
            g_cut = gap(b, c)
            if g_cut < DFM_BODY_TO_EDGE_MM - 0.01:
                issues.append(f"{d} 距天线切割区 x[{c[0]*MIL:.1f},{c[2]*MIL:.1f}] y[{c[1]*MIL:.1f},{c[3]*MIL:.1f}] 净空 {g_cut:.2f}mm < {DFM_BODY_TO_EDGE_MM}mm")
            for p_ in by[d]["pads"]:
                px, py = _pad_abs_at(by[d], p_, place[d])
                if c[0] < px < c[2] and c[1] < py < c[3]:
                    issues.append(f"{d} 规划焊盘 ({px*MIL:.1f},{py*MIL:.1f}) 落在天线切割区")
    if (W - place["U1"]["bbox_mil"][2]) * MIL > 2.0:
        issues.append(f"U1 馈点侧缘距板右边 {(W - place['U1']['bbox_mil'][2])*MIL:.2f}mm > 官方 Max 2")
    if place["U1"]["bbox_mil"][1] * MIL > 1.0:
        issues.append(f"U1 天线顶端距板底 {place['U1']['bbox_mil'][1]*MIL:.2f}mm > 官方 Max 1")
    # R. 右侧元件区左界（ECR-004 锁定 x ≥ max_diode_right + DFM_SMD_GAP_MM ≈ 115.8mm，防撞 S5 最右列二极管）
    diodes = [n for n in names if place[n]["kind"] == "diode"]
    if diodes:
        d_right_mm = max(place[n]["bbox_mil"][2] for n in diodes) * MIL
        for d in POWER_PLACE:
            if d not in place:
                continue
            left_mm = place[d]["bbox_mil"][0] * MIL
            if left_mm < d_right_mm + DFM_SMD_GAP_MM - 1e-6:
                issues.append(f"{d} 左缘 {left_mm:.2f}mm 侵入 S5 矩阵右界 {d_right_mm + DFM_SMD_GAP_MM:.2f}mm（S5 最右二极管 {d_right_mm:.2f} + {DFM_SMD_GAP_MM}）")
    # S. ECR-003 新件朝向与调试测试盘就近约束：
    #    ① Q1：LEDK 脚必须在 BL_EN 脚上方（朝上接 LCD1.2，防 rot 反向绕线交叉）
    #    ② R7：BL_EN 脚到 Q1.BL_EN 的距离必须短于到 Q1.GND 的距离（朝向与 Q1 同侧）
    #    ③ TP1(BOOT)/TP2(EN)：归属网正确且贴近目标脚（≤ 8.0mm，短引线防裸板探针天线效应）
    #    【2026-12-12 ECR-005 同步】Q1.3 原为 BL_SW、接 U3.1；05 项改为「高侧恒流 + 低侧开关」后
    #    BL_SW 整网解散，Q1.3 改为 LEDK（接 LCD1.2）。本断言原检查 BL_SW，拓扑变更后条件恒不成立，
    #    Q1 旋转反了也抓不到（selftest 的「变异S Q1 rot=90」用例因此失效）。改为检查 LEDK。
    if "Q1" in place:
        q_pads = {(p_.get("net") or ""): _pad_abs_at(by["Q1"], p_, place["Q1"]) for p_ in by["Q1"]["pads"]}
        if "LEDK" in q_pads and "BL_EN" in q_pads and not (q_pads["LEDK"][1] > q_pads["BL_EN"][1] + 1e-3):
            issues.append(f"Q1 rot={place['Q1']['rot']}：LEDK 脚 y={q_pads['LEDK'][1]*MIL:.2f} 不在 BL_EN 脚 y={q_pads['BL_EN'][1]*MIL:.2f} 上方（应朝上接 LCD1.2）")
        if "R7" in place and "BL_EN" in q_pads and "GND" in q_pads:
            r7_pads = {(p_.get("net") or ""): _pad_abs_at(by["R7"], p_, place["R7"]) for p_ in by["R7"]["pads"]}
            if "BL_EN" in r7_pads:
                d_en = math.hypot(r7_pads["BL_EN"][0] - q_pads["BL_EN"][0], r7_pads["BL_EN"][1] - q_pads["BL_EN"][1])
                d_gnd = math.hypot(r7_pads["BL_EN"][0] - q_pads["GND"][0], r7_pads["BL_EN"][1] - q_pads["GND"][1])
                if d_en >= d_gnd:
                    issues.append(f"R7 rot={place['R7']['rot']}：BL_EN 脚未与 Q1.BL_EN 同侧（距 Q1.BL_EN {d_en*MIL:.2f}mm ≥ 距 Q1.GND {d_gnd*MIL:.2f}mm）")
    if "TP1" in place:
        tp1_nets = {p_.get("net") or "" for p_ in by["TP1"]["pads"]}
        if "BOOT" not in tp1_nets:
            issues.append(f"TP1 网络 {tp1_nets} 不含 BOOT")
        else:
            u1_boot = next((_pad_abs_at(by["U1"], p_, place["U1"]) for p_ in by["U1"]["pads"] if (p_.get("net") or "") == "BOOT"), None)
            if u1_boot:
                dist_mm = math.hypot(place["TP1"]["x"] - u1_boot[0], place["TP1"]["y"] - u1_boot[1]) * MIL
                if dist_mm > 8.0:
                    issues.append(f"TP1(BOOT) 距 U1 BOOT 脚 {dist_mm:.2f}mm > 8.0mm")
    if "TP2" in place:
        tp2_nets = {p_.get("net") or "" for p_ in by["TP2"]["pads"]}
        if "EN" not in tp2_nets:
            issues.append(f"TP2 网络 {tp2_nets} 不含 EN")
        elif "C4" in place:
            c4_en = next((_pad_abs_at(by["C4"], p_, place["C4"]) for p_ in by["C4"]["pads"] if (p_.get("net") or "") == "EN"), None)
            if c4_en:
                dist_mm = math.hypot(place["TP2"]["x"] - c4_en[0], place["TP2"]["y"] - c4_en[1]) * MIL
                if dist_mm > 8.0:
                    issues.append(f"TP2(EN) 距 C4 EN 脚 {dist_mm:.2f}mm > 8.0mm")
    meta = {"board_mil": [W, H], "board_mm": [BOARD_W_MM, BOARD_H_MM], "cutouts_mil": cutouts, "key_origin_mil": [KX0 / MIL, KY0 / MIL],
            "key_origin_mm": [KX0, KY0], "sw_body_rel_axis_mm": list(sw_rel), "sw_body_source": f"厂商规格 CHERRY MX {SW_BODY_MM}mm 以轴心为中心（库 bodyBBox 中心偏轴心 {lib_center_rel_axis[0]:.2f},{lib_center_rel_axis[1]:.2f}mm，不可用）",
            "npth_rel_axis_mm": list(npth_rel), "h_expected_mm": H_expected,
            "sw_obstacles_rel_axis_mm": [[v * MIL for v in o] for o in sw_obstacles_rel], "sw_obstacles_rel_axis_mil": sw_obstacles_rel,
            "antenna_keepout_mil": keepout, "sw_rot": SW_ROT, "sw_axis_rot_mil": list(sw_axis),
            "dfm": {"body_to_edge": DFM_BODY_TO_EDGE_MM, "conn_to_edge": DFM_CONN_TO_EDGE_MM, "smd_gap": DFM_SMD_GAP_MM,
                    "smd_to_th": DFM_SMD_TO_TH_GAP_MM, "d_to_pad": DFM_D_TO_PAD_MM, "d_to_sw_body": DFM_D_TO_SW_BODY_MM, "copper_to_edge": DFM_COPPER_TO_EDGE_MM,
                    "hole_to_edge": DFM_HOLE_TO_EDGE_MM, "sw_body_mm": SW_BODY_MM}, "notes": notes}
    return place, issues, meta


def _load_inputs(ns):
    comps = json.loads(Path(ns.comps).read_text(encoding="utf-8"))
    axis = json.loads(Path(ns.axis).read_text(encoding="utf-8"))
    bodies = json.loads(Path(ns.bodies).read_text(encoding="utf-8"))
    coppers = json.loads(Path(ns.coppers).read_text(encoding="utf-8"))
    holes_spec = json.loads(Path(ns.holes).read_text(encoding="utf-8"))
    keymap = json.loads(Path(ns.keymap).read_text(encoding="utf-8"))
    if abs(axis["axis_offset_mm"][0] - SW_AXIS[0]) > 0.01 or abs(axis["axis_offset_mm"][1] - SW_AXIS[1]) > 0.01:
        raise SystemExit("mx_axis 与 pcb_layout 的轴心常量不一致")
    return comps, keymap, bodies, coppers, holes_spec


def selftest(ns):
    """断言 B/O/P/Q/K/R/S 与 by_fp 本体查询的正反例及 I-017 历史回归变异测试（规则：加断言必加变异）。
    支持输入未布局 raw comps（如 importChanges 后的 69 颗，含 SW00 rot=180）或已布局 comps：
      - 7 条二极管 B/O/P/Q + I-017 回归用例在全量模式下运行（不依赖旧布局冻结状态）
      - 若输入含 ECR-003 新件（Q1/C6/TP1/TP2），追加 5 条右侧布局 + by_fp + K/R/S 变异用例"""
    comps, keymap, bodies, coppers, holes_spec = _load_inputs(ns)
    by = {c["d"]: c for c in comps}
    has_ecr003 = all(d in by for d in ("Q1", "R7", "C6", "TP1", "TP2"))
    # (名称, 常量覆盖, POWER_PLACE 补丁, 期望总条数或None, [(关键词, 最小命中条数), ...], strict)
    cases = [
        ("正例 全量规划 S5 (+9.525,0) rot270", {"DIODE_OFF_MM": (9.525, 0.0), "DIODE_ROT": 270}, None, 0, [], True),
        ("变异O 靠轴过近 (+9.0,0) rot270", {"DIODE_OFF_MM": (9.0, 0.0), "DIODE_ROT": 270}, None, 24, [("轴体塑料壳体", 24)], True),
        ("变异Q 旋转反了 (+9.525,0) rot90", {"DIODE_OFF_MM": (9.525, 0.0), "DIODE_ROT": 90}, None, 24, [("K 脚", 24)], True),
        ("变异横放 (+9.525,0) rot0", {"DIODE_OFF_MM": (9.525, 0.0), "DIODE_ROT": 0}, None, None, [("本体重叠", 24), ("轴体塑料壳体", 24), ("K 脚", 24)], False),
        ("变异P 压近NPTH (+6.2,0) rot270", {"DIODE_OFF_MM": (6.2, 0.0), "DIODE_ROT": 270}, None, None, [("NPTH", 24), ("轴体塑料壳体", 24)], False),
        ("回归I-017 ECR-002旧案 (0.0,3.5) rot0", {"DIODE_OFF_MM": (0.0, 3.5), "DIODE_ROT": 0}, None, None, [("本体重叠", 24), ("轴体塑料壳体", 24)], False),
        ("回归I-017 板上现值 (1.0,3.5) rot180", {"DIODE_OFF_MM": (1.0, 3.5), "DIODE_ROT": 180}, None, None, [("本体重叠", 24), ("轴体塑料壳体", 24), ("K 脚", 24)], False),
    ]
    if has_ecr003:
        cases += [
            ("变异by_fp C2/C3 中心距5mm真实体宽不足", {}, {"C2": (120.0, 14.0, 0), "C3": (125.0, 14.0, 0)}, 1, [("贴片间距", 1)], True),
            ("变异S Q1 旋转反了 rot=90", {}, {"Q1": (137.0, 19.0, 90)}, 2, [("Q1 rot=90", 1), ("R7 rot=180", 1)], True),
            ("变异S R7 旋转反了 rot=0", {}, {"R7": (137.0, 14.0, 0)}, 1, [("R7 rot=0", 1)], True),
            ("变异K C5 贴近天线切割区 y=7.5", {}, {"C5": (148.0, 7.5, 0)}, 1, [("天线切割区", 1)], True),
            ("变异R U2 左移侵入 S5 右界 x=119.0", {}, {"U2": (119.0, 22.0, 0)}, None, [("侵入 S5 矩阵右界", 1), ("贴片间距", 1)], False),
        ]
    saved = {k: globals()[k] for k in ("DIODE_OFF_MM", "DIODE_ROT")}
    saved_pp = dict(POWER_PLACE)
    n_ok = 0
    try:
        for name, patch, pp_patch, n_expect, reqs, strict in cases:
            globals().update(saved)
            POWER_PLACE.clear(); POWER_PLACE.update(saved_pp)
            globals().update(patch)
            if pp_patch:
                POWER_PLACE.update(pp_patch)
            place, issues, meta = plan(comps, keymap, bodies, coppers, holes_spec, freeze=None)
            counts = {nd: sum(1 for i in issues if nd in i) for nd, _ in reqs}
            req_ok = all(counts[nd] >= mn for nd, mn in reqs)
            if strict:
                needles = [nd for nd, _ in reqs]
                other = [i for i in issues if not any(nd in i for nd in needles)] if needles else list(issues)
                ok = (len(issues) == n_expect) and req_ok and not other
            else:
                other = []
                ok = req_ok and len(issues) > 0
            ok = ok and meta["board_mm"] == [BOARD_W_MM, BOARD_H_MM]
            n_ok += bool(ok)
            detail = ", ".join(f"{nd}={counts[nd]}" for nd, _ in reqs) if reqs else "0"
            print(f"  [{'PASS' if ok else 'FAIL'}] {name}: issues={len(issues)} [{detail}] 其它={len(other)}")
            if not ok:
                for i in (other[:5] if other else issues[:5]):
                    print("       ·", i)
    finally:
        globals().update(saved)
        POWER_PLACE.clear(); POWER_PLACE.update(saved_pp)
    print(f"selftest {n_ok}/{len(cases)}")
    return 0 if n_ok == len(cases) else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--comps", required=True, help="read_pcb.py 输出")
    ap.add_argument("--axis", required=True, help="mx_axis.py 输出（校验轴心常量一致）")
    ap.add_argument("--bodies", required=True, help="data/footprint_bodies.json")
    ap.add_argument("--coppers", required=True, help="data/footprint_coppers.json")
    ap.add_argument("--holes", required=True, help="data/mx_switch_5pin_holes.json（NPTH 几何，断言 M 用）")
    ap.add_argument("--keymap", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--freeze-all-but", default=None,
                    help="ECR-002：逗号分隔的位号前缀，这些前缀的器件由本脚本重新规划，其余全部沿用 comps 现值（如 D 表示只动二极管）")
    ap.add_argument("--selftest", action="store_true", help="断言 B/O/P/Q 正反例与 I-017 历史回归变异测试（需 --comps 为布局后读数）")
    ns = ap.parse_args(argv)
    try:
        self_test()
    except AssertionError as e:
        print(e, file=sys.stderr); return 2
    if ns.selftest:
        return selftest(ns)
    if not ns.out:
        print("缺少 --out", file=sys.stderr); return 2

    comps, keymap, bodies, coppers, holes_spec = _load_inputs(ns)
    freeze = None
    if ns.freeze_all_but:
        keep = tuple(s.strip() for s in ns.freeze_all_but.split(",") if s.strip())
        freeze = {c["d"]: c for c in comps if not c["d"].startswith(keep)}
        print(f"冻结 {len(freeze)} 颗（沿用现值），重新规划 {len(comps) - len(freeze)} 颗：前缀 {keep}")
    place, issues, meta = plan(comps, keymap, bodies, coppers, holes_spec, freeze=freeze)
    out = {"note": "pcb_layout.py 规划（mil，原点=板左下角，rotation 逆时针）", **meta, "place": place, "issues": issues}
    if freeze:
        out["frozen"] = sorted(freeze)
    Path(ns.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"规划 {len(place)} 颗，板框 {BOARD_W_MM}×{BOARD_H_MM} mm → {ns.out}")
    for n in meta.get("notes", []):
        print("  ℹ", n)
    for i in issues:
        print("  ✗", i)
    print("断言：", "全部通过" if not issues else f"{len(issues)} 条失败")
    return 1 if issues else 0


if __name__ == "__main__":
    sys.exit(main())
