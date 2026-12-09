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
TITLE_BAND = 26             # 每个区块顶部留给标题+说明的高度（器件 fullBBox 顶不得进入）。实测 fontSize 11 的中文字形向上伸约 16，不是 11


def zone_plan() -> dict:
    """区块定义与器件归属。坐标为区块左上角（Y 向上，因此 top 是区块最大 y）。"""
    items = []

    def put(d, x, y, zone):
        items.append({"designator": d, "x": x, "y": y, "zone": zone})

    # ① USB-C 接口（左上）。J1 符号高 130（引脚间距 10 × 16 脚）。y=705：顶 770，给标题带（26）让位；底 640 贴区块下沿
    put("J1", 90, 705, "usb")
    put("R5", 190, 765, "usb"); put("R6", 190, 745, "usb")      # CC1/CC2 下拉
    put("R2", 190, 710, "usb"); put("R3", 190, 690, "usb")      # D+/D- 串阻

    # ② 电源（右上）
    put("U2", 560, 730, "power")                                 # LDO AMS1117-3.3（ECR-003 换料；符号 70×40，1/2/3 脚在左、4=TAB 在右）
    put("C1", 470, 700, "power"); put("C2", 470, 680, "power")  # VBUS 去耦 / 3V3 去耦
    put("C6", 470, 660, "power")                                 # VBUS 10µF：AMS1117 输入电容（拓锋手册 p1 / AMS 原厂 p5；用户 2026-12-09 批准）
    put("C3", 650, 700, "power"); put("C5", 650, 680, "power")  # LDO 输出 / 3V3 储能
    put("R1", 700, 660, "power"); put("C4", 700, 640, "power")  # ESP32 EN 上拉 / EN RC（属主控，不是 LDO 的 EN）

    # ③ 主控（左中）。U1 符号高 275、宽 170
    put("U1", 220, 440, "mcu")
    # ECR-003 §1.7：BOOT(IO0)/RESET(EN) 测试焊盘，系统库 Test-Point（φ0.5 单圆盘）。引脚在放置点、本体向右上
    put("TP1", 70, 330, "mcu"); put("TP2", 110, 330, "mcu")

    # ④ 背光恒流（右中）
    # ECR-003：U3 换 BCR401UW6-7，符号变竖长（x −24.5..30.5，y −30.5..40；VS 顶、REXT 右、GND/OUT 底）
    put("U3", 600, 490, "backlight")
    put("R4", 700, 520, "backlight")
    put("Q1", 600, 420, "backlight")                             # AO3400A：D 顶、G 左、S 底；漏极接 U3 的 GND 脚（低边开关）
    put("R7", 700, 420, "backlight")                             # Q1 栅极 10kΩ 下拉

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

    # bbox 上边沿 y2 要给标题带留 26：器件 fullBBox 顶 ≤ y2-26（check_overlap 断言 TITLE_BAND）。
    # 下边沿 y1 = 最低器件底 − 5 左右；区块之间至少留 10 给两条边框（各外扩 5）。
    zones = {
        # 串阻：标题必须写「板上将装」的值，不能提前写 ECR 目标值。现状板上 R2/R3 = 10kΩ（C17414，12-07 读回），
        # 计划 1kΩ，ECR-001 v1.1 拟改 22Ω（乐鑫 ESP32-S3 硬件设计指南 §1.3.13）但待批准。
        # 曾在 6cbb599 把这里提前写成 22Ω —— 图上标 22Ω 而板上是 10kΩ，比标 1kΩ 更误导。ECR-001 批准实施后再改这里。
        "usb":        {"title": "① USB-C 接口（16P 卧贴）", "note": "CC1/CC2 各 5.1kΩ 下拉（受电必需）；D+/D− 串阻 R2/R3 现装 10kΩ，目标 22Ω 待 ECR-001（乐鑫指南 §1.3.13）", "bbox": [40, 640, 420, 800]},
        "power":      {"title": "② 电源：AMS1117-3.3 LDO（1A，SOT-223）", "note": "VBUS 5V → 3V3；输入/输出各 10µF（手册 p1）；EN 上拉 10kΩ + 10µF 延时属主控", "bbox": [440, 625, 820, 800]},
        "mcu":        {"title": "③ 主控 ESP32-S3-WROOM-1 N16R8", "note": "USB：IO19/IO20；行 IO1/2/41/42；列 IO4/5/6/7/15/17；屏 SPI IO39/40/48/47/45；背光使能 IO16", "bbox": [40, 280, 420, 598]},
        "backlight":  {"title": "④ 屏幕背光恒流 BCR401U（60mA）+ IO16 使能开关", "note": "VBUS → LEDA，LEDK → OUT；REXT 18Ω 设定 60mA（现装 180Ω，本 ECR 换 C17507）；U3 的 GND 脚经 Q1(AO3400A) 接地，栅极 IO16 + 10kΩ 下拉", "bbox": [540, 379, 820, 560]},
        "lcd":        {"title": "⑤ 屏幕 ZJY169T-IG01 1.69\" IPS 240×280 ST7789V2", "note": "SPI 四线 + RESET；FPC 12 针 0.7mm 直焊 PCB", "bbox": [40, 40, 420, 262]},
        "matrix":     {"title": "⑥ 按键矩阵 4 行 × 6 列（24 键，每键串二极管防鬼键）", "note": "二极管导通方向 COL→ROW（D pin1=K 接 ROW、pin2=A 接 K 网），固件约定 COL0–5 逐列拉低扫描、ROW0–3 上拉回读（ECR-002 方向 a，用户 2026-12-08 定）；D00 = K00 的二极管，阳极接按键、阴极接行线", "bbox": [590, 100, 1030, 364]},
    }
    return {"items": items, "zones": zones}


