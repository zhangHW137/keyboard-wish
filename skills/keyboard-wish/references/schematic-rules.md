# 原理图规则（④ 步，全部实测得出，2026-12-05，lceda-pro 4.1.126）

适用：路线 A（扩展 API 驱动编辑器）。所有 Source 调用都须带 `projectId / schematicName / pageName` 三段身份。

## 1. 放置器件

| 规则 | 说明 |
|---|---|
| 用「库名 + 器件名」放置 | `eda.sch_SourcePrimitiveComponent.add({projectId, schematicName, pageName, libraryUuid, name, x, y, designator})`；`name` 是器件名（如 `0805W8F5101T5E`），不是 UUID |
| 放之前先取符号几何 | `eda.lib_Symbol.getGeometry(symbolUuid, libraryUuid)`；第二参数是**库 UUID**，误传器件 UUID 会返回 `undefined` 且不报错 |
| 放之后必须读回 | `eda.sch_SourcePrimitiveComponent.get({...身份, designator})` 返回 `{primitiveId, x, y, rotation, mirror, pins[{pinNumber, pinName, x, y}]}`，**pins 的 x/y 已是绝对坐标**，直接用于布线 |
| `get` 只能单查 | 没有按 designator 列全部的接口；要列全部用 `eda.sch_PrimitiveComponent.getAll()`（见第 5 节） |
| **不要用 `update` 移动器件** | `update({...身份, primitiveId, x, y})` 返回 `ok:true`，但会把 `component.uuid` / `footprint.uuid` 清空、属性全丢，DRC 报 `MISSDEVICE` / `MISSFOOTPRINT`（致命）。改位置用 `rebuild_sch.js` 删了重放 |
| 写入是异步的 | `add/update` 返回 `ok` 后等约 1–2 秒再读回，否则读到旧状态 |

## 2. 布线：短引线 + 网络标号

**做法**：每个引脚沿符号库给定的 `side` 向外拉一段短导线，导线末端放同名网络标号；跨器件连接全靠同名标号，不画长导线。

```js
eda.sch_SourcePrimitiveWire.add({...身份, line:[x1,y1,x2,y2], net:"GND"})
eda.sch_SourcePrimitiveAttribute.addNetLabel({...身份, net:"GND", x, y, rotation})
```

rotation：left→180、right→0、top→90、bottom→270。

### 2.1 拉线方向必须用符号几何的 side（踩坑：锚点法短接引脚）

不要用「引脚相对器件锚点的方位」猜方向。USB-C 符号高 110、16 个引脚全在左侧，锚点 (80,250)，引脚 A1B12 在 (45,305)：|dx|=35 < |dy|=55，锚点法判成 top，于是竖直引线穿过相邻引脚把 GND 和 VBUS 短接。

正确：`side` 取自 `lib_Symbol.getGeometry().pins[].side`，这是符号库给的权威值。

### 2.2 引线长度只在同一轴线上局部竞争（踩坑：引线重叠导致网络名冲突）

引线过长会与相邻引脚/相邻器件的引线共线重叠，编辑器把重叠导线并成一组，`addNetLabel` 报：

```
PARAM_INVALID  网络名冲突：目标名称 "GND" 与已连接导线组不一致：导线组 0709…（网络名 "VBUS"）
```

长度 = `min(STUB_MAX=10, 同一拉线轴线上最近邻引脚间距 / 2)`，向下取整：
- left/right 引线沿水平延伸 → **同一 y** 上的引脚互为邻居
- top/bottom 引线沿竖直延伸 → **同一 x** 上的引脚互为邻居

**不要全局按 side 分组**：主控引脚间距 10 会把全图 left/right 引线都压到 5，再被某一对相邻器件压到 2，标号文字压在符号上不可读。按轴线局部分组后，主控的 10 间距只约束主控自己。

### 2.3 器件间距要大于两侧引线之和

U3 右侧引脚伸到 x=670、R4 左侧引脚伸到 x=660，两引脚本身已交叉（U3 锚点 620 + 50，R4 锚点 700 − 20，符号半宽 50 + 20 = 70 > 间距 80 之外再加引线就撞）。布线前先跑 `wire_sch.py --dry-run`，它有跨网络共线重叠断言，会直接指出冲突的引脚对。两脚器件并排时锚点间距 ≥ 60。

## 3. 校验：几何法证明每个引脚接对了

**读接口的限制**：
- 引脚图元不携带网络名（`getAllPinsByPrimitiveId` 返回的 pin 没有 `net`）
- `sch_Net.getAllNets / getCurrentProjectAllNets / getAllNetsName` 在 CLI 会话里都返回空
- `sch_Netlist.getNetlist` 的 `type` 参数传任何字符串都报「参数不合法（收到 [object Object]）」
- `sch_SourceDrc.check` 未实现；`sch_Drc.check` **可以跑**，但必须用位置参数 + 先等画布落稳（见第 7 节）；之前拿到 `false` 是参数传成了对象

**可用的校验**（`scripts/verify_sch.py`）——读编辑器实际导线与引脚：
1. 每个引脚连接点 `(x,y)` 恰好是一根 `net==N` 导线的端点，N 为网表指定网络
2. 每个网络的导线数 = 网表引脚数
3. 没有网表之外的网络、没有无网络名的导线

导线是编辑器读回的，不是布线器的计划，所以这是对 EDA 真实状态的校验。

## 4. 读接口参数坑

| 调用 | 结果 |
|---|---|
| `sch_PrimitiveWire.getAll()` | 全部导线 ✅ |
| `sch_PrimitiveWire.getAll({})` | **0 条**（空对象被当成过滤条件） |
| `sch_PrimitiveComponent.getAll()` | 65 颗（64 器件 + 1 图框），要过滤 `componentType === "part"` |
| `sch_PrimitiveAttribute.getAll({})` | 0 条；网络标号不是独立图元，是导线的 ATTR 记录 |
| `sch_SourceNet.getConnections` | 未实现 |
| `dmt_EditorControl.getCurrentRenderedAreaImage()` | 返回 `{}`，后台窗口抓不到图；截图用桌面截图 |

## 5. 网络表必须脚本生成 + 断言

手写网络表草稿出现过 `→`、`"net nets"`、二极管引脚写 `A`（库里是 `2`=A、`1`=K）等错误。规则：
- 矩阵部分（24 键 × 2 引脚 + 24 二极管 × 2）由 `keymap.json` 脚本生成
- 断言：每个 `(designator, pin)` 只出现一次；引脚号在符号几何中存在
- NC 脚不得接地（ME6211C33 的 4 脚 NC 曾误入 GND）；CE 脚不得漏接（3 脚 CE 曾漏，须接 VBUS）
- USB-C 16P 必须：DP1/DN1 与 DP2/DN2 两对并联；CC1/CC2 各接 5.1 kΩ 下拉（UFP 必需）

## 6. `.esch2` 文件格式（路线 B 用）

保存后 `sch/<Schematic>/<Page>.esch2` 为行记录格式，每条记录两行：

```
{"type":"WIRE","ticket":307,"id":"f72161d482046584"}|||
{"type":"LINE","ticket":307,"id":"8bd87a492219b7cc"}|||
{"type":"ATTR","ticket":307,"id":"e63370d4d33ce930"}|||
```

- 每根导线 = `WIRE` + `LINE` + `ATTR(key=NET, value=网络名)` 三条，共享同一 `ticket`
- 网络标号 = 导线的 ATTR 记录：`{"parentId":"<wireId>","key":"NET","value":"GND","x":205,"y":245,"rotation":0,"align":"LEFT_BOTTOM","yAxisDirection":"up"}`
- 器件 = `COMPONENT` 记录（含图框 `Drawing-Symbol_A4`，`componentType:"sheet"`）
- 行记录按「记录头 + 数据行」成对出现；`WIRE` 条目数包含器件符号内部的线段，**不能用来数导线根数**，数导线用 `sch_PrimitiveWire.getAll().length`

`sch_Document.save({...身份})` 返回 `true` 后磁盘立即更新（实测 17:01:55 落盘）。

## 7. DRC：正确的调用方式与它抓到的东西（2026-12-05 补）

**正确调用**（`scripts/sch_drc.py` 已封装）：

```js
await eda.sch_Document.waitForAllDocsConsistent();        // 1) 先等画布落稳
const violations = await eda.sch_Drc.check(true, false, true);   // 2) 位置参数：strict, userInterface, includeVerboseError
```

| 要点 | 说明 |
|---|---|
| **位置参数，不是对象** | 传 `{strict, ui, verbose}` 字段名对不上，返回值无意义（之前拿到的 `false` 就是这么来的） |
| **先 `waitForAllDocsConsistent`** | DRC 依赖画布重建，紧随 Source 写入就调会读旧快照 |
| `includeVerboseError=true` 返回数组 | 元素 `{type, rule, primitives[]}`，`type ∈ fatalError / error / warn` |
| `strict=true` 时 warn 也让布尔门禁为 `false` | 这是预期行为；要区分级别就用数组模式 |

**DRC 抓到而几何校验查不出的问题**（真实案例）：

