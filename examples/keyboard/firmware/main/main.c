/* 会计键盘固件 · main 骨架
 *
 * 本文件只有框架和 TODO，业务逻辑由用户自己实现。
 * 引脚一律用 board_pins.h 的宏/数组（自动生成自 board.json，勿手改）。
 *
 * 上电顺序注意（交接文档口径）:
 *   背光 BL_EN 上电先保持灭 (LCD_BL_AT_BOOT=0)，LCD 初始化完成后再拉高 (LCD_BL_ACTIVE=1)。
 */
#include <stdio.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_log.h"

#include "board_pins.h"

static const char *TAG = "kb";

/* TODO(用户): 矩阵扫描任务
 *   - 按 board_pins.h 注释的方向: 选中 ROW 拉低、其余 ROW 高阻；COL 上拉输入，读到 0 = 按下
 *   - 防抖周期 board.json suggested_only.debounce_ms = 5（建议值，可调）
 *   - 二极管路径 COL -> SW -> D -> ROW，行列序见 board.json keys[]
 */
static void matrix_task(void *arg)
{
    (void)arg;
    /* TODO(用户): 初始化 ROW/COL GPIO, 实现扫描 + 防抖 + 按键事件队列 */
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}

/* TODO(用户): LCD 显示任务
 *   - ST7789V2, SPI Mode 0, 起步 10MHz（board.json suggested_only，实板再调）
 *   - RGB565, 240x280；DC: 0=命令 1=数据；RST 低有效
 *   - 背光在初始化完成后才开
 */
static void lcd_task(void *arg)
{
    (void)arg;
    /* TODO(用户): SPI 主机初始化(SCLK=LCD_SCLK_GPIO, MOSI=LCD_MOSI_GPIO, MISO 不接)
     *             ST7789V2 复位/初始化序列 → 开背光 */
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}

/* TODO(用户): USB HID
 *   - ESP32-S3 原生 OTG (DM=19/DP=20 专用) + TinyUSB HID 键盘
 *   - FN 层键义/长按门限/计算模式均为「建议」，尚未拍板，先只实现基础键值
 */
void app_main(void)
{
    ESP_LOGI(TAG, "%s | PCB d9888022 | rows=%d cols=%d",
             BOARD_NAME, MATRIX_NUM_ROWS, MATRIX_NUM_COLS);

    /* TODO(用户): 建队列/初始化模块后创建上述任务 */
    xTaskCreate(matrix_task, "matrix", 4096, NULL, 5, NULL);
    xTaskCreate(lcd_task, "lcd", 4096, NULL, 4, NULL);
}
