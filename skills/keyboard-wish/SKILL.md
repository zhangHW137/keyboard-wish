---
name: keyboard-wish
description: 从一句自然语言需求生成键盘类硬件工程。驱动嘉立创EDA专业版命令行（lceda-pro）完成器件选型、规格书核对、原理图与 PCB 设计，并导出 Gerber/BOM 与引脚分配表。适用于键盘、宏键盘、带屏小键盘等矩阵键盘类硬件设计，也可用于一般的小型电路板需求。
---

# 键盘许愿式硬件设计（keyboard-wish）

输入一句需求（如「做一个 24 键会计键盘，带 1.69 寸屏，ESP32-S3，仅 USB-C」），输出可制造的 `.eprj3` 工程。
**全程真实操作 EDA，不用预设结果。** 每一步的命令与返回值都要留档。

## 0. 四条铁律

1. **以本机为准，不信记忆。** 动手前先跑 `doctor`，用 `doc api` 查接口签名；本 Skill 的 references 只是加速查找。
2. **`ok:true` 不等于成功。** 信封只说明代码执行了，业务结果必须在源码里校验，不满足就 `throw`。
3. **只关自己开的会话。** `origin: user` 的窗口属于用户，禁止关闭；脚本开 会话必须 `--destroy`。
4. **动手前先向用户确认工程名称、目录、新建或改旧、交付物。** 未确认不得创建工程。每颗料必须有立创编号且贴片库有货。详见 `references/design-procedure.md`。
5. **门未过，不进下一阶段。** 按硬件工程师的流程走：6 个阶段、6 道评审门（`references/hw-workflow.md`）。每道门用 `scripts/gate_check.py` 判定，产出评审记录；结论「不通过」或「待人工确认」时停下，不带着问题往下做。改已确认的东西先立变更单（`references/doc-templates.md` 第 6 节）。

## 0.5 阶段与评审门（先读这一节）

| 阶段 | 评审门 | 本阶段最容易漏、门禁必查的事 |
|---|---|---|
| S1 需求 | G1 | Agent 自拟的值被写成「用户已确认」 |
| S2 方案与选型 | G2 | **自己定的参数没有出处**（R2/R3 串阻 1kΩ 教训：计划本身是错的，板↔计划核对抓不到）；推荐型号没对手册核电流/电压；库存没在贴片库页面核实 |
| S3 原理图 | G3 | **料号不对**（R2/R3 教训：网表/几何/DRC 全过，料是错的）；禁用脚、保留脚 |
| S4 PCB | G4 | 真 DRC 未连接 ≠ 0；封装源码问题（DRC 不查文档层）；3D 偏移；没看图就说过 |
| S5 投板 | G5 | Gerber 层数与叠层不符；坐标文件含不该贴的件；BOM 与计划不一致 |
| S6 评审与改版 | G6 | 问题清单有未关闭项；变更单没重过受影响的门 |

每个阶段结束执行对应门：

```bash
python {skill}/scripts/gate_check.py --gate G3 --project examples/<项目> --out examples/<项目>/reviews/G3_原理图评审.md
```

退出码 `0` 过门；`1` 有失败项；`2` 有未验证项（人工项须用户确认后 `--accept-unverified "理由"` 放行，不得静默通过）。门禁清单在 `data/gates.json`，加检查项必须想清楚「什么错误会让它失败」。

**证据新鲜度（第 45 个缺陷）**：`assert` 类只看「字段值对不对」，不看「这份证据是不是对当前输入跑的」。12-11 事故：G3-02/G3-03 读 12-05 的证据（单页 176 引脚），而网表 12-09 已换两页版（91+96=187），门禁仍报通过。清单里可声明 `freshness.sources`，证据须带 `source_fingerprint`（`{文件名: md5}`）且与当前输入一致，否则判失败（缺字段、源文件不存在、`sources` 为空也都判失败——不恒真）。指纹算法只有一份实现 `scripts/evidence_fingerprint.py`，门禁比对与证据脚本写入都 import 它。判据区分：报「指纹不符 / 缺 source_fingerprint」= 证据过期，重跑该脚本；报「字段值不符」= 计划与图不一致，是设计问题。细则见 `references/hw-workflow.md` §3b。

**核实工具自己会错（第 46–49 个缺陷，2026-12-11）**：门禁的结论可信，前提是它的每个环节都可信——证据在哪跑、产物是不是新的、夹具读结果的方式对不对。四条硬规则：① 原理图证据在**固定路径副本**上跑并生成配套网表（EDA 按 projectId 存同步状态，工作副本本体再开会 `notLoaded`；第 46 个缺陷）；② 产物检查核 **mtime ≥ 本步开始**，步前把旧产物挪走而不是删（上一次的旧图曾冒充本步产物）；③ **探针必须带阳性对照**——「返回里没有 Y」先问「Y 有没有东西可报」（第 42 个缺陷的结论就是这样被自己骗过的，第 48 个缺陷证伪）；④ 变异全存活 / 全绿都先怀疑**夹具**（归一化、解包、docstring 命中），再怀疑被测代码。细则 `references/schematic-rules.md` §13.10、§13.12。

**文档规范**：产出的每份文档按 `references/doc-templates.md`——文档头（编号/版本/日期/状态）、签署（编制 Agent、审核/批准 用户）、修订记录（新版在上）。Agent 产出的文档从「评审中」开始，用户确认后才标「已发布」。

## 1. 工作流程

```
需求 → ①需求解析 → ②选型查库 → ③规格书核对 → ④原理图 → ⑤PCB → ⑥DRC → ⑦导出 → ⑧引脚表
```