| 规则 | 级别 | 根因 | 教训 |
|---|---|---|---|
| `MISSFOOTPRINT` / `MISSDEVICE` | **致命** | `update({primitiveId,x,y})` 移动 R4 后 `component.uuid`/`footprint.uuid` 被清空，但返回 `ok:true` | **`update` 会把器件变空壳，不要用它移动**；要改位置就删了重放（`rebuild_sch.js`） |
| `CHECKFLOATPIN` | warn | C5 整颗、R2/R3 整颗不在网表；**BCR401U 的 VS 脚漏接** | 网表要有**完备性断言**：每个非 NC 引脚必须出现在网表中，仅「不重复」不够 |
| `OBJECTOUTSIDESHEET` | warn | 手排坐标把 D30–D35 排出图框 | 放置前用 `zone_layout.py` 做包围盒断言 |
| `NETOBJECTONGRID` | warn | 锚点/引脚不在栅格 | 矩阵列距、行高、二极管偏移都取 10 的倍数；布线器轴线键要带方向前缀 |

**几何校验与 DRC 的分工**：`verify_sch.py` 证明「网表里有的引脚接对了」；DRC 证明「没有网表之外的悬空、没有空壳器件、都在图内和栅格上」。**两者都过才算原理图完成。**

## 8. 分区布局（`zone_layout.py` + `rebuild_sch.js`）

- 一页 64 颗不分区、不加说明，人无法读图。分区是数据：每个区块有 `title`、`note`、`bbox`，器件按功能归入
- 放置前断言：器件 `fullBBox` 彼此不重叠、落在所属区块内、不出图框、不压右下标题栏（A4 1170×825）
- **标题放区块边框内侧顶部**（标题 `y2-10`、说明 `y2-22`），不放外侧上方：区块上下两行排，上一行的底边框就在下一行 bbox 上方 10–20 处，放外侧会压到上一个区块的边框线（第一版 ⑥ 的标题压在 ④ 的底边上）
- **字形高度 ≠ fontSize**：`fontSize 11` 的中文实际向上伸约 16。左下对齐时 `y2-6` 字顶到 `y2+10`，越过边框线 `y2+5` 被虚线切半个字；`y2-10` 才刚好。靠渲染放大看，不要靠算
- **标题带断言**（`TITLE_BAND=26`）：器件 `fullBBox` 顶 ≤ `y2-26`。第一版没这条，J1/U1/SW0x 顶进了标题带，标题和器件重叠
- **区块间距断言**：两个 bbox 在一个方向上的间隙 ≥ 15（边框各外扩 5，两框净空 ≥ 5）。矩阵区和背光区曾只隔 10，两条虚线贴死
- 矩阵列距 **≥ 70**：相邻二极管引脚相距 `列距−40`，两侧各拉 10 引线不相接；列距 60 时 `wire_sch.py` 自检拦截
- 重建流程（`rebuild_sch.js`，只做 Source 操作）= 清导线 → 清 `componentType==="part"` 的器件（图框 `sheet` 保留）→ `waitForAllDocsConsistent` → 重放。**不碰标题和边框**，那是 `decorate_sch.js` 的事（见第 10 节）
- **写文件之前算完所有输出字段**：`rect` 曾在 `write_text` 之后才加进 `zones`，输出文件里永远没有它，下游 `KeyError: 'rect'`

## 10. 分区装饰：标题 + 边框（`decorate_sch.py`，2026-12-05 补）

**两套 API，各有不能做的事：**

| | Source API `sch_SourcePrimitive*` | 旧图元 API `sch_Primitive*` |
|---|---|---|
| 样式 | **故意不提供**（文档原话：「描边与填充样式不出现在参数中，由内部按现有规则决定」） | `create` 全参数：颜色、填充、线宽、线型、字号、粗体 |
| 实测效果 | `Rectangle.add` 建出的矩形 `color/fillColor/lineWidth` 全为 `null`，**渲染不可见**；`Text.add` 的 `fontSize/bold` 为 `null`，默认小字整页渲染不可读 | 边框、加粗标题都正常渲染 |
| 写入目标 | 工程 Source 数据（磁盘） | 画布对象 |
| 会话要求 | 不需要前端打开图页 | 需要 `--headless false`（图页已打开） |

**顺序铁律**：Source 写入（放器件、拉线）→ `waitForAllDocsConsistent` → 旧图元 API 装饰。**不能同脚本**：Source 写入触发画布重建，会把旧图元 API 刚建的矩形/文字整体丢弃。实测 `rebuild_sch.js` 内即时读数「边框 6、标题 12」，脚本结束后 `getAll` 为 0、磁盘 `.esch2` 里一个都没有。

**旧图元 API 签名（实测 4.1.126）：**

```js
// 矩形：(x, y) 是左上角，y 【不翻转】——传进去的值原样成为 topLeftY
// zone_layout 的 rect 是左下角，包装脚本换算 topLeftY = y + height
// lineType 1 = 虚线（有意：与器件符号的实线边框区分）；fillStyle "None" = 无填充
eda.sch_PrimitiveRectangle.create(topLeftX, topLeftY, w, h, 圆角, 旋转, 边色, 填充, 线宽, 线型, 填充样式, 绑定页Uuid)
// 文字：fontSize 单位与画布相同（10mil）；alignMode 3 = 左下对齐，(x, y) 即文字左下角
eda.sch_PrimitiveText.create(x, y, content, 旋转, 颜色, 字体, 字号, 粗, 斜, 下划线, 对齐)
// 删除：接受 ID 数组
eda.sch_PrimitiveText.delete([id, ...]); eda.sch_PrimitiveRectangle.delete([id, ...])
```

**清理按内容特征识别，不靠上次返回的 ID**（ID 文件会丢、会过期）：标题以 ①–⑩ 开头；说明文字不带圆圈数字，只能按「内容与本次待建清单相同」识别。**第一版清理只用圆圈正则**，说明文字永远删不掉；更早的 rebuild 根本不清标题——每重建一次叠一层，5 轮后 12 条标题糊成一团，渲染里完全看不见，而每一步的返回值都是「成功」。

**回读核对**：建完后 `waitForAllDocsConsistent` 再 `getAll`，按内容精确匹配数一遍，数量不符即失败。回读也要按内容——用圆圈正则数会把 6 条说明漏掉，误报「12 建成 6」。

## 11. 网表引脚号要用 IO 名核对（`check_netlist.py --io-map`，2026-12-05 补）

**事例**：网表 `COL5: U1.11`，但 ESP32-S3-WROOM-1 符号的脚 11 是 **IO18**，IO17 是脚 10。模块的引脚号是**物理脚序**，不是 IO 序号。几何校验、网表唯一性、完备性全部通过（脚 11 上确实有 COL5 的线，IO18 也没别处用），只有 DRC `CHECKFLOATPIN` 报「IO17 悬空」——而且这还被豁免逻辑整条掩盖了（见第 12 节）。

**规则**：
- 引脚分配表（`引脚分配表.json`，`{designator: {IO名: 网络}}`）是需求的机器可读版本，网表、PCB 引脚表（A10）都从它出
- `check_netlist.py --io-map` 正反两向查：① 表里每个 IO，网表里该网络接的脚号必须是这个 IO 的脚；② 器件上每个已接的信号网络都必须在表里有条目（防表漏项）。报错直接给修正值：「IO 表 U1.IO17 应接 COL5，但网表里 COL5 接在 U1.11(IO18)；应为 U1.10」
- 网表的 `pin_plan` 注释块也要同步，它和 `nets` 矛盾会误导 PCB 阶段

## 12. DRC 豁免：整条全命中才放行（`sch_drc.py`，2026-12-05 纠正）

**DRC 把同类违规打包成一条**：22 个悬空脚只在一条 `CHECKFLOATPIN` 里，`targets` 是 22 个。

旧逻辑：`allowed_hits` 非空（命中**一个**豁免对象）就整条放行。于是 `--allow "CHECKFLOATPIN:U1.9,U1.10"` 把 22 个脚全放了——其中 IO17 真悬空（COL5 接错脚）也看不见。**豁免被放大了 11 倍。**

新逻辑：一条违规**所有**目标都在豁免清单内才 `fully_allowed`；命中一部分 = 仍有未预期的违规，整条算未豁免，并把未豁免的脚单独列出来。用旧数据回放：旧语义放行 = True，新语义放行 = False 且精确指出 `U1.10` 未豁免。

**豁免清单版本化**（`悬空豁免_P1.json`：`[{ref, pins, why}]`），`check_netlist.py` 与 `sch_drc.py` 用**同一份**，保证网表阶段放行的和 DRC 阶段放行的是同一组脚。已用的脚不能留在清单里：IO17 接了 COL5 后必须从 U1 的豁免列表删掉，否则下次 COL5 被改坏，完备性断言会放过它。

## 9. 渲染图面（证据留档）

```js
const r = await eda.sch_Document.renderRegion({projectId, schematicName, pageName,
  region:{minX, minY, maxX, maxY}, width, format:'png'});   // region 是 min/max，不是 x/y/w/h
const f = r.value;                                             // 信封 {ok, value: File}，必须取 .value
const bytes = new Uint8Array(await f.arrayBuffer());           // File 不能过 JSON 边界，进程内转 base64 再带回
```

后台 CLI 会话 `getCurrentRenderedAreaImage()` 返回 `{}`，**截图留档用 `renderRegion`**，不依赖屏幕。


## 13. 图面文字不叠字：真实锚点 + 可行性探针（2026-12-09 补）

