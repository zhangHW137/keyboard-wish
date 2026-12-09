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

    def put(d, x, y, zone):
        items.append({"designator": d, "x": x, "y": y, "zone": zone})

    # ① USB-C 接口（左上）。J1 符号高 130（引脚间距 10 × 16 脚）。y=705：顶 770，给标题带（26）让位；底 640 贴区块下沿
    put("J1", 90, 705, "usb")
    put("R5", 230, 770, "usb"); put("R6", 230, 734, "usb")      # CC1/CC2 下拉
    put("R2", 230, 698, "usb"); put("R3", 230, 662, "usb")      # D+/D- 串阻

    # ② 电源（右上）
    put("U2", 560, 730, "power")                                 # LDO AMS1117-3.3（ECR-003 换料；符号 70×40，1/2/3 脚在左、4=TAB 在右）
    put("C1", 470, 712, "power"); put("C2", 470, 676, "power")  # VBUS 去耦 / 3V3 去耦
    put("C6", 470, 640, "power")                                 # VBUS 10µF：AMS1117 输入电容（拓锋手册 p1 / AMS 原厂 p5；用户 2026-12-09 批准）
    put("C3", 650, 706, "power"); put("C5", 650, 670, "power")  # LDO 输出 / 3V3 储能
    put("R1", 770, 666, "power"); put("C4", 770, 630, "power")  # ESP32 EN 上拉 / EN RC（属主控，不是 LDO 的 EN）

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

    # ⑥ 按键矩阵（右下，6 列 × 4 行）。所有锚点与引脚落在 10 栅格上（DRC 规则 NETOBJECTONGRID）：
    #    列距 70、行高 60、二极管偏移 30（D 引脚 ±20、SW 引脚 ±10/−20，均为 10 的倍数）。
    #    列距 70 的下限由布线决定：相邻二极管引脚相距 列距−40，两侧各拉 10 引线须不相接 → 列距 ≥ 60+；
    #    实测列距 60 时 D00.2 与 D01.1 引线端点相接，wire_sch.py 自检拦截。
    for r in range(4):
        for c in range(6):
            x, y = 620 + c * 70, 330 - r * 60
            put(f"SW{r}{c}", x, y, "matrix")
            put(f"D{r}{c}", x, y - 30, "matrix")

    # bbox 上边沿 y2 要给标题带留够：note 底 = y2-10-12×行数，器件真实占位顶（引脚顶+引线10+网标12）≤ note 底（check_overlap 断言）。
    # 下边沿 y1 = 最低器件底 − 5 左右；区块之间至少留 10 给两条边框（各外扩 5）。
    zones = {
        # 串阻：标题必须写「板上将装」的值，不能提前写 ECR 目标值。现状板上 R2/R3 = 10kΩ（C17414，12-07 读回），
        # 计划 1kΩ，ECR-001 v1.1 拟改 22Ω（乐鑫 ESP32-S3 硬件设计指南 §1.3.13）但待批准。
        # 曾在 6cbb599 把这里提前写成 22Ω —— 图上标 22Ω 而板上是 10kΩ，比标 1kΩ 更误导。ECR-001 批准实施后再改这里。
        "usb":        {"title": "① USB-C 接口（16P 卧贴）", "note": "CC1/CC2 各 5.1kΩ 下拉；D+/D− 串阻 R2/R3：现装 10kΩ，目标 22Ω", "bbox": [40, 640, 420, 800]},
        "power":      {"title": "② 电源：AMS1117-3.3 LDO（1A，SOT-223）", "note": "VBUS 5V → 3V3；输入/输出各 10µF；EN 上拉 10kΩ + 10µF 延时", "bbox": [440, 610, 820, 800]},
        "mcu":        {"title": "③ 主控 ESP32-S3-WROOM-1 N16R8", "note": "USB IO19/20；行 IO1/2/41/42；列 IO4–7/15/17；屏 SPI 4 线 IO39–48；背光 IO16", "bbox": [40, 280, 420, 598]},
        "backlight":  {"title": "④ 屏幕背光恒流 BCR401U（60mA）+ IO16 使能开关", "note": "LEDA←VBUS、LEDK→OUT；REXT 18Ω 定 60mA；Q1 栅极 IO16 + 10kΩ 下拉", "bbox": [540, 379, 820, 590]},
        "lcd":        {"title": "⑤ 屏幕 ZJY169T-IG01 1.69\" IPS 240×280 ST7789V2", "note": "SPI 四线 + RESET；FPC 12 针 0.7mm 直焊 PCB", "bbox": [40, 40, 420, 262]},
        "matrix":     {"title": "⑥ 按键矩阵 4 行 × 6 列（24 键，每键串二极管防鬼键）", "note": "二极管 COL→ROW（pin1=K 接 ROW）；COL0–5 逐列拉低扫描、ROW0–3 上拉回读；Dxy=Kxy 的二极管", "bbox": [590, 100, 1030, 364]},
    }
    return {"items": items, "zones": zones}


