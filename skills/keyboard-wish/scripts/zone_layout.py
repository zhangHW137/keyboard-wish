#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""原理图分区规划器：按功能把器件分到若干区块，生成放置清单与区块标题。

为什么需要它：
  一页里 64 颗器件不分区、不加说明，评审和人读图都无法辨认；
  手排坐标还会把器件排出图框（DRC 规则 OBJECTOUTSIDESHEET）。
  本脚本把「分区」变成数据：每个区块有名称、说明、范围，器件按功能归入区块，
  并在放置前用符号包围盒断言「器件彼此不重叠、不越出图框」。

区块坐标：原理图 Y 轴向上，图框左下角为原点。A4 图框 1170×825，右下角约 300×80 是标题栏。

用法：
  python zone_layout.py --geometry 符号几何.json --out 放置清单.json [--titles 标题.json]
      符号几何.json 用 symbol_geometry.py 对「任一含全部 designator 的旧清单」导出；
      本脚本只复用其中的 bodyBBox/fullBBox/pins，不依赖旧坐标。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

SHEET_W, SHEET_H = 1170, 825
TITLE_W, TITLE_H = 320, 90  # 右下角标题栏（保守取大）
# 纵向堆叠的无源件间距 ≥ 36（2026-12-09）：位号在锚点上方 +6…+17、值在下方 −8…−17，下一颗的位号顶到上一颗的值底
# 需 ≥ 34；间距 20 时 7 处叠字（R5/R6、R2/R3、C1/C2、C2/C6、C3/C5、R1/C4），渲染图上位号与值糊在一起。
PASSIVE_STACK_GAP = 36
# 由 check_text_overlaps 兜底（文字框两两不相交），不是只靠这个数字。
LEAD, LABEL = 10, 12         # 引线长（wire_sch STUB_MAX）+ 网标文字高。器件真实占位顶 = 引脚顶 + LEAD + LABEL
# 旧 TITLE_BAND = 26 只算了标题+说明的字高，没算引线与网标 → note 压在网标上而断言全绿（2026-12-09 渲染发现）。
TITLE_FS, NOTE_FS, NOTE_LINE = 11, 9, 12   # 字号（10mil）；note 行距
CJK_W, ASCII_W = 0.95, 0.55    # 字宽系数 ×fs。真实渲染标定全角中位 0.85，取 0.95 留余量（宁可误报不漏报）
NOTE_BREAK = "；;，,、）)"      # 折行只在这些标点之后断，不在词中间断


def est_width(text: str, fs: int) -> float:
    """估算文字宽度（图纸单位）。全角按 CJK_W×fs、半角按 ASCII_W×fs。"""
    import unicodedata
    return sum(fs * (CJK_W if unicodedata.east_asian_width(c) in ("W", "F") else ASCII_W) for c in text)


def wrap_note(text: str, avail: float) -> list:
    """把 note 折成若干行，每行宽 ≤ avail。只在 NOTE_BREAK 标点后断；一个标点段仍超宽时原样保留（由断言报出）。"""
    import unicodedata
    lines, cur = [], ""
    for ch in text:
        cur += ch
        if ch in NOTE_BREAK and est_width(cur, NOTE_FS) >= avail * 0.55:
            lines.append(cur); cur = ""
    if cur:
        if lines and est_width(lines[-1] + cur, NOTE_FS) <= avail:
            lines[-1] += cur
        else:
            lines.append(cur)
    # 合并过短的尾行（避免最后一个标点后只剩一两个字单独成行）
    if len(lines) >= 2 and est_width(lines[-1], NOTE_FS) < avail * 0.3 and est_width(lines[-2] + lines[-1], NOTE_FS) <= avail:
        lines[-2:] = [lines[-2] + lines[-1]]
    return lines


# 说明文字（note）必须单行放下：区块宽度 − 9。2026-12-09 教训：note 里塞 ECR 上下文（「待 ECR-001」
# 「ECR-002 方向 a」等）后长达 108–132 字，超出区块宽度 134–436，渲染时伸进邻区、压器件。
# 图面只留【电气事实】；ECR 编号/批准日期/旧值去向等评审上下文放 reviews/ 与过程记录，不在图上。
# 被删上下文的归宿：R2/R3 目标值依据 → ECR-001；REXT 旧 180Ω → ECR-003；扫描方向决议 → ECR-002；C6 手册页 → bom_v1.json basis。
def zone_plan() -> dict:
    """区块定义与器件归属。坐标为区块左上角（Y 向上，因此 top 是区块最大 y）。"""
    items = []

    def put(d, x, y, zone, page="P1"):
        items.append({"designator": d, "x": x, "y": y, "zone": zone, "page": page})

    # ⚠ 栅格硬约束（2026-12-11，第 43 个缺陷的教训）：
    #   阻容（0805）符号的引脚 rel_y = 0，所以【锚点 y 必须落在 10 栅格】，否则引脚不在栅格，
    #   DRC 会报 NETOBJECTONGRID。#49 重放后 P1 冒出 21 条（12-05 的记录里 0 条），根因就是
    #   这里的 y 按符号高度手调（间距 36、y=706/712/666/676/698/734/662）。
    #   修法：同列纵向间距统一 40（>= 36 是无源件纵向堆叠的文字框下限），y 全部取 10 的倍数。
    #   J1 例外：它的引脚 rel_y 是 5 的奇数倍，705+5=710 落栅格，实测 DRC 不报，不要动它。
    #   改这里的 y 之后必须重跑 zone_layout 的文字框断言（曾试 C1=720，VBUS/GND 网标立刻相撞）。
    # ① USB-C 接口（左上）。J1 符号高 130（引脚间距 10 × 16 脚）。y=705：顶 770，给标题带（26）让位；底 640 贴区块下沿
    put("J1", 90, 705, "usb")
    put("R5", 230, 770, "usb"); put("R6", 230, 730, "usb")      # CC1/CC2 下拉
    put("R2", 230, 700, "usb"); put("R3", 230, 660, "usb")      # D+/D- 串阻

    # ② 电源（右上）
    put("U2", 560, 730, "power")                                 # LDO AMS1117-3.3（ECR-003 换料；符号 70×40，1/2/3 脚在左、4=TAB 在右）
    put("C1", 470, 710, "power"); put("C2", 470, 670, "power")  # VBUS 去耦 / 3V3 去耦
    put("C6", 470, 630, "power")                                 # VBUS 10µF：AMS1117 输入电容（拓锋手册 p1 / AMS 原厂 p5；用户 2026-12-09 批准）
    put("C3", 650, 700, "power"); put("C5", 650, 660, "power")  # LDO 输出 / 3V3 储能
    put("R1", 770, 680, "power"); put("C4", 770, 630, "power")  # ESP32 EN 上拉 / EN RC（属主控，不是 LDO 的 EN）

    # ③ 主控（左中）。U1 符号高 275、宽 170
    put("U1", 220, 440, "mcu")
    # ECR-003 §1.7：BOOT(IO0)/RESET(EN) 测试焊盘，系统库 Test-Point（φ0.5 单圆盘）。引脚在放置点、本体向右上
    put("TP1", 70, 330, "mcu"); put("TP2", 110, 330, "mcu")

    # ④ 背光恒流（右中）
    # ECR-003：U3 换 BCR401UW6-7，符号变竖长（x −24.5..30.5，y −30.5..40；VS 顶、REXT 右、GND/OUT 底）
    put("U3", 600, 490, "backlight")
    put("R4", 760, 520, "backlight")
    put("Q1", 640, 420, "backlight")                             # AO3400A：D 顶、G 左、S 底；漏极接 U3 的 GND 脚（低边开关）
    put("R7", 760, 420, "backlight")                             # Q1 栅极 10kΩ 下拉

    # ⑤ 屏幕（左下）。LCD1 符号向右伸 135
    put("LCD1", 110, 160, "lcd")

    # ⑥ 按键矩阵（6 列 × 4 行）——【单独一页 P2】（用户 2026-12-09 决议：拓扑 (b)）。
    #    所有锚点与引脚落在 10 栅格上（DRC 规则 NETOBJECTONGRID）：列距 110、行高 80、二极管偏移 50。
    #    参数不是拍的：matrix_feasibility(110, 80, 50) 是真实画法下【最小】的 0 叠字解（占位 673×311）。
    #    约束来源（网标取自 wire_sch.build，selftest T8–T10f 钉住）：
    #      - 偏移 ≥ 50：30/40 时 SW 朝下引脚的 K 竖标必撞 D 位号，行高列距拉到多大都无解；
    #      - 行高 ≥ 偏移+30：否则 D 值反撞上一行 SW 位号；
    #      - 列距 ≥ 110：相邻列 D 的【横排】网标 ROW（左列、向右伸）与 K（右列、向左伸）在同一水平线上，
    #        列距 90 时相交 20 处。2026-12-09 事故：旧探针把 D 网标建成竖排，给出「90×75×50 → 0 叠字」的错误标定。
    #    为什么单独一页：单页 A4 右列已排满（power 190 + backlight 211 + matrix 264 + 间隙 35 = 700 / 825），
    #    673×311 放不进原区块 440×264；且右下角标题栏（x>850, y<90）吃掉右列底部。
    #    位号在工程内必须唯一：P1 上不再放 SW/D（迁页 = 先删后放，见 schematic-rules §13.6）。
    for r in range(4):
        for c in range(6):
            x, y = 240 + c * 110, 660 - r * 80
            put(f"SW{r}{c}", x, y, "matrix", "P2")
            put(f"D{r}{c}", x, y - 50, "matrix", "P2")

    # bbox 上边沿 y2 要给标题带留够：note 底 = y2-10-12×行数，器件真实占位顶（引脚顶+引线10+网标12）≤ note 底（check_overlap 断言）。
    # 下边沿 y1 = 最低器件底 − 5 左右；区块之间至少留 10 给两条边框（各外扩 5）。
    zones = {
        # 串阻：标题必须写「板上将装」的值，不能提前写 ECR 目标值。现状板上 R2/R3 = 10kΩ（C17414，12-07 读回），
        # 计划 1kΩ，ECR-001 v1.1 拟改 22Ω（乐鑫 ESP32-S3 硬件设计指南 §1.3.13）但待批准。
        # 曾在 6cbb599 把这里提前写成 22Ω —— 图上标 22Ω 而板上是 10kΩ，比标 1kΩ 更误导。ECR-001 批准实施后再改这里。
        "usb":        {"page": "P1", "title": "① USB-C 接口（16P 卧贴）", "note": "CC1/CC2 各 5.1kΩ 下拉；D+/D− 串阻 R2/R3：现装 10kΩ，目标 22Ω", "bbox": [40, 640, 420, 800]},
        "power":      {"page": "P1", "title": "② 电源：AMS1117-3.3 LDO（1A，SOT-223）", "note": "VBUS 5V → 3V3；输入/输出各 10µF；EN 上拉 10kΩ + 10µF 延时", "bbox": [440, 610, 820, 800]},
        "mcu":        {"page": "P1", "title": "③ 主控 ESP32-S3-WROOM-1 N16R8", "note": "USB IO19/20；行 IO1/2/41/42；列 IO4–7/15/17；屏 SPI 4 线 IO39–48；背光 IO16", "bbox": [40, 280, 420, 598]},
        "backlight":  {"page": "P1", "title": "④ 屏幕背光恒流 BCR401U（60mA）+ IO16 使能开关", "note": "LEDA←VBUS、LEDK→OUT；REXT 18Ω 定 60mA；Q1 栅极 IO16 + 10kΩ 下拉", "bbox": [540, 379, 820, 590]},
        "lcd":        {"page": "P1", "title": "⑤ 屏幕 ZJY169T-IG01 1.69\" IPS 240×280 ST7789V2", "note": "SPI 四线 + RESET；FPC 12 针 0.7mm 直焊 PCB", "bbox": [40, 40, 420, 262]},
        "matrix":     {"page": "P2", "title": "⑥ 按键矩阵 4 行 × 6 列（24 键，每键串二极管防鬼键）", "note": "二极管 COL→ROW（pin1=K 接 ROW）；COL0–5 逐列拉低扫描、ROW0–3 上拉回读；Dxy=Kxy 的二极管", "bbox": [170, 300, 880, 740]},
    }
    return {"items": items, "zones": zones}