| 步骤 | 做什么 | 用什么 | 产出 |
|---|---|---|---|
| ⓪ 工程创建 | 新建 `.eprj3` 骨架（Board / Schematic / Page / PCB） | `scripts/create_project.py` | 工程 UUID 与各文档 UUID |
| ① 需求解析 | 把自然语言拆成结构化需求书（键数、主控、屏幕、连接方式、保留引脚）；由功能清单推导键位（数键 → 分档 → 装填） | `references/requirements-template.md`、`references/keymap-rules.md`、`scripts/layout_check.py` | `需求书_vN.md` + `keymap.json`，含验收项 |
| ② 选型查库 | 按厂商型号前缀检索，记录立创编号与 UUID | `scripts/find_part.py` | 候选表（编号、名称、封装、UUID） |
| ②b 贴片库存核实 | **EDA 库 ≠ 贴片库**，每颗料两库分别查。贴片库用搜索页 `search?q=<编号>`，唯一判据是「加入购物车」是否可点；无货的料换编号或列「用户自购」。**用户要「常用的料」时，看贴片库基础库归属 + 库存，不看 EDA 库搜索第一行**（`library-rules.md` §14）；被拒过的料要复活须在 ECR 引用旧理由 | 浏览器（宽窗口）+ `scripts/smt_stock.py --snapshot` + `scripts/batch_find.py` | 两库 BOM 表 |
| ②c 关键计算 | LDO 结温与压差、背光恒流 + 开关 MOSFET、USB 枚举前电流——**脚本判定，参数带来源**，不手算后抄数 | `scripts/ldo_check.py --from-plan`、`scripts/backlight_switch_check.py`、`data/ldo_candidates.json`、`data/loads_esp32s3_keyboard.json`、`data/backlight_driver.json`、`library-rules.md` §16–§17 | 计算报告（G2-08～G2-11） |
| ③ 规格书核对 | 读原厂规格书，核对封装焊盘与引脚定义 | `scripts/footprint_check.py` | 核对记录（通过/不符） |
| ③b 机械核对 | 机械件（轴体、连接器）除焊盘外还要核对**定位孔、固定脚孔**。库里的 MX 轴封装普遍只有 2 个引脚孔，5 针轴插不进去 | `scripts/mx5pin_check.py`、`data/mx_switch_5pin_holes.json` | 缺孔清单（坐标、孔径、NPTH） |
| ④ 原理图 | 网表自检（含 IO 名核对）→ 分区规划（包围盒/标题带/区块间距断言）→ 重建 → 读回引脚 → 取 side → 短引线 + 网络标号 → 标题+边框装饰 → 几何校验 → **DRC** → 渲染留档 → **豁免表反查网表 + 矩阵扫描声明相容** | `check_netlist.py`、`zone_layout.py`、`rebuild_sch.py`、`read_sch.py`、`symbol_geometry.py`、`wire_sch.py`、`decorate_sch.py`、`verify_sch.py`、`sch_drc.py`、`render_sch.py`、`check_matrix.py` | 分区原理图页 + 校验报告 + DRC 报告 + PNG + 矩阵一致性报告 |
| ⑤ PCB 布局 | 导入变更 → 读焊盘 → 求轴心（两圆交点）→ 规划（DFM 断言 A–M，`pcb-rules.md` §12；**轴体本体用厂商规格 15.63 以轴心为中心，不信库 bodyBBox**）→ **预览图先看**（含 NPTH 红圈） → 写板框（含天线切割区）+摆位 → 回读 → **规划 vs 实际叠加图**（`preview_layout --comps`）→ 重算孔位 → `add_mx_holes`（保证 72 个 NPTH 各恰好一个；封装自带或独立孔皆可）→ 真 DRC → **DRC 报「板框↔器件外形」就读封装源码**（§14）→ 需要时在工程副本 `fix_mx_footprint.py` 修封装（方框归位 + 删铜圆 + 建 NPTH + **删文档层旧圆环** + 定位点归位）→ `importChanges(force)` → **重开会话**再 `read_pcb` 验收 → **真 DRC → `check_pcb_source.py` 离线断言封装（DRC 不查文档层）→ `render_pcb --footprint` 看封装渲染图** | `read_pcb.py`、`mx_axis.py`、`pcb_layout.py`、`preview_layout.py`、`apply_pcb_layout.py`、`add_mx_holes.py`、`pcb_drc.py`、`render_pcb.py`、`fix_mx_footprint.py`、`ensure_pcb_active.py`、`check_pcb_source.py` | `pcb_place.json` + 写入回读 + 孔回读 + DRC 报告 + 叠加图 + PNG |
| ⑤b PCB 布线 | **布线前先把工程 DRC 规则切到工艺值**（`set_drc_rules.py`，幂等；设计规则模板 ≠ 工艺极限，§6.1）→ 规划（栅格 A*，`--layers 2|4` + 细间距解析扇出 + 小过孔 + 路点拓扑表 + 关键主干**显式铺线**）→ 几何自检 → **独立复核 + 分层看图**（退出码 0 才进下一步）→ 挪过器件就**重搜路点表**（旧路点不会自动失效）→ 写入 Line/Via/Pour（全量重建、幂等）→ 回读按距离配对核对 → **真 DRC（No Connection 必须清零）** → `check_pcb_source.py` | `pcb_route.py`、`preview_route.py`（`--via-min`）、`apply_pcb_route.py`、`apply_pcb_layout.py`、`set_drc_rules.py`、`pcb_drc.py`、`pcb-rules.md` §6.1、§9–13、§15、`data/footprint_coppers.json` | `route_plan.json` + 复核 0 + 分层 PNG + 写入核对 + 真 DRC 0/0 |
| ⑤c 外壳 | **规划与建模分离**：`enclosure_plan.py`（纯几何）从**正式工程**的 place + comps + route + footprint_bodies 推导全部尺寸并断言（`--selftest` exit 0）→ `enclosure_build.py` 在 FreeCAD 里按 plan 建底壳/顶盖（不含尺寸决定）→ 自检 S1–S12 + S14 + S16 + 变异 → **看渲染图/截面图**（返回 PASS ≠ 对；`viewBottom` 一片灰不算看过；**整装 `fitAll` 把 12 mm 高的 z 链缩成 30 像素的图也不算看过——切局部近景**）→ **`enclosure_verify_step.py` 用用户从 EDA 导出的板 STEP 做独立布尔核对**（不经 plan 数据链；v1 壳体 → 底壳∩板 FAIL、v2 壳体 → V8 无挡块 FAIL）→ 导出到 `Z:\03.3D打印文件\<中文项目>\` → **`enclosure_inspection_card.py` 生成首件检验卡**（标称值全部从 plan/build/verify 读出，9 条跨产物断言；喂错配产物必须拒写）。**PCB 本体是所有底壳/顶盖特征的禁区**（v1 右 3 柱穿板，21 断言 + S1–S11 全绿）；**板固定 = 底壳「托 + 框」（板托 + 刚性侧挡块）+ 上壳「压」（顶盖压条）**——弹性挡块/卡扣经可行性探针证伪（空间为零），不要重提；**板厚两个口径**（板基 1.6 给 EDA 坐标系、实测总厚 1.694 给坐实板顶）；`plan.inputs` 溯源板框版本（W2） | `enclosure_plan.py`、`enclosure_build.py`、`enclosure_verify_step.py`、`enclosure_inspection_card.py`、`enclosure_section_shot.py`、`stl_bbox.py`、`data/mechanical_stackup.json`、`enclosure-rules.md`、FreeCAD skill 的 `enclosure_lib.py` | `enclosure_plan.json` + 自检 47/47 + `build_log.txt`（S1–S12 + S14 + S16 + 24 变异）+ `verify_step.txt`（含坏样本对照 + 正对照）+ 首件检验卡 + 能看清的 PNG（含 z 链近景剖面）+ STL/STEP/3MF/FCStd |
| ⑤d 3D 模型核对 | 封装修正后**单独同步器件属性 `3D Model Transform`**（封装源码里没有 3D；`importChanges` 不刷它）→ `fix_3d_model_offset.py --apply` → **新会话 `--verify`** → **`shot_3d.py` 正俯视正交（target 从 `mx_axis.json` 读）+ `measure_3d_centering.py` 像素测量**（数据层 verify 有方向盲区，渲染是强制项）。修正值先用夸张值做判别性实验标定坐标链，再精修（§14.10–14.13） | `fix_3d_model_offset.py`、`shot_3d.py`、`measure_3d_centering.py`、`pcb-rules.md` §14.10–14.14 | apply/verify 报告 + 单键正俯视前后对比 + 键区 24 键正俯视 + 像素测量 JSON + 变异表 |
| ⑥ DRC | 运行设计规则检查，错误清零（`No Connection` 单列，走线前不算） | `pcb_drc.py`（摊平嵌套树、按类型/器件汇总） | DRC 报告 |
| ⑦ 导出 | **导出与核对绑成一个动作**：`export_fab.py` 复制正式工程到临时目录开无头会话 → `ensure_pcb_active` → `getGerberFile / getBomFile("csv") / getPickAndPlaceFile("csv","mm")` → `saveFileToFileSystem` → **解 zip 数铜层/板框/钻孔、BOM 行数 = 板上料号数 且 板↔计划、坐标行数 = 器件数** → 写 `fab/export_report.json`（含工程 md5 指纹）。**输出目录必须不存在**（接口对同名文件静默覆盖，探针实证，此前「返回 false」的记录是错的）；**BOM 与板永远一致**（BOM 从板来），能抓的只有「板≠计划」→ `ok` 必须是三条合取；核对抛错也要落报告（文件在盘上而报告不在 = 没人知道这盘文件可不可信）；门禁各查各的（`gerber.*` / `bom_issues`），不借全局 `ok` | `export_fab.py`、`bom_check.py`、`ensure_pcb_active.py`、`pcb-rules.md` §16 | Gerber zip（4 铜层 + 板框 + 钻孔）+ BOM csv + 坐标 csv + `export_report.json`（`ok` / `n_copper_layers` / `bom_issues` / 文件 md5 / 工程 md5）+ G5 评审记录 |
| ⑧ 引脚表 | 从工程读取实际网表，生成引脚分配表 | （待开发） | `引脚分配表.md` |

**当前实现进度**：①②②b③③b④⑤ 已有脚本并实测通过（④ 在会计键盘 64 颗 / 51 网络 / 176 引脚 / 6 功能分区上通过，DRC error 0；⑤ 布局 v5 板框 174×75.2mm、24 轴心落 19.05 栅格、轴体全部在板内、工程库 MX 封装已修正并同步到 PCB（每颗 5 pad）、72 个 NPTH 各恰好一个、**真 DRC 实质违规 0**；**正式工程已替换**并在正式路径上用新会话重验通过；封装经两轮修正（第二轮删掉用户从画面发现的 3 个文档层旧圆环——真 DRC 查不到，靠 `check_pcb_source.py` 离线断言兜住）；**不设安装孔**（用户决定：M3 四角与轴体方框/ESP32 模组冲突，键盘由底壳卡槽固定））；⑤b 布线**已实现并在工作副本上闭环**：布局 v6c（R5/R6 正对 USB-C CC 脚，修复 `pads_bbox` 旋转 bug）四层 51 网 / 523 段 / 114 过孔、自检 0、独立复核 0、写入核对 0、**真 DRC 未连接 0 / 实质违规 0**（USB-C 16pin 同名脚两层几何死结 → 用户决定 4 层板；U1 右侧 10 根进线用显式铺线，见 `pcb-rules.md` §10–11；J1 扇出用 0.45/0.2 小过孔 + 8mil 线，工程规则切工艺值，见 §6.1/§11.2；布线阶段的通用教训见 §15）；**正式工程已替换并在正式路径重验通过**。EDA 自带 JRouter 引擎；`startAutoRouting` 作业模型 v4.1.79+ 已有 CLI 入口（文档核实、**尚未实测**）。⑤c 外壳 **v2 已实现并导出**（12-08：v1 由用户目视发现右 3 柱全部贯穿 PCB + 板只托不压 → 用户选方案 A「柱挪出板外 + 板托托底 + 顶盖压条压顶」；`enclosure_plan.py` 37 断言/37 变异、`enclosure_build.py` S1–S12 + 14 变异全 PASS、`enclosure_verify_step.py` 用用户导出的板 STEP 独立核对 PASS 且 **v1 壳体作对照 FAIL（底壳∩板 75.978 mm³ = 3 根右柱）**；底壳 193.2×80.6×9.1、顶盖板体 3.3 + 3 条压条、总高 12.4；5 柱全在板外留边；交付 `Z:\03.3D打印文件\会计键盘外壳\大赛v2\`，首件未打。期间抓到 3 个潜伏 bug：POLYGON 焊盘 x/y 对调、压条四边各取各的在板角重叠、S12 探针只查 plan 柱位；**待用户定**：MX 板下深度登记 5.5→~1.7（底壳可矮 3.6）、压条高 1.606 贴红线 1.6）；**⑤c 外壳 v3 已实现并导出**（12-08：v2 只夹 z 不定位 x/y；弹性挡块 B1 / 柱顶卡扣 C / 刚性唇滑入 **三个方案全部被可行性探针证伪**——连错三次，根因是梁惯性矩取错轴（面外 vs 面内差 14 倍）、导入斜面朝错方向、行程算少 3 倍，而 selftest 全绿；用户改为「底壳固定、上壳压」+「后边也加挡块」→ 底壳 6 个刚性侧挡块框住板 x/y（左 2 / 右 2 / 后 2，前边由前内壁顶住），无弹性件。`enclosure_plan.py` 48 断言/48 变异、`enclosure_build.py` S1–S12 + S14 + 19 变异全 PASS、`enclosure_verify_step.py` v3 PASS 且 **v2 壳体作对照 FAIL（V8 四边无挡块）**；底壳 193.2×80.6×9.1（43.5 cm³）、顶盖同 v2；交付 `Z:\03.3D打印文件\会计键盘外壳\大赛v3\`，首件未打。规则见 `enclosure-rules.md` §3b/§6b/§6c）；**⑤c 外壳 v4 已实现并导出**（12-08：用户决定 MX 板下深度登记 5.5→实测 1.7 + 预留 2.0；实施时发现 **plan 算式漏加地板厚**（`eda_to_case` 把 nominal 板底放在 z=under_pcb，板下实际比登记少 2.0；v1–v3 被登记偏大 3.8 掩盖，改准即露出，selftest 48/48 全绿而用户要的预留丢了）→ 修正 `eda_to_case = floor_t + under_pcb − pcb_bottom`、删 plan 层恒真断言 Z、新增建模层 **S16（板下净空间对实体量）** + 变异 M_S16a（S15 盲区）；底壳 193.2×80.6×**9.3**（43.9 cm³，比 v3 高 0.2）、总高 **12.6**、板下净空间 3.8；规划 47/47、建模 S1–S12+S14+S16 + 24 变异全 PASS、独立核对 PASS + **4 组坏样本 FAIL + 1 组正对照 PASS**；PLA 许用应力查证登记（`stackup.material`）；**首件检验卡脚本** `enclosure_inspection_card.py`（5 组变异全部拒写）；交付 `大赛v4\`，首件未打。规则见 `enclosure-rules.md` §6d/§10b/§10c）；**⑤d 3D 模型偏移已修正、正式工程已替换并在正式路径重验通过**（24 键 `3D Model Transform` 平移 `(24.409,−150.59)` → `(−25.039,+150.039)`；正式工程全新会话：verify 24/24、键区/整板渲染与副本 0 像素差、真 DRC 0/0、NPTH 72/72、`check_pcb_source` 通过、`measure_3d_centering` 10/10；备份 `*_pre3dfix_20261207_171931`。未核：J1/U1 的 Transform 未用渲染核过）；；**⑦ 导出已实现并在正式工程实跑**（12-08：`export_fab.py` selftest 24/24；正式工程 eprj3 `c8c2fb7a` / PCB `20d781e4` 只读复制开会话，Gerber zip 17 成员 **4 铜层 + 板框 + 3 钻孔** PASS、坐标 64 行 = 64 器件 PASS、**BOM 板≠计划 2 处 FAIL**（R2/R3 被放成 10k C17414，计划 1k C17513；ECR-001 v1.1 待批）→ **G5 不通过**（G5-01 过 / G5-02 不过 / 3 人工项未验证），如实。首跑三个错（坐标表头判别过严 / 核对抛错报告丢失 / `PCB下单必读.txt` 数成钻孔）与 selftest 抓到的两个核对器缺陷（`bom.ok` 漏并 `bom_check.ok`；G5-01 借全局 `ok` 对合格 Gerber 假阴性）全部修复并固化为用例；**推翻此前「同名写盘返回 false」——接口静默覆盖**。规则见 `pcb-rules.md` §16）；⑧ 待开发，见 `references/status.md`。
## 2. 必读规则（踩过坑总结）

- **流程骨架与评审门** → `references/hw-workflow.md`、`data/gates.json`、`scripts/gate_check.py`
  - 门禁只汇总已有脚本的退出码和证据文件，**不重复实现检查逻辑**（检查器与被检查对象共用函数是老问题）
  - 清单里引用的文件路径、JSON 字段名必须是实测过的真实值——2026-12-08 首版清单 30 项里 5 项引用了不存在的文件或猜错的字段名，靠逐门实跑才暴露
  - Windows 路径进 `shlex.split` 前必须改正斜杠，否则反斜杠被当转义符吃掉，门禁报「文件不存在」而真实原因在执行器
  - 比对两个目录的 md5 时，先断言两边文件数 > 0：`find -exec` 在本机因环境变量过大静默失败，产出两个空清单，「diff 相等」是恒真
  - **门禁「失败」要先看依据列**：失败可能来自设计问题（该修设计），也可能来自清单写错（该修清单），两者不能混
- **选型参数必须有出处** → `references/library-rules.md` §11
  - BOM 计划每颗料写 `basis`（来源 + 定位，如「乐鑫 ESP32-S3 硬件设计指南 §1.3.13」）；「常用值」「经验」不算。`bom_check.py --plan … --require-basis` 判定（G2-06）
  - **交叉核对只能保证一致，不能保证正确**：「板 ↔ 计划」（G3-04）与「计划有无出处」（G2-06）是两件事，都要有
  - 发现 A 错要改成 B 时，先核 B 本身对不对——尤其 B 也是自己以前定的
  - 用了某颗芯片，就把它厂商《硬件设计指南》的相关章节逐节过一遍并落进 `basis`；读了其中一句不算读过（串阻「靠近芯片」读了、「22/33Ω」漏了）
  - **「常用的料」看贴片库基础库归属 + 库存，不看 EDA 库搜索的第一行**（`lib_Device.search` 排序不反映热门；AMS1117 首行 C2891839 是被拒过的料，热门是 C6186）；被拒过的料要复活必须在 ECR 里原文引用旧理由并说明为何推翻（`library-rules.md` §14）
  - **型号字符串不解码，标称值只认库属性或商城参数表**（`18R0` 与 `180J` 同是 18 Ω）；换料不换封装的证据链是新料 `footprintUuid` == BOM 里旧料的 `eda_footprint_uuid`，板上读回的 16 位 `fpUuid` 是另一个命名空间（`library-rules.md` §15）
- **技术文档规范** → `references/doc-templates.md`
  - 文档头、签署、修订记录三件不可缺；编号 F/A/P/G/I/ECR 全项目统一；Agent 产出从「评审中」开始
  - 改已确认的需求/选型/网表/引脚先立 ECR，写清改什么、怎么发现的、影响哪些阶段、哪些门要重过
- **关键计算必须脚本判定，不手算后抄数** → `library-rules.md` §16–§17
  - LDO：`ldo_check.py --from-plan`（按 BOM 计划自动选颗）判结温与耗散；压差按设备端最坏 4.40 V 核、取手册 max 值，压差不足是 WARN 不是 FAIL（G2-08 自测 / G2-09 实跑）。事故：「ME6211 500 mA 够用」只看电流没算热，SOT-23-5 结温 140 ℃
  - 背光：`backlight_switch_check.py` 判 I_LED（±10%）、R_EXT 功耗、Q1 的 Rds **规格测试电压 ≤ 驱动电压**、USB 枚举前电流 ≤ 100 mA（G2-10 自测 / G2-11 实跑）。Vgs(th) 余量是必要不充分——2N7002 余量够，但 Rds 只在 10 V 有规格。本项核的是目标方案，板上事实由 G2-07/G3-07 把关
  - 测试点/测试焊盘**先查装配后可达性再查板上位置**：外壳封闭时板上位置分析得再细也够不到，解法是外壳开探针孔，尽早问用户（`library-rules.md` §16）
- **库检索规则** → `references/library-rules.md`
  - 关键词带厂商型号前缀；`search` 的立创编号在顶层 `supplierId`，`getByLcscIds` 在 `otherProperty["Supplier Part"]`
  - **`getGeometry` 第二参数是库 UUID**（`footprint.libraryUuid`），误传器件 UUID 返回 `undefined` 不报错
  - `search` 冷启动抛 `DOCUMENT_NOT_READY`，须重试；`getByLcscIds` 不依赖就绪
  - **贴片库搜索参数名是 `q`**（`search?q=C165948`），不是 `keyword`；多关键词是「或」，不能批量查
  - **有无货只看「加入购物车」是否可点**；有货页也有「我要邮寄」按钮
  - 详情页连续开约 6 页触发滑块，不绕过，改走搜索页；脚本裸抓拿到的是验证页，判定不可复现
  - **规格书推荐型号必须对手册核电流/电压**；拓扑要和压差匹配（5V 驱动 3V LED 用线性恒流）
- **命令行事实** → `references/cli-facts.md`
  - stdout 最后一行是 JSON 信封；`--class-name` 用类型名（`LIB_Footprint`），代码用 callPath（`eda.lib_Footprint`）
  - 大段源码走 `--code-file`；`--args` 传 JSON 对象
- **主控引脚约束** → `references/mcu-pin-rules.md`
  - ESP32-S3：USB D−/D+ 固定 IO19/IO20；禁用 IO9–14（Flash）、IO35–37（PSRAM）；保留 IO0/EN
- **键位设计规则** → `references/keymap-rules.md`
  - 功能清单去重数物理键，通常多于需求键数；按频率分档，方向键 FN+8/2/4/6
  - FN 与 Esc 必须是物理键；FN 层键不能再叠 FN，冲突须挪位置或改长按
- **设计任务执行规程** → `references/design-procedure.md`
  - doctor → session list → 向用户确认工程信息 → 才动手
  - 九步流程：工程创建 → 原理图 → 选型 → 原理图布线 → PCB → 导入变更 → PCB 布局布线 → DRC 清零 → 导出 Gerber/BOM/坐标文件
  - 每颗料有立创编号且贴片库有货；关键命令后查 `ok` 与磁盘产物；完成后固定格式汇报
- **PCB 规则** → `references/pcb-rules.md`、`references/mechanical-rules.md` §4–8
  - 器件 `rotation` **逆时针**（实测）；`modify` 后必须重新 get 才读到新值
  - **焊盘包围盒 ≠ 本体**：用 `lib_Footprint.getGeometry(fp.uuid, 'project')` 取 bodyBBox；ESP32 天线端以封装源码 3D 外框为准（规格书 pin layout 曾读反）
  - **板框用 `pcb_PrimitivePolyline.create('', 11, …)`**；`pcb_PrimitiveLine.create` 只接受信号层，传 11 抛 `reading 'primitiveId'`（接口限制，别试参数）
  - NPTH = `pcb_PrimitivePad.create(12, '', …, ['ROUND',d], …, metallization=false, 0)`；回读 `Metallization===false`
  - **库 MX 封装自带 3 个多层铜圆 FILL（无孔、位置不对应固定脚）**，DRC 标为「Slot Region」；二极管避开 y=−7.62 行
  - 补孔幂等要按上次报告的 id 删（`--prev-report`），只按目标位置删会在改布局后剩 144 个
  - DRC 返回嵌套树，用 `pcb_drc.py` 摊平；`errData.position` 不是绝对坐标，靠 `obj1Suffix` 定位
  - **PCB 截图前必须 `lceda-pro activate`**：窗口在后台时画布不重绘，`zoomToBoardOutline` 返回 true 但截到旧帧（md5 不变）
- **PCB 布线规则** → `references/pcb-rules.md` §9–11（§11 四层板：层 id 15/16、USB-C 内层汇合、显式铺线）
- **布局 DFM 规范**（板边/间距/USB-C 朝向/轴体占位/天线切割/**孔缘到线 0.35、孔缘到板边 1.18**，每条带来源）→ `references/pcb-rules.md` §12；布局改完**先跑 `preview_layout.py` 看图**再写 EDA
- **封装源码级核对与修正**（DRC 报板框↔器件外形、`e11` 后缀子图元、`getDocumentSource`/`updateDocumentSource`、**已放置器件要 `importChanges(force)` 同步且必须重开会话才看到**、封装内 vs 独立 NPTH 按 id 区分、封装修正后同步 coppers 数据、headless 截图不重绘改用叠加图）→ `references/pcb-rules.md` §14；**库 bodyBBox 与厂商规格矛盾时以厂商规格为准并读源码找原因**
- **布线层规划**（显式铺线 / 按组分配层 / 横线避开换层过孔 y / 独立复核器）→ `references/pcb-rules.md` §13；布线完**先跑 `preview_route.py`（复核 5 项 + 分层图）**，退出码 0 再写入 EDA
  - **自检和复核器不能共用被检者的几何函数**：`pcb_route._pad_shape` 的 POLYGON 偏移公式错了 14 个版本，`self_check` 与 A* 共用它所以一直是 0，只有复核器用自己的 `_pad_rect` 才抓到「过孔压 USB-C 通孔脚」
  - **焊盘包围盒要先把器件旋回 rot=0 再算**：`pads_bbox` 曾直接用 rot=90 的读数坐标，R5/R6 的最小中心距算成 172mil（真实 84），两颗电阻被多外推 27mil（`test_layout_cc.py`、`test_pad_shape.py` 固化）
  - **路点表不会自动失效**：挪走器件后旧路点仍生效，CC 线绕 1000mil 折回——每次挪器件后 grep 路点表并逐条复核
  - **EDA 拒绝零长度 Line**（`reading 'primitiveId'`），核对按「端点被覆盖」算会放过 → 生成端必须滤
  - **写入与核对**：`apply_pcb_route.py` 是全量重建（先删板上「网络 ∈ 规划集」的 Line/Via + `KW_` 覆铜），回读按**距离配对**不按段数（EDA 会原生并段：写 523 段板上 514 段）；布局只 modify 器件时用 `apply_pcb_layout.py`，然后重跑布线再 apply_route
  - **真 DRC 两条都要看**：No Connection 清零 **且** 实质违规 0；`tail | echo $?` 拿的是 tail 的退出码，要真退出码就重定向到文件
  - **工程 DRC 规则模板 ≠ 工艺极限**（默认过孔 0.3/0.5，嘉立创工艺 0.2/0.45）：布线前先 `set_drc_rules.py` 切工艺值，否则细间距扇出无解；**规则随文档存进 `PCB1.epcb2` 的 `RULE_TEMPLATE` 记录**（新会话读回仍是 0.2/0.45；只改规则不写别的，文档不标脏、要等下一次保存才落盘——所以改完规则后要用 `read` 读回数值确认，判定成功看数值不看名字）；规则 API 的 5 条坑见 §6.1
  - **嘉立创 EDA 自带 JRouter 自动布线引擎，但 CLI 不暴露执行入口**：`doc api` 能查到 `IPCB_AutoRouteEngineConfig` 等配置类型，脚本只能 `getAutoRouteJsonFileForJRouter` 导出 / `importAutoRouteJsonFile` 导入；要引擎跑得在 GUI 点
  - 覆铜类是 `pcb_PrimitivePour`（`CopperArea`/`SolidifyRegion` 不存在）；`net` 不能空串；`rebuildAllCopperRegions()` 耗时单独调
  - MX 封装 3 个多层铜圆相对轴心在 y=−300 一行（`data/footprint_coppers.json`），K 线要绕、ROW 横线 ≤ −430
  - 串联电阻朝向由两侧信号来向决定（R2/R3 USB 串阻 rot=270，R5/R6 CC 下拉 rot=90）
  - 细间距焊盘（J1 19.7 / LCD 27.6）在 10mil 栅格上只有 1 格通道：**解析扇出** + 焊盘中心强制放行 + 膨胀按「到矩形距离」精确算
  - USB-C 同名脚（A6/B6、A7/B7）中间隔异网脚：T 型汇合，汇合高度离焊盘 ≥80；**DN/DP 两对必须异层**（A7 竖线必穿 DP 横线）
  - 过孔净空要单独登记（外径/2+CLEAR），只查走线 passable 会漏；路点失败不要无路点重试
  - 「问题 0」≠ 几何合法：`compress()` 过孔坐标曾漏乘 PITCH，靠 `self_check` 抓出
  - 布局断言和 DRC 都要过：断言放过了 J1 焊盘「不出板边」，DRC 抓到板框间距 10.4 < 11.8mil
- **工程创建规则** → `references/project-rules.md`
  - **同一 .eprj3 已在用户窗口打开时，新会话（headless/可见都一样）加载 PCB 文档永不就绪**（`waitForDocumentReady` 超时、`getAll()` 返回 null）——根因是工程锁。
    做法：复制工程到临时目录开会话（headless 即可）写入并验证，用户确认后再替换正式工程；读写前先 `openDocument → waitForDocumentReady` 断言 ready
  - **刚 open 的会话工程配置还没加载完**：头几秒 `getAllPcbsInfo()` 返回空数组（实测 4–10s 后才有），直接判「工程里没有 PCB」是误报。`ensure_pcb_active.py` 已内置等待（返回 `waitedMs`），新会话第一步统一走它
  - `createProject` 只负责落盘，**骨架在重新 `open --path` 时由编辑器补建**；不要手动 createSchematic/createPcb
  - `createProject` 无目录参数，落在客户端 `APP_PROJECT_DIR`（本机 `D:/OneDrive/Desktop/00.dianzi`）
- **原理图规则** → `references/schematic-rules.md`
  - 放置用「库名 + 器件名」；放后必读回，读回的 `pins[].x/y` 已是绝对坐标
  - **拉线方向用符号几何的 `side`**，不能用引脚相对锚点的方位猜（USB-C 16 脚全在左侧，锚点法会把 GND/VBUS 短接）
  - **引线长度只在同一轴线局部竞争**：`min(10, 同 y 或同 x 上最近邻引脚间距/2)`；重叠导线会被编辑器并组，`addNetLabel` 报「网络名冲突」
  - `getAll()` **不传参数**才返回全部，传 `{}` 返回 0 条
  - 引脚图元无网络名、`sch_Net.getAllNets` 为空 → 接线正确性用几何法（`verify_sch.py`）
  - **DRC 必须跑，且要跑对**：`check(strict, ui, verbose)` 是位置参数，先 `waitForAllDocsConsistent`；之前传对象拿到的 `false` 是无效结果
  - **几何校验 + DRC 都过才算完成**：几何校验查不出「整颗器件漏进网表」（C5、R2/R3、BCR401U 的 VS 脚都是 DRC `CHECKFLOATPIN` 抓出来的）
  - **`update` 会把器件变空壳**（返回 ok 但 uuid 清空）→ 不要用它移动，删了重放
  - 网络表要有完备性断言（每个非 NC 引脚必须在网表中）；NC 脚不接地、CE 脚不漏接、受电设备 CC 要下拉
  - **网表里的引脚号要用 IO 名核对**：模块物理脚序 ≠ IO 序号（S3 的 IO17 是脚 10、IO18 是脚 11）。几何校验只查「网表指定的脚上有没有线」，脚号本身错了它照样通过——COL5 曾接到 IO18，只有 DRC 报「IO17 悬空」才暴露。`check_netlist.py --io-map 引脚分配表.json`
  - **DRC 豁免必须整条全命中才放行**：DRC 把 22 个悬空脚打包成一条，旧逻辑「命中一个就整条放」会把真漏接一起掩盖。豁免清单版本化（`悬空豁免_P1.json`），网表阶段和 DRC 阶段用同一份
  - **豁免表写「悬空」的脚，网表里必须真悬空**（接 GND 不算）：`check_matrix.py --floating`。事故：J1 B7/B6 写「悬空」实际已接 USB_DN/DP，豁免表是 DRC 门禁输入，照错表重建只剩一对差分（G3-08）
  - **矩阵扫描约定是硬件↔固件接口，必须在引脚分配表 `_scan` 显式声明 `drive` / `read` / `drive_level` / `read_pull` 四项**，缺一即判不通过：`check_matrix.py --scan`（G3-09）。**方向与电平是两个独立维度，只验一个不算通过**——`low-active`=驱动侧是汇、`high-active`=驱动侧是源，`pull-up`=读取侧是源、`pull-down`=读取侧是汇，**源侧必须是阳极侧、汇侧必须是阴极侧**。事故①：区块标题写「ROW 扫描 / COL 回读」而阴极在行线侧 → 照标题写固件 24 键全失效。事故②（2026-12-12，第 57 号教训）：`ECR-003` §1.2 枚举表 **4/4 登记反**，旧脚本只验方向、电平字段从未进入判定、selftest 还把错误约定固化为正例 → 「检查通过」的设计 24 键全读不到。**网络名 `Kxy` 是 Key 节点接阳极，不是阴极 K**（`library-rules.md` §13）
  - **门禁脚本的退出码必须守约**：0 通过 / 1 发现问题 / 2 调用或解析错误。读盘失败、JSON 非法、结构不符、报告写盘失败一律 **2**，不能抛异常变成 1——1 的语义是「设计有问题」，混淆会让门禁把「文件没读到」误判成「设计有问题」。参数组合校验要**先于读盘**
  - **极性/朝向类判断四端对齐**（厂家手册 PINNING / 库符号源码 / 库封装渲染图 / PCB 读回），封装坐标与渲染图矛盾时不下结论、先找厂家手册（`library-rules.md` §13）
  - 一页多于 ~10 颗就分区：`zone_layout.py` 做包围盒 / 标题带 / 区块间距三条断言；锚点落 10 栅格
  - **Source API 不带样式，装饰要用旧图元 API 且单独跑**：`sch_SourcePrimitiveRectangle.add` 建的矩形 `color/fillColor` 为 null 且渲染不可见；旧图元 API 建的标题/边框与 Source 写入同脚本会被画布重建丢弃。顺序：rebuild → wire → `decorate_sch.py`
  - 重建脚本必须清自己建的**全部**图元（导线、器件、标题、边框）：第一版不清标题，每重建一次叠一层，5 轮后糊成一团渲染里完全看不见
- **脚本自测与反向变异纪律**（2026-12-10 #52 独立 agent 不知情审查沉淀）
  - **selftest 全绿 ≠ 脚本对**：11 个 `--selftest` 全部通过，仍放走 S-01/S-05/S-06/S-07/S-08 五个严重缺陷。根因两条：① selftest 只覆盖纯函数层，`main()` 的拼装/打印/报告写入/退出码整层零测试；② 用例构造了被测代码不可能产生的输入形态（JS 与 Python 判据互相矛盾，两侧各自全绿）
  - **抽 `main()` 逻辑成纯函数后必须扫残留旧变量**：`verify_sch.py` 只替换了部分打印行，漏两行引用旧局部变量 → `main()` 引用 5 个从未定义的变量 → 任何运行都 `NameError`、`--out` 报告永远写不出。**stale 断言清单必须含裸变量名**，只查 `len(x)` / `a, b = ...` 会漏掉裸引用（`scan_undefined.py` 做 AST 扫描兜底）
  - **纯函数用例测不到 `main()` 里的调用**：删掉 `main()` 里的调用后纯函数用例照绿（MRD2/MRD13/MR8 三处漏网）→ 每个跨层改动都要补 `main()` 层用例
  - **变异预期方向必须先推演**：变异产生漏报还是误报，决定它该让哪条用例红。方向判反表现为假「漏网」（MDC6/MP3 首版）
  - **等价变异直接删**：`json.JSONDecodeError` 是 `ValueError` 子类；删掉某检查后第二道防线仍拦 → 行为一字不变，留记录说明为何不配
  - **变异没触发先怀疑变异构造**：锚点只替换 `if` 前半段 → `elif` 支悬空 → 语法错 → selftest 崩溃 → 表现为「无汇总行」的假漏网；变异后必须 `compile()`（JS 用 `node --check` 包装体）
  - **JS 变异不能写 `pass;`**：那是未定义标识符抛 `ReferenceError`，被外层 try/catch 吞掉后反而给屏障字段赋了错误字符串。用 `void 0;`
  - **substring 断言陷阱**：查的子串必须是报文里真实存在的片段（查 `"短路"` 而报文是「冗余，非短路」；查 `"不会"` 而报文是「该页会完全不被读回」）
  - **用例名必须与实际测的一致**：名字说测 dup 实际测 extra = 声称测到的没测到
  - **计数判据用多重集**：`got < want` → missing、`got > want` → dup。去重计数会在「两条相同文本」时误判（②电源与③主控的 note 都是「无」时装饰完全正确却判失败，卡住流程）
  - **归属判据要过滤**：文字清理有 `isMine` 三层判据，矩形清理却全删 → 用户自建矩形被静默删除且无报告，数量恰好抵消时计数仍「对得上」。补 `isMineRect`（按颜色）
  - **kind 按内容推断**：按下标奇偶推断 kind 在条目数不固定时必然错位（说明文字变标题样式），而回读校验只比内容与条数照样全绿
  - **双向一致性**：`--page` ⊆ 清单页只查一个方向 → 给了 2 份清单只写 1 页时检查通过、只读 1 页而 exit 0
  - **EDA 返回 key 少于请求**：只遍历 `res.items()` 做 `__err` 检查 → 请求 3 颗读回 1 颗时 `bad` 为空、exit 0。必须补记未返回的 key
- **机械件封装规则** → `references/mechanical-rules.md`
- **外壳设计规则** → `references/enclosure-rules.md`
  - **规划（纯几何）与建模（FreeCAD）分离**：建模脚本不含尺寸决定，每个数字从 `enclosure_plan.json` 读；规划脚本断言 + 变异自检，`--selftest` exit 0 才能用
  - **壁顶 = 让位坑底，不是板底**（曾整圈重叠 2350 mm³）；顶盖厚由**坑内最高件**定（SOD-123 1.5 > 0805 1.0）
  - **「有这个特征」≠「特征是对的」**：5 根螺柱都在、几何合法、overlap 0，但 2 根底孔是实心的，S1–S10 没一条查孔。孔/槽/开口必须有「应为空」的探针；柱+桥+筋融合后**统一重钻底孔**
  - **「禁区里有」≠「特征是对的」**：v1 的 forbid 有键帽/屏窗/USB/高件坑，唯独没有 PCB 本体 → 右 3 柱在板投影里选点、全部贯穿 PCB，规划 21 断言 + 建模 S1–S11 全绿。forbid 管「怎么选」，P1/P2 管「选出来对不对」，不能是同一个函数
  - **自检探针不能只查「plan 说应该在的地方」**：S12 首版逐柱探柱∩板，变异往 base 里塞一根板上的柱不报。对**整体**量（`base.common(board_box) == 0`），逐项数字只作诊断
  - **板固定要三个方向都有**：板托托底（z−）、顶盖压条压顶（z+）、底壳刚性侧挡块框 x/y。压条 ≥ 2 条且至少两条**相邻**边（两条对边只限制一个方向）；侧挡块贴板面 = 板边 − fit，z 顶齐平坐实板顶不高出
  - **弹性件方案先跑可行性探针，再提方案**：B1 弹性挡块 σ 18 MPa 是用错轴算的（面内 I = t·w³/12 比 plan 用的面外 w·t³/12 大 14 倍），正确重算 σ 216 MPa、可行解 0；斜面切在端面对垂直按下的板不起作用；行程 = 悬伸 + 2×fit 不是卡合深度。**selftest 全绿 ≠ 物理可行**；探针要输出「可行解个数」，0 解不标推荐；空间不够换拓扑不换参数（§6c）
  - **探针按板边算位置时，变异必须改实体、探针盒要比 plan 盒大**：S14(b) 首版只改 plan 副本 → 实体没变不报；S14(d) 首版只量 plan 盒 → plan 外的延伸料抓不到 → 外扩 1.0；z 范围用特征自己的，别用「板顶 − 一点」凑出负高度恒 PASS（§6b）
  - **长中文内容不直接进 Edit 的 new_string**（12-08 §3b 重写 100 行后文件损坏成重复标题 + 乱码，工具仍返回成功）：先 Write 成片段文件，Read 回来确认，再用带命中次数断言的脚本按锚点拼接；写后 `grep -c` 乱码特征词 + `grep -n '^## '` 看结构
  - **板厚两个口径**：EDA 坐标系用板基 1.6；「坐实板顶」用实测总厚 1.694（含两面阻焊，嘉立创导出 STEP 的 z 范围）。混用会把压条间隙算大 0.094
  - **一个量只能从一个地方来；两个方向的错会互相掩盖**（§6d）：plan 的 `eda_to_case` 漏加地板厚，与登记值偏大 3.8 方向相反，v1→v3 三个版本 selftest 全绿；登记改准后板下实际只剩 2.0，用户要的预留丢了。`eda_to_case = floor_t + under_pcb − pcb_bottom`；「板下净空间 ≥ 需求」在 plan 层恒真，真断言下沉到建模层 S16 对实体量（地板顶 / 板托顶从实体扫出来）
  - **改准一个登记值时，重算「几何两端之差」**（顶部实体 − 底部实体），不要只看规划器给的净空数——规划器的数和登记值同源
  - **外壳坐标 = EDA + `outer.pcb_origin`**（§10b）：在 FreeCAD 切剖面/放探针前先写下数的坐标系；plan 里 `_case` 后缀才是外壳坐标。整装 `fitAll` 的图不算看过，切局部近景；看图怀疑「悬空/断开」先用数值探针确认（单实体数、bbox、逐层 common），切片边界会造成假象
  - **STL 文件大小相同 ≠ 几何相同**（§10c）：v3/v4 `KWB_Base.stl` 字节数相同而 z 上沿 9.10 vs 9.30；导出清单读三角面片算包围盒（`stl_bbox.py`）
  - **首件检验卡用脚本生成**（`enclosure_inspection_card.py`）：标称值手抄会抄错量纲；脚本从 plan/build_out/build_log/verify_step 读出并做跨产物一致性断言，产物不同版就拒写（变异 5/5：旧 plan、FAIL 的核对、旧 build_out、旧日志、stackup 改了没重跑 plan）
  - **制造文件导出后必须解包核对，且「导出成功」≠「核对完成」**（`export_fab.py`，`pcb-rules.md` §16）：数 zip 里的铜层文件、按魔数（`FF FE`）解 UTF-16 的 BOM/坐标、坐标行数 = 器件数；**BOM 是从板导出的，所以「BOM↔板」永远一致**，能抓错的只有「板↔计划」→ 报告 `ok` 必须把它并进去（selftest 抓到过漏并）；**EDA 写盘对同名文件静默覆盖**（此前记成「返回 false」是错的）→ 输出目录必须每次新建、已存在即拒跑；核对阶段抛错也要写报告（`check_error` + `ok=false`）；门禁各查各的嵌套键，不借全局 `ok`
  - **解析器要有真实样本的变异**：POLYGON 焊盘点列 `[x0,y0,"L",x1,y1,…]` 按 `[2::2]` 取到的是 y——x/y 整体对调，J1 焊盘被登记到板外，合成数据里没这种焊盘所以自检全绿
  - **建模与自检共用同一个「特征在哪」的函数**（`_rib_dirs`）；探针不要落在被测特征自己身上（从柱内起探，每条筋都报柱体的体积）
  - **恒真断言识别**：等式两边回溯到输入，同一输入即恒真（净空 ≥ 引脚、PCB 到内壁 = 留边、坑底 ≥ 最高件）——删掉改成规则，真实失效是「忘登记」
  - **变异先想因果**：写明期望哪条断言、哪个几何关系被破坏；没触发先怀疑变异构造。加断言必须同时加变异（Z2 一开始漏了）
  - **板框文件版本会悄悄出错**（误用 v4 板高 75.4 → 外壳宽 0.2 全错，脚本 0 报错）：`plan.inputs` 溯源 + W2 核对 `stackup.pcb.size_mm`；元数据不要塞进数据本体
- **3D 模型与渲染验收规则** → `references/pcb-rules.md` §14.10–14.14
  - **3D 模型偏移在器件属性 `3D Model Transform`（尺寸×3,旋转×3,平移×3，mil），不在封装源码里**。封装修正后它**不会**跟（`importChanges(force)` 也不刷），要单独同步 `fix_3d_model_offset.py`；`getState_Model3D()` 只给 uuid，没有偏移
  - **3D 预览截图可靠、2D 画布截图不可靠**。`shot_3d.py`：正俯视正交 + 用白框 15.63 mm 标定比例尺；`up` 必须与视线垂直、`scale` 越大越近、每次 `getCamera()` 回读——任一规则违反 `setCamera` **整体静默不生效**
  - **`--target` 从 `mx_axis.json` 的 `axis_mil` 读，不手抄**：拿错坐标系的数去拍，与证据图比出 115 万像素差，拍的根本不是那颗键
  - **代数自洽 ≠ 几何正确**：第一次把平移算反，与旧值只差 0.02 mm；`--verify` 只能证明「值 = 我给的」。**修正几何量之前先用夸张值（+3000 mil）做判别性实验标定坐标链，再精修；渲染验收是强制项**
  - **看图只认同会话、同相机、只改一个变量的图**；跨相机目测的位置结论无效（本次三次目测互相矛盾）
  - **像素层验收 `measure_3d_centering.py`**：不用阈值搜框（连败 3 次），沿过 target 的扫描线做 run-length，白框线 = 外侧板底 B、内侧非白；判别探针放「白框外沿 +1.5 mm、沿旧偏移方向」，且剖面须既有 X 又有 B（防恒真）。变异：修正前图 → FAIL；错 target 一个键距 → FAIL
  - **替换正式工程 = 检查→替换→重验**（§14.14）：替换前记录级语义 diff 逐条可解释；替换后对正式路径开全新会话重跑全链；读记录 JSON 先 `print(keys)`（猜键名造成过假阴性）
  - 朝下件（MX 引脚 1.7 / 固定脚 1.3 / 中心柱 0.9、PTH 引脚）必须登记 `below_pcb.items`，漏了底壳就矮，几何查不出；**登记值要有来源**（推荐型号必读手册：MX 中心柱曾登记 5.5，实测 0.9，偏大 3.8 把 plan 算式 bug 掩盖了三个版本）
  - FreeCAD：视图切换有动画（`saveImage` 抓中间帧）→ `updateGui`+`sleep`+`fitAll`；细节用**截面切片**放临时文档拍，相机手动定位不可靠；`execute_code` 异常时 stdout 被吞 → 日志 `say()` 同步落盘
  - **库里有封装 ≠ 能装实物**。`getGeometry` 只返回焊盘，不返回非金属化孔；要数孔，不能只看器件名里有「MX」
  - 5 针 MX 轴要在库封装上补 3 个 NPTH：中心 Ø4.0、两固定脚 Ø1.7
  - **MX 轴的两根引脚不关于轴心对称**。键帽中心 = 中心定位孔，不是焊盘原点；19.05 mm 栅格对齐的是轴心

## 3. 脚本用法

所有脚本自动定位 `lceda-pro`（可用环境变量 `LCEDA_PRO` 覆盖），自动开关会话。

```bash
S=skills/keyboard-wish/scripts

