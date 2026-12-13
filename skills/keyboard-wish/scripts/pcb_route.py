#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""键盘 PCB 两层栅格 A* 布线规划器。只做规划 + 几何自检，不碰 EDA（写入用 apply_pcb_route.py）。

为什么要有这个脚本（教训）：
  手算 64 颗器件 / 51 网络的交叉点，连续 8 处出现「单层无解」——每处都要靠换层过孔解，人脑跟踪不过来。
  布线本质是「两层网格上的最短路径 + 障碍膨胀」，应该交给机器；人只定规则（线宽/间距/过孔代价/禁布区）。

规则（全部来自 PCB DRC 实测与项目约定，改这里就改了布线风格）：
  - 栅格 PITCH=10mil；线宽 TRACE_W=10；铜-铜间距 CLEAR=6；走线到板边 EDGE=20（DRC 11.8）
  - 障碍膨胀半径 = TRACE_W/2 + CLEAR + PITCH/2 = 16 → 栅格上取 20mil（保守一档，避免量化后贴边）
  - 焊盘：SMD 只堵所在层；TH/多层两层都堵；同网络的格点放行（起终点/穿过同网焊盘）
  - NPTH、封装多层铜圆（footprint_coppers.json）两层都堵
  - 天线净空区（U1 本体下方 7.5mm）两层禁布线禁过孔
  - 过孔：孔 12 / 外径 24（工程 DRC 规则 viaSize：孔 ≥0.3mm、外径 ≥0.5mm；见 VIA_HOLE 注释）；换层代价 VIA_COST；
    过孔格点两层都要满足「外径/2+CLEAR」净空 → 额外膨胀 12；两过孔圆心距 ≥ VIA_PITCH_MIN(23.8mil，hole2Hole 0.3mm)
  - 槽孔（USB-C 外壳脚等 SLOT 焊盘）：槽区到走线 0.3mm、到过孔 0.152mm——SLOT 焊盘在 _pad_shape 里按槽外形并入障碍
  - 8 邻域（含 45°）；斜走代价 √2；拐弯代价 TURN_COST 鼓励少拐点
  - 同网络已布走线可被本网络再次经过（用于多焊盘网络链式连接）；不同网络走线互相堵塞

用法：
  python pcb_route.py --comps pcb_comps_after.json --holes mx_holes_report.json --place pcb_place.json \
                     --keymap keymap.json --out route_plan.json [--only-net A,B] [--exclude-net A,B] [--debug]
  两阶段：--pre route_p1.json --merge 把上一阶段的走线作为固定障碍并合并输出
输出：{lines:[{net,layer,x1,y1,x2,y2,w}], vias:[{net,x,y,hole,dia}], links:[...], issues:[...], check:{...}, stats}
退出码：0 全部连通且几何自检无违规；1 有未连通网络或自检违规；2 输入错误。

⚠ 已知边界（2026-12-05 实测，会计键盘 64 颗 / 51 网络）：
  单顺序贪心 A* 在这块板上**不能 100% 全通**（30+ 种顺序/参数/路点组合，最好 51/51 但含走线折返、贴边；
  严格过孔净空下 44–48/51）。原因是 U1 周围 3 条 500mil 走廊内 20 根跨区线交叉换向，需要 rip-up & reroute。
  嘉立创 EDA 自带 JRouter 自动布线引擎（IPCB_AutoRouteEngineConfig 等配置类型可查），但 **CLI API 只暴露
  getAutoRouteJsonFileForJRouter 导出 / importAutoRouteJsonFile 导入，没有触发引擎的方法**——引擎只在 GUI 菜单里。
  因此本脚本的定位：①布线前可行性预检 + 通道规划 ②拓扑/路点知识库 ③几何自检器（self_check 可复用）。
