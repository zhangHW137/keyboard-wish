# 主控引脚约束

> 来源：ESP32-S3-WROOM-1 数据手册与用户确认的项目约束。用于需求解析阶段检查冲突。

## ESP32-S3-WROOM-1（N16R8：16MB Flash + 8MB PSRAM）

| 引脚 | 状态 | 原因 |
|---|---|---|
| IO19 / IO20 | **固定** | USB D− / D+，USB-C 有线连接时不可挪用 |
| IO9 – IO14 | **禁用** | 内部 Flash（含 N16R8 的 SPI） |
| IO35 – IO37 | **禁用** | 内部 PSRAM（Octal SPI） |
| IO0 | 保留 | Boot 模式选择 |
| EN | 保留 | 复位 |

可用于键盘矩阵、屏幕 SPI、背光的引脚：IO1–IO8、IO15–IO18、IO21、IO38–IO48（避开 strapping 引脚 IO3/IO45/IO46 的高阻要求）。

## 键盘矩阵规模估算

24 键可用 4×6 或 3×8 矩阵，占用 GPIO：4+6=10 或 3+8=11。屏幕 4 线 SPI 占 4 根（SCL/SDA/CS/DC）+ RESET + 背光使能，合计约 6–7 根。上述可用引脚数量充足。
