# PCB 阶段规则（嘉立创EDA专业版 CLI 4.1.126 实测，2026-12-05）

> 会计键盘 P1（64 颗 / 51 网络）第 ⑤ 步布局实测总结。每条都是踩过的坑，不是推测。
> 顺序：`read_pcb.py` → `mx_axis.py` → `pcb_layout.py` → `apply_pcb_layout.py` → `mx_axis.py`（重算）→ `add_mx_holes.py` → `pcb_drc.py` → `render_pcb.py`

## 1. 打开 PCB 与导入变更

```js
const tabId = await eda.dmt_EditorControl.openDocument(pcbUuid);     // dmt_Pcb.getAllPcbsInfo()[0].uuid
await eda.dmt_EditorControl.waitForDocumentReady(tabId, 30000);      // 位置参数，不是对象
await eda.pcb_Document.importChanges(undefined, true);               // force=true 跳弹窗并等完成
```

## 2. 坐标与旋转

- 画布单位 mil；原点 = 板左下；y 向上。
- 器件 `rotation` 为**逆时针**（实测：R6 pad1 (−39.4,0) rot=90 后到 (0,−39.4)）。`pcb_layout.py` 启动时自检。
- `modify(id, {x, y, rotation})` 后**必须重新 get** 才读到新值。
- 器件对象上的 `pads[]` 只是引用；几何用 `pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id)`。
- pad 对象：`x,y` 绝对 mil；`pad` = `["RECT",w,h,r] | ["OVAL",w,h] | ["ELLIPSE",w,h] | ["POLYGON",[顶点绝对坐标…]]`；`hole` = `null | ["ROUND",d] | ["SLOT",w,h]`；`metallization`；`layer`（1 顶 / 2 底 / 12 多层）。

## 3. 封装本体轮廓（不能靠焊盘包围盒）

焊盘包围盒 ≠ 本体：ESP32 模块本体 25.5mm，焊盘只占 17.8mm；屏幕屏体在焊盘上方 27mm。
```js
const fp = c.getState_Footprint();                   // {libraryUuid, uuid, name}
const g = await eda.lib_Footprint.getGeometry(fp.uuid, 'project');   // 'project' 可用；fp.libraryUuid 返回 undefined
// g.bodyBBox / g.fullBBox（mil，相对封装原点）/ g.pads
const src = await eda.lib_Footprint.getDocumentSource(fp.uuid, 'project');  // 逐行 JSON，能看 FILL/POLY/ATTR
```
已固化的本体数据：`data/footprint_bodies.json`（J1/U1/SW00/U2/U3/D00/R1/C1/LCD1）。换封装版本须重取。

## 4. 板框：用 Polyline，不用 Line

`pcb_PrimitiveLine.create` **只在信号层（1/2）能用**；传 11（板框）或 3（丝印）抛 `Cannot read properties of undefined (reading 'primitiveId')`——这是接口限制，不是 net/lock 参数问题，别去试。官方 CLI 指南 `step10_pcb.js` 的做法：
```js
const poly = eda.pcb_MathPolygon.createPolygon([0,0,'L', W,0, W,H, 0,H, 0,0]);
await eda.pcb_PrimitivePolyline.create('', 11, poly, 10, false);
```
层 id：1 顶层 / 2 底层 / 3 顶层丝印 / 11 板框 / 12 多层 / 47 孔层 / 48 器件外形。

## 5. NPTH（非金属化孔）

```js
await eda.pcb_PrimitivePad.create(12, '', x, y, 0, ['ELLIPSE', d, d], '', ['ROUND', d], 0, 0, 0, /*metallization*/false, 0);
```
回读 `getState_Metallization() === false`。系统库不能改，所以 MX 5 针的 3 个孔用这种方式逐键放（72 个）。

## 6. DRC

- `pcb_Drc.check(true, false, true)` 返回**嵌套树**（`{name, list:[{name, list:[…]}]}`），要递归到 `errData` 才是叶子。
- 叶子字段：`errorType / errorObjType / obj1Suffix / obj2Suffix / minDistance / clearance`。用 `pcb_drc.py` 摊平汇总。
- `errData.position` 是内部单位，**不要当绝对坐标**；靠 `obj1Suffix`（如 `D00_2`、`J1_A5`）定位。
- 「Slot Region」可能是封装里的多层铜圆 FILL（见 `mechanical-rules.md` §6），不一定是槽孔。
- 默认规则：板框到 SMD 焊盘 ≥ 11.8mil；焊盘到焊盘 ≥ 6mil（数值从 DRC 返回的 `clearance` 读）。
- 没走线时必有大量 `No Connection`，布局阶段只看其他类型；走线完必须全部清零。

### 6.1 设计规则模板 ≠ 工艺极限（2026-12-07，J1 扇出「无解」的真根因）
- 工程 PCB 从建板起一直挂 **`JLCPCB Capability(Two Layers Board)`** 规则模板（viaSize 孔 0.3 / 外径 0.5mm）。代码注释里把这两个数当成「工艺极限」，于是 0.8mm 间距 USB-C 扇出被判死结、花了两轮去穷举几何。
- 嘉立创官方《制造工艺要求》（jlc.com/portal/q7i35541.html，2026-12-07 查证）：四/六层板最小机械过孔 **内径 0.2mm / 外径 0.45mm（0.40 为极限值不采用）**；孔边-孔边 ≥0.254mm；四/六层最小线宽线隙 0.09mm。
- JLCPCB 设计指南补充（推荐非强制）：4 层用 3.0–3.5mil 加价 20%；6mil 间距 + 8mil 线不加价；建议良率目标线宽 5–6mil、过孔 0.3/0.6。
- **硬件工程师的做法：先回到工艺参数，再怀疑几何**。把模板值改到工艺值（`set_drc_rules.py`）后，同一几何立刻可行。
- 规则配置 API 实测坑（EDA 4.1.126，细节见 `set_drc_rules.py` docstring）：
  1. 改 `.epcb2` 里 `RULE_TEMPLATE` 的名字**只改名字不改数值**；
  2. `overwriteCurrentRuleConfiguration` 对系统配置（名以 `JLCPCB Capability` 开头）**静默返回 false**——先原样 overwrite 一次派生「自定义配置」副本，之后才能改；
  3. `saveRuleConfiguration` 配置名含 `/ ( )` → 静默 false，用 ASCII + 连字符；
  4. 手动置 `viaSize.isSetDefault=false` → overwrite 静默失败，该字段是 EDA 内部标记不要碰；
  5. 生效后 `currentName` 显示「自定义配置」（不保留来源名），rename 对派生副本返回 false → **判定成功看读回数值，不看名字**。EDA 存单精度（0.2 → 0.1999996），比较容差 1e-4mm。
- **规则配置存在 `.epcb2` 里**：`RULE_TEMPLATE` 记录的 `name` 由 `JLCPCB Capability(Two Layers Board)` 变为 `自定义配置`（2026-12-07 用「改规则前备份 vs 工作副本」对比证实；`Panel1.epan2` 仅 269 字节、md5 全程不变，不是它）。
  只改规则不写别的图元时文档**不标脏**，关会话后磁盘文件不变（曾据此误判「不落盘」）——改完规则紧接着写入（布线/摆件）才会一起保存。**新会话务必 `set_drc_rules.py` 幂等跑一次并读回数值**，它是判定规则是否生效的唯一依据。
- `Multiple Layers` 与 `Two Layers` 模板只差 12 项（过孔 min、线宽），**无安全间距放松**。

## 7. 截图（PCB 没有 renderRegion）

- 原理图有 `sch_Document.renderRegion`，PCB 只有 `dmt_EditorControl.getCurrentRenderedAreaImage(tabId)`（Blob），要求可视窗口（`--headless false`）。
- **窗口在后台时画布不重绘**：`zoomToBoardOutline` / `navigateToRegion` 都返回 true，但截到旧帧（器件还在导入前的位置）。必须先 `lceda-pro activate` 把窗口拉到前台，再等 1.5s。
- 判断是否新帧：连续两次文件 md5 相同就是没重绘。
- **2026-12-06 更正：局部放大截图（`--region`）在有头会话上同样不可靠，OS 截屏也抓不到 GPU 画布。**「看图」改用 §14.7 的三种替代：`render_pcb.py --footprint`（库封装渲染图）、`check_pcb_source.py`（离线断言）、`preview_layout.py --comps`（板级叠加）。
- `getAllOpenedDocuments` 不存在；tabId 用 `openDocument(pcbUuid)` 的返回值。
- `getPrimitivesInRegion` 返回的 Component X/Y 是另一套比例，不要拿来和 modify 坐标比。
- `pcb_PrimitiveXxx.get(id)` 对不存在的 id 也返回对象（`getState_PrimitiveId()` 才是真值），判存在要比 id。

## 8. 规划脚本与写入脚本分开

- `pcb_layout.py`：只算不写，输出 `pcb_place.json`，带 7 条断言（见 `mechanical-rules.md` §7）。**断言没过，`apply_pcb_layout.py` 拒绝写入**。
- `apply_pcb_layout.py`：画板框（幂等：按 layer=11 删旧）+ 64 颗 modify + 回读核对 (x,y,rot)。`--dry-run` 只核对。
- 每次改布局都要重跑：layout → apply → read_pcb → mx_axis → add_mx_holes（带 `--prev-report`）→ pcb_drc → render。

## 9. 布线图元 API（`doc api` 实读，2026-12-05）

```js
// 走线：layer 只收信号层 1/2；与已有图元相交处会被原生分割（200 条可能得 202 段）→ 写入后核对用几何不用段数
await eda.pcb_PrimitiveLine.create(net, layer, x1, y1, x2, y2, lineWidth?, primitiveLock?);
// 过孔：viaType VIA=0/BLIND=1/SUTURE=2；约束 diameter > holeDiameter > 0；参数非法抛 SYS_ApiError 且不留半成品
await eda.pcb_PrimitiveVia.create(net, x, y, holeDiameter, diameter, viaType?, blindViaName?, solderMaskExpansion?, primitiveLock?);
// 覆铜：net 不能传空串；pourFillMethod '45grid'|'90grid'|'solid'；返回值以画布实际为准
const poly = eda.pcb_MathPolygon.createPolygon([x0,y0,'L', …, x0,y0]);
await eda.pcb_PrimitivePour.create(net, layer, poly, '45grid', preserveSilos, pourName, priority, lineWidth, lock);
await eda.pcb_PrimitivePour.rebuildAllCopperRegions();     // since v4.1.103，耗时，单独调用；单个 rebuildCopperRegion 可能报内部错误要 catch
// 禁布区：ruleType [2,5] = 禁止元件 + 禁止布线（天线净空区用这个）
await eda.pcb_PrimitiveRegion.create(12, poly, [2,5], '天线禁布区', 10, false);
// 实心填充：fillMode SOLID=0；Polyline/Region/Fill 都有 convertToPour
await eda.pcb_PrimitiveFill.create(layer, poly, net, 0, lineWidth, lock);
```
- 类名首字母大写；`PCB_PrimitiveCopperArea` / `PCB_PrimitiveSolidifyRegion` 不存在，搜 `Pour`。
- 【已废，2026-12-06】MX 封装 `SW-TH_MX1A-11NW` 曾自带 3 个多层铜圆 FILL（相对假轴心 y=−300 一行），已用 `fix_mx_footprint.py` 从工程库封装删除并改为 3 个 NPTH pad（§14）。`data/footprint_coppers.json` 的 SW circles 现为空（旧坐标在 `circles_fixed_footprint`）。未修正的封装仍带铜圆——`pcb_layout.py` 会按 comps 里 SW 是否含 NPTH 判断并报数据不一致。
- 串联电阻朝向由「两侧信号从哪边来」决定：rot=90 时 R0805 pad1 在下 pad2 在上。R2/R3（USB 串阻）USB 在上、MCU 在下 → **rot=270**；R5/R6（CC 下拉）pad1 CC 在下 → rot=90。

## 10. 两层栅格 A* 布线器 `pcb_route.py`——能力边界（实测，会计键盘 64 颗 / 51 网络）

**定位**：①布线前可行性预检与通道规划 ②拓扑/路点知识库（`_waypoints` 表，每条都有实测原因）③几何自检器 `self_check`（线-线/线-焊盘/过孔-铜/板边，可复用于任何布线结果）。

**结果**：最好 49/51 连通；几何自检 15 条违规全是 2.2–5.8mil（目标 6）的栅格量化级；断的两根（3V3→LCD、REXT）在电源区。证据 `examples/keyboard/evidence/05b_route/`。

**为什么不能 100%**（30+ 种顺序/参数/路点组合验证）：U1 周围 3 条 500mil 走廊内 20 根跨区线交叉换向（LCD 脚 x 比 U1 顶 pin 整体偏左且顺序相反；J1 的 DN/DP 同名脚互相夹住；U1 右侧 pin2/3/4 三根叠层进线），单顺序贪心 A* 必然「修 A 断 B」，需要 rip-up & reroute 或改布局。

