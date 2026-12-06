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
| ⑤ PCB 布局 | **已实现** | `read_pcb.py`、`mx_axis.py`、`pcb_layout.py`、`apply_pcb_layout.py`、`add_mx_holes.py`、`render_pcb.py`、`pcb-rules.md`、`mechanical-rules.md` §4–8、`data/footprint_bodies.json` | 会计键盘 P1：板框 **174×80mm**（≤ A6 239×86）；64 颗摆位回读一致；**24 轴心全部落 19.05 栅格**（独立两圆交点复算偏差 0）；7 条布局断言通过；**72 个 NPTH 回读一致**（非金属化、与焊盘铜间隙 ≥2mil、孔间距 ≥2.2mm）；整板 + 局部 PNG 留档 |
| ⑤b PCB 布线 | **规划器已实现（布局 v4 四层 51/51 + 独立复核 0），写入待开发** | `pcb_route.py --layers {2,4}`（栅格 A* + 解析扇出 + 路点拓扑表 + 关键主干显式铺线 + 几何自检）、`preview_route.py`（独立复核 5 项 + 分层图，退出码 0 才进下一步）、`data/footprint_coppers.json`、`pcb-rules.md` §9–13 | 会计键盘 P1：布局 v3 两层 51/51（自检 13 条，USB-C 16pin 同名脚两层几何死结 → 用户决定换 4 层）。**布局 v4（DFM 重做）四层 51/51、问题 0、自检 0、独立复核 0**（总长 2899mm / 467 段 / 68 过孔 / 无折返；证据 `evidence/05b_route/v4_layout/`，复核器变异测试 6/6 抓到）。两层 v4 = 48/51 + 自检 5（按设计不达标，两层请用 v3）。关键规则：信号 5 根按「左列 IN2 / 顶排 IN1 从上方进」显式铺线；电源 3 根 TOP 直落；3V3/EN BOT 低走。待开发：`apply_pcb_layout.py` 支持 v4（切割区 Polyline 板框）、`apply_pcb_route.py`（Line/Via/Pour + 覆铜 + 地孔 + 真 DRC 清零）；EDA CLI 新会话 `notLoaded` 阻塞写入（原因未查明）；**JRouter 引擎 CLI 无执行入口** |
| ⑥ DRC | **布局阶段已实现** | `pcb_drc.py` | 布局后实质违规 **0**（抓到并修掉：J1 板框间距 10.4<11.8mil、二极管压封装铜圆 24 条）；`No Connection` 184 条待布线清零 |
| ⑦ 导出 | 待开发 | — | — |
| ⑧ 引脚表 | 待开发 | — | — |