**事故**：原理图全图缩略看着干净，放大到单个键位后每键 3–4 处叠字（矩阵区 83 处），而旧的包围盒断言全绿——因为位号/值文字根本不在断言里。

### 13.1 位号/值的锚点是读回来的，不是经验框

位号/值是 `ISCH_PrimitiveAttribute` 图元（`key="Designator"` / `"Name"`），锚点 = 左下角（align 3），**偏移是每种符号的常量**（同型号 24 颗完全一致）。用 `attr_text_offsets.py --session` 读回，不手填：

| 符号 | 位号偏移 | 值偏移 | 备注 |
|---|---|---|---|
| R | (−10, +5) | (−10, −15) | |
| C / D | (−10, +10) | (−10, −20) | |
| SW | (+15, −5) | (+15, −15) | 值是模板 `={Manufacturer Part}` → 显示 `MX1A-11NW` |
| J1 / LCD1 | (−25, +65) | (−25, −75) | |
| U1 | (−75, +130) | (−75, −155) | 值显示 `2.4GHz` |
| U3 | (−25, +40) | (−25, −40) | 值落在引线端点高度 → 要单独挪 |
| Q1 | (+30, 0) | (+30, −10) | |

首版经验框（字高 9、ASCII 0.55）**虚胖 1.5 倍，把 6 条好布局误报成叠字**。字宽标定值（渲染图隔离量 4 条一致）：字高 **6**、ASCII 字符 **6**/全角 **12**（数字/小写实际 4.0、大写 6.5）。

### 13.2 网标不是独立图元

网标 = wire 端点的 `key:"NET"` 属性，锚点 = 引线端点，rotation 0/90/180/270。**竖排 rot 90 与 270 的字都从端点向上伸、贴引线左侧**（270 因避免倒置而翻转）——首版把 270 算成向下伸，方向反了。Source 层没有读网标的接口，读回靠 `wire_sch.build()` 的 `zip(wires, labels)`。

### 13.3 断言与它的变异（`zone_layout.py --selftest`，25 条）

`check_text_overlaps`：位号/值/网标文字框两两不相交（相贴不算）。每条 selftest 对应渲染图上真实出现过的叠字；**14 个反向变异全部命中预期用例**（`Temp/.../s47/verify_mutations.py`，不入库，清单见下）。

- **T8 曾写得偏窄**：只钉「D 位号 × K 竖标」一类，把 D 网标清空的变异全绿漏网。现钉四类根因都在场。
- **变异锚点要逐字符核**：锚点少一个 `}` 时 `count==0`，脚本若不 assert 就等于没变异却报「全绿」。变异脚本必须 `try/finally` 还原 + 断言锚点命中恰为 1 + 还原后核验 + **预期用例名必须命中**（M1 首版把预期写成 T10e，而 M1 改的是探针夹具几何，T10e 本就不该红——预期填错等于没验）。
- selftest 的分母从 `case(` 登记数算，不手抄；登记式逐条 `try`，单条异常记失败不中断。
- **分母要和文件里的登记数对账**：2026-12-09 拼接脚本窗口只截到 `_t14` 之前，新加的 T14c 落在窗口外——片段改对、窗口没覆盖、每一步都返回成功，用例从未进文件。→ 拼接后必须「片段用例名集合 == 窗口内用例名集合」且「selftest 分母 == 文件内 `case("T` 计数」。

| 变异 | 改了什么 | 预期变红 |
|---|---|---|
| M1 | 探针夹具 D 出脚方向改 top（回到旧竖排模型） | T8, T10d |
| M2 | 横标 rot180 方向算反 | T10e |
| M3 | 重叠判定恒假 | T3 |
| M4 | D 实际偏移比参数多 20（三处同改） | T9 |
| M5 | 占位宽算成负、断言失效 | T9 |
| M6 | 引线自检问题数恒 0 | T10f |
| M7 | 列距失效 | T9 |
| M8 | 文字框比较去掉同页判断 | T14d |
| M9 | 器件比较去掉同页判断 | T14b |
| M10 | 区块间隙比较去掉同页判断 | T14c |
| M11 | `check_pages` 恒返回空 | T14 |
| M12 | `page_doc` 不按页过滤 items | T13 |
| M13 | 输入结构校验失效 | T15 |
| M14 | `--placement-meta` 多份合并失效（只认第一份） | T16 |

M8 是加变异时抓到的**真漏网**：`check_text_overlaps` 的同页判断此前没有任何用例把守（去掉后 22 条全绿），补 T14d 后触发。
M8 是加变异时抓到的**真漏网**：`check_text_overlaps` 的同页判断此前没有任何用例把守（去掉后 22 条全绿），补 T14d 后触发。

### 13.4 可行性探针：`matrix_feasibility(列距, 行高, SW–D 偏移, 值是否显示)`

**方案提出前先算可行解个数，0 解不标推荐。探针的网标模型必须与实际画法同源。**

> **订正（2026-12-09 16:40）**：本节此前的标定（偏移 50–55 → 0 叠字、行高 75、列距 70、最小占位 455×296）出自探针里**手写的一份网标模型**——把二极管 D 的网标建成「竖排 90、K 在左、ROW 在右」。而 `wire_sch.build` 的真实画法是 D **左右出脚、网标横排**：`ROW0` 在左端点向左伸（rot 180，框 `x[−54,−30]`）、`K00` 在右端点向右伸（rot 0，框 `x[30,48]`）。方向、排法、左右三样全错（渲染图 `zoom_sw00_d00.png` 核实）。下表为按真实画法重扫（10 栅格全组合 72 解）的结果。过程记录 §三十一 是当时的记录，不改写，订正见 §三十三。

| SW–D 偏移 | 真实画法下的结果 |
|---|---|
| 30 / 40 | **0 解**（行高、列距拉到多大都撞） |
| ≥ 50 | 0 叠字，但须同时满足 **列距 ≥ 110** 且 **行高 ≥ 偏移 + 30** |

- **真实可行窗口**：偏移 ≥ 50 ∧ 列距 ≥ 110 ∧ 行高 ≥ 偏移+30。最小可行解 **列距 110 × 行高 80 × 偏移 50 → 占位 673×311**。
- **列距下限 110 与偏移/行高无关**：列距 90 时相邻列 D 的横排网标 `ROW`（左列右伸）与 `K`（右列左伸）落在同一水平线上相交（20 处）。旧标定「列距 70 是布线下限」只说明了 60 会撞引线，没算网标。
- 旧布局 (70,60,30) 在真实画法下 **84 处**叠字，四类根因：`位号:D#|网标:K#` 24 / `值:SW#|网标:COL#` 20 / `位号:D#|值:SW#` 20 / `网标:K#|网标:ROW#` 20——与过程记录 §三十 的渲染发现逐类一致。旧模型报 108 处且种类不同。
- **「单页 A4 无解」结论仍成立且更强**：最小可行占位 673×311 比旧标定 455×296 更大，而原矩阵区块只有 440×264，旧标定就已经放不下。P1 右列 power/backlight 已压到 0 叠字、挤不出空间（过程记录 §三十一 的排布结论）。→ 空间不够换拓扑（矩阵单独一页），不调参数。
- **探针必须调实际画图的函数**：`matrix_feasibility` 现在内部调 `wire_sch.build` 取网标（T10e 把「同源」钉成断言：D.1 rot 180、ROW 框 `x[<−30, −30]`；D.2 rot 0、K 框从 30 向右），不再自建模型。「自检模型与实际画法不能是两份代码」在探针这一层同样适用。
- 探针自身的坑：`extent()` 返回 `(minx,miny,maxx,maxy)`，解包成 `x0,y0,x1,y1` 后高度算成负数、A4 判据恒真——占位必须 `assert > 0`（T9 钉占位值，M5 变异证明断言有效）。

### 13.5 图页与图框（多页方案的接口事实）

- 建页：`eda.dmt_Schematic.createSchematicPage(schematicUuid)` → 图页 UUID（beta，async）；复制页：`copySchematicPage(schematicPageUuid, schematicUuid?)`；改名：`modifySchematicPageName`；标题栏：`modifySchematicPageTitleBlock(showTitleBlock?, titleBlockData?)`（需先 `openDocument` 让焦点落到目标页）。**都不能选图框。** 2026-12-09 事故：先凭 `IDMT_SourceSchematicAddPageOptions` 的类型名猜成 `dmt_SourceProject.addSchematicPage`，该类不存在——离线格式的 `*Options` 类型名 ≠ 运行时 API，方法名必须 `doc api --class-name <类> ` 查。
- 图框是**器件**（`componentType:"sheet"`，`DeviceName` = `{"name":"Drawing-Symbol_A4","uuid":...}`），不是页面属性；工程 `default_sheet` 指向它。换 A3 = 换图框器件。
- 系统库图框符号（`lib_Symbol.search('', undefined, [], ELIB_SymbolType.DRAWING, 50, 1)`，共 25 个）：默认族 `Drawing-Symbol_A0…A5`（分类「特殊器件」）；另有 `Sheet-Symbol_*`、`Drawing_A4/A5`、`Drawing-Symbol-Sim_A4`。`Drawing-Symbol_A3` uuid `b3ee1e6e9a054ea393eb4634fec943c6`（**符号** uuid；工程里登记的是**器件** uuid，两者命名空间不同，不能直接替换）。
- 工程设置 `netLabelCrossPageConnection = True`：平级多页之间**网标直接连通**，不需要层次图页/端口。
- `.esch2` 每行是 `头JSON||体JSON|`（**行尾多一个 `|`**），解析时 `split("||",1)` 后要去掉尾 `|`；按 `||` 拆完直接 `json.loads` 会整文件报 `Extra data`。
- `lib_Symbol.search` 非空关键字当前版本抛错 → 空关键字列系统库再按 `name` 筛；`LIB_Symbol.get` 不返回画幅尺寸（只返回属性表），画幅大小**未核实**，A3 尺寸按 ISO 比例推断。