**关于 JRouter 自动布线引擎的 CLI 入口（2026-12-06 修正）**：
- 早先结论「CLI 只能导出/导入、没有触发方法」**已过时**。`doc api --class-name PCB_Document --method-name autoRouting` 实读（4.1.126）：`PCB_Document.autoRouting(props)`（ADD since v3.2.150 / v4.1.66，阻塞到结束、**900 秒硬上限**、超时几何丢弃）与 `PCB_Document.startAutoRouting(props)`（ADD since **v4.1.79**，作业模型：立即返回 `jobId`，用 `getAutoJobStatus` 轮询，`cancelAutoJob` 取消，`getAutoJobLog` 读日志）。
- 官方文档对 CLI 的建议：**不要用阻塞版，用 `startAutoRouting` + `optimization: EPCB_AutoRoutingOptimization.ULTRA_FAST` + `engineConfig`**（`layers:[{id,dir}]`、`classes:[{name,nets,width,priority}]`，单位 mil）。极速引擎不接受 `RoutingNets/cornerStyle/layers/ignoreNets`，范围由 `engineConfig.classes/skipNets` 控制。
- 前置条件：目标 PCB 必须**已打开并激活**（否则 `DOCUMENT_NOT_ACTIVE` 或卡在 fan-out）。几何只在作业 `completed` 时提交。
- **状态：文档已核实，尚未在本工程实测。** 实测前不得宣称「可用」；实测后把结果（布通率、是否违反 §12 规则、与自研 A* 的对照）补到这里。Skill 内布线仍以「自研规划器 + Line/Via/Pour 写入 + 真 DRC」为主路径。

**踩过的坑（每条都改了代码）**：
- 焊盘膨胀 INFLATE 用 20 → J1（19.7）/LCD（27.6）细间距焊盘被邻脚膨胀区整个盖住出不去。精确值 11 + 量化余量 = 12.5，并且矩形按「格点到矩形距离」算不按包围盒。
- 焊盘中心格点必须强制对本网络放行（邻脚膨胀区会盖住它）。
- J1 的 A6/B6、A7/B7 同名脚中间隔着异网脚，直连会横穿 → **T 型汇合**：各脚往下到汇合高度再横连，汇合点作为唯一代表进 Prim。汇合高度离焊盘 ≥80mil（40 时落在过孔禁布区）。DN/DP 两对的汇合**必须异层**（A7 竖线必穿 DP 横线，顶层几何必然）：DN 底层 y=3012、DP 顶层 y=2992。TH 脚（VBUS/GND）不做 T 型，直连即可。
- 细间距器件必须**解析扇出**（`_fanout`）：焊盘中心沿 exit_dir 直线走到膨胀区外，A* 从扇出点开始；否则 10mil 栅格上 LCD 12 脚只有 1 格宽通道。
- 每个焊盘的允许出线方向 `_exit_dirs`（U1 右侧 'R'/左侧 'L'/顶部 'U'；LCD/J1 'UD'），否则 ROW0 会跑到 U1 底部走廊和 COL 抢道。
- 过孔净空要单独登记 `via_occ`（过孔外径/2+CLEAR），只查走线 passable 会漏：实测过孔-走线 2.5mil。
- 路点失败后**不要**无路点重试（USB_DP 曾绕过路点偷走顶层把 CC2/VBUS 封死）。
- 5mil 栅格 → 172 万格，A* 横跨全板扩展爆上限；J1 细间距用 T 型汇合解决，与栅格无关。
- 「一层横一层竖」代价（WRONG_WAY）无效：未连通 2→9。层只能按区段用路点定。
- 布线顺序规律：**越依赖换层/路点的越先布**（LCD 区 7 根 → J1 主干 → 电源 → COL0 → 其余总线 → 短线）。
- `compress()` 过孔坐标曾漏乘 PITCH，过孔全落板左下角——几何自检抓出来的。**「问题 0」≠ 几何合法**。

## 11. 四层板：层 API、USB-C 16pin 内层汇合、U1 右侧「显式铺线」（实测，2026-12-05/06）

### 11.1 层 API（`doc api` 实读）
- `eda.pcb_Layer.getTheNumberOfCopperLayers()` / `setTheNumberOfCopperLayers(2|4|6…32)` → bool；实测 `{"before":2,"ok":true,"after":4}`。
- **层 id 约定：Top=1、Bottom=2、Inner1=15、Inner2=16**。`getAllLayers()` 列出全部 34 个 SIGNAL 类型（含未启用的）——写入 Line/Via/Pour 时内层用 15/16，不要用 3/4。
- `IPCB_StackupLayer` 字段：layerId/layerName/layerType/kind(copper|dielectric|other)/material/thickness/permittivity/lossTangent/isKeepIsland/zIndex。

### 11.2 为什么要 4 层：USB-C 16pin 同名脚两层几何死结
pad 间距 19.7、缝 7.9；DN 两脚 (B7/A7) 夹 DP 的 A6，DP 两脚 (A6/B6) 夹 DN 的 A7。过孔 Ø20 + 间距 6 → 中心距 ≥26 > 19.7 → 同高度放不下两个过孔；两层板哪对走顶层汇合都穿另一对竖线（两层 51/51 时自检 11 条 -2.7 真短路）。
**解**：DN 汇合横线走 IN2、DP 走 IN1，两对过孔高度错开。

**过孔尺寸——定稿（用户决定 2026-12-07，取代 12-05/06 的 Ø18/孔 8 + 9mil 方案）**：
- J1 四个 SMD 信号脚**全竖出**（焊盘中心 → 正下方过孔），J1 局部过孔 **外径 0.45mm / 孔 0.2mm**（mil 17.72/7.87，由 mm 精确换算不手抄），扇出段 **8mil**；其余全板过孔 0.6/0.3mm、10mil 线。
- 几何：DN 竖 40（过孔 y = pad 下沿 − 40）、DP 竖 70，相邻列过孔错开 30；汇合线高度取整到 10mil 栅格，过孔到汇合线之间用竖直微段补齐（落在过孔盘内）。
- 实算（`Temp/jlc_contest/j1_via_feasibility2.py`）：19.7 − 0.45mm/2 − 8/2 = **6.8 ≥ 6 ✓**；0.45/0.2 + 10mil → 5.8 ✗；0.6/0.3 + 10mil → 2.7 ✗（这就是「过孔必须横向偏出 → 落到 CC 脚下方」死结的真根因）。
- **CC1/CC2**（J1_A5→R5_1、J1_B5→R6_1）同样是 J1 区显式铺线：TOP 直落、8mil、不打孔，R5/R6 pad1 正对 CC 脚（`_cc_stub`）。
- 自检必须覆盖**全部异网两两关系**：线-线、过孔盘-线（不分层，盘是全层铜）、过孔-过孔（孔缘 + 异网盘）、**汇合线 ↔ 异网过孔盘**（手算两次漏掉这条，错开 15 → −0.26；错开 20 → 4.74，因汇合线取整上移 1.4）。变异测试 `test_j1_fanout_smallvia.py` 9 项。
- 历史（已废弃，只留结论）：12-06 的「三斜一直 + Ø18/孔 8 + 9mil」方案被小过孔方案取代；几何草稿 `j1_fanout_geom.py` 已删。

**USB-C 扇出规范核查（2026-12-07，用户曾选「换 A/B 同名脚相邻型封装」，核实后不成立）**：
- 用 CLI `lib_Footprint.getDocumentSource(footprintUuid, libraryUuid)` 读 C165948 封装源码（单位 0.01mm），实际焊盘排列 `B8|A5|B7|A6|A7|B6|A8|B5`——**DP/DN 交错是 USB-IF 触点物理排列**，库里另 5 个 16P 封装同排列。**不存在「同名脚相邻」的 16P 封装**。
- 「只接 A6/A7 单取向」**不合规**：USB-IF 要求插座端 A6/B6、A7/B7 必须短接（插头端只有 A6/A7），否则反插不通。终端用户产品不能降级。

### 11.3 U1（ESP32-S3-WROOM 模块）本体下方顶层禁布（仅多层）
屏蔽罩下有元件，顶层走线会短路/干扰射频；内层有介质可以走。区域 = 焊盘列/行 ±40mil（由焊盘几何推算）。**两层板不能加**（本体下方是两层必经通道，实测 51→48）。
pad 59×59 的过孔禁布半径 30+16=46 → 过孔只能放 pad 外侧 ≥46 → U1 右侧一列过孔 x=6690，pitch 50 刚好放 10 个。

### 11.4 关键主干「显式铺线」，不要交给 A* 猜
路点只有「经过」约束：两点之间的层和路径仍自由。实测 IN1 是横向偏好层，COL0 横线两端路点在 IN2、中段走 IN1，在左端留一段 IN2 竖线占死别的 COL（48/51）；A* 到达某点前会斜插、过孔落在路点右上 60mil 处。
**做法**：横线+竖线由脚本直接生成并登记障碍，把主干端点作为该网络的「已连通代表点」注入 Prim（`reps_extra`，与 J1 tie 同机制），A* 只负责「键区端 → 代表点」。
会计键盘 U1 右侧 10 根的几何（反梯形，每根 1 个过孔、互不交叉）：
- COL_k (k=0..4 ↔ pin 4..8)：横线 IN2 y_h = 270-30k、竖线 IN2 x_k = 6720+20k、左端 x_l = 5520-30k；角点 (6690, pin_y) 打孔顶层 46mil 横进 pad。高 pin 横线更低 → 经过低 pin 竖线时它还没开始。
- COL5 (pin10)：最右轴体 SW35 正右方 y<360 全封 → 高架 BOT y=1040（避开 CC1 过孔 1160、LCD_SDA 过孔 1100）、竖线 x=6820（R 列 pad 右缘 6799、板边 6850-20）。
- 3V3/EN (pin2/3)、USB_DN/DP_MCU (pin13/14)：IN1 到 (6690, pin_y) 打孔（与 COL 的 IN2 异层）。
- 高度带硬约束：U1 pin40 GND (5955,300) 下缘 282 → y ≤ 270；ROW0/ROW1 过孔 (5880,360)/(5910,410)；D3x 焊盘上缘 140；MX 轴心多层铜圆 e9/e10 (轴心 ±225/-175, y-150, r33.5) 与 e11 (轴心 +25, y-300, r78.7) 全层禁布 → 内层横线左端 x ≥ 最右轴体 + 104。
- 引路路点（A* 到代表点前）：COL1–4 放 x_l-300，COL0 放 5360（最后布、从底部升，须在 COL4 横线左端左侧穿 y=150 且在 COL1–4 引路竖线右侧）。
- 4 层时 COL0 必须从 `LCD_FIRST` 移出（两层让它先占底部通道，4 层会占死别人的引路点）。

### 11.5 多层 A* 的参数
- `ALL_LAYERS` 全局；换层「任一层→任一层」代价 `VIA_COST × 跨层数`，内层之间再乘 `INNER_HOP=2`（否则 IN1↔IN2 抖动，一根线 5 个过孔）。
- `via_passable` 查全部层；SMD `[TOP]`，TH/NPTH/封装铜圆/过孔 `list(ALL_LAYERS)`。
- 路点膨胀带半宽 INFLATE=12.5 → 两条平行线中心距 ≥30 才不互占格点（20 实测互占）；过孔落点离异网线 ≥21。
- 自检出现**负值**= 真短路，每条都对应一个几何事实（焊盘/铜圆/过孔），先查数据再改，不要调参硬凑。

## 12. 布局 DFM 规范（嘉立创制造能力 + IPC-2221A / IPC-7351B；2026-12-06 用户反馈后建立）

**起因**：布局 v3 渲染图被用户一眼看出 4 个硬伤——① 最下一排轴体超出板框 ② USB-C 口朝板内 ③ 二极管压在轴体投影里 ④ 阻容挤成一团不好焊。根因全部在 `pcb_layout.py`：用「轴心 ±7.8mm」当轴体轮廓（真实封装轮廓 y 到 −15.55mm）、把「D 压自己那颗轴」写成豁免、J1 断言把「+y 信号脚侧」当成口部、阻容按 4mm 网格只保证了「不重叠」。
**总原则**：断言只能证明「你写了的东西」；**规则表 → 常量 → 断言**三件套缺一不可，且数值一律从数据/规范取，不心算。

### 12.1 规则表（「来源」列是依据；「取值」列是本 Skill 实际断言的值）

