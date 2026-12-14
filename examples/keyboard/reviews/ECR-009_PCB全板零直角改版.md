# ECR-009 PCB 全板零直角改版（48be21ff 沙箱）

> **续篇**：2026-12-14 ECR-009b 在零直角版（2EEBCF93）之上叠加 5 块 Fill 补铜 → 正式工程现为 **9C625066**，制造包已换 KWB_FILL。见 `ECR-009b_PCB铜边凹角局部补铜.md`；本文档指纹链中的 2EEBCF93/31E931F2 均为历史版本。

- 状态：**沙箱与正式替换均已完成；正式工程现件已被 ECR-009b 迭代为 9C625066**（2026-12-14）
- 依据：`examples/keyboard/reviews/PCB全板零直角专项_48be21ff_20261214/`（80 处方案为准；此前 44 处整改表**停止使用**）
- 目标：所有走线直角、锐角全部清零，不再豁免矩阵走线

## 1　改动范围

| 项 | 数量 | 说明 |
|---|---|---|
| 删除旧段 | 255 | 方案 superseded_source_ids，逐条按 ID 核对后删除 |
| 保留原段 | 169 | keep_source_ids，几何 0 改动 |
| 新建线段 | 363 | 方案 complete_centerlines source=new（T001~T363） |
| 修复线段 | 3 | 人字形 Y 分支（见 §4），方案外必要新增 |
| 过孔 | 88 | 全部保留，几何不动 |
| 器件 | 69 | 位置不动 |
| POUR | 8+5 | 原 8 个不动；新增 Z1~Z5 顶层 GND 实心铜（U1.41 网格区覆盖） |

最终 424 → 535 段。坐标换算 mm→mil（÷0.0254），与 EDA 读回逐条核对 **0 处不符**（keep 169 按 source id、new 363 按序号映射）。

## 2　实施方式（文本级 + EDA 验证双轨）

1. 预检：EDA 读回 418 线 + 88 孔；424 CSV 源 ID 中 6 条 U1.41 极短段（0.3~0.4µm）仅存在于文本层——预期偏差，文本级一并删除。
2. 文本级差量替换：epcb2 为 `header||payload|` 行结构；删 255 行、追加 363 LINE + 5 POUR atom（行尾规则：文件末行不带 `|`，其余带）。
3. format validate：**与基线完全一致**（25 SCHEMA_REQUIRED + 56 REF_DANGling + 1 REF_UNVERIFIABLE，均为旧文件固有，0 新增）。
4. EDA 打开验证：POUR 文本级插入被完整识别（KW_ZTEST 先行试点 → 532 条线全量读回逐条核对 0 不符）→ 才写正式沙箱。

## 3　铺铜与 DRC

- rebuild 全部铺铜（9 个有结果 + Z2~Z5 微补丁被主铜覆盖合并）
- **DRC：passed / 0 违规**（改版前同口径基线 0/0 保持）

## 4　修复线（方案外必要新增，3 条）

删除 U1.41 GND 网格后，铺铜在焊盘/过孔群中心形成细缝天窗，DRC 报 2 个 No Connection
（via (6456.05,631.75)mil 与 SMD 焊盘 U1.41 (6483.59,604.22)mil；fineness 8/5、线宽 0.2/0.152mm 均无法让铜钻入 9.2mil 缝隙）。

人字形 Y 分支修复（0.254mm GND 顶层）：

```
viaA (6456.05,631.75) ──╲
                         M (6483.59,620.00) ──╱── viaB (6511.15,631.80)
                         │
                         └── pad U1.41 (6483.59,604.22)
```

- 分支中心 M 三夹角 **133.5° / 113.3° / 113.2°**，全钝角；三个端点均为 pad/via 上的 dead-end（audit 口径不计夹角）
- 效果：DRC 2 违例 → **0**；实验过的失败方案（双线在过孔中心交叉成 45°锐角）已废弃不采用

## 5　复扫结果（audit.py 同口径，shapely nodecheck）