### 13.6 多页方案实测（2026-12-09 探针工程，建议由「推断可行」变「实测可行」）

在**探针副本**上跑通「建页 → 放件 → 落盘 → 销毁会话 → 重开仍在 → 跨页并网」，工作副本与正式工程未动（`P1.esch2 f36153bd` / `PCB1.epcb2 20d781e4` 前后一致）。证据 `Temp/jlc_contest/ecr003/probe_pages/out_p*.json`（不入库，结论进本节）。

| 核验点 | 实测 |
|---|---|
| `createSchematicPage(schematicUuid)` | 返回图页 uuid；**空白页自动带工程默认图框**（A4 = 1170×825，单位 10 mil），不用手工放图框 |
| 建第二页是否动第一页 | **不动**：建页 + 第二页放件后 `P1.esch2` md5 不变 → 多页方案下 P1 的 md5 仍是可用判据 |
| 落盘 | 第二页是独立文件 `<页名>.esch2`；`.eprj3` 的 `profile.sheets` 自动登记（zIndex 递增）；`--destroy` 后重开仍在 |
| 跨页网标连通（判别实验） | P2 挂 `COL0`（P1 已有 5 引脚）→ 6 引脚；挂全工程不存在的 `ZZ_PROBE_ONLY` → 独立 1 引脚网络；未触碰的 `COL1` 仍 5。**一正一反都成立，无过度合并** |

**实施时必踩的三个坑（都是「返回成功 ≠ 真成功」）：**

1. **位号冲突被静默改名。** 第二页放 `designator:"SW00"` 而 P1 上已有 `SW00` 时，`sch_SourcePrimitiveComponent.add` 返回 ok，器件被**悄悄改名成 `SW1`**，无任何报错。后果：按位号的网表/BOM/PCB 核对全部错位，而 `placed == n` 这个判据**抓不到**。→ 迁页顺序必须是「**先从源页删 → 屏障 → 再往目标页放**」；放完必须按期望位号逐个 `get` 读回，位号对不上即失败。
2. **建页后立即改名返回 `false`，是真没生效。** `createSchematicPage` 后紧接 `modifySchematicPageName` → `false`，`waitForReady` 后回读仍是默认名 `P2`（不是异步假象）。重试一次 → `true` + 回读一致。→ 建页 → `dmt_Project.waitForReady()` → 改名 → `waitForReady()` → `getSchematicPageInfo` **回读核验**。官方示例也是「写 → 等就绪 → 回读」，并提示英文名可能被归一化（比较时不分大小写）。
3. **「当前页」会漂移，`getAll()` 读的是当前激活页。** 建页/改名后焦点切走，此时 `sch_PrimitiveComponent.getAll()` 返回的是别的页（探针里读到 `parts:0` 并当成 P1 基线）。→ 每次读写前 `ensure_sch_active`/`openDocument` 明确激活目标页，并用返回的 `uuid`/`name` 核对，不信「上一步停在那一页」。

**接口事实（`doc api --class-name DMT_Schematic --method-name <m>` 核过）：**

- `modifySchematicPageName(schematicPageUuid, schematicPageName)` —— **uuid 在前**。首版探针写成 `(name, uuid)`，查文档后才改。
- `copySchematicPage(schematicPageUuid, schematicUuid?)`、`deleteSchematicPage(schematicPageUuid)`、`reorderSchematicPages(schematicUuid, schematicPageItemsArray)`。
- `dmt_Project.waitForReady(projectUuid?, timeoutMs?)` —— 建页/改名/删除后工程树异步刷新，读到旧值先等它。
- `doc api --class-name X` 只列方法名和注释；**参数要看 `--method-name`**。`--name` 不是有效参数（会被当别的作用，返回的仍是类清单）。
- `eda.sch_Netlist.getNetlist('Protel2')` 返回**按网络分组**的文本网表（编辑器内核算的，跨页连通的权威读数）；默认 `JLCEDA` 格式连接关系在 `components[].pins` 里、没有顶层 `nets`。枚举值传 `'JLCEDA'`，传成员名 `'JLCEDA_PRO'` 抛 `INVALID_PARAM`。

**Protel2 网表格式（写错两次才对，解析器对未知形态必须抛错）：** 器件段与网段都用 `(`/`)` 逐段包裹，每段是 **`(` → 空行 → 名字 → 空行 → 内容行 → `)`**。器件段以 `DESIGNATOR` 键行开头、下一行是位号；网段首行（去空行后）是网名，其余每行首个 token 是 `位号-引脚`。①按想象的 `(NET(pins))` 写正则只解出 2 个网；②没去段内空行，网名读成 `''`。旁证：解析出 54 网 / 187 引脚，与 P1 的 187 根导线数吻合。

**对脚本链的影响（选多页方案时要改的范围）：** `rebuild / wire / read_sch / verify / render / sch_drc` 全部按**单个** `pageName` 寻址，放置清单与网表顶层也只有一个 `pageName`。多页 = 放置清单与网表**按页拆分** + 各脚本**按页循环**；位号在工程内必须唯一。

### 13.7 分页模型（2026-12-09 用户决议：矩阵单独一页）

**决定**：矩阵 48 颗（24 SW + 24 D）移到第 2 页 `P2`，其余 21 颗留 `P1`。P1 的 21 颗坐标相对**当前 `zone_plan()`**（12-09 分区重排后）不变；相对重排**前**的登记清单已有 14 颗变了（R5/R6/R2/R3 的 x 190→230 等），旧清单本来就没与 `zone_plan()` 同步——「不变」要说明相对谁。设计信息可见性/拓扑类决策交用户，本次四选一（接受叠字 / 单独一页 / 隐藏 SW 值 / 缩字号）由用户选定单独一页。

**坐标（P2，单位 10 mil，图框 A4 1170×825）**：列 `x = 240 + c·110` → 240…790；行 `y = 660 − r·80` → 660/580/500/420；D 在 `y − 50`。区块 bbox `[170, 300, 880, 740]`，边框 rect `(165,295) 720×450`。页内 0 叠字、无越界（真实读回数据核过）。

**模型要点（`zone_layout.py`）**：

- `put(d, x, y, zone, page="P1")`；`items[].page`、`zones[key].page`（缺省 P1）。
- **所有两两比较只比同页**：器件×器件、区块×区块间隙、文字框×文字框三处都要判。分页首版只改了区块间隙，P1 的 U1/U3/R3 与 P2 同坐标区域的矩阵件被比出 **37 处假重叠**。→ T14b/T14c/T14d 各守一处，M8–M10 各破一处。
- `check_pages(plan)`：位号全工程唯一 / 每颗恰属一页且页非空 / 器件页 = 所属区块页（T14，M11）。
- `build_titles(zones, page)` 单一实现：`--titles-out` 与 `--pages-out-dir` 都调它。此前 `--titles-out` 是一份并存的旧实现，结果今天相等，但同一规则不留两份代码（T13 钉两份输出逐项相等）。
- 输出约定：`--out` / `--titles-out` 恒为 **P1**（兼容现有 G3-12 命令行）；`--pages-out-dir <dir>` → `<dir>/放置清单_<页>.json` + `区块标题_<页>.json`。多页而未给 `--pages-out-dir` → 只写 P1 并打 warn（**不静默**）。页名只允许 `[A-Za-z0-9_-]`，否则 rc 2。
- **按页读回的输入都接受多份**：`--placement-meta` / `--comps` / `--attr-offsets` 均为 `nargs="+"`，按位号合并（`_merge_by_designator`）；同一位号在多份里内容不同 → **rc 2** 并点名（不静默取后者）。单文件行为不变（旧命令兼容）。`--netlist` / `--geometry` / `--lib-devices` 是全工程一份，保持单文件。判别力要点：T16 的两份清单**各含一半位号**，只有真合并才齐——若两份都含同一半，「不合并」与「合并」都报缺料，变异 M14 会漏网。
- **`--lib-devices` 尚未接入门禁**（缺口登记）：帮助文本提到的 `lookup_devices.py` **不存在**，现有名单 `Temp/.../lib_devices_by_lcsc.json` 是 12-09 临时探针产出、未入库。写门禁命令前先 `ls` 核脚本存在——本次差点把不存在的文件写进 G3-12。
- **门禁再生输出不进仓库**：G3-12 的 `--out` / `--titles-out` / `--pages-out-dir` 指向 `{project}/regen/`，`.gitignore` 已加 `examples/*/regen/`。此前 `*.regen.json` 直接落工程目录且无忽略规则，只因为该门禁从未跑到写盘那步才没污染工作区。
- **输入结构校验**：合法 JSON 但不是该参数要的东西（把位号锚点喂给 `--netlist`）→ **rc 2** 并点明实际顶层键，不再在深处 `KeyError` 崩溃成 rc 1（T15，M13）。