| # | 项目 | 制造/规范下限 | 本 Skill 取值 | 来源 |
|---|------|--------------|--------------|------|
| R1 | 元件本体距板边（锣边） | ≥1.5mm | **≥1.5mm** | IPC-2221A 4.1.2 |
| R2 | 走线/焊盘/过孔铜皮距板边 | ≥0.3mm（总览页写 0.2，从严） | **≥0.3mm** | 嘉立创《制造工艺要求》 |
| R3 | V-CUT 处铜距边 | ≥0.4mm | 不用 V-CUT | 同上 |
| R4 | 接插件/按键本体距板边 | ≥1.2mm | **≥1.2mm**（USB-C 口部按 R10 可伸出） | 行业 DFA |
| R5 | 贴片本体间距 0805↔0805 / 0603 | 0.25mm | **≥1.0mm**（可焊性，用户要求「好焊」） | JLC SMT 最小间距表（IPC-7351）；IPC-7351B 中密度 1.25mm |
| R6 | chip↔SOT / chip↔SOIC | 0.4 / 0.5mm | 含在 R5 的 1.0mm 内 | 同上 |
| R7 | 贴片 ↔ 插件（轴体焊盘） | ≥1.27mm（波峰焊场景另有 ≥4mm） | **≥1.27mm** | IPC-7351B / DFA |
| R8 | 元件与元件本体重叠 | 0（不允许） | **0**，**无豁免**（旧的「二极管压自己轴体」豁免已废） | — |
| R9 | 多层板过孔 | 内径 0.2 / 外径 0.45mm（极限 0.40） | J1 局部 Ø18/孔 8mil = 0.457/0.203 ✓；其余 Ø20/10mil | 嘉立创四层工艺 |
| R9a | **NPTH 孔缘到线/铜** | 「孔补偿 0.15mm 后距线 0.2mm 以上」→ 按孔缘算 **≥ 0.35mm** | `pcb_route.py` NPTH 障碍半径 + `NPTH_EXTRA`（=0.35mm−CLEAR=7.78mil，脚本算）；实测布局 v5 最小 0.385 ✓ | 嘉立创《生产制作工艺详解》一.5.a |
| R9b | PTH 孔缘到线 | 孔补偿 0.15 后距线 0.3 以上（过孔不补偿 → 0.3） | MX 焊盘环 0.35+6mil ✓；过孔环 6mil+6mil=0.30 极限，待真 DRC 判 | 同上 |
| R9c | 孔边到孔边 | NPTH 补偿后 0.2 / PTH 补偿后 0.45 / 过孔可略小 | 实测 v5 无 <1mm 的孔对 ✓ | 同上 |
| R9d | **孔缘到板边** | 嘉立创 DRC 实测 need **1.18mm**（Safe Spacing 板框↔NPTH） | `DFM_HOLE_TO_EDGE_MM=1.18`，断言 M；器件 bbox **不含 NPTH**，必须单独查孔缘 | 真 DRC 2026-12-06 |
| R9e | 线到板边 | 0.508mm（20mil） | `EDGE=20` | 嘉立创《生产制作工艺详解》一.3 |
| R10 | USB-C 母座朝向 | 口部朝板外，插头从板外插入；信号脚在板内 | **口部（本体 −y 侧）越过板顶 ≥0mm，信号脚列在板内 ≥1.5mm** | TYPE-C-31-M-12 规格（口部在本体 y −5.22 侧，信号脚在 +2.475） |
| R11 | 轴体（MX）PCB 占位 | **厂商规格本体 15.63mm 见方，以轴心为中心**（CHERRY MX 数据表 Width/Depth；KiCad 官方封装 F.Fab 同样轴心 ±6.35） | **`SW_BODY_MM=15.63` 以轴心为中心**（`_derive_key_origin`）；**库封装 `SW-TH_MX1A-11NW` 的方框/铜圆全部以「假轴心」(1.27,−7.62) 为中心画，偏真轴心 7.8mm——不可用于机械边距**（见 §12.2） | 真实 DRC 2026-12-06 推翻旧结论；`r5/sw_fp_source.json` |
| R12 | 多层线宽/线距 | 0.09/0.09mm | 信号 10mil、主干 20mil；J1 DP 竖线 9mil（>3.5mil ✓） | 嘉立创多层工艺 |
| R13 | 焊盘边到线边 | ≥0.1mm | 自检目标 6mil=0.152mm | 嘉立创 |
| R14 | 字符 | 高 ≥1mm、线宽 ≥0.1mm、距露铜焊盘 ≥0.15mm | 后续丝印工序断言 | 嘉立创 |
| R15 | 阻焊桥 | 焊盘间距 ≥0.10mm（1oz 彩色）/0.13（黑白） | J1 焊盘缝 7.9mil=0.20 ✓ | 嘉立创 |
| R16 | 有铜插件孔焊环 | 多层 ≥0.20mm（极限 0.15） | MX 焊盘 86.6mil/孔 59.1mil → 焊环 (86.6−59.1)/2=13.8mil=0.35mm ✓ | 嘉立创 |
| R17 | 孔边到孔边 | 过孔↔过孔 ≥0.2mm；插件孔↔插件孔 ≥0.45mm | MX 两孔边距：中心距 254mil、孔 59.1 → 194.9mil=4.95mm ✓ | 嘉立创 |
| R18 | 天线净空 | **乐鑫官方图数值**（`esp32s3-module-clearance.png`，2026-12-06 下载核对）：首选天线伸出板边、馈点贴板边；**不能伸出时：馈点贴板边（模组馈点侧缘距板边 Max 2、天线顶端距板边 Max 1），切掉天线【另一侧】Min 15mm 宽、天线【下方】6mm 深的底板**；模组不得放板中心四面挖空；净空区任何层无铜、无件；天线附近底板铺足地铜 + 密集地孔；外壳内天线各方向 ≥15mm | **板内 + 切割**（用户决定 2026-12-06）：U1 右缘距板右 1.0mm、天线顶端齐板底；切割区 x[139.7,154.7]×y[0,6]；断言 K | ESP32-S3 硬件设计指南「General Principles of PCB Layout for Modules」 |
| R19 | 去耦电容到电源脚 | 走线 ≤2mm | C1/C2/C3 对 U2、C4 对 U1 逐颗断言（待加） | 行业 DFA |
| R20 | 插拔件周围 | 3mm 内不放小 SMD | J1 左右 3mm 内无 0805 | 行业 DFA |

### 12.2 轴体占位：库封装画偏了 7.8mm（2026-12-06 真 DRC 推翻本节旧结论）
**旧结论（已废）**：「库 bodyBBox 相对轴心 x −6.66…+9.20、y −15.55…+0.31，下方 −15.55 包含引脚+固定脚区，布局一律用这个 bbox」。
**事实**（从工程库封装 `SW-TH_MX1A-11NW` 文档源码逐图元核对，`lib_Footprint.getDocumentSource`）：
- 方框 `POLY e5`（48 器件外形）与 `e6`（3 丝印）：x −282.09…332.09、y −457.09…157.09 mil → **边长 15.600mm 正方形，中心 (25,−150) mil = (0.635,−3.81)mm**。边长就是 Cherry 本体，但**中心不在轴心**：真轴心（两引脚圆交点，`mx_axis.py`）相对封装原点 (−25,+150) mil。
- 三个多层铜圆 `FILL e9/e10/e11`（12 层）：Ø1.70/Ø4.00/Ø1.70，圆心 (−175,−150)/(25,−150)/(225,−150) mil → 相对真轴心 **(−3.81,−7.62)/(+1.27,−7.62)/(+6.35,−7.62) mm**。直径与 KiCad 孔位（Ø4.0 中心、Ø1.7 两固定脚）一致、x 间距 5.08 吻合，但整组以「假轴心」(1.27,−7.62) 为中心——库作者把轴心放错了位置。
- 结论：**方框和铜圆共用同一个错误中心 (1.27,−7.62)**，相对真轴心偏 (+1.27,−7.62)。用它推「顶行离板顶 1.2」→ 轴心被推到离板顶 1.5mm、Ø4.0 中心孔超板顶 19.5mil（v1–v4 都建立在这个偏框上）。
- **布局一律用厂商规格 `SW_BODY_MM=15.63` 以轴心为中心**（`_derive_key_origin` 回读库框并报警「中心偏轴心」）。库 bodyBBox 只能当存在性/焊盘范围参考。
- **已解决（2026-12-06）**：工程库封装已修正（方框以轴心为中心 15.63、铜圆删除、3 个 NPTH pad 落在真孔位），`importChanges` 同步后真 DRC 实质违规 0。做法与坑见 §14.3–14.7。
- 教训：§12.2 旧版其实已经写下「15.6 见方以轴心为中心」，却因为库 bbox「看起来包含引脚区」而选择信库。**库 bodyBBox 与厂商规格矛盾时，以厂商规格为准，并去读封装源码找原因**——一个 15.6 正方形不可能同时是「轴体+引脚区」。

### 12.3 USB-C 16pin 母座（TYPE-C-31-M-12）朝向判定
从 `read_pcb` 的 pad 几何看：16 个信号脚 pad 中心在**相对原点 y = +2.475mm**，4 个外壳脚在 y = ±2.475，而 `bodyBBox` 是 y −5.221 ～ +2.789。**口部（插头进入的那一侧）在 −y**（本体比焊盘多出 1.85mm 的那段就是舌片/外壳前沿）。
- 正确：`rotation = 180` → 口部朝 +y（板顶）并越过板顶伸出板外；信号脚列在板内。
- 板顶边位置约束：口部可伸出，但**所有焊盘（含外壳 SLOT 孔）距板边 ≥0.3mm（R2）**，且**本体 ≥1.2mm 在板内（R4）**——由此得板顶 = 口部 y + 伸出量，伸出量按外壳/面板开孔定（本键盘暂取 1.0mm，可调）。
- 断言 F 改为：① `J1.rot == 180`；② 信号脚 pad 的 y 全部 < 板顶 − 0.3mm；③ 外壳 SLOT 孔的边缘 y < 板顶 − 0.3mm；④ 口部（rot 后 bbox 的 +y 边）≥ 板顶（伸出）。

### 12.4 布局断言清单（`pcb_layout.py`，退出码 1 = 有失败）
- **A 板框**：所有器件本体 bbox 在板框内；**A2**：距板边 ≥ R1（接插件/按键按 R4；J1 口部例外按 12.3）。
- **B 重叠**：任意两颗器件本体 bbox 不得相交，**无豁免**（ECR-004 2026-12-12 废除旧的 `diode↔switch` 豁免——MX 下壳离板仅 0.22/0.49 mm < 二极管高 1.45 mm）。
- **B2 间距**：SMD↔SMD ≥ R5；SMD↔轴体焊盘/外壳脚 ≥ R7；LCD/U1/接插件 ↔ 任意 ≥ 1.0mm。
- **C 栅格**：24 轴心在 19.05mm 栅格上。
- **D 板框上限**：≤ 239×86mm（需求 A6）。
- **E 天线净空区**无器件。
- **F USB-C**：按 12.3 四条。
- **G 屏在键区右方**、屏体不压电阻列。
- **H 完整性**：所有器件都有位置。
- **I 二极管↔轴体铜障碍**：每颗 D 焊盘矩形与本键真实铜障碍圆-矩间距 ≥ `DFM_D_TO_PAD_MM`=1.0，与其他键 ≥ `DFM_SMD_TO_TH_GAP_MM`=1.27。（旧版 v5/ECR-002 允许把 D 放在轴心上方「无铜投影」内，已被 2026-12-11 3D 实体量测证伪，见 §17。）
- **J 电源区网格**：`POWER_PLACE` 相邻间距 ≥ `POWER_GRID_MM`=5.0（用户决定）。
- **K 天线切割区**（R18）：切割区内无器件本体、无任何焊盘；U1 馈点侧缘距板边 ≤2、天线顶端距板边 ≤1。U1 的板边距不走 A2（IPC 1.5mm 不适用于贴边的天线段）。
- **L U1 右列出线通道**：旋转后 x 最大那列焊盘的右缘到板边 ≥ 1.06mm（6mil + 过孔半径 10 + 6mil + 板边 0.5）。教训：馈点贴边 1.0mm 时通道 0.63mm，右列 20 pin 无处打孔（四层 44/51）；用户决定改 `MCU_EDGE_GAP_MM`=1.69（官方 Max 2 ✓）。
- **M 孔缘到板边**（R9d，2026-12-06 新增）：每颗轴体的 3 个 NPTH（几何从 `--holes data/mx_switch_5pin_holes.json` 读）孔缘到板边 ≥ `DFM_HOLE_TO_EDGE_MM`=1.18。**器件 bbox 不含 NPTH**，A2 查不到孔——真 DRC 抓出顶排 6 个中心孔超板顶后补的。变异测试：本体误判 8mm → 固定脚孔出界 ✓；阈值提到 4.0 → 报 4 条 ✓；阈值 3.0 → 正确不报。**构造变异时注意**：键区原点从底边推导，只改板高不会让底排孔出界（第一、二轮变异因此「抓不到」是变异构造错，不是断言坏）。
- **O 二极管↔轴体塑料壳体净缝**（ECR-004，2026-12-12 修订）：每颗二极管焊盘框与**全板 24 颗**轴体塑料壳体（`SW_BODY_MM=15.63` 以轴心为中心）净缝 ≥ `DFM_D_TO_SW_BODY_MM`=0.30 mm，防止下壳压件（取代旧 ECR-002「中心 x 对齐轴心」断言）。
- **P 二极管↔任意轴体 NPTH 孔缘**（ECR-004 扩为全板）：每颗二极管焊盘框与全板任意轴体的全部 NPTH 孔缘圆-矩间距 ≥ `DFM_D_TO_NPTH_MM`=0.50 mm。
- **Q 二极管引脚朝向与 K 线无 NPTH 阻挡**（ECR-004 修订）：由 `comps` 实测焊盘经 `_rot()` 反推 `rot=0` 后按目标旋转角换算——① `K` 网脚（pad2）必须在 `ROW` 网脚（pad1）下方（抓 `rot=90°` 反转）；② `K` 脚→本键 `pad2` 直线段到本键全部 3 个 NPTH 孔缘净空 ≥ 0.35 mm（已扣线半宽 0.127 mm，抓 `rot=90°` 踩 fixA 孔）。`pcb_layout.py --selftest` 7/7 覆盖正例、正交变异 O/Q、横放/压 NPTH 及 I-017 两个历史干涉样本回归。