# 环境检查
python $S/eda_cli.py doctor

# ⓪ 新建 eprj3 工程骨架（两阶段：创建落盘 → 重新打开校验）
python $S/create_project.py 会计键盘-v1 --description "验证工程"

# ① 校验键位文件（键数、行列、FN 层引用、FN 键约束）
python $S/layout_check.py examples/keyboard/keymap.json --expect-keys 24 --expect-rows 4 --expect-cols 6

# 查接口签名（④–⑦ 步用）
python $S/doc_api.py --search DRC                          # 关键字找类
python $S/doc_api.py --class-name PCB_Drc --method-name check   # 单方法详情

# ② 按型号检索（返回编号、封装名、三类 UUID）
python $S/find_part.py ZJY169T --limit 5
python $S/find_part.py C9900183751          # 已知立创编号则精确查询

# ②b 贴片库存核实：浏览器打开 jlc-smt.com/lcsc/search?q=<编号> 或 detail/<编号>.html，
#     把可见 DOM 快照存成文件后解析；--selftest 用三份真实样本回归（有货/无货/验证页）
python $S/smt_stock.py --snapshot dom_C2892570.txt
python $S/smt_stock.py --selftest

# ③ 封装焊盘核对（期望值来自规格书，单位 mm）
python $S/footprint_check.py <封装UUID> <封装库UUID> --expect pads=12,pitch=0.7,pad_w=0.5,pad_l=4.0