| 层 | 段数 | 90sites | 90pairs | acutesites | acutepairs |
|---|---|---|---|---|---|
| EDA 读回 535 段 | 535 | **0** | **0** | **0** | **0** |
| Gerber Top | 383 | 0 | 0 | 0 | 0 |
| Gerber Bottom | 58 | 0 | 0 | 0 | 0 |
| Gerber Inner1 | 69 | 0 | 0 | 0 | 0 |
| Gerber Inner2 | 25 | 0 | 0 | 0 | 0 |

- 转角类别分布：F(135°斜切)=279、B(钝角)=77、W(微折)=50、S(直行)=22，无 R/A
- 全板最小非直行夹角 **104.8155°**（方案承诺最小 104.82° ✓）
- 改版前基线：72 直角 + 14 锐角
- TopLayer Copper Areas 87 → 94（Z1~Z5 与铺铜重分区，正常）
- Via 钻孔 88 个 ✓（0.2/0.3048mm 两档）

## 6　制造包

`fab_zerocorner_v2/`（归档 `examples/keyboard/evidence/03_pcb/zerocorner_48be21ff/`）：
KWB_ZC_Gerber（17 成员：4 铜层/板框/3 钻孔/飞探）、BOM、坐标文件。
export_report：Gerber PASS / BOM PASS（bom_v2 对照 0 issues）/ PnP PASS（69/69）。
Gerber MD5 `DBDFA0C8B16BE4E410845281E5C57DD6`。

## 7　指纹链

| 件 | MD5 |
|---|---|
| 改版前（备份） | `48BE21FF61A53991920A800E47E75F4F` |
| 改版后（EDA 会话保存版 = 正式工程现件） | `2EEBCF933FF98079733C5DDDF6803FED` |
| 改版后（文本级清理衍生件，几何等价） | `31E931F26F7C5471528CBA43DE76CD27` |
| 差量替换中间件 | `0E04FF70CB2E9430F5E857422F266F91` |

2EEBCF93 与 31E931F2 逐行对比仅 10 处非几何差异（DOCHEAD client 会话标识 + 4 条 POURED 内铺铜子图元随机 id），坐标与路径零差异；正式工程采用 2EEBCF93（DRC/读回/Gerber 证据链出自它）。

## 8　已知限制与后续

1. **正式工程已替换（2026-12-14）**：OneDrive 正式工程与仓库镜像 `examples/keyboard/project/pcb/PCB1.epcb2` 均为 2EEBCF93；替换后新会话验收 535 线（kw 新线 363）/88 孔/69 件/13 铺铜、真 DRC 0/0。原版备份 `Temp/jlc_contest/backup_official/PCB1_48be21ff_official_before_zerocorner.epcb2`（48be21ff），镜像陈旧中间态备份 `PCB1_mirror_stale_10249e5f.epcb2`。
2. Z2~Z5 微补丁铺铜结果为空（被主铜合并/避让清空）；README 验收口径为「Z1 接地 + Z2~Z5 形状」，Gerber 复审时再核形状。
3. 铜边凹角（05_铜边复核.csv 口径）未对改版后铜重扫——铺铜边缘由 EDA DRC 覆盖，交付前建议按 audit concave 口径再扫一遍。
4. 板厂 DFM、阻抗复核（90Ω USB 差分）未跑。
5. 前次 44 处整改表全部作废，不得再用。
6. G3 门禁 4 项红为 a77d131 改指 v2 网表后的已知「正确变红」（12-13 遗留，与本次 PCB 替换无关），须按备注对 v2 网表重跑原理图证据，不得伪造。

## 9　证据文件

- 沙箱：`Temp/jlc_contest/zero_corner_48be21ff/`（backup/ 原版、precheck/ 全部读回与复扫、fab_zerocorner_v2/ 制造包）
- 仓库：`examples/keyboard/evidence/03_pcb/zerocorner_48be21ff/`（Gerber 包 + 证据汇总）
- 复扫脚本：`precheck/rescan_final.py`（EDA 读回口径）、`precheck/gerber_rescan.py`（Gerber 口径）