### 12.7 每加一条断言必须做变异测试
断言「全过」有两种可能：真没问题，或断言本身是坏的。本节建立当天连续抓到 3 条形同虚设的断言：
| 断言 | 坏在哪 | 怎么抓到的 |
|---|---|---|
| C 轴心栅格 | 查的是由 KX0/KY0 直接算出的 `axis_mil`，没查「写进 EDA 的原点」；`sw_axis` 漏除 MIL 让原点偏 25/150mil | 独立外部自检（原点+SW_AXIS 反推轴心）→ 加 C2 |
| I 二极管↔障碍 | 障碍表 mm/mil 混算，obstacles 飞到 y≈−3000 板外，D 与假障碍比较「全过」 | 打印 obstacles 发现 → 加 I0（障碍必须在板内且 = comps 推导） |
| L 右列通道 | 用「comps 里 x>原点」选右列，rot=180 后那列在左边，永远通过 | **变异测试**：把 gap 改回 1.0 看它报不报 → 不报 → 修 |

**做法**：`sed` 生成把常量改坏的临时副本跑一遍，对应断言必须报错；删临时副本。
```bash
sed 's/^MCU_EDGE_GAP_MM = 1.69 /MCU_EDGE_GAP_MM = 1.0  /' pcb_layout.py > /tmp/_mut.py && python /tmp/_mut.py ... | grep ✗
```
每条新断言提交前都要有这一行证据。

### 12.5 轴体障碍坐标（相对轴心，mm；由 `plan()` 从 comps + coppers 数据推导，勿手抄）
铜障碍只有两个引脚：pad2 (3.81, −2.54) r1.1 · pad1 (−2.54, −5.08) r1.1（旋转 0）。三个孔是 NPTH（中心 (0,0) Ø4.0、固定脚 (±5.08,0) Ø1.7），由 `npth_rel` / 断言 M / `pcb_route --holes`（+`NPTH_EXTRA`）管，**不在铜障碍表里**（封装修正后它们是 `met:false` 的 pad，遍历焊盘时要剔除，否则同一孔登记两遍）。
注意 `footprint_coppers.json` 的坐标是**相对封装原点**，换算到相对轴心要减 `SW_AXIS`（曾心算成 y −11.43，实际 −7.62）。

### 12.6 布局完成后先看图（`preview_layout.py`）
断言只能证明写了的规则。`preview_layout.py` 把规划 JSON 画成 SVG（轴体真实障碍黑、二极管红、天线段橙虚线、切割区红虚线、mm 刻度），可选 `--png`（Edge headless）。**布局改完先看这张图再写进 EDA**。
**写进 EDA 之后再画一次 `--comps <read_pcb 输出>`**：把 EDA 真实回读（器件原点 ×、焊盘 ▪、NPTH ○，青色）叠在规划上，与规划 (x,y,rot) 差 >1mil 的器件标 ⚠ 并在标题计数。headless 会话截图不重绘时（§14.7），这是唯一可信的「看图」。教训：封装修正后先用旧 place 画了一次叠加图——规划层的灰框/黑圆还是旧铜圆位置，图看着像对的，其实是两套数据叠在一起；**数据链（coppers → place）必须先同步再看图**。

## 13. 布线层规划与独立复核（布局 v4 四层 51/51 实测，2026-12-06）
布局 v4（模组贴板右边 1.69mm、LCD 左移 16mm、J1 口朝板顶）之后四层预检从 48/51 掉到 44/51，十三跑逐个补路点无解，最终靠下面 6 条规则到 51/51 / 自检 0 / 独立复核 0。

### 13.1 路点只能「经过」，关键主干必须显式铺线
A* 对路点只有「到达时在该层」的约束，两路点之间的路径与层仍自由。实测三种翻车：① 在两路点间斜插绕行，膨胀区盖住相邻网的路点（`格点被占 L15:LCD_SDA`）；② 比较「IN2 横走惩罚」vs「打孔到 IN1」后换层，与别的网撞车；③ 第一路点钉了层、终点没钉，终点落到别的层。
**做法**：横/竖段由脚本按读数直接生成并登记障碍（`_col_geom` / `_sig_geom` → `segs_fixed`），拐点格点对本网放行，两端焊盘 `merged`，`links` 直接登记；A* 只负责「键区端 → 代表点」。**显式铺线的坐标不要取整到栅格**（LCD 脚距 27.6，取整后变 20/30 交替，过孔↔邻脚竖线只剩 5mil）。

### 13.2 「改一组路点」必须全量重跑，看自检，不能只看本组
ROW/COL 的层分配依赖「先布的网占了哪些格点」。LCD 区任何路点改动都会连锁改变 ROW 的 A* 路径（实测把 ROW2/ROW3 挤到 IN1 与 COL 撞车，自检 5）。**规则：每组改动 → 全量跑 → 问题 0 且自检 0 → 与上一版比每个网的过孔数/长度不倒退**。

### 13.3 死结按「组」分配层，不逐根补
LCD 焊盘下方区域（v4：信号 5 根向右下到 U1，电源 3 根 LEDK/VBUS/3V3 向下进电源区）在顶层必然交叉，谁先布谁封死另一组。解 = 按组分配层：
| 组 | 网 | 层 | 几何 |
|---|---|---|---|
| 信号（左列） | SDA/SCL | **IN2** | TOP 竖下 → 过孔 → IN2 横到竖列（焊盘左侧）→ 竖到 U1 脚 y → 横到 (左列 x−60) → 过孔 → TOP 短横进 |
| 信号（顶排） | RST/CS/DC | **IN1** | 同上，横线在 pad **上方** 60/90/120 → 过孔 → TOP 竖下进（exit dir 'U'） |
| 电源 | LEDK/VBUS/3V3→LCD | **TOP 直落** | 不加路点 |
| 3V3/EN → U1 右列 | pin2/3 | **BOT 低走** | 天线区上缘 + EDGE + 15 起两阶横线 → U1V 列过孔 → TOP 短横 |
| DN/DP_MCU | pin13/14 | IN1 | U1V 列过孔 |
无交叉条件：第一段横线高度与竖列 x **同序**（rank 0 最高最左），所有第一段横线向同方向到竖列。内层分配结果：**IN1 = COL 本体外段 + RST/CS/DC + DN/DP_MCU；IN2 = ROW 横线 + SDA/SCL + DN/CC 走廊**，两组互不穿越。

### 13.4 内层横线高度必须避开「换层过孔 y 集合」
过孔贯通所有层。U1 左列的 ROW/SDA/SCL 在 (左列 x−60, 脚 y) 打孔 → 任何层上同 y 的横线经过那一列必撞（自检 `via_copper -5`）。做法：列出目标引脚列全部有网脚的 y，横线高度取补集（COL 用 {450,500}∪{760–880}）。同理 IN1 上横穿到 U1V 列前，先列出该层全部过孔 y，没有空档就换层（3V3/EN 因此改 BOT）。

### 13.5 显式铺线绕过了 A* 的禁布检查 → 必须独立复核
A* 的 `passable()` 查模组本体顶层禁布/天线区/板边；显式线段不经过 A*，`self_check()` 只查线-线/线-焊盘/过孔/端点板边。实测信号线 TOP 段穿过模组屏蔽罩投影区，问题 0 自检 0。
**做法**：`preview_route.py` 只读 route_plan + comps + place，独立重算 5 项：`conn`（每条 link 的两焊盘被同网线段+过孔几何连通——这是「几何证明连通」，A* 说找到了不算）、`top_keep`、`keepout`、`board`、`via_pad`。退出码 0 才能进下一步。**复核器自己也要做变异测试**（6 个变异 5 类全部抓到，证据 `evidence/05b_route/v4_layout/verifier_mutation_test.txt`）；复核器首跑曾误报（ELLIPSE 焊盘按矩形算距离）——按真实形状算，否则会误导人去改合规的布线。

### 13.6 看图
`preview_route.py --layers top|in1|in2|bot --zoom x0,y0,x1,y1 --png` 分层看。v4 四层定稿：顶层模组上方无走线、右列过孔列整齐、无折返；总长 2899mm、过孔 68。

### 13.7 两层模式
v4 布局按 4 层设计，`--layers 2` 结果 48/51 + 自检 5（USB DN/DP 同名脚两层几何死结，见 §11.2）。路点表里的 IN1/IN2 在两层模式自动落到底层（`_fit_layers`），**只保证不崩且如实报告**；两层板请用布局 v3（51/51，`route_plan_v3_51of51.json`）。