# ③b 5 针 MX 轴封装机械核对（输入 getGeometry 的返回；缺孔时打印要补的孔）
python $S/mx5pin_check.py examples/keyboard/evidence/轴体_封装几何_SW-TH_MX1A-11NW.json
python $S/mx5pin_check.py --selftest

# ④ 原理图（会话须 --headless false 打开 .eprj3；S=会话 ID，身份三段取自放置清单/网表）
#   顺序铁律：Source 写入（放器件/拉线）全部做完并落稳 → 再用旧图元 API 装饰（标题/边框）。
#   同一脚本里混用，Source 写入触发的画布重建会把旧图元 API 建的图元整体丢弃（即时读数 ok，结束后为 0）。
#   1) 网表自检：唯一性 + 完备性 + CC 下拉 + 【IO 名核对】。在放任何器件之前跑，拦网表本身的错。
#      豁免清单与 IO 表都是版本化文件，不要每次手敲 --allow-float-ref
python $S/check_netlist.py examples/keyboard/网表_P1_v1.json --geometry 符号几何_P1.json \
    --allow-float-from examples/keyboard/悬空豁免_P1.json --io-map examples/keyboard/引脚分配表.json
#   2) 分区规划（包围盒 / 标题带 / 区块间距 三条断言）→ 重建（清导线+器件，按清单重放）
#      ⚠ 第 43 个缺陷：0805 阻容引脚 rel_y=0，锚点 y 必须在 10 栅格，否则 DRC 报 NETOBJECTONGRID。
#        zone_plan() 里手调的 y（间距 36、706/712/666…）是根因；同列间距统一 40（>=36 文字框下限）。
#        J1 保持 (90,705)：引脚 rel_y 是 5 的奇数倍，实测不报。改 y 后必须实跑文字框断言。
#      ⚠ 第 44 个缺陷：G3-12 的网标文字框检查按页跑 build，跨页引线不当同页比对（§13.11）。
python $S/zone_layout.py --geometry 符号几何_P1.json --placement-meta 放置清单_P1.json --out 放置清单_P1.json --titles-out 区块标题_P1.json
python $S/rebuild_sch.py --session $S --placement 放置清单_P1.json --out examples/keyboard/evidence/重建_P1_返回.json
#   3) 读回器件与引脚绝对坐标；导出符号几何（side 是拉线方向的权威依据）
python $S/read_sch.py --session $S --designators-from examples/keyboard/放置清单_P1.json --out 器件读回_P1.json
python $S/symbol_geometry.py --session $S --placement examples/keyboard/放置清单_P1.json --out 符号几何_P1.json
#   4) 布线：先 dry-run（含重叠断言），再实跑
python $S/wire_sch.py 器件读回_P1.json 符号几何_P1.json examples/keyboard/网表_P1_v1.json --session $S --dry-run
python $S/wire_sch.py 器件读回_P1.json 符号几何_P1.json examples/keyboard/网表_P1_v1.json --session $S
#   5) 装饰：区块标题 + 虚线边框（旧图元 API，必须在 Source 写入之后单独跑；幂等，先清后建，带回读核对）
python $S/decorate_sch.py --session $S --titles 区块标题_P1.json --placement 放置清单_P1.json --out examples/keyboard/evidence/装饰_P1_返回.json
#   6) 几何校验：读编辑器实际导线，逐引脚对照网表
python $S/verify_sch.py examples/keyboard/网表_P1_v1.json --session $S --out examples/keyboard/布线校验_P1.json
#   7) DRC（官方 SCH_Drc，先等画布落稳）。豁免语义：一条违规【所有】目标都在清单内才放行
python $S/sch_drc.py --netlist examples/keyboard/网表_P1_v1.json --session $S --allow-float-from examples/keyboard/悬空豁免_P1.json --out examples/keyboard/evidence/DRC_P1.json
#   8) 渲染留档（整页 + 局部放大各一张；整页看分区，局部看可读性）
python $S/render_sch.py --netlist examples/keyboard/网表_P1_v1.json --session $S --out examples/keyboard/evidence/原理图_P1.png
python $S/render_sch.py --netlist examples/keyboard/网表_P1_v1.json --session $S --out 局部.png --min-x 20 --min-y 620 --max-x 440 --max-y 815 --width 1600
# 完成标准：check_netlist + verify_sch + sch_drc 三者都 exit 0，且渲染图上区块边框、标题、器件、标号互不遮挡