**已知保守行为（登记，未改）**：不带 `--comps` 时标题带退回「fullBBox 顶 + 引线 + 网标」，对左右出脚/朝下出脚的无源件偏严（R5 在真实坐标 y=770 下报 796 > 778；SW00–05 报 688 > 678）；且 `main()` 只对 `pins` 非空的器件算 `pin_tops`。门禁命令必须带 `--comps`。真实模式下 R5 余量仅 4（顶 774 vs note 底 778）。

### 13.8 脚本自测与反向变异纪律（2026-12-10 #52 独立 agent 不知情审查沉淀）

**背景**：2026-12-10 让一个**完全不知情**的独立 agent（只给文件路径与「找 bug」指令，禁读 references/ 与过程记录、禁 git log/diff、禁联网）审脚本链，报出 38 个真实缺陷（严重 8 / 中 21 / 轻 9）。而此前 **11 个 `--selftest` 全部通过**。

**元发现（比 38 个缺陷本身更重要）**：selftest 全绿仍放走 S-01/S-05/S-06/S-07/S-08 五个严重缺陷，根因两条：

1. **selftest 只覆盖纯函数层** —— `main()` 的拼装 / 打印 / 报告写入 / 退出码整层零测试。
2. **用例构造了被测代码不可能产生的输入形态** —— S-08 的 JS 与 Python 判据互相矛盾，两侧各自全绿。

**S-01（本次事故的直接教训）**：把 `main()` 的判定逻辑抽成纯函数时，只替换了部分打印行，漏掉两行引用旧局部变量 → `verify_sch.py` 的 `main()` 引用 5 个从未定义的变量（`mism`/`no_pin`/`count_diff`/`missing_nets`/`unnamed`）→ 任何运行都 `NameError`、`--out` 报告永远写不出。而我写的「残留旧变量」断言清单本身不完整（只查 `len(wires)` / `len(pins)` / `len(want)` / `wires, pins = ...`，没查裸变量名），所以补丁通过了自检。

**纪律**：

| # | 纪律 | 触发场景 / 反例 |
|---|---|---|
| 1 | **stale 断言清单必须含裸变量名** | 只查 `len(x)` / `a, b = ...` 会漏掉裸变量引用（S-01）。用 `scan_undefined.py` 做 AST 扫描兜底 |
| 2 | **纯函数用例测不到 `main()` 里的调用** | 删掉 `main()` 里的调用后纯函数用例照绿（MRD2 / MRD13 / MR8 三处漏网）→ 跨层改动必须补 `main()` 层用例 |
| 3 | **变异预期方向必须先推演** | 变异产生漏报还是误报，决定它该让哪条用例红。方向判反表现为假「漏网」（MDC6 / MP3 首版） |
| 4 | **等价变异直接删** | `json.JSONDecodeError` 是 `ValueError` 子类；删掉某检查后第二道防线仍拦 → 行为一字不变。留记录说明为何不配 |
| 5 | **变异没触发先怀疑变异构造** | 锚点只替换 `if` 前半段 → `elif` 支悬空 → 语法错 → selftest 崩溃 → 「无汇总行」的假漏网。变异后必须 `compile()`（JS 用 `node --check` 包装体） |
| 6 | **JS 变异不能写 `pass;`** | 那是未定义标识符抛 `ReferenceError`，被外层 try/catch 吞掉后反而给屏障字段赋了错误字符串。用 `void 0;` |
| 7 | **substring 断言陷阱** | 查的子串必须是报文里真实存在的片段：查 `"短路"` 而报文是「冗余，非短路」；查 `"不会"` 而报文是「该页会完全不被读回」 |
| 8 | **用例名必须与实际测的一致** | 名字说测 dup 实际测 extra = 声称测到的没测到（DJ4 / DJ5 / DJ13 三处） |
| 9 | **计数判据用多重集** | `got < want` → missing、`got > want` → dup。去重计数在「两条相同文本」时误判（②电源与③主控的 note 都是「无」→ 装饰完全正确却判失败、卡住流程）。JS 用 `new Set` 去重算期望、Python 用未去重 `len()` 比对，是同一处错的两半 |
| 10 | **归属判据要过滤** | 文字清理有 `isMine` 三层判据，矩形清理却全删 → 用户自建矩形被静默删除且无报告，数量恰好抵消时计数仍「对得上」。补 `isMineRect`（按 `getState_Color` 过滤，接口名查 `doc api`，不猜） |
| 11 | **kind 按内容推断** | 按下标奇偶推断 kind 在条目数不固定时必然错位（说明文字变 11 号粗体、标题变 9 号常规），而回读校验只比内容与条数照样全绿 |
| 12 | **双向一致性** | `--page` ⊆ 清单页只查一个方向 → 给了 2 份清单而 `--page` 只写 1 页时检查通过、只读 1 页而 exit 0 |
| 13 | **EDA 返回 key 少于请求** | 只遍历 `res.items()` 做 `__err` 检查 → 请求 3 颗读回 1 颗时 `bad` 为空、exit 0。必须把未返回的 key 补记为失败 |
| 14 | **单页参数配多页要 rc 2** | `--designators` 是单页用法，配多个 `--page` 无法确定位号归属 → rc 2，不静默只读第一页 |
| 15 | **空的兜底分支不配用例不配变异** | 推演不可达的分支（口径漂移探针）配不出独立判别力；留着只为「口径变了要报出来而不是静默 continue」 |

**AST 扫描器开发踩的坑（`scan_undefined.py`）**：`ast.iter_child_nodes` 判 child 是不是 `FunctionDef` 是错的 —— `body` 字段展开后是一条条语句而不是 `FunctionDef` 本身，内层函数体会被整个遍历进来（首版 325 条假阳性）。必须按**字段名**跳 `body`；另需处理推导式独立作用域、lambda 体内套推导式。4 轮迭代 325→47→10→6→**1**。

**反向变异执行纪律**：`try/finally` 还原 + 锚点各命中恰 1 + 还原后 md5 核验 + 预期用例名必须命中 + 变异后 `compile()` 校验。变异脚本解析失败行时要用**整行**（`--selftest` 的用例名含空格，正则 `\[FAIL\]\s+(\S+)` 只取第一个 token 会让 expect 永远匹配不上，表现为假漏网）。

**本轮基础设施**（入库）：`scan_undefined.py`（AST 未定义名扫描）、`e2e_stub.py`（EDA 层打桩器，让 `main()` 层用例不连真 EDA）、`js/decorate_sch_selftest.js`（用假 `eda` 跑**真实 JS 源码**，不改 JS 一行）。

### 13.9 跨脚本共性缺陷（2026-12-10 #59，独立审查 38 项的剩余部分）

**S-01 同型事故的第二次出现**：独立审查报的 38 项之外，本轮又抓到 3 个 —— 其中两个是同一根因。

| 编号 | 脚本 | 缺陷 | 根因 |
|---|---|---|---|
| 第 39 | `set_bom_flag.py` | `main()` 用 `io` 但 import 区没有 → 任何非 `--selftest` 运行 `NameError` | selftest 8/8 全绿，因为 `--selftest` 在 `parse_args` 之后就 `return`，压根走不到那行 |
| 第 40 | `sch_pages.py` | 空清单 + 空网表 + `--netlist-out-dir` 时走到兜底分支，报「内部不一致：页 P1 有器件却没拆出网表（check_split ⑤ 应已拦下）」—— 报文三处假 | ⑤ 有 `if nets` 守卫，网表空时压根不查；空清单时 P1 一颗器件都没有；这其实是输入问题 |
| 第 41 | `set_bom_flag.py` | `sys.stdout = io.TextIOWrapper(sys.stdout.buffer, ...)` 换掉对象后旧 wrapper 被 GC，`__del__` 会 close 底层 buffer → 同进程后续任何 `print` 抛 `ValueError: I/O operation on closed file` | 补了 `import io` 只修好第 39 个，坏写法本身还在；B10 用例真跑 `main()` 才挖出来 |

**第 41 个缺陷的修法**：改用 `sys.stdout.reconfigure(encoding=..., errors=...)` —— 原地改编码，不换对象、不 close。全仓库只有这一处 `TextIOWrapper`（grep 核过）。

**M-21**（`attr_text_offsets.py`）：`--page` 在 `--from-attr-json` 路径被**完全忽略**。给了 2 份 JSON 只写 1 个 `--page` 也照样全量合并；用户以为按页对应了。修法：`check_page_arity(n_files, pages)` 纯函数，份数 ≠ 页数 → rc 2。离线路径不按页拆分，能判定的只有份数与页数是否一致（JSON 里没有页名字段，不猜）。

**M-15 / L-06 / L-07**（`create_sch_page.py`）：

