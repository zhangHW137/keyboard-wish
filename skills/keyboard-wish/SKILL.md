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

## 1. 工作流程

```
需求 → ①需求解析 → ②选型查库 → ③规格书核对 → ④原理图 → ⑤PCB → ⑥DRC → ⑦导出 → ⑧引脚表
```

| 步骤 | 做什么 | 用什么 | 产出 |
|---|---|---|---|
| ⓪ 工程创建 | 新建 `.eprj3` 骨架（Board / Schematic / Page / PCB） | `scripts/create_project.py` | 工程 UUID 与各文档 UUID |
| ① 需求解析 | 把自然语言拆成结构化需求书（键数、主控、屏幕、连接方式、保留引脚）；由功能清单推导键位（数键 → 分档 → 装填） | `references/requirements-template.md`、`references/keymap-rules.md`、`scripts/layout_check.py` | `需求书_vN.md` + `keymap.json`，含验收项 |
| ② 选型查库 | 按厂商型号前缀检索，记录立创编号与 UUID | `scripts/find_part.py` | 候选表（编号、名称、封装、UUID） |
| ②b 贴片库存核实 | **EDA 库 ≠ 贴片库**，每颗料两库分别查。贴片库用搜索页 `search?q=<编号>`，唯一判据是「加入购物车」是否可点；无货的料换编号或列「用户自购」 | 浏览器（宽窗口）+ `scripts/smt_stock.py --snapshot` | 两库 BOM 表 |
| ③ 规格书核对 | 读原厂规格书，核对封装焊盘与引脚定义 | `scripts/footprint_check.py` | 核对记录（通过/不符） |
| ③b 机械核对 | 机械件（轴体、连接器）除焊盘外还要核对**定位孔、固定脚孔**。库里的 MX 轴封装普遍只有 2 个引脚孔，5 针轴插不进去 | `scripts/mx5pin_check.py`、`data/mx_switch_5pin_holes.json` | 缺孔清单（坐标、孔径、NPTH） |
| ④ 原理图 | 分区规划（包围盒断言）→ 放置 → 读回引脚 → 取 side → 短引线 + 网络标号 → 几何校验 → **DRC** → 渲染留档 | `zone_layout.py`、`js/rebuild_sch.js`、`read_sch.py`、`symbol_geometry.py`、`wire_sch.py`、`verify_sch.py`、`sch_drc.py`、`js/render_sch.js` | 分区原理图页 + 校验报告 + DRC 报告 + PNG |
| ⑤ PCB | 布局、布线、覆铜、丝印；补机械孔 | 同上 | PCB 页 |
| ⑥ DRC | 运行设计规则检查，错误清零 | `pcb_Drc.check(true, false, true)` 返回违规项 | DRC 报告 |
| ⑦ 导出 | Gerber、BOM | `doc api --search export` | 制造文件 |
| ⑧ 引脚表 | 从工程读取实际网表，生成引脚分配表 | （待开发） | `引脚分配表.md` |

**当前实现进度**：①②②b③③b④ 已有脚本并实测通过（④ 在会计键盘 64 颗 / 169 引脚上通过）；⑤–⑧ 待开发，见 `references/status.md`。
## 2. 必读规则（踩过坑总结）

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
- **工程创建规则** → `references/project-rules.md`
  - **无头会话不加载工程**，涉工程脚本一律 `--headless false`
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
  - 一页多于 ~10 颗就分区：`zone_layout.py` 做包围盒断言，标题放区块外侧；锚点落 10 栅格
- **机械件封装规则** → `references/mechanical-rules.md`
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
#   1) 放置器件：args = {projectId, schematicName, pageName, items:[{libraryUuid, name, symbolUuid, x, y, designator}]}
lceda-pro invoke --session $S --code-file skills/keyboard-wish/scripts/js/place_parts.js --args "$(cat 放置清单_P1.json)"
#   2) 读回器件与引脚绝对坐标（pins[].x/y 已是图纸坐标）
python $S/read_sch.py --session $S --designators-from examples/keyboard/放置清单_P1.json --out 器件读回_P1.json
#   3) 导出符号几何（side 是拉线方向的权威依据）
python $S/symbol_geometry.py --session $S --placement examples/keyboard/放置清单_P1.json --out 符号几何_P1.json
#   3b) 网表自检（唯一性 + 完备性 + CC 下拉；比 DRC 早一步拦住漏接）
python $S/check_netlist.py examples/keyboard/网表_P1_v1.json --geometry 符号几何_P1.json --allow-float U2.4 --allow-float-ref "U1:9,10,12"
#   4) 布线：先 dry-run（含重叠断言），再实跑
python $S/wire_sch.py 器件读回_P1.json 符号几何_P1.json examples/keyboard/网表_P1_v1.json --session $S --dry-run
python $S/wire_sch.py 器件读回_P1.json 符号几何_P1.json examples/keyboard/网表_P1_v1.json --session $S
#   5) 校验：读编辑器实际导线，逐引脚对照网表（几何法）
python $S/verify_sch.py examples/keyboard/网表_P1_v1.json --session $S --out examples/keyboard/布线校验_P1.json
#   6) DRC（官方 SCH_Drc，先等画布落稳；--allow 豁免预期悬空的未用 GPIO）
python $S/sch_drc.py --netlist examples/keyboard/网表_P1_v1.json --session $S --out examples/keyboard/evidence/DRC_P1.json --allow "CHECKFLOATPIN:U1.9,U1.10"
#   7) 渲染留档（不依赖屏幕）
python $S/render_sch.py --netlist examples/keyboard/网表_P1_v1.json --session $S --out examples/keyboard/evidence/原理图_P1.png

# ④ 分区重排（当布局要改、或有器件被 update 变空壳时）：规划 → 重建 → 从 2) 起重跑
python $S/zone_layout.py --geometry 符号几何_P1.json --placement-meta 放置清单_P1.json --out 放置清单_P1.json --titles-out 区块标题_P1.json
python $S/rebuild_sch.py --session $S --placement 放置清单_P1.json --titles 区块标题_P1.json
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
- 库与贴片库均不含器件手册参数（电流上限、拓扑、压差），选型必须另行读原厂手册；本 Skill 暂无自动读手册的脚本
- 原厂数据表常**不含孔位图**（MX2A 数据表 5 页无图）；孔位须另找来源并交叉验证，首件实物试插
- 原理图网表仍需人工复核；CLI 会话里 `sch_Net.getAllNets` 返回空，接线正确性靠几何校验 + DRC 两条腿
- 后台 CLI 会话 `getCurrentRenderedAreaImage()` 返回 `{}`，截图留档用 `sch_Document.renderRegion`（`render_sch.py`）
- 分区目前只画标题文字，不画区块边框矩形；区块边界在 `放置清单.json` 的 `zones[].bbox` 里
- `place_parts.js` 放置清单目前是手写坐标（锚点无自动布局）；相邻两脚器件锚点间距须 ≥ 60，否则引脚交叉