# ④b 多页原理图（2026-12-09 #48 起支持；单页命令见 ④，一字未改）
#   ⚠ 三条铁律，违反任何一条都会「返回成功而图面错」：
#   ① 图元读接口【没有可靠页参数】（Wire/Attribute/Text/Rectangle.getAll 取当前激活页，
#      sch_Drc.check 作用于当前激活原理图）→ 脚本内部逐页 ensure_sch_active，不靠一次全读；
#   ② wire_sch 的网表必须【按页拆分后】再喂。喂整份网表时自检 0 问题、返回成功，
#      但别的页的引线全画到本页（实测 48 颗矩阵件 96 根引线画到 P1）→ 用 --page-of 守卫拦；
#   ③ 跨页网络靠【同名网标自动并网】，所以两页都有同一 net 名是正常的，不是重复。
#   拆分集中在一处（sch_pages.py），八个脚本只调用，不各自重写。
#   ⚠ 第 44 个缺陷：zone_layout 的 wire_sch.build 自检【必须按页跑】。旧实现把两页 comps
#     合并成一份喂 build，于是「引线穿过它网络引脚连接点」把跨页引线当同页比对 → 假阳性
#     （实测 SW02.1(P2) 压在 C6.1(P1) 上报短路，按页跑 0 问题；标签坐标 187/187 相同，
#     属纯假阳性，不需要重放）。修法 build_labels_by_page 复用 sch_pages.split_nets。
#   ⚠ 变异构造第三条：rc 是【聚合】信号，`rc == 1` 分不清哪条判据生效，是恒真式弱断言。
#     断言某条判据生效必须核它自己的报文（详见 schematic-rules §13.11）。
python $S/sch_pages.py --selftest                      # 37 条 + 反向变异 MP1–MP17
python $S/create_sch_page.py --session $S --schematic Schematic1 --name P2    # 幂等：目标原理图内已有同名页则不建不改，只回读 uuid
python $S/create_sch_page.py --selftest                 # 10 条 + MC1–MC2
node $S/js/create_sch_page_selftest.js                  # 12 条 + MC3–MC4（JS 侧判据用 JS 自己测）
#   ⚠ 幂等判据含【该页所属原理图】：同名页在别张原理图里不算命中（M-15）
#   ⚠ 回读页名与 --name 大小写不同 → rc 1（ensure_sch_active 是敏感比较，L-07）
#   ⚠ --tries 必须 >= 1（<1 直接 rc 2；旧行为被 JS 的 `|| 3` 兜底成 3 次，L-06）

