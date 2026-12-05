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