# 文字框模型（图纸单位）。锚点=【EDA 读回的真实位置】，不是经验框：
#   位号/值：Attribute 图元（align 3 = 左下角），偏移是每种符号的常量，由 attr_text_offsets.py 读回；
#   网标：wire 端点 NET 属性（LEFT_BOTTOM），锚点 = 引线端点，rotation 决定朝向；
#   字号：不用经验值。首版「字高 9 / ASCII 0.55」虚胖约 1.5 倍，把 6 条好布局误报成叠字；标定值见 TXT_H / GLYPH_W。
#   2026-12-09 事故：R2/R3 纵向间距 20 → R2 值底 y=695 与 R3 位号底 y=695 同高，叠成一团，而旧断言全绿。
# 矩阵区（SW + 下方 30 处的 D）的第一硬约束是【SW–D 纵向偏移】，不是行高/列距（2026-12-09 可行性探针，Temp 留档）：
#   【2026-12-09 订正】下面三条首版标定值出自 matrix_feasibility 里一份手写的网标模型（把 D 的网标建成竖排），
#   与 wire_sch 的真实画法不符，已被渲染图 + 真实模型重扫否定。真实画法（网标取自 wire_sch.build）：
#   偏移 30、40 → 0 解；偏移 ≥ 50 且 列距 ≥ 110 且 行高 ≥ 偏移+30 → 0 叠字；最小可行解 110×80×50 → 673×311。
#   列距下限 110 由「相邻列 D 的横排网标 ROW/K 在同一水平线相交」决定，与偏移、行高无关。
#   单页 A4 右列（power 190 + backlight 211 + matrix 264 + 间隙 35 = 700，可用 825）已排满，673×311 放不进 440×264。
TXT_H = 6            # 真实字高：渲染图隔离量得 5–5.5（R4 / 10kΩ / 3V3 / BL_EN 四条一致），取 6
GLYPH_W = 6          # 真实字符宽：数字/小写 4.0、大写 6.5（3V3 宽 19.5/3），取 6；竖排字长 = 同字串横排宽


def glyph_width(text: str) -> float:
    """文字宽（图纸单位）：ASCII 6/字符、全角 12/字符。由 2026-12-09 渲染图标定，见 TXT_H/GLYPH_W。"""
    import unicodedata
    return sum(12 if unicodedata.east_asian_width(c) in ("W", "F") else GLYPH_W for c in text)


def text_boxes(it, off, lead_labels):
    """一颗器件的 位号/值 文字框 + 它引脚上的网标框：[(x0,y0,x1,y1,kind,text)]。
    off = attr_text_offsets 输出里该器件的偏移（可 None）；lead_labels = [(net, x, y, rotation)] 已按新锚点平移。"""
    boxes = []
    x, y = it["x"], it["y"]
    if off:
        dx, dy = off["Designator"]
        w = glyph_width(it["designator"])
        boxes.append((x + dx, y + dy, x + dx + w, y + dy + TXT_H, "位号", it["designator"]))
        if "Name" in off:
            dx, dy, shown = off["Name"]
            if shown:
                w = glyph_width(shown)
                boxes.append((x + dx, y + dy, x + dx + w, y + dy + TXT_H, "值", f"{it['designator']}={shown}"))
    # 竖排网标的真实画法（2026-12-09 渲染 10× 放大核定，zoom_sw00_d00.png）：
    #   rotation 90（引脚朝上）与 270（引脚朝下）的文字都【从端点向上伸】、贴在引线左侧，宽约 7；
    #   270 不是「向下伸」——第一版按向下算，方向反了。结果：SW 朝下引脚的 COL/K 竖字伸进下方 30 处 D 的位号行。
    for net, lx, ly, rot in lead_labels:
        w = glyph_width(net)
        r = int(rot) % 360
        if r == 0:      bx = (lx, ly, lx + w, ly + TXT_H)             # 向右上伸
        elif r == 180:  bx = (lx - w, ly, lx, ly + TXT_H)             # 整体在锚点左侧
        else:           bx = (lx - TXT_H, ly, lx, ly + w)             # 90 / 270：竖排，向上伸，贴引线左侧
        boxes.append((*bx, "网标", net))
    return boxes


