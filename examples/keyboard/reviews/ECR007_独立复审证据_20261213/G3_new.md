# G3 原理图评审 · 评审记录

| 文档编号 | 版本 | 日期 | 状态 | 编制 | 审核 |
|---|---|---|---|---|---|
| REV-G3-20261213-1830 | v1 | 2026-12-13 18:30 | 评审中 | Agent（gate_check.py） | 待用户确认 |

**结论：待人工确认**　通过 16 / 失败 0 / 输入错误 0 / 未验证 1 / 跳过 0

| 检查项 | 内容 | 类型 | 结果 | 依据 |
|---|---|---|---|---|
| G3-01 | 网表自检（唯一性/完备性/CC 下拉/IO 名核对） | cmd | 通过 | 网络 54 个，引脚引用 187 个，允许悬空 19 个；网表自检通过：无重复、无漏接、CC 下拉正确 ✅ |
| G3-02 | 原理图几何校验 0 差异 | assert | 通过 | 网表_P1_v2.json 指纹相符 8ebad58be8fe; 网表_P2.json 指纹相符 778f143169a4; pass = True; pages.P1.refs_expected = 91; pages.P2.refs_expected = 96; pages.P1.pin_net_mismatches = []; pages.P1.refs_without_pin = []; pages.P1.nets_missing_in_schematic = []; pages.P2.pin_net_mi… |
| G3-03 | 原理图官方 DRC：error 0、未豁免 warn 0 | assert | 通过 | 网表_P1_v2.json 指纹相符 8ebad58be8fe; 网表_P2.json 指纹相符 778f143169a4; 悬空豁免_P1.json 指纹相符 56395ad7eaed; pages.P1.hard_errors = 0; pages.P1.unallowed_warnings = 0; pages.P1.partially_allowed = 0; pages.P2.hard_errors = 0; pages.P2.unallowed_warnings = 0; pages.P2.partia… |
| G3-04 | 板上料号与 BOM 计划逐颗一致（R2/R3 教训） | cmd | 通过 |   ✓ C2892570       计划   24  板上  24；  ✓ C2913202       计划    1  板上   1；  ✓ C3316924       计划   24  板上  24；  ✓ C6186          计划    1  板上   1；  ✓ C9900183751    计划    1  板上   1；BOM 核对：一致 ✅ |
| G3-05 | BOM 核对脚本自身变异测试通过 | cmd | 通过 |   ✓ 读回为空（恒真陷阱，应判不通过）: ok=False n_checked=0 hit=[]；  ✓ 读回料号全对不上（恒真陷阱，应判不通过）: ok=False n_checked=0 hit=[]；  ✓ role 写电阻、料号是电容（种类不同）: ok=False n_checked=3 hit=['C_OK18']；  ✓ 10kΩ 料号被写成 1kΩ: ok=False n_checked=3 hit=['C17414']；  ✓ 解析器 8 条（不误判 V/mA；Ω/kΩ/nF/uF 正确）；7/… |
| G3-06 | 原理图渲染图已看（分区、标号可读、无遮挡） | manual | 未验证 | 看 evidence/原理图_P1_两页版.png 与 evidence/原理图_P2_两页版.png（分区、标号可读、无遮挡） |
| G3-07 | 原理图器件读回的标称值与计划 role 一致（R4 教训：料号对、数量对，但值差 10 倍） | cmd | 通过 | 标称值对账：比对 7 对 ✅；  （未解析出数值、未比对：C2913202, C165948, C6186, C2678522, C20917, C2892570, C3316924, C9900183751） |
| G3-08 | 悬空豁免表 ↔ 网表反查：写「悬空」的脚不得接信号网（ECR-003 S-09：J1 B7/B6 写悬空实际接 USB） | cmd | 通过 | [PASS] floating: 检查 19 项 |
| G3-09 | 二极管电流方向 + 电平约定 ↔ 引脚分配表 _scan 声明相容（两个独立判据；源侧必须是阳极侧、汇侧必须是阴极侧） | cmd | 通过 | [PASS] scan: 检查 24 项 |
| G3-10 | 矩阵一致性检查脚本自测 + 反向变异测试通过（selftest 38 项 + 变异 16 条全抓） | cmd | 通过 | [1/2] exit=0；  ✅ main 网表 JSON 解析失败 → 退出码 2；  ✅ main 网表结构错误（数组）→ 退出码 2；  ✅ main --json-out 目录不存在 → 退出码 2；  ✅ main --json-out 落盘且 ok=false / 24 条 hits；  ✅ _run_main 遇 main 异常记 -1（不记 0）；selftest 38/38；[2/2] exit=0；  ✅ M14 _run_main 异常收敛成 0: 抓到；  ✅ M15 读盘失败不收敛为 2:… |
| G3-11 | 图面文字框断言脚本自身变异测试通过（位号/值/网标两两不相交；竖标方向、可行窗口、分页、多文件合并、输入结构校验） | cmd | 通过 | [warn] 未给 --lib-devices，放置清单 name 未与库核对（12-09 事故：型号名 ≠ 库 Device 名）；[warn] 计划含 2 页但未给 --pages-out-dir：只写了 P1，其余页 ['P2'] 未落盘；旧清单里没有这些器件： ['D10', 'SW11', 'D11', 'SW12', 'D12', 'SW13', 'D13', 'SW14', 'D14', 'SW15', 'D15', 'SW20', 'D20', 'SW21', 'D21', 'SW22', 'D22… |
| G3-12 | 图面文字框不重叠：位号/值/网标两两不相交（锚点 = EDA 读回，字宽 6/6 标定；多页按页读回后合并） | cmd | 通过 | 分区检查通过：69 颗，6 个区块，无重叠、无越界；图页 ['P1', 'P2']；区块标题 11 条 → D:/dianzi/嘉立创大赛/Temp/jlc_contest/independent_ecr007/test_only/regen/区块标题_P1.regen.json；[P1] 放置清单 21 颗 / 区块 5 个 / 标题 11 条 → D:\dianzi\嘉立创大赛\Temp\jlc_contest\independent_ecr007\test_only\regen\pages；[P2] 放置清单… |
| G3-13 | 原理图器件身份核对脚本自身变异测试通过（放错料 / 静默改名 / 多放漏放 / BOM 标志） | cmd | 通过 | check_sch_identity selftest: 15/15 |
| G3-14 | 原理图上每颗器件的料号 ↔ BOM 计划逐颗一致；位号不多不少、未被静默改名（G3-04 核的是 PCB 侧，本项核原理图侧） | cmd | 通过 | 身份核对 43 颗（另 26 颗无料号仅核 BOM 标志）：料号不一致 0，BOM 标志问题 0，多 0，缺 0  PASS |
| G3-15 | DRC 页覆盖：每一页都有「DRC 执行前本页在会话里读回 == 预期」的正面证据，且两页 DRC 结论都为通过 | assert | 通过 | 网表_P1_v2.json 指纹相符 8ebad58be8fe; 网表_P2.json 指纹相符 778f143169a4; 悬空豁免_P1.json 指纹相符 56395ad7eaed; pass = True; pages.P1.drc_covered = True; pages.P1.pass = True; pages.P1.gate_veto = False; pages.P1.parts_read_before_drc = 21; pages.P1.parts_expected = 21; pages.… |
| G3-16 | 背光回路拓扑：高侧恒流 + 低侧开关（6 条判据；源侧必须是 LED 阳极、开关必须在低侧） | cmd | 通过 |   [OK]  T2 通过：U3 OUT(2/3/5) 与 LCD1.3(LEDA) 同网 BL_A；  [OK]  T3 通过：LCD1.2(LEDK) 与 Q1.3(D) 同网 LEDK；  [OK]  T4 通过：Q1.2(S) 接地网 GND；  [OK]  T5 通过：U3.1(GND) 直接接地网 GND；  [OK]  T6 通过：REXT 网只含 ['R4.1', 'U3.6']；背光拓扑：通过 ✅（0 条判据未过） |
| G3-17 | 背光拓扑检查器自身变异测试通过（selftest 16 项 + 变异 17 条全抓） | cmd | 通过 | [1/2] exit=0；  [旧错法] U3 OUT 接到了 LEDK（v1.0 把恒流源放在阴极侧），应接 LEDA；输入错误：Expecting property name enclosed in double quotes: line 1 column 2 (char 1)；输入错误：网表应为含 nets 列表的对象；输入错误：[Errno 2] No such file or directory: 'C:\\Users\\zhang\\AppData\\Local\\Packages\\openai.co… |

## 修订记录

| 版本 | 日期 | 修订人 | 内容 |
|---|---|---|---|
| v1 | 2026-12-13 18:30 | Agent | 首次执行 gate_check.py，工程目录 `D:\dianzi\嘉立创大赛\Temp\jlc_contest\independent_ecr007\test_only` |

> 人工项由用户确认后用 `--accept-unverified "理由"` 放行；放行理由写入「依据」列。