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

- **库存**：`search()` 与 `getByLcscIds()` 都不含库存，需在立创商城确认
- **实物引脚顺序**：库内符号引脚号需与规格书引脚表逐一对照
