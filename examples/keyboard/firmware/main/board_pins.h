/* 自动生成：scripts/gen_board_header.py <- board.json
 * 引脚核对: 19/19 一致（2026-12-17）；矩阵 24 键行列沿用，未改动
 * PCB md5: d9888022163f6e748cdeb7ea6ba1cab8
 * 禁止手改；改板后重跑脚本。 */
#pragma once

#include <soc/gpio_num.h>

#define BOARD_NAME        "会计键盘 24 键"

/* 矩阵 */
#define MATRIX_NUM_ROWS   4
#define MATRIX_NUM_COLS   6
static const gpio_num_t MATRIX_ROW_PINS[MATRIX_NUM_ROWS] = {GPIO_NUM_1, GPIO_NUM_2, GPIO_NUM_41, GPIO_NUM_42};
static const gpio_num_t MATRIX_COL_PINS[MATRIX_NUM_COLS] = {GPIO_NUM_4, GPIO_NUM_5, GPIO_NUM_6, GPIO_NUM_7, GPIO_NUM_15, GPIO_NUM_17};
/* 扫描方向: selected_row=output_low, other_rows=high_impedance, columns=input_pullup, pressed=0 */
/* 二极管路径: COL -> SW.1 -> SW.2 -> D.2(A) -> D.1(K) -> ROW */

/* LCD (ST7789V2, SPI 4-wire) */
#define LCD_SCLK_GPIO     39
#define LCD_MOSI_GPIO     40
#define LCD_CS_GPIO       48
#define LCD_DC_GPIO       47
#define LCD_RST_GPIO      45
#define LCD_BL_EN_GPIO    16
#define LCD_BL_ACTIVE     1
#define LCD_BL_AT_BOOT    0  /* 上电先灭屏, 等 LCD 初始化完再开背光 */
#define LCD_WIDTH_PX      240
#define LCD_HEIGHT_PX     280

/* USB (原生 OTG, 专用引脚勿复用) */
#define USB_DM_GPIO       19
#define USB_DP_GPIO       20

/* BOOT 键 */
#define BOOT_KEY_GPIO     0

/* 板几何 (键区坐标见 board.json keys[].axis_xy_mm) */
#define PCB_SIZE_X_MM     174.0
#define PCB_SIZE_Y_MM     75.2
