#!/usr/bin/env python3
"""从 board.json 生成 main/board_pins.h。

引脚唯一来源是 ../board.json（已对 fab v5 网表核对 19/19）。
改板/重导交接包后重跑本脚本，不要手改生成的头文件。

用法（在 firmware/ 目录下）:
    python scripts/gen_board_header.py
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BOARD_JSON = HERE.parent / "board.json"
OUT_H = HERE.parent / "main" / "board_pins.h"

#FN 层建议值仅注释展示，不生成宏，避免被误当需求。
def main() -> int:
    if not BOARD_JSON.exists():
        print(f"缺少 {BOARD_JSON}", file=sys.stderr)
        return 2
    b = json.loads(BOARD_JSON.read_text(encoding="utf-8"))

    gpio = b["gpio_by_net"]
    net2gpio = {net: v["gpio"] for net, v in gpio.items()}
    for net in ("ROW0", "ROW1", "ROW2", "ROW3",
                "COL0", "COL1", "COL2", "COL3", "COL4", "COL5",
                "LCD_SCL", "LCD_SDA", "LCD_CS", "LCD_DC", "LCD_RST",
                "BL_EN", "BOOT", "USB_DN_MCU", "USB_DP_MCU"):
        if net not in net2gpio:
            print(f"board.json 缺网络 {net}", file=sys.stderr)
            return 2

    m = b["matrix"]
    d = b["display"]
    u = b["usb"]
    g = b["geometry"]

    lines = []
    lines.append("/* 自动生成：scripts/gen_board_header.py <- board.json")
    lines.append(" * 引脚核对: " + b["pin_source"]["result"])
    lines.append(" * PCB md5: " + b["pcb_md5"])
    lines.append(" * 禁止手改；改板后重跑脚本。 */")
    lines.append("#pragma once")
    lines.append("")
    lines.append("#include <soc/gpio_num.h>")
    lines.append("")
    lines.append("#define BOARD_NAME        \"" + b["board"] + "\"")
    lines.append("")
    lines.append("/* 矩阵 */")
    lines.append(f"#define MATRIX_NUM_ROWS   {len(m['rows_gpio'])}")
    lines.append(f"#define MATRIX_NUM_COLS   {len(m['cols_gpio'])}")
    lines.append("static const gpio_num_t MATRIX_ROW_PINS[MATRIX_NUM_ROWS] = {"
                 + ", ".join("GPIO_NUM_%d" % gp for gp in m["rows_gpio"]) + "};")
    lines.append("static const gpio_num_t MATRIX_COL_PINS[MATRIX_NUM_COLS] = {"
                 + ", ".join("GPIO_NUM_%d" % gp for gp in m["cols_gpio"]) + "};")
    lines.append("/* 扫描方向: selected_row=%s, other_rows=%s, columns=%s, pressed=%s */"
                 % (m["selected_row"], m["other_rows"], m["columns"], m["pressed_level"]))
    lines.append("/* 二极管路径: %s */" % m["diode_path"])
    lines.append("")
    lines.append("/* LCD (ST7789V2, SPI 4-wire) */")
    lines.append("#define LCD_SCLK_GPIO     %d" % d["sclk"])
    lines.append("#define LCD_MOSI_GPIO     %d" % d["mosi"])
    lines.append("#define LCD_CS_GPIO       %d" % d["cs"])
    lines.append("#define LCD_DC_GPIO       %d" % d["dc"])
    lines.append("#define LCD_RST_GPIO      %d" % d["rst"])
    lines.append("#define LCD_BL_EN_GPIO    %d" % d["bl_en"])
    lines.append("#define LCD_BL_ACTIVE     %d" % d["bl_active"])
    lines.append("#define LCD_BL_AT_BOOT    %d  /* 上电先灭屏, 等 LCD 初始化完再开背光 */" % d["bl_at_boot"])
    lines.append("#define LCD_WIDTH_PX      %d" % d["width_px"])
    lines.append("#define LCD_HEIGHT_PX     %d" % d["height_px"])
    lines.append("")
    lines.append("/* USB (原生 OTG, 专用引脚勿复用) */")
    lines.append("#define USB_DM_GPIO       %d" % u["dm"])
    lines.append("#define USB_DP_GPIO       %d" % u["dp"])
    lines.append("")
    lines.append("/* BOOT 键 */")
    lines.append("#define BOOT_KEY_GPIO     %d" % net2gpio["BOOT"])
    lines.append("")
    lines.append("/* 板几何 (键区坐标见 board.json keys[].axis_xy_mm) */")
    lines.append("#define PCB_SIZE_X_MM     %.1f" % g["size_mm"][0])
    lines.append("#define PCB_SIZE_Y_MM     %.1f" % g["size_mm"][1])

    OUT_H.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"OK -> {OUT_H}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
