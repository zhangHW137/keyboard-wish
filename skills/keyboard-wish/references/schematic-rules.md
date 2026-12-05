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