def boxes_overlap(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def check_text_overlaps(items, geometry, comps, attr_offsets, labels_by_ref):
    """全部器件的 位号/值/网标 文字框两两不相交。返回 [(a_kind, a_text, b_kind, b_text)]。
    comps 可为 None（只查位号/值）；labels_by_ref = {"R2.1": (net,x,y,rot)}，由 wire_sch.build() 产出。"""
    allb = []
    for it in items:
        off = (attr_offsets or {}).get(it["designator"])
        c = (comps or {}).get(it["designator"])
        if not off:
            continue
        lead = []
        if c and labels_by_ref is not None:
            dx, dy = it["x"] - c["x"], it["y"] - c["y"]
            for p in c.get("pins", []):
                lb = labels_by_ref.get(f"{it['designator']}.{p['pinNumber']}")
                if lb:
                    lead.append((lb[0], lb[1] + dx, lb[2] + dy, lb[3]))
        pg = it.get("page", "P1")
        allb += [bx + (pg,) for bx in text_boxes(it, off, lead)]
    hits = []
    for i in range(len(allb)):
        for j in range(i + 1, len(allb)):
            a, b = allb[i], allb[j]
            if a[6] != b[6]:
                continue                          # 不同页的文字框坐标互不相干
            if boxes_overlap(a, b):
                hits.append((a[4], a[5], b[4], b[5]))
    return hits

def build_labels_by_page(items, comps_all, geo, nets):
    """按页跑 wire_sch.build，返回 (labels_by_ref, problems)。

    第 44 个缺陷（2026-12-11，#49 重放 G3-12 挖出）：旧实现把【两页】器件合并成一份喂给
    wire_sch.build，于是它的两条断言都把跨页引线当成同页比对：
      ① 「引线穿过它网络引脚的连接点」——SW02.1(COL2，P2) 的竖引线恰好压在 C6.1(P1，VBUS)
         的连接点 (450,630) 上，报「两网络会被并网短接」。而 EDA 里 P1/P2 是两张独立图，
         跨页引线根本不共存，纯粹是脚本口径造成的假阳性。
      ② 引线长度按「同轴最近邻间距」算，合并后邻居可能来自另一页。

    实测（_probe_d44.py）：本工程合并跑 problems=1，按页跑 problems=0；标签坐标 187/187 相同。
    所以这是【假阳性】，文字框检查结论不受影响，不需要重放、不需要改已画好的图。

    修法：与实际画法同源——真实流程是 sch_pages.split_nets 把网表按页拆开、wire_sch 逐页喂
    本页引脚（wire_sch 的文档注释自己写明「跨网络引线共线重叠断言天然只比同页」）。
    这里复用同一个 split_nets，不另写一份拆分逻辑。

    返回的 problems 已带页名前缀，便于定位。分页与 sch_pages 产物逐字节一致已另行核对。
    """
    from wire_sch import build as _build_wires
    from sch_pages import split_nets, page_of

    page_of_map = page_of(items)
    nets_by_page = split_nets(nets, page_of_map)
    labels_by_ref, problems = {}, []
    for pg in sorted(nets_by_page):
        comps_pg = {d: c for d, c in comps_all.items() if page_of_map.get(d) == pg}
        wires, labels, wprob = _build_wires(comps_pg, geo, nets_by_page[pg])
        # 引线长度由 build() 决定；wires[i] 与 labels[i] 同一循环产出、一一对应，用 wires[i].ref 关联到引脚
        for w_, l_ in zip(wires, labels):
            labels_by_ref[w_["ref"]] = (l_["net"], l_["x"], l_["y"], l_["rotation"])
        problems += ["[%s] %s" % (pg, x) for x in wprob]
    return labels_by_ref, problems


# ---- BEGIN matrix_feasibility ----
def matrix_feasibility(col_pitch, row_pitch, sw_d_off, sw_value_shown=True, rows=4, cols=6):
    """矩阵区（rows×cols 键，每键 SW + 正下方 sw_d_off 处的 D）在文字框模型下的叠字数与占位。

    可行性探针：回答「这组 (列距, 行高, SW–D 偏移) 放下去叠不叠字、占多大」，用于方案提出前先算可行解个数
    （0 解的方案不标推荐）。

    ⚠ 网标端点【不在这里重建】，一律取自 wire_sch.build —— 它是实际往 EDA 里画线、放网标的唯一来源。
    2026-12-09 事故：首版在这里手写了一份「D 的网标竖排 90」的模型，与 wire_sch 的真实画法（D 左右出脚 →
    网标【横排】，ROW 在左向左伸、K 在右向右伸）方向、排法、左右三样全不符。结果：
      - 旧布局 (70,60,30) 真实 84 处叠字（渲染图逐类核过），手写模型报 108 处且种类不同；
      - 手写模型给出「列距 90 × 行高 75 × 偏移 50 → 0 叠字」，真实画法下是 20 处（相邻列 D 的横排网标
        ROW0 与 K01 在同一条水平线上相交）。
    教训：自检模型与实际画法不能是两份代码。可行性探针与 zone_layout.main() 的文字框检查必须共用 wire_sch.build。

    真实画法下的可行窗口（2026-12-09 重扫 10 栅格全组合，Temp 留档 window_real.json）：
      偏移 30、40 → 0 解；偏移 ≥ 50 且 列距 ≥ 110 且 行高 ≥ 偏移+30 → 0 叠字。
      最小可行解：列距 110 × 行高 80 × 偏移 50 → 占位 673×311。
      窗口形状：偏移决定「行高下限」，列距下限 110 由「相邻列 D 的横排网标」决定（与偏移、行高无关）。

    返回 (n_overlaps, kinds, (w, h), n_wire_problems)。kinds = {"种类": 条数}，种类把行列号归一成 #。
    占位 = 全部位号/值/网标文字框的包络（不含区块标题/边框）。"""
    import re
    from wire_sch import build as _wire_build
    geo_sw = {"pins": [{"pinNumber": "1", "x": -10, "y": -20, "side": "bottom"},
                       {"pinNumber": "2", "x": 10, "y": -20, "side": "bottom"}]}
    geo_d = {"pins": [{"pinNumber": "1", "x": -20, "y": 0, "side": "left"},
                      {"pinNumber": "2", "x": 20, "y": 0, "side": "right"}]}
    off_sw = {"Designator": [15, -5], "Name": [15, -15, "MX1A-11NW"]}
    off_d = {"Designator": [-10, 10], "Name": [-10, -20, "1N4148W"]}
    if not sw_value_shown:
        off_sw = {"Designator": off_sw["Designator"]}
    geo, comps, attr, items, nets = {}, {}, {}, [], []
    for r in range(rows):
        nets.append({"net": f"ROW{r}", "pins": [f"D{r}{c}.1" for c in range(cols)]})
    for c in range(cols):
        nets.append({"net": f"COL{c}", "pins": [f"SW{r}{c}.1" for r in range(rows)]})
    for r in range(rows):
        for c in range(cols):
            x, y = c * col_pitch, -r * row_pitch
            d, dd = f"SW{r}{c}", f"D{r}{c}"
            geo[d] = geo_sw; geo[dd] = geo_d
            comps[d] = {"x": x, "y": y, "pins": [{"pinNumber": "1", "x": x - 10, "y": y - 20},
                                                   {"pinNumber": "2", "x": x + 10, "y": y - 20}]}
            comps[dd] = {"x": x, "y": y - sw_d_off, "pins": [{"pinNumber": "1", "x": x - 20, "y": y - sw_d_off},
                                                             {"pinNumber": "2", "x": x + 20, "y": y - sw_d_off}]}
            attr[d] = off_sw; attr[dd] = off_d
            items.append({"designator": d, "x": x, "y": y})
            items.append({"designator": dd, "x": x, "y": y - sw_d_off})
            nets.append({"net": f"K{r}{c}", "pins": [f"{d}.2", f"{dd}.2"]})
    wires, labels, wire_problems = _wire_build(comps, geo, nets)
    labels_by_ref = {w["ref"]: (l["net"], l["x"], l["y"], l["rotation"]) for w, l in zip(wires, labels)}
    hits = check_text_overlaps(items, geo, comps, attr, labels_by_ref)
    norm = lambda s: re.sub(r"\d+", "#", s)
    kinds = {}
    for a, at, b, bt in hits:
        k = "|".join(sorted((f"{a}:{norm(at)}", f"{b}:{norm(bt)}")))
        kinds[k] = kinds.get(k, 0) + 1
    xs, ys = [], []
    for it in items:
        lead = [labels_by_ref[f"{it['designator']}.{pn}"] for pn in ("1", "2")]
        for b in text_boxes(it, attr[it["designator"]], lead):
            xs += [b[0], b[2]]
            ys += [b[1], b[3]]
    w, h = max(xs) - min(xs), max(ys) - min(ys)
    assert w > 0 and h > 0, f"占位必须为正，得到 {w}×{h}（extent 解包或坐标算错的征兆）"
    return len(hits), kinds, (w, h), len(wire_problems)
# ---- END matrix_feasibility ----


def build_titles(zones: dict, page: str) -> list:
    """某一页的区块标题 + 说明文字清单（zone_layout --titles-out / --pages-out-dir 用）。
    标题位置规则（边框 = bbox 外扩 5）：统一放边框【内侧顶部】标题 y2-10、说明 y2-22。
    为什么不放外侧上方：区块上下两行排时，上一行区块的底边框就在下一行 bbox 上方 10–20 处，标题放外侧会压到它。
    文字左下角对齐（alignMode 3），坐标即文字左下角。"""
    titles = []
    for key, z in zones.items():
        if z.get("page", "P1") != page:
            continue
        x1, y1, x2, y2 = z["bbox"]
        titles.append({"kind": "title", "text": z["title"], "x": x1 + 5, "y": y2 - 10})
        avail = (x2 - x1) - 5 - 4
        for i, ln in enumerate(wrap_note(z["note"], avail)):
            titles.append({"kind": "note", "text": ln, "x": x1 + 5, "y": y2 - 22 - NOTE_LINE * i, "line": i})
    return titles


def check_pages(plan: dict) -> list:
    """分页自检：位号全工程唯一；每颗器件恰属一页且 page 非空；器件所属区块与它在同一页。返回问题列表。"""
    probs, seen = [], {}
    for it in plan["items"]:
        d = it["designator"]
        if d in seen:
            probs.append(f"位号重复 {d}（{seen[d]} 与 {it.get('page')}）")
        seen[d] = it.get("page")
        if not it.get("page"):
            probs.append(f"{d} 没有页")
        z = plan["zones"].get(it["zone"])
        if z is None:
            probs.append(f"{d} 的区块 {it['zone']} 未定义")
        elif z.get("page", "P1") != it.get("page"):
            probs.append(f"{d} 在页 {it.get('page')}，但区块 {it['zone']} 在页 {z.get('page', 'P1')}")
    return probs


def check_overlap(items, geometry, zones, pin_tops=None, note_lines=None) -> list[str]:
    """器件 fullBBox 彼此不重叠；落在所属区块 bbox 内；不侵入标题带；区块边框互不相交。
    pin_tops: {designator: 引脚最高 y（绝对）}，来自 read_sch.py；有则标题带按「引脚顶+引线+网标」算（真实占位）。
    note_lines: {zone: note 折行数}；默认 1。标题带高 = 标题行 + note 行数×行距 + 引线 + 网标 + 余量。"""
    pin_tops = pin_tops or {}
    note_lines = note_lines or {}
    boxes = {}
    for it in items:
        g = geometry.get(it["designator"])
        if not g:
            yield f"{it['designator']}：符号几何缺失"; continue
        b = g["fullBBox"]
        boxes[it["designator"]] = (it["x"] + b["minX"], it["y"] + b["minY"], it["x"] + b["maxX"], it["y"] + b["maxY"])
    page_of = {it["designator"]: it.get("page", "P1") for it in items}
    ds = list(boxes)
    for i in range(len(ds)):
        for j in range(i + 1, len(ds)):
            if page_of[ds[i]] != page_of[ds[j]]:
                continue                      # 不同页的器件坐标互不相干
            a, b = boxes[ds[i]], boxes[ds[j]]
            if a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]:
                yield f"器件重叠 {ds[i]} 与 {ds[j]}"
    # 区块边框（bbox 外扩 5）彼此至少留 5 间隙，否则两条虚线贴在一起分不清
    zk = list(zones)
    for i in range(len(zk)):
        for j in range(i + 1, len(zk)):
            if zones[zk[i]].get("page", "P1") != zones[zk[j]].get("page", "P1"):
                continue                      # 不同页的区块坐标互不相干，不比间隙
            a, b = zones[zk[i]]["bbox"], zones[zk[j]]["bbox"]
            gap_x = max(a[0] - b[2], b[0] - a[2])      # >0 表示水平方向分离，值即间隙
            gap_y = max(a[1] - b[3], b[1] - a[3])
            if gap_x < 15 and gap_y < 15:
                yield (f"区块 {zk[i]} 与 {zk[j]} 靠得太近：水平间隙 {gap_x}、垂直间隙 {gap_y}"
                       f"（边框各外扩 5，两框间净空 = 间隙-10，需 ≥ 5）")
    for it in items:
        if it["designator"] not in boxes: continue
        a = boxes[it["designator"]]
        z = zones[it["zone"]]["bbox"]
        if a[0] < z[0] or a[1] < z[1] or a[2] > z[2] or a[3] > z[3]:
            yield f"{it['designator']} 越出区块 {it['zone']}：{[round(v) for v in a]} 不在 {z}"
        # 图框与标题栏
        if a[0] < 20 or a[1] < 20 or a[2] > SHEET_W - 20 or a[3] > SHEET_H - 20:
            yield f"{it['designator']} 越出图框：{[round(v) for v in a]}"
        if a[2] > SHEET_W - TITLE_W and a[1] < TITLE_H:
            yield f"{it['designator']} 压到标题栏：{[round(v) for v in a]}"
        # 标题带：note 最底行的字底 = y2-10-NOTE_LINE×行数，器件【真实占位顶】不得进入。
        # 真实占位顶 = 引脚顶 + 引线 + 网标（没有引脚数据时退回 fullBBox 顶 + 引线 + 网标，偏乐观但不比旧断言差）。
        if it["zone"] in zones:
            y2 = zones[it["zone"]]["bbox"][3]
            n = note_lines.get(it["zone"], 1)
            note_bottom = y2 - 10 - NOTE_LINE * n
            # 有 pin_tops 时它已是「真实占位顶 − LEAD − LABEL」的基准（符号本体顶 或 朝上引脚顶），这里统一加回；
            # 没有 pin_tops 时退回 fullBBox 顶（a[3]）+ 引线 + 网标。
            top_real = (pin_tops[it["designator"]] if it["designator"] in pin_tops else a[3]) + LEAD + LABEL
            if top_real > note_bottom:
                yield (f"{it['designator']} 侵入区块 {it['zone']} 的标题带：真实占位顶 {round(top_real)} > "
                       f"note 底 {round(note_bottom)}（引脚顶+引线{LEAD}+网标{LABEL}；note {n} 行）→ 上抬 bbox 顶或下移器件")