## 14. 封装源码级核对与修正（2026-12-06，库封装 `SW-TH_MX1A-11NW` 画偏 7.8mm）
### 14.1 什么时候要读封装源码
布局断言全过、离线布线 51/51，**真 DRC 仍报「板框 ↔ 器件外形」**：说明 EDA 里的封装图元与布局脚本以为的不一样。DRC 对象 id 带 `e11` 这类后缀时是**器件的子图元**（`pcb_PrimitivePad.get` 查不到），用「遍历 `pcb_PrimitiveComponent.getAll()` 比 `getState_PrimitiveId()`」定位到器件，再读它的封装源码。
### 14.2 读法
```js
const c = (await eda.pcb_PrimitiveComponent.getAll()).find(c => c.getState_Designator() === "SW00");
const f = c.getState_Footprint();                         // {uuid, libraryUuid, name} —— 工程库里的副本，不是系统库
const src = await eda.lib_Footprint.getDocumentSource(f.uuid, f.libraryUuid);   // 3.0 格式：记录以 "|\n" 分隔，头部||正文
```
- `data/footprint_bodies.json` 里 SW00 的 uuid 是**器件** uuid（`src:"project"`），不是封装 uuid；取封装 uuid 要走 `getState_Footprint()`。
- `POLY e5`（层 48 器件外形）才是 DRC「板框↔器件外形」查的那条线；`lib_Footprint.getGeometry().bodyBBox` 就是它的包围盒。
### 14.3 改法（接口已核实可用，`doc api` 实读）
`lib_Footprint.getDocumentSource` ↔ `lib_Footprint.updateDocumentSource(footprintUuid, libraryUuid, documentSource)` 对称。修改类操作**先在工程副本上做**，用户确认后再替换正式工程。脚本：`fix_mx_footprint.py`（方框归位 + 删铜圆 + 建 3 个 NPTH，回读核对后写回）。
### 14.4 DRC 摊平器要带 `position`
`pcb_drc.py` 的 rows 现在带 `pos`（内部单位，只用于分区域：例如 y=0 且 x 间距 75 → 底排轴心）。定位仍以 `obj1/obj2` id 为准。
### 14.5 封装改了，已放置的器件不会自己跟（2026-12-06 实测，踩了 5 个坑）
PCB 文档源码里器件记录是 `"footprintPrimitives":true`——**改库之后已放置的器件不会自己跟着变**（板上引用的仍是导入时的那份），不是实时引用库。所以改库之后：
1. **`PCB_PrimitiveComponent.modify` 没有 footprint 字段**（ModifyOptions 只有 layer/x/y/rotation/lock/BOM/位号/名称/供应商），`IPCB_PrimitiveComponent` 也没有 `setState_Footprint`。CLI 层**没有「原地换封装」接口**，别找了。
2. **`pcb_PrimitiveComponent.create({libraryUuid, uuid})` 放出来的是游离器件**：没有位号、没有网络、位号从 SW6/U4 这类自动编，会把网表打断。删 24 颗重放是错路。
3. **正解 = `eda.pcb_Document.importChanges(undefined, true)`**（原理图 → PCB 强制全量导入，跳过弹窗、等导入完成再返回）。返回 `true` 后 PCB 文档源码里 SW00 的 `pinSwapInfo` 立刻出现 5 个脚——**文档数据已更新**。
4. **但 `getAllPinsByPrimitiveId` / `getAllPins` 的运行时缓存当场不刷新**：导入后同会话里读 SW00 仍是 2 焊盘、新 `create` 一颗也只 2 焊盘，看起来像「没生效」。**关掉会话重开**（`session close --destroy` → `open`）后再读，24 颗全是 5 焊盘（2 PTH + 3 NPTH `met:false`）。所以这条链的验收必须在**新会话**里做：`read_pcb` 每颗 SW 5 pad、`mx_axis` 轴心→center 0.000 / →fixA/fixB 5.080。
5. 封装里的 NPTH 与独立 NPTH 在 `Pad.getAll()` 里**长得一样**（`getParentComponentPrimitiveId` 都为空），只能按 id 区分：封装内 = `<16 位器件 id>` 开头，独立 = 随机 16 位。`add_mx_holes.py` 已按此区分，并且**目标位被封装孔占用时同位独立孔也删**（否则两份孔重叠，真 DRC 报孔重叠）。
### 14.6 封装修正后的数据链要同步（否则假障碍）
- `data/footprint_coppers.json` 的 SW `circles` 清空（旧铜圆坐标留在 `circles_fixed_footprint` 追溯）；`pcb_layout.py` 加断言：封装已含 NPTH 时 circles 必须为空。
- `pcb_layout.py` / `pcb_route.py` 遍历 comps 焊盘时**跳过 NPTH pad**（`met:false` 且无脚号）——孔的净空只由 `npth_rel` / `--holes` + `NPTH_EXTRA` 登记一次，不重复。
- 同一目标位「独立孔 vs 封装孔」坐标差 0.1mil（取整），**比对坐标必须按距离配对**（0.5mil 邻域），`round()` 后做集合差会把 72 个全判成「缺」+「多」（实际发生过）。
### 14.7 截图不可靠——「看图」的三种可靠替代（2026-12-06 有头 + headless 都实测）
> 适用范围：本节说的是 **2D 画布**。**3D 预览页的截图是可靠的**，见 §14.11。
- `getCurrentRenderedAreaImage` 在 headless 会话里返回旧帧（连续 4 张 md5 相同，`zoomToRegion` 也无效）。**有头会话同样不可靠**：`zoomToRegion` 三张 md5 相同；`dmt_EditorControl.zoomTo(x, y, scaleRatio, tabId)` 会重绘但截图内容不随视口变。参数按 `doc api`：PCB 坐标单位就是 **mil**、`scaleRatio` 是百分比（`200`=200%），别信「坐标是 mil/10」的实测错觉——那是入参传错造成的。
- OS 级截屏（GDI `BitBlt` / `PrintWindow(PW_RENDERFULLCONTENT)`）只能截到窗口框架，**GPU 合成的画布是黑的**；`pcb_RayTracerEngine.exportImage`（beta）`init` 后 150s 不返回。不要再在这上面花时间。
- 替代 ①（封装干不干净）：`render_pcb.py --footprint <位号>` → `lib_Footprint.getRenderImage({footprintUuid, libraryUuid})` 渲染**库封装本体**，headless 会话即可、与缩放无关。PCB 里器件记录只有 `footprintPrimitives:true` + 封装引用，图元渲染时取自库，库干净则所有实例干净。
- 替代 ②（离线断言，推荐）：`check_pcb_source.py --pcb PCB1.epcb2` 直接解析磁盘文件（见 14.9），不开会话、不受工程锁影响。
- 替代 ③（板级位置）：`preview_layout.py --comps`（规划 + EDA 回读叠加，⚠ 标出错位器件），数据来自 `read_pcb` 真实读数。
### 14.8 真 DRC 不查文档层图形——「DRC 0」≠「封装干净」
第一轮修正后真 DRC 实质违规已是 0，但用户从画面看到按键「多出几个圈」：库封装里 **13 层（DOCUMENT）POLY e2/e3/e4** 是按旧假中心 (25,−150) 画的三个圆环（r 15.75/15.75/37.4），第一轮只删了 12 层 FILL 铜圆，漏了它们。
- 修法：`pcb_PrimitivePolyline.getAll()` **不传 layer 才返回全部层**（传 13 返回空）；圆的 `getSource()` = `[cx, cy, r]`；`pcb_PrimitivePolyline.delete(ids)`。
- 49 层（COMPONENT_MARKING）定位圆点 / 50 层（PIN_SOLDERING）焊接指示方块在 Fill/Polyline/Pad 任何 API 都读不到 → **源码级改**：`sys_FileManager.getDocumentSource()` → 文本替换（**命中必须恰好 1 处**，否则拒绝盲改）→ `setDocumentSource` → `lib_Footprint.updateDocumentSource(fp, lib, src)`。源码是**紧凑 JSON**，匹配串要 `json.dumps(o, separators=(",", ":"))`。
- 归位规则：e1 圆点 == 旧方框左下角（角标记）→ 移到新方框左下角；e7/e8 与引脚同心、引脚没动 → **不平移**。
- `fix_mx_footprint.py` 已含步骤 3b（删 13 层圆环）/ 3c（e1 归位），回读断言 `poly13After == 0`。
### 14.9 `.epcb2` 磁盘结构 + 离线核对脚本 `check_pcb_source.py`
磁盘上的 `PCB1.epcb2` 是明文：记录以 `|\n` 分隔，每条 `{"type":..,"ticket":..,"id":..}||{body}`；文件 = 多个子文档顺序拼接，每个以 `DOCHEAD` 开头（`body.docType` ∈ SYMBOL / FOOTPRINT / DEVICE / PCB）。
- **PCB 用到的封装以 FOOTPRINT 子文档内嵌在文件里**；PCB 子文档的 COMPONENT 记录只有坐标/角度/attrs/`footprintPrimitives:true`，没有封装图元。位号 = `ATTR(key=Designator).value`，封装引用 = `ATTR(key=Footprint).value`。
- **已删图元会留墓碑**：header 还在、body 为空（`FILL e9/e10/e11`、`POLY e2/e3/e4`）。解析时 body 为空的记录不是图元，别当违规也别当存在。
- `check_pcb_source.py --pcb PCB1.epcb2 [--designator-regex '^SW\d+$']`：断言封装引用唯一、FOOTPRINT 已内嵌、文档层 POLY=0、多层铜 FILL=0、PAD/NPTH/POLY/FILL 数量（期望值 MX 封装 2/3/2/3，其它封装 `--expect` 覆盖）。退出码 0/1/2。变异测试 7 项全抓住（含真实历史样本：第一轮修正后的 PCB 报「文档层(13) POLY ×3」）。
- **工程库 uuid 是工程 uuid 的派生值**：同一工程复制到别的目录，工程库 uuid 就变（实测 3 次 3 个值），封装/器件 uuid 不变。脚本里库 uuid 必须从 `器件.getState_Footprint().libraryUuid` 动态取。`lib_Footprint.getDocumentSource(footprintUuid: string, libraryUuid: string)` 是两个字符串参数，不是对象。
- 替换正式工程的安全做法：备份（Python 全树 md5 校验）→ 关自己的会话 → 复制 → 全树 md5 比对 → **用全新 headless 会话对正式路径重跑验收链**（`ensure_pcb_active` → `read_pcb` → `mx_axis` → `add_mx_holes --dry-run` → `pcb_drc` → `check_pcb_source`）。Git Bash 的 `find -exec md5sum` 会报 "environment too large" 并给出空的假结果，用 Python。
- ⚠ `save` 写出的 `.epcb2` **不是确定性字节**：同一数据状态两次 save 的 md5 不同（实测 `20d781e4` vs `2bb86c61`，渲染图逐像素一致）。所以 md5 只能用来证明「文件没被动」，**不能用来证明「两次修正结果相同」**；后者只能新会话重读 + 渲染比对。

### 14.10 3D 模型偏移在器件属性里，不在封装里（2026-12-07，封装修正的漏网之鱼）
用户看 3D 图：「按键整体偏下」。根因：商城库的 3D 模型挂在**器件**上，位置存在器件属性 **`3D Model Transform`**（9 个数，逗号分隔：尺寸×3, 旋转×3, 平移×3，单位 mil），**封装源码里没有任何 3D 图元**（PCB 源码里只有一条 `D3_ATTRIBUTE` 是板色/材质设置，无关）。
- 12-06 把封装方框从假中心 (25,−150) 归位到轴心 (−25.039,+150.039)，但器件的 Transform 仍是 `(24.409,−150.59)`，它把模型轴心摆在 ≈ 封装原点（旧假中心）→ 偏 (50,−300) mil = **(1.27, −7.62) mm**，与截图吻合。
- `importChanges(force)` **不会**刷新它（它来自器件库，与封装图元无关）。封装修正后必须单独同步这一项。
- 读法：`(await eda.pcb_PrimitiveComponent.get(id)).otherProperty['3D Model Transform']`；`getState_Model3D()` 只给 `{libraryUuid, uuid, name}`，**没有偏移**。同组属性还有 `3D Model`（uuid）、`3D Model Title`。
- 改法：`eda.pcb_PrimitiveComponent.modify(id, { otherProperty: {...原字典, '3D Model Transform': 新串} })`。脚本 `fix_3d_model_offset.py`（只改第 7、8 位，其它字段与其它属性逐项断言不变，`--apply` 才 save，`--verify` 新会话只读验收）。
- 正确值：平移 = 封装真实轴心相对封装原点的偏置 = `(−25.039, +150.039)`（MX 封装）。**推导**：旧平移 (24.409,−150.59) 时模型轴心实测落在 (−0.63,−0.55) mil ≈ (0,0)，即「模型原点 ≈ 封装原点」，所以平移直接取轴心偏置。
- 其它带非零平移的器件（同一属性，未动，未核）：J1 USB-C `(0,−43.307,−33.465) rotZ=180`、U1 ESP32 `(0,143.7,0)`。它们的封装没被改过，理论上一致，但**未用渲染核过**——列入待办。

### 14.11 3D 预览截图可靠（headless 可用）——`shot_3d.py`
与 2D 画布相反，`dmt_EditorControl.openPcb3DPreview(pcbTabId)` → `pcb_3DPreview.setCamera` → `dmt_EditorControl.getCurrentRenderedAreaImage(p3TabId)` 在 headless 会话里**确定性出图**：同数据同相机两次截图 0 像素差、`getCamera()` 读回的姿态与设定一致。实测规则（违反任一条 `setCamera` **整体静默不生效**，回到默认姿态，不报错）：
| 项 | 规则 |
|---|---|
| 单位/坐标 | mil；z 朝上；板平面 = EDA (x,y)；`target` 落在画面中心 (1080,1179)（图 2160×2358） |
| `up` | 必须与视线垂直：正俯视 `(0,1,0)`；45° 斜俯视 `(0,.7071,.7071)`。`up=(0,0,1)` 配正上方视线 → 被拒 |
| `scale` | **越大越近**。默认 0.0938 ≈ 整板；单键（15.6mm 占满）≈ 0.5；6×4 键区 ≈ 0.16。0.012 会把整板缩成一个点 |
| `isOrth` | 做像素测量必须 `true`；透视（默认）只出效果图 |
| 验证设定生效 | 每次 `setCamera` 后 `getCamera()` 比对 position/scale/isOrth，**不要只看出图** |
| 关预览后 | 调器件接口前 `dmt_EditorControl.activateDocument(pcbTabId)`，否则 `getAll` 返回 null（`reading 'map' of null`） |
| 出图后 | 等 ≥2.5s 再抓，否则抓到过渡帧 |
- **像素比例尺不要背，用已知尺寸标定**：白框 15.63mm；或两相邻框线间距 = 键距 19.05mm。
- **`--target` 必须从 `mx_axis.json` 读（`axis_mil`），不手抄、不从别的坐标系拿数**。12-07 重验时拿了一个键区坐标系的数 (2330,1416) 当 SW05 轴心去拍，与证据图比出 115 万像素差——拍的根本不是 SW05。真实轴心是 (4105.0, 2604.9) mil（EDA mm = 键区 x+2, 80.2−(键区 y+2)，再 ×39.37）。像素比对出现大差异，**第一步查 target 是否同一坐标系、同一相机**，再怀疑模型。
- **正俯视 + 像素测量是 3D 模型位置的唯一可靠验收**。整板透视默认图只能看效果，不能量。像素测量用 `measure_3d_centering.py`（见下）。

### 14.12 「代数自洽」≠「几何正确」——修正值必须过渲染
12-07 第一次把平移算成 `(+25.039, −150.039)`：依据是「NPTH 偏置 + 旧平移 ≈ 0 → 模型已在假中心 → 取反即可」。代数上自洽，但这个值与旧值只差 **0.02mm**，改了等于没改；而且方向完全反了。随后三次目测（全板图、斜视近景、同相机成对图）给出互相矛盾的结论，根因是：相机不一致、把相邻键当成目标键、阈值把深灰外壳 (46,46,46) 排除导致「轴体矮了 2.4mm」的假象。
- **判别性实验**先于精修：把平移改成一个夸张值（+3000 mil），看模型是否按预期方向移动。一次实验就定位了「屏幕竖直 = EDA y」和「模型原点在封装原点」两个事实。
- 新加检查先在**正常模型**上跑一遍；报了先怀疑探针/阈值（本次三处假警全是阈值问题）。
- 看图必须**同一会话、同一相机、只改一个变量**；跨会话、跨相机的图不能拿来比位置（能比「有没有」）。
- **数据层 `--verify` 只能证明「值 = 我给的」**（用反向错误值 verify 同样 24/24 通过），证明不了「我给的值是对的」。渲染验收是强制项，不是可选项。

