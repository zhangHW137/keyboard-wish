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

## 8. 贴片库检索：怎么查才对（关键）

推荐通道：**搜索页 URL 直接 goto**，参数名是 `q`：

```
https://www.jlc-smt.com/lcsc/search?q=C165948
```

打开后搜索框自动填入编号，**首行即精确匹配**；多结果时按 `End` 滚到底再截图。每颗料 2 次工具调用。

必须知道的坑（均为 2026-12-05 实测）：

1. **参数名是 `q`，不是 `keyword`。** `search?keyword=xxx` 打开后不搜索、显示「暂无结果」——此前误判为「URL 参数无效」，实际是参数名错了。
2. **空结果必须做对照。** 用已知在库的料（`C165948`、`C2892570`）走同一通道；对照也无结果，说明通道有问题，不是料不存在。
3. **多关键词是「或」关系，不能批量查。** `q=C307331 C19702` 返回 1426 件。必须逐颗搜。
4. **详情页连续开约 6 页触发滑块验证。** `detail/<C编号>.html` 批量开到第 7 页起全是「滑动验证页面」，且进入验证态后同一浏览器再开新页也被拦。**不绕过**，改走搜索页 `?q=`（实测不触发）。
5. **窄视口读不到商品卡。** 内置浏览器约 822 px 宽时筛选区把列表挤出视口。用宽窗口浏览器（约 2000 px）。
6. **截图要等布局稳定。** 刚 goto 完立刻截会抓到重排过渡态（整页空白、搜索框被顶到底部）。
7. **不能用脚本裸抓。** 详情页数据全由前端异步加载；无 Cookie 的 `urllib` 请求拿到的是 16 KB「滑动验证页面」，且**同一 URL 不同时刻返回不同页面**，判定不可复现。`smt_stock.py` 的直接抓取模式仅作探测，触发验证一律报 `blocked`，不给结论。
8. **商城类目页、品牌页有滑块验证**，不绕过；改走搜索页。

## 9. 贴片库结果页怎么读

| 列 | 含义 | 对选型的影响 |
|---|---|---|
| 元器件库类型 | 基础库 / 扩展库 | 扩展库每种料收一次换料费 |
| 是否免换料费 | 是 / 否 | 同上 |
| 嘉立创 SMT 补贴 | 整盘单价 / `--` | 无 |
| **可购买** | 整数 | **以此为准**；C307331 总库存 13,096 但可购买仅 12,910 |
| 总库存 | 整数 | 含已被占用部分，仅供参考 |
| 操作 | 「加入购物车」/ 「我要邮寄」 | 见下 |

**有无货的唯一判据：「加入购物车」按钮是否可点。**
有货页的 DOM 里「我要邮寄」与「加入购物车」**两个按钮并存**（C2892570，72,941 PCS 实测），所以「页面出现『我要邮寄』」不能当无货判据。无货页（C116002，0 PCS）只剩「我要邮寄」，「加入购物车」被置灰后从可见 DOM 消失。

用 `scripts/smt_stock.py --selftest` 回归这三份真实样本（有货 DOM / 无货 DOM / 验证页）。

BOM 里「用户自购」的料（屏幕、轴体）单列，不计入贴片件数。