def _selftest() -> int:
    """文字框断言 + 矩阵可行性探针的变异测试。夹具合成（与真实文件无关，Temp 清掉也能跑）。
    登记式：case(名, fn) 逐条 try，汇总 {过}/{登记数}；分母不手抄，单条失败不中断，输出 [失败] 用例名。
    每条变异对应 2026-12-09 渲染图上真实出现过的叠字类型；断言必须对坏布局报警、对好布局安静。"""
    import copy
    # 夹具：电阻 R（体 ±10×±4，脚 ±20，左右出），二极管 D（体 ±10.5×±7.5，脚 ±20），开关 SW（脚在 (−10,−20)/(10,−20) 朝下）
    geo = {
        "R": {"bodyBBox": {"minX": -10, "minY": -4, "maxX": 10, "maxY": 4}, "fullBBox": {"minX": -20, "minY": -4, "maxX": 20, "maxY": 4},
              "pins": [{"pinNumber": "2", "x": 20, "y": 0, "side": "right"}, {"pinNumber": "1", "x": -20, "y": 0, "side": "left"}]},
        "D": {"bodyBBox": {"minX": -10.5, "minY": -7.5, "maxX": 10.5, "maxY": 7.5}, "fullBBox": {"minX": -20, "minY": -7.5, "maxX": 20, "maxY": 7.5},
              "pins": [{"pinNumber": "2", "x": 20, "y": 0, "side": "right"}, {"pinNumber": "1", "x": -20, "y": 0, "side": "left"}]},
        "SW": {"bodyBBox": {"minX": -10, "minY": -10, "maxX": 10, "maxY": 10}, "fullBBox": {"minX": -10, "minY": -20, "maxX": 10, "maxY": 10},
               "pins": [{"pinNumber": "1", "x": -10, "y": -20, "side": "bottom"}, {"pinNumber": "2", "x": 10, "y": -20, "side": "bottom"}]},
    }
    # 位号/值偏移 = EDA 读回的真实常量（attr_text_offsets.py 2026-12-09）
    off = {"R": {"Designator": [-10, 5], "Name": [-10, -15, "10kΩ"]},
           "D": {"Designator": [-10, 10], "Name": [-10, -20, "1N4148W"]},
           "SW": {"Designator": [15, -5], "Name": [15, -15, "MX1A-11NW"]}}
    def comps(x, y):
        return {"x": x, "y": y, "pins": [{"pinNumber": "1", "x": x - 20, "y": y}, {"pinNumber": "2", "x": x + 20, "y": y}]}
    cases, fails = [], []

    def case(name, fn):
        cases.append((name, fn))

    def run(name, fn):
        try:
            ok, why = fn()
            print(("  ✓ " if ok else "  ✗ ") + name + ("" if ok else f"  ← {why}"))
            if not ok:
                fails.append(name)
        except Exception as e:   # noqa: BLE001 —— 单条异常记为失败，不中断其余用例
            print(f"  ✗ {name}  ← 异常 {type(e).__name__}: {e}")
            fails.append(name)
    def expect(cond, msg):
        return (True, "") if cond else (False, msg or "条件为假")
    # T1 两颗电阻纵排：间距 20 → 上面的值 (y−15…−9) 与下面的位号 (y−20+5…+11) 同带 → 必报；间距 36 → 不报
    r_top = {"designator": "R", "x": 100, "y": 120}; r_bot = {"designator": "R", "x": 100, "y": 100}
    h20 = check_text_overlaps([r_top, r_bot], geo, {"R": comps(100, 120)}, off, {})
    case("T1 电阻间距 20：值 × 下一位号 被报", lambda: expect(
        len(h20) == 1 and h20[0][0] == "值" and h20[0][2] == "位号", "命中=%s" % (h20,)))
    r36 = {"designator": "R", "x": 100, "y": 84}
    h36 = check_text_overlaps([r_top, r36], geo, {"R": comps(100, 120)}, off, {})
    case("T1 电阻间距 36：安静", lambda: expect(h36 == [], "命中=%s" % (h36,)))
    # T2 竖网标 × 下方器件位号（矩阵区 24×3 处的根因）：SW 在 (100,150)，引脚 (90,130)/(110,130) 朝下，端点 y=120，
    #    竖字 K00 长 18 → y 120…138、x 84…90 / 104…110；D 在 (100,120)，位号 (90…108, 130…136) → 相交
    sw = {"designator": "SW", "x": 100, "y": 150}; d = {"designator": "D00", "x": 100, "y": 120}
    off["D00"] = off["D"]
    geo["D00"] = geo["D"]
    cs = {"SW": {"x": 100, "y": 150, "pins": [{"pinNumber": "1", "x": 90, "y": 130}, {"pinNumber": "2", "x": 110, "y": 130}]},
          "D00": {"x": 100, "y": 120, "pins": [{"pinNumber": "1", "x": 80, "y": 120}, {"pinNumber": "2", "x": 120, "y": 120}]}}
    lb = {"SW.1": ("COL0", 90, 120, 270), "SW.2": ("K00", 110, 120, 270), "D00.1": ("ROW0", 70, 120, 180), "D00.2": ("K00", 130, 120, 0)}
    hm = check_text_overlaps([sw, d], geo, cs, off, lb)
    # D00 位号 x 90…108（3 字符）、y 130…136；K00 竖字 x 104…110、y 120…138 → 相交
    case("T2 竖网标 K00 × 下方 D00 位号 被报（矩阵区根因）", lambda: expect(
        any({a[1], a[3]} == {"K00", "D00"} and "网标" in (a[0], a[2]) for a in hm), "命中=%s" % (hm,)))
    # T3 两条不同网络的竖网标在同一根竖线上（LEDK/BL_SW 共线事故）：必须报。两条竖字同 x=100，
    #    LEDK 从 130 向上 130…154、BL_SW 从 120 向上 120…155 → 相交
    case("T3 同竖线两条异网竖标：判重叠", lambda: expect(len(
        b3 := text_boxes({"designator": "X", "x": 0, "y": 0}, None, [("LEDK", 100, 130, 270), ("BL_SW", 100, 120, 90)])) == 2
        and boxes_overlap(b3[0], b3[1]), "两框不相交"))
    # T4 竖排 270 的字【向上】伸（渲染核定）：端点 (100,120) 的 K00 框应是 y 120…138，而不是 102…120
    case("T4 rot270 竖标从端点向上伸（方向模型）", lambda: expect(
        (b4 := text_boxes({"designator": "X", "x": 0, "y": 0}, None, [("K00", 100, 120, 270)]))[0][1] == 120
        and b4[0][3] == 120 + glyph_width("K00"), "框=%s" % (b4[0],)))
    # T5 相贴不算重叠、相交算
    case("T5 boxes_overlap 边界", lambda: expect(
        not boxes_overlap((0, 0, 10, 10), (10, 0, 20, 10)) and not boxes_overlap((0, 0, 10, 10), (0, 10, 10, 20))
        and boxes_overlap((0, 0, 10, 10), (9, 9, 20, 20)), ""))
    # T6 字宽标定：ASCII 6/字符（渲染量得 4–6.5），全角 12
    case("T6 glyph_width 标定值", lambda: expect(
        glyph_width("COL0") == 24 and glyph_width("3V3") == 18 and glyph_width("中") == 12, ""))
    # T7 无偏移数据的器件被跳过而不是崩
    case("T7 缺偏移的器件跳过", lambda: expect(
        check_text_overlaps([{"designator": "ZZ", "x": 1, "y": 1}], geo, None, off, None) == [], ""))
    # ---- 矩阵可行性探针（网标取自 wire_sch.build 的真实画法；2026-12-09 订正后的窗口）----
    # T8 偏移 30：旧布局 (70,60,30) 在真实画法下 84 处、四类都在场，且与渲染图逐类核过（过程记录 §三十）。
    #    四类都要钉：只钉一类时，「把某一类网标清空」的变异会漏网。
    def _t8():
        n, k, _, w = matrix_feasibility(70, 60, 30)
        want = (("位号:D#", "网标:K#"), ("值:SW#", "网标:COL#"), ("位号:D#", "值:SW#"), ("网标:K#", "网标:ROW#"))
        missing = [p for p in want if not any(p[0] in kk and p[1] in kk for kk in k)]
        return expect(n == 84 and not missing and w == 0, "n=%d w=%d 缺类=%s 种类=%s" % (n, w, missing, k))
    case("T8 旧布局 (70,60,30)：真实画法 84 处叠字、四类根因都在场（与渲染图一致）", _t8)
    # T9 最小可行解
    def _t9():
        n, k, wh, w = matrix_feasibility(110, 80, 50)
        return expect(n == 0 and w == 0 and wh == (673, 311), "n=%d w=%d 占位=%s" % (n, w, wh))
    case("T9 列距 110 × 行高 80 × 偏移 50：0 叠字，占位 673×311（最小可行解）", _t9)
    # T10 行高不足（60+30=90 > 80）→ 上一行 SW 位号 × D 值（窗口下界随偏移联动）
    def _t10():
        n, k, _, w = matrix_feasibility(110, 80, 60)
        return expect(n > 0 and any("位号:SW#" in kk and "值:D#" in kk for kk in k), "n=%d 种类=%s" % (n, k))
    case("T10 偏移 60 配行高 80：D 值反撞上一行 SW 位号（行高 ≥ 偏移+30）", _t10)
    case("T10b 偏移 60 配行高 90：0 叠字", lambda: expect(matrix_feasibility(110, 90, 60)[0] == 0, ""))
    # T10c 偏移 30/40：行高列距拉到多大都 0 解（第一硬约束）
    def _t10c():
        bad = [(cp, rp) for cp in (110, 130, 150) for rp in (80, 100, 120) for o in (30, 40) if matrix_feasibility(cp, rp, o)[0] == 0]
        return expect(not bad, "出现 0 叠字解=%s" % (bad,))
    case("T10c 偏移 30/40：任意行高列距都无解", _t10c)
    # T10d 列距 90 不够：相邻列 D 的横排网标 ROW(左列右伸) 与 K(右列左伸) 同一水平线相交。
    #    这是 2026-12-09 事故的锚：旧手写模型给出的「90×75×50 → 0 叠字」在真实画法下是 20 处。把「列距 ≥ 110」钉死。
    def _t10d():
        n, k, _, w = matrix_feasibility(90, 80, 50)
        return expect(n > 0 and any("网标:K#" in kk and "网标:ROW#" in kk for kk in k), "n=%d 种类=%s" % (n, k))
    case("T10d 列距 90：相邻列 D 的横排网标 K×ROW 相交（列距 ≥ 110 的依据）", _t10d)
    # T10e 模型 = 实际画法：D 的网标框必须与 wire_sch.build 逐框一致（ROW 在左横排、K 在右横排）。
    #    事故根源是探针自建了一份网标模型；这条把「同源」变成断言。
    def _t10e():
        from wire_sch import build as _wb
        g = {"SW00": geo["SW"], "D00": geo["D"]}
        c = {"SW00": {"x": 0, "y": 0, "pins": [{"pinNumber": "1", "x": -10, "y": -20}, {"pinNumber": "2", "x": 10, "y": -20}]},
             "D00": {"x": 0, "y": -50, "pins": [{"pinNumber": "1", "x": -20, "y": -50}, {"pinNumber": "2", "x": 20, "y": -50}]}}
        nets = [{"net": "COL0", "pins": ["SW00.1"]}, {"net": "K00", "pins": ["SW00.2", "D00.2"]}, {"net": "ROW0", "pins": ["D00.1"]}]
        wires, labels, pr = _wb(c, g, nets)
        if pr:
            return False, "wire_sch.build 自检问题 %s" % (pr,)
        lab = {w_["ref"]: (l["net"], l["x"], l["y"], l["rotation"]) for w_, l in zip(wires, labels)}
        d_boxes = text_boxes({"designator": "D00", "x": 0, "y": -50}, off["D"], [lab["D00.1"], lab["D00.2"]])
        nets_only = [b for b in d_boxes if b[4] == "网标"]
        row = next(b for b in nets_only if b[5] == "ROW0"); kk = next(b for b in nets_only if b[5] == "K00")
        return expect(lab["D00.1"][3] == 180 and lab["D00.2"][3] == 0            # 横排
                      and row[0] < -30 and row[2] == -30 and row[3] - row[1] == TXT_H   # ROW 在左、向左伸、字高=横排
                      and kk[0] == 30 and kk[2] > 30 and kk[3] - kk[1] == TXT_H,        # K 在右、向右伸
                      "ROW=%s K=%s rot=%s/%s" % (row, kk, lab["D00.1"][3], lab["D00.2"][3]))
    case("T10e 探针网标模型与 wire_sch.build 同源（D：ROW 左横排 / K 右横排）", _t10e)
    # T10f 第 4 个返回值（引线自检问题数）必须非平凡：列距 60 时相邻二极管引线端点相接（D00.2 右伸到 x+30，
    #    D01.1 左伸到 x+60−30 = x+30），wire_sch.build 的共线断言必须拦下。没有这条，「问题数恒 0」的变异漏网
    #    （2026-12-09 反向变异 M6 实测）。
    def _t10f():
        n, k, wh, w = matrix_feasibility(60, 80, 50)
        return expect(w > 0, "引线问题数=%d（列距 60 本应被 wire_sch 自检拦截）" % (w,))
    case("T10f 列距 60：wire_sch 引线自检问题数 > 0（第 4 返回值非恒 0）", _t10f)
    # T13/T14 分页（2026-12-09 用户决议：矩阵单独一页）。夹具合成：给 zone_plan 的每个位号造几何、清单元数据与引脚读回，
    #      不给 --attr-offsets（本组只验分页结构；文字框在同页/跨页的判定由 T2 与反向变异负责）。
    #      必须带 --comps（与门禁用法一致）：不带时标题带退回「fullBBox 顶 + 引线 + 网标」，对左右出脚/朝下出脚的
    #      无源件偏严（R5 真实坐标下也报）——这是既有的保守行为，不是分页的问题。
    def _paged_fixture(td):
        plan = zone_plan()
        des = [it["designator"] for it in plan["items"]]
        # 夹具几何按类取真实包围盒
        def _bb(d):
            if d.startswith("SW"):  return {"minX": -11.5, "minY": -20, "maxX": 11.5, "maxY": 6.5}
            if d.startswith("D"):   return {"minX": -20, "minY": -7.5, "maxX": 20, "maxY": 7.5}
            if d.startswith(("R", "C")): return {"minX": -20, "minY": -4, "maxX": 20, "maxY": 4}
            return {"minX": -1, "minY": -1, "maxX": 1, "maxY": 1}
        g = {d: {"bodyBBox": _bb(d), "fullBBox": _bb(d), "pins": []} for d in des}
        meta = {"projectId": "x", "schematicName": "S", "pageName": "P1",
                "items": [{"designator": d, "libraryUuid": "L", "name": "N", "symbolUuid": "U"} for d in des]}
        # pins 必须非空：main() 只对「有引脚读回」的器件按真实占位算标题带，空 pins 会被跳过退回 fullBBox 模式（对 R5 偏严）
        comps = {it["designator"]: {"x": it["x"], "y": it["y"],
                                  "pins": [{"pinNumber": "1", "x": it["x"] - 20, "y": it["y"]}, {"pinNumber": "2", "x": it["x"] + 20, "y": it["y"]}]}
                 for it in plan["items"]}
        gp, mp, cp = os.path.join(td, "g.json"), os.path.join(td, "m.json"), os.path.join(td, "c.json")
        open(gp, "w", encoding="utf-8").write(json.dumps(g)); open(mp, "w", encoding="utf-8").write(json.dumps(meta))
        open(cp, "w", encoding="utf-8").write(json.dumps(comps))
        return gp, mp, cp
    def _t13():
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            gp, mp, cp = _paged_fixture(td)
            od = os.path.join(td, "pages")
            rc = main(["--geometry", gp, "--placement-meta", mp, "--out", os.path.join(td, "p1.json"), "--comps", cp,
                       "--titles-out", os.path.join(td, "t1.json"), "--pages-out-dir", od])
            if rc != 0:
                return False, "main rc=%d" % rc
            docs = {pg: json.load(open(os.path.join(od, "放置清单_%s.json" % pg), encoding="utf-8")) for pg in ("P1", "P2")}
            tits = {pg: json.load(open(os.path.join(od, "区块标题_%s.json" % pg), encoding="utf-8")) for pg in ("P1", "P2")}
            # --out/--titles-out 必须与 pages/ 下 P1 的那份逐字节一致（两处输出同源，不能一份新一份旧）
            single = json.load(open(os.path.join(td, "p1.json"), encoding="utf-8"))
            single_t = json.load(open(os.path.join(td, "t1.json"), encoding="utf-8"))
        d1, d2 = docs["P1"], docs["P2"]
        s1 = {i["designator"] for i in d1["items"]}; s2 = {i["designator"] for i in d2["items"]}
        matrix = {f"SW{r}{c}" for r in range(4) for c in range(6)} | {f"D{r}{c}" for r in range(4) for c in range(6)}
        why = []
        if d1["pageName"] != "P1" or d2["pageName"] != "P2": why.append("pageName %s/%s" % (d1["pageName"], d2["pageName"]))
        if s2 != matrix: why.append("P2 不是恰好矩阵 48 颗：%d" % len(s2))
        if len(s1) != 21 or (s1 & matrix): why.append("P1 应为 21 颗且不含矩阵：%d" % len(s1))
        if s1 & s2: why.append("跨页位号重复 %s" % sorted(s1 & s2))
        if len(s1 | s2) != 69: why.append("并集 %d ≠ 69" % len(s1 | s2))
        if set(d1["zones"]) != {"usb", "power", "mcu", "backlight", "lcd"} or set(d2["zones"]) != {"matrix"}: why.append("区块分页不对")
        if any(i.get("page") != "P2" for i in d2["items"]) or any(i.get("page") != "P1" for i in d1["items"]): why.append("items.page 不对")
        if {t["kind"] for t in tits["P2"]} != {"title", "note"} or not tits["P1"]: why.append("标题分页不对")
        if single != d1: why.append("--out 与 pages/P1 放置清单不一致")
        if single_t != tits["P1"]: why.append("--titles-out 与 pages/P1 标题不一致（%d vs %d 条）" % (len(single_t), len(tits["P1"])))
        return (not why), "; ".join(why)
    case("T13 按页输出：P1 21 颗不含矩阵 / P2 恰为矩阵 48 颗 / 位号无跨页重复 / 区块与标题随页", _t13)
    def _t14():
        plan = zone_plan()
        if check_pages(plan):
            return False, "正例不应报问题：%s" % check_pages(plan)
        bad1 = copy.deepcopy(plan)
        for it in bad1["items"]:
            if it["designator"] == "SW00":
                it["page"] = "P1"; it["zone"] = "mcu"          # 把一颗矩阵件塞回 P1 的 mcu 区块（页与区块一致，但位号不冲突）
        first = next(i for i in bad1["items"] if i["designator"] == "D00")
        dup = copy.deepcopy(first); dup["designator"] = "SW01"  # 制造位号重复：D00 的副本冒名 SW01
        bad1["items"].append(dup)
        bad2 = copy.deepcopy(plan)
        next(i for i in bad2["items"] if i["designator"] == "R1")["page"] = "P2"   # 器件页 ≠ 所属区块页
        bad3 = copy.deepcopy(plan)
        del bad3["items"][0]["page"]                                                # 器件没有页
        p1, p2, p3 = check_pages(bad1), check_pages(bad2), check_pages(bad3)
        ok = any("位号重复" in x for x in p1) and any(x.startswith("R1 ") for x in p2) and any("没有页" in x for x in p3)
        return ok, "p1=%s p2=%s p3=%s" % (p1, p2, p3)
    case("T14 check_pages：位号重复 / 器件页≠区块页 / 无页 三类都报，正例安静", _t14)
    def _t14b():
        # 跨页不比重叠：P1 的 U1 与 P2 的 SW00 即使坐标相同也不报（分页首版漏了这层，37 处假重叠）
        plan = zone_plan()
        items = copy.deepcopy(plan["items"])
        for it in items:
            if it["designator"] == "SW00":
                it["x"], it["y"] = next((i["x"], i["y"]) for i in items if i["designator"] == "U1")
        g = {it["designator"]: {"fullBBox": {"minX": -5, "minY": -5, "maxX": 5, "maxY": 5}} for it in items}
        probs = [p for p in check_overlap(items, g, plan["zones"]) if "器件重叠" in p]
        return (not probs), "跨页被比出重叠：%s" % probs
    case("T14b 跨页同坐标不报重叠（P1 的 U1 与 P2 的 SW00 重合）", _t14b)
    def _t14c():
        # 跨页的区块不比间隙：把 P2 的 matrix 区块挪到与 P1 的 mcu 区块同一位置（边框重叠），不应报「靠得太近」
        plan = zone_plan()
        zones = copy.deepcopy(plan["zones"])
        zones["matrix"]["bbox"] = list(zones["mcu"]["bbox"])
        items = [it for it in plan["items"] if it["designator"] not in ("SW00", "D00")]
        g = {it["designator"]: {"fullBBox": {"minX": -1, "minY": -1, "maxX": 1, "maxY": 1}} for it in items}
        probs = [p for p in check_overlap(items, g, zones) if "靠得太近" in p]
        return (not probs), "跨页区块被比出间隙问题：%s" % probs
    case("T14c 跨页区块同位置不比间隙（P2 的 matrix 与 P1 的 mcu 重合）", _t14c)
    def _t14d():
        # 文字框比较也只比同页：P1 的 R 与 P2 的 R 即使坐标相同（文字框完全重合），也不应报叠字。
        # 2026-12-09 反向变异 M8 实测：去掉 check_text_overlaps 里的同页判断后 22 条全绿——这条断言此前无人把守。
        r_p1 = {"designator": "R", "x": 100, "y": 120, "page": "P1"}
        r_p2 = {"designator": "R", "x": 100, "y": 120, "page": "P2"}
        hits = check_text_overlaps([r_p1, r_p2], geo, {"R": comps(100, 120)}, off, {})
        same = check_text_overlaps([dict(r_p1, page="P2"), r_p2], geo, {"R": comps(100, 120)}, off, {})
        return expect(hits == [] and len(same) == 2, "跨页命中=%s（应为 0）；同页自叠命中=%d（应 >0，证明夹具本身会撞）" % (hits, len(same)))
    case("T14d 跨页同坐标的文字框不报叠字；同页同坐标必报", _t14d)
    # T11/T12 输入错误退出码 2 ≠ 设计不通过 1（2026-12-09：G3-12 缺 位号锚点 文件被门禁记成「设计失败」）
    import tempfile, os
    with tempfile.TemporaryDirectory() as td:
        bad = os.path.join(td, "bad.json"); open(bad, "w", encoding="utf-8").write("{not json")
        case("T11 输入文件不存在 → 退出码 2（不是 1）", lambda: expect(main(
            ["--geometry", os.path.join(td, "nope.json"), "--placement-meta", bad, "--out", os.path.join(td, "o.json")]) == 2, ""))
        def _t12():
            try:   # 预检失效时会抛 JSONDecodeError；包一层让它体现为 ✗ 而不是整个 selftest 崩溃
                rc12 = main(["--geometry", bad, "--placement-meta", bad, "--out", os.path.join(td, "o.json")])
            except Exception as e:   # noqa: BLE001
                rc12 = "EXC:" + type(e).__name__
            return expect(rc12 == 2, "rc=%s" % (rc12,))
        case("T12 输入不是合法 JSON → 退出码 2（不是异常/1）", _t12)
    # T15 输入是合法 JSON、但不是该参数要的东西 → 退出码 2（2026-12-09：位号锚点误喂 --netlist，深处 KeyError 崩溃、退出码 1）
    def _t15():
        import tempfile as _tf
        with _tf.TemporaryDirectory() as td:
            ao = os.path.join(td, "ao.json")
            json.dump({"_note": "x", "items": {"R1": {"Designator": [0, 0]}}}, open(ao, "w", encoding="utf-8"))
            gp2, mp2 = os.path.join(td, "g.json"), os.path.join(td, "m.json")
            json.dump({"R1": {"fullBBox": {"minX": -1, "minY": -1, "maxX": 1, "maxY": 1}}}, open(gp2, "w", encoding="utf-8"))
            json.dump({"items": []}, open(mp2, "w", encoding="utf-8"))
            rc15 = main(["--geometry", gp2, "--placement-meta", mp2, "--out", os.path.join(td, "o.json"), "--netlist", ao])
            rc15b = main(["--geometry", ao, "--placement-meta", mp2, "--out", os.path.join(td, "o.json")])
        return expect(rc15 == 2 and rc15b == 2, "喂错网表 rc=%s；喂错几何 rc=%s（都应 2）" % (rc15, rc15b))
    case("T15 合法 JSON 但喂错参数（锚点当网表 / 锚点当几何）→ 退出码 2", _t15)
    # T16 --placement-meta 多份清单（分页后 P1 + P2）：合并取全工程元数据；同位号元数据冲突 → rc 2
    #    判别力：A、B 各含一半位号，只有「真的合并」才齐 → rc 0；只取第一份则缺料 rc 1。不这样设计的话
    #    「不合并」与「合并」都报缺料，变异会漏网。
    def _t16():
        import tempfile as _tf
        with _tf.TemporaryDirectory() as td:
            plan16 = zone_plan()
            des16 = [it["designator"] for it in plan16["items"]]
            half = len(des16) // 2
            geo16 = os.path.join(td, "geo16.json")
            # 几何用 T13 夹具同款（按类取真实包围盒）——本条只验合并，不该被越界/重叠检查牵连
            def _bb16(d):
                if d.startswith("SW"):  return {"minX": -11.5, "minY": -20, "maxX": 11.5, "maxY": 6.5}
                if d.startswith("D"):   return {"minX": -20, "minY": -7.5, "maxX": 20, "maxY": 7.5}
                if d.startswith(("R", "C")): return {"minX": -20, "minY": -4, "maxX": 20, "maxY": 4}
                return {"minX": -1, "minY": -1, "maxX": 1, "maxY": 1}
            json.dump({d: {"fullBBox": _bb16(d), "pins": []} for d in des16}, open(geo16, "w", encoding="utf-8"))
            # 必须带 --comps（与 T13、门禁用法一致）：不带时标题带退回 fullBBox 估法，R5 在真实坐标下必报
            # 「侵入标题带 796 > 778」（既有的保守行为，schematic-rules §13.7 已登记）——那不是合并的问题
            cp16 = os.path.join(td, "c16.json")
            json.dump({it["designator"]: {"x": it["x"], "y": it["y"], "pins": [
                {"pinNumber": "1", "x": it["x"] - 20, "y": it["y"]}, {"pinNumber": "2", "x": it["x"] + 20, "y": it["y"]}]}
                for it in plan16["items"]}, open(cp16, "w", encoding="utf-8"))
            def _doc(ds, name_of=lambda d: "N"):
                return {"projectId": "p", "schematicName": "S", "items": [
                    {"designator": d, "libraryUuid": "L", "name": name_of(d), "symbolUuid": "U"} for d in ds]}
            A, B, C, D = (os.path.join(td, x) for x in ("A.json", "B.json", "C.json", "D.json"))
            json.dump(_doc(des16[:half]), open(A, "w", encoding="utf-8"))
            json.dump(_doc(des16[half:]), open(B, "w", encoding="utf-8"))
            # C 与 A 在首位号上元数据不同（name 改了）
            json.dump(_doc(des16[:half], name_of=lambda d: "OTHER" if d == des16[0] else "N"), open(C, "w", encoding="utf-8"))
            # D 与 A 顶层 schematicName 不同
            _d = _doc(des16[half:]); _d["schematicName"] = "OTHER"; json.dump(_d, open(D, "w", encoding="utf-8"))
            o16 = os.path.join(td, "o.json")
            rc_ab = main(["--geometry", geo16, "--placement-meta", A, B, "--comps", cp16, "--out", o16])        # 合并后齐 → 0
            rc_a = main(["--geometry", geo16, "--placement-meta", A, "--comps", cp16, "--out", o16])            # 只有一半 → 1
            rc_ac = main(["--geometry", geo16, "--placement-meta", A, C, "--comps", cp16, "--out", o16])        # 同位号元数据冲突 → 2
            rc_ad = main(["--geometry", geo16, "--placement-meta", A, D, "--comps", cp16, "--out", o16])        # 顶层不一致 → 2
        return expect(rc_ab == 0 and rc_a == 1 and rc_ac == 2 and rc_ad == 2,
                      "A+B 应 0 得 %s；仅 A 应 1 得 %s；元数据冲突应 2 得 %s；顶层冲突应 2 得 %s" % (rc_ab, rc_a, rc_ac, rc_ad))
    case("T16 --placement-meta 多份合并；同位号元数据冲突 / 顶层冲突 → 退出码 2", _t16)
    def _t17():
        # 第 43 个缺陷防回归：阻容引脚 rel_y=0，锚点 y 必须在 10 栅格，否则 DRC 报 NETOBJECTONGRID。
        # 判据用 zone_plan() 真实输出，不手抄坐标表。
        plan = zone_plan()
        bad = []
        for it in plan["items"]:
            d = it["designator"]
            if not d.startswith(("R", "C")):
                continue                      # 只管阻容：SW/D/J/U/LCD/Q/TP 的引脚 rel_y 不是 0
            if it["x"] % 10 != 0 or it["y"] % 10 != 0:
                bad.append("%s(%s,%s)" % (d, it["x"], it["y"]))
        return expect(not bad, "以下阻容锚点不在 10 栅格（会触发 DRC NETOBJECTONGRID）：%s" % (bad,))
    case("T17 阻容锚点全在 10 栅格（第 43 个缺陷防回归）", _t17)

    def _t18():
        # 电源区同列纵向间距 >= 36：无源件纵向堆叠的文字框下限。
        # 2026-12-11 试 C1=720（与 C2 间距 40）时 VBUS/GND 网标相撞；间距 30 时 C1 值撞 C2 位号。
        plan = zone_plan()
        by_col = {}
        for it in plan["items"]:
            if it.get("zone") != "power":
                continue
            by_col.setdefault(it["x"], []).append((it["y"], it["designator"]))
        bad = []
        for x, rows in by_col.items():
            rows.sort(reverse=True)
            for i in range(len(rows) - 1):
                gap = rows[i][0] - rows[i + 1][0]
                if gap < 36:
                    bad.append("x=%s %s(%s)-%s(%s) 间距 %s" % (x, rows[i][1], rows[i][0],
                                                               rows[i + 1][1], rows[i + 1][0], gap))
        return expect(not bad, "电源区同列间距 < 36：%s" % (bad,))
    case("T18 电源区同列纵向间距 >= 36（无源件堆叠文字框下限）", _t18)

    def _t19():
        # J1 的 y=705 是【有意】保留的：它的引脚 rel_y 是 5 的奇数倍，705+5=710 落栅格，
        # 实测 DRC 不报。这条钉住它，防止有人「顺手栅格化」把 705 改成 710/700 反而出问题。
        plan = zone_plan()
        j1 = [it for it in plan["items"] if it["designator"] == "J1"]
        if len(j1) != 1:
            return (False, "J1 应恰好 1 颗，实际 %d" % len(j1))
        return expect(j1[0]["y"] == 705 and j1[0]["x"] == 90,
                      "J1 应保持在 (90,705)，实际 (%s,%s)" % (j1[0]["x"], j1[0]["y"]))
    case("T19 J1 锚点保持 (90,705)（引脚 rel_y 为 5 奇数倍，实测不触发 DRC）", _t19)
    # ---- 第 44 个缺陷（2026-12-11）：build 必须按页跑，跨页引线不得当同页比对 ----
    # 夹具刻意照抄事故现场：P1 有一颗 C（引脚 1 在 (450,630)，属 VBUS），P2 有 SW（引脚 1 在
    # (450,640)，属 COL2、朝下拉线）。合并跑时 SW.1 的竖引线正好压在 C.1 的连接点上 → 假阳性。
    def _d44_fixture(same_page=False):
        g = {"C": geo["R"], "SW": geo["SW"]}
        c = {"C": {"x": 470, "y": 630, "pins": [{"pinNumber": "1", "x": 450, "y": 630},
                                                 {"pinNumber": "2", "x": 490, "y": 630}]},
             "SW": {"x": 460, "y": 660, "pins": [{"pinNumber": "1", "x": 450, "y": 640},
                                                  {"pinNumber": "2", "x": 470, "y": 640}]}}
        nets = [{"net": "VBUS", "pins": ["C.1", "C.2"]}, {"net": "COL2", "pins": ["SW.1"]},
                {"net": "K02", "pins": ["SW.2"]}]
        pg = "P1" if same_page else "P2"
        items = [{"designator": "C", "x": 470, "y": 630, "page": "P1"},
                 {"designator": "SW", "x": 460, "y": 660, "page": pg}]
        return g, c, nets, items

    def _t20():
        from wire_sch import build as _wb
        g, c, nets, items = _d44_fixture()
        # 前置：合并跑【确实】会报（否则这条用例的夹具没有判别力，变成恒真）
        _, _, merged_prob = _wb(c, g, nets)
        if not merged_prob:
            return False, "夹具失效：合并跑未报跨页冲突，这条用例无法区分修没修"
        lab, prob = build_labels_by_page(items, c, g, nets)
        return expect(not prob, "按页跑仍报：%s" % (prob,))

    case("T20 跨页引线穿过它页连接点：按页跑不报（合并跑会报，第 44 个缺陷）", _t20)

    def _t21():
        g, c, nets, items = _d44_fixture()
        lab, prob = build_labels_by_page(items, c, g, nets)
        want = {"C.1", "C.2", "SW.1", "SW.2"}
        return expect(set(lab) == want, "标签 ref 应为 %s，实际 %s" % (sorted(want), sorted(lab)))

    case("T21 按页跑的标签覆盖两页全部引脚（不因分页漏掉任何一颗）", _t21)

    def _t22():
        # 同页冲突必须【照报】——修掉跨页假阳性的同时不能把真阳性也一起放走。
        g, c, nets, items = _d44_fixture(same_page=True)
        _, prob = build_labels_by_page(items, c, g, nets)
        return expect(any("穿过" in p for p in prob), "同页冲突应照报，实际：%s" % (prob,))

    case("T22 同样坐标放同页：冲突照报（防「按页」把真阳性一起放过）", _t22)

    def _t23():
        # main() 端到端：纯函数用例测不到 main() 里的调用（MD8 教训）。
        # 真实事故是 main() 合并跑；这里把跨页冲突喂进 main()，必须不因假阳性 rc=1。
        import tempfile
        g, c, nets, items = _d44_fixture()
        fake_plan = {"items": [{"designator": it["designator"], "x": it["x"], "y": it["y"],
                                "zone": "z1" if it["page"] == "P1" else "z2", "page": it["page"]} for it in items],
                     "zones": {"z1": {"page": "P1", "title": "区一", "note": "n1",
                                      "bbox": [400, 600, 600, 700], "rect": {"x": 395, "y": 595, "width": 210, "height": 110}},
                               "z2": {"page": "P2", "title": "区二", "note": "n2",
                                      "bbox": [400, 600, 600, 700], "rect": {"x": 395, "y": 595, "width": 210, "height": 110}}}}
        meta = {"projectId": "x", "schematicName": "S", "pageName": "P1",
                "items": [{"designator": d, "libraryUuid": "L", "name": "N", "symbolUuid": "U"} for d in g]}
        attr = {"items": {"C": {"Designator": [-10, 5], "Name": [-10, -15, "100nF"]},
                          "SW": {"Designator": [15, -5], "Name": [15, -15, "MX1A-11NW"]}}}
        real_zone_plan = globals()["zone_plan"]
        globals()["zone_plan"] = lambda: fake_plan
        try:
            with tempfile.TemporaryDirectory() as td:
                gp, mp, cp, ap, np_ = (os.path.join(td, n) for n in ("g.json", "m.json", "c.json", "a.json", "n.json"))
                open(gp, "w", encoding="utf-8").write(json.dumps(g))
                open(mp, "w", encoding="utf-8").write(json.dumps(meta))
                open(cp, "w", encoding="utf-8").write(json.dumps(c))
                open(ap, "w", encoding="utf-8").write(json.dumps(attr))
                open(np_, "w", encoding="utf-8").write(json.dumps({"nets": nets}))
                rc = main(["--geometry", gp, "--placement-meta", mp, "--out", os.path.join(td, "p1.json"),
                           "--titles-out", os.path.join(td, "t1.json"), "--pages-out-dir", os.path.join(td, "pages"),
                           "--comps", cp, "--attr-offsets", ap, "--netlist", np_])
        finally:
            globals()["zone_plan"] = real_zone_plan
        return expect(rc == 0, "main rc=%d（跨页假阳性会让 rc=1 并报「穿过」）" % rc)

    case("T23 main() 端到端：跨页冲突喂入 main 不再因假阳性 rc=1", _t23)

    def _t24():
        # MD44-4 挖出的缺口：main() 的 wprob 阻断没有端到端覆盖。
        # T23 只验「跨页假阳性不 rc=1」，没验反方向 —— 同页真冲突必须被 wprob 阻断。
        #
        # ⚠ 断言不能只看 rc==1：rc 是【聚合】信号。实测摘掉 `if wprob: return 1`（MD44-4）后
        #   本夹具仍 rc=1 —— 来自另一条判据「文字重叠：位号「C」 与 网标「K02」」。
        #   也就是说 `rc == 1` 分不清「wprob 阻断生效」和「别的判据碰巧也 rc=1」，是恒真式弱断言。
        #   所以这里断言 wprob 阻断的【唯一可观测特征】：stderr 里出现它的报文。
        import contextlib
        import io
        import tempfile
        g, c, nets, items = _d44_fixture(same_page=True)
        fake_plan = {"items": [{"designator": it["designator"], "x": it["x"], "y": it["y"],
                                "zone": "z1", "page": it["page"]} for it in items],
                     "zones": {"z1": {"page": "P1", "title": "区一", "note": "n1",
                                      "bbox": [400, 600, 600, 700], "rect": {"x": 395, "y": 595, "width": 210, "height": 110}}}}
        meta = {"projectId": "x", "schematicName": "S", "pageName": "P1",
                "items": [{"designator": d, "libraryUuid": "L", "name": "N", "symbolUuid": "U"} for d in g]}
        attr = {"items": {"C": {"Designator": [-10, 5], "Name": [-10, -15, "100nF"]},
                          "SW": {"Designator": [15, -5], "Name": [15, -15, "MX1A-11NW"]}}}
        real_zone_plan = globals()["zone_plan"]
        globals()["zone_plan"] = lambda: fake_plan
        try:
            with tempfile.TemporaryDirectory() as td:
                gp, mp, cp, ap, np_ = (os.path.join(td, n) for n in ("g.json", "m.json", "c.json", "a.json", "n.json"))
                open(gp, "w", encoding="utf-8").write(json.dumps(g))
                open(mp, "w", encoding="utf-8").write(json.dumps(meta))
                open(cp, "w", encoding="utf-8").write(json.dumps(c))
                open(ap, "w", encoding="utf-8").write(json.dumps(attr))
                open(np_, "w", encoding="utf-8").write(json.dumps({"nets": nets}))
                so, se = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(so), contextlib.redirect_stderr(se):
                    rc = main(["--geometry", gp, "--placement-meta", mp, "--out", os.path.join(td, "p1.json"),
                               "--titles-out", os.path.join(td, "t1.json"), "--pages-out-dir", os.path.join(td, "pages"),
                               "--comps", cp, "--attr-offsets", ap, "--netlist", np_])
        finally:
            globals()["zone_plan"] = real_zone_plan
        err = se.getvalue()
        if "wire_sch.build 自检" not in err:
            return False, "stderr 里没有 wprob 阻断报文（rc=%d）——阻断未生效；实际 stderr：%r" % (rc, err[:200])
        if "穿过" not in err:
            return False, "报文里没有「穿过」（同页真冲突应被点名）：%r" % (err[:200],)
        return expect(rc == 1, "main rc=%d（wprob 阻断应返回 1）" % rc)

    case("T24 main() 端到端：同页真冲突必须被 wprob 阻断（断言报文，非只 rc）", _t24)

    for name, fn in cases:
        run(name, fn)
    print(f"zone_layout selftest: {len(cases) - len(fails)}/{len(cases)}" + (f"，失败：{fails}" if fails else ""))
    return 1 if fails else 0