# 文字框模型（图纸单位）。锚点=【EDA 读回的真实位置】，不是经验框：
#   位号/值：Attribute 图元（align 3 = 左下角），偏移是每种符号的常量，由 attr_text_offsets.py 读回；
#   网标：wire 端点 NET 属性（LEFT_BOTTOM），锚点 = 引线端点，rotation 决定朝向；
#   字号：不用经验值。首版「字高 9 / ASCII 0.55」虚胖约 1.5 倍，把 6 条好布局误报成叠字；标定值见 TXT_H / GLYPH_W。
#   2026-12-09 事故：R2/R3 纵向间距 20 → R2 值底 y=695 与 R3 位号底 y=695 同高，叠成一团，而旧断言全绿。
# 矩阵区（SW + 下方 30 处的 D）的第一硬约束是【SW–D 纵向偏移】，不是行高/列距（2026-12-09 可行性探针，Temp 留档）：
#   偏移 30–45 时 SW 朝下引脚的 K 竖标必撞 D 位号（每键 1 处，行高列距拉到多大都在）；50–55 为 0 叠字；
#   ≥ 60 则 D 值反撞上一行 SW 位号。可行窗口是区间，行高须与偏移联动（off 50 → 行高 ≥ 75）。
#   单页 A4 右列（power 190 + backlight 211 + matrix 264 + 间隙 35 = 700，可用 825）已排满，矩阵 0 叠字最小占位 455×296 放不进 440×264。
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
        allb += text_boxes(it, off, lead)
    hits = []
    for i in range(len(allb)):
        for j in range(i + 1, len(allb)):
            a, b = allb[i], allb[j]
            if boxes_overlap(a, b):
                hits.append((a[4], a[5], b[4], b[5]))
    return hits