- **M-15**：幂等分支用**全工程**图页清单找同名页，不看 `--schematic` → 另一张原理图里已有同名页时返回一个属于别张原理图的 uuid。修法：把「取原理图 uuid」提到幂等判断**之前**，逐个候选回读 `getSchematicPageInfo` 的 `schematicUuid`，不属于目标原理图的记入 `sameNameInOtherSchematic` 并继续找。⚠ 页清单项里**没有** `schematicUuid` 字段，必须 `getSchematicPageInfo` 才知道；info 读不到（抛异常）时 owner 未知 → **不排除**（未知 ≠ 属于别张）。
- **L-06**：`--tries 0` 被 JS 的 `a.tries || 3` 兜底成 3 —— 用户显式写「只试一次」反而试 3 次。修法：Python 侧 `--tries < 1` 直接 rc 2；JS 的 `|| 3` 保留（只防 args 缺字段）。
- **L-07**：页名大小写策略与 `ensure_sch_active` **相反** —— 建页用 `toLowerCase()` 不敏感比较（官方示例如此），激活用 `===` 敏感比较 → 建页时接受 `p2` 与 `P2` 等价，后续激活必找不到。修法：新增 `caseExact` 字段，建页/幂等两条路径都算；`verified` 但 `caseExact=false` → rc 1 并点名（**不静默当成功**，让「EDA 归一化成小写」显式暴露）。

**L-09**（`eda_cli.py`，六个调用脚本全部受影响）：`invoke` 末尾 `return env["value"]` 在信封 `ok=true` 但**没有 `value` 键**时抛 `KeyError`；调用方全都只 `except CliError` → `KeyError` 逃出去变未捕获异常或 rc 1，被门禁当成「设计不通过」，而真实原因是「EDA 没给结果」。修法：缺键时抛 `CliError` 并保留信封原文。**探针确认**：只有「缺 value 键」会 KeyError；`value` 为 `null` / `0` / 空串 / 空列表都是合法返回，不动它们 —— 判据必须是 `if "value" not in env`，**不能**用 `not env.get("value")`（ME2 变异专门验这条）。

**新增纪律**：

1. **用假实现替换被测函数时，要确认被替换的那层是不是判据所在层**。E7 首版用假 `run` 直接返回 `{"ok": false}` 信封，绕过了**真 `run` 的 ok 检查** → 测的是假实现；ME1 变异时 E7 假红才暴露。修法：让**真 `run`** 跑，只把 `subprocess.run` 换掉。
2. **变异没触发先怀疑变异构造，也要怀疑用例判据太宽**。MC1 首版「删掉 `--tries<1` 守卫」后 CS1 仍绿 —— 因为判据只查 `rc == 2`，而删掉守卫后会走到真 EDA，`SESSION_NOT_FOUND` 也给 rc 2。判据必须含报文（`"tries" in err and "SESSION_NOT_FOUND" not in err`）。
3. **公共模块也要有 selftest**。`eda_cli.py` 是 13 个脚本的公共依赖，此前零自测；L-09 一处坏，六个脚本全 rc 1。现补 12 条（E1–E12）。
4. **假 eda 建模要照真实语义**。CP12 首版 `renameRet: false` 时假 `eda` 仍改了页名 → 回读一致 → `verified` 恒 true，重试路径测不出来。真实 EDA 返回 false 时页名不变，夹具必须照此建模。

### 13.10 DRC 页覆盖 + 布尔门禁 + 栅格约束（2026-12-11，#49 重放挖出，同日经第 48/49 个缺陷重写）

本节的缺陷同源：**都是「报告说通过、实际有一类问题没被验到」**，或反过来——**「核实工具自己错了，把对的设计判成错的」**。

#### 第 42 个缺陷（【结论已被第 48 个缺陷证伪】，保留原文作教训）：`sch_Drc.check`「恒查第一页」

> ⚠ **下面「实测」表格与结论是错的。** 官方 DRC 查的是全工程；P2 不出现只因为 P2 没有违规。错因与证据见本节「第 48 个缺陷」。
> 保留原文是为了记住**探针是怎么骗过自己的**：四路探针都只操纵「激活页 / 页序 / 标签页」，观测「返回里出现谁的 sheet」，
> 却**从未在 P2 上制造任何违规**——在「查全工程」与「恒查 P1」两个假设下，观测完全相同，实验**没有区分力**。

**实测（2026-12-11 四路探针，全部失败）**：

| 尝试 | 做法 | DRC 返回的 `primitives[].sheet` |
|---|---|---|
| ① | 交替 `ensure_sch_active` P1 / P2 | 恒 `9a483117dc9ea61f`（P1） |
| ② | `reorderSchematicPages` 把 P2 排第一 | 恒 P1（reorder 本身 `ok=true` 且回读生效） |
| ③ | 关掉 P1 标签页、只留 P2 | 恒 P1（`getSplitScreenTree` 确认 P1 已不在标签页） |
| ④ | P2 排第一 + 激活 P1 / 激活 P2 | 恒 P1 |

- 官方文档写「DRC 作用于当前激活的**原理图**」，**实测只覆盖第一页** —— 文档与行为不符。
- `sch_Drc` 只有 `check` 一个方法、**无页参数**（`doc api --class-name SCH_Drc` 核过）；`check(false, false, true)` 返回 `None`。
- **记忆条目「`sch_Drc.check` 取当前激活页」是错的**。按它实现的逐页激活没有生效。
- 后果：多页工程里 P2 的 DRC 结论被 P1 完全遮蔽。本次 P1 与 P2 的 `violations` **逐字节相同**，22 条目标全是 `R1/R2/R3/R6/C1/C2/C3/GND/U1.*/J1.*`，**无一条 `SW`/`D`** —— P2 的 48 颗器件一条没查。
- ~~推论：唯一可用证据是返回里的 `primitives[].sheet`~~ —— **错**（第 48 个缺陷）。`sheet` 是「违规图元所在的页」，没违规的页不出现；它只能作旁证，不能当覆盖的依据。

**修法（方案 A，用户 2026-12-11 选定）**：`sch_drc.py` 两阶段 ——

1. **阶段一**：逐页激活并收集**全部**原始返回（不判定，先把证据凑齐）。覆盖判定必须等所有页跑完：边跑边判会把「P1 有违规」误当成「P2 也验过了」。
2. **阶段二**：`split_by_page` 按 `primitives[].sheet` 拆本页/他页/未知；`judge_coverage` 靠本次返回的 sheet 并集反推本页是否被查到。

判据从严（宁可误报不漏报）：

- 一条违规的 sheet 集合**含**本页 → 算本页（含「本页+他页混合」，混合算本页）
- 任一图元**缺** `sheet` / `primitives` 非列表 / 空列表 → 归属**未知**，未知一律算本页
- 页清单里找不到本页 uuid → 判未覆盖
- ~~多页工程且 DRC 零违规 → 判未覆盖~~ —— **错**（第 48 个缺陷）。这条把「P2 干净」误读成「P2 没查」，是假红；现行判据见下。
- **单页工程** → 必然覆盖（这条让干净的单页工程不误报）
- 页清单读取失败（`pagesErr`）→ rc 2（少一道证据不能装作有）

**未覆盖必须让总结果不通过**（rc 1）并写进报告的 `drc_uncovered_pages` —— 没验过的页不能算通过。门禁新增 **G3-15「DRC 页覆盖」**（`drc_uncovered_pages` 为空；字段缺失也算失败，旧版报告不能当覆盖了）。已双向验证：真实报告下失败并点名 P2，清空后通过。

~~**P2 的 DRC 缺口是 EDA 接口能力限制**~~ —— **不存在这个缺口**（第 48 个缺陷）。16:50 的评审记录 `G3_原理图评审_20261211_1650` 保留作证据链，已加「已被取代」横幅。

selftest 30 → **44/44**（D31–D44）；反向变异 **MD1–MD11 11/11 命中**。MD8 挖出一条真缺口：D34 只测纯函数，测不到 `main()` 里 `mine_strict = mine + unknown` 那行被删 → 补 **D44**（纪律「纯函数用例测不到 `main()` 里的调用」再次生效）。

#### 第 48 个缺陷：官方 DRC 查的是【全工程】——第 42 个缺陷的结论被证伪（2026-12-11）

**起因**：按第 42 个缺陷的判据，真实图纸的 G3-15 恒红（P2「未覆盖」）。若结论为真，就必须删页 / 重排页序绕路。按纪律「新方案先跑可行性探针，输出可行解个数」，先验证结论本身。

**带阳性对照的探针**（探针副本，不动工作副本；每次用唯一新目录，不删除任何东西）：

| 实验 | P2 上有已知违规？ | DRC 返回 |
|---|---|---|
| S0 两页原样 | 否 | n=1，只出现 P1 的 sheet |
| S1 P2 放一颗不连线的 1N4148W | 是 | **同一条 `CHECKFLOATPIN` 里出现 P2 的 sheet**，targets 含 PRB1×2 |
| S2 再把 P2 排首位 | 是 | 同 S1（页序无关） |
| S3 删掉 P1，P2 成唯一页 | 是 | P1 的违规消失；`CHECKFLOATPIN` targets 21 → 2 |
| S4-1 P2 放一段离栅格导线（P1 干净） | 是（非悬空类） | `NETOBJECTONGRID`(sheet=P2) + `SHOWFLOATING`(sheet=P2) |
| S4-2 P1 也放一段对照 | 是 | 两条 `NETOBJECTONGRID`，sheet 分别 P1 / P2 |

**结论**：`primitives[].sheet` 是「违规图元所在的页」。DRC 查全工程；P2 以前不出现，只因为 **P2 没有违规**。可行解个数 = 1，不需要任何绕路。

**现行覆盖判据**（`sch_drc.py`，`judge_coverage`）：