#   1) 按页拆分：先自检（位号唯一 / 每颗恰属一页 / 器件与区块同页 / 网表引用的器件都在某页）
python $S/sch_pages.py --placement 放置清单_P1.json 放置清单_P2.json \
    --netlist examples/keyboard/网表_v1.json --out examples/keyboard/evidence/分页.json \
    --netlist-out-dir examples/keyboard/网表_按页        # 产出 网表_P1.json / 网表_P2.json
#   2) 重建：多份清单按给定顺序逐页重建；成功判据含【按位号读回】（拦静默改名）
python $S/rebuild_sch.py --session $S --placement 放置清单_P1.json 放置清单_P2.json --out examples/keyboard/evidence/重建_返回.json
python $S/rebuild_sch.py --selftest                    # 36 条 + MR1–MR14；JS 侧 12 条
#   3) 读回：多份清单按位号合并；跨页位号重复直接 rc 2（否则合并后互相覆盖）
python $S/read_sch.py --session $S --designators-from 放置清单_P1.json 放置清单_P2.json --out 器件读回_全.json
python $S/read_sch.py --selftest                       # 26 条 + MRD1–MRD16
#   4) 布线：每页一份网表 + 每页带 --page-of（sch_pages --out 的产物；裸 {位号: 页名} 也认）
#      ⚠ --page-of 认不出格式时 rc 2（不猜），不要为了绕过而省掉它——省掉就退化成弱检查
python $S/wire_sch.py 器件读回_P1.json 符号几何_P1.json 网表_按页/网表_P1.json --session $S --page-of examples/keyboard/evidence/分页.json --dry-run
python $S/wire_sch.py 器件读回_P1.json 符号几何_P1.json 网表_按页/网表_P1.json --session $S --page-of examples/keyboard/evidence/分页.json
python $S/wire_sch.py --selftest                       # 27 条 + MW1–MW11
#   5) 装饰：三份参数份数必须一致（zip 会静默截短，少给一份 esch2 会让落盘判据失效）
python $S/decorate_sch.py --session $S --titles 区块标题_P1.json 区块标题_P2.json \
    --placement 放置清单_P1.json 放置清单_P2.json --esch2 P1.esch2 P2.esch2 --out examples/keyboard/evidence/装饰_返回.json