# ---- BEGIN matrix_feasibility ----
def matrix_feasibility(col_pitch, row_pitch, sw_d_off, sw_value_shown=True, rows=4, cols=6):
    """矩阵区（rows×cols 键，每键 SW + 正下方 sw_d_off 处的 D）在文字框模型下的叠字数与占位。

    可行性探针：回答「这组 (列距, 行高, SW–D 偏移) 放下去叠不叠字、占多大」，用于方案提出前先算可行解个数
    （0 解的方案不标推荐）。网标端点按 wire_sch 的画法重建（引线 10、竖排向上、贴引线左侧），
    位号/值偏移用真实常量。只算矩阵区自身，不含区块标题/边框。

    返回 (n_overlaps, kinds, (w, h))。kinds = {"种类": 条数}，种类把行列号归一成 #（如 "位号:D#|网标:K#"）。
    已知边界（2026-12-09 标定）：sw_d_off 30–45 → 每键 1 处「D 位号 × K 竖标」；50–55 → 0；≥ 60 → 「上一行 SW 位号 × D 值」。
    行高须与偏移联动（off 50 → 行高 ≥ 75，off 60 → ≥ 85）。"""
    import re
    off_sw = {"Designator": [15, -5], "Name": [15, -15, "MX1A-11NW"]}
    off_d = {"Designator": [-10, 10], "Name": [-10, -20, "1N4148W"]}
    boxes, xs, ys = [], [], []
    for r in range(rows):
        for c in range(cols):
            x, y = c * col_pitch, -r * row_pitch
            if sw_value_shown:
                sw_off = off_sw
            else:
                sw_off = {"Designator": off_sw["Designator"]}
            # SW 两引脚 (x±10, y−20) 朝下 → 引线 10 → 竖标 270；网名 COL<c> / K<r><c>
            sw_lead = [(f"COL{c}", x - 10, y - 30, 270), (f"K{r}{c}", x + 10, y - 30, 270)]
            n0 = len(boxes)
            boxes += text_boxes({"designator": f"SW{r}{c}", "x": x, "y": y}, sw_off, sw_lead)
            # D 在 (x, y−off)，两引脚 (x±20) 水平 → 引线向外 10 → 竖标 90；K 在左、ROW 在右
            dy = y - sw_d_off
            d_lead = [(f"K{r}{c}", x - 30, dy, 90), (f"ROW{r}", x + 30, dy, 90)]
            boxes += text_boxes({"designator": f"D{r}{c}", "x": x, "y": dy}, off_d, d_lead)
            for b in boxes[n0:]:   # 只取本键新增的框（SW 2–3 个 + D 4 个）
                xs += [b[0], b[2]]
                ys += [b[1], b[3]]
    norm = lambda s: re.sub(r"\d+", "#", s)
    hits, kinds = 0, {}
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            if boxes_overlap(boxes[i], boxes[j]):
                hits += 1
                k = "|".join(sorted((f"{boxes[i][4]}:{norm(boxes[i][5])}", f"{boxes[j][4]}:{norm(boxes[j][5])}")))
                kinds[k] = kinds.get(k, 0) + 1
    return hits, kinds, (max(xs) - min(xs), max(ys) - min(ys))