- `covered = 页 uuid 拿到 ∧ DRC 执行前本页在会话里读回的 part 数 == 显式预期`
- 预期用 `--expect-parts 页名=正整数` 显式给；**多页工程不给即判未覆盖**（不设默认值、不恒真）
- 预期值**必须来自读回**（`ensure_sch_active` 返回的 `parts`），不能抄网表 `pin_plan`——那是意图，且跨页网两边都列
- 读回 0 / None / bool / 字符串 / 负数 → 未覆盖（`ensure_sch_active` 的读回以前被直接丢掉，现在它是唯一正面证据）
- 返回里的 sheet 只作旁证（`sheet_seen_in_violations`）

**教训（比缺陷本身更重要）**：

1. **探针必须带阳性对照。** 「我做了 X，返回里没有 Y」不说明 Y 不被查——得先造一个 Y 必然出现的样本。
2. **别把「没报」读成「没查」。** 先问：这个页面有没有东西可报？
3. **假红会遮住真问题。** 第 49 个缺陷一直都在，只是被「P2 未覆盖」盖住了。
4. 被证伪的结论**不要删**，标注保留——下一个人（或下一个 Agent）会从记忆里把它捞回来。

#### 第 49 个缺陷：布尔门禁是【全工程】值，按页过滤后否决了干净的那一页（2026-12-11）

**现象**（第 48 个修复后 17:25 真实复现）：P1「违规 1 条已豁免 → 通过」；P2「违规 0 条 → **未通过**（布尔门禁 False）」。

**根因**：`gate = sch_Drc.check(strict=true)` 是全工程布尔值，`violations` 也查全工程。旧判据 `gate_veto = gate False ∧ 本页 0 行`——
「本页 0 行」只说明**本页没有违规**，而 `gate=False` 完全可以由**他页一条已豁免的 warn** 解释。S-07 的「数组空才否决」是对**单页工程**写的，按页过滤后不再成立。

**现行判据**（`judge_drc_page(..., raw_total=...)`）：

- `gate_veto = gate is False ∧ 过滤前【整个工程的原始数组】为空`——门禁说没过，数组却给不出任何解释
- `main()` 传 `raw_total = len(mine)+len(other)+len(unknown)`；`raw_total=None` / 畸形值回落本页行数（单页语义不变，从严）
- 门禁不能无条件否决：它不知道 Python 侧的豁免（否则豁免机制作废）

**验证纪律在这里救了一次**：纯函数用例 D64–D68 全绿之后做反向变异，发现 **M5「`main()` 不传 `raw_total`」在 56 条下全部存活**——
因为 e2e 桩的 `ret()` 默认 `passed=True`，现有 `main()` 用例里门禁从不是 False。补 **D69**（`main()` 端到端：`passed=False` + P1 一条已豁免 warn + P2 干净 → 两页都通过 rc 0）后才被杀。
**「纯函数用例测不到 main()」+「变异没触发先怀疑变异构造」** 两条规则同时生效。

门禁同步加严：G3-15 断言 `pass / drc_covered / gate_veto / 两页读回数`，G3-03 追加 `pass / gate_veto`。旧报告（P2 未覆盖、`gate_veto=True`、无读回字段）在这些断言下必红——这是门禁的天然变异样本，不用另造。

#### 第 43 个缺陷：`zone_plan()` 阻容锚点 y 不在 10 栅格

**取证**：`#49` 重放后 P1 DRC 新增 **21 条 `NETOBJECTONGRID`**（7 颗器件 + 14 个网标）。对照 12-05 的 `examples/keyboard/evidence/DRC_P1_分区后.json`（只有 1 条 `CHECKFLOATPIN`）→ **本次新出现，不是历史遗留**。

**根因**：

- 0805 阻容符号的**引脚 `rel_y = 0`** → 锚点 y 不在 10 栅格 = 引脚不在栅格 → DRC 报
- `zone_plan()` 里 USB/电源区的 y 是**按符号高度手调**的（间距 36、`y=706/712/666/676/698/734/662`）
- 矩阵区（P2）本来就按 10 栅格设计（列距 110 / 行高 80 / 偏移 50）→ 零违规

**`NETOBJECTONGRID` 报的是「网络对象」**（引线端点/网标），不是器件锚点本身：原始返回的 `primitives` 只有 `primitiveId`/`sheet`/`name`，**没有坐标**。

⚠ **两个被推翻的假说**（别再走这两条路）：

- ❌「判器件锚点」—— J1 锚点 `y=705` 不在栅格却**不报**
- ❌「只判接网引脚」—— J1/LCD1/U1/U2 的接网引脚同样不在栅格却**不报**

J1 保留 `705` 的真实原因：它的引脚 `rel_y` 是 **5 的奇数倍**，`705+5=710` 落栅格。

**修法**：电源区三列同列间距统一 **40**（`>= 36` 是无源件纵向堆叠的文字框下限），y 全取 10 的倍数 —— `C1/C2/C6 = 710/670/630`、`C3/C5 = 700/660`、`R1/C4 = 680/630`；USB 区 `R5/R6/R2/R3 = 770/730/700/660`。

⚠ **空间不够换拓扑，不换参数**：首版试 `C1=720`（与 C2 间距 40）→ `VBUS`/`GND` 网标立刻相撞；试 `C1=710/C2=680`（间距 30）→ `C1` 值撞 `C2` 位号。**必须实跑 `zone_layout.py` 的文字框断言，不能凭目测**（最终方案 0 处重叠）。

**防回归**（selftest 25 → **28/28**）：

- **T17** 阻容锚点全在 10 栅格（判据用 `zone_plan()` 真实输出，不手抄坐标表）
- **T18** 电源区同列纵向间距 >= 36
- **T19** J1 锚点保持 `(90,705)` —— 钉住它，防止有人「顺手栅格化」把 705 改成 710/700 反而出问题

反向变异 **MZ1–MZ5 5/5 命中**。

**变异构造的两条教训**（本轮新增）：

1. **摘掉判据可能得到恒真断言**。MZ6 首版「把 T17 的栅格判据改成 `if False`」后 T17 仍绿 —— 因为当前数据本就全在栅格，`bad` 恒空，`expect(not bad)` 恒真。**绿是正确行为，不构成漏网**；此时该做的是「让数据出现违规」而不是「摘判据」。
2. **自指变异不算证据**。MZ7 首版把「数据改坏 + T17 自己的判据 `or`→`and`」组合起来期望 T17 红 —— T17 用自己的判据查数据，判据被改坏后自然查不出坏数据，绿是必然。`or` 判据的判别力已由 MZ1 证明（MZ1 的 `R6=(230,734)` 正是**单轴**非栅格：`x=230` 在栅格、`y=734` 不在；`and` 版会漏掉它）。

### 13.11 按页跑 `wire_sch.build` + 属性文字挪位（2026-12-11，#49 重放挖出）

#### 第 44 个缺陷：`zone_layout` 把两页器件合并喂 `wire_sch.build` → 跨页假阳性

**发现方式**：`#49` 重放完 P1/P2 后跑门禁 **G3-12**，`zone_layout.py` 报

```
wire_sch.build 自检 1 个问题（先修布线）：
['引线 SW02.1(COL2) 穿过 C6.1 的连接点 (450,630)（属网络 VBUS）——两网络会被并网短接']
```

**取证**（`Temp/.../s52/_probe_d44.py`）：

| 口径 | wires | problems |
|---|---|---|
| 合并两页 comps 跑（旧实现） | 187 | **1** |
| 按页各跑（真实画法） | 91 + 96 | **0** |

标签坐标 **187/187 逐项相同** —— 所以这是**纯假阳性**：文字框检查结论不受影响，**不需要重放、不需要改已画好的图**，只修脚本口径。

**根因**：`main()` 里 `comps_all`（`--comps` 多份合并后的全工程读回）整份喂给 `wire_sch.build`，于是它的两条断言都把**跨页引线当成同页**比对：

1. 「引线穿过它网络引脚的连接点」—— SW02.1（**P2**）的竖引线恰好压在 C6.1（**P1**，VBUS）的连接点上
2. 引线长度按「同轴最近邻间距」算，合并后邻居可能来自另一页

而 EDA 里 P1/P2 是两张独立图，**跨页引线根本不共存**。`wire_sch` 的文档注释自己写明「跨网络引线共线重叠断言**天然只比同页**」—— 前提正是「每页只喂本页引脚」，`zone_layout` 破坏了这个前提。

**修法**：新增 `build_labels_by_page(items, comps_all, geo, nets)`，**复用 `sch_pages.split_nets`** 按页拆网表后逐页跑 `build`，不另写一份拆分逻辑（探针模型须与实际画法同源）。按页拆分结果与 `sch_pages --netlist-out-dir` 的产物**逐字节一致**（P1 30 网/91 脚，P2 34 网/96 脚）已核对。

**防回归**（selftest 28 → **33/33**）：

- **T20** 跨页引线穿过它页连接点：按页跑不报（**前置断言**「合并跑确实会报」，否则夹具无判别力 → 恒真）
- **T21** 按页跑的标签覆盖两页全部引脚（不因分页漏掉任何一颗）
- **T22** 同样坐标放**同页**：冲突**照报** —— 修掉假阳性的同时不能把真阳性一起放走
- **T23** `main()` 端到端：跨页冲突喂进 `main()` 不再因假阳性 rc=1
- **T24** `main()` 端到端：同页真冲突必须被 `wprob` 阻断