python $S/decorate_sch.py --selftest                   # 15 条
python $S/decorate_sch.py --selftest2                  # 20 条 + MDC1–MDC16 / MJS1–MJS11
#   6) 几何校验：每网络导线数【只比本页】（跨页网络两页各有一份）
python $S/verify_sch.py 网表_按页/网表_P1.json 网表_按页/网表_P2.json --session $S --out examples/keyboard/布线校验.json
python $S/verify_sch.py --selftest                     # 22 条 + MV1–MV10
#   7) DRC：逐页跑后汇总；豁免语义不变（整条违规全部目标都在清单内才放行）
#      ⚠ 第 48 个缺陷：sch_Drc.check 查的是【全工程】（原第 42 个缺陷「恒查第一页」已证伪——探针没在 P2 上造违规，无区分力）。
#        覆盖判据 = DRC 执行前本页在会话里读回的 part 数 == --expect-parts 显式预期（预期来自读回，不抄网表）；
#        多页不给预期 / 读回 0 -> drc_uncovered_pages 非空 -> rc 1。门禁 G3-15 核该字段为空 + 两页 drc_covered/pass。
#      ⚠ 第 49 个缺陷：布尔门禁是全工程值，按页过滤后不得否决干净页（只有过滤前原始数组为空且 gate False 才否决）。
#        --expect-parts 的预期值取 ensure_sch_active 刚返回的 parts（驱动里已断言过），不手抄 21/48。
python $S/sch_drc.py --netlist 网表_按页/网表_P1.json 网表_按页/网表_P2.json --session $S \
    --allow-float-from examples/keyboard/悬空豁免_P1.json \
    --expect-parts P1=21 --expect-parts P2=48 --out examples/keyboard/evidence/DRC_多页.json