### 14.13 像素层验收脚本 `measure_3d_centering.py`——找框与探针的坑（2026-12-07）
对 `shot_3d.py --mode top --scale 0.5`（target = 真实轴心）的图量「器件是否对准物理基准点」。与 `fix_3d_model_offset.py --verify` **互为独立**（后者分不清方向反的错值，前者只看图）。
- **不要用阈值搜框**：自动找框连败 3 次——阈值把邻居键白框、轴体面板高光、丝印文字都算进来；一次 ROI 取大了一点就把下一颗键的上边框包含进去，量出「白框 940×651」。可靠做法：沿过 target 的两条扫描线做 run-length，**把每段打印出来**，白框线判据 =「**外侧**是板底 B（允许 ≤2 个抗锯齿过渡像素）、**内侧**非白」（MX 轴体底部外壳会顶到白框内沿，内侧可能是 X；要求两侧都是 B 就找不到下白线）。
- **白框必须是正方形**（宽高比 1±0.01），否则先怀疑 target 坐标系或相机没生效，不要往下量。
- **轴体 bbox 与白框内沿比较会得到负留白**（轴体顶到内沿是正常的），只要求不超出**外沿**。
- **探针落点先看剖面再定，不心算**：±6 mm 探针落在轴体上（轴体几乎填满白框，留白 0.02 mm）→ 恒真；上方 9 mm 落在板外黑背景（最上排）→ 假失败；半框+|offset|/2 = 11.6 mm 落在丝印白框线上 → 假失败。可用的判别探针：**白框外沿 + 1.5 mm，沿旧偏移主方向**，修正后应为板底 B，旧偏移若仍在会被模型盖成 X；并要求剖面「既有 X 又有 B」（防恒真）。
- 变异必须有：「修正前截图」→ FAIL（旧模型压住白框下线，框找不到）；「错 target 偏一个键距」→ FAIL（报框中心偏 target N mm）。
- 用法：`python measure_3d_centering.py --image sw.png --box-mm 15.63 --offset-x-mm 1.27 --offset-y-mm -7.62 --out m.json`，退出码 0 全过 / 1 不过。

