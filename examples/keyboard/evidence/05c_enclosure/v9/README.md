# 2026-12-17 ｜ v9 外壳变更与复查

**首件候选。** [交付包](../../../../../outputs/会计键盘外壳_v9_359ad539.zip) · [检验卡](外壳首件检验卡_v9.md) · [模型复核](../../../../../outputs/会计键盘外壳_v9_359ad539/04_检查记录/装配复核.md)

ECR-011，PCB 359ad539，fab_v4。新一轮 ECR-012 在本次检查时仍在实施。保持原 PCB、v8 和原打样目录不变。设计变化只在外壳。未签署整板 G4 或 G5，未投板或打印。

## 变更依据

- v8 上次以器件上移 0.0937 的模型验算。本轮 v8 对照只把板厚登记为 1.600，壳体 STEP 与导出板件均未改。24 轴肩与定位面重叠 35.7378 mm³。v9 依据原始装配，把面板和孔背台阶一起降到 12.400 和 10.900，去掉键区首层悬空。板托高 5.800，板顶高 7.400。三处压条底高 7.600。通用计算中的 `eda_to_case` 仍是未扣配合间隙的构造基准，器件高度检查用 `seated_top_case`。
- 前压条按 GKO 缺口截短。右前板托移出天线区，键区新增 2 处下沉 0.20 的防挠台。U1 和 U2 槽平面外扩。USB 后口保留 13.00，贯通段起点从 77.95 移至 77.80。顶盖与旧 v8 底壳模型也做了交叉检查。
- 对照 [屏幕规格书](../../../datasheets/ZJY169T-IG01_SPEC.pdf) 第 5 页，折弯图的 0.8 指平面外伸。新增 FPC 让位。圆角屏旧短钩没有可靠压框证据。沿用建模器的四角凸台结构做侧导向，背框独立固定。旧通用卡片生成器对托钩、下沉、板厚和 3.2 行程有 v8 固定假设，v9 使用专用检验卡。按 [MX2A 静音红资料](https://www.cherry.de/en-gb/product/mx2a-silent-red) 采用 3.7 mm，需实测自制键帽。
- `inputs.json` 来自工程副本的 EDA 只读回查，保留器件、焊盘、过孔的机械字段与指纹。重算时会同当前 PCB、制造包 4 项、GKO、94 个过孔逐项比对。正式 PCB 变化时应重取数据和 STEP，不得仅更新哈希。

## 复查方法

从仓库根目录执行。复查需要 FreeCAD 1.1.4、自带 Python 以及项目建模器引用的本地 `enclosure_lib.py`。普通 Python 的网格检查用 numpy 和 trimesh。装配 STEP 在本地工作目录 `Temp/fit_359ad539_v9/eda/PCB_359ad539.step`，可从当前工程副本用 `export_3d.py --project <副本.eprj3> --out-dir <工作目录>/eda --name PCB_359ad539 --inspect` 重导。EDA 操作先执行 `workflow.py preflight`，导出器只管理自己的会话。

```powershell
$ev = 'examples/keyboard/evidence/05c_enclosure/v9'
$work = 'Temp/fit_359ad539_v9'
$fc = 'D:/1111111/FreeCAD 1.1/bin/python.exe'
python "$ev/plan_v9.py" "$work/recalc.json"
Get-FileHash "$work/recalc.json","$ev/plan_v9.json"
python skills/keyboard-wish/scripts/enclosure_plan.py --selftest
python skills/keyboard-wish/scripts/enclosure_verify_step.py --selftest
```

完整重建时，换一个新工作目录并提供其 `eda/PCB_359ad539.step`。规划比对一致后依次运行下列命令。原验证报告使用的 v8 对照文件来自本机，缺少时可省略最后的 v8 路径以跳过混装检查。

```powershell
& $fc "$ev/cad_v9.py" build $work
& $fc "$ev/cad_v9.py" verify $work
& $fc "$ev/fit_check.py" $work Temp/jlc_contest/ecr008/build_v8/KWB_Enclosure.step
& $fc "$ev/samples.py" $work
python "$ev/print_v9.py" $work "$work/prints"
```

规划器 56 条可触发，自测通过。STEP 校验器自测 11 条通过。建模器自检 21 项、变异 37 项通过。交付 7 个 STL 均为单个封闭网格，3MF 解包复核分件、离床高度和平面间隔。两套排好的 3MF 分别用 Bambu Studio 命令行离线切片，见 `切片复核.json`。仅导出模型，不交付机器指令。
