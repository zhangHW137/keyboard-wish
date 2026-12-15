# ECR-010 外壳复核证据（2026-12-15 #131 收尾）

## 结论
**v8 外壳 × ECR-010 双层板 VERIFY PASS（校准口径）**：实质干涉 0 / 键孔弹性微痕 0.1396 mm³（旧四层板 0.1393 同量级，已分账口径）。

## 文件清单
| 文件 | md5 | 说明 |
|---|---|---|
| `plan_v8_model_calibrated.json` | 77fef8f7f5db99595ed765caf02b7291 | plan_v8 副本：thickness_total 1.694→1.600（仅模型口径校准，非设计输入） |
| `verify_step.json` / `verify_step.txt` | — | 终验结果（ok=true, pcb_solids=297, V0–V9 全过） |
| `export_step_live_report.json` | — | 存活会话导出记录（会话 d6214203） |

**校准 STEP（106MB 超 GitHub 单文件 100MB 限制，不入库）**：
`KWB_PCB_3D_ecr010_final.step` md5 `d80e13848cb2cb96ffef610c3fc0abf5`——归档于 `\\192.168.1.50\sata11\03.3D打印文件\会计键盘外壳\大赛v8_校准板STEP\`；重建方式：`Temp/jlc_contest/ecr010/run_final_verify.py`（器件抬 0.0937，脚本可复跑）。

## 根因记录（为什么需要"校准口径"）
- 双层工程 EDA 3D 导出**不建模阻焊**：板基 1.600、296 器件统一低 0.0937（逐实体 bbox 匹配证实：200×-0.0936 + 96×-0.0937，无例外）
- 四层工程导出含阻焊：板基顶 1.6937
- v8 外壳键区下沉唇台阶 z[12.40, 12.48]；旧板轴体凸缘底坐实后 12.494（间隙仅 0.014 mm）——双层模型器件低 0.0937 后凸缘底掉到 12.400，插入唇台阶 → 35.74 mm³ **假干涉**
- 归因实验链（Temp/jlc_contest/ecr010/）：
  - A：plan thickness_total→1.600，STRUCT 仍 35.7378 → 与 plan 登记无关
  - B：旧板+原 plan → PASS（阴性对照）
  - C：新板整体抬 0.094 → STRUCT 不变 → verify 坐实平移按板本体 ZMin 对齐，整体平移被抵消
  - E：**仅器件抬 0.0937 → STRUCT=0**（决定性）
  - 探针盒：干涉块成分 = 轴体凸缘 × 壳唇台阶

## 边界与风险
- 双层实物总厚按「1.600 板基 + 阻焊 ≈1.69」假设，**待板厂实测确认**（样机到货卡尺复核）
- 本目录 plan 副本仅供外壳验证；外壳设计输入仍是 ecr008/plan_v8.json 原件
- 原始未校准 STEP（0d0a0d4e）与中间实验件在 `Temp/jlc_contest/ecr010/`（不入库）