python $S/sch_drc.py --selftest                        # 57 条（含 D69 main() 端到端：门禁 False + 他页已豁免 warn）
#   8) 渲染：多页时输出名自动插 _<页名>（原理图_P1.png / 原理图_P2.png），页名重复直接 rc 2
python $S/render_sch.py --netlist 网表_按页/网表_P1.json 网表_按页/网表_P2.json --session $S --out examples/keyboard/evidence/原理图.png
python $S/render_sch.py --selftest                     # 8 条 + MRN1–MRN3（未受本轮影响）
#   9) 文字锚点：多份 comps 按位号合并（同位号内容冲突 rc 2）
python $S/attr_text_offsets.py --session $S --page P1 P2 --comps 器件读回_P1.json 器件读回_P2.json --out 位号锚点.json
python $S/attr_text_offsets.py --selftest               # 15 条 + MAT6–MAT7（含 M-21 份数核对）
python $S/zone_layout.py --selftest                  # 33 条 + MZ1–MZ5 / MD44-1～5（第 43/44 个缺陷）
#   ⚠ check_sch_identity --comps 只收一份：多页须先用 read_sch --designators-from（多份清单）
#     产出【合并读回】再喂；单喂 P1 会误报「缺 48 颗」（矩阵在 P2）。
#   ⚠ getNetlist('Protel2') 是文本（网络段 + 位号-脚号），getNetlist('JLCEDA') 是 JSON
#     （components[].pins，无顶层 nets）——字段集合不同，不能当同一份数据解析。
# 完成标准：sch_pages 自检 0 问题 + 两页 verify_sch / sch_drc 都 exit 0
#           + getNetlist('Protel2') 里跨页网络引脚数 = 两页之和（同名网标确实并网）

# ⑦ 导出制造文件（Gerber / BOM / 坐标文件；--out 必须是不存在的新目录——EDA 写盘对同名文件静默覆盖）
#   退出码 0 全部核对通过 / 1 导出成功但有核对项不过（报告已写 ok=false）/ 2 导出失败
python $S/export_fab.py --project <正式工程目录> --plan examples/keyboard/bom_v1.json --out examples/keyboard/fab
python $S/export_fab.py --selftest                       # 24 组变异：Gerber 层数/板框/钻孔、BOM↔板↔计划、坐标行数、假 EDA 端到端
# 产物：KWB_Gerber（zip，无扩展名）/ KWB_BOM.csv（UTF-16）/ KWB_PickAndPlace.csv（UTF-16，EDA 原本不给扩展名）+ export_report.json
# 核对：zip 成员数铜层 = 4 + 板框 + 钻孔；BOM 行数 = 板上料号数 且 板↔计划（bom_check）；坐标行数 = 器件数
# 完成标准：exit 0；exit 1 时看 bom_issues——BOM 与板永远一致（BOM 从板来），能抓的只有「板≠计划」
```

退出码约定：`0` 通过；`1` 核对不符或未检索到；`2` 调用失败（含库条目不存在）。

## 4. 证据留档

每跑一步，把**命令、原始返回、结论**写进 `examples/<项目>/过程记录.md`，并 `commit + push`。这是评审复核的依据。

## 5. 测试案例

见仓库 `tests/` 目录，每个案例含 `运行命令.md`（安装步骤、运行命令、预期结果）：

| 编号 | 案例 | 验证内容 |
|---|---|---|
| T1 | 会计键盘设计（需求书 v0.6） | 端到端：选型 → 原理图 → PCB → DRC 清零 → 导出 |
| T2 | 555 呼吸灯板 | 跨品类验证 Skill 通用性 |
| T3 | 需求变更 | 在 T1 工程上改一项需求，已有设计保留 |

## 6. 已知限制

- CLI 不支持 SPICE 仿真、PCB 电磁/热仿真、3D 光追输出
- 库接口不含库存；库存须在贴片库页面核实（`search?q=` 通道），库存以「可购买」列为准，且是实时快照
- 贴片库详情页/类目页有滑块验证，不绕过；因此库存核实仍需浏览器，无法全自动脚本化
- 库与贴片库均不含器件手册参数（电流上限、拓扑、压差），选型必须另行读原厂手册；本 Skill **不会自动读手册**——只能用 `basis` 字段（G2-06）强制「人读过并记下出处」，读得对不对仍靠评审。这是已知的能力边界，不要宣称 Skill 能替代 datasheet 核对
- 原厂数据表常**不含孔位图**（MX2A 数据表 5 页无图）；孔位须另找来源并交叉验证，首件实物试插
- 原理图网表仍需人工复核；CLI 会话里 `sch_Net.getAllNets` 返回空，接线正确性靠几何校验 + DRC 两条腿
- 后台 CLI 会话 `getCurrentRenderedAreaImage()` 返回 `{}`，截图留档用 `sch_Document.renderRegion`（`render_sch.py`）
- 分区标题/边框用旧图元 API（`sch_PrimitiveText/Rectangle.create`），须在 Source 写入之后单独跑（`decorate_sch.py`），不能和 `rebuild_sch` 混在一个脚本
- 原理图仍有可读性瑕疵：器件自身的属性文字（电阻值、引脚名）会压在符号或引线上，这是符号库的属性位置决定的，本 Skill 暂无脚本调整
- `place_parts.js` 放置清单目前是手写坐标（锚点无自动布局）；相邻两脚器件锚点间距须 ≥ 60，否则引脚交叉
