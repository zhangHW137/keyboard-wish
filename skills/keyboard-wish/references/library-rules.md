# 立创库检索规则（实测）

> 来源：2026-12-05 用 lceda-pro invoke 实测，对象 ZJY169T-IG01（C9900183751）。

## 1. 关键词必须带厂商型号前缀

`lib_Device.search` 是模糊搜索。`ZJY169T` 命中 1 条精确结果；换成泛词（"1.69 寸屏"、"IPS LCD"）会返回大量无关模块。
**做法**：先从需求提取厂商系列前缀，再检索；检索不到再去掉后缀试。

## 2. 两个接口的返回结构不同（关键）

| 字段 | `search` 返回项 | `getByLcscIds` 返回项 |
|---|---|---|
| 立创编号 | 顶层 `supplierId` | **没有** `supplierId`；在 `otherProperty["Supplier Part"]` |
| 封装名 | 顶层 `footprintName`（如 `LCD-SMD_ZJY169T-IG01`） | `footprintName` 可能为空；回退 `otherProperty["Supplier Footprint"]`（如 `0.7MM X 12`） |
| 型号 | 顶层 `name` | 顶层 `name`，或 `otherProperty["Manufacturer Part"]` |
| 器件 UUID | `uuid` | `uuid` |
| 封装 | `footprint.uuid` / `footprint.libraryUuid` | 同左 |

脚本取值必须做回退：`d.supplierId ?? d.otherProperty["Supplier Part"]`。

## 3. 精确查询用 `getByLcscIds`

- 已知 `C` 编号 → `eda.lib_Device.getByLcscIds(id)`，返回对象（`allowMultiMatch=true` 时返回数组）
- 该接口**不依赖库列表就绪**，冷启动即可用
- `search` 冷启动约 2 秒内抛 `DOCUMENT_NOT_READY`，脚本须重试

## 4. `getGeometry` 的 `libraryUuid` 用 `footprint.libraryUuid`（关键）

器件记录里的四个 UUID：

```json
{
  "uuid": "ac0844b2...",              // 器件 UUID
  "libraryUuid": "0819f05c...",       // 器件所在库（系统库）
  "footprint": {
    "uuid": "49fded75...",            // 封装 UUID → getGeometry 第一参数
    "libraryUuid": "0819f05c..."      // 封装所在库 → getGeometry 第二参数
  }
}
```

`lib_Footprint.getGeometry(footprintUuid, libraryUuid)` 的第二参数**必须传库 UUID**，不是器件 UUID。
误传器件 UUID 时**不报错**，直接返回 `undefined`——必须显式判断。

实测：ZJY169T-IG01 的器件与封装同在系统库 `0819f05c…`；传器件 UUID `ac0844b2…` 返回 `undefined`。

## 5. 封装几何单位是 mil

`getGeometry` 返回 `{uuid, bodyBBox, fullBBox, pads[]}`；pad 字段 `x,y,width,height` 单位 mil，1 mm = 39.37 mil。
ZJY169T-IG01 实测：12 焊盘、间距 27.559 mil = 0.7 mm、单焊盘 0.5×4.0 mm，与规格书一致。

## 6. 库接口不提供的信息

- **库存**：`search()` 与 `getByLcscIds()` 都不含库存，需在嘉立创贴片库（jlc-smt.com）确认
- **实物引脚顺序**：库内符号引脚号需与规格书引脚表逐一对照
- **库类型**：`otherProperty["JLCPCB Part Class"]` 给出 `Basic Part` / `Extended Part`，但**不代表有库存**

## 7. EDA 库与贴片库是两个库（关键）

同一个料可以在一个库有、另一个库没有。实测（2026-12-05，轴体 CHERRY MX2A）：

| 库 | 检索 | 结果 |
|---|---|---|
| EDA 库 | `search("MX2A")` 等 5 个关键词 | 0 条 |
| EDA 库 | `getByLcscIds` 逐个查贴片库的 7 个编号 | 全部无器件 |
| 贴片库 | 页面搜索框搜 `MX2A` | 7 件，库存全为 0 |

**做法**：选型两库都查，分别记录。贴片库有、EDA 库没有的料，要找同封装的 EDA 库器件替代（型号可不同），并在记录里写明替代关系。

## 8. 贴片库检索的三个坑

1. **URL 参数不触发搜索。** `https://www.jlc-smt.com/lcsc/search?keyword=xxx` 打开后不搜索，页面显示「暂无搜索结果」。必须用页面搜索框输入后回车，或点「搜索」。
2. **空结果必须做对照。** 用一个已知在库的料（如 `1N4148W`、`C116002`）走同一通道；对照也无结果，说明通道有问题，不是料不存在。
3. **窄视口读不到商品卡。** 内置浏览器约 822 px 宽时，筛选区把商品列表挤出视口，DOM 里没有卡片节点。改用宽窗口浏览器（约 2000 px），或直接开详情页 `jlc-smt.com/lcsc/detail/<C编号>.html`。

商城类目页、品牌页会弹滑块验证，**不绕过**；改走搜索页与详情页。

## 9. 贴片库结果页怎么读

| 列 | 含义 | 对选型的影响 |
|---|---|---|
| 元器件库类型 | 基础库 / 扩展库 | 扩展库收换料费 |
| 是否免换料费 | 是 / 否 | 同上 |
| 嘉立创 SMT 补贴 | 有 / `--` | 无 |
| 库存(PCS) | 整数 | **0 即不可贴** |
| 操作 | 「加入购物车」/ **「我要邮寄」** | 「我要邮寄」= 库存 0，须用户自购后寄厂 |

BOM 里「我要邮寄」的料单列为**用户自备**，不计入贴片件数。
