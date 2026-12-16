---
name: keyboard-wish
description: 从一句自然语言需求生成键盘类硬件工程。驱动嘉立创EDA专业版命令行（lceda-pro）完成器件选型、规格书核对、原理图与 PCB 设计，并导出 Gerber/BOM 与引脚分配表。适用于键盘、宏键盘、带屏小键盘等矩阵键盘类硬件设计，也可用于一般的小型电路板需求。
---

# 键盘许愿式硬件设计

从需求确定键位、器件、原理图、PCB、外壳与制造文件。先核实本次任务范围和现有工程。已经明确的选择直接沿用，未确认的设计假设单列。

## 脚本入口

仓库根目录运行 `python skills/keyboard-wish/scripts/workflow.py --help`。安装到其他目录时用实际脚本路径，并指定工程根目录。当前会计键盘使用以下命令。

```sh
python skills/keyboard-wish/scripts/workflow.py preflight
python skills/keyboard-wish/scripts/workflow.py selftest
python skills/keyboard-wish/scripts/workflow.py pages
python skills/keyboard-wish/scripts/workflow.py board --trial examples/keyboard/trials/2L_9c625066
python skills/keyboard-wish/scripts/workflow.py review
python skills/keyboard-wish/scripts/workflow.py handoff --out outputs/开发交接
```

| 子命令 | 用途和边界 |
|---|---|
| preflight | 操作 EDA 前检查连接、版本并列出受保护用户会话。不会创建、修改或关闭会话。 |
| selftest | Python 与 Node 离线回归，含多页重建、装饰、布线、校验和导出脚本的自测。 |
| pages | 检查 v2 网表与引脚定义，拆成 P1、P2，逐页核对存档网表、器件读回和合并后的全部连接。 |
| board | 比较正式 PCB、制造清单、Gerber、BOM、坐标文件指纹及焊盘网络。附加 --trial 时检查独立双层试板的原理图、布局、板框和层号。 |
| review | 逐门诊断已有证据，指定 --gate G3 可只跑单门。G3 写入在副本中完成。人工项保持待确认。 |
| handoff | 核对开发提案与正式主控、GPIO、物理焊盘和键位，提取固件首发与助手首轮用例。依赖 examples/keyboard 下的 v3 提案，未执行实机测试。 |

工程型子命令默认读取 `examples/keyboard`，可用 `--project` 指向同结构项目。每次留档用 `--out 新目录`，已存在则拒绝覆盖。省略时只保留控制台结论。退出码 0 表示所选检查通过，1 表示发现失败，2 表示输入或环境异常、评审尚待确认。按输出区分原因。诊断不会自动推进阶段、签署评审或投板。

## 设计与交付

1. 先读 [执行规程](references/design-procedure.md) 和 [阶段评审](references/hw-workflow.md)。按 [评审项](data/gates.json) 核实证据，缺失或过期就重跑对应步骤。对已确认的设计变更按 [文档模板](references/doc-templates.md) 记录影响和复验范围。
2. 通过 [命令行说明](references/cli-facts.md) 与 `doc_api.py` 核实接口。只关闭自己新开的会话。已打开的正式工程使用独立副本验证。返回成功后仍需核对业务字段、磁盘产物、回读和指纹。
3. 下表按任务选读。写图、重新布线或导出前确认源版本、目标副本和覆盖范围。各脚本参数用 `--help` 查询，避免混用旧工程的命令。

| 阶段 | 依据与操作 |
|---|---|
| 需求与工程 | [需求模板](references/requirements-template.md)、[键位](references/keymap-rules.md)、[项目](references/project-rules.md)。用 `layout_check.py` 校验，再按需使用 `create_project.py`。 |
| 选型 | [查库与计算](references/library-rules.md)、[机械](references/mechanical-rules.md)、[引脚](references/mcu-pin-rules.md)。查库、库存、手册、封装分别核实。用 `bom_check.py`、`ldo_check.py`、`backlight_switch_check.py` 和 `check_matrix.py` 核对。 |
| 原理图 | [原理图规则](references/schematic-rules.md)。按页激活、重建、读回，`wire_sch.py` 逐页传分网表和 `--page-of`，先 dry-run。Source 写入稳定后再装饰。用 `verify_sch.py`、`sch_drc.py` 核对两页，预期件数来自当次读回。看整页图和局部图。 |
| PCB | [PCB 规则](references/pcb-rules.md)。先核对工艺、布局与天线禁区，再规划走线。移动器件后复核路点，写入前独立运行 `preview_route.py`，写后重开回读、查封装源码、真 DRC 与未连接数。双层试板不得沿用四层内层路点、阻抗值或评审结论。 |
| 外壳 | [外壳规则](references/enclosure-rules.md)。按当前 PCB、板厚和装配数据运行 `enclosure_plan.py`、`enclosure_build.py`、`enclosure_verify_step.py` 和检验卡。核实 STEP 包含相关器件，复查局部截面、开口和按键行程。 |
| 导出 | `export_fab.py` 使用新目录。核对实际铜层、板框、钻孔、BOM、坐标与源文件指纹。库存、手册、图面、首件和实机结果需要各自的证据。 |

## 脚本自测与反向变异纪律

覆盖入口、输出文件与退出码。用正例验证检查可生效，再注入真实错误。等价变异直接删，记录原因。核对集合双向覆盖及重复次数。实际生成器和独立复核器避免共享同一套待验证几何逻辑。样例和回归结果不能替代当前工程的 DRC。