"""
from __future__ import annotations

import argparse
import heapq
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PITCH = 10.0    # 曾试 5mil（为 J1 细间距）：全板 172 万格，A* 横跨全板扩展爆上限；J1 问题最终用「T 型汇合」规则解决，与栅格无关
TRACE_W = 10.0
CLEAR = 6.0
EDGE = 20.0
# 过孔尺寸：全局 12/24 mil（=0.3/0.6mm，JLCPCB 设计指南的「建议良率目标」值）。
#   历史（2026-12-06）：全局原 10/20 低于工程 DRC 模板 viaSize → 真 DRC 报 96 条 Via Diameter（r6/via_drc_experiment2.json）→ 改 12/24。
#   J1 汇合过孔**局部**用更小的工艺值（见下方 VIA_HOLE_J1）：脚间距 19.7mil，Ø24 放不进脚正下方。
VIA_HOLE, VIA_DIA = 12.0, 24.0
# 孔边到孔边 ≥ 0.3mm（规则 Other Spacing.hole2Hole；真 DRC 实报 Hole to Hole：同网两过孔并排 20/10mil 中心距被报）。
#   过孔中心距下限 = VIA_HOLE + 0.3mm = 12 + 11.81 ≈ 24mil → 栅格 10mil 上同一列相邻两过孔至少隔 2 格（中心距 ≥ 30）。
HOLE2HOLE_MM = 0.3
HOLE2HOLE_MIL = round(HOLE2HOLE_MM / 0.0254, 2)      # 11.81
VIA_PITCH_MIN = VIA_HOLE + HOLE2HOLE_MIL             # 23.81mil：两个过孔圆心最小距离
VIA_MIN_STEPS = int(math.ceil(VIA_PITCH_MIN / PITCH))        # 栅格 10mil：走 1 格 10 ✗、2 格 20 ✗、3 格 30 ✓ → 3
# J1 汇合过孔**局部**用嘉立创四层板标准工艺下限：孔 0.2mm / 外径 0.45mm（用户决定 2026-12-07）。
#   为什么必须局部缩小（j1_via_feasibility.py / …2.py 实算，2026-12-07）：
#     J1 信号脚间距 19.7mil。Ø24 过孔落在脚正下方 → 到邻脚竖线铜间距 19.7−12−5 = 2.7 < 6 ✗ → 只能斜着往外甩 →
#     过孔落到 A5/B5（CC）正下方，把 CC 的向下出口封死（竖+斜穷举 1018 组全部如此，Z 形穷举超时无解）。
#     Ø17.72(0.45mm) + 10mil 线：5.8 ✗（差 0.2）；Ø17.72 + **8mil 线**：6.8 ✓；相邻列过孔错开 20：盘距 10.4 ✓ 孔缘 20.2 ✓。
#   依据：嘉立创《制造工艺要求》https://www.jlc.com/portal/q7i35541.html（2026-12-07 查证）——
#     「四层和六层板最小过孔：内径 0.2mm / 外径 0.45mm（外径极限 0.40mm）」；四/六层最小线宽线隙 0.09mm。
#     工程 DRC 模板的 viaSize（孔 0.3 / 外径 0.5）是默认设计规则，比工艺保守——改到工艺值（README 记录依据）。
#   历史：2026-12-06 曾用 Ø18/孔 8（0.457/0.203）因低于模板 viaSize 被改成全局 Ø24 → 引出本节的扇出死结。
#     教训：**设计规则模板 ≠ 工艺极限**；规则与工艺对齐才是真合规。
#   0.40mm 是嘉立创标注的「极限」，不采用（破盘风险）。4 层用 <6mil 线宽/线隙会加价 20%，本方案 8mil/6mil 不加价。
VIA_HOLE_J1 = 0.20 / 0.0254          # 7.874 mil（由 mm 精确换算，不手抄）
VIA_DIA_J1 = 0.45 / 0.0254          # 17.717 mil
J1_TRACE_W = 8.0                    # J1 扇出段线宽（mil）：过孔正下方到邻脚竖线间距对线宽敏感（10mil ✗ / 8mil ✓），进入主干恢复 TRACE_W
J1_VIA_PITCH_MIN = VIA_HOLE_J1 + HOLE2HOLE_MIL   # 18.68：J1 局部过孔圆心最小距离（孔缘 ≥0.3mm；嘉立创 4 层规则 0.254 更宽松，仍按工程 0.3）
assert (19.7 - VIA_DIA_J1 / 2 - J1_TRACE_W / 2) >= CLEAR - 1e-9, "J1 局部过孔+线宽组合在脚正下方不满足铜间距，扇出几何前提失效"
VIA_COST = 80.0          # 换层代价（单位 = PITCH 格）：≈ 多走 800mil，逼它只在必要时打过孔
INNER_HOP = 2.0          # 多层板内层之间换层的额外代价因子（抑制 IN1↔IN2 抖动；见 astar 换层注释）
TURN_COST = 3.0
# 「一层横、一层竖」的方向代价：实测 WRONG_WAY=1.5 让未连通从 2 升到 9、过孔 80→88。
# 两层板键盘不能靠代价逼出层偏好——COL 进 U1 右侧必须是顶层横线、ROW 进 U1 左侧也是顶层横线，层只能按区段用路点定。
WRONG_WAY = 0.0
DEBUG = False
# 过孔净空松弛（mil）：0 = 严格按「外径/2 + CLEAR」。栅格 10mil 量化后过孔-走线实际铜间距在 2..6 之间，由 EDA 真 DRC 终裁
VIA_SLACK = 0.0
# NPTH 孔缘额外净空（mil）：嘉立创《生产制作工艺详解》—— NPTH「孔补偿 0.15mm 后距线 0.2mm 以上」。
#   钻孔会偏大，所以按孔缘算要 ≥ 0.2 + 0.15 = 0.35mm；走线靠 CLEAR(6mil=0.152) 让开，障碍半径再加 (0.35−0.152)=0.198mm。
#   教训（2026-12-06 布局 v5）：按真实半径登记时实测走线距中心孔缘最小 0.205mm，刚好卡在 0.2 而没算补偿。pcb-rules.md §12 R9。
NPTH_HOLE_COMP_MM, NPTH_TO_TRACE_MM = 0.15, 0.2     # 官方：孔补偿 0.15 / 补偿后距线 0.2
NPTH_EXTRA = round(((NPTH_HOLE_COMP_MM + NPTH_TO_TRACE_MM) / 0.0254 - CLEAR), 2)   # mil：= 0.35mm − CLEAR(6mil) = 7.76
# 槽孔（SLOT 焊盘，如 USB-C 外壳脚）到走线的规则间距：Slot Region × Track = 0.3mm，是普通铜间距(0.152)的 2 倍。
#   教训（2026-12-06 布线写入后真 DRC）：J1 四个外壳脚的槽区与 VBUS 走线最近 0~10mil，规则 11.8mil → 6 条
#   Slot Region to Track + 2 条 to Via + 1 条 Hole to Slot。规划时 SLOT 只按普通矩形 + CLEAR 膨胀，少算了 5.8mil。
SLOT2TRACE_MM = 0.3
SLOT_EXTRA = round(SLOT2TRACE_MM / 0.0254 - CLEAR, 2)     # mil：= 11.81 − 6 = 5.81（SLOT 焊盘障碍在 CLEAR 之外再加这么多）
SLOT_REFS = set()          # 槽孔焊盘的 ref（"J1_1" 等），登记时填；self_check 对它们用 CLEAR + SLOT_EXTRA 作间距
INFLATE = 12.5   # 精确值：线宽/2 + CLEAR。曾用保守 20，结果 J1(间距 19.7)/LCD(27.6) 焊盘被邻脚膨胀区整个盖住出不去
OCC_TRACE, OCC_VIA = 11.0, 18.0   # 过孔：外径/2+CLEAR = 12+6 = 18（原 16 = 10+6，过孔 Ø20 时）
DIAG = math.sqrt(2.0)
TOP, BOT = 1, 2
IN1, IN2 = 15, 16      # 嘉立创 EDA 内层 id：Inner1=15、Inner2=16（pcb_Layer.setTheNumberOfCopperLayers(4) 新增）
LAYER_NAME = {1: "顶层", 2: "底层", 15: "内层1", 16: "内层2"}
# 层集合由 --layers 决定（默认两层；4 层板时 ALL_LAYERS=[TOP,IN1,IN2,BOT]）
ALL_LAYERS = [TOP, BOT]
# 各层走线方向偏好（WRONG_WAY>0 时生效）：顶层/内层1 鼓励横向，底层/内层2 鼓励纵向
HORIZ_LAYERS = {TOP, IN1}


def _circles_for(c, coppers):
    fp = coppers.get("footprints", {}).get(c.get("fp"))
    if not fp:
        return []
    rot = math.radians(c.get("rot", 0))
    out = []
    for o in fp["circles"]:
        x, y = o["cx"], o["cy"]
        rx = x * math.cos(rot) - y * math.sin(rot)
        ry = x * math.sin(rot) + y * math.cos(rot)
        out.append({"id": o["id"], "x": c["x"] + rx, "y": c["y"] + ry, "r": o["r"], "layer": o["layer"]})
    return out


def _pad_shape(p, comp_rot=0.0):
    """返回 ('rect', w, h, ox, oy) / ('circle', d, 0, 0) 的轴对齐包围盒近似。
    2026-12-12 教训（#44-5 真 DRC 抓到 Q1_3 / D35_2 SMD Pad to Track）：
      EDA 的 RECT 焊盘 ['RECT', w, h, r] 是局部尺寸，旋转角在 p.rotation（已含封装内旋转+器件旋转，浮点如 -90.00000000000001）。
      未旋转时 90°/270° 焊盘宽和高全反，导致自检与复核双双漏报，真 DRC 实测 Q1_3 间距 2.72<6、D35_2 间距 3.39<6。
      用三角外接矩形公式统一处理任意角度；旧 JSON 无 p['rot'] 时退回 comp_rot。"""
    pad = p.get("pad") or []
    hole = p.get("hole")
    if pad and pad[0] == "POLYGON":
        v = [t for t in pad[1] if isinstance(t, (int, float))]
        xs, ys = v[0::2], v[1::2]
        return ("rect", max(xs) - min(xs), max(ys) - min(ys), (min(xs) + max(xs)) / 2 - p["x"],
                (min(ys) + max(ys)) / 2 - p["y"])
    w = pad[1] if len(pad) > 1 else 0.0
    h = pad[2] if len(pad) > 2 else 0.0
    if hole:
        if hole[0] == "SLOT":
            w, h = max(w, hole[1]), max(h, hole[2])
        else:
            w, h = max(w, hole[1]), max(h, hole[1])
    if pad and pad[0] in ("ELLIPSE",):
        return ("circle", max(w, h), 0.0, 0.0)
    rot = p["rot"] if p.get("rot") is not None else (comp_rot or 0.0)
    if rot:
        rad = math.radians(rot)
        cr, sr = abs(math.cos(rad)), abs(math.sin(rad))
        w, h = w * cr + h * sr, w * sr + h * cr
    return ("rect", w, h, 0.0, 0.0)


def _exit_dirs(pt):
    """焊盘的允许出线方向（拓扑约束，来自器件本体的物理排布，不是猜的）。
    U1(ESP32-S3-WROOM-1, rot=180)：pin1-14 在右侧 x=6644 → 'R'；pin27-40 在左侧 x=5955 → 'L'；pin15-26 在顶部 y=1001 → 'U'。
    LCD1：焊盘 19.7×157.5 竖长，引脚间距 27.6 < 2*(11+CLEAR) → 只能上下出 'UD'。
    J1：信号脚 11.8×51.2 竖长，间距 19.7 → 只能上下出 'UD'（USB 主干走下方）。
    返回 None = 不约束。"""
    ref = pt["ref"]
    dev, _, pn = ref.partition("_")
    # 代表点（不是焊盘）：ref 形如 J1_USB_DP_tie / U1_COL0_stub。**必须按最后一段判断**——
    #   第一版写 pn == "tie"，partition("_") 后 pn="USB"，永不命中 → J1 tie 被当成 J1 焊盘走 'UD' 扇出，
    #   A* 起点/终点被挪到汇合线上/下一格，回到汇合线时生成一条平行重复铜（2026-12-07 追 apply 核对误报才发现）。
    if ref.rsplit("_", 1)[-1] in ("tie", "stub"):
        return None
    if dev == "U1":
        try:
            n = int(pn)
        except ValueError:
            return None
        if 1 <= n <= 14:
            return "R"
        if 27 <= n <= 40:
            return "L"
        if 15 <= n <= 26:
            return "U"
    if dev == "J1":
        # J1 口朝板顶（rot 180）：信号脚 y=2697 在本体最下沿，上方 y 2722–2960 是 USB-C 壳体、固定脚铜圆 (2747) 与板边，
        #   **SMD 信号脚只能向下出**。TH 脚（VBUS/GND 焊盘贯穿、壳脚）保留 'UD'（_vbus_tie_above 从 pad 顶部出）。
        #   教训（2026-12-07）：原来 J1 一律 'UD'，CC1 向下扇出失败后回落到 'U' → 从 A5 (6348,2697) 向上钻到 y=2740
        #   再折回下到过孔 (6340,2740)：走线自交、多绕 23mil、还伸进壳体固定脚那一排。DRC 同网不报，几何不合格。
        if pn in J1_SMD_SIGNAL_PINS:
            return "D"
        return "UD"
    if dev == "LCD1":
        return "UD"
    return None


J1_SMD_SIGNAL_PINS = {"A5", "B5", "A6", "B6", "A7", "B7"}   # J1 六个 SMD 信号脚（CC1/CC2/USB_DP×2/USB_DN×2）


FAN_DEVICES = {"LCD1", "J1", "U1"}   # 细间距器件需要解析扇出


def _fanout(pt, net, grid, lines, links, pads_all, force_bot=False):
    """端点扇出（fanout）。细间距器件（LCD1 27.6mil / J1 19.7mil / U1 50mil）的焊盘在 10mil 栅格上只有 1 格宽通道，
    A* 从焊盘中心出发第一步就被邻脚膨胀区卡死（实测 LCD 区 6 根线因此反复无解）。
    做法：焊盘中心沿 exit_dir **解析地**直线伸出到膨胀区外（最多 FAN_MAX），这段直接登记为走线；A* 从扇出点出发。
    返回该端点在各可用层上的起点候选 [(layer, ix, iy)]。"""
    dirs = _exit_dirs(pt)
    layers = [BOT] if force_bot else list(pt["layers"])
    ix0, iy0 = grid.idx(pt["x"], pt["y"])
    cands = []
    # 扇出只针对「细间距 SMD」：TH 焊盘两层可达、中心格点可用，不需要扇出。
    #   教训：J1 的 VBUS TH 脚按 'UD' 扇出取了 'U'（焊盘顶 3124、板边限 3129，只出 12mil 还在焊盘内），
    #   A* 从顶层扇出点到底层路点被迫打过孔 (6390,3050)，堵死 CC2 扇出。
    is_th = len(layers) > 1
    if is_th or pt["ref"].split("_")[0] not in FAN_DEVICES or dirs is None:
        for L in layers:
            if grid.passable(L, ix0, iy0, net):
                cands.append((L, ix0, iy0))
        return cands
    vec = {"R": (1, 0), "L": (-1, 0), "U": (0, 1), "D": (0, -1)}
    # 'UD' 器件的扇出方向序：LCD 信号脚必须先向下（v4 十四跑教训：先试 'U' 一通就返回 → SDA 先上到 y=1620 再折回，
    #   顶层多出一段无意义的竖线，还把 LCD 背面横线区占住）。LCD 焊盘下方才是它的目标区（电源区/U1 都在下方）。
    order_d = ["D", "U"] if dirs == "UD" else None
    for d in (order_d or [dirs]):
        dx, dy = vec[d]
        # 沿方向逐格找第一个「两侧都空」的格点（出膨胀区）
        for step in range(1, int(FAN_MAX // PITCH) + 1):
            ix, iy = ix0 + dx * step, iy0 + dy * step
            ok_any = False
            for L in layers:
                if grid.passable(L, ix, iy, net) and grid.passable(L, ix + dy, iy + dx, net) or \
                   grid.passable(L, ix, iy, net) and grid.passable(L, ix - dy, iy - dx, net):
                    ok_any = True
            if ok_any:
                break
        else:
            step = int(FAN_MAX // PITCH)
        ix, iy = ix0 + dx * step, iy0 + dy * step
        for L in layers:
            if grid.passable(L, ix, iy, net):
                cands.append((L, ix, iy))
        if not cands:
            continue
        # 画扇出线。SMD 只有一层；TH 焊盘两层候选 → 两层都画（TH 焊盘本身就是两层导体，延伸线两层重叠合法）。
        #   教训：TH 只画顶层时，A* 选中底层候选后被迫在扇出点打过孔回顶层（VBUS B4A9 过孔 (6390,3050) 堵死 CC2 扇出）。
        fx, fy = ix * PITCH, iy * PITCH
        if abs(fx - pt["x"]) > 0.5 or abs(fy - pt["y"]) > 0.5:
            # 扇出线从焊盘中心到扇出点：x 要对齐（栅格化后 fx 可能偏离焊盘中心 ≤5mil，可接受，焊盘宽 ≥11.8）
            for (L0, _ix, _iy) in cands:
                lines.append({"net": net, "layer": L0, "x1": pt["x"], "y1": pt["y"], "x2": fx, "y2": fy, "w": TRACE_W, "fan": True})
                grid.block_seg(pt["x"], pt["y"], fx, fy, net, L0)
        return cands
    return cands


FAN_MAX = 80.0   # 扇出最长距离（mil）；LCD 焊盘高 157.5 → 半高 79 + 膨胀 12.5 ≈ 92 才完全出来，但 80 已出邻脚膨胀区


def _seg_hits_shape(x1, y1, x2, y2, px, py, shp, pad):
    """线段(粗 pad)是否触到形状（circle 用点到线段距离；rect 用外扩 pad 后的包围盒采样）。"""
    if shp[0] == "circle":
        r = shp[1] / 2 + pad
        return _pt_seg_dist(px, py, x1, y1, x2, y2) <= r
    _, w, h, ox, oy = shp
    x0, y0, x1r, y1r = px + ox - w / 2 - pad, py + oy - h / 2 - pad, px + ox + w / 2 + pad, py + oy + h / 2 + pad
    n = max(2, int(math.hypot(x2 - x1, y2 - y1) / 2.0) + 1)
    for i in range(n + 1):
        t = i / n
        if x0 <= x1 + (x2 - x1) * t <= x1r and y0 <= y1 + (y2 - y1) * t <= y1r:
            return True
    return False


def _pt_seg_dist(px, py, x1, y1, x2, y2):
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    t = 0.0 if l2 == 0 else max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


class Grid:
    def __init__(self, w, h, keepouts):
        self.nx = int(math.ceil(w / PITCH)) + 1
        self.ny = int(math.ceil(h / PITCH)) + 1
        # occ[layer][iy][ix] = None 或 阻塞它的网络名集合（空集 = 任何网络都不能走）
        self.occ = {L: [[None] * self.nx for _ in range(self.ny)] for L in ALL_LAYERS}
        self.via_ok = [[True] * self.nx for _ in range(self.ny)]
        # via_occ[iy][ix] = None | 允许在此放过孔的网络集合（被走线/过孔的外径净空区覆盖时非 None）
        self.via_occ = [[None] * self.nx for _ in range(self.ny)]
        # 已放过孔的圆心 (x, y) mil：via_passable 用它查 hole2Hole 圆心距（同网也查）
        self.via_pts = []
        self.keepouts = keepouts  # [x0,y0,x1,y1] mil，全层禁布（板边、天线区）
        # 仅顶层禁布：ESP32-S3-WROOM 模块本体（屏蔽罩下有元件，顶层不可走线；内层与模块间有 PP 介质可以走）
        self.top_keepouts = []

    def idx(self, x, y):
        return int(round(x / PITCH)), int(round(y / PITCH))

    def block_circle(self, x, y, r, nets, layers, inflate=INFLATE):
        """把圆 (x,y,r) 外扩 inflate 后覆盖到的格点标记为只允许 nets 通过。"""
        rr = r + inflate
        ix0, iy0 = self.idx(x - rr, y - rr)
        ix1, iy1 = self.idx(x + rr, y + rr)
        for iy in range(max(0, iy0), min(self.ny - 1, iy1) + 1):
            for ix in range(max(0, ix0), min(self.nx - 1, ix1) + 1):
                px, py = ix * PITCH, iy * PITCH
                if math.hypot(px - x, py - y) <= rr:
                    for L in layers:
                        tgt = self.via_occ if L == "via" else self.occ[L]
                        cur = tgt[iy][ix]
                        if cur is None:
                            tgt[iy][ix] = set(nets)
                        else:
                            # 多个障碍重叠：只有对所有障碍都放行的网络才能走
                            tgt[iy][ix] = cur & set(nets)

    def block_rect(self, x0, y0, x1, y1, nets, layers, inflate=INFLATE):
        ix0, iy0 = self.idx(x0 - inflate, y0 - inflate)
        ix1, iy1 = self.idx(x1 + inflate, y1 + inflate)
        for iy in range(max(0, iy0), min(self.ny - 1, iy1) + 1):
            for ix in range(max(0, ix0), min(self.nx - 1, ix1) + 1):
                px, py = ix * PITCH, iy * PITCH
                # 格点到矩形的欧氏距离 <= inflate 才阻塞（精确外扩，不用包围盒）
                dx = max(x0 - px, 0.0, px - x1)
                dy = max(y0 - py, 0.0, py - y1)
                if math.hypot(dx, dy) > inflate:
                    continue
                for L in layers:
                    cur = self.occ[L][iy][ix]
                    if cur is None:
                        self.occ[L][iy][ix] = set(nets)
                    else:
                        self.occ[L][iy][ix] = cur & set(nets)

    def block_shape(self, x, y, shp, nets, layers, inflate=INFLATE):
        """焊盘形状 → 障碍。rot 非 0/90/180/270 的矩形先退化为包围盒（本项目没有）。"""
        if shp[0] == "circle":
            self.block_circle(x, y, shp[1] / 2, nets, layers, inflate)
        else:
            _, w, h, ox, oy = shp
            self.block_rect(x + ox - w / 2, y + oy - h / 2, x + ox + w / 2, y + oy + h / 2, nets, layers, inflate)

    def block_seg(self, x1, y1, x2, y2, net, layer, inflate=INFLATE, w=None):
        """把一条已布走线外扩 inflate 后覆盖的格点标为「只允许 net 通过」（同网可再经过，异网堵塞）。
        同时登记过孔净空：过孔外径/2 + CLEAR - 走线半宽 = 10+6-5 = 11 → 距走线中心 ≤ 5+11=16 的格点不能放异网过孔
        （曾漏这一步：过孔落点只查「走线 passable」，实测过孔-走线铜间距 2.5 < 6）

        【2026-12-12 加 w 参数】原来写死 TRACE_W/2——那是因为当时全板只有 10mil（8mil 仅 J1 扇出）一种线宽。
        ECR-005 §4 第 7 步引入 USB 受控差分对 13.5mil 线宽后，写死会让「布时判定」比「布后自检」松 1.75mil：
          self_check 按 a["w"]/2 算铜间距，栅格却按 10/2 登记 → A* 以为 13.5mil 线旁 6mil 处可放异网线/过孔，
          自检才报铜间距 4.25 < 6。**同一份几何必须只有一个口径**（与 _seg_seg_dist 命名冲突同一教训）。
        w=None 保持旧行为（TRACE_W），现有调用点一字不改；受控线段必须显式传 w。"""
        w = TRACE_W if w is None else w
        n = max(2, int(math.hypot(x2 - x1, y2 - y1) / (PITCH / 2)) + 1)
        for i in range(n + 1):
            t = i / n
            cx, cy = x1 + (x2 - x1) * t, y1 + (y2 - y1) * t
            self.block_circle(cx, cy, w / 2, [net], [layer], inflate)
            self.block_circle(cx, cy, w / 2, [net], ["via"], VIA_DIA / 2 + CLEAR - VIA_SLACK)

    def passable(self, L, ix, iy, net):
        if ix < 0 or iy < 0 or ix >= self.nx or iy >= self.ny:
            return False
        px, py = ix * PITCH, iy * PITCH
        for k in self.keepouts:
            if k[0] - EDGE <= px <= k[2] + EDGE and k[1] - EDGE <= py <= k[3] + EDGE:
                return False
        if L == TOP:
            for k in self.top_keepouts:
                if k[0] <= px <= k[2] and k[1] <= py <= k[3]:
                    return False
        o = self.occ[L][iy][ix]
        return o is None or net in o

    def via_passable(self, ix, iy, net, top_exempt=False):
        """通孔过孔贯穿全部铜层 → 每一层该格点都必须对本网络放行。

        另外与**已放过孔**的圆心距 ≥ VIA_PITCH_MIN（hole2Hole 0.3mm，同网也算）：
        同网过孔的 via_occ 对本网放行，A* 会在刚换层的过孔旁边 1 格再放一个（「L2→L16 走 1 格→L1」锯齿），
        两孔圆心 10mil、孔缘距 <0 → 真 DRC Hole to Hole（实测 CC2/EN 各 1 对）。
        top_exempt：顶层 passable 不看 top_keepouts（只给 U1 热焊盘 GND 缝合过孔用，见 _gnd_stitch ④）。
        """
        if not self.via_ok[iy][ix]:
            return False
        px, py = ix * PITCH, iy * PITCH
        for (vx, vy) in self.via_pts:
            if math.hypot(px - vx, py - vy) < VIA_PITCH_MIN - 0.01:
                return False
        o = self.via_occ[iy][ix]
        if o is not None and net not in o:
            return False
        for L in ALL_LAYERS:
            if top_exempt and L == TOP:
                if not _passable_except_top(L, ix, iy, net, self):
                    return False
            elif not self.passable(L, ix, iy, net):
                return False
        return True


def place_via(grid, vias, net, x, y, hole=None, dia=None):
    """在 (x, y) 放一个过孔并登记到栅格（铜盘全层 + 过孔净空 + via_pts 圆心距约束）。
    所有过孔生成都走这里——散落各处的 `vias.append + block_circle×2` 容易漏登记（via_pts 漏了就查不到 hole2Hole）。"""
    hole = VIA_HOLE if hole is None else hole
    dia = VIA_DIA if dia is None else dia
    vias.append({"net": net, "x": x, "y": y, "hole": hole, "dia": dia})
    grid.block_circle(x, y, dia / 2, [net], list(ALL_LAYERS))
    grid.block_circle(x, y, dia / 2, [net], ["via"], dia / 2 + CLEAR)
    grid.via_pts.append((x, y))


# GND 孤岛缝合过孔搜索半径（mil）。SMD GND 焊盘靠覆铜入地；焊盘四周被走线/邻脚净空区切开时覆铜连不过去，
#   真 DRC 报「No Connection GND U1_41/C5_2/…」（2026-12-06 route_v8 实测 6 处）。做法：焊盘旁放一个 GND 过孔直通内层地平面。
GND_STITCH_R = 120.0
# 模块本体热焊盘豁免的最长 GND 引线（mil）：热焊盘间距 55 → 70 保证不出热焊盘阵列区
GND_THERMAL_MAX = 70.0


def _gnd_stitch(pads_all, grid, lines, vias, issues, mode="place"):
    """每个 SMD GND 焊盘旁放一个 GND 过孔（缝合过孔，stitching via），用 1～2 段正交短线把焊盘中心连到过孔。

    **何时调用**：在信号布线**之前**（mode="place"）。教训（2026-12-07）：放在信号布线之后，U3 pin1(GND) 已被
    REXT 的 C 形绕线三面包围（via_occ 空集），440 候选全放不下；A* 贪心不会给 GND 过孔留位置。
    先放 GND 过孔 → 作为障碍登记 → 信号线自动绕开（GND 过孔本来就是布线的一部分）。
    信号布线完成后再以 mode="check" 调一次：复核每个 GND 过孔/引线仍满足全部几何约束（被后续走线挤占则报 issue）。

    为什么不用 A*：焊盘中心格点被邻脚膨胀区团团围住，A* 第一步就被卡死；而缝合过孔本来就该「贴着焊盘放」，
    所以解析地枚举焊盘周围 GND_STITCH_R 内的栅格点，**按距离从近到远**，第一个同时满足下面全部条件的点即采用：
      ① via_passable：四层放行 + hole2Hole 圆心距 + 过孔净空区（与已有走线/过孔）
      ② 路径（直线 或 L 形「先 x 后 y / 先 y 后 x」）：每段距异网焊盘（含偏移）/异网走线/异网过孔 ≥ CLEAR（与 self_check 同口径）
      ③ 路径在焊盘所在层逐格可走（grid.passable）
      ④ **U1 模块本体顶层禁布（top_keepouts）对「GND 焊盘 → GND 过孔」豁免**：ESP32-S3-WROOM 模块底部 GND 热焊盘
         正下方打 GND 过孔是 Espressif 硬件设计指南的标准做法（热焊盘靠过孔阵列入地）；信号线横穿模块本体才是要禁的。
         豁免仅限 GND，且路径总长 ≤ GND_THERMAL_MAX（不出热焊盘阵列区）。
    TH 的 GND 脚本身通到内层地平面，不会孤岛，不处理。返回放置数；放不下的写进 issues。
    教训：第一版按 ix 再 iy 双层扫描，不是按距离 → 取到的不是最近点；best 判定后沿用了循环变量 d。枚举候选必须显式排序。
    """
    n_ok = 0
    R = GND_STITCH_R // PITCH
    if mode == "check":
        # 复核：每个 GND 引线段 + 每个 stitching 过孔，距异网铜 ≥ CLEAR（与 self_check 同口径；self_check 已覆盖，这里是显式断言）
        g_lines = [l for l in lines if l["net"] == "GND"]
        g_vias = [v for v in vias if v["net"] == "GND"]
        for (qx, qy, qshp, qnet, ql, qref) in pads_all:
            if qnet == "GND":
                continue
            for l in g_lines:
                if qshp[0] == "circle":
                    gap = _pt_seg_dist(qx, qy, l["x1"], l["y1"], l["x2"], l["y2"]) - qshp[1] / 2 - TRACE_W / 2
                else:
                    ox, oy = (qshp[3], qshp[4]) if len(qshp) > 4 else (0.0, 0.0)
                    gap = _seg_rect_dist(l["x1"], l["y1"], l["x2"], l["y2"], qx + ox - qshp[1] / 2, qy + oy - qshp[2] / 2,
                                         qx + ox + qshp[1] / 2, qy + oy + qshp[2] / 2) - TRACE_W / 2
                if gap < CLEAR - 0.01:
                    issues.append(f"GND 缝合引线 ({l['x1']:.0f},{l['y1']:.0f})-({l['x2']:.0f},{l['y2']:.0f}) 距 {qref} {gap:.1f} < {CLEAR}")
            for v in g_vias:
                if qshp[0] == "circle":
                    gap = math.hypot(qx - v["x"], qy - v["y"]) - qshp[1] / 2 - v["dia"] / 2
                else:
                    ox, oy = (qshp[3], qshp[4]) if len(qshp) > 4 else (0.0, 0.0)
                    gap = _pt_rect_dist(v["x"], v["y"], qx + ox - qshp[1] / 2, qy + oy - qshp[2] / 2, qx + ox + qshp[1] / 2, qy + oy + qshp[2] / 2) - v["dia"] / 2
                if gap < CLEAR - 0.01:
                    issues.append(f"GND 缝合过孔 ({v['x']:.0f},{v['y']:.0f}) 距 {qref} {gap:.1f} < {CLEAR}")
        return len(g_vias)
    for (px, py, shp, net, layers, ref) in pads_all:
        if net != "GND" or len(layers) != 1 or ref.startswith("NPTH") or "_fill_" in ref:
            continue
        L = layers[0]
        cx, cy = grid.idx(px, py)
        in_body = any(k[0] <= px <= k[2] and k[1] <= py <= k[3] for k in grid.top_keepouts)

        def _walk_ok(x1, y1, x2, y2):
            """一段正交/斜线在 L 层逐格可走；top_keepouts 只在「模块本体热焊盘豁免」时放行。"""
            d = math.hypot(x2 - x1, y2 - y1)
            n = max(2, int(d / (PITCH / 2)) + 1)
            for i in range(n + 1):
                t = i / n
                gx, gy = x1 + (x2 - x1) * t, y1 + (y2 - y1) * t
                ix, iy = grid.idx(gx, gy)
                if not grid.passable(L, ix, iy, "GND"):
                    if not in_body:
                        return False
                    # 豁免判定：这个格点只被 top_keepouts 挡（重新走一遍 passable 的其它条件）
                    if _passable_except_top(L, ix, iy, "GND", grid):
                        continue
                    return False
            return True

        cands = sorted(((math.hypot(ix - cx, iy - cy), ix, iy)
                        for ix in range(cx - int(R), cx + int(R) + 1)
                        for iy in range(cy - int(R), cy + int(R) + 1)
                        if 0 < math.hypot(ix - cx, iy - cy) <= R), key=lambda t: t[0])
        best = None
        why = {}
        def _w(k):
            why[k] = why.get(k, 0) + 1
        for d_, ix, iy in cands:
            therm = in_body and d_ * PITCH <= GND_THERMAL_MAX
            if not grid.via_passable(ix, iy, "GND", top_exempt=therm):
                _w("via_passable")
                continue
            x, y = ix * PITCH, iy * PITCH
            # 候选路径：直线；L 形两拐法
            paths = [[(px, py, x, y)]]
            if abs(x - px) > 1e-6 and abs(y - py) > 1e-6:
                paths += [[(px, py, x, py), (x, py, x, y)], [(px, py, px, y), (px, y, x, y)]]
            if in_body and d_ * PITCH > GND_THERMAL_MAX:
                _w("thermal_too_far")
                continue
            done = None
            for pi, segs in enumerate(paths):
                bad = False
                # ② 几何：异网铜净距
                for (qx, qy, qshp, qnet, ql, qref) in pads_all:
                    if qnet == "GND":
                        continue
                    for (sx1, sy1, sx2, sy2) in segs:
                        if qshp[0] == "circle":
                            gap = _pt_seg_dist(qx, qy, sx1, sy1, sx2, sy2) - qshp[1] / 2 - TRACE_W / 2
                        else:
                            ox, oy = (qshp[3], qshp[4]) if len(qshp) > 4 else (0.0, 0.0)
                            gap = _seg_rect_dist(sx1, sy1, sx2, sy2, qx + ox - qshp[1] / 2, qy + oy - qshp[2] / 2,
                                                 qx + ox + qshp[1] / 2, qy + oy + qshp[2] / 2) - TRACE_W / 2
                        if gap < CLEAR - 0.01:
                            bad = True
                            break
                    if bad:
                        break
                if bad:
                    _w("seg_pad")
                    continue
                for ln in lines:
                    if ln["net"] == "GND" or ln["layer"] != L:
                        continue
                    if any(_seg_seg_dist(s, (ln["x1"], ln["y1"], ln["x2"], ln["y2"])) - TRACE_W < CLEAR - 0.01 for s in segs):
                        bad = True
                        break
                if bad:
                    _w("seg_line")
                    continue
                for v in vias:
                    if v["net"] != "GND" and any(_pt_seg_dist(v["x"], v["y"], *s) - v["dia"] / 2 - TRACE_W / 2 < CLEAR - 0.01 for s in segs):
                        bad = True
                        break
                if bad:
                    _w("seg_via")
                    continue
                # ③ 逐格可走
                if not all(_walk_ok(*s) for s in segs):
                    _w("walk")
                    continue
                done = segs
                break
            if done:
                best = (ix, iy, done)
                break
        if DEBUG and not best:
            print(f"    [stitch] {ref} ({px:.0f},{py:.0f}) 候选 {len(cands)} 失败原因 {sorted(why.items(), key=lambda t: -t[1])[:6]}", file=sys.stderr)
        if best:
            ix, iy, segs = best
            for (sx1, sy1, sx2, sy2) in segs:
                lines.append({"net": "GND", "layer": L, "x1": sx1, "y1": sy1, "x2": sx2, "y2": sy2, "w": TRACE_W})
                grid.block_seg(sx1, sy1, sx2, sy2, "GND", L)
            place_via(grid, vias, "GND", ix * PITCH, iy * PITCH)
            n_ok += 1
        else:
            issues.append(f"GND 缝合过孔: {ref} 附近 {GND_STITCH_R:.0f}mil 内无合法落点")
    return n_ok


def _pt_rect_dist(px, py, x0, y0, x1, y1):
    dx = max(x0 - px, 0.0, px - x1)
    dy = max(y0 - py, 0.0, py - y1)
    return math.hypot(dx, dy)


def _passable_except_top(L, ix, iy, net, grid):
    """grid.passable 去掉 top_keepouts 判定（只给 GND 热焊盘豁免用；板边/天线区/occ 仍生效）。"""
    if ix < 0 or iy < 0 or ix >= grid.nx or iy >= grid.ny:
        return False
    px, py = ix * PITCH, iy * PITCH
    for k in grid.keepouts:
        if k[0] - EDGE <= px <= k[2] + EDGE and k[1] - EDGE <= py <= k[3] + EDGE:
            return False
    o = grid.occ[L][iy][ix]
    return o is None or net in o


# J1 USB-C 四个 SMD 信号脚扇出（定稿 2026-12-07，用户决定）：**全竖出 + 内层水平汇合 + J1 局部小过孔**。
#   为什么是这个几何（三轮教训）：
#     ① 旧「三斜一直」：B7/A6 斜线在顶层跨过 A5(CC1)、B8 正下方 → CC1 向下出口封死 → CC1 向上钻进壳体固定脚那一排（自交、多绕 23mil）。
#     ② 「全竖出」但用全局 Ø24 过孔：过孔落在本列 x → 到邻脚竖线 19.7−12−5 = 2.7 < 6 ✗（j1_new_scheme.py 漏查这条，误报 0 违规）。
#        把过孔横向偏出 → 竖+斜穷举 1018 组，B6/B7 的过孔全被挤到 B5/A5（CC）正下方 ✗；Z 形穷举超时无解。
#     ③ 根因不在几何，在工艺参数：Ø24 是「规则模板值」不是「工艺极限」。嘉立创四层板标准工艺 过孔 0.2/0.45mm。
#        Ø17.72 + 8mil 线 → 过孔正下方到邻脚竖线 6.8 ✓，几何死结消失。
#   几何（板上坐标，J1 rot=180；pad 下沿 pb）：
#     按 x 升序 B6(DP) | A7(DN) | A6(DP) | B7(DN)，间距 19.7。
#     DN（A7、B7）竖 40 → 过孔 y = pb−40，**Inner1** 水平汇合 39.4mil
#     DP（B6、A6）竖 70 → 过孔 y = pb−70，**Inner1** 水平汇合 39.4mil
#     相邻列过孔（如 A7-DN 与 A6-DP、B7-DN 与 A6-DP）高度错开 30 > 需要的 20 → 盘-盘 √(19.7²+30²)−17.72 = 18.4 ✓
#     同高不相邻（A7-DN 与 B7-DN 同网、B6-DP 与 A6-DP 同网）中间隔着另一网过孔，靠「两汇合线不同高」保证不交叉。
#     【2026-12-12 ECR-005】两网汇合层由「DN=IN2 / DP=IN1」改为**同走 Inner1**（审计 04 项「同层」）；
#       原注释「由汇合层异层保证不交叉」随之失效 → 现靠高度差 30 保证：DP 汇合线（y=pb−70）从 A7-DN 过孔（y=pb−40）
#       下方 30 处过，30 − 17.72/2 − 13.5/2 = 14.4 ✓（线宽由 10 改受控 13.5 后余量由 17.1 降到 14.4，仍 ≥ 6）。
#   规范依据：USB-C 扇出「焊盘出来先按引脚顺序短引出，再换层展开；扇出过孔尽量对齐、数量对称」（捷配 Type-C 布线指南）；
#     D+/D− 同名脚「在连接器处短接」，汇合线 <3.5mm=138mil（ST 应用笔记）——本方案 39.4mil。
#   自检覆盖**全部**异网两两关系：线-线、过孔-线（双向）、汇合线-异网过孔盘。漏查任何一类都曾导致误报（见 ②）。
J1_FANOUT_ROLE = {"USB_DN": 40.0, "USB_DP": 70.0}   # 网 → 竖出长度（mil）：pad 下沿到过孔中心
J1_FANOUT_MAX_STUB = max(J1_FANOUT_ROLE.values())  # 70：布局脚本 pcb_layout 用它算 CC 电阻到最低过孔的间隙

# ===== USB D+/D− 受控差分对（审计 04 项：同层、连续参考地、配对换层、90 Ω）=====
# 【2026-12-12 ECR-005 §4 第 7 步】审计回复 v1.1 §2.4 原文要求：
#   「D+/D− 按**板厂实际层叠**计算 90 Ω 差分线，**同层、连续参考地、配对换层**」；
#   验收：「最终 Gerber 上核对线宽、线距、参考层与换层配对；记录所用层叠及阻抗计算」。
#
# 为什么必须显式铺线、不能交给 A*（本轮实测结论）：
#   A* 是 10 mil 栅格 8 邻域，线距只能取 10/20/30 mil，**取不到受控所需的 6.5 mil**。
#   交给 A* 就做不出 90 Ω —— 与 COL 主干 / LCD 信号的教训同源：**关键主干不能交给 A* 猜**。
#
# 层与参考地（本轮核实，四层均有 GND 覆铜）：
#   内层带状线 Inner1（layer 15）：近参考 = Top GND 覆铜 h1=8.1 mil，远参考 = Inner2 GND 覆铜 h2=41.93 mil，
#   内层铜 t=0.5984 mil（0.0152 mm），Core Er=4.6 —— 叠层取嘉立创公布的 JLC04161H-7628。
#   （工程 getStackup() 原样输出判定不可用：Dielectric2/3=0.0118 mm 物理上不成立，已留证 pcb_stackup_raw.json。）
#
# 线宽/线距（【2026-12-13 复审证伪提醒】）：
#   当前保持 13.5/6.5 mil（中心距 20.0 mil），未改动（待板厂复算及 ECR-006 用户拍板）。
#   原记录「Zdiff=90.93 Ω（+1.03%）」系 diff_impedance.py 误用对称带状线公式（h2/h1=5.18>3）的假结论，已废弃；
#   2D 准静态场求解实测约 68.4–68.5 Ω（同层地净距 0.25654 mm），90 Ω 候选为 9/11 mil（≈90.0 Ω）或 8.5/11.5 mil（≈92.8 Ω）。
#   嘉立创 4 层板常规能力 3.5 mil 线宽/线距，不加价（<6 mil 线宽/线隙才加价 20%）。
#
# 同层（本轮修正的既有错误）：
#   原 J1_JOIN_LAYER = {"USB_DN": IN2, "USB_DP": IN1} 把两网钉在**不同内层** → 差分对异层，
#   不满足审计「同层」要求，且 inner1/inner2 各自的参考地不同 → 阻抗不连续。
#   现两网同走 Inner1（已验证 _j1_fanout 同层自检通过）。
#
# 配对换层：
#   J1 侧：DP 两脚、DN 两脚各一个 0.45/0.2 小过孔 → 两网都在 Inner1 汇合；
#   R 侧：DP / DN 各一个 Ø24 过孔回到 TOP 进 R2_1 / R3_1（两过孔同高 → 换层位置配对）；
#   MCU 侧：全 TOP、无过孔（不换层 → 不破坏配对）。
#   换层次数两网相同（各 2 组）✓
USB_PAIR_W = 13.5          # mil，受控段线宽
USB_PAIR_S = 6.5           # mil，受控段铜间距
USB_PAIR_PITCH = USB_PAIR_W + USB_PAIR_S   # 20.0 mil，受控段中心距
assert USB_PAIR_S >= 3.5, f"USB 差分对线距 {USB_PAIR_S} < 嘉立创 4 层常规 3.5 mil（会加价）"

J1_JOIN_LAYER = {"USB_DN": IN1, "USB_DP": IN1}      # 两网同走 Inner1（审计 04 项「同层」；旧值 DN=IN2/DP=IN1 异层）
J1_SMD_PAD_H_MAX = 60.0   # SMD 信号脚实高 51.2；超过它说明取到壳脚（OVAL 78.7）/ TH 脚，扇出几何必错
J1_PAD_PITCH = 19.685     # 0.5mm（USB-C 信号脚间距），用于自检；实际脚位从 pads 读，不依赖此常量


def _j1_smd_pad_h(pads_all, smd_refs):
    """J1 四个 SMD 信号脚（A6/B6/A7/B7）的焊盘高度（mil），只从这四个 ref 取，返回 0 表示没取到。

    教训（2026-12-07）：原来写 `ref.startswith("J1_") and ps[0]=="rect" and h>40` 取 max。
    _pad_shape 把壳脚 OVAL 47.2×78.7 也近似成 rect → max 取到 78.7 而不是 51.2 →
    过孔整体下移 13.75mil，规划器与当时的手算草稿（j1_fanout_geom.py，已废弃）算出的过孔坐标对不上（2611.4 vs 2597.65）。
    几何推导的输入必须精确到「哪几个焊盘」，不能用「器件下某类形状」泛选再 max。"""
    hs = {round(ps[2], 3) for (_x, _y, ps, _n, _l, ref) in pads_all if ref in smd_refs}
    assert len(hs) <= 1, f"J1 四个 SMD 信号脚高度不一致：{sorted(hs)}"
    if not hs:
        return 0.0
    h = hs.pop()
    assert h <= J1_SMD_PAD_H_MAX, f"J1 SMD 信号脚高度 {h} > {J1_SMD_PAD_H_MAX}：取到了壳脚/TH 脚，扇出几何必错"
    return h


def _j1_fanout(j1_pins, pads_all, pad_h):
    """J1 USB-C 四个 SMD 信号脚扇出：**全竖出 + 内层水平汇合 + J1 局部小过孔**（用户决定 2026-12-07）。

    j1_pins: [(ref, x, y, net)] 四个 SMD 信号脚（A6/B6=USB_DP、A7/B7=USB_DN）。
    返回 (segs, vias, ties)：
      segs  [(net, layer, x1, y1, x2, y2, w)]   TOP 竖线 w=J1_TRACE_W(8)，内层汇合线 w=TRACE_W(10)
      vias  [(net, x, y, hole, dia)]            J1 局部 VIA_HOLE_J1 / VIA_DIA_J1
      ties  {net: (x, y, layer)}                汇合代表点（给 A* 的 reps_extra）
    汇合线高度对齐 10mil 栅格（教训 2026-12-07）：否则 A* 的 tie 代表点被 grid.idx 取整到相邻格，
      回到汇合线时生成一条只差 2.35mil 的平行重复铜，EDA 写入时原生并段 → apply 核对误报。
      过孔位置不动，过孔到汇合线之间用竖直微段补齐（落在过孔铜盘内）。
    自检：全部异网两两关系（线-线 / 过孔盘-线 双向 / 汇合线-异网过孔盘）铜间距 ≥ CLEAR，否则 assert。"""
    pins = sorted(j1_pins, key=lambda p: p[1])
    assert len(pins) == 4, f"J1 扇出要求 4 个 SMD 信号脚，实得 {len(pins)}"
    y_pad = pins[0][2]
    assert all(abs(p[2] - y_pad) < 1e-6 for p in pins), "J1 四个信号脚必须同高（口朝板顶）"
    assert all(p[3] in J1_FANOUT_ROLE for p in pins), f"J1 信号脚网络异常：{[p[3] for p in pins]}"
    assert sorted(p[3] for p in pins) == ["USB_DN", "USB_DN", "USB_DP", "USB_DP"], "J1 四脚应为 DP/DN/DP/DN"
    assert all(pins[i][3] != pins[i + 1][3] for i in range(3)), "J1 四脚应交错 DP/DN（USB-C 触点物理排列 B8|A5|B7|A6|A7|B6|A8|B5），相邻脚必异网"
    pb = y_pad - pad_h / 2                                   # pad 下沿
    segs, vias, end = [], [], {}
    for (ref, x, _y, net) in pins:
        y1 = pb - J1_FANOUT_ROLE[net]
        segs.append((net, TOP, x, y_pad, x, y1, J1_TRACE_W))   # TOP：焊盘中心 → 竖出到过孔（8mil）
        vias.append((net, x, y1, VIA_HOLE_J1, VIA_DIA_J1))
        end[ref] = (x, y1, net)
    ties = {}
    for net in ("USB_DN", "USB_DP"):
        (ra, a), (rb, b) = sorted(((r, v) for r, v in end.items() if v[2] == net), key=lambda t: t[1][0])
        L = J1_JOIN_LAYER[net]
        assert abs(a[1] - b[1]) < 1e-6, f"{net} 两过孔不同高 {a} {b}（要求同高水平汇合）"
        yj = round(a[1] / PITCH) * PITCH
        for p_ in (a, b):
            if abs(p_[1] - yj) > 1e-6:
                segs.append((net, L, p_[0], p_[1], p_[0], yj, USB_PAIR_W))   # 内层微段（过孔盘内）
        segs.append((net, L, a[0], yj, b[0], yj, USB_PAIR_W))
        ties[net] = ((a[0] + b[0]) / 2, yj, L)
    # ---- 自检：全部异网两两关系 ----
    worst = {}
    def _key(k, v):
        worst[k] = min(worst.get(k, 9e9), v)
    for i in range(len(segs)):
        ni, Li, x1, y1, x2, y2, wi = segs[i]
        for j in range(i + 1, len(segs)):
            nj, Lj, u1, v1, u2, v2, wj = segs[j]
            if ni == nj:
                continue
            if Li == Lj:                                     # 同层异网 线-线
                _key("seg_seg", _seg_seg_dist((x1, y1, x2, y2), (u1, v1, u2, v2)) - wi / 2 - wj / 2)
            for (vn, vx, vy, _h, d) in vias:               # 过孔盘（全层铜）- 异网线
                if vn == ni:
                    continue
                _key("via_seg", _pt_seg_dist(vx, vy, x1, y1, x2, y2) - d / 2 - wi / 2)
                if vn == nj:
                    continue
                _key("via_seg", _pt_seg_dist(vx, vy, u1, v1, u2, v2) - d / 2 - wj / 2)
    for a in range(len(vias)):
        for b in range(a + 1, len(vias)):
            va, vb = vias[a], vias[b]
            d_cc = math.hypot(va[1] - vb[1], va[2] - vb[2])
            _key("via_via_hole_edge", d_cc - va[3] / 2 - vb[3] / 2)
            if va[0] != vb[0]:
                _key("via_via_copper", d_cc - va[4] / 2 - vb[4] / 2)
    bad = {k: round(v, 2) for k, v in worst.items() if v < CLEAR - 1e-6 or (k == "via_via_hole_edge" and v < HOLE2HOLE_MM / 0.0254 - 1e-6)}
    assert not bad, f"J1 扇出自检不合格（铜间距需 ≥{CLEAR}，孔缘需 ≥{HOLE2HOLE_MM / 0.0254:.2f}）：{bad}"
    return segs, vias, ties


VBUS_TIE_RISE = 60.0   # VBUS 两 TH 脚从 pad 顶 45° 向内上方的上升量（mil）；横线 y = pad 顶 + 60 ≈ 2782.6


def _vbus_tie_above(vbus_th, circles, rise=VBUS_TIE_RISE):
    """J1 两个 VBUS TH 脚（A4B9/B4A9）之间的连接：从 pad 顶部中点 45° 向内上方出，再水平相连（TOP）。

    为什么显式铺线（2026-12-06 route_v5/v6 两次真 DRC 教训）：
      USB-C 封装的两个中间固定脚孔是多层 FILL CIRCLE（r 11.8，板上 (6185/6413, 2747)），在 VBUS TH 脚的**外侧上方**；
      TH pad 顶 2722.6 与圆底 2735.2 之间只有 12.6mil，放不下线；pad 正上方任何竖线到圆缘 < 11.8（Slot Region×Track 0.3mm）。
      路点式（A*）两次都贴圆（v5 过孔在圆里 10 条；v6 竖线 8.1）→ 这段几何无自由度，必须钉死。
    几何（脚本实算，与 rise 无关——由 pad 顶起斜决定）：距圆 14.4 ≥ 11.8 ✓、距 SMD 脚 8.9 ≥ 6 ✓、距 GND TH 脚 14.7 ≥ 6 ✓。
    vbus_th: [(x, pad_top), (x, pad_top)] 两个 VBUS TH 脚；circles: [(cx, cy, r)] 板上封装铜圆。
    返回 segs [(net, layer, x1, y1, x2, y2)]。"""
    (xa, pt), (xb, _) = sorted(vbus_th)
    yh = pt + rise
    segs = [("VBUS", TOP, xa, pt, xa + rise, yh), ("VBUS", TOP, xa + rise, yh, xb - rise, yh), ("VBUS", TOP, xb - rise, yh, xb, pt)]
    worst = min(min(_pt_seg_dist(cx, cy, *s[2:]) - r - TRACE_W / 2 for (cx, cy, r) in circles) for s in segs)
    assert worst >= 0.3 / 0.0254 - 0.01, f"VBUS 上方汇合线距封装铜圆 {worst:.1f} < 11.81（几何无解，勿放行）"
    return segs


CC_NETS = ("CC1", "CC2")   # USB-C CC 下拉电阻两根引线：J1_A5→R5_1、J1_B5→R6_1（布局 v6：R5/R6 在 J1 正下方）


def _cc_stub(net, j1_pad, r_pads, j1_vias, j1_other_pads):
    """CC1/CC2（J1 CC 脚 → 正下方 0805 电阻 pad1）显式铺线：**TOP 层、不打孔、竖下 + 45° 内收 + 直落**。

    为什么显式铺线（route_v13 看图，2026-12-07）：
      R5/R6 挪到 J1 正下方后，_waypoints 里「J1→R 列右/左走廊」路点的前提（R 列在 x≈6673）已失效但没同步，
      A* 被推着把 CC2 绕到 x=6720 再折回（~1000mil）、CC1 贴板边 x=6820（铜到板边 25mil）。
      两根线直线距离只有 ~180mil，本就该是 J1→电阻的直落——**布局改了，路点表不可能「记得同步」→ 从读数算**。
    几何（全部由焊盘读数推导，不手抄）：
      J1 脚中心 (xj,yj) → 竖下出 pad 下沿 pb → **再竖直 drop** → 45° 斜到电阻 pad1 的 x（横移 |dx|≈27）→ 竖直落到 pad1 中心。
      drop 由自检从 0 起按 10mil 递增选**第一个合格值**：首跑 drop=0 时斜线一出门就擦邻脚（CC1 的 B8 左下角）铜间距 4.76 < 6，被抓。
    自检（全部按读数，不心算）：三段线 ↔ J1 扇出过孔盘（异网）、↔ J1 其它 SMD 脚、↔ 电阻 pad2(GND)；线宽 J1_TRACE_W=8mil（见 _build）。
    j1_pad: (x, y, w, h)；r_pads: {"1": (x,y,w,h), "2": (x,y,w,h)}；j1_vias: [(net, x, y, dia)]；j1_other_pads: [(net, x, y, w, h)]
    返回 segs [(net, TOP, x1, y1, x2, y2, w)]。"""
    xj, yj, wj, hj = j1_pad
    xr, yr, wr, hr = r_pads["1"]
    assert yr < yj - hj, "CC 电阻 pad1 必须在 J1 CC 脚下方（布局 v6 约定 rot=270：pad1 朝上）"
    assert abs(xr - xj) <= 120, f"CC 电阻 pad1 与 J1 CC 脚横向相距 {abs(xr - xj):.1f}mil，超出「正下方直落」前提（布局变了？）"
    pb = yj - hj / 2
    dx = xr - xj

    def _rect_edges(x, y, w, h):
        return [(x - w / 2, y - h / 2, x + w / 2, y - h / 2), (x + w / 2, y - h / 2, x + w / 2, y + h / 2),
                (x + w / 2, y + h / 2, x - w / 2, y + h / 2), (x - w / 2, y + h / 2, x - w / 2, y - h / 2)]

    def _build(drop):
        """drop：竖直离开 pad 下沿多远再开始 45°（首跑自检抓到 drop=0 时斜线擦邻脚 B8 左下角 4.76 < 6）。
        线宽 J1_TRACE_W（8mil）：CC 脚与相邻 USB_DN 扇出小过孔（盘缘 6337.6）中心距 10.8mil，10mil 线半宽 5 → 铜间距 5.84 < 6；
        8mil → 6.8 ✓（与 J1 扇出段同宽同理由，用户 2026-12-07 已批准 J1 区 8mil）。CC 是 5.1k 下拉的直流偏置，8mil 无电气影响。"""
        w_ = J1_TRACE_W
        y0 = pb - drop
        y1 = y0 - abs(dx)
        # dx==0（电阻 pad1 正对 CC 脚，布局 v6c 起为常态）→ 斜段零长度；drop==0 时首段也零长度。零长度线 EDA 拒绝创建
        #   （apply16 实测：Cannot read properties of undefined (reading 'primitiveId')）→ 这里直接滤掉，不让脏数据进规划。
        cand = [(net, TOP, xj, yj, xj, y0, w_),
                (net, TOP, xj, y0, xr, y1, w_),
                (net, TOP, xr, y1, xr, yr, w_)]
        return [s for s in cand if math.hypot(s[4] - s[2], s[5] - s[3]) > 1e-6]

    def _check(segs):
        worst = {}
        def _key(k, v):
            worst[k] = min(worst.get(k, 9e9), v)
        for (n_, L, x1, y1, x2, y2, w_) in segs:
            for (vn, vx, vy, d_) in j1_vias:
                if vn != net:
                    _key("via_seg", _pt_seg_dist(vx, vy, x1, y1, x2, y2) - d_ / 2 - w_ / 2)
            for (pn, px, py, pw, ph) in j1_other_pads:
                if pn != net:
                    _key("pad_seg", min(_seg_seg_dist((x1, y1, x2, y2), e) for e in _rect_edges(px, py, pw, ph)) - w_ / 2)
            gx, gy, gw, gh = r_pads["2"]
            _key("r_gnd", min(_seg_seg_dist((x1, y1, x2, y2), e) for e in _rect_edges(gx, gy, gw, gh)) - w_ / 2)
        return {k: round(v, 2) for k, v in worst.items() if v < CLEAR - 1e-6}, worst

    # drop 从 0 起按 10mil 栅格递增，取**第一个合格值**（最小绕行；几何由自检选，不心算）
    segs, bad, worst = None, None, None
    for drop in (0.0, 10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 80.0, 100.0):
        y1 = pb - drop - abs(dx)
        if y1 <= yr + hr / 2 + 10:
            break
        cand = _build(drop)
        bad, worst = _check(cand)
        if not bad:
            segs = cand
            break
    assert segs, (f"{net} 直落线自检不合格（铜间距需 ≥{CLEAR}）：{bad} {[(k, round(v, 2)) for k, v in worst.items()]} "
                  f"—drop 已试到 100mil 仍不合格，说明邻脚/过孔几何不是「竖下再斜」能避开的，需人定拓扑")
    return segs


CC_PAIR = {"CC1": ("J1_A5", "R5_1"), "CC2": ("J1_B5", "R6_1")}


def _cc_segs(net, pads_all, j1_vias):
    """从 pads_all（main() 同一份焊盘读数）取几何 → _cc_stub。main() 写入与 _reserve_fixed() 登记障碍共用，不会手抄不一致。
    返回 segs [(net, TOP, x1, y1, x2, y2, w)]。J1 CC 脚或电阻 pad1 缺失时抛 KeyError（网表不对就不该静默跳过）。"""
    j_ref, r_ref = CC_PAIR[net]
    r_dev = r_ref.split("_")[0]
    by = {ref: (x, y, shp) for (x, y, shp, _n, _l, ref) in pads_all}
    jx, jy, js = by[j_ref]
    r = {}
    for (x, y, shp, _n, _l, ref) in pads_all:
        if ref in (f"{r_dev}_1", f"{r_dev}_2"):
            r[ref.split("_")[1]] = (x, y, shp[1], shp[2])
    others = [(n, x, y, shp[1], shp[2]) for (x, y, shp, n, _l, ref) in pads_all
              if ref.startswith("J1_") and ref not in (j_ref,) and len(_l) == 1]
    return _cc_stub(net, (jx, jy, js[1], js[2]), r, j1_vias, others)


# ===== USB D+/D− 受控差分对主干：A4 布局后的显式铺线（ECR-005 §4 第 7 步）=====
# 为什么是新的显式铺线，而不是改路点（本轮实测结论）：
#   ① A* 是 10 mil 栅格，线距只能取 10/20/30 mil，**取不到受控所需的 6.5 mil** → 交给 A* 就做不出 90 Ω。
#   ② 旧路点 `("USB_DN","J1_USB_DN_tie","R3_1")` / `("USB_DP","J1_USB_DP_tie","R2_1")` 依赖「R 列在 x≈6673 竖放」的
#      旧几何，并把两网钉在不同内层（DN=IN2 / DP=IN1）。A4 后 R2/R3 水平并排在 U1 正上方（y=1110），
#      旧路点全部失效；实测 USB_DP_MCU 因路点 `W[(None,None,"U1_14")] = [(U1V, ...)]` 强制绕右列过孔列而**未连通**。
#   ③ A4 几何已用独立脚本 _usb_pair_design.py 验证（受控并行段 35.56 mm，自检 0 违规）。
USB_R_NET = {"USB_DP": "R2", "USB_DN": "R3"}       # 网 → 串阻（R2/R3 均 rot=0，pad1=连接器侧 / pad2=MCU 侧）
USB_MCU_NET = {"USB_DP_MCU": ("R2", 14), "USB_DN_MCU": ("R3", 13)}   # 网 → (串阻, U1 引脚号)
USB_R_VIA_Y = 1170.0      # R 侧换层过孔高度（mil）：R 焊盘上缘 1137.1 + 过孔半径 12 + 余量 20.9；两过孔同高 → 配对换层
USB_DN_JOG_Y = 1200.0     # DN 顶部横移到 R3_1.x 的高度（在 DP 过孔 y=1170 之上 30，两线不交叉）
USB_MCU_Y = 1050.0        # DP_MCU 在 U1 顶排焊盘上缘 1030.2 之上、U1 本体禁布区（y≤960.7）之外的横线高度


def _usb_pair_segs(j1_ties, pads_all):
    """USB D+/D− 受控差分对的全部分段与过孔（纯几何，只依赖焊盘读数与 J1 汇合点）。

    拓扑（全部同层 Inner1 + 两端 TOP，A4 布局）：
      J1 四脚 → TOP 竖出（8mil，见 _j1_fanout）→ 小过孔 → Inner1 水平汇合
             → Inner1 横到主干竖线 x → Inner1 **竖直并行**（中心距 USB_PAIR_PITCH=20.0，受控 90 Ω）
             → R 侧各一个 Ø24 过孔（**同高 USB_R_VIA_Y** → 配对换层）→ TOP 竖进 R2_1 / R3_1
      R2_2 / R3_2 → 全 TOP、无过孔 → U1_14 / U1_13（不换层，不破坏配对）

    返回 (segs, vias, corners, merged_refs)：
      segs   [(net, layer, x1, y1, x2, y2, w)]
      vias   [(net, x, y, hole, dia)]            —— 只含 R 侧两个 Ø24 过孔（J1 小过孔由 _j1_fanout 产出）
      corners {net: [(x, y, layer)]}            —— 需对本网放行的拐点（给栅格开洞）
      merged_refs {net: [ref, ...]}             —— 已连通的端点（两端都 merged → 不再进 Prim）
    """
    by = {ref: (x, y, shp) for (x, y, shp, _n, _l, ref) in pads_all}
    P = GEO["pads"]

    def _need(ref):
        if ref not in by:
            raise SystemExit(f"USB 差分对缺焊盘 {ref}——网表/布局已变，差分对拓扑须重新推导（勿静默跳过）")
        return P[ref]

    segs, vias, corners, merged = [], [], {}, {}
    x_dp_tie, y_dp_tie, l_dp_tie = j1_ties["USB_DP"]
    x_dn_tie, y_dn_tie, l_dn_tie = j1_ties["USB_DN"]
    # 【2026-12-12 反向变异抓到的真实缺陷】主干段必须**跟随汇合点所在的层**，不能写死 IN1。
    #   变异 D（把 J1_JOIN_LAYER 改回 DN=IN2/DP=IN1）实测：DN 汇合线落在 L16、主干写在 L15，
    #   两者在 (6309, 2630) 同一点却无过孔 → **物理断路**，而布线器仍报「问题 0、自检违规 0」
    #   （自检只查同层异网铜间距，不查「同网两段是否真的连上」）。
    #   教训：显式铺线的段与它对接的前一段必须共用同一个层变量；写死层号等于把「同层」这个审计硬要求
    #   从「断言保证」降级成「靠人记得别改 J1_JOIN_LAYER」。
    assert l_dp_tie == l_dn_tie, \
        f"USB 差分对汇合层不同（DP=L{l_dp_tie} / DN=L{l_dn_tie}）→ 差分对异层，违反审计 04 项「同层」要求"
    L_MAIN = l_dp_tie
    assert L_MAIN == IN1, f"受控并行段应在 Inner1(L15)，实得 L{L_MAIN}——参考地与阻抗计算均按 Inner1 推导"

    # ---- 主干竖线 x：DP 对齐 R2_1（pad1 在左，rot=0），DN 在其右侧 USB_PAIR_PITCH ----
    x_r2, y_r2 = _need("R2_1")
    x_r3, y_r3 = _need("R3_1")
    X_DP = x_r2
    X_DN = X_DP + USB_PAIR_PITCH
    assert X_DP > max(x_dp_tie, x_dn_tie) + USB_PAIR_W, \
        f"主干竖线 x={X_DP:.1f} 必须在 J1 汇合点右侧（汇合点 {max(x_dp_tie, x_dn_tie):.1f}）"

    # ---- DP：汇合线右端 → 横到 X_DP → 竖下到过孔高 → 过孔 → TOP 竖进 R2_1 ----
    dp = [("USB_DP", L_MAIN, x_dp_tie, y_dp_tie, X_DP, y_dp_tie, USB_PAIR_W),
          ("USB_DP", L_MAIN, X_DP, y_dp_tie, X_DP, USB_R_VIA_Y, USB_PAIR_W),
          ("USB_DP", TOP, X_DP, USB_R_VIA_Y, x_r2, y_r2, TRACE_W)]
    vias.append(("USB_DP", X_DP, USB_R_VIA_Y, VIA_HOLE, VIA_DIA))
    corners["USB_DP"] = [(X_DP, y_dp_tie, L_MAIN)]
    merged["USB_DP"] = ["J1_B6", "J1_A6", "R2_1"]

    # ---- DN：汇合线右端 → 横到 X_DN → 竖下到 jog 高 → 横到 R3_1.x → 竖下到过孔高 → 过孔 → TOP 进 R3_1 ----
    #   DN 目标 R3_1 在 X_DN 右侧 164 mil（A4 两颗间距所致），必须在 DP 过孔之上横移才不与 DP 竖线交叉。
    dn = [("USB_DN", L_MAIN, x_dn_tie, y_dn_tie, X_DN, y_dn_tie, USB_PAIR_W),
          ("USB_DN", L_MAIN, X_DN, y_dn_tie, X_DN, USB_DN_JOG_Y, USB_PAIR_W),
          ("USB_DN", L_MAIN, X_DN, USB_DN_JOG_Y, x_r3, USB_DN_JOG_Y, USB_PAIR_W),
          ("USB_DN", L_MAIN, x_r3, USB_DN_JOG_Y, x_r3, USB_R_VIA_Y, USB_PAIR_W),
          ("USB_DN", TOP, x_r3, USB_R_VIA_Y, x_r3, y_r3, TRACE_W)]
    vias.append(("USB_DN", x_r3, USB_R_VIA_Y, VIA_HOLE, VIA_DIA))
    corners["USB_DN"] = [(X_DN, y_dn_tie, L_MAIN), (X_DN, USB_DN_JOG_Y, L_MAIN), (x_r3, USB_DN_JOG_Y, L_MAIN)]
    merged["USB_DN"] = ["J1_A7", "J1_B7", "R3_1"]
    assert USB_DN_JOG_Y - USB_R_VIA_Y >= USB_PAIR_W + CLEAR, \
        f"DN 横移段 y={USB_DN_JOG_Y} 与 DP 过孔 y={USB_R_VIA_Y} 间距不足（需 ≥ {USB_PAIR_W + CLEAR}）"

    # ---- MCU 侧：全 TOP 无过孔 ----
    x_r2b, y_r2b = _need("R2_2")
    x_u14, y_u14 = _need("U1_14")
    dp_mcu = [("USB_DP_MCU", TOP, x_r2b, y_r2b, x_r2b, USB_MCU_Y, TRACE_W),
              ("USB_DP_MCU", TOP, x_r2b, USB_MCU_Y, x_u14, USB_MCU_Y, TRACE_W),
              ("USB_DP_MCU", TOP, x_u14, USB_MCU_Y, x_u14, y_u14, TRACE_W)]
    corners["USB_DP_MCU"] = [(x_r2b, USB_MCU_Y, TOP), (x_u14, USB_MCU_Y, TOP)]
    merged["USB_DP_MCU"] = ["R2_2", "U1_14"]

    x_r3b, y_r3b = _need("R3_2")
    x_u13, y_u13 = _need("U1_13")
    X_DN_MCU = U1V                                   # 右列过孔列（R3_2 右侧、U1 右列 pad 右缘之外）
    assert X_DN_MCU > x_r3b and X_DN_MCU > x_u13, "DN_MCU 竖线必须在 R3_2 与 U1_13 右侧"
    dn_mcu = [("USB_DN_MCU", TOP, x_r3b, y_r3b, X_DN_MCU, y_r3b, TRACE_W),
              ("USB_DN_MCU", TOP, X_DN_MCU, y_r3b, X_DN_MCU, y_u13, TRACE_W),
              ("USB_DN_MCU", TOP, X_DN_MCU, y_u13, x_u13, y_u13, TRACE_W)]
    corners["USB_DN_MCU"] = [(X_DN_MCU, y_r3b, TOP), (X_DN_MCU, y_u13, TOP)]
    merged["USB_DN_MCU"] = ["R3_2", "U1_13"]

    for s in dp + dn + dp_mcu + dn_mcu:
        if math.hypot(s[4] - s[2], s[5] - s[3]) > 1e-6:      # 滤掉零长度段（EDA 拒绝创建）
            segs.append(s)
    return segs, vias, corners, merged


def _u1_via_col(u1, board_w):
    """U1 右列引脚的「出线过孔列」x（mil），由焊盘几何推导，勿手抄。

    v4 背景：模组馈点侧缘贴板右边（1.69mm），右列 pin 的右缘到板边只剩 1.32mm——
      放不下两层直出，只能「顶层短横 → 一列过孔 → 内层」。
    约束（全部来自 pcb-rules §12 规则表）：
      ① 过孔左缘 ≥ pad 右缘 + CLEAR（异网铜间距 6mil）
      ② 过孔右缘 ≤ 板边 - EDGE（板边 keepout 20mil，含锣边铜距边 0.3mm）
    布局 v3 时此列在 x=6690（pad 右缘 6644 + 46）；v4 pad 右缘 6798.5 → 列在 6820。
    布局若再改，只需重跑 pcb_layout.py，这里自动跟随。
    """
    right = [p for p in u1["pads"] if p["x"] == max(q["x"] for q in u1["pads"])]
    pad_r = max(p["x"] + p["pad"][1] / 2 for p in right)
    x_min = pad_r + CLEAR + VIA_DIA / 2
    x_max = board_w - EDGE - VIA_DIA / 2
    if x_min > x_max:
        raise SystemExit(f"U1 右列出线通道不足：过孔列需 x≥{x_min:.1f} 且 ≤{x_max:.1f}（布局 DFM 断言 L 应已拦截，请先跑 pcb_layout.py）")
    return x_max   # 取最靠右：离 pad 最远，pad 间过孔位最宽松


def _u1_left_edge(u1):
    """U1 左列焊盘的左缘 x（绝对 mil）。"""
    lx = min(p["x"] for p in u1["pads"])
    left = [p for p in u1["pads"] if p["x"] == lx]
    return min(p["x"] - p["pad"][1] / 2 for p in left)


def _u1_right_edge(u1):
    """U1 右列焊盘的右缘 x（绝对 mil）。"""
    rx = max(p["x"] for p in u1["pads"])
    right = [p for p in u1["pads"] if p["x"] == rx]
    return max(p["x"] + p["pad"][1] / 2 for p in right)


def _u1_rightcol_x(u1):
    """U1 右列焊盘中心 x。"""
    return max(p["x"] for p in u1["pads"])


# 布局相关几何（main() 开头由焊盘读数推导后赋值；_waypoints/_col_geom 只读）
U1V = 0.0      # U1 右列出线过孔列 x
U1P = {}       # {pin: (x, y)} U1 各脚中心
GEO = {}       # {"u1": comps 里的 U1 条目, "board": (W, H), "place": 规划}


def _col_geom(k):
    """COL_k（k=0..5）主干的显式铺线几何。布局改变时只改这里，_waypoints 与 main() 共用同一函数。

    拓扑演变（全部实测）：
      v3（模组在板中，右侧有 4.87mm 通道）：pad→过孔(6690)→内层横到竖线 x_k=6720+20k→竖到 y_h→横到左端。反梯形：高 pin 横线更低。
      v4（模组贴板右边，通道仅 1.06mm）：pad 右缘 6798.5 与板边 keepout 之间只放得下一列过孔（U1V），
        没有竖向 trunk 的位置 → 过孔下方直接在内层横穿模组本体（本体只禁顶层，内层允许）到左端。
        但右列 14 个 pin 共用一列过孔、间距 50 → 过孔之间的内层横线 y 互不相同，横穿本体时彼此平行不交叉 ✓。
        注意 GND pin1 在最下（y≈300）、天线 keepout 上缘 275.6 → 横线 y 必须 ≥ pin_y - 10（不能下探进 keepout）。
    """
    pin = {0: 4, 1: 5, 2: 6, 3: 7, 4: 8, 5: 10}[k]
    py = round(U1P[pin][1])
    # ===== v4 定稿拓扑（十三跑教训：COL 横线 y 与左列换层过孔 y 重叠是死结）=====
    #   U1 右列 pin y (450–750) 与左列有网脚 y (350/400/550/600/650/700) 重叠 4 个值；ROW/SDA/SCL 在 (6020, y) 打孔进左列 pad，
    #   过孔贯通所有层 → 任何层上同 y 的 COL 横线经过 x=6020 都撞（自检 via_copper -5 ×3）。
    #   解：COL 横线分两段，出 U1 本体左侧那段（IN1）的 y 避开左列换层过孔集合：
    #     段① BOT：过孔(U1V,py) → BOT 横到竖线 x_k=6700+20k → BOT 竖到 y_h → BOT 横到本体左侧 x=6140（pad 右缘 6109+31）
    #     段② IN1：过孔(6140, y_h) → IN1 横到左端 xl（y_h ∈ {450,500} ∪ {760,800,840,880}，均不在左列过孔集合）
    #   交叉检查（全部通过）：x_k 随 k 递增、y_h 随 k 递增 → BOT 段的竖线/横线互不穿越；IN1 段平行。
    yh = {0: 450, 1: 500, 2: 760, 3: 800, 4: 840, 5: 880}[k]
    yh = yh + (py - round(U1P[pin][1]))        # 保持与焊盘读数联动（当前为 0）
    xk = round((_u1_rightcol_x(GEO["u1"]) - 70 + 20 * k) / 10) * 10       # BOT 竖线列：右列 pad 中心 -70 起（6699+20k；≤6804 避开 U1V 过孔列）
    _lp = next(p for p in GEO["u1"]["pads"] if p["x"] == min(q["x"] for q in GEO["u1"]["pads"]))
    xi = round((_lp["x"] + _lp["pad"][1] / 2 + 31) / 10) * 10             # 段①→② 换层列：左列 pad 右缘 +31（过孔缘距 pad 21 ≥16）
    hl = IN1
    # 左端 x（IN1 段右→左）：U1 左缘左侧、「高 pin 更靠左」（引路竖线 x=xl-30 下行时落在低 pin 横线左端之外）。
    xl = _u1_left_edge(GEO["u1"]) - 60 - 30 * k          # COL5 5854 … COL0 6004
    return {"xk": xk, "yh": yh, "py": py, "xl": xl, "hl": hl, "xi": xi, "xb": BOT,
            "xa": xl - 30, "ya": max(yh - 120, round(U1P[3][1]) + 20)}   # 引路：左端左侧 30 同 y → 竖直下 ≥120，但不低于 EN(pin3) y+20


SIG_NETS = ("LCD_SDA", "LCD_SCL", "LCD_RST", "LCD_CS", "LCD_DC")   # rank 0..4
SIG_LCD_PIN = {"LCD_SDA": 10, "LCD_SCL": 9, "LCD_RST": 11, "LCD_CS": 8, "LCD_DC": 7}
SIG_U1_PIN = {"LCD_SDA": 33, "LCD_SCL": 32, "LCD_RST": 26, "LCD_CS": 25, "LCD_DC": 24}


def _sig_segs(net):
    """LCD→U1 信号 5 根显式铺线的段与过孔（纯几何，只依赖 GEO）。
    main() 的铺线段与 _reserve_fixed()（GND 预放前的预留障碍）共用——曾两处手抄不一致，改一处定义两处用。
    返回 (segs [(L,x1,y1,x2,y2)], vias [(x,y)], u1_ref, lcd_ref)。"""
    g = _sig_geom(net)
    P = GEO["pads"]
    ux, uy = P[f"U1_{SIG_U1_PIN[net]}"]
    lx, ly = P[f"LCD1_{SIG_LCD_PIN[net]}"]
    xp, yp, y1, xs, y2, xv, hl = g["xp"], g["yp"], g["y1"], g["xs"], g["y2"], g["xv"], g["hl"]
    if SIG_U1_PIN[net] in (33, 32):
        segs = [(TOP, xp, yp, xp, y1), (hl, xp, y1, xs, y1), (hl, xs, y1, xs, y2),
                (hl, xs, y2, xv, y2), (TOP, xv, y2, ux, uy)]
    else:
        segs = [(TOP, xp, yp, xp, y1), (hl, xp, y1, xs, y1), (hl, xs, y1, xs, y2),
                (hl, xs, y2, xv, y2), (TOP, xv, y2, xv, uy)]
    segs = [sg for sg in segs if not (sg[1] == sg[3] and sg[2] == sg[4])]
    corners = [(xp, y1), (xs, y1), (xs, y2), (xv, y2)]
    return segs, [(xp, y1), (xv, y2)], corners, (f"U1_{SIG_U1_PIN[net]}", f"LCD1_{SIG_LCD_PIN[net]}")


def _col_segs(k):
    """COL_k 显式铺线的段与过孔（纯几何）。返回 (segs, vias, corner_pts, stub(x,y,L), u1_pin)。"""
    g = _col_geom(k)
    py, xk, yh, xl, hl, xi = g["py"], g["xk"], g["yh"], g["xl"], g["hl"], g["xi"]
    pin = {0: 4, 1: 5, 2: 6, 3: 7, 4: 8, 5: 10}[k]
    ux, uy = GEO["pads"][f"U1_{pin}"]
    segs = [(TOP, U1V, py, ux, uy), (BOT, U1V, py, xk, py), (BOT, xk, py, xk, yh), (BOT, xk, yh, xi, yh), (hl, xi, yh, xl, yh)]
    segs = [sg for sg in segs if not (sg[1] == sg[3] and sg[2] == sg[4])]
    corners = [(U1V, py), (xk, py), (xk, yh), (xi, yh), (xl, yh)]
    return segs, [(U1V, py), (xi, yh)], corners, (xl, yh, hl), f"U1_{pin}"


def _reserve_fixed(grid, pads_all, comps, coppers, H, nets):
    """把全部「显式铺线」的段与过孔作为障碍提前登记（不写 lines）。

    为什么（2026-12-07 教训）：GND 缝合过孔要在信号 A* 之前预放，否则 A* 贪心不会给它留位置（U3 pin1 被 REXT 三面包围）；
    但显式铺线（LCD 5 根 / COL 6 根 / J1 扇出 / VBUS 桥）绕过 A*，不经过栅格检查——GND 过孔放到 IN2 的 SDA 竖线 x=5050 旁边 10mil，
    自检才抓到铜间距 -7。所以：**先登记显式铺线障碍 → 再放 GND 过孔 → 再 A***。
    显式铺线之后真正写入时同网放行，几何一字不差（同一函数产出）。"""
    n = 0
    if len(ALL_LAYERS) != 4:
        return 0
    def _reg(net, segs, vs, w=None):
        nonlocal n
        for (L, x1, y1, x2, y2) in segs:
            grid.block_seg(x1, y1, x2, y2, net, L, w=w); n += 1
        for v in vs:
            vx, vy = v[0], v[1]
            dia = v[2] if len(v) > 2 else VIA_DIA          # J1 局部小过孔带 dia；其余按全局
            grid.block_circle(vx, vy, dia / 2, [net], list(ALL_LAYERS))
            grid.block_circle(vx, vy, dia / 2, [net], ["via"], dia / 2 + CLEAR)
            grid.via_pts.append((vx, vy)); n += 1
    for net in SIG_NETS:
        segs, vs, _, _ = _sig_segs(net)
        _reg(net, segs, vs)
    for k in range(6):
        segs, vs, _, _, _ = _col_segs(k)
        _reg(f"COL{k}", segs, vs)
    # J1 竖扇出（局部小过孔）+ VBUS 上方桥（条件与 main() 一致）
    j1 = next((c for c in comps if c["d"] == "J1"), None)
    if j1:
        P = GEO["pads"]
        # 与 main() 同一取法：两网的 4 个单层 J1 脚按 x 排序
        _q = sorted([q for q in nets["USB_DN"] + nets["USB_DP"] if q["ref"].startswith("J1_") and len(q["layers"]) == 1], key=lambda q: q["x"])
        _pn = ["USB_DN" if q in nets["USB_DN"] else "USB_DP" for q in _q]
        _j1p = [(q["ref"], q["x"], q["y"], n_) for q, n_ in zip(_q, _pn)]
        _j1hs = _j1_smd_pad_h(pads_all, [r for (r, _x, _y, _n) in _j1p])
        if len(_j1p) == 4 and _j1hs and _j1p[0][2] > H * 0.5:
            segs_j, vias_j, _ties = _j1_fanout([(r, x, y, n_) for (r, x, y, n_) in _j1p], pads_all, _j1hs)
            for n_ in ("USB_DN", "USB_DP"):
                # _j1_fanout / _vbus_tie_above 的段是 7 / 6 元组且首元素是 net，_reg 要 5 元组 → 去掉 net 与 w
                # 汇合线是受控 13.5mil（内层微段 + 水平汇合），必须把 w 传下去，否则栅格按 10 登记 → 净空少 1.75mil
                _reg(n_, [sg[1:6] for sg in segs_j if sg[0] == n_ and sg[6] == J1_TRACE_W],
                     [(x, y, d) for (vn, x, y, _h, d) in vias_j if vn == n_], w=J1_TRACE_W)
                _reg(n_, [sg[1:6] for sg in segs_j if sg[0] == n_ and sg[6] != J1_TRACE_W], [], w=USB_PAIR_W)
            # ===== USB D+/D− 受控差分对（审计 04 项；A4 布局显式铺线，见 _usb_pair_segs）=====
            #   原代码 `segs_j, vias_j, _ = _j1_fanout(...)` 把 ties 丢了 → 差分对接不到汇合点。
            #   必须在 J1 扇出登记之后：主干竖线从汇合线右端出发。
            if "USB_DP" in _ties and "USB_DN" in _ties:
                _us, _uv, _, _ = _usb_pair_segs(_ties, pads_all)
                for _net_ in ("USB_DP", "USB_DN", "USB_DP_MCU", "USB_DN_MCU"):
                    # 按各段实际线宽分组登记：受控段 13.5、MCU 侧与 R 侧 TOP 引线 10。
                    #   统一按 13.5 登记会让 MCU 侧过严（栅格比自检紧 1.75mil）；统一按 10 会让受控段过松。
                    #   栅格登记的线宽必须等于 lines 里落盘的 w —— 只有一份几何口径。
                    for _w_ in {sg[6] for sg in _us if sg[0] == _net_}:
                        _reg(_net_, [sg[1:6] for sg in _us if sg[0] == _net_ and sg[6] == _w_], [], w=_w_)
                    _reg(_net_, [], [(vx, vy, d) for (vn, vx, vy, _h, d) in _uv if vn == _net_])
            # CC1/CC2 直落（TOP）：J1 扇出先建好才能自检；条件与 main() 一致（同在「J1 口朝板顶」分支内）
            for n_ in CC_PAIR:
                _reg(n_, [sg[1:6] for sg in _cc_segs(n_, pads_all, [(v[0], v[1], v[2], v[4]) for v in vias_j])], [])
        _th = [(px, py + ps[2] / 2) for (px, py, ps, _n, _l, ref) in pads_all if ref in ("J1_A4B9", "J1_B4A9") and ps[0] == "rect"]
        _cus = _circles_for(j1, coppers)
        if len(_th) == 2 and _cus:
            _reg("VBUS", [sg[1:] for sg in _vbus_tie_above(_th, [(o["x"], o["y"], o["r"]) for o in _cus])], [])
    return n


def _sig_geom(net):
    """LCD → U1 信号 5 根的显式铺线几何（v4 十四跑定稿；全部由焊盘读数推导）。

    区域死结（十三跑 46/51 根因）：信号 5 根要「向右下到 U1」，电源 3 根（LEDK/VBUS/3V3，LCD 最右三脚）要「向下进电源区」，
    两者在 LCD 焊盘正下方的顶层必然交叉。解 = 按组分配层：
      信号 5 根：TOP 短竖下 → 过孔 → IN1「横到竖列 → 竖到目标高 → 横到 U1」→ 过孔 → TOP 进 pad
      电源 3 根：TOP 直落（不加路点）
    无交叉条件：第一段横线高度与竖列 x 同序（rank 0 的 SDA 最高最左、rank 4 的 DC 最低最右）；
      所有第一段横线「向左」（竖列在各自焊盘左侧），外圈长内圈短。
    为什么显式铺线而不是路点（十四跑首跑实测）：A* 在路点之间自由选路——SDA 在 (5070,1440)→(5050,1460) 斜插绕过路点，
      膨胀区盖住 SCL 的路点 → 「格点被占 L15:LCD_SDA」。同 COL 的教训：关键主干不能交给 A* 猜。
    """
    r = SIG_NETS.index(net)
    lx, ly = GEO["pads"][f"LCD1_{SIG_LCD_PIN[net]}"]
    ux, uy = GEO["pads"][f"U1_{SIG_U1_PIN[net]}"]
    # 第一段 IN1 横线高 = 过孔高。过孔 Ø24（规则外径 ≥0.5mm）放焊盘正下方：
    #   80 → 过孔到邻脚 pad 下角的铜间距 √(17.75²+1.4²)−12 = 5.7 < 6（真 DRC 报 LCD_SDA ↔ LCD1_9/11）；
    #   90 → √(17.75²+11.4²)−12 = 9.1 ✓。LCD 焊盘 19.7 宽、缝 7.9，Ø24 过孔在两焊盘之间水平只剩 27.6−9.85−12 = 5.75，
    #   所以必须靠「往下走离开 pad 下沿」拉开距离。
    y1 = round((ly - 90 - 30 * r) / 10) * 10                  # 第一段 IN1 横线高（取整到栅格）
    xs = round((GEO["pads"]["LCD1_11"][0] - 100 + 30 * r) / 10) * 10   # 竖列 x：RST 焊盘左侧 100 起
    if SIG_U1_PIN[net] in (33, 32):                             # SDA/SCL 进左列
        y2 = round(uy / 10) * 10
        xv = round((ux - 60) / 10) * 10                         # 过孔列：与 ROW 换层过孔同列 (6020)，y 650/700 与 ROW 350–600 错开
    else:
        # RST/CS/DC 进顶排：从**上方**进（_exit_dirs 15–26 = 'U' 的本意）。
        #   十四跑二跑教训：曾从下方进（过孔放 pad 正下方 y≈950、TOP 竖上）——① 三根横线同高 y=950 在 IN1 重叠（自检 -10 ×6）；
        #   ② TOP 竖上段穿过模组本体顶层禁布区（屏蔽罩下有晶振/flash，pcb-rules §12）——显式铺线绕过了 A* 的禁布检查，自检也不查。
        #   正确做法：IN1 横线在 pad 上方 60/90/120（三根阶梯、平行不交叉）→ 过孔 → TOP 竖下进 pad（exit dir 'U'）。
        #   高度带检查：pad 上缘 1018 → 横线 ≥1060；R5 (y 1142) 在 x 6673 远离 → 1120 最高 ✓；LCD 焊盘下方区到 y 1060 之间 IN1 无其它线。
        y2 = round((uy + 60 + 30 * (r - 2)) / 10) * 10
        xv = round(ux / 10) * 10
    # 横/竖段所在内层（十四跑三跑教训）：SDA/SCL 走 **IN2**、RST/CS/DC 走 **IN1**。
    #   曾五根全放 IN1：SDA/SCL 的 IN1 横线 y 650/700 横贯 x 5051–6020，而 COL2–5 的「两段引路」竖线（x 5824–5984，从 y_h 下行到键区）
    #   必须穿过它才能出 U1 左侧 → 同层交叉，COL2/COL3 引路路点「格点被占 L15:LCD_SDA」（49/51）。
    #   IN2 上 ROW 横线 y 350–600 在 SDA/SCL 横线 650/700 下方 ✓；ROW 的 BOT 竖线换层点在 x≤5350 或 x 4260–4460 ✓。
    #   分层结果：IN1 = COL 本体外段 + RST/CS/DC + DN/DP_MCU；IN2 = ROW 横线 + SDA/SCL + USB_DN/CC 走廊。两组互不穿越。
    hl = IN2 if SIG_U1_PIN[net] in (33, 32) else IN1
    # 焊盘中心 x **不取整**：LCD 12 脚间距 27.6，取整到 10mil 栅格后相邻脚距在 20/30 交替 → 过孔↔邻脚竖线铜间距只剩 5（自检抓到）。
    #   SMD 焊盘宽 19.7 容得下 10mil 线从中心出；显式铺线不过 A*，坐标无需落栅格。
    xp = lx
    return {"xp": xp, "yp": ly, "y1": y1, "xs": xs, "y2": y2, "xv": xv, "uy": uy, "ux": ux, "hl": hl}


def _waypoints(net, a, b, grid):
    """显式拓扑约束（人定的规则，不是 A* 能自己找到的）。
    键 (net, refA, refB)：路点列表按「从 refA 出发、到 refB」的方向写；实际调用方向相反时自动反转列表。
    None 表示任意（用于多端点网络中「某一端固定」的情形）。

    来源（全部实测踩坑，坐标已随布局 v4 过时，只留结论）：
    - LCD → U1：LCD 脚与 U1 目标脚 x/y 都不对齐 → 用 45° 斜线 + 顶层单层进 U1 左列。
    - J1 → R5/R6(CC)、R2/R3(USB)：若在顶层竖穿，VBUS 到 J1 的通道被切成竖条 → 全部底层横移再竖下，按高度分层。
    - J1 两个 VBUS TH 脚之间：路点式两次都贴封装铜圆 → 改显式铺线 _vbus_tie_above（从封装上方走）。
      【2026-12-12 ECR-005】原「VBUS LCD1_3 → J1」一条已删：LCD1.3 现在属于 BL_A、不再是 VBUS 成员。
    - 3V3/EN 进 U1 pin2/3：在 U1V 列打孔、顶层短横进 pad（右列通道只容一列过孔）。"""
    # ===== 路点全部由焊盘坐标推导（2026-12-06 教训，布局 v4）=====
    #   v2/v3 的路点表是手抄坐标（LCD 5959、J1 3040、U1 6690…），布局 v4 一改（LCD 左移 16mm、J1 rot=180、模组贴边）
    #   整张表失效：路点落进焊盘膨胀区/板外，44/51 + IndexError。改布局后路点不可能「记得同步」→ 必须从读数算。
    P = GEO["pads"]        # {ref: (x, y)}  所有带网焊盘中心
    def _pt(ref):
        return P[ref]
    def _x(ref): return _pt(ref)[0]
    def _y(ref): return _pt(ref)[1]
    # 器件列表的焊盘 x/y 最小/最大（算走廊用）。ref 格式 "R5_1" → 器件名 = 首个 "_" 之前
    def _rng(devs, axis):
        v = [P[r][0 if axis == "x" else 1] for r in P if r.split("_")[0] in devs and "_tie" not in r and "_stub" not in r]
        return (min(v), max(v)) if v else (None, None)

    j1 = GEO["j1"]        # J1 外壳 bbox [x0,y0,x1,y1]
    j1_sig_y = min(_y(f"J1_{n}") for n in ("A5", "B5", "A6", "B6", "A7", "B7"))   # 信号脚 y（v4 口朝板顶 → 在 J1 下沿）
    # 【2026-12-12 ECR-005 §4 第 7 步 删除】原「R 列右缘竖线走廊」整段推导（r_x0/r_x1/cor_l/cor_r/_col/xr_l/xr_r/
    #   _order/_yh/y_dn/y_dp）随 USB 路点一起删除——它们**只**被那两条路点使用，路点删了就成了悬空变量。
    #   而且 A4 之后这段推导本身已退化：R2/R3 水平并排、两颗 y 相同（均 1110）→ _order 按 y 排序失去区分度，
    #   算出的 y_dn == y_dp，两网横移线会同高相撞。留着只会让人误以为「R 列走廊」拓扑还在生效。
    #   教训：删除路点时必须连带检查它独占的推导变量——悬空变量是「看起来还在管事」的最大陷阱。
    # 电源区（SMD 仅 TOP）的 x 范围与「右缘外竖线列」x：ROW0 的 BOT 竖线、LCD SCL/SDA 的 IN2 竖线都在这一列（异层）。
    _pw_devs = ("U2", "U3", "Q1", "C1", "C2", "C3", "C4", "C5", "C6", "R1", "R4", "R7", "TP1", "TP2")
    _pw = [P[r][0] for r in P if r.split("_")[0] in _pw_devs]
    _cut_l = min(k[0] for k in GEO["place"].get("cutouts_mil", [[GEO["board"][0]]]))
    _x0 = round(min(max(_pw) + 70, _cut_l - 80) / 10) * 10          # 电源区右缘外、切割区左缘内
    # LCD SCL/SDA 的 IN2 竖线列 x：LCD 焊盘行最右一根有网脚（LEDK，x≈5400）右侧 200——它的 TOP 斜线向右下走，正下方不能打孔。
    #   教训：曾放 ROW0 竖线右侧 50（x=5400）→ 正好是 LEDK 焊盘正下方，TOP 斜线 (5400,1360)→(5550,1210) 挡住换层点。
    # ===== LCD 焊盘下方「信号 5 根 + 电源 3 根」联合拓扑（v4 十四跑定稿，人定；几何全部由读数推导）=====
    #   区域事实（comps_v4 读数）：LCD 12 脚一行 y=1538、x 5124–5427；电源区 C2/C3 上缘 971；U1 pin24/25/26(DC/CS/RST) 在顶排 y≈1000、
    #   pin32/33(SCL/SDA) 在左列 y 700/650。LCD 焊盘只能上下出（间距 27.6）。
    #   死结（十三跑 46/51 的根因）：信号 5 根要「向右下到 U1」，电源 3 根（LEDK/VBUS/3V3 在 LCD 最右）要「向下进电源区」，
    #   两者在 LCD 焊盘正下方（x 5150–5450, y 950–1540）的顶层必然交叉——谁先布谁封死另一组。
    #   解（按组分配层，不逐根补路点）：
    #     信号 5 根 = TOP 短竖下 → 过孔 → **IN1**「横到竖列 → 竖到目标高 → 横到 U1」→ 过孔 → TOP 进 pad。
    #       无交叉充要条件：第一段横线高度与竖列 x 同序（rank 低者 y 高、x 左）：SDA(r0) SCL(r1) RST(r2) CS(r3) DC(r4)。
    #       所有第一段横线都「向左」到竖列（竖列 x 在各自焊盘左侧），外圈长、内圈短，互不穿越。
    #     电源 3 根 = **TOP 直落**电源区（焊盘正下方，x 5344–5400 → C3/U3），与信号异层，交叉全部合法。
    #   与其它网的 IN1 冲突面（实测检查）：COL 的 IN1 段 y_h ≤ 880 且 x ≥ 5854 → 在信号竖列右侧、横线 y=940 下方 ✓；
    #   （ROW 走 IN2 ✓）；EN/3V3 进 U1 右列的 IN1 线在 y ≤ 940 下方横穿 → SDA/SCL 竖线底端 650/700 处可能相遇，布线顺序上信号先占位。
    #   ROW 走 IN2 ✓。几何与推导见 _sig_geom()（信号 5 根显式铺线，不走路点）。
    # LCD → U1 信号 5 根：**显式铺线**（见 _sig_geom / main() 的 reps_extra 注入段），不走路点。
    #   十四跑教训：路点式四段钉层 → A* 在路点间斜插绕行，膨胀区盖住相邻网的路点（「格点被占 L15:LCD_SDA」）。
    #   电源 3 根（LEDK/VBUS/3V3 → LCD）不加路点：TOP 直落电源区（信号已全部让到 IN1，TOP 只剩它们）。
    W = {
        # J1 → R 列（v4：J1 口朝板顶、信号脚在下 y≈2705；R 列 x≈6673 y 1142–2087；两者之间只有空气）。
        #   同走廊同层的两根线必撞（实测 USB_DN 路点被 USB_DP 占、CC2 被 CC1 占）→ 四根线用「层 × 侧」区分：
        #     USB_DN  IN2 右走廊（tie 中点 6309 → R3 1850）   USB_DP  IN1 左走廊（tie 中点 6290 → R2 1535）
        #   横移高度按「目标越高、横线越高」错开 ≥30；每根 2 个过孔（信号脚旁 + R 焊盘旁）。
        #   4 层才有 IN1/IN2；两层时 DN/DP 都在 BOT、CC1 在 TOP、CC2 在 BOT（见下两层分支）。
        # 【2026-12-07 布局 v6】CC1/CC2 的路点已删除：R5/R6 挪到了 J1 正下方（x≈6203/6376），「R 列走廊」对它们不再成立。
        #   保留时 A* 被推着把 CC2 绕到 x=6720 折回、CC1 贴板边 x=6820（route_v13 看图）。现改为显式铺线 _cc_stub（TOP 直落）。
        #   教训：**挪动器件后必须搜一遍路点表里引用该器件的条目**——路点是按旧坐标的手工拓扑，不会自动失效。
        # 【2026-12-12 ECR-005 §4 第 7 步 删除】原 `("USB_DN","J1_USB_DN_tie","R3_1")` / `("USB_DP","J1_USB_DP_tie","R2_1")`：
        #   依赖「R 列在 x≈6673 竖放」的旧几何，并把两网钉在不同内层（DN=IN2 / DP=IN1）→ 差分对异层，
        #   不满足审计「同层」；A4 后 R2/R3 水平并排在 U1 正上方（y=1110），旧路点全部失效。
        #   现改为**显式铺线** _usb_pair_segs（同层 Inner1 + 受控 13.5/6.5），不进路点表。
        #   教训：**挪动器件后必须搜一遍路点表里引用该器件的条目**——路点是按旧坐标的手工拓扑，不会自动失效。
        # 【2026-12-12 ECR-005 删除】原表里有两条**完全相同**的 ("VBUS", "LCD1_3", "J1_A4B9")（重复键，后一条覆盖前一条）：
        #   ECR-005 改「高侧恒流 + 低侧开关」后，LCD1.3 属于 **BL_A**、不再是 VBUS 成员。
        #   → 这条路点的 refA 永远不会是 VBUS 的端点，_waypoints 永不命中（静默失效）。
        #   → VBUS 主干（U2.3 / U3.4 / C1.1 / R4.2 → J1_B4A9）改由 A* 自己找，暂不给路点。
        #   教训与 LCD_FIRST 的 BL_SW 槽位作废同源：**拓扑一改，引用旧焊盘归属的路点/优先级表会静默失效**，
        #     必须逐条核对网表归属，不能只看「表里有条目」就以为在起作用。
        # J1 两个 VBUS TH 脚之间：**从封装上方走**（y = 信号脚 + 90 ≈ 2787，TOP）。
        #   2026-12-06 教训：原路点 j1_sig_y+60 = 2757 走 IN2 横穿 → 真理 DRC 报 10 条 Slot Region/Hole to Slot Region。
        #   根因：USB-C 封装的两个中间固定脚孔是 layerId 12 的 FILL CIRCLE（r 11.8，±114.17/47.465 → 板上 (6185/6413, 2747)），
        #   不是 PAD，getAllPins 列不出；圆在 VBUS TH 脚的外侧上方，y 2735–2759 一带全层禁布；TH 脚 pad 顶 2722.6 与圆底 2735.2 之间
        #   只有 12.6mil，放不下线。下方 y<2671 是 CC/DN/DP 扇出区（过孔密集）。唯一干净通道是圆的上方（USB-C 塑料壳下顶层无铜）。
        #   现在圆已登记进 footprint_coppers.json（scan_footprint_coppers.py 自动扫），栅格会把 2735–2759 封掉。
        #   （2026-12-06 二改：路点式 A* 两次都贴圆 → 改显式铺线 _vbus_tie_above，在 main 的 VBUS 轮次调用；这里不再给路点。）
    }
    if len(ALL_LAYERS) == 2:
        W.update({
            ("3V3", None, "U1_2"): [(6806, 330, BOT), (6806, 350, TOP)],
            ("EN", None, "U1_3"): [(6826, 310, BOT), (6826, 400, TOP)],
            ("COL0", None, "U1_4"): [(5600, 310, BOT), (6700, 380, TOP)],
        })
    else:
        # ===== 4 层板：3V3/EN（pin2/3）、USB_DN/DP_MCU（pin13/14）进 U1 右侧 =====
        #   pad 59×35 的过孔禁布半径 30+16=46 → 过孔只能放到 U1V 列；最后一步顶层短横进。
        #   3V3/EN 走 **BOT 低走**（v4 十四跑实测）：IN1 上从电源区（x≈5200）横穿到 U1V 列 (6820) 没有任何可用 y——
        #     y 350/400 在 x=6020 被 ROW0/ROW1 换层过孔占；450/500 是 COL0/COL1 的 IN1 段；550–700 是 ROW2/3/SDA/SCL 过孔；
        #     760–880 是 COL2–5 的 IN1 段（十四跑首跑 3V3 IN1 横线 y=880 与 COL5 y_h=880 铜间距 -10 真短路）。
        #     BOT 上 COL 的 BOT 段全部 y≥450、ROW 竖线在 x≤5350 列 → y 330/340 横线畅通（天线 keepout 上缘 275.6+EDGE 20=295.6 之下禁布）。
        #   DN/DP_MCU（pin13/14 y 900/950）走 IN1：该高度 x>6250 的 IN1 上只有 RST/CS/DC 横线到 x 6149–6249 就止（过孔），不冲突。
        #   COL0–5 不用路点——主干「显式铺线」（见 main() 的 reps_extra 注入段）。
        #   pin_y 从焊盘读数取（U1P['pin号']），不手抄：布局 v4 J1 rot=180 教训——手抄的 y 在布局一改就全错。
        _ko_top = max(k[3] for k in GEO["place"].get("cutouts_mil", [[0, 0, 0, 0]]))   # 切割区上缘（236）
        _ant_top = GEO["place"]["antenna_keepout_mil"][3]                               # 天线区上缘（275.6）
        _y_low = round((_ant_top + EDGE + TRACE_W / 2 + 10) / 10) * 10                   # BOT 低走横线 y：295.6+5+10 → 320
        # 3V3(pin2)/EN(pin3) 走 BOT 穿过 U1 左列空脚窗口（pin36/37 无网，y=450/480 在 ROW1 过孔 400 与 ROW3 过孔 550 之间），
        #   进 U1 本体后（x ≥ 6050）45° 斜下到 pin2/3 高度，再水平到 U1V——完全避开 ROW0/ROW1 换层过孔列 (6020, 350/400) 与 U1_40 GND 过孔 (6050, 310)。
        _x_u1l = round(_u1_left_edge(GEO["u1"]) / 10) * 10   # 6050
        _y_gap0 = round((U1P[38][1] + 50) / 10) * 10         # 450（ROW1 y400 + 50）
        _y_gap1 = round((U1P[38][1] + 80) / 10) * 10         # 480（ROW3 y550 - 70）
        W[(None, None, "U1_2")] = [(None, _y_gap0, BOT), (_x_u1l, _y_gap0, BOT),
                                   (_x_u1l + 100, U1P[2][1], BOT), (U1V, U1P[2][1], BOT)]
        W[(None, None, "U1_3")] = [(None, _y_gap1, BOT), (_x_u1l + 10, _y_gap1, BOT),
                                   (_x_u1l + 90, U1P[3][1], BOT), (U1V, U1P[3][1], BOT)]
        # 【2026-12-12 ECR-005 §4 第 7 步 删除】原 `for _pin in (13, 14): W[(None,None,f"U1_{_pin}")] = [(U1V, U1P[_pin][1], IN1)]`：
        #   这是 R2/R3 还在右列竖放时代的设计——强制 USB_DP_MCU / USB_DN_MCU 绕右列过孔列 x=6818.4。
        #   A4 后 R2/R3 在 U1 正上方，本可 TOP 直落；且该路点格点会被先布的 USB_DN_MCU 占死
        #   （实测「✗ USB_DP_MCU: 未找到路径 R2_2→U1_14；[wp] 格点被占 L15:USB_DN_MCU」）。
        #   现两网改由 _usb_pair_segs 全 TOP 显式铺线（不换层 → 不破坏差分配对），不再需要路点。
        # BL_EN -> U1_9 (y=700, 夹在 COL4 y=650 与 COL5 y=750 之间)：
        #   U1 本体下方 IN2 层全空（COL 只用 BOT+IN1，ROW/SDA/SCL 的 IN2 止于 x=6020）→
        #   先在 TOP 到 (_bl_out_x, 480) 再换 IN2（避免提前换 IN2 竖穿 ROW2/ROW3），横穿 x=6020 进 U1 本体升到 y=700 到 U1V。
        if 9 in U1P:
            _bl_in_x = round((_u1_left_edge(GEO["u1"]) + 60) / 10) * 10   # 6120，在 U1 左列焊盘右侧
            _bl_out_x = round((_u1_left_edge(GEO["u1"]) - 180) / 10) * 10
            W[("BL_EN", None, "U1_9")] = [(_bl_out_x, 480, TOP), (_bl_out_x, 480, IN2), (_bl_in_x, 480, IN2), (_bl_in_x, U1P[9][1], IN2), (U1V, U1P[9][1], IN2)]
        # ===== ROW0–3 键区端 → U1 左列：整体层规划（人定，不交给 A*）=====
        #   竖段全 BOT、横段全 IN2，异层交叉合法。
        #   S5 布局下 D*5 在 x=4480（TOP SMD，占 x 4441..4519），SW*5 右固定脚 NPTH 右缘 4339，U2/C2 左缘 4601（TOP SMD）：
        #   4 条 BOT 竖线在 D*5 两侧干净带错开（避开 D35 TOP 焊盘过孔区 y 288..422）：
        #     ROW0(y350) x=4560（D35 右侧 +41mil，离 C2 y513 远）、ROW1(y400) x=4590（D35 右侧）、
        #     ROW2(y600) x=4560（y=600 在 D35 与 D25 之间无 TOP 焊盘）、ROW3(y550) x=4410（D35 左侧 -31mil、距 NPTH +71mil）
        _d5x = _x("D05_1")
        if _d5x > 4350:
            _row_x = {"ROW0": round((_d5x + 80) / 10) * 10, "ROW1": round((_d5x + 110) / 10) * 10,
                      "ROW2": round((_d5x + 80) / 10) * 10, "ROW3": round((_d5x - 70) / 10) * 10}
        else:
            _x1, _x2, _x3 = (round((_x - d) / 10) * 10 for _x, d in ((min(_pw), 100), (min(_pw), 200), (min(_pw), 300)))
            _row_x = {"ROW0": _x0, "ROW1": _x1, "ROW2": _x2, "ROW3": _x3}
        for _net, _d, _pin in (("ROW0", "D05_1", "U1_39"), ("ROW1", "D15_1", "U1_38"),
                               ("ROW2", "D25_1", "U1_34"), ("ROW3", "D35_1", "U1_35")):
            _xv = _row_x[_net]
            W[(_net, None, _pin)] = [(_xv, _y(_d), BOT), (_xv, _y(_pin), BOT), (_xv, _y(_pin), IN2), (_x(_pin) - 60, _y(_pin), IN2)]
        # LCD_SDA/SCL 的路点已在上方通用表（TOP 竖下 → IN2 → TOP 进 pad）。
        #   曾在此钉 TOP 路点 (pad 左缘-65, y)：被 ROW 进 pad 的 TOP 短横挡住、「A* 到不了」。
        # COL0–5 进 stub 左端前的「两段引路」路点（几何由 _col_geom 统一推导）。
        #   没有它时 A* 从右上方斜插到左端，在横线带内竖走/打孔穿其它 COL 的横线（实测 COL4 x=4820 竖下 240→150 穿 COL1–3，-10/-15）。
        #   几何参数（y_h/x_l）由 _col_geom() 统一推导，与 main() 显式铺线段共用同一函数（曾两处手抄不一致）。
        for _k in range(6):
            _g = _col_geom(_k)
            # 两段引路：① 左端左侧 30、同 y 同层（从左端横出）② 从①竖直下 120 再交给 A*。
            #   教训（v4 六跑 46/51）：只有一个引路点时，先布的高 pin COL 的 A* 进线从引路点「斜着」走向键区，
            #   经过后布的相邻 COL 引路点（步距 30/dy 50 → 距 58）→ 「格点被占 L15:COL4」。强制竖直下 120 后，
            #   进线在 x=xl-30 列（各 COL 错开 30、彼此平行）下降到所有横线下方，再自由走向键区。
            # 方向为「键区(None) → stub」：先到下方 (xa, ya)，再竖直上到 (xa, yh)，最后横进 stub (xl, yh)
            W[("COL%d" % _k, None, "U1_COL%d_stub" % _k)] = [(_g["xa"], _g["ya"], _g["hl"]), (_g["xa"], _g["yh"], _g["hl"])]
    for (n, ra, rb), wps in W.items():
        if n is not None and n != net:
            continue
        if ra in (None, a) and rb in (None, b):
            return _fit_layers(wps)
        if ra in (None, b) and rb in (None, a):
            return _fit_layers([None] + list(reversed(wps)))  # 反向：首路点 None = 直接从当前点出发
    return []


def _fit_layers(wps):
    """路点层适配当前层数。两层板没有 IN1/IN2：内层路点一律落到底层（两层时 BOT 是唯一可换层的一层）。
    教训（v4 十四跑）：通用表里的 LCD/CC/DN/DP 路点用了 IN1/IN2 常量，--layers 2 时直接 KeyError 15/16 崩溃——
    布局 v4 是按 4 层设计的（模组贴边、右列只有一列过孔位），两层模式对 v4 只保证「不崩且如实报告未连通数」。"""
    if len(ALL_LAYERS) == 4:
        return list(wps)
    return [None if wp is None else (wp[0], wp[1], (BOT if wp[2] in (IN1, IN2) else wp[2])) for wp in wps]


def _route_via(grid, s_, g_, net, wps, sd, gd):
    """按路点分段 A*。路点 (x, y, layer)：x/y 为 None 表示沿用上一段终点坐标；layer None = 两层候选取最短。
    路点格点若被异网堵住（前面网络占了）→ 该路点放弃，返回 None 让调用方记「未找到路径」（不猜别的路）。"""
    def _tail_via_state(path_seq):
        vpts = []
        last_via_idx = -1
        for idx in range(len(path_seq) - 1):
            if path_seq[idx][0] != path_seq[idx + 1][0]:
                vpts.append((path_seq[idx][1], path_seq[idx][2]))
                last_via_idx = idx + 1
        if last_via_idx < 0:
            return VIA_MIN_STEPS, vpts
        return min(VIA_MIN_STEPS, len(path_seq) - 1 - last_via_idx), vpts

    cur, cur_sd, whole = s_, sd, [s_]
    cur_k, seg_vias = VIA_MIN_STEPS, []
    for wp in wps:
        if wp is None:
            continue
        (wx, wy, wl) = wp
        px = cur[1] * PITCH if wx is None else wx
        py = cur[2] * PITCH if wy is None else wy
        # 路点出板 → 直接判失败（曾在布局 v4 首跑时 IndexError 崩溃：v3 路点 y=3075 在 v4 板高 2968 之外）
        if not (EDGE <= px <= GEO["board"][0] - EDGE and EDGE <= py <= GEO["board"][1] - EDGE):
            if DEBUG:
                print(f"    [wp] {net} 路点({px:.0f},{py:.0f}) 出板/进板边 keepout → 失败", file=sys.stderr)
            return None
        ix, iy = grid.idx(px, py)
        layers = [wl] if wl else list(ALL_LAYERS)
        got = None
        for L in layers:
            if not grid.passable(L, ix, iy, net):
                continue
            p_ = astar(grid, cur, (L, ix, iy), net, start_dirs=cur_sd, init_k=cur_k, prev_vias=seg_vias)
            if p_ and (got is None or len(p_) < len(got)):
                got = p_
        if not got:
            if DEBUG:
                if any(grid.passable(L, ix, iy, net) for L in layers):
                    why = "A* 到不了（扩展超限或被堵）"
                else:
                    parts = []
                    for L in layers:
                        o = grid.occ[L][iy][ix]
                        parts.append(f"L{L}:" + ("<空集>" if o is not None and not o else ("" if o is None else "/".join(sorted(o)))))
                    why = "格点被占 " + " ".join(parts)
                print(f"    [wp] {net} 路点({px:.0f},{py:.0f},{layers}) 失败: {why}", file=sys.stderr)
            return None
        whole = whole[:-1] + got
        cur, cur_sd = got[-1], None
        cur_k, seg_vias = _tail_via_state(whole)
    p_ = astar(grid, cur, g_, net, start_dirs=cur_sd, goal_dirs=gd, init_k=cur_k, prev_vias=seg_vias)
    if not p_:
        if DEBUG:
            print(f"    [wp] {net} 末段 从({cur[1]*PITCH:.0f},{cur[2]*PITCH:.0f},L{cur[0]}) 到目标失败", file=sys.stderr)
        return None
    return whole[:-1] + p_


def astar(grid, start, goal, net, max_expand=1500000, start_dirs=None, goal_dirs=None, init_k=None, prev_vias=None):
    """start/goal = (layer, ix, iy)。返回 [(layer,ix,iy), ...] 或 None。
    start_dirs / goal_dirs：焊盘的允许开口方向（_exit_dirs 返回值，'R','L','U','D' 集合）：
      起点沿 start_dirs 出；终点须从 goal_dirs 侧进入（即最后一步移动方向为 goal_dirs 的反方向）。

    状态 = (层, x, y, k)，k = 自上次换层以来已走的格数（封顶 VIA_MIN_STEPS）。k < VIA_MIN_STEPS 时禁止再换层：
        hole2Hole 0.3mm → 两过孔圆心距 ≥ 23.8mil → 10mil 栅格上至少隔 2 格（3 步）。
        _route_via 跨段调用时通过 init_k / prev_vias 继承前一段末的过孔间距状态，防止路点衔接处连打重叠加过孔。
    """
    sx, sy, sl = start[1], start[2], start[0]
    gx, gy = goal[1], goal[2]
    K = VIA_MIN_STEPS
    k0 = K if init_k is None else init_k
    h = lambda ix, iy: math.hypot(ix - gx, iy - gy)
    openq = [(h(sx, sy), 0.0, sl, sx, sy, -1, k0)]
    best = {(sl, sx, sy, k0): 0.0}
    parent = {}
    dirs = [(1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0), (1, 1, DIAG), (1, -1, DIAG), (-1, 1, DIAG), (-1, -1, DIAG)]
    DIRNAME = {(1, 0): "R", (-1, 0): "L", (0, 1): "U", (0, -1): "D"}
    DIRSET = {"R": {(1, 0), (1, 1), (1, -1)}, "L": {(-1, 0), (-1, 1), (-1, -1)}, "U": {(0, 1), (1, 1), (-1, 1)}, "D": {(0, -1), (1, -1), (-1, -1)}}
    OPP = {"R": "L", "L": "R", "U": "D", "D": "U"}
    s_allowed = set().union(*(DIRSET[a] for a in start_dirs)) if start_dirs else None
    g_allowed = set().union(*(DIRSET[OPP[a]] for a in goal_dirs)) if goal_dirs else None
    def _ok_dirs(dirs_, allowed):
        return dirs_ if not allowed else [d for d in dirs_ if d[:2] in set().union(*(DIRSET[a] for a in allowed))]
    expanded = 0
    while openq:
        f, g, L, x, y, pd, k = heapq.heappop(openq)
        if (x, y) == (gx, gy) and L == goal[0]:
            path = [(L, x, y)]
            key = (L, x, y, k)
            while key in parent:
                key = parent[key]
                path.append(key[:3])
            return path[::-1]
        if g > best.get((L, x, y, k), 1e18) + 1e-9:
            continue
        expanded += 1
        if expanded > max_expand:
            if DEBUG:
                print(f"    [astar] {net} 扩展超上限 {max_expand}，起点({sx*PITCH:.0f},{sy*PITCH:.0f}) 终点({gx*PITCH:.0f},{gy*PITCH:.0f})", file=sys.stderr)
            return None
        for di, (dx, dy, c) in enumerate(dirs):
            nx, ny = x + dx, y + dy
            if not grid.passable(L, nx, ny, net):
                continue
            # 拓扑约束：起点沿 start_dirs 出；终点从 goal_dirs 侧进（移动方向为 OPP[goal_dirs]）
            if (L, x, y) == (sl, sx, sy) and s_allowed and (dx, dy) not in s_allowed:
                continue
            if (L, nx, ny) == (goal[0], gx, gy) and g_allowed and (dx, dy) not in g_allowed:
                continue
            if dx and dy:  # 斜走不允许「削角」：两个正交邻格均须可走（防止 45° 线贴着焊盘膨胀矩形角削出 5.7<6.0）
                if not (grid.passable(L, x + dx, y, net) and grid.passable(L, x, y + dy, net)):
                    continue
            nd = di
            cost = c * PITCH + (TURN_COST * PITCH if pd >= 0 and nd != pd else 0.0)
            # 层方向偏好：顶层只鼓励横向（ROW），底层只鼓励纵向（COL）
            if (L in HORIZ_LAYERS and dy) or (L not in HORIZ_LAYERS and dx):
                cost += WRONG_WAY * PITCH
            ng = g + cost
            nk = min(K, k + 1)
            key = (L, nx, ny, nk)
            if ng < best.get(key, 1e18) - 1e-9:
                best[key] = ng
                parent[key] = (L, x, y, k)
                heapq.heappush(openq, (ng + h(nx, ny) * PITCH, ng, L, nx, ny, nd, nk))
        # 换层：通孔过孔贯穿全部铜层，任一层可直接换到任一层（代价按跨越的层数：相邻层 VIA_COST，跨 2 层 2×）
        #   多层板再加 INNER_HOP 因子：4 层时 IN1↔IN2 之间没有阻焊/介质差异，A* 会在两内层间「抖动」换层
        #   （实测 COL4 一根线 5 个过孔、横线在 IN1/IN2 间来回跳，把别的 COL 的路点位占死）。
        if k >= K and grid.via_passable(x, y, net) and (not prev_vias or all(math.hypot(x - vx, y - vy) * PITCH >= VIA_PITCH_MIN - 1e-6 for (vx, vy) in prev_vias)):
            for OL in ALL_LAYERS:
                if OL == L or not grid.passable(OL, x, y, net):
                    continue
                key = (OL, x, y, 0)
                n_span = abs(ALL_LAYERS.index(OL) - ALL_LAYERS.index(L))
                ng = g + VIA_COST * n_span * PITCH * (INNER_HOP if (len(ALL_LAYERS) == 4 and L in (IN1, IN2) and OL in (IN1, IN2)) else 1.0)
                if ng < best.get(key, 1e18) - 1e-9:
                    best[key] = ng
                    parent[key] = (L, x, y, k)
                    heapq.heappush(openq, (ng + h(x, y) * PITCH, ng, OL, x, y, -1, 0))


def compress(path):
    """格点序列 → 直线段（只留方向变化点）。返回 [(layer, x1,y1,x2,y2)]，并标出过孔位置。"""
    segs, vias = [], []
    if not path:
        return segs, vias
    i = 0
    while i < len(path) - 1:
        L, x, y = path[i]
        if path[i + 1][0] != L:  # via（格点 → mil：曾漏乘 PITCH，过孔全落到板左下角，自检抓出）
            # 通孔：同一位置连续多次换层（TOP→IN1→BOT）合并为一个过孔
            j = i
            while j + 1 < len(path) and path[j + 1][0] != path[j][0] and path[j + 1][1:] == path[j][1:]:
                j += 1
            vias.append((L, x * PITCH, y * PITCH))
            i = j
            continue
        j = i + 1
        dx, dy = path[j][1] - x, path[j][2] - y
        while j + 1 < len(path) and path[j + 1][0] == L and (path[j + 1][1] - path[j][1], path[j + 1][2] - path[j][2]) == (dx, dy):
            j += 1
        segs.append((L, x * PITCH, y * PITCH, path[j][1] * PITCH, path[j][2] * PITCH))
        i = j
    return segs, vias


def _seg_seg_dist(a, b):
    """两线段最短距离（共面）。"""
    (x1, y1, x2, y2), (x3, y3, x4, y4) = a, b
    def ccw(ax, ay, bx, by, cx, cy):
        return (cx - ax) * (by - ay) - (bx - ax) * (cy - ay)
    d1, d2 = ccw(x3, y3, x4, y4, x1, y1), ccw(x3, y3, x4, y4, x2, y2)
    d3, d4 = ccw(x1, y1, x2, y2, x3, y3), ccw(x1, y1, x2, y2, x4, y4)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)):
        return 0.0
    return min(_pt_seg_dist(x1, y1, x3, y3, x4, y4), _pt_seg_dist(x2, y2, x3, y3, x4, y4),
               _pt_seg_dist(x3, y3, x1, y1, x2, y2), _pt_seg_dist(x4, y4, x1, y1, x2, y2))


def _seg_rect_dist(x1, y1, x2, y2, rx0, ry0, rx1, ry1):
    """线段到轴对齐矩形的最短距离（不相交时）；相交返回 0。"""
    if _seg_hits_shape(x1, y1, x2, y2, (rx0 + rx1) / 2, (ry0 + ry1) / 2, ("rect", rx1 - rx0, ry1 - ry0, 0, 0), 0.0):
        return 0.0
    corners = [(rx0, ry0), (rx1, ry0), (rx1, ry1), (rx0, ry1)]
    return min(_pt_seg_dist(cx, cy, x1, y1, x2, y2) for cx, cy in corners)


def self_check(lines, vias, pads_all, keep, W, H):
    """几何自检。返回 {类别: [违规描述]}，全部为空才算通过。"""
    out = {"trace_trace": [], "trace_pad": [], "via_copper": [], "via_via": [], "edge": [], "open": []}
    # ---- 同网异层接点必须有孔（2026-12-12 反向变异 D 抓到的通用盲区）----
    #   变异 D（J1_JOIN_LAYER 改回 DN=IN2/DP=IN1）实测：DN 汇合线落在 L16、主干写在 L15，
    #   两者在 (6309, 2630) 端点重合却无过孔 → **物理断路**，而布线器报「问题 0、自检违规 0」。
    #   根因：原来自检只查「同层异网铜间距」和「板边/keepout」，**完全不查同网两段是否真的连上**。
    #   这是通用缺口，不只影响 USB 差分对——任何显式铺线写死层号、而对接段换了层，都会静默断路。
    #   判据：同网两段端点重合（<0.5mil）且层不同，该点必须有本网络的过孔；否则报 open。
    def _has_via(net, x, y, tol=1.0):
        return any(v["net"] == net and abs(v["x"] - x) < tol and abs(v["y"] - y) < tol for v in vias)
    _by_net = {}
    for a in lines:
        _by_net.setdefault(a["net"], []).append(a)
    for net, ls in _by_net.items():
        for i in range(len(ls)):
            for j in range(i + 1, len(ls)):
                a, b = ls[i], ls[j]
                if a["layer"] == b["layer"]:
                    continue
                for (px, py) in ((a["x1"], a["y1"]), (a["x2"], a["y2"])):
                    for (qx, qy) in ((b["x1"], b["y1"]), (b["x2"], b["y2"])):
                        if abs(px - qx) < 0.5 and abs(py - qy) < 0.5 and not _has_via(net, px, py):
                            out["open"].append(
                                f"{net} L{a['layer']} 与 L{b['layer']} 在 ({px:.0f},{py:.0f}) 端点重合但无过孔 → 物理断路")
    # 过孔-过孔孔缘距 ≥ HOLE2HOLE_MIL（规则 hole2Hole 0.3mm，同网也算）。
    #   A* 在 10mil 栅格会留下「过孔 → 同层走 1 格 → 过孔」的锯齿，圆心距 10~20mil；真 DRC 报 Hole to Hole（实测 2 对）。
    for i in range(len(vias)):
        for j in range(i + 1, len(vias)):
            a, b = vias[i], vias[j]
            edge = math.hypot(a["x"] - b["x"], a["y"] - b["y"]) - a["hole"] / 2 - b["hole"] / 2
            if edge < HOLE2HOLE_MIL - 0.01:
                out["via_via"].append(f"过孔 {a['net']} ({a['x']:.0f},{a['y']:.0f}) ↔ 过孔 {b['net']} ({b['x']:.0f},{b['y']:.0f}) 孔缘距 {edge:.1f} < {HOLE2HOLE_MIL:.1f}")
    # 线段-线段：同层、异网
    for i in range(len(lines)):
        a = lines[i]
        for j in range(i + 1, len(lines)):
            b = lines[j]
            if a["layer"] != b["layer"] or a["net"] == b["net"]:
                continue
            d = _seg_seg_dist((a["x1"], a["y1"], a["x2"], a["y2"]), (b["x1"], b["y1"], b["x2"], b["y2"]))
            gap = d - (a["w"] + b["w"]) / 2
            if gap < CLEAR - 0.01:
                out["trace_trace"].append(f"{a['net']} L{a['layer']} ({a['x1']:.0f},{a['y1']:.0f})-({a['x2']:.0f},{a['y2']:.0f}) ↔ {b['net']} ({b['x1']:.0f},{b['y1']:.0f})-({b['x2']:.0f},{b['y2']:.0f}) 铜间距 {gap:.1f} < {CLEAR}")
    # 线段-焊盘：异网、同层。槽孔焊盘（SLOT_REFS）的规则间距是 0.3mm（Slot Region × Track），不是 CLEAR
    for a in lines:
        for (px, py, shp, pn, pl, ref) in pads_all:
            if pn == a["net"] or a["layer"] not in pl:
                continue
            need = CLEAR + SLOT_EXTRA if ref in SLOT_REFS else CLEAR
            if shp[0] == "circle":
                d = _pt_seg_dist(px, py, a["x1"], a["y1"], a["x2"], a["y2"]) - shp[1] / 2
            else:
                _, w, h, ox, oy = shp
                d = _seg_rect_dist(a["x1"], a["y1"], a["x2"], a["y2"], px + ox - w / 2, py + oy - h / 2, px + ox + w / 2, py + oy + h / 2)
            gap = d - a["w"] / 2
            if gap < need - 0.01:
                out["trace_pad"].append(f"{a['net']} L{a['layer']} ({a['x1']:.0f},{a['y1']:.0f})-({a['x2']:.0f},{a['y2']:.0f}) ↔ {ref}({pn or '无网'}) 铜间距 {gap:.1f} < {need:.1f}{'（槽孔 0.3mm）' if ref in SLOT_REFS else ''}")
    # 过孔-异网铜（焊盘 + 走线，两层都要查）。过孔到槽孔：Slot × Via 0.152mm = CLEAR，不加 EXTRA
    for v in vias:
        for (px, py, shp, pn, pl, ref) in pads_all:
            if pn == v["net"]:
                continue
            if shp[0] == "circle":
                d = math.hypot(px - v["x"], py - v["y"]) - shp[1] / 2
            else:
                _, w, h, ox, oy = shp
                dx = max(px + ox - w / 2 - v["x"], 0.0, v["x"] - (px + ox + w / 2))
                dy = max(py + oy - h / 2 - v["y"], 0.0, v["y"] - (py + oy + h / 2))
                d = math.hypot(dx, dy)
            gap = d - v["dia"] / 2
            if gap < CLEAR - 0.01:
                out["via_copper"].append(f"过孔 {v['net']} ({v['x']:.0f},{v['y']:.0f}) ↔ {ref}({pn or '无网'}) 铜间距 {gap:.1f} < {CLEAR}")
        for a in lines:
            if a["net"] == v["net"]:
                continue
            d = _pt_seg_dist(v["x"], v["y"], a["x1"], a["y1"], a["x2"], a["y2"])
            gap = d - v["dia"] / 2 - a["w"] / 2
            if gap < CLEAR - 0.01:
                out["via_copper"].append(f"过孔 {v['net']} ({v['x']:.0f},{v['y']:.0f}) ↔ 走线 {a['net']} L{a['layer']} 铜间距 {gap:.1f} < {CLEAR}")
    # 板边 / keepout
    for a in lines:
        for (x, y) in ((a["x1"], a["y1"]), (a["x2"], a["y2"])):
            if x < EDGE or y < EDGE or x > W - EDGE or y > H - EDGE:
                out["edge"].append(f"{a['net']} 端点 ({x:.0f},{y:.0f}) 距板边 < {EDGE}")
            for k in keep:
                if k[0] - EDGE <= x <= k[2] + EDGE and k[1] - EDGE <= y <= k[3] + EDGE:
                    out["edge"].append(f"{a['net']} 端点 ({x:.0f},{y:.0f}) 进天线禁布区")
    for v in vias:
        for k in keep:
            if k[0] - EDGE <= v["x"] <= k[2] + EDGE and k[1] - EDGE <= v["y"] <= k[3] + EDGE:
                out["edge"].append(f"过孔 {v['net']} ({v['x']:.0f},{v['y']:.0f}) 进天线禁布区")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--comps", required=True)
    ap.add_argument("--holes", required=True, help="add_mx_holes.py 报告（readback[]）")
    ap.add_argument("--coppers", default=str(HERE.parent / "data" / "footprint_coppers.json"))
    ap.add_argument("--place", required=True, help="pcb_layout.py 输出（取板框、天线区）")
    ap.add_argument("--keymap", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--only-net", default=None, help="只布指定网络（调试用，逗号分隔）")
    ap.add_argument("--exclude-net", default=None, help="跳过指定网络（逗号分隔），与 --only-net 互斥")
    ap.add_argument("--pre", default=None, help="已布好的 route_plan.json：其 lines/vias 作为固定障碍登记（两阶段布线）")
    ap.add_argument("--merge", default=None, help="与 --pre 配合：输出时把 --pre 的 lines/vias/links 合并进来")
    ap.add_argument("--debug", action="store_true", help="打印路点失败/扩展超限/过孔被拦的诊断")
    ap.add_argument("--layers", type=int, default=2, choices=(2, 4), help="铜层数：2（默认）或 4（内层 15/16）")
    ap.add_argument("--matrix", default="astar", choices=("astar", "template"), help="矩阵键区布线模式：astar（默认）或 template（ECR-004 S5 确定性模板）")
    ns = ap.parse_args(argv)
    global DEBUG, ALL_LAYERS
    DEBUG = bool(ns.debug)
    ALL_LAYERS = [TOP, BOT] if ns.layers == 2 else [TOP, IN1, IN2, BOT]
    # 4 层板启用内层方向偏好：IN1 横向（ROW 总线）、IN2 纵向（COL 总线），减少内层互相切割
    global WRONG_WAY
    WRONG_WAY = 0.0 if ns.layers == 2 else 1.5
    comps = json.loads(Path(ns.comps).read_text(encoding="utf-8"))
    holes = json.loads(Path(ns.holes).read_text(encoding="utf-8")).get("readback", [])
    coppers = json.loads(Path(ns.coppers).read_text(encoding="utf-8"))
    place = json.loads(Path(ns.place).read_text(encoding="utf-8"))
    keymap = json.loads(Path(ns.keymap).read_text(encoding="utf-8"))
    W, H = place["board_mil"]
    # ---- 布局相关几何（由焊盘读数推导，供 _waypoints/_col_geom 使用；勿手抄坐标）
    global U1V, U1P, GEO
    _u1 = next(c for c in comps if c["d"] == "U1")
    U1V = _u1_via_col(_u1, W)
    U1P = {int(p["n"]): (p["x"], p["y"]) for p in _u1["pads"]}
    GEO = {"u1": _u1, "board": (W, H), "place": place, "pads": {}, "j1": None}
    _pr = max(p["x"] + p["pad"][1] / 2 for p in _u1["pads"] if p["x"] == max(q["x"] for q in _u1["pads"]))
    print(f"U1 右列过孔列 x={U1V:.1f}（pad 右缘 {_pr:.1f}，板边 {W:.1f}，通道 {(W - _pr) * 0.0254:.2f}mm）")
    keep = [place["antenna_keepout_mil"]] + list(place.get("cutouts_mil", []))   # 天线段 + 板框切割区（pcb-rules §12 R18）：全层禁布禁过孔
    grid = Grid(W, H, keep)
    # ---- 障碍登记
    pads_all = []  # (x,y,shape,net,layers,ref)
    for c in comps:
        for p in c["pads"]:
            # 封装内 NPTH（封装修正后 SW 每颗 3 个：met=false、无脚号、无网络）不在这里登记——
            # 统一由下面 --holes 按「孔缘 + NPTH_EXTRA」登记一次。否则同一孔登记两遍（一遍无 EXTRA），
            # pads_all / GEO["pads"] 里多出 72 个假焊盘，复核器会把它们当真实铜盘报间距。
            if p.get("met") is False and not (p.get("n") or "") and not (p.get("net") or ""):
                continue
            shp = _pad_shape(p, c.get("rot") or 0.0)
            # SMD 只在顶层；TH 焊盘贯穿全部铜层（4 层板时含内层）
            layers = list(ALL_LAYERS) if (p.get("hole") or p.get("layer") == 12) else [TOP]
            net = p.get("net") or ""
            # 槽孔焊盘：Slot Region 到走线 0.3mm（见 SLOT_EXTRA），障碍四周再加 SLOT_EXTRA；pads_all 里存原尺寸给复核器
            shp_occ = shp
            if p.get("hole") and p["hole"][0] == "SLOT" and shp[0] == "rect":
                shp_occ = ("rect", shp[1] + 2 * SLOT_EXTRA, shp[2] + 2 * SLOT_EXTRA, shp[3], shp[4])
            pads_all.append((p["x"], p["y"], shp, net, layers, f"{c['d']}_{p['n']}"))
            if shp_occ is not shp:
                SLOT_REFS.add(f"{c['d']}_{p['n']}")
            grid.block_shape(p["x"], p["y"], shp_occ, [net] if net else [], layers)
        for o in _circles_for(c, coppers):
            grid.block_circle(o["x"], o["y"], o["r"], [], list(ALL_LAYERS))
            pads_all.append((o["x"], o["y"], ("circle", o["r"] * 2, 0, 0), "", list(ALL_LAYERS), f"{c['d']}_fill_{o['id']}"))
    for h_ in holes:
        # 障碍按「孔缘 + NPTH_EXTRA」登记（见 NPTH_EXTRA 注释）；pads_all 里仍存真实直径给复核器/看图用
        grid.block_circle(h_["x"], h_["y"], h_["d"] / 2 + NPTH_EXTRA, [], list(ALL_LAYERS))
        pads_all.append((h_["x"], h_["y"], ("circle", h_["d"] + 2 * NPTH_EXTRA, 0, 0), "", list(ALL_LAYERS), "NPTH"))
    # 路点表用的焊盘中心字典（ref → (x,y)）；J1 外壳 bbox
    GEO["pads"] = {ref: (x, y) for (x, y, _s, _n, _l, ref) in pads_all if ref != "NPTH"}
    _j1 = next((c for c in comps if c["d"] == "J1"), None)
    if _j1:
        _jb = place.get("place", {}).get("J1", {}).get("bbox_mil")
        GEO["j1"] = _jb or [min(p["x"] for p in _j1["pads"]), min(p["y"] for p in _j1["pads"]),
                            max(p["x"] for p in _j1["pads"]), max(p["y"] for p in _j1["pads"])]
    # 板边
    for iy in range(grid.ny):
        for ix in range(grid.nx):
            px, py = ix * PITCH, iy * PITCH
            if px < EDGE or py < EDGE or px > W - EDGE or py > H - EDGE:
                for L in ALL_LAYERS:
                    grid.occ[L][iy][ix] = set()
    # 过孔禁布：障碍（非走线）周围 外径/2+CLEAR=16 → 栅格 20 内不能放过孔
    #   via_ok 不分网络 → 异网过孔不压焊盘。**GND 焊盘例外**：SMD GND 焊盘旁放 GND 过孔（缝合过孔）是设计意图，
    #   若也按 r+OCC_VIA 整圈禁布，U1 的 9 个 35.4mil 热焊盘（间距 55 < 2×35.7）禁布圈连成一片，一个 GND 过孔都放不下
    #   （实测 440 候选全 False → 真 DRC 热焊盘 No Connection）。GND 焊盘：via_ok 只禁本体 r，外圈改登记 via_occ={GND}（按网络放行）。
    for (x, y, shp, net, layers, ref) in pads_all:
        if shp[0] == "circle":
            r = shp[1] / 2
        else:
            r = max(shp[1], shp[2] if len(shp) > 2 else shp[1]) / 2
        ring = r + (0.0 if net == "GND" else OCC_VIA)
        if net == "GND":
            # 外圈按网络登记到 via_occ（block_rect 不支持 "via" 键 → 用外接圆保守近似，圆 ⊇ 矩形不会漏）
            if shp[0] != "circle":
                r_c = math.hypot(shp[1], shp[2]) / 2
            else:
                r_c = r
            grid.block_circle(x + (shp[3] if len(shp) > 3 else 0), y + (shp[4] if len(shp) > 4 else 0), r_c, ["GND"], ["via"], OCC_VIA)
        ix0, iy0 = grid.idx(x - ring, y - ring)
        ix1, iy1 = grid.idx(x + ring, y + ring)
        for iy in range(max(0, iy0), min(grid.ny - 1, iy1) + 1):
            for ix in range(max(0, ix0), min(grid.nx - 1, ix1) + 1):
                if math.hypot(ix * PITCH - x, iy * PITCH - y) <= ring:
                    grid.via_ok[iy][ix] = False
    for k in keep:
        ix0, iy0 = grid.idx(k[0] - EDGE, k[1] - EDGE)
        ix1, iy1 = grid.idx(k[2] + EDGE, k[3] + EDGE)
        for iy in range(max(0, iy0), min(grid.ny - 1, iy1) + 1):
            for ix in range(max(0, ix0), min(grid.nx - 1, ix1) + 1):
                grid.via_ok[iy][ix] = False
    # ---- U1（ESP32-S3-WROOM 模块）本体下方顶层禁布：屏蔽罩下有晶振/flash/天线匹配，顶层走线会短路或干扰射频；
    #   内层与模块之间有半固化片介质，可以走线。区域 = 模块焊盘两列之间、上下两排 pin 之间（由焊盘几何推算）。
    #   教训（4 层首跑）：去掉电源区绕行路点后 A* 抄近路从模块本体横穿到右侧 pin，_exit_dirs 的 'R' 只约束「最后一步方向」拦不住。
    #   只在 4 层板启用：两层板没有内层，U1 本体下方是必经通道（实测两层加此禁布 51→48）。
    u1 = next((c for c in comps if c["d"] == "U1"), None) if len(ALL_LAYERS) == 4 else None
    if u1:
        xs = [p["x"] for p in u1["pads"]]; ys = [p["y"] for p in u1["pads"]]
        # 边界：pad 内侧 ±40（实测 ±20 太紧 4 根线无解，±70 过孔贴 pad 内侧 4.3mil 违规；40 = pad 内侧 10 + 过孔 Ø20 + 余量 10）
        #   pad 外侧 +45：U1 pad 的过孔禁布半径 30+16=46 → 过孔只能放到 U1V 列（v3=6690，v4=6820）；顶层若沿过孔列竖走
        #   会封死相邻 pin 的过孔位（实测 COL4 顶层竖线 x=6690 y680–880 让 COL5 进 pin10 无解）。顶层只留 pad→U1V 的短横。
        grid.top_keepouts.append([min(xs) + 40, min(ys) + 40, max(xs) - 40, max(ys) - 40])
        #   曾试加 pad 外侧窄条禁布（强迫过孔放 x≥6690）：把 A* 起终点封死，10 根线无解 → 回退。U1 pin 间过孔位问题改用路点解。
    # ---- 焊盘中心格点强制对自己的网络放行（教训）
    #   LCD 引脚间距 27.6mil、J1 间距 19.7mil，都小于「焊盘半宽 + INFLATE(20)」；只按膨胀区登记，
    #   相邻脚的膨胀区会盖住本脚中心，本网络在自己的焊盘上反而「起终点被堵死」。
    #   焊盘本体属于本网络，中心格点必须是 passable；出焊盘方向仍受邻脚膨胀区约束（只能顺着焊盘长边出去）。
    terminals = []
    for (x, y, shp, net, layers, ref) in pads_all:
        if not net:
            continue
        ix, iy = grid.idx(x, y)
        px, py = ix * PITCH, iy * PITCH
        for L in layers:
            # 板边 / 天线区 / NPTH / 铜圆盖住的点不开（那类阻塞与膨胀无关，是真禁布）
            if px < EDGE or py < EDGE or px > W - EDGE or py > H - EDGE:
                continue
            if any(k[0] - EDGE <= px <= k[2] + EDGE and k[1] - EDGE <= py <= k[3] + EDGE for k in keep):
                continue
            if any(math.hypot(px - q["x"], py - q["y"]) <= q["d"] / 2 + NPTH_EXTRA for q in holes):
                continue
            cur = grid.occ[L][iy][ix]
            grid.occ[L][iy][ix] = (set(cur) if cur else set()) | {net}
            terminals.append((L, ix, iy, net))
    # ---- 两阶段布线：先布跨区长线（阶段 1），再把它们当固定障碍布短线（阶段 2）
    pre = json.loads(Path(ns.pre).read_text(encoding="utf-8")) if ns.pre else None
    if pre:
        for l in pre["lines"]:
            grid.block_seg(l["x1"], l["y1"], l["x2"], l["y2"], l["net"], l["layer"])
        for v in pre["vias"]:
            grid.block_circle(v["x"], v["y"], v["dia"] / 2, [v["net"]], list(ALL_LAYERS))
            grid.block_circle(v["x"], v["y"], v["dia"] / 2, [v["net"]], ["via"], VIA_DIA / 2 + CLEAR - VIA_SLACK)
            grid.via_pts.append((v["x"], v["y"]))
    # ---- 网络端点
    nets = {}
    for (x, y, shp, net, layers, ref) in pads_all:
        if net:
            nets.setdefault(net, []).append({"x": x, "y": y, "ref": ref, "layers": layers})
    # GND 用覆铜，不在这里走线（只在 U1 大焊盘/关键处放过孔，由 apply 脚本按参数补）
    ROUTE_SKIP = {"GND"}
    # 布线顺序：先短后长、先关键后普通
    order = []
    for n, ps in nets.items():
        if n in ROUTE_SKIP:
            continue
        if ns.only_net and n not in ns.only_net.split(","):
            continue
        if ns.exclude_net and n in ns.exclude_net.split(","):
            continue
        span = max(math.hypot(a["x"] - b["x"], a["y"] - b["y"]) for a in ps for b in ps)
        order.append((span, n))
    order.sort()
    # 关键网络先布：USB 差分对的主干最挤，必须先占通道；它的 A/B 同名脚在 J1 内部短接，不占外围通道
    # 布线顺序（教训：A* 贪心 + 无序 → 先布者把走廊占满、后布者无解）
    #   实测：LCD 区 7 根（RST/CS/DC/SCL/SDA/LEDK/USB_DP）单独跑 0 问题 0 违规，但放在 COL/ROW 之后就被挤死——
    #   它们是全板最挤、最依赖「在特定位置换层」的线，必须最先占位。规律：越需要换层/路点的越先布。
    #   1) LCD 区 7 根（全部带路点）  2) J1→R 的 CC/USB_DN/VBUS 主干（带路点）  3) 3V3/EN（带路点）
    #   4) COL0（带路点）  5) 其余 COL/ROW 按 U1 引脚号  6) 电源区短线按 span
    #   教训（v2 布局首跑）：VBUS 先布 → 它的 LCD1_3→J1 过路线把 U1 左上角竖向通道占了，3V3 到 LCD1_4 走不通；
    #   COL5 的斜线 + VBUS y=600 横线 + LEDK y=710 横线三面夹死 REXT（R4→U3 只有 280mil）。
    #   规则：**电源区内部短线先于跨区过路线**——REXT、3V3 分支先占住自己的区域，再让过路线绕。
    #   LCD 五根：SDA/SCL 走 IN2（焊盘下方打孔）必须先布——否则 RST/CS 的 TOP 绕行线（CS 绕到 x=5100 的横线 y=1440）
    #   穿过 SDA/SCL 焊盘正下方，封死换层点（v4 四层 48/51 的直接原因）。RST/CS/DC 走 LCD 背面 TOP，后布不受影响。
    # LCD_FIRST 必须与【板上实际网络表】同步，不能写死已不存在的网名。
    #   【2026-12-12 ECR-005 教训】本表原写 "BL_SW"——05 项改「高侧恒流 + 低侧开关」后 BL_SW 整网解散，
    #   PCB 上已无该网 → pri.get("BL_SW") 永不命中，槽位作废；而新网 BL_A（LCD1.3 + U3.2/3/5）不在表里 →
    #   落进 pri=99 的默认顺序，被 COL/ROW 全部布完才轮到，只能绕远路：实测 BL_A 走线 1968 mil（50.00 mm），
    #   而 LCD1_3→U3_5 直线只有 501.3 mil，绕了 3.9 倍。
    #   结论：**拓扑一改，所有按网名硬编码的表都要跟着改**——与「路点表不会自动同步」同源的教训。
    #   这里改为「BL_A 顶替 BL_SW 的槽位」+ 加一条断言：表里的网若板上不存在就打 issue，不静默放过。
    LCD_FIRST = ["BOOT", "LCD_SDA", "LCD_SCL", "LCD_RST", "LCD_CS", "LCD_DC", "LEDK",
                 "REXT", "BL_A", "BL_EN",   # 电源/背光短线与单段直连先于跨区过路线（见上方教训）
                 "VBUS", "3V3",              # 屏上方 y 1640–1760 只有 ~120mil 高度，3V3/LEDK/VBUS 三根到 LCD 的电源线
                 "USB_DP", "USB_DN", "CC1", "CC2", "EN", "COL0"]   #   都要绕那里；VBUS 端点最多（U3/C1/U2/J1/LCD）先占，3V3 后绕
    _lcd_first_missing = [n for n in LCD_FIRST if n not in nets and n != "COL0"]   # COL0 在 4 层板会被主动剔除，两层板才用
    _backlight_not_in_first = [n for n in ("BL_A", "LEDK", "BL_EN", "REXT") if n in nets and n not in LCD_FIRST]
    def _bus_key(n):
        pin = min((int(q["ref"].split("_")[1]) for q in nets[n] if q["ref"].startswith("U1_")), default=99)
        return pin
    BUS = sorted([n for n in nets if n.startswith(("COL", "ROW")) and n != "COL0"], key=_bus_key)
    if len(ALL_LAYERS) == 4:
        # 4 层板 COL 全部按 BUS 顺序（高 pin 先布）：两层板把 COL0 放在 LCD_FIRST 是为了让它先占底部 y=110 通道；
        #   4 层板 COL 主干是显式铺线，COL0 若仍最先布，其引路进线会占死 COL4/COL1 的引路路点（实测 2 断）。
        LCD_FIRST = [n for n in LCD_FIRST if n != "COL0"]
        BUS = [n for n in BUS if not n.startswith("COL")] + [n for n in BUS if n.startswith("COL")][::-1]
    PRIORITY = LCD_FIRST + BUS
    pri = {n: i for i, n in enumerate(PRIORITY)}
    order.sort(key=lambda t: (pri.get(t[1], 99), t[0]))
    lines, vias, links, issues = [], [], [], []
    # 优先级表与板上网络的同步检查（拓扑一改就会失配，静默失效比报错更危险）：
    #   反向：表里的网板上已不存在 → 槽位作废（如 ECR-005 解散的 BL_SW）
    for _n in _lcd_first_missing:
        issues.append(f"LCD_FIRST 里的 {_n} 在板上网络表中不存在——拓扑已变更，布线优先级表须同步")
    #   正向：背光网不在表内 → 会落进默认顺序（pri=99）被 COL/ROW 挤到绕远路（如 BL_A 实测绕 3.9 倍）
    for _n in _backlight_not_in_first:
        issues.append(f"背光网络 {_n} 不在 LCD_FIRST 内——会落进默认顺序（pri=99）被 COL/ROW 挤到绕远路")
    # 【2026-12-12 删除】原 placed_segs = []（(L,x1,y1,x2,y2,net)）：
    #   声明后从未被读取——真正的事实源是 lines（自检、网格堵塞、直连判阻塞都读它）。
    #   留着一份「影子台账」是隐患：它只登记 A* 与器件内直连，会漏掉 J1 斜扇出 / CC 直落 / VBUS 桥 /
    #   COL 主干 / 矩阵模板等显式铺线，任何基于它的判定都有盲区。已统一改用 lines，此处彻底移除。
    j1_ties = {}      # J1 斜扇出的汇合代表点 {net: (x, y, layer)}，跨网络迭代保留（见 _j1_fanout）
    j1_vias_all = []  # J1 扇出过孔 [(net, x, y, hole, dia)]，跨网络迭代保留（CC 直落线自检要用；先到的网填好）
    usb_pair_refs = {}  # USB 受控差分对已连通端点 {net: [ref, ...]}（见 _usb_pair_segs；四网两端全 merged → 不进 Prim）
    # ---- GND 缝合过孔（信号布线**之前**放：A* 贪心不会给它留位置——放在之后 U3 pin1 被 REXT 的 C 形绕线三面包围）
    n_fixed = _reserve_fixed(grid, pads_all, comps, coppers, H, nets)
    mat_tmpl = None
    if ns.matrix == "template":
        from matrix_template import build_matrix_template
        mat_tmpl = build_matrix_template(comps, keymap, board_mil=(W, H), trace_w_mil=TRACE_W)
        if mat_tmpl["audit"]["issues"]:
            for mi in mat_tmpl["audit"]["issues"]:
                issues.append(f"matrix_template: {mi}")
        for ml in mat_tmpl["lines"]:
            grid.block_seg(ml["x1"], ml["y1"], ml["x2"], ml["y2"], ml["net"], ml["layer"])
    n_stitch = _gnd_stitch(pads_all, grid, lines, vias, issues, mode="place")
    # 预先给每个网络选一个「已连通集合」，逐个把最近未连端点接入
    for span, net in order:
        pts = nets[net]
        # 多端点网络：Prim 式逐步扩展，每次从「已连通任一格点」到「最近未连端点」
        # 同器件同网络焊盘先短接（J1 A/B 同名脚、U2 VBUS、U3 LEDK）——这是封装内的合法直连，不占外围通道，
        # 也避免 Prim 式「先连最近」时一根竖线从两脚中间穿过把另一脚围死（USB_DP 曾因此无解）
        by_dev = {}
        for q in pts:
            by_dev.setdefault(q["ref"].split("_")[0], []).append(q)
        merged, pending, reps_extra = set(), [], []
        # ===== ECR-004 S5 矩阵确定性模板注入（--matrix template）=====
        if mat_tmpl and net in mat_tmpl["merged_by_net"]:
            for ml in mat_tmpl["lines"]:
                if ml["net"] == net:
                    lines.append(dict(ml))
                    grid.block_seg(ml["x1"], ml["y1"], ml["x2"], ml["y2"], ml["net"], ml["layer"])
            for lk in mat_tmpl["links"]:
                if lk["net"] == net:
                    links.append(dict(lk))
            merged.update(mat_tmpl["merged_by_net"][net])
        # ===== 4 层板：J1 USB-C 四个 SMD 信号脚「斜扇出」显式铺线（用户决定 2026-12-06；几何见 _j1_fanout）=====
        #   在 by_dev 循环之前一次做：四脚 DP/DN/DP/DN 交错，角色按四个脚的 x 排序统一分配，
        #   by_dev 循环每轮只看到本网的两个脚（教训：在循环里写会 assert len==4 失败）。
        #   先到的一网把两网的段、过孔全部建好；汇合点各自进本网的 reps_extra（与 COL 显式铺线同机制）。
        if len(ALL_LAYERS) == 4 and net in J1_JOIN_LAYER:
            if not j1_ties:
                _j1p = sorted([q for q in nets["USB_DN"] + nets["USB_DP"]
                               if q["ref"].startswith("J1_") and len(q["layers"]) == 1], key=lambda q: q["x"])
                _j1hs = _j1_smd_pad_h(pads_all, [q["ref"] for q in _j1p])
                if len(_j1p) == 4 and _j1hs and _j1p[0]["y"] > H * 0.5:
                    _pin_nets = ["USB_DN" if q in nets["USB_DN"] else "USB_DP" for q in _j1p]
                    _segs_j, _vias_j, j1_ties = _j1_fanout(
                        [(q["ref"], q["x"], q["y"], n_) for q, n_ in zip(_j1p, _pin_nets)], pads_all, _j1hs)
                    j1_vias_all[:] = list(_vias_j)
                    for (net_, L, x1, y1, x2, y2, w_) in _segs_j:
                        lines.append({"net": net_, "layer": L, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "w": w_, "direct": True})
                        grid.block_seg(x1, y1, x2, y2, net_, L)
                    for (net_, vx, vy, h_, d_) in _vias_j:
                        place_via(grid, vias, net_, vx, vy, hole=h_, dia=d_)
                    for net_, (tx, ty, tl) in j1_ties.items():
                        _ends = [q["ref"] for q, n_ in zip(_j1p, _pin_nets) if n_ == net_]
                        links.append({"net": net_, "from": _ends[0], "to": _ends[1], "segs": 3, "vias": 2,
                                      "direct": True, "note": "J1 vertical fanout, small via 0.45/0.2mm, inner-layer join"})
                    # ===== USB D+/D− 受控差分对（审计 04 项；A4 布局显式铺线，见 _usb_pair_segs）=====
                    #   与 _reserve_fixed 用**同一函数**产出（几何一字不差），这里只负责落盘 lines / vias / links。
                    #   四网（USB_DP / USB_DN / USB_DP_MCU / USB_DN_MCU）全部两端 merged → 不再进 Prim，
                    #   失效的旧路点也不会被查到（见 _waypoints 里已删除的 U1_13/14 与 R2_1/R3_1 条目）。
                    if "USB_DP" in j1_ties and "USB_DN" in j1_ties:
                        _us, _uv, _uc, _um = _usb_pair_segs(j1_ties, pads_all)
                        for (net_, L, x1, y1, x2, y2, w_) in _us:
                            lines.append({"net": net_, "layer": L, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "w": w_, "direct": True})
                            grid.block_seg(x1, y1, x2, y2, net_, L, w=w_)
                        for (net_, vx, vy, h_, d_) in _uv:
                            place_via(grid, vias, net_, vx, vy, hole=h_, dia=d_)
                        for net_, _pts_ in _uc.items():           # 拐点对本网放行（显式铺线不过 A*，防止后续 A* 在拐点处误判堵死）
                            for (qx, qy, qL) in _pts_:
                                ix, iy = grid.idx(qx, qy)
                                cur = grid.occ[qL][iy][ix]
                                grid.occ[qL][iy][ix] = (set(cur) if cur else set()) | {net_}
                        usb_pair_refs.update({k: list(v) for k, v in _um.items()})
                        # links 由各网迭代开头统一记一次（见 usb_pair_refs 用法），这里不记——记两遍会让 stats["routed"] 之外的
                        #   复核脚本把同一网算成两条链路。
            if net in j1_ties:
                tx, ty, tl = j1_ties[net]
                merged.update(q["ref"] for q in nets[net] if q["ref"].startswith("J1_") and len(q["layers"]) == 1)
                reps_extra.append({"x": tx, "y": ty, "ref": f"J1_{net}_tie", "layers": [tl]})
                ix, iy = grid.idx(tx, ty)
                cur = grid.occ[tl][iy][ix]
                grid.occ[tl][iy][ix] = (set(cur) if cur else set()) | {net}
        # ===== USB 受控差分对：四个网的端点已由 _usb_pair_segs 显式连通（J1 扇出那一步一次做完）=====
        #   放在 J1 扇出块**之后**：usb_pair_refs 在扇出块里才填，USB_DP 又排在最前 → 放在块前会读到空 dict。
        #   四网全部两端 merged → 不进 Prim，失效的旧路点也不会被查到。
        if net in usb_pair_refs:
            merged.update(usb_pair_refs[net])
            links.append({"net": net, "from": usb_pair_refs[net][0], "to": usb_pair_refs[net][-1],
                          "segs": sum(1 for l in lines if l["net"] == net), "vias": sum(1 for v in vias if v["net"] == net),
                          "direct": True, "note": "USB 受控差分对 w=13.5/s=6.5/中心距20.0，Inner1 并行段，R 侧配对换层"})
        # ===== 4 层板：CC1/CC2（J1 CC 脚 → 正下方电阻 pad1）显式铺线「TOP 直落」（见 _cc_stub）=====
        #   两端 merged → 单链路网，不进 Prim。若 J1 扇出尚未建（USB 网排在后面），先按同一取法把 J1 过孔算出来供自检。
        if len(ALL_LAYERS) == 4 and net in CC_PAIR:
            if not j1_vias_all:
                _q = sorted([q for q in nets["USB_DN"] + nets["USB_DP"] if q["ref"].startswith("J1_") and len(q["layers"]) == 1], key=lambda q: q["x"])
                _pn = ["USB_DN" if q in nets["USB_DN"] else "USB_DP" for q in _q]
                _hs = _j1_smd_pad_h(pads_all, [q["ref"] for q in _q])
                if len(_q) == 4 and _hs:
                    j1_vias_all[:] = _j1_fanout([(q["ref"], q["x"], q["y"], n_) for q, n_ in zip(_q, _pn)], pads_all, _hs)[1]
            _segs_c = _cc_segs(net, pads_all, [(v[0], v[1], v[2], v[4]) for v in j1_vias_all])
            for (net_, L, x1, y1, x2, y2, w_) in _segs_c:
                lines.append({"net": net_, "layer": L, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "w": w_, "direct": True})
                grid.block_seg(x1, y1, x2, y2, net_, L)
            merged.update(q["ref"] for q in pts if q["ref"] in CC_PAIR[net])
            links.append({"net": net, "from": CC_PAIR[net][0], "to": CC_PAIR[net][1], "segs": len(_segs_c), "vias": 0,
                          "direct": True, "note": "CC drop to resistor pad, TOP, no via"})
        # ===== J1 两个 VBUS TH 脚之间的连接：显式铺线「pad 顶 45° 向内上方 + 水平」（见 _vbus_tie_above）=====
        #   必须走封装上方：TH pad 顶 2722.6 与封装铜圆底 2735.2 之间只有 12.6mil；pad 正上方竖线距圆 < 11.8。
        #   路点式 A* 两次贴圆（route_v5 过孔在圆里 / route_v6 竖线 8.1）→ 钉死几何，不交给 A*。
        if len(ALL_LAYERS) == 4 and net == "VBUS":
            _th = [(px, py + ps[2] / 2) for (px, py, ps, _n, _l, ref) in pads_all if ref in ("J1_A4B9", "J1_B4A9") and ps[0] == "rect"]
            _cus = [o for c in comps if c["d"] == "J1" for o in _circles_for(c, coppers)]
            if len(_th) == 2 and _cus:
                for (net_, L, x1, y1, x2, y2) in _vbus_tie_above(_th, [(o["x"], o["y"], o["r"]) for o in _cus]):
                    lines.append({"net": net_, "layer": L, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "w": TRACE_W, "direct": True})
                    grid.block_seg(x1, y1, x2, y2, net_, L)
                # 只 merge A4B9：B4A9 留作网络端点，LCD1_3 的主干按路点从下方直接进 B4A9 焊盘。
                #   教训（route_v7 看图）：两脚都 merge、主干接桥中点 → A* 又平行复制了一小段桥（同网重复铜，难看）。
                merged.add("J1_A4B9")
                links.append({"net": "VBUS", "from": "J1_A4B9", "to": "J1_B4A9", "segs": 3, "vias": 0, "direct": True, "note": "VBUS tie above connector"})
        # ===== 4 层板：COL0–5 进 U1 右侧 pin 的主干「显式铺线」（人定拓扑，不交给 A* 猜）=====
        #   为什么不用路点：A* 对路点只有「经过」约束，两点之间的层可自由选。实测 IN1 是横向偏好层（WRONG_WAY），
        #   COL0 的横线两端路点都在 IN2、中段却走 IN1，在 x=3800 留下一段 IN2 竖线占死 COL1/COL2 的路点（48/51）。
        #   几何（每根 1 个过孔，互不交叉）：
        #     COL_k (k=0..4 ↔ pin 4,5,6,7,8)：横线 IN2 y_h = 180+20k、竖线 IN2 x_k = 6720+20k、横线左端 (5000, y_h)
        #     COL5 (pin10)：轴心 SW35 正右方出不去（见下），必须高架——横线 IN2 y=1300（R5 y1142 与 R2 y1496 之间）、
        #       竖线 x=6840（R 列 x≈6772 右缘之外）下到 750
        #     ① COL_j (j>k) 横线 y_h_j > y_h_k，经过 x_k 时 COL_k 竖线（从 y_h_k 向上）已经结束？否——
        #        COL_k 竖线从 y_h_k 升到 pin_y_k，会穿过 y_h_j > y_h_k。所以改为「高 pin 横线更低」的反梯形：
        #        y_h = 260-20k（COL0 最高 260 … COL4 最低 180），x_k = 6720+20k；
        #        COL_j (j>k) 横线 y_h_j < y_h_k 在 x_k 处：COL_k 竖线从 y_h_k 起向上 → 横线在它下方通过 ✓；COL_k 横线只到 x_k < x_j ✓
        #     角点 (6690, pin_y) 打孔顶层 46mil 进 pad；竖线 x ≥ 6720 避开 3V3/EN 过孔 (6690, 350/400)（曾 x=6700 铜间距 -5）。
        #   高度带教训（自检抓到铜间距 -44 才发现）：MX 轴体有多层铜圆 e9/e10 (轴心 ±225/-175, y-150, r33.5) 与 e11 (轴心 +25, y-300, r78.7)，
        #     且轴焊盘 Ø86.6 TH 贯穿内层 → 横线不能穿键区。键区最右列 SW35 轴心 x=4169，x≥4700 才无轴体 → 横线左端放 x=5000，
        #     「键区端 → (5000, y_h)」交给 A*（两层定稿：COL0 走底部 y=110 到 x=5400 再上；COL5 高架 y=1380）。
        #   左端 (5000, y_h) 作为该网络的「已连通代表点」进入 Prim（与 J1 tie 同机制）。
        if len(ALL_LAYERS) == 4 and net in ("COL0","COL1","COL2","COL3","COL4","COL5"):
            k = int(net[3])
            u1p = next((q for q in pts if q["ref"] == f"U1_{ {0:4,1:5,2:6,3:7,4:8,5:10}[k] }"), None)
            if u1p:
                # 五段（见 _col_geom 文档）：TOP 短横进 pad | BOT 横到竖线 | BOT 竖到 y_h | BOT 横到本体左侧 xi | 过孔 | IN1 横到左端
                #   段/过孔由 _col_segs 统一产出（与 _reserve_fixed 的预留障碍同一函数，不会手抄不一致）
                segs_fixed, _vs, _corners, (_xl, _yh, _hl), _ = _col_segs(k)
                for (L, x1, y1, x2, y2) in segs_fixed:
                    lines.append({"net": net, "layer": L, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "w": TRACE_W, "direct": True})
                    grid.block_seg(x1, y1, x2, y2, net, L)
                for (vx, vy) in _vs:
                    place_via(grid, vias, net, vx, vy)
                merged.add(u1p["ref"])
                for (qx, qy) in _corners:
                    ix, iy = grid.idx(qx, qy)
                    for L in ([_hl] if (qx, qy) == (_xl, _yh) else ALL_LAYERS):
                        cur = grid.occ[L][iy][ix]
                        grid.occ[L][iy][ix] = (set(cur) if cur else set()) | {net}
                reps_extra.append({"x": _xl, "y": _yh, "ref": f"U1_{net}_stub", "layers": [_hl]})
        # ===== 4 层板：LCD → U1 信号 5 根「显式铺线」（拓扑与推导见 _sig_geom）=====
        #   五段：TOP 短竖下 | IN1 横到竖列 | IN1 竖到目标高 | IN1 横到 U1 侧 | TOP 进 pad（左列：短横；顶排：短竖上）
        #   两个过孔：(xp, y1) 焊盘正下方、(xv, y2) U1 侧。全部两端焊盘 merged → 该网不再进 Prim（单链路网）。
        if len(ALL_LAYERS) == 4 and net in SIG_NETS:
            g = _sig_geom(net)
            u1p = next((q for q in pts if q["ref"] == f"U1_{SIG_U1_PIN[net]}"), None)
            lcdp = next((q for q in pts if q["ref"] == f"LCD1_{SIG_LCD_PIN[net]}"), None)
            if u1p and lcdp:
                #   段/过孔由 _sig_segs 统一产出（与 _reserve_fixed 的预留障碍同一函数）
                segs_fixed, _vs, _corners, _ = _sig_segs(net)
                for (L, x1, y1_, x2, y2_) in segs_fixed:
                    lines.append({"net": net, "layer": L, "x1": x1, "y1": y1_, "x2": x2, "y2": y2_, "w": TRACE_W, "direct": True})
                    grid.block_seg(x1, y1_, x2, y2_, net, L)
                for (vx, vy) in _vs:
                    place_via(grid, vias, net, vx, vy)
                # 栅格放行（同 COL 段）：拐点格点对本网开放，末点对目标层开放
                for (qx, qy) in _corners:
                    ix, iy = grid.idx(qx, qy)
                    for L in ALL_LAYERS:
                        cur = grid.occ[L][iy][ix]
                        grid.occ[L][iy][ix] = (set(cur) if cur else set()) | {net}
                merged.update({u1p["ref"], lcdp["ref"]})
                links.append({"net": net, "from": lcdp["ref"], "to": u1p["ref"], "segs": len(segs_fixed), "vias": 2, "direct": True})
        for dev, qs in by_dev.items():
            base = qs[0]
            # USB-C 同名脚（A6/B6、A7/B7）中间隔着异网脚，不能直连；标准画法：各自从焊盘下端往下，
            # 在焊盘下方汇合成 T 型，再从汇合点出主干。汇合高度取「最低焊盘下沿 - 40」。
            # 只对 SMD 信号脚做 T 型汇合；VBUS/GND 是 TH 焊盘（两层可达），直连短接即可，主干直接进焊盘
            # 「J1 的 SMD 信号脚」判定不能写死 y>2900（v3 坐标）：布局 v4 J1 rot=180 后信号脚 y=2705，整段 T 型汇合被跳过 → DP/DN 直连短路。
            # 改为：器件是 J1、两脚同高、都是单层 SMD、且在板的上半部（口朝板顶）。
            if dev == "J1" and len(qs) == 2 and qs[0]["y"] > H * 0.5 and all(q["y"] == qs[1]["y"] for q in qs) and all(len(q["layers"]) == 1 for q in qs):
                a, b = sorted(qs, key=lambda q: q["x"])
                # DN 两脚 (6270/6309) 把 DP 的 A6 (6289) 夹在中间 → 两对汇合横线同层必交叉（自检抓到铜间距 -10）。
                # 解：DN 汇合走底层（两脚各打过孔到 y 2948 底层横线，DP 的 A6 顶层竖线不被切），DP 汇合走顶层。
                # 已知限制：DN 的 A7 竖线必穿 DP 汇合横线（顶层几何必然），自检会报 1 条 trace_trace；
                #   真正的修法是 DN 在 DP 横线上方 y≈3030 就换层走底层，但那里已贴近 J1 焊盘过孔禁布区，
                #   留给 EDA 真 DRC 复核后决定（可能需要调 J1 位置或接受该处底层短接）。
                is_dn = (net == "USB_DN")
                four = len(ALL_LAYERS) == 4
                if four:
                    # 4 层板：J1 四脚已由 _j1_fanout（斜扇出，用户决定 2026-12-06）在 by_dev 循环之前显式铺线，
                    #   两个 SMD 脚已 merged、汇合点已进 reps_extra → 这里直接跳过。
                    #   被替代的旧方案（直下 + 错高过孔）几何无解：pad 正下方 19.7 间距放不下 Ø24 过孔（24 + 2×6 = 36 > 19.7），
                    #   route_v4 自检剩 4 条 DP 过孔 ↔ DN 竖线 2.6/2.7。推导见 _j1_fanout docstring（12-06 斜扇出几何草稿 j1_fanout_geom.py 已随小过孔方案废弃）。
                    continue
                tie_L = BOT if is_dn else TOP
                tie_L = BOT if is_dn else TOP
                yb = a["y"] - 51.2 / 2 - (60 if is_dn else 80)   # DN 底层汇合 y=3012（在 DP 横线 2992 上方，不穿它）；DP 顶层 2992
                nvias = 0
                for q in qs:
                    lines.append({"net": net, "layer": TOP, "x1": q["x"], "y1": q["y"], "x2": q["x"], "y2": yb, "w": TRACE_W, "direct": True})
                    grid.block_seg(q["x"], q["y"], q["x"], yb, net, TOP)
                    if is_dn:
                        place_via(grid, vias, net, q["x"], yb)
                        nvias += 1
                lines.append({"net": net, "layer": tie_L, "x1": a["x"], "y1": yb, "x2": b["x"], "y2": yb, "w": TRACE_W, "direct": True})
                grid.block_seg(a["x"], yb, b["x"], yb, net, tie_L)
                links.append({"net": net, "from": a["ref"], "to": b["ref"], "segs": 3, "vias": nvias, "direct": True})
                merged.update(q["ref"] for q in qs)
                # 汇合点作为该器件的唯一代表进入 Prim
                tie = {"x": (a["x"] + b["x"]) / 2, "y": yb, "ref": f"J1_{net}_tie", "layers": [tie_L]}
                ix, iy = grid.idx(tie["x"], tie["y"])
                cur = grid.occ[tie_L][iy][ix]
                grid.occ[tie_L][iy][ix] = (set(cur) if cur else set()) | {net}
                reps_extra.append(tie)
                continue
            for q in qs[1:]:
                L = next((l for l in base["layers"] if l in q["layers"]), None)
                # 直连线段不能穿过任何异网焊盘（J1 的 B7→A7 中间隔着 A6，直连会横穿 A6 → 交给 A*）
                blocked = any(
                    pn and pn != net and L in pl and _seg_hits_shape(base["x"], base["y"], q["x"], q["y"], px, py, ps, CLEAR + TRACE_W / 2)
                    for (px, py, ps, pn, pl, _r) in pads_all)
                # 【2026-12-12 修复】直连线段也不能穿过【已布的异网走线】。
                #   教训（ECR-005 重布线基线）：BL_A 的 U3.2→U3.5 器件内直连竖线 (5393.7,939.2)→(5393.7,1029.3)
                #   直接穿过先布的 REXT 走线 (5590,980)→(5390,980)，自检报 3 条 trace_trace 铜间距 -10/-6.3/3.7。
                #   旧实现只查 pads_all，漏查已布走线；placed_segs 声明了却从未使用（已删除，见下方说明）。
                #   同器件直连本意是「封装内合法短接、不占外围通道」，但它不豁免与异网走线的间距——
                #   违反就退回 pending 交给 A*（A* 会被 grid 正确堵塞）。
                #   以 lines（全部已布线段，含 J1 斜扇出 / CC 直落 / VBUS 桥 / COL 主干 / 矩阵模板等显式铺线）
                #   为唯一事实源，而不是另建一份 placed_segs —— 另建会漏登记显式铺线，等于检查有盲区。
                #   中心距下限 = 两线半宽之和 + 铜间距（J1 扇出段是 8mil，其余 10mil，按各自 w 算）。
                #   距离函数复用第 1343 行原有的 _seg_seg_dist（2 元组签名），与 self_check 用的是同一个实现：
                #   【命名冲突教训】本轮先在第 273 行加过一个 8 标量参数版 _seg_seg_dist，模块级后定义覆盖先定义，
                #   原有 2 元组版遮蔽了它 → TypeError: takes 2 positional arguments but 8 were given。
                #   结论：新增几何工具前必须先 grep 同名函数（本文件 _pt_seg_dist/_seg_seg_dist/_seg_rect_dist
                #   都是单例）；且「布时判定」与「布后自检」必须共用同一个距离实现，否则会出现两套几何口径。
                if not blocked and L is not None:
                    for _ln in lines:
                        if _ln["net"] == net or _ln["layer"] != L:
                            continue
                        _need = (TRACE_W + _ln.get("w", TRACE_W)) / 2 + CLEAR
                        if _seg_seg_dist((base["x"], base["y"], q["x"], q["y"]),
                                         (_ln["x1"], _ln["y1"], _ln["x2"], _ln["y2"])) < _need:
                            blocked = True
                            break
                if L is None or blocked:
                    pending.append(q)   # 稍后与其他器件一起进 Prim
                    continue
                merged.add(q["ref"])
                lines.append({"net": net, "layer": L, "x1": base["x"], "y1": base["y"], "x2": q["x"], "y2": q["y"], "w": TRACE_W, "direct": True})
                grid.block_seg(base["x"], base["y"], q["x"], q["y"], net, L)
                links.append({"net": net, "from": base["ref"], "to": q["ref"], "segs": 1, "vias": 0, "direct": True})
        # 每个器件只留一个代表点进入 Prim（其余焊盘已在器件内部直连）
        endpoints = [q for q in pts if q["ref"] not in merged] + reps_extra
        connected, remaining = endpoints[:1], endpoints[1:]
        while remaining:
            # 选最近的未连端点
            best = None
            for r_ in remaining:
                for c_ in connected:
                    d = math.hypot(r_["x"] - c_["x"], r_["y"] - c_["y"])
                    if best is None or d < best[0]:
                        best = (d, r_)
            _, r_ = best
            # 起点：已连通端点里离 r_ 最近的那个（简化：直接用它），终点 r_
            src = min(connected, key=lambda c_: math.hypot(r_["x"] - c_["x"], r_["y"] - c_["y"]))
            # 起终点层：优先顶层；TH 焊盘两层都行 → 由 A* 决定（起终点给两个层候选，取最短）
            # 键区内 COL 总线（SW→SW）固定走底层：ROW 必须在顶层横穿键区，COL 若也在顶层会把它切断
            both_sw = src["ref"].startswith("SW") and r_["ref"].startswith("SW")
            cands = _fanout(src, net, grid, lines, links, pads_all, both_sw)
            gcands = _fanout(r_, net, grid, lines, links, pads_all, both_sw)
            if not cands or not gcands:
                issues.append(f"{net}: 起终点格点被堵死 {src['ref']}→{r_['ref']}")
                remaining.remove(r_)
                continue
            path = None
            sd, gd = _exit_dirs(src), _exit_dirs(r_)
            for s_ in cands:
                for g_ in gcands:
                    wps = _waypoints(net, src["ref"], r_["ref"], grid)
                    p_ = _route_via(grid, s_, g_, net, wps, sd, gd)
                    if p_ and (path is None or len(p_) < len(p_)):
                        path = p_
                    if p_:
                        break
                if path:
                    break
            # 注意：路点失败后不要「无路点重试」——曾加过放宽重试，结果 USB_DP 绕过路点偷走顶层竖线，
            # 把 CC2/VBUS 的通道封死。路点失败 = 真堵了，要改路点/顺序，不是放宽。
            if not path:
                issues.append(f"{net}: 未找到路径 {src['ref']}→{r_['ref']}")
                remaining.remove(r_)
                continue
            segs, vs = compress(path)
            for (L, x1, y1, x2, y2) in segs:
                lines.append({"net": net, "layer": L, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "w": TRACE_W})
                grid.block_seg(x1, y1, x2, y2, net, L)
            for (L, x, y) in vs:
                place_via(grid, vias, net, x, y)
            connected.append(r_)
            remaining.remove(r_)
            links.append({"net": net, "from": src["ref"], "to": r_["ref"], "segs": len(segs), "vias": len(vs)})
    # ---- GND 缝合过孔复核（信号线布完后再查一遍：被后续走线挤占则报）
    _gnd_stitch(pads_all, grid, lines, vias, issues, mode="check")
    # ---- 几何自检（规则：返回值说成功 ≠ 真成功；「问题 0」只说明 A* 找到了路，不说明几何合法）
    #   ① 异网走线间距 ≥ CLEAR  ② 走线到异网焊盘 ≥ CLEAR  ③ 走线/过孔不进 keepout、不出板边
    #   ④ 过孔到异网铜 ≥ CLEAR  ⑤ 同网线段去重后数量与 grid 登记一致
    check = self_check(lines, vias, pads_all, keep, W, H)
    stats = {"nets": len(nets), "routed": len({l['net'] for l in links}) if links else 0,
             "lines": len(lines), "vias": len(vias), "gnd_stitch": n_stitch, "issues": len(issues), "check": {k: len(v) for k, v in check.items()}}
    if ns.merge and pre:
        lines = pre["lines"] + lines
        vias = pre["vias"] + vias
        links = pre["links"] + links
        check = self_check(lines, vias, pads_all, keep, W, H)
        nbad = sum(len(v) for v in check.values())
        stats = {"nets": len(nets), "lines": len(lines), "vias": len(vias), "issues": len(issues), "check": {k: len(v) for k, v in check.items()}}
    out = {"note": "pcb_route.py 规划（mil，原点=板左下角）", "pitch": PITCH, "trace_w": TRACE_W, "clear": CLEAR,
           "lines": lines, "vias": vias, "links": links, "issues": issues, "check": check, "stats": stats}
    Path(ns.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    nbad = sum(len(v) for v in check.values())
    print(f"网络 {stats['nets']}，走线 {stats['lines']} 段，过孔 {len(vias)}，问题 {len(issues)}，自检违规 {nbad} → {ns.out}")
    for i in issues[:30]:
        print("  ✗", i)
    for k, v in check.items():
        for i in v[:15]:
            print(f"  ! [{k}] {i}")
    return 0 if not issues and nbad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