def _merge_by_designator(paths, opt_name):
    """把多份「{位号: {...}}」字典按位号合并（read_sch.py / attr_text_offsets.py 的按页输出）。
    attr_offsets 允许 {items: {...}} 包装。同一位号在多份里内容不同 → 打印输入错误并返回 None（调用方返回 2）。
    """
    merged, src = {}, {}
    for p in paths:
        d = json.loads(Path(p).read_text(encoding="utf-8"))
        d = d.get("items", d) if isinstance(d, dict) and "items" in d and isinstance(d["items"], dict) and opt_name == "attr-offsets" else d
        if not isinstance(d, dict):
            print(f"输入错误：--{opt_name} 应是 {{位号: ...}} 对象：{p}", file=sys.stderr)
            return None
        for k, v in d.items():
            if k in src and src[k] != v:
                print(f"输入错误：--{opt_name} 多份文件里位号 {k} 的内容不一致（{src[k]} ≠ {v}）", file=sys.stderr)
                return None
            src[k] = v
            merged[k] = v
    return merged


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    if argv is None:
        argv = sys.argv[1:]
    if "--selftest" in argv:
        return _selftest()
    ap.add_argument("--geometry", required=True, help="symbol_geometry.py 的输出（复用 fullBBox 与器件元数据）")
    ap.add_argument("--placement-meta", required=True, nargs="+",
                    help="放置清单（提供 libraryUuid/deviceName/symbolUuid/lcsc）。按页拆分后给多份（P1 P2 …），合并取全工程元数据")
    ap.add_argument("--out", required=True, help="第 1 页（P1）的放置清单。多页计划下其余页写到 --pages-out-dir")
    ap.add_argument("--titles-out", default=None, help="第 1 页（P1）的区块标题文字清单")
    ap.add_argument("--pages-out-dir", default=None,
                    help="按页各写一份：<dir>/放置清单_<页名>.json 与 区块标题_<页名>.json（P1 也写）。计划含多页而未给出时只写 P1 并打 warn")
    ap.add_argument("--lib-devices", default=None,
                    help="lookup_devices.py 的输出（料号→库 Device 名）。给出则在产出前核对每个 name，不过不落盘")
    ap.add_argument("--allow-deviation", default=None, help="已登记放置偏差 JSON（如 R2/R3 待 ECR-001）")
    ap.add_argument("--comps", default=None, nargs="+", help="read_sch.py 的输出（引脚绝对坐标）。按页读回后给多份。给出则标题带按真实引脚顶算；不给退回 fullBBox 并打 warn")
    ap.add_argument("--attr-offsets", default=None, nargs="+", help="attr_text_offsets.py 的输出（位号/值真实锚点偏移）。按页读回后给多份。给出则检查文字框不重叠")
    ap.add_argument("--netlist", default=None, help="网表（网名）。与 --comps/--attr-offsets 一起给出时网标也纳入文字框检查")
    ns = ap.parse_args(argv)

    # 输入文件预检：缺文件 / 坏 JSON 是「输入错误」退出码 2，不是「设计不通过」1（library-rules §18）。
    # 2026-12-09 事故：G3-12 引用的 位号锚点_P1.json 尚未生成，FileNotFoundError → 退出码 1，
    # 门禁把它记成「设计失败」，与真的叠字混在一起。
    _inputs = [("geometry", ns.geometry)] + [("placement-meta", _p) for _p in ns.placement_meta]
    _inputs += [(k, _p) for k in ("comps", "attr_offsets") for _p in (getattr(ns, k) or [])]
    _inputs += [(k, getattr(ns, k)) for k in ("lib_devices", "allow_deviation", "netlist") if getattr(ns, k)]
    for _name, _p in _inputs:
        if not Path(_p).is_file():
            print(f"输入错误：--{_name.replace('_', '-')} 指向的文件不存在：{_p}", file=sys.stderr)
            return 2
        try:
            json.loads(Path(_p).read_text(encoding="utf-8"))
        except (ValueError, OSError) as e:
            print(f"输入错误：--{_name.replace('_', '-')} 不是合法 JSON（{type(e).__name__}）：{_p}", file=sys.stderr)
            return 2

    # 结构校验：文件是合法 JSON 但不是「这个参数要的东西」同样是输入错误（退出码 2），不能等到深处 KeyError/TypeError 崩溃。
    # 2026-12-09 实测：把位号锚点文件误喂给 --netlist，在 _build_wires 处 KeyError: 'nets' 崩溃、退出码 1——
    # 门禁会把它记成「设计不通过」。喂错文件是输入错误，必须与叠字分开计。
    def _need(cond, what):
        if not cond:
            print(f"输入错误：{what}", file=sys.stderr)
            return False
        return True
    _struct_ok = True
    if ns.netlist:
        _nl_peek = json.loads(Path(ns.netlist).read_text(encoding="utf-8"))
        _struct_ok &= _need(isinstance(_nl_peek, dict) and isinstance(_nl_peek.get("nets"), list)
                            and all(isinstance(n, dict) and "net" in n and isinstance(n.get("pins"), list) for n in _nl_peek["nets"]),
                            f"--netlist 应是含 nets[].net / nets[].pins 的对象（wire_sch 的输入）：{ns.netlist}；"
                            f"实际顶层键 {list(_nl_peek)[:6] if isinstance(_nl_peek, dict) else type(_nl_peek).__name__}")
    if _struct_ok:
        _geo_peek = json.loads(Path(ns.geometry).read_text(encoding="utf-8"))
        _struct_ok &= _need(isinstance(_geo_peek, dict) and bool(_geo_peek)
                            and all(isinstance(v, dict) and "fullBBox" in v for v in _geo_peek.values()),
                            f"--geometry 应是 {{位号: {{fullBBox, ...}}}}（symbol_geometry.py 的输出）：{ns.geometry}")
    if _struct_ok and ns.attr_offsets:
        for _aop in ns.attr_offsets:
            _ao_peek = json.loads(Path(_aop).read_text(encoding="utf-8"))
            _ao_peek = _ao_peek.get("items", _ao_peek) if isinstance(_ao_peek, dict) else _ao_peek
            _struct_ok &= _need(isinstance(_ao_peek, dict), f"--attr-offsets 应是 {{位号: 偏移}} 或 {{items: {{...}}}}：{_aop}")
            if not _struct_ok:
                break
    if not _struct_ok:
        return 2

    geo = json.loads(Path(ns.geometry).read_text(encoding="utf-8"))
    # --placement-meta 可给多份（按页拆分后的清单：P1 + P2）。它提供的是每颗器件的【库元数据】
    # （libraryUuid / name / symbolUuid / lcsc），是全工程性质，与分页无关——2026-12-09 分页后单给 P1 清单
    # 会报「旧清单里没有这些器件」（48 颗矩阵件在 P2 清单里）。单文件行为不变（向后兼容 G3-12 旧命令）。
    # 同一位号出现在多份清单里且元数据不同 → 输入错误（rc 2），不静默取后者。
    _metas = []
    for _mp in ns.placement_meta:
        _m = json.loads(Path(_mp).read_text(encoding="utf-8"))
        _metas.append(_m["items"] if isinstance(_m, dict) else _m)
    meta_items = []
    _seen_src = {}
    for _lst in _metas:
        for _it in _lst:
            _d = _it["designator"]
            _prev = _seen_src.get(_d)
            if _prev is not None and _prev != _it:
                print(f"输入错误：--placement-meta 多份清单里 {_d} 的元数据不一致：{_prev} ≠ {_it}", file=sys.stderr)
                return 2
            if _prev is None:
                _seen_src[_d] = _it
                meta_items.append(_it)
    # 顶层 projectId / schematicName 取第一份【字典形态】的清单；多份且不一致时同样拒绝
    _tops = [_m for _m in (json.loads(Path(_mp).read_text(encoding="utf-8")) for _mp in ns.placement_meta) if isinstance(_m, dict)]
    for _k in ("projectId", "schematicName"):
        _vals = {_t[_k] for _t in _tops if _k in _t}
        if len(_vals) > 1:
            print(f"输入错误：--placement-meta 多份清单的顶层 {_k} 不一致：{sorted(_vals)}", file=sys.stderr)
            return 2
    meta = _tops[0] if _tops else {}
    info = {it["designator"]: it for it in meta_items}

    plan = zone_plan()
    uniq = check_pages(plan)
    if uniq:
        print("分页自检：", uniq, file=sys.stderr); return 1
    pages = sorted({it["page"] for it in plan["items"]} | {z.get("page", "P1") for z in plan["zones"].values()})
    missing = [it["designator"] for it in plan["items"] if it["designator"] not in info]
    if missing:
        print("旧清单里没有这些器件：", missing, file=sys.stderr); return 1
    extra = [d for d in info if d not in {it["designator"] for it in plan["items"]}]
    if extra:
        print("分区方案漏了这些器件：", extra, file=sys.stderr); return 1

    pin_tops = {}
    if ns.comps:
        comps = _merge_by_designator(ns.comps, "comps")
        if comps is None:
            return 2
        # 只有【朝上】的引脚才在顶部拉引线+网标；朝下/朝左右的引脚不占顶部高度（它们占的是符号本体那一层）。
        # 2026-12-09：第一版对全部引脚取 max(y)+22，把左右出脚的二极管 D00–D23 误报成侵入标题带（假阳性 24 条）。
        n_top = 0
        for it in plan["items"]:
            c = comps.get(it["designator"])
            g = geo.get(it["designator"])
            if not (c and c.get("pins") and g): continue
            dy = it["y"] - c["y"]            # 布局若改了锚点，引脚坐标按平移跟随
            dx = it["x"] - c["x"]
            sides = {str(p.get("pinNumber")): p.get("side") for p in g.get("pins", [])}
            tops = [p["y"] + dy + LEAD + LABEL for p in c["pins"] if sides.get(str(p.get("pinNumber"))) == "top"]
            body_top = it["y"] + g["fullBBox"]["maxY"]
            pin_tops[it["designator"]] = max([body_top] + tops) - LEAD - LABEL   # check_overlap 里会再加回 LEAD+LABEL
            if tops: n_top += 1
        print(f"标题带按真实占位核：{len(pin_tops)} 颗（其中 {n_top} 颗有朝上引脚）")
    else:
        print("[warn] 未给 --comps，标题带按 fullBBox 顶估（不含引线/网标，偏乐观）", file=sys.stderr)
    # note 折行（按区块宽度）
    note_lines = {}
    for key, z in plan["zones"].items():
        avail = (z["bbox"][2] - z["bbox"][0]) - 5 - 4
        ls = wrap_note(z["note"], avail)
        over = [i for i, ln in enumerate(ls) if est_width(ln, NOTE_FS) > avail]
        if over:
            print(f"区块 {key} 的 note 第 {over} 行仍超宽（{round(est_width(ls[over[0]], NOTE_FS))} > {round(avail)}）：缩短文字或加宽区块", file=sys.stderr)
            return 1
        if est_width(z["title"], TITLE_FS) > avail:
            print(f"区块 {key} 的标题超宽（{round(est_width(z['title'], TITLE_FS))} > {round(avail)}）", file=sys.stderr); return 1
        note_lines[key] = len(ls)
    problems = list(check_overlap(plan["items"], geo, plan["zones"], pin_tops, note_lines))
    n_text_boxes = 0
    if ns.attr_offsets:
        attr_off = _merge_by_designator(ns.attr_offsets, "attr-offsets")
        if attr_off is None:
            return 2
        miss = [it["designator"] for it in plan["items"] if it["designator"] not in attr_off]
        if miss:
            print(f"文字锚点缺 {len(miss)} 颗：{miss[:8]}（attr_text_offsets 读回不全）", file=sys.stderr)
            return 2
        comps_all = comps if ns.comps else None
        labels_by_ref = None
        if comps_all and ns.netlist:
            nl = json.loads(Path(ns.netlist).read_text(encoding="utf-8"))
            # 第 44 个缺陷：必须按页跑 build，跨页引线不得当同页比对（详见 build_labels_by_page）。
            labels_by_ref, wprob = build_labels_by_page(plan["items"], comps_all, geo, nl["nets"])
            if wprob:
                print(f"wire_sch.build 自检 {len(wprob)} 个问题（先修布线）：{wprob[:3]}", file=sys.stderr)
                return 1
        th = check_text_overlaps(plan["items"], geo, comps_all, attr_off, labels_by_ref)
        for a, at, b, bt in th:
            problems.append(f"文字重叠：{a}「{at}」 与 {b}「{bt}」（纵向堆叠的无源件间距需 ≥ 36，或拉开 x）")
        scope = "位号/值/网标" if labels_by_ref is not None else "位号/值"
        print(f"文字框检查（{scope}）：{len(th)} 处重叠")
    else:
        print("[warn] 未给 --attr-offsets，未检查文字框重叠（12-09：间距 20 叠字 7 处而旧断言全绿）", file=sys.stderr)
    if problems:
        print(f"分区检查发现 {len(problems)} 个问题：", file=sys.stderr)
        for p in problems: print("  -", p, file=sys.stderr)
        return 1
    print(f"分区检查通过：{len(plan['items'])} 颗，{len(plan['zones'])} 个区块，无重叠、无越界；图页 {pages}")

    items = []
    for it in plan["items"]:
        m = info[it["designator"]]
        row = {"libraryUuid": m["libraryUuid"], "name": m.get("name") or m.get("deviceName"),
               "symbolUuid": m["symbolUuid"], "x": it["x"], "y": it["y"],
               "designator": it["designator"], "zone": it["zone"], "page": it["page"]}
        if m.get("lcsc"):
            row["lcsc"] = m["lcsc"]          # 透传：check_placement_names 靠它把 name 钉到库事实
        items.append(row)
    # name 核对（2026-12-09 事故：name 写成型号名 → U2 放成被否决的 C2891839、Q1→C700953、C6→C2980800、R7→C38522）。
    # 没有 --lib-devices 时无法核对——打印警告，不静默。
    if ns.lib_devices:
        from check_placement_names import check as _chk, lib_name_map as _lmap
        lib = json.loads(Path(ns.lib_devices).read_text(encoding="utf-8"))
        lm, lerrs = _lmap(lib)
        if lerrs:
            print("库名单有歧义：", json.dumps(lerrs, ensure_ascii=False)[:300], file=sys.stderr); return 2
        des_lcsc = {it["designator"]: it.get("lcsc") for it in items if it.get("lcsc")}
        dev = {x["ref"]: x["lcsc"] for x in json.loads(Path(ns.allow_deviation).read_text(encoding="utf-8"))} if ns.allow_deviation else {}
        rep = _chk(items, lm, des_lcsc, dev)
        for mm in rep["mismatches"]:
            print(f"  ✗ {mm['ref']:<5} 清单 name={mm['placement_name']!r} 库 Device 名={mm['lib_name']!r}", file=sys.stderr)
        n_unknown = len(rep["no_lcsc"])
        if rep["mismatches"]:
            print("放置清单 name 与库不符，拒绝产出。先修 --placement-meta 里的 name（必须逐字等于库 Device 名）", file=sys.stderr); return 1
        print(f"器件名核对：{rep['checked']} 颗与库 Device 名一致" + (f"（{n_unknown} 颗无 lcsc 未核：{rep['no_lcsc'][:6]}）" if n_unknown else ""))
    else:
        print("[warn] 未给 --lib-devices，放置清单 name 未与库核对（12-09 事故：型号名 ≠ 库 Device 名）", file=sys.stderr)
    # 区块边框矩形：bbox 外扩 5（仍在 5 栅格上），用边框+底色把功能区分开。
    # 必须在写盘之前算好——曾经放在 write_text 之后，导致输出文件里没有 rect 字段（KeyError）。
    for key, z in plan["zones"].items():
        x1, y1, x2, y2 = z["bbox"]
        z["rect"] = {"x": x1 - 5, "y": y1 - 5, "width": (x2 - x1) + 10, "height": (y2 - y1) + 10}
    def page_doc(pg):
        """某一页的放置清单：顶层 pageName = 该页；items/zones 只含本页的。"""
        doc = {k: meta[k] for k in ("projectId", "schematicName") if k in meta}
        doc["pageName"] = pg
        doc["_note"] = "zone_layout.py 生成：按功能分区，坐标已过包围盒断言；按页拆分（2026-12-09 矩阵单独一页）"
        doc["items"] = [it for it in items if it["page"] == pg]
        doc["zones"] = {k: z for k, z in plan["zones"].items() if z.get("page", "P1") == pg}
        return doc
    if len(pages) > 1 and not ns.pages_out_dir:
        print(f"[warn] 计划含 {len(pages)} 页但未给 --pages-out-dir：只写了 P1，其余页 {pages[1:]} 未落盘", file=sys.stderr)
    Path(ns.out).write_text(json.dumps(page_doc(pages[0]), ensure_ascii=False, indent=1), encoding="utf-8")

    if ns.titles_out:
        # 标题位置规则（边框 = bbox 外扩 5）：
        #  统一放边框【内侧顶部】：标题 y2-10、说明 y2-22（y2 是 bbox 上边沿，边框线在 y2+5）。
        #  为什么不放外侧上方：区块是上下两行排的，上一行区块的底边框就在下一行 bbox 上方 10–20 处，
        #  标题放外侧会压到上一个区块的边框线（第一版 ⑥ 的标题压在 ④ 的底边上、⑤ 压在 ③ 的底边上）。
        #  为什么不是 y2-2：字高 11（左下对齐，向上伸 11），y2-2 时顶部到 y2+9，会越过边框线 y2+5 被虚线切过。
        #  器件顶必须 ≤ y2-20：标题占 y2-17 … y2+5 这一条。zone_plan 里最顶的器件 J1 顶 780 < 780 ✓。
        #  文字左下角对齐（alignMode 3），坐标即文字左下角。
        titles = build_titles(plan["zones"], pages[0])
        Path(ns.titles_out).write_text(json.dumps(titles, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"区块标题 {len(titles)} 条 → {ns.titles_out}")
    if ns.pages_out_dir:
        # 按页各写一份。文件名由页名派生；页名只允许 [A-Za-z0-9_-]（防路径注入），否则拒写。
        d = Path(ns.pages_out_dir)
        for pg in pages:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", pg):
                print(f"页名 {pg!r} 含非法字符，拒绝拼文件名", file=sys.stderr); return 2
        d.mkdir(parents=True, exist_ok=True)
        for pg in pages:
            (d / f"放置清单_{pg}.json").write_text(json.dumps(page_doc(pg), ensure_ascii=False, indent=1), encoding="utf-8")
            tl = build_titles(plan["zones"], pg)
            (d / f"区块标题_{pg}.json").write_text(json.dumps(tl, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"[{pg}] 放置清单 {len(page_doc(pg)['items'])} 颗 / 区块 {len(page_doc(pg)['zones'])} 个 / 标题 {len(tl)} 条 → {d}")
    print(f"放置清单 → {ns.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
