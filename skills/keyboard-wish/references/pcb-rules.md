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

## 7. 截图（PCB 没有 renderRegion）

- 原理图有 `sch_Document.renderRegion`，PCB 只有 `dmt_EditorControl.getCurrentRenderedAreaImage(tabId)`（Blob），要求可视窗口（`--headless false`）。
- **窗口在后台时画布不重绘**：`zoomToBoardOutline` / `navigateToRegion` 都返回 true，但截到旧帧（器件还在导入前的位置）。必须先 `lceda-pro activate` 把窗口拉到前台，再等 1.5s。
- 判断是否新帧：连续两次文件 md5 相同就是没重绘。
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
- MX 封装 `SW-TH_MX1A-11NW` 自带 3 个多层铜圆 FILL（`getDocumentSource` 的 FILL 行；`getGeometry` 不返回）：相对轴心 e9 (+250,−300) r33.5、e10 (−150,−300) r33.5、e11 (0,−300) r78.74。已固化 `data/footprint_coppers.json`。**走线 y=−300 横线会穿 e9/e10，ROW 横线要 y ≤ −430**。
- 串联电阻朝向由「两侧信号从哪边来」决定：rot=90 时 R0805 pad1 在下 pad2 在上。R2/R3（USB 串阻）USB 在上、MCU 在下 → **rot=270**；R5/R6（CC 下拉）pad1 CC 在下 → rot=90。

## 10. 两层栅格 A* 布线器 `pcb_route.py`——能力边界（实测，会计键盘 64 颗 / 51 网络）

**定位**：①布线前可行性预检与通道规划 ②拓扑/路点知识库（`_waypoints` 表，每条都有实测原因）③几何自检器 `self_check`（线-线/线-焊盘/过孔-铜/板边，可复用于任何布线结果）。

**结果**：最好 49/51 连通；几何自检 15 条违规全是 2.2–5.8mil（目标 6）的栅格量化级；断的两根（3V3→LCD、REXT）在电源区。证据 `examples/keyboard/evidence/05b_route/`。

**为什么不能 100%**（30+ 种顺序/参数/路点组合验证）：U1 周围 3 条 500mil 走廊内 20 根跨区线交叉换向（LCD 脚 x 比 U1 顶 pin 整体偏左且顺序相反；J1 的 DN/DP 同名脚互相夹住；U1 右侧 pin2/3/4 三根叠层进线），单顺序贪心 A* 必然「修 A 断 B」，需要 rip-up & reroute 或改布局。

**关键边界——嘉立创 EDA 自带 JRouter 自动布线引擎，但 CLI 不暴露执行入口**：
- `doc api --search AutoRoute` 能查到 `IPCB_AutoRouteEngineConfig`（grid/rules/layers/pours/classes/pairClasses/ground.stitch/cost/fan/rounds/maxRip…）、`IPCB_AutoRoutePairClass`、`IPCB_AutoRouteNetClass`、`IPCB_AutoRouteLayerOption`、`IAutoRouteBoardSources`
- 脚本能调的只有 `pcb_ManufactureData.getAutoRouteJsonFileForJRouter(name)`（导出）和 `pcb_Document.importAutoRouteJsonFile(file)`（导入），**没有触发引擎的方法**；引擎只在客户端 GUI「布线 → 自动布线」菜单。
- 所以：Skill 内布线 = 自己的规划器 + `PCB_PrimitiveLine/Via/Pour` 写入 + 真 DRC；要 JRouter 需用户在 GUI 点。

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
**解**：DN 竖线短（过孔 y=3040）、DP 竖线长（2992），高度差 48；DN 汇合横线走 IN1、DP 走 IN2；VBUS 两 TH 脚横线走 IN2 y=3075。
**过孔尺寸**（用户决定）：J1 汇合过孔局部 **Ø18/孔 8** + **DP 竖线 9mil**，其余 Ø20 / 10mil。实测坐标 A6 6289.4 / B6 6328.8 缝 39.4：Ø20 两侧各 4.7 ✗；Ø18 + 9mil 竖线 → 6.2 ✓。A7 过孔放缝正中 6309.1（原右偏 2 到 6311 是 Ø20 时的旧值）。B7 过孔左移会斜穿 CC1 pad 旁（实测 4.2 且堵死起点）——不要靠挪线硬凑，改工艺参数。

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