### 14.14 替换正式工程的清单（12-07 第二次实战，补全 §14.9）
1. **替换前**：alive 会话 0；两树全文件 md5（Python）列出差异；**记录级语义 diff**（`.epcb2` 剔 `ticket` 与 DOCHEAD 的 version/updateTime/client，按记录 id 对齐）→ 变化必须能逐条解释（本次 25 = 24 COMPONENT attrs + 1 DOCHEAD）；每条变化只含预期字段（本次「恰好新增 Transform 键，其它零变化」）；非目标对象数不变。
2. **替换**：备份到 `%LOCALAPPDATA%\Temp\jlc_contest\backup_official\<名>_<时间>\`（全树 md5 校验 == 替换前）→ 复制 → 全树 md5 == 副本；写 `replace_*_record.json`（before/after）。
3. **替换后，对正式路径开全新 headless 会话重跑**：`--verify`（只读，前后 md5 不变）→ 渲染（与副本同相机图 0 像素差）→ `ensure_pcb_active` → `read_pcb` → `mx_axis` → `add_mx_holes --dry-run` → `pcb_drc` → 关会话 → `check_pcb_source`（离线）→ 正式 6 文件 == record.after、备份 == record.before。
4. 读记录 JSON 时先 `print(keys)`——本次猜键名 `after` 导致「6 文件全部 mismatch」的假阴性，实际键是 `official_after`。

## 15. 布线阶段的通用教训（2026-12-07，布局 v6 落地 → route v13–v17）

### 15.1 挪了器件，必须搜一遍路点表里引用它的条目
`_waypoints` 是按旧坐标写的人定拓扑，**不会自动失效**。R5/R6 从右列挪到 J1 正下方后，「J1→R 列走廊」四条路点前提已不成立却还在生效：A* 被推着把 CC2 绕到 x=6720 再折回（~1000mil）、CC1 贴板边 x=6820。`_order`/`_yh` 把 R5/R6 排进去还把 DN/DP 横线压低 60mil 进了小过孔汇合区。
**规则**：改布局后 `grep` 路点表与 `_rng({...})` 的器件集合；凡是「某器件 → 某走廊」的路点，先问这个器件还在不在那条走廊上。

### 15.2 几何函数不能自检、复核共用——否则不独立
【潜伏 bug A】`_pad_shape` 对 POLYGON 焊盘偏移多加了一次 `p.x`，算出 ~3086mil → J1 四个 TH 脚（A1B12/B1A12/B4A9/A4B9）在 A* 栅格里被登记到板外，**14 个版本里这 4 个脚「不存在」**。`self_check` 与 A* 共用这个函数所以都 0 违规；`preview_route.verify` 用自己的 `_pad_rect` 才抓到「VBUS 过孔压在 B1A12(GND) 上 −10.6」。
**规则**：独立复核器的焊盘几何必须自己从 comps 原始读数算；每修一个几何函数 bug，配一个不依赖被检者的回归测试（`test_pad_shape.py` 13 项，含「旧公式确实产生 3086」的对照）。

### 15.3 bbox 必须先把读数反旋转回 rot=0
【潜伏 bug B】`pcb_layout.pads_bbox` 直接用读数坐标却声称 rot=0：R5/R6 读数 rot=90 → 得到「上下排」bbox，再 `rot_bbox(…,270)` 变成「左右排」宽 133 → 两颗 0805 最小中心距算成 172mil（真实 44.6 + 39.4 = **84mil**）→ A5/B5 脚距 118 本来够用却被各外推 27mil → CC 直落被迫斜出、擦相邻宽 TH 脚（自检 4.8 < 6）。
**规则**：comps 的读数坐标永远是「当时 rot」的状态；任何「相对原点、rot=0」的量都要先按 `−c["rot"]` 转回去（90° 奇数倍互换 w/h）。0805 轴对称会掩盖 180° 的错误，别拿它当验证。

### 15.4 显式铺线必须自检，且自检要能「选」几何
`_cc_stub` 首版「pad 下沿立即 45° 内收」被自检抓到擦邻脚 B8 左下角 4.76 < 6 → 改成 `drop` 从 0 起按 10mil 递增取**第一个合格值**，由自检选、不心算。之后又抓到 10mil 线到 DN 小过孔 5.84 → J1 区线宽统一 8mil（6.8 ✓）。
**规则**：显式铺线的几何参数能枚举就枚举，让断言挑，别靠人算一次定死；零长度段（dx=0 的斜段、drop=0 的首段）在生成端就滤掉——EDA 对零长度 Line 报 `Cannot read properties of undefined (reading 'primitiveId')`，而 apply 核对按「覆盖」算会放过它。

### 15.5 变异测试的「前提」变了要重写，不是删
修复 bug B 后，`test_layout_cc.py` 两条攻击「外推行」的变异自然失效（外推代码不再执行）。正确做法是改攻击点（放置行 `put(d, cc_pin[d], …)`、对齐容忍 `cc_pin_delta + 0.5`），不是把用例删掉或把期望改成「不失败」。

### 15.6 看图与取数的分工
- 全层叠图（`preview_route --layers all`）看得出「绕远、贴边、穿焊盘」，看不出「谁是谁」→ 立刻 `dump_window.py x0 y0 x1 y1` 按网络列出窗口内线/过孔，几何数从数据取。
- `tail | echo $?` 拿到的是 tail 的退出码；要退出码就重定向到文件再 `echo $?`。
- `crop_svg.py in out x0 y0 x1 y1 scale`（mil，原点板左下）裁窗口；Edge headless 截图；ViewImage 时把颜色-层映射写进提问。
- 工程会话：`session list` 是含历史条目的注册表，`close --destroy` 返回 ok 后再 invoke 得 `SESSION_CLOSED` 才算关掉。

### 15.7 库查询 API 坑（`doc api` 实读 4.1.126）
- `LIB_Device.batchSearchDevices` 服务端 `INTERNAL_ERROR`（result.lists is not an array）→ 用 `LIB_Device.search(key, undefined, undefined, itemsOfPage, page)`。
- `LIB_Footprint.getGeometry` 对系统库条目 `INVALID_PARAM`（参数完全正确；remarks「收藏库与扩展库不支持」）→ `getDocumentSource` 解析 efoo，**坐标单位 0.01mm**。
- JS 嵌入 Python：属性名数字开头不能用点号（`tr['copperThickness0.5oz']`）；先 `node --check` 再 invoke。

## 16. 制造文件导出（⑦；Gerber / BOM / 坐标文件；2026-12-08 实测，4.1.126）

脚本：`export_fab.py --project <正式工程目录> --plan <计划 BOM> --out <全新目录>`。导出与核对绑成一个动作，写 `fab/export_report.json` 供 G5 读。
退出码：0 全部核对通过；1 导出成功但有核对项不过；2 导出失败/输入错误。`--selftest` 24/24。

### 16.1 三个导出接口的真实返回（`doc api --search ManufactureData` 实读 + 探针实证）

| 接口 | 返回 | 落盘文件名 | 实际格式 |
|---|---|---|---|
| `pcb_ManufactureData.getGerberFile(name)` | `File \| undefined` | `name`（**无扩展名**） | zip（PK），MIME `application/zip` |
| `pcb_ManufactureData.getBomFile(name, "csv")` | `File \| undefined` | `name.csv` | **UTF-16LE**（魔数 `FF FE`）、TAB 分隔、表头裸列名 |
| `pcb_ManufactureData.getPickAndPlaceFile(name, "csv", "mm")` | `File \| undefined` | `name`（**无扩展名**） | **UTF-16LE**、TAB 分隔、**表头裸列名、数据行每格 `"xxx"` 带引号**、坐标带 `mm` 后缀 |

- 三者**只对当前激活的 PCB 文档生效**，未激活返回 `undefined` → 先 `ensure_pcb_active.py`。
- 不传 layers 参数 = 编辑器「一键输出」默认：板内真实使用的层 + 钻孔。会计键盘实得 17 个成员：4 铜层（GTL/GBL/G1/G2）+ 丝印 2 + 阻焊 2 + 锡膏 1 + 板框 GKO + 文档层 GDL + 钻孔图 GDD + **3 个 .DRL**（PTH 通孔 / NPTH 通孔 / PTH 过孔）+ `FlyingProbeTesting.json` + `PCB下单必读.txt`。
- **默认不导 BottomPasteMask（GBP）**：板底无贴片件时不生成，层数核对别把它算进去。

### 16.2 `sys_FileSystem.saveFileToFileSystem(uri, file, name)` 的三个分支（探针实证）

| 情形 | 返回 | 磁盘 |
|---|---|---|
| 目录存在、文件不存在 | `true` | 写入，字节数 = `File.size` |
| **目录存在、同名文件已存在** | **`true`** | **静默覆盖**（2026-12-08：第二次写 `KWB_Gerber`，276080 → 276058 字节，无任何报错） |
| 目录不存在 / 不在白名单 | `false` | 不写 |

- **推翻此前记录**：「同名存在返回 false」是错的。接口不会拒绝覆盖 → **脚本必须在开会话前检查输出目录不存在，已存在直接拒跑**（`export_all` 的 `mkdir(exist_ok=False)`）。靠接口拒绝覆盖 = 靠一个不存在的保证。
- `uri` 在前、`file` 在后；目录 uri 结尾要 `/`，用 `str(Path.resolve()).replace("\\", "/")`。
- Gerber zip 两次导出字节不同（zip 内时间戳），**BOM / 坐标文件字节完全一致**（md5 `262b9785` / `2c42c558` 两次相同）→ 可重现性核对只对后两者。

### 16.3 三个「导出成功但核对报错」的首跑事故（都已固化为 selftest 用例）

1. **坐标文件表头判别过严**：解析器要求首行以 `"Designator"`（带引号）开头，真实表头是裸的 `Designator`，只有数据行带引号 → 导出成功却报「首行不是 Designator」。
   → 判别表头只认列名不认引号（`lstrip('"')`）。**写解析器前先 `xxd` 看真实字节**，不凭上一轮探针的屏幕打印猜。
2. **核对抛错 → 报告丢失**：异常一路抛到 `main` 被吞，3 个文件已落盘却没有 `export_report.json`。
   → 核对阶段单独 try/except：出错也写报告，`check_error` 记错、`checks` 全 False、`ok=False`。**文件在盘上而报告不在 = 下一个人不知道这盘文件可不可信。**
3. **`PCB下单必读.txt` 被数成钻孔**：`DRILL_RE` 里写了 `\.TXT$`（Excellon 没有这个扩展名），报告写「钻孔 4」实为 3。
   → 去掉 `.TXT$`，只认 `.DRL/.XLN/.DRR`。假阳性不影响 `ok`（≥1 就过），但**报告里的数字不实本身就是缺陷**。

### 16.4 核对器自身的恒真 / 假阴性（selftest 抓到的两个）

- **`check_bom.ok` 漏并 `bom_check.ok`**：板上 R2/R3 = 10k ≠ 计划，BOM 是从板导出的所以「BOM↔板」两条一致性检查全过，`bom.ok` 仍为 True，只有 `bom_issues` 非空。
  真实事故的形态：**BOM 与板永远一致**（BOM 从板来），能抓的只有「板↔计划」→ `ok` 必须是三条的合取。
  变异「真实事故：BOM=板（3 颗 10k）但板≠计划」专门抓这个。
- **G5-01 门禁假阴性**：`gates.json` 原断言顶层 `ok: true` + `n_copper_layers: 4`，但 `export_report` 的 `ok` 是「全部核对通过」的全局标志、`n_copper_layers` 在 `gerber.*` 下 → Gerber 明明合格也被判失败，依据栏还写「缺字段」。
  → 门禁改 `gerber.ok / gerber.n_copper_layers / gerber.has_outline`（`gate_check._get` 支持点路径）。**门禁各查各的，不借全局 ok**。

### 16.5 `bom_issues` 的读法（G5-02）

- `qty C17414 计划 1 颗，板上 3 颗 [R1,R2,R3]` + `missing C17513 计划要 2 颗，板上 0 颗` = 板上 R2/R3 被放成 10kΩ（2026-12-07 真实事故）。
- **计划文件 `bom_v1.json` 里 C17513 是 1kΩ**，ECR-001 v1.1 要改成 C17557 22Ω（待批）。批了之后 `missing` 的料号会变成 C17557——两条路都不过，**缺的不是同一颗料**，汇报时讲清楚。
- 12-07 官方读回与本次会话读回 64 颗编号完全一致 → 板没变，差异在计划与 ECR。

### 16.6 流程约束

- 正式工程**只读**：复制到 `tempfile.mkdtemp()` 开会话，`finally` 关会话 + 删副本；正式工程 md5 开跑前后一致。
- 报告记 `project_fingerprint`（.eprj3 + pcb/*.epcb2 的 md5）→ 证明导的是哪一版板。
- BOM 对照用**本次会话读回的**器件（`eda.comps`），不用旧的读回文件。
- G5 结论如实：会计键盘 2026-12-08 **不通过**（G5-01 过 / G5-02 不过 / G5-03–05 人工项未验证），评审记录 `examples/keyboard/reviews/REV-G5-20261208.md`。

## 17. 第 50 号教训：2D 无铜投影 ≠ 3D 机械无干涉与旋转朝向严禁口算（ECR-004，2026-12-12）

### 17.1 事故经过（I-017）
旧版 v5 `(1.0, +3.5) rot=180` 与 ECR-002 `(0.0, +3.5) rot=0` 将 24 颗 SOD-123 二极管放在轴体 15.63×15.63 轮廓内「轴心上方无铜投影区」，所有 2D 铜障碍与 NPTH 断言全过。对 12-08 正式工程导出的 3D OBJ（`KWB_3D.obj`）按连续 `usemtl` 运行段逐面量测（竖直射线法 + 面法线朝下面积双法交叉验证）：
- MX1A 轴体塑料下壳主底面距板顶仅 **0.48–0.50 mm**，靠屏一侧低台仅 **0.19–0.22 mm**（32.7 mm²）；
- 二极管实测高 **1.45 mm**（stackup max 1.50 mm）；
- 现值顶入轴底 **1.23 mm**、ECR-002 计划值顶入 **0.96 mm**，**24/24 颗完全无法装轴**。

### 17.2 永久硬规则
1. **3D 机械占位不得凭 2D 无铜投影豁免**：`pcb_layout.py` 断言 B 彻底取消 `diode↔switch` 豁免；新增断言 O 强制每颗二极管焊盘框距全板任意轴体塑料壳体（`SW_BODY_MM=15.63`）净缝 ≥ `DFM_D_TO_SW_BODY_MM=0.30 mm`；轴体下壳底面净空写入 `data/mechanical_stackup.json`（`mx_switch.bottom_housing_clear_mm=0.49` / `bottom_housing_low_step_mm=0.22`）。
2. **新方案先跑可行性探针再向用户推荐**：排间敞开带与「每键同位置」在 4×6 / 174×75.2 板框下互斥（4 排只有 3 条排间内带，全上/全下必有 6 颗出板 −1.48/−1.49 mm）。只有列间右侧 **S5 `(+9.525, 0.0) mm`** 做到 24 键同位置且全过（双侧距轴体壳体各 0.73 mm，外壳 v4 实跑 `enclosure_plan.py` 8 项核心结构逐字节不变）。
3. **器件旋转角与引脚朝向严禁口算，必须由 `comps` 实测经 `_rot()` 计算并探针验证**：
   - 从 `D00 (rot=180°)` 实测反推 `rot=0°` 本地坐标：`pad1 (阴极 Cathode / ROW 网) = (−66.91, 0) mil`、`pad2 (阳极 Anode / K 网) = (+66.89, 0) mil`；
   - 嘉立创 PCB 逆时针旋转下，口算成 `rot=90°` 会使 `K` 脚朝上（K 线踩 fixA NPTH 孔缘 +0.307 < 0.35 mm，且 ROW 上引穿 K 焊盘 −0.127 mm）；
   - 实测正解为 **`rot=270°`**（`pad2/K` 在下 `−1.70 mm`、`pad1/ROW` 在上 `+1.70 mm`），由断言 Q 硬守。
4. **S5 矩阵布线模板（取代 ECR-002 §1.3，线宽 0.254 mm，实测零违规）**：
   - **K（TOP）**：直线 `(+9.525, −1.70) → (+3.81, −2.54)`，24 键等长 5.775 mm（min NPTH +1.351 mm）；
   - **COL（BOT）**：竖走 `x = −2.538` 串同列 4 颗 `SW.1`（min NPTH +0.410 mm）；
   - **ROW（TOP）**：每键从 `(+9.525, +1.70)` 竖上 2.80 mm 至 `y = +4.5`，横串同排 6 键（min NPTH +2.374、min SMD +2.672、ROW↔K +3.145，出线高度零改动）；
   - 矩阵区仍为 **零交叉、零过孔、IN1/IN2 完整 GND 平面**。
5. **与右侧电路区协同**：S5 最右列（col 5）二极管焊盘框占至 `x = 114.77 mm`，右侧非轴体元件区左界须硬锁在 **`x ≥ 115.8 mm`**（预留 ≥ 1.0 mm 贴片间距）。

## 18. 第 51–55 号教训：#44 全板布线、真 DRC 与外壳终验暴露的 5 项 Skill 根因缺陷（2026-12-12）

| 编号 | 缺陷现象 | 根因 | 永久修法与回归证据 |
|---|---|---|---|
| **51** | 官方真 DRC 首跑报 3 条 `SMD Pad to Track`（`VBUS↔Q1_3` 2.72<5.98、`COL1↔D35_2` 3.39<5.98），自检与独立复核双双报 0 | `read_pcb.py` 漏读焊盘绝对旋转角 `p.rotation`（已含封装内旋转+器件旋转，浮点如 `-90.00000000000001`）；`_pad_shape` / `_pad_rect` 直接用局部 `w, h` 导致 90°/270° 焊盘宽高全反（含 `U1` 顶排 pin 15–26） | `read_pcb.py` 补读 `rot: p.rotation`；`pcb_route.py`、`preview_route.py`、`matrix_template.py` 统一用三角外接矩形 `w*\|cos\|+h*\|sin\|` 旋转（无 `p.rot` 时退回 `comp.rot`）；`test_pad_shape.py` 补 Q1_3 旋转正/反例；重跑真 DRC 立即 **0 未连接 / 0 违规** |
| **52** | 所有进 `U1` 左右列焊盘的 A* 线都在焊盘内越界打回头钩，导致 `ROW1` 过孔偏移 30mil 挤死 `ROW0` | `astar()` 把 `goal_dirs`（`_exit_dirs` 返回的「离开焊盘开口方向」）直接当成了「走进目标的移动方向」，未取反 | `astar()` 对 `goal_dirs` 经 `OPP={"R":"L","L":"R","U":"D","D":"U"}` 取反；`test_pcb_route_core.py` 锁定左/右列直进不折返 |
| **53** | `ROW3` 在路点衔接处连打 10mil 间距同网重叠加过孔（`via_via` -2.0） | `_route_via()` 分段调 `astar()` 时重置 `k = VIA_MIN_STEPS`，遗忘上一段末尾刚打过的过孔 | `astar()` 新增 `init_k` / `prev_vias`；`_route_via()` 自动统计前段已打过孔与末尾同层步数跨段继承；`test_pcb_route_core.py` 锁定跨段间距 ≥ `VIA_PITCH_MIN` |
| **54** | `COL4` 45° 斜线贴 `C4_2` 膨胀角削出 `5.7 < 6.0`；`COL1–5` 引路路点折返绕圈 | ① `astar()` 45° 斜走只查两正交邻格 `or` 可通行，允许削障碍矩形尖角；② `W[("COLk", None, "U1_COLk_stub")]` 写成 `[yh, ya]` 方向反了 | ① 斜走改 `and` 要求两正交邻格均可通行；② 键区→stub 路点改为 `[ya, yh]`；`test_pcb_route_core.py` 6/6 全锁 |
| **55** | 换装 `AMS1117 SOT-223`（`A max = 1.80 mm > 顶盖内底面 relief_floor 1.70 mm`）后，`enclosure_plan.py` 竟报 `issues=0` 且 `relief_zones` 未列出 `U2` | 断言 R 硬编码 `tall` 列表只检查 `U1` 一颗，未遍历 `TOP_HEIGHT_BY_FP` 中其他顶面高件 | `enclosure_plan.py` 登记 `SOT-223(1.80)`/`SOT-26(1.45)`/`SOT-23-3(1.15)`/`Test-Point(0.10)`，`body_table` 优先读 `by_fp`，断言 R 泛化遍历全部非开窗顶面器件并增补 `[变异 R2_sot223]`（48/48 通过），实测自动检出 `U2` 需 0.30 mm 顶盖让位坑 |


## 19. 第 57–58 号教训：审计复核暴露的两项「自述≠事实」根因（2026-12-12）

### 19.1 第 57 号 · 采信项目自述 ≠ 核实事实

**事故**：硬件审计 02 项（矩阵扫描极性）初判「很可能不成立」，理由是 `引脚分配表._scan` 与 `check_matrix.py --scan` 都声明并通过了检查。**该初判是错的。**

**第一方事实链（三方独立印证）**：

| 环节 | 事实 | 来源 |
|---|---|---|
| EDA 库符号 `1N4148W` | `pinNumber 1 → pinName K`、`pinNumber 2 → pinName A` | `器件读回_P2.json` |
| 厂家手册 PINNING | **1 = Cathode、2 = Anode** | 永裕泰 / 立创商城 PDF，另 5 家独立手册一致 |
| 网表（24 颗全量，无例外） | `Dxy.1(K) → ROWn`；`Dxy.2(A) → Kxy → SWxy.2`；`SWxy.1 → COLc` | `网表_P1_v1.json` |
| PCB 焊盘（24 颗） | pad1 net = `ROWn`、pad2 net = `Kxy` | `pcb_comps_s44_placed.json` |

**电流路径只能是 COL → SW → A → K → ROW。** 现声明 `drive=COL/low-active + read=ROW/pull-up` 需要电流 ROW→COL（K→A 反偏）→ **24 键全读不到**。

**同源错误**：`ECR-003` §1.2 四种约定枚举表 **4/4 全部登记反**（把「断」标成「通」、把「通」标成「断」）；`引脚分配表._scan.note` 断言「禁止写成 ROW 拉低扫描——那样 24 键全读不到」**本身错误**（ROW 拉低恰恰是唯一可行方案）。

**根因**：**二极管方向与电平约定是两个独立维度，只验一个不算通过。** 旧 `check_scan()` 只做「阳极在驱动侧」，隐含假设「驱动侧 = 源侧」，该假设**只在 high-active + pull-down 下成立**；`low-active + pull-up` 时驱动侧是汇、读取侧才是源。旧判据因此把读不到键的错误设计放行、把正确设计判死，selftest 还把错误约定固化为正例。

**永久修法（源/汇模型）**：

| 声明 | 角色 |
|---|---|
| `drive_level = low-active` | 驱动侧是**汇**（sink，拉低到地） |
| `drive_level = high-active` | 驱动侧是**源**（source，拉高到 VDD） |
| `read_pull = pull-up` | 读取侧是**源** |
| `read_pull = pull-down` | 读取侧是**汇** |

二极管只允许 A→K 导通 → **源侧必须是阳极侧、汇侧必须是阴极侧**。

| 驱动 | 电平 | 读取 | 上下拉 | 源侧 | 汇侧 | 判定 |
|---|---|---|---|---|---|---|
| COL | low-active | ROW | pull-up | ROW | COL | ❌ 断 |
| COL | high-active | ROW | pull-down | COL | ROW | ✅ 通 |
| **ROW** | **low-active** | **COL** | **pull-up** | **COL** | **ROW** | ✅ **通（A1）** |
| ROW | high-active | COL | pull-down | ROW | COL | ❌ 断 |
| 任意 | low-active | 任意 | pull-down | 同为汇 | — | ❌ 声明级（无通路） |
| 任意 | high-active | 任意 | pull-up | 同为源 | — | ❌ 声明级（无通路） |

**规则**：

1. `_scan` 必须同时写 `drive` / `read` / `drive_level` / `read_pull` 四项，缺一即判不通过。
2. 同源同汇**声明级**判不通过（`reason`），不报 24 条 hits。
3. 单颗二极管接反要**逐颗精确报出**位号（`kind=level`），结构断链标 `kind=struct`，不能只做全量判定。
4. 改 `_scan` 声明等于改硬件↔固件接口，必须同步：固件约定、引脚表、原理图标注、ECR、`check_matrix.py`。
5. **沿用项目自述前先回物理事实**：符号 pin 定义、厂家手册、网表连接、焊盘读回，四端对齐后才下结论。

**回归证据**：`check_matrix.py --selftest` 38/38；`test_check_matrix_level.py` 变异 16/16 全抓；真实工程当前声明 **FAIL 24/24**（`examples/keyboard/evidence/s44_pcb/check_matrix_scan_s44.json`），改 A1 声明 **PASS 24/24**。

### 19.2 第 58 号 · 沿用他人结论必须回原厂核参数

**事故**：审计回复 v1.0 沿用 `ECR-001` v1.1 的 **C17557** 当 22 Ω，实测 **C17557 = 220 Ω**（`0805W8F2200T5E`，立创商城 / JLCPCB / LCSC 三方参数表一致）；22 Ω 应为 **C17561**（`0805W8F220JT5E`，SMT 基础库）。

**根因**：`2200` 是 EIA 四位码（220 × 10⁰ = 220 Ω），`220J` 末位是字母、不是四位码。与 `ECR-003` §1.1 的 R4「`1800` = 180 Ω」教训**同源**——两次都是「型号字符串看起来像」。

**同一次事故的第二个缺陷（2026-12-12 复核发现）**：换料写 `bom_v2.json` 第 9 项时，`smt_stock` / `price` **沿用了 C17513（1kΩ）的旧值**（2545235 / 0.017）未重核，字段看起来「有值」就被读成「已核」。同时本条与 `ECR-005` §1.2 里写的「库存 1,343,100」**追不到出处**。两处已改为「未核」：`bom_v2` 的 `smt_stock` / `price` 置 `null` 并加 `smt_stock_unverified` 说明，旧值留档在 `_changed_from`。

**为什么 EDA 库接口核不到库存**：`find_part.py`（search / getByLcscIds）只返回身份与 UUID，**不返回库存与价格**；`JLCPCB Part Class` 也不代表有货。库存只能走 `smt_stock.py --snapshot`（贴片库详情页快照），裸 HTTP 抓取会撞滑块验证、判定不可复现。

**规则**：

1. **沿用他人结论（尤其料号 / 参数）必须回原厂核一次，不得只核「有没有这个料号」。**
2. **阻值 / 容值只认库属性或商城参数表，型号字符串不解码。**
3. 同一型号多个立创编号时逐个查归属与参数（`library-rules.md` §14）。
4. 引用他人文档里的数值时，注明该值的来源手册；若来源是兼容料而非原厂，必须标明。
5. **换料时所有随料号变化的字段都要重核，不能只改「料号 / MPN / UUID」三项。** 库存、价格、封装、精度、功率都随料号变；沿用旧值会让字段「看起来已核」。改法：拿不到新值就置 `null` + 写明未核原因，**旧值移进 `_changed_from` 留档**，不要原地覆盖也不要凭印象填数。
6. **「查不到」要写「未核」，不能写一个记不清出处的数字。** 本次「库存 1,343,100」追不到出处即属此类；无出处的数字比空值更危险，因为它会被下游当成已核事实引用。

### 19.2.1 第 59 号 · 验证脚本自己判错，比检查器漏网更隐蔽（2026-12-12）

**事故**：给换料验收做错料反向验证，验证脚本先报「两种错料都漏网」，实际检查器**两条都抓到了**（stdout 明确写着 `✗ R2 Supplier Part=C17557 计划=C17561`）。

**根因**：验证脚本解析 `stdout` 找 JSON，但 `check_sch_identity.py` **默认输出文本报告**，只有给 `--out` 才落 JSON。解析不到 JSON 就得到空 `mismatches`，空集合被当成「没点名」→ 误判漏网。

**规则**：

1. **判「检查器抓没抓到」不能只看 `rc`，必须看判据有没有点名到具体对象。** `rc=1` 可能来自任何一条无关判据（本例同时有 TP1/TP2 的 BOM 标志问题与 P2 矩阵缺 48 颗，都会让 rc=1），**rc 非零 ≠ 目标判据命中**。
2. **读检查器输出要落盘再解析，不要赌 stdout 是 JSON。** 有 `--out` 就用 `--out`；没有就先看清默认输出格式。
3. **验证脚本自身也要有阳性对照**：先确认「变异确实写进去了」（读回变异后的字段值），再判断检查器反应。本次变异是生效的，但脚本没验这一步就把空结果归因给检查器。
4. 同一门禁里**无关判据导致的 rc 非零要单独说明**，不能混进「本项通过/失败」的结论里。

### 19.3 手册电路图必须看图

**事故**：BCR401UW6 的 REXT 接法，文字描述与 Figure 1 图形理解相反——v1.0 的 B1/B2 两个方案都把 R4 当对地电阻，未纠正高侧恒流源的负载方向。**渲染手册页目视确认后才定论：RINT 与 REXT 并联跨在 VS 与 Rext 节点之间 → REXT 接 VS，不是接 GND。**

**规则**：涉及拓扑 / 接法的判断，必须把手册页渲染成图**目视确认**，不能只读文字描述或记忆。目视结果留渲染图证据。

### 19.4 无依据估算不写入结论

以下四类估算已从审计回复中删除，**不得再写回**：

| 被删的估算 | 为什么不能写 |
|---|---|
| 10 µF MLCC 直流偏压降额 60–70% → 有效 6.5–7.1 µF 不超限 | 该料号曲线不支持此估算；5 V 单点小信号电容不能代表插入全过程充电量 |
| 4.6 V 以下必然失稳 | 最大压差须取自指定负载条件，不能从估算边界推断 |
| 手册开关时间与 25 kHz 作整板保证值 | 手册值是特定条件下的规格，不是整板保证 |
| 读电平余量 0.125 V 是「最坏余量」 | 混用 0.55–0.60 V 与 0.70 V 两个 Vf；须按实际供电 / 内部上拉 / 温度 / ROW 的 VOL 实测 |

**规则**：写结论前问「这个数从哪来」；答不上就标「待实测」或删掉，不写空泛的「所有」。

### 19.5 门禁脚本退出码守约

| 退出码 | 语义 |
|---|---|
| 0 | 通过 |
| 1 | **检查发现问题**（设计有缺陷） |
| 2 | **调用或解析错误**（参数、读盘、JSON、结构、写盘） |

**事故**：`check_matrix.py::main()` 读盘失败时抛未捕获异常，Python 进程退出码是 **1**——与「发现问题」混淆，门禁会把「文件没读到」误判成「设计有问题」。另一处：`drive_level` 写成 JSON 数组时 `in dict` 抛 `TypeError`，门禁崩在参数上等于没检查。

**规则**：

1. 读盘失败、JSON 非法、结构不符、报告写盘失败**一律返回 2**，不能抛出去变成 1。
2. 非法取值 / 非法类型**判不通过**（写进 `reason`），不抛异常。
3. **参数组合校验先于读盘**（`--scan` 缺 `--pins` 要在读网表之前返回 2）。
4. selftest 须覆盖 `main()` 层（纯函数用例测不到 `main` 里的调用），并配 `_run_main` 元测试守住「异常收敛成 -1 而非 0」。

### 19.6 反向变异的判定口径

| 现象 | 判定 | 理由 |
|---|---|---|
| 变异后**语法错** | **算漏网** | 锚点只替换了半句，是变异构造问题（纪律「变异没触发先怀疑变异构造」） |
| 变异后**运行期崩溃** | **算抓到** | 判据被移除的直接后果——用例依赖的那道防线没了 |
| 变异后 selftest **仍全绿** | **算漏网** | 该判据没有用例守住 |
| 变异后与基线**行为一字不变** | **等价变异，直接删并留记录** | 第二道防线已覆盖，留着只会制造假安全感 |

**规则**：新增断言必配变异；变异预期方向（漏报还是误报）必须先推演；等价变异删除时在注释里写明删除理由与复活条件。

### 19.7 第 64 号 · 核对口径前先核对公式前提；验证输入必须查完整性（2026-12-13）

**事故（两处假绿）**：
1. **对称带状线公式误用**：`diff_impedance.py` 对 `JLC04161H-7628` Inner1（近地 PP 8.1 mil、远地芯板 41.93 mil，厚度比 **5.18**）套用对称带状线公式 `b = h1 + h2 + t`，把实际约 **68.4–68.5 Ω** 的 13.5/6.5 mil 算成 90.93 Ω（+1.03%）。此前加的哨兵守卫只守了「取哪个字段（h_inner vs h_outer）」，没有守「这个公式能不能用在这组叠层上」。
2. **裸板 STEP 假绿**：`enclosure_verify_step.py` 喂入的 `3D_PCB1_2026-12-08.step` 仅含 1 个裸板实体（无器件/轴体），脚本仍报 `VERIFY PASS`（0 干涉）；换用 297 实体完整装配 STEP 后立即检出顶盖压 24 颗轴肩共 47.522 mm³（高差 0.106 mm）。

**规则**：
1. **公式代码必须把适用边界写成硬守卫**，超界直接拒绝并返回非零退出码，不得输出看似合理的数值。`diff_impedance.py` 已增 `MAX_STRIPLINE_ASYM_RATIO = 3.0` 守卫（`h2/h1 > 3.0` 拒算、`rc=1`，配 E10–E13 正例与反向变异）。
2. **干涉/装配核验脚本必须先校验输入几何完整性**（如 PCB STEP 实体数 `>= max(2, n_keys + 1)`），残缺输入强制 `ok=False`，不得以「裸板够用」放行。`enclosure_verify_step.py` 已增 V0 守卫与 6 例自测。

### 19.8 第 65 号 · 量 Gerber 必须读原始行，不信自写解析器想当然（2026-12-13）

**事故（复核他方报告时连错三处）**：
1. **漏计覆铜描边**：只量了 `G36/G37` 区域多边形到信号线的距离（0.35814 mm），漏了 `G37` 之后 `G54D10`（Ø0.2032 mm）沿区域轮廓描的铜边（外伸半径 0.1016 mm），真净距为 **0.25654 mm**。
2. **漏计 RoundRect 圆角外扩**：解析阻焊宏 `%ADDnnRoundRect,r,x1,y1,x2,y2*%` 时只取中心矩形 `(|x1|, |y1|)`，漏了圆角外扩半径 `r`（≈0.05 mm），把 21 个孔心落入 GTS 错算成 12 个。
3. **混用全长与重叠投影**：把 `BL_A` 长段全长 4.318 mm 当成折返重叠长度，实际纵向重叠投影为 **2.035 mm**。

**规则**：
1. 量取 Gerber 净距、焊盘/阻焊开窗时，**必须核对原始 Gerber 行、光圈定义（含宏几何与描边走线）**，并与独立脚本/原始行坐标交叉印证；不得仅凭自写简易解析器推翻他方实测。
2. 报告几何重叠长度前必须算线段在重叠轴上的**真实投影区间**，不得拿较长线段全长替代。

### 19.9 第 66 号 · 热焊盘阵清盘中孔须保顶层互联；USB 改线须清残桩与补地孔（2026-12-13，ECR-006 v1.1）

**实战沉淀（ECR-006 P1+P2 改版）**：
1. **九宫格热焊盘（U1.41）清盘中孔**：原 U1.41 9 颗小焊盘共用底层 GND 过孔打在开窗内；将过孔挪至九宫格 4 处内十字空隙 + 5 处外围后，官方 DRC 立即报 2 条未连接（U1.41 子焊盘 Top 层互相孤立）。补 6 条 Top 12 mil 栅格线（3 横 3 竖）连通 3×3 阵列后 DRC 归零。**规则**：阵列式分段热焊盘清除盘中孔后，必须确认子焊盘在顶层或无开窗铜桥上全连通，严禁仅靠被移走的过孔维持电气连接。
2. **全板盘中孔独立 Gerber 复算必须带阳性对照**：14 颗普通 SMD 盘中孔移出开窗 + U1.41 十字过孔调整后，独立 Gerber 脚本核验全板 90 颗过孔与 GTP/GTS/GBS 交集全部为 **0**，且对旧版 Gerber 跑同一脚本准确抓出 **23/23** 阳性对照。
3. **USB 差分改线与残桩清理**：Inner1 USB 改 `9.0 / 11.0 / 20.0 mil`（Gerber 实测 0.2286 / 0.2794 / 0.5080 mm，左右同层地净距 0.2565 / 0.2566 mm 对称）后，J1 接口侧原隐藏 1.4 mil 残桩与 2 处 90° 拐角被拐角脚本检出；删旧 10 段重建 6 段等距 45° 后 USB 全网 ≥60° 拐角归 **0**；R 侧与 J1 侧补 5 颗近端回流地孔（最近距离由 6.37/10.99 mm 缩至 **1.031/1.026 mm**）。
4. **EDA CLI 传参规范**：通过 `lceda-pro` 注入自定义 JS 并传 JSON 参数时，脚本头部须显式写 `const a = __CLI__.args;`（不可假设隐式变量 `a` 存在）。