# ---- END matrix_feasibility ----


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
    ds = list(boxes)
    for i in range(len(ds)):
        for j in range(i + 1, len(ds)):
            a, b = boxes[ds[i]], boxes[ds[j]]
            if a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]:
                yield f"器件重叠 {ds[i]} 与 {ds[j]}"
    # 区块边框（bbox 外扩 5）彼此至少留 5 间隙，否则两条虚线贴在一起分不清
    zk = list(zones)
    for i in range(len(zk)):
        for j in range(i + 1, len(zk)):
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
    """文字框断言的变异测试。夹具合成（与真实文件无关，Temp 清掉也能跑）。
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
    def lead_right(x, y, net):   return (net, x + 30, y, 0)          # 右引脚端点 +10，网标向右伸
    def lead_left(x, y, net):    return (net, x - 30, y, 180)        # 左引脚端点 −10，网标向左伸
    def lead_down(x, y, net):    return (net, x, y - 10, 270)        # 朝下引脚端点 −10，竖字从端点向上伸、贴引线左侧
    fails = []
    def expect(cond, msg):
        (print("  ✓", msg) if cond else (fails.append(msg), print("  ✗", msg)))
    # T1 两颗电阻纵排：间距 20 → 上面的值 (y−15…−9) 与下面的位号 (y−20+5…+11) 同带 → 必报；间距 36 → 不报
    r_top = {"designator": "R", "x": 100, "y": 120}; r_bot = {"designator": "R", "x": 100, "y": 100}
    h20 = check_text_overlaps([r_top, r_bot], geo, {"R": comps(100, 120)}, off, {})
    expect(len(h20) == 1 and h20[0][0] == "值" and h20[0][2] == "位号", "T1 电阻间距 20：值 × 下一位号 被报")
    r36 = {"designator": "R", "x": 100, "y": 84}
    h36 = check_text_overlaps([r_top, r36], geo, {"R": comps(100, 120)}, off, {})
    expect(h36 == [], "T1 电阻间距 36：安静")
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
    expect(any({a[1], a[3]} == {"K00", "D00"} and "网标" in (a[0], a[2]) for a in hm), "T2 竖网标 K00 × 下方 D00 位号 被报（矩阵区根因）")
    # T3 两条不同网络的竖网标在同一根竖线上（LEDK/BL_SW 共线事故）：必须报。两条竖字同 x=100，
    #    LEDK 从 130 向上 130…154、BL_SW 从 120 向上 120…155 → 相交
    b3 = text_boxes({"designator": "X", "x": 0, "y": 0}, None, [("LEDK", 100, 130, 270), ("BL_SW", 100, 120, 90)])
    expect(len(b3) == 2 and boxes_overlap(b3[0], b3[1]), "T3 同竖线两条异网竖标：判重叠")
    # T4 竖排 270 的字【向上】伸（渲染核定）：端点 (100,120) 的 K00 框应是 y 120…138，而不是 102…120
    b4 = text_boxes({"designator": "X", "x": 0, "y": 0}, None, [("K00", 100, 120, 270)])[0]
    expect(b4[1] == 120 and b4[3] == 120 + glyph_width("K00"), "T4 rot270 竖标从端点向上伸（方向模型）")
    # T5 相贴不算重叠、相交算
    expect(not boxes_overlap((0, 0, 10, 10), (10, 0, 20, 10)) and not boxes_overlap((0, 0, 10, 10), (0, 10, 10, 20)) and boxes_overlap((0, 0, 10, 10), (9, 9, 20, 20)), "T5 boxes_overlap 边界")
    # T6 字宽标定：ASCII 6/字符（渲染量得 4–6.5），全角 12
    expect(glyph_width("COL0") == 24 and glyph_width("3V3") == 18 and glyph_width("中") == 12, "T6 glyph_width 标定值")
    # T7 无偏移数据的器件被跳过而不是崩
    expect(check_text_overlaps([{"designator": "ZZ", "x": 1, "y": 1}], geo, None, off, None) == [], "T7 缺偏移的器件跳过")
    # ---- BEGIN matrix selftest ----
    # T8–T10 矩阵可行性探针的可行【窗口】（2026-12-09 标定：SW–D 偏移是第一硬约束，窗口是区间不是越大越好）
    n30, k30, _ = matrix_feasibility(90, 80, 30)
    # off 30 的三类撞字都要在场：D 位号 × (SW 的) K 竖标 / SW 值 × D 的 ROW 竖标 / SW 值 × K 竖标。
    # 只钉第一类会让「把 D 网标清空」这个变异漏网（2026-12-09 反向变异 M-E' 实测）。
    expect(n30 > 0 and all(any(a in k and b in k for k in k30) for a, b in (("位号:D#", "网标:K#"), ("值:SW#", "网标:ROW#"), ("值:SW#", "网标:K#"))),
           "T8 SW–D 偏移 30：三类撞字都在场（D 位号×K 竖标 / SW 值×ROW 竖标 / SW 值×K 竖标）")
    n50, k50, wh50 = matrix_feasibility(90, 75, 50)
    expect(n50 == 0 and wh50[0] > 0 and wh50[1] > 0, "T9 SW–D 偏移 50 + 行高 75：0 叠字（可行窗口内）")
    n60, k60, _ = matrix_feasibility(90, 80, 60)
    expect(n60 > 0 and any("位号:SW#" in k and "值:D#" in k for k in k60), "T10 SW–D 偏移 60 + 行高 80：D 值反撞上一行 SW 位号（窗口有上界）")
    n60b, _, _ = matrix_feasibility(90, 85, 60)
    expect(n60b == 0, "T10b 偏移 60 配行高 85：0 叠字（行高与偏移联动）")
    # T11/T12 输入错误退出码 2 ≠ 设计不通过 1（2026-12-09：G3-12 缺 位号锚点 文件被门禁记成「设计失败」）
    import tempfile, os
    with tempfile.TemporaryDirectory() as td:
        bad = os.path.join(td, "bad.json"); open(bad, "w", encoding="utf-8").write("{not json")
        expect(main(["--geometry", os.path.join(td, "nope.json"), "--placement-meta", bad, "--out", os.path.join(td, "o.json")]) == 2,
               "T11 输入文件不存在 → 退出码 2（不是 1）")
        try:   # 预检失效时会抛 JSONDecodeError；包一层让它体现为 ✗ 而不是整个 selftest 崩溃
            rc12 = main(["--geometry", bad, "--placement-meta", bad, "--out", os.path.join(td, "o.json")])
        except Exception as e:   # noqa: BLE001
            rc12 = "EXC:" + type(e).__name__
        expect(rc12 == 2, "T12 输入不是合法 JSON → 退出码 2（不是异常/1）")
    # ---- END matrix selftest ----
    print(f"zone_layout selftest: {14 - len(fails)}/14" + (f"，失败：{fails}" if fails else ""))
    return 1 if fails else 0

def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    if argv is None:
        argv = sys.argv[1:]
    if "--selftest" in argv:
        return _selftest()
    if argv is None:
        argv = sys.argv[1:]
    if "--selftest" in argv:
        return _selftest()
    if argv is None:
        argv = sys.argv[1:]
    if "--selftest" in argv:
        return _selftest()
    ap.add_argument("--geometry", required=True, help="symbol_geometry.py 的输出（复用 fullBBox 与器件元数据）")
    ap.add_argument("--placement-meta", required=True, help="旧放置清单（提供 libraryUuid/deviceName/symbolUuid）")
    ap.add_argument("--out", required=True)
    ap.add_argument("--titles-out", default=None, help="区块标题文字清单")
    ap.add_argument("--lib-devices", default=None,
                    help="lookup_devices.py 的输出（料号→库 Device 名）。给出则在产出前核对每个 name，不过不落盘")
    ap.add_argument("--allow-deviation", default=None, help="已登记放置偏差 JSON（如 R2/R3 待 ECR-001）")
    ap.add_argument("--comps", default=None, help="read_sch.py 的输出（引脚绝对坐标）。给出则标题带按真实引脚顶算；不给退回 fullBBox 并打 warn")
    ap.add_argument("--attr-offsets", default=None, help="attr_text_offsets.py 的输出（位号/值真实锚点偏移）。给出则检查文字框不重叠")
    ap.add_argument("--netlist", default=None, help="网表（网名）。与 --comps/--attr-offsets 一起给出时网标也纳入文字框检查")
    ns = ap.parse_args(argv)

    # 输入文件预检：缺文件 / 坏 JSON 是「输入错误」退出码 2，不是「设计不通过」1（library-rules §18）。
    # 2026-12-09 事故：G3-12 引用的 位号锚点_P1.json 尚未生成，FileNotFoundError → 退出码 1，
    # 门禁把它记成「设计失败」，与真的叠字混在一起。
    _inputs = [("geometry", ns.geometry), ("placement-meta", ns.placement_meta)]
    _inputs += [(k, getattr(ns, k)) for k in ("lib_devices", "allow_deviation", "comps", "attr_offsets", "netlist") if getattr(ns, k)]
    for _name, _p in _inputs:
        if not Path(_p).is_file():
            print(f"输入错误：--{_name.replace('_', '-')} 指向的文件不存在：{_p}", file=sys.stderr)
            return 2
        try:
            json.loads(Path(_p).read_text(encoding="utf-8"))
        except (ValueError, OSError) as e:
            print(f"输入错误：--{_name.replace('_', '-')} 不是合法 JSON（{type(e).__name__}）：{_p}", file=sys.stderr)
            return 2

    geo = json.loads(Path(ns.geometry).read_text(encoding="utf-8"))
    meta = json.loads(Path(ns.placement_meta).read_text(encoding="utf-8"))
    meta_items = meta["items"] if isinstance(meta, dict) else meta
    info = {it["designator"]: it for it in meta_items}

    plan = zone_plan()
    missing = [it["designator"] for it in plan["items"] if it["designator"] not in info]
    if missing:
        print("旧清单里没有这些器件：", missing, file=sys.stderr); return 1
    extra = [d for d in info if d not in {it["designator"] for it in plan["items"]}]
    if extra:
        print("分区方案漏了这些器件：", extra, file=sys.stderr); return 1

    pin_tops = {}
    if ns.comps:
        comps = json.loads(Path(ns.comps).read_text(encoding="utf-8"))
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
        attr_off = json.loads(Path(ns.attr_offsets).read_text(encoding="utf-8"))
        attr_off = attr_off.get("items", attr_off)
        miss = [it["designator"] for it in plan["items"] if it["designator"] not in attr_off]
        if miss:
            print(f"文字锚点缺 {len(miss)} 颗：{miss[:8]}（attr_text_offsets 读回不全）", file=sys.stderr)
            return 2
        comps_all = json.loads(Path(ns.comps).read_text(encoding="utf-8")) if ns.comps else None
        labels_by_ref = None
        if comps_all and ns.netlist:
            from wire_sch import build as _build_wires
            nl = json.loads(Path(ns.netlist).read_text(encoding="utf-8"))
            _, labels, wprob = _build_wires(comps_all, geo, nl["nets"])
            if wprob:
                print(f"wire_sch.build 自检 {len(wprob)} 个问题（先修布线）：{wprob[:3]}", file=sys.stderr)
                return 1
            # 引线长度由 build() 决定；wires[i] 与 labels[i] 同一循环产出、一一对应，用 wires[i].ref 关联到引脚
            wires, labels, _ = _build_wires(comps_all, geo, nl["nets"])
            labels_by_ref = {}
            for w_, l_ in zip(wires, labels):
                labels_by_ref[w_["ref"]] = (l_["net"], l_["x"], l_["y"], l_["rotation"])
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
    print(f"分区检查通过：{len(plan['items'])} 颗，{len(plan['zones'])} 个区块，无重叠、无越界")

    items = []
    for it in plan["items"]:
        m = info[it["designator"]]
        row = {"libraryUuid": m["libraryUuid"], "name": m.get("name") or m.get("deviceName"),
               "symbolUuid": m["symbolUuid"], "x": it["x"], "y": it["y"],
               "designator": it["designator"], "zone": it["zone"]}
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
    out = {k: meta[k] for k in ("projectId", "schematicName", "pageName") if k in meta}
    out.update({"_note": "zone_layout.py 生成：按功能分区，坐标已过包围盒断言", "items": items, "zones": plan["zones"]})
    Path(ns.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")

    if ns.titles_out:
        # 标题位置规则（边框 = bbox 外扩 5）：
        #  统一放边框【内侧顶部】：标题 y2-10、说明 y2-22（y2 是 bbox 上边沿，边框线在 y2+5）。
        #  为什么不放外侧上方：区块是上下两行排的，上一行区块的底边框就在下一行 bbox 上方 10–20 处，
        #  标题放外侧会压到上一个区块的边框线（第一版 ⑥ 的标题压在 ④ 的底边上、⑤ 压在 ③ 的底边上）。
        #  为什么不是 y2-2：字高 11（左下对齐，向上伸 11），y2-2 时顶部到 y2+9，会越过边框线 y2+5 被虚线切过。
        #  器件顶必须 ≤ y2-20：标题占 y2-17 … y2+5 这一条。zone_plan 里最顶的器件 J1 顶 780 < 780 ✓。
        #  文字左下角对齐（alignMode 3），坐标即文字左下角。
        titles = []
        for key, z in plan["zones"].items():
            x1, y1, x2, y2 = z["bbox"]
            titles.append({"kind": "title", "text": z["title"], "x": x1 + 5, "y": y2 - 10})
            # note 折成多行：每行一个独立文字图元，逐行下移 NOTE_LINE。行数与 check_overlap 用的 note_lines 一致。
            avail = (x2 - x1) - 5 - 4
            for i, ln in enumerate(wrap_note(z["note"], avail)):
                titles.append({"kind": "note", "text": ln, "x": x1 + 5, "y": y2 - 22 - NOTE_LINE * i, "line": i})
        Path(ns.titles_out).write_text(json.dumps(titles, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"区块标题 {len(titles)} 条 → {ns.titles_out}")
    print(f"放置清单 → {ns.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
