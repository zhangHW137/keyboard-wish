# 实现进度

> 每次提交后更新。评审对照此表与目标验收表。

| 步骤 | 状态 | 脚本 / 依据 | 验证 |
|---|---|---|---|
| ⓪ 工程创建 | **已实现** | `create_project.py`、`project-rules.md` | 两个全新名字自检通过；正式工程 `会计键盘-v1` 已建 |
| ① 需求解析 | **已实现** | `requirements-template.md`、`keymap-rules.md`、`layout_check.py` | 会计键盘需求书 v0.6；24 键键位 `keymap.json` 校验通过（含 3 个反向用例） |
| ② 选型查库 | **已实现** | `find_part.py`、`library-rules.md` 第 1–7 节 | ZJY169T 前缀检索、C9900183751 精确查询通过；轴体 MX2A 两库对照查完，定 C3316924 封装 |
| ②b 贴片库存核实 | **已实现** | `smt_stock.py`、`data/samples/`、`library-rules.md` 第 8–9 节 | 自检 3/3（有货/无货/验证页真实样本）；整张 BOM 11 颗两库核实完成，9 颗贴片有货、2 颗用户自购 |
| ③ 规格书核对 | **已实现** | `footprint_check.py` | 屏幕封装 12 焊盘/0.7mm/0.5×4.0mm 与规格书一致 |
| ③b 机械核对 | **已实现** | `mx5pin_check.py`、`mechanical-rules.md`、`data/mx_switch_5pin_holes.json` | 自检正反例通过；对库封装实测判缺 3 孔 |
| ④ 原理图 | **已实现** | `check_netlist.py`（含 `--io-map`）、`zone_layout.py`、`rebuild_sch.py`、`read_sch.py`、`symbol_geometry.py`、`wire_sch.py`、`decorate_sch.py`、`verify_sch.py`、`sch_drc.py`、`render_sch.py`、`schematic-rules.md` | 会计键盘 P1：**6 功能分区（蓝色虚线边框 + 标题）**、64 颗 / 51 网络 / 176 引脚；网表自检（IO 名核对）通过；几何校验 0 差异；**官方 DRC 通过**（error 0、未豁免 warn 0，22 个预期悬空脚全部在版本化豁免清单内）；整页 + 局部 PNG 已渲染留档 |
| ⑤ PCB 布局 | **已实现（布局 v5 + 封装两轮修正；正式工程已替换，正式路径新会话真 DRC 实质违规 0 + 离线源码断言通过）** | `read_pcb.py`、`mx_axis.py`、`pcb_layout.py`、`preview_layout.py`（`--comps` 规划 vs 实际叠加）、`apply_pcb_layout.py`、`add_mx_holes.py`（封装孔/独立孔统一管理）、`fix_mx_footprint.py`、`ensure_pcb_active.py`、`pcb_drc.py`、`render_pcb.py`（`--footprint` 库封装渲染图）、`check_pcb_source.py`（离线解析 .epcb2 断言封装，变异测试 7/7）、`pcb-rules.md` §12/§14、`mechanical-rules.md` §4–8 | 会计键盘 P1：**布局 v5 板框 174×75.2mm**（= 15.63 + 3×19.05 + 2×1.2）；轴体本体改用 Cherry 厂商规格（库封装 `SW-TH_MX1A-11NW` 方框/铜圆全部以假轴心 (1.27,−7.62) 画，偏 7.8mm）；二极管移到轴心上方 (1.0,+3.5) rot=180；断言 A–M 全过。**工程库封装已修正**（方框归位 15.63 以轴心为中心 + 删 3 个多层铜圆 + 建 3 个 NPTH pad，`fix_mx_footprint.py` 回读核对后写回，新会话回读持久化）→ `importChanges(force)` 同步到 PCB（当场缓存不刷新，重开会话后 24 颗 SW 各 5 pad，`mx_axis` 轴心→孔 0.000/5.080）→ `add_mx_holes` 删 72 个独立孔（封装孔与独立孔重叠，新增「目标位恰好一个」断言，变异测试抓到）→ **真 DRC 实质违规 0**（No Connection 184 条为走线前预期）→ 规划 vs 实际叠加图 ⚠=0。**第二轮（用户从画面发现「多出几个圈」）**：13 层 DOCUMENT 的 POLY e2/e3/e4 是按旧假中心画的圆环，真 DRC 为 0（不查文档层）→ `Polyline.getAll()` 不传层取出删除 + 49 层定位点源码级归位（紧凑 JSON、命中恰好 1 处）→ `importChanges(force)` + 重开会话 → 真 DRC 0 → `check_pcb_source.py` 离线断言 PAD 2+3 / 文档层 POLY 0 / 铜层 FILL 0（墓碑 e2–e4/e9–e11 单列）→ `render_pcb --footprint` 渲染图亲眼确认。**正式工程已替换**（全树 md5 6/6 一致，备份 `*_v5fp1`），并在正式路径用全新 headless 会话重跑验收链通过。**安装孔**：脚本核对 M3 四角与 SW00/SW30 轴体方框、U1 模组冲突 → 用户决定不设。数据链同步：`footprint_coppers.json` SW circles 清空，`pcb_layout`/`pcb_route` 剔除 NPTH pad。 |
| ⑤b PCB 布线 | **规划器已实现（布局 v5 四层 51/51 + 独立复核 0），写入待开发** | `pcb_route.py --layers {2,4}`（栅格 A* + 解析扇出 + 路点拓扑表 + 关键主干显式铺线 + 几何自检 + NPTH 额外净空；封装内 NPTH pad 不重复登记）、`preview_route.py`（独立复核 5 项 + 分层图，退出码 0 才进下一步）、`data/footprint_coppers.json`、`pcb-rules.md` §9–13 | 会计键盘 P1：**布局 v5（封装修正后）四层 51/51、问题 0、自检 0、独立复核 0**（531 段 / 96 过孔；走线到 NPTH 孔缘最小 0.385mm ≥ 0.35 ✓）。关键规则：信号 5 根按「左列 IN2 / 顶排 IN1 从上方进」显式铺线；电源 3 根 TOP 直落；3V3/EN BOT 低走；NPTH 障碍半径 +NPTH_EXTRA。待开发：`apply_pcb_route.py`（Line/Via/Pour + 覆铜 + 地孔 + 真 DRC 含 No Connection 清零）；`PCB_Document.startAutoRouting` 未实测 |
| ⑥ DRC | **布局阶段已实现** | `pcb_drc.py` | 布局后实质违规 **0**（抓到并修掉：J1 板框间距 10.4<11.8mil、二极管压封装铜圆 24 条）；`No Connection` 184 条待布线清零 |
| ⑦ 导出 | 待开发 | — | — |
| ⑧ 引脚表 | 待开发 | — | — |