反向变异 **MD44-1～5 5/5 命中**。MD44-4 首轮**全绿**，坐实一条真缺口 → 补 T24；补后首版 T24 仍漏网，根因见下。

#### 变异构造第三条教训：`rc` 是聚合信号，`rc == 1` 是弱断言

T24 首版断言 `main rc == 1`。摘掉 `main()` 里 `if wprob: return 1`（MD44-4）后 T24 **仍绿** —— 实测（`_probe_t24b.py`）此时 rc=1 来自**另一条判据**：`文字重叠：位号「C」 与 网标「K02」`。

**`rc` 是所有判据的聚合出口，`rc == 1` 分不清「wprob 阻断生效」和「别的判据碰巧也 rc=1」，属恒真式弱断言。** 改法：断言 wprob 阻断的**唯一可观测特征** —— stderr 里出现它的报文，且报文里点名「穿过」。

推论：凡是用 `rc == 1` 当「某条判据生效」的证据，都必须再核**该判据自己的报文**。

#### G3-12 现状：跨页假阳性消除后，剩 2 处真实叠字

修完第 44 缺陷重跑真实 G3-12，跨页假阳性消失，**剩 2 处真实叠字**（P1）：

| 叠字 | 坐标（文字框） | 成因 |
|---|---|---|
| 位号「TP1」 × 网标「EN」 | A=(95,320,113,326) B=(104,320,110,332) | TP1 锚点 (70,330)，位号偏移 `[25,-10]` → 落在 TP2.1 引线 + 竖网标 EN 上 |
| 值「U3=BCR401UW6-7」 × 网标「BL_SW」 | A=(575,450,641,456) B=(574,450,580,480) | U3 值偏移 `[-25,-40]` 落在 U3.1 竖网标 BL_SW（引脚 (580,460) 朝下）上 |

第二处即 12-09 过程记录里登记的「U3 Name 上移」待办（当时用探针锚点预检得 0 处，真实读回锚点下 1 处）。**第一处是本轮新出现的** —— 12-09 的预检只挪了 U3 的锚点，没暴露 TP1。

**改法候选**（`_probe_overlap_fix.py` 实算，文字框模型下）：

| 方案 | 改法 | 叠字数 |
|---|---|---|
| A-TP1 | TP1 位号 `[25,-10]` → `[25,+5]` | 1（消掉 TP1 那处） |
| A-TP1b | TP1 位号 → `[-18,-10]`（左侧） | 2（**反撞** TP1 自己的网标 BOOT） |
| B-U3 | U3 值 `[-25,-40]` → `[-25,-50]` | 1（消掉 U3 那处） |
| B-U3b | U3 值 → `[30,-40]`（右侧） | 2（**没消掉**，U3.1 竖标仍压） |
| **A+B** | 两处都改 | **0** ✅ |

写回接口：`sch_PrimitiveAttribute.modify(primitiveId, {x, y, ...})`（beta，`ISCH_PrimitiveAttributeModifyOptions` 含 x/y/rotation/key/value/keyVisible/valueVisible）。

⚠ **属性文字位置属「设计信息可见性」，改动须先经用户批准**（用户硬性要求 5），批准前不动图面。

#### #49 重放收口结果（2026-12-11）

| 步骤 | 结果 |
|---|---|
| P1 重放（`rebuild_sch`） | 21/21 放置、21/21 读回、画布+磁盘屏障全 ok；P1 md5 `1d73f764`→`49316988`，**P2 md5 `1e0a374b` 未变**（只动 P1） |
| 读回 + 符号几何 | 21 颗 / 110 引脚；9 颗已落 10 栅格，仅 J1=705 按设计保留 |
| 布线 | 91 根，errorCount 0 |
| 装饰 | 标题 11/11、边框 5/5，回读一致，md5 `3adfb70d`→`76611cd2` |
| 几何校验（两页） | P1 91 根 / P2 96 根，**全通过** |
| **DRC** | P1 违规 **22 → 1**（21 条 `NETOBJECTONGRID` 全清零，只剩 1 条已豁免 `CHECKFLOATPIN`）→ **第 43 缺陷修复真生效** |
| **DRC 页覆盖** | ~~P2 如实登记未覆盖~~ → **两页都覆盖、两页都通过**（第 48/49 缺陷修复后 17:30 重跑；`gate_veto` 均为 False，读回 21/48 == 预期） |
| 渲染 | P1 302336 B / P2 183059 B，已看图 |
| 位号锚点读回 | P1 1162 条 Attribute / 21 颗；P2 1880 条 / 48 颗 |
| **G3-14 身份核对** | 料号不一致 0 / 多 0 / 缺 0 / BOM 标志问题 0 → **PASS**（`set_bom_flag` 关掉 TP1/TP2 的 Add into BOM，md5 `76611cd2`→`26e2213e`） |
| **跨页并网**（`getNetlist('Protel2')`） | 54 网络 / 187 引脚与计划**逐项一致**；10 个跨页网络（COL0–5 各 5 脚、ROW0–3 各 7 脚）引脚数 **= 两页之和** ✅ |

**G3-14 之前 FAIL 的原因全在 ECR-003 范围**（计划已改、图未重放）：重放 + 关 BOM 标志后全部清零。

#### 13.12 重跑证据驱动自己的坑（2026-12-11，`rerun_g3_evidence.py`，不入库但规则要留）

| 坑 | 现象 | 根因 | 规则 |
|---|---|---|---|
| 第 46 个 | 工作副本本体再开工程两页 `notLoaded`，等 180s+ 不就绪；同样文件复制到别处就能加载 | EDA 按 `projectId` 存「磁盘↔编辑器双向同步」状态（`AppData/Local/LCEDA-Pro`），被 `set_bom_flag` 直接写盘后污染 | **在固定路径副本上跑**：副本 projectId 由路径决定、同一路径稳定。代价是 projectId ≠ 网表里的 → 必须生成**配套网表**（只改 projectId，nets 逐引脚不动），证据对着配套网表出。不去动用户的 EDA 全局缓存 |
| `rmtree` | `fresh_copy()` 被沙箱删除钩子拦下，rc 1 且发生在开会话之前 | 钩子把 `rmtree`/`rm -r` 改写到回收站且常失败 | **不删除任何东西**。副本存在且与工作副本**逐文件 md5 相同**就复用；不同就报错停（不替用户决定留哪份）；要换副本手工把旧目录改名挪走 |
| 渲染步 rc 2 却「两张图 > 50KB」绿 | `render_sch.py: error: the following arguments are required: --netlist` | 驱动把 `--out X.png` 放在两份网表**之前**，argparse 把网表都吃进 `--out`。而检查核的是**上一次留下的旧图** | ① 多值参数顺序：`[--netlist] + nl + [--out]`。② **产物检查必须核新鲜度**：步前把旧产物改名挪进 `_stale_<时间戳>/`（不删），检查里核 `mtime ≥ 本步开始`。「文件存在且够大」不等于「是这一步产出的」 |
| 结果未落盘 | 探针在收尾统计时抛异常，前面的观测全丢 | 删页后 `sheets_md5` 读已不存在的文件 | **结果 JSON 在收尾之前先落盘**，收尾再覆盖写；缺页记 `"<missing>"`；异常 `traceback` 进记录 |
| 误判为已知问题 | 渲染步 rc 2 被我归为「第 47 缺陷已知问题」连续两次放过 | **没读报文就套旧结论**。`render_sch` 的 `--netlist` 本就是 `nargs="+"`，第 47 缺陷说的是别的脚本 | 报文逐字读完再归类；「这是已知问题」也要有证据 |
| 预演夹具骗人 | 检查函数明明返回 `(False, why)`，预演却报 13 个变异全存活 | 夹具把 `(描述, (ok, why))` 按 `ok, _ =` 解包——**把非空描述字符串当成了 ok**；另一处把 docstring 里的同一表达式当成源码命中 | 夹具要与被测路径**同一套归一化**（照抄 `run_step` 那几行）；源码检查用 `ast`（天然排除 docstring）。**核实工具出错，会把对的判成错的，也会把错的判成对的** |
| 补丁器守卫自己错 5 次 | 「锚点命中 1」过了，后置条件却连续误拦 | 手数出现次数（`--expect-parts` 出现 2/3 次）、单行锚点天然残留、追加型片段的 old 本来就该留下 | 出现次数**从片段推导**不手数；已应用判定用「片段独有的一行」作标记；后置条件只核**本次新应用**的片段；从原始备份全量重放必须得到逐字节相同的结果 |

**相对路径**：本轮三次因 `../../../../` 多退 / 少退一级把「工作副本不存在」虚报成事实。核验脚本一律用**仓库根绝对路径**或被测脚本自己的常量（`m.WORK`），不手拼。

⚠ **`check_sch_identity --comps` 只接受一份文件** —— 多页工程必须先用 `read_sch --designators-from`（多份放置清单）产出**合并读回**再喂。单喂 P1 会误报「缺 48 颗」（矩阵在 P2）。

⚠ **`getNetlist('Protel2')` 与 `getNetlist('JLCEDA')` 字段集合不同，不能当同一份数据解析**：Protel2 是文本（`(` 网络段 + `位号-脚号` 行），JLCEDA 是 JSON（`components[].pins`，**无顶层 `nets`**）。传枚举成员名（如 `'JLCEDA_PRO'`）会抛 `SYS_ApiError`，不静默返回空。