def check_overlap(items, geometry, zones) -> list[str]:
    """器件 fullBBox 彼此不重叠；落在所属区块 bbox 内；不侵入标题带；区块边框互不相交。"""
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
        # 标题带：区块顶部 y2-20 … y2 留给标题/说明（标题 y2-6 向上伸 11、说明 y2-17 向上伸 9）
        if it["zone"] in zones and a[3] > zones[it["zone"]]["bbox"][3] - TITLE_BAND:
            yield (f"{it['designator']} 侵入区块 {it['zone']} 的标题带：器件顶 {round(a[3])} > "
                   f"{zones[it['zone']]['bbox'][3] - TITLE_BAND}（标题占顶部 {TITLE_BAND}，请下移器件或上抬 bbox）")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--geometry", required=True, help="symbol_geometry.py 的输出（复用 fullBBox 与器件元数据）")
    ap.add_argument("--placement-meta", required=True, help="旧放置清单（提供 libraryUuid/deviceName/symbolUuid）")
    ap.add_argument("--out", required=True)
    ap.add_argument("--titles-out", default=None, help="区块标题文字清单")
    ns = ap.parse_args(argv)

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

    problems = list(check_overlap(plan["items"], geo, plan["zones"]))
    if problems:
        print(f"分区检查发现 {len(problems)} 个问题：", file=sys.stderr)
        for p in problems: print("  -", p, file=sys.stderr)
        return 1
    print(f"分区检查通过：{len(plan['items'])} 颗，{len(plan['zones'])} 个区块，无重叠、无越界")

    items = []
    for it in plan["items"]:
        m = info[it["designator"]]
        items.append({"libraryUuid": m["libraryUuid"], "name": m.get("name") or m.get("deviceName"),
                      "symbolUuid": m["symbolUuid"], "x": it["x"], "y": it["y"],
                      "designator": it["designator"], "zone": it["zone"]})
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
            titles.append({"kind": "note", "text": z["note"], "x": x1 + 5, "y": y2 - 22})
        Path(ns.titles_out).write_text(json.dumps(titles, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"区块标题 {len(titles)} 条 → {ns.titles_out}")
    print(f"放置清单 → {ns.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
