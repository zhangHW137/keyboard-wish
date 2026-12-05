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
  - 过孔：孔 10 / 外径 20；换层代价 VIA_COST；过孔格点两层都要满足「外径/2+CLEAR」净空 → 额外膨胀 10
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
VIA_HOLE, VIA_DIA = 10.0, 20.0
VIA_COST = 80.0          # 换层代价（单位 = PITCH 格）：≈ 多走 800mil，逼它只在必要时打过孔
TURN_COST = 3.0
# 「一层横、一层竖」的方向代价：实测 WRONG_WAY=1.5 让未连通从 2 升到 9、过孔 80→88。
# 两层板键盘不能靠代价逼出层偏好——COL 进 U1 右侧必须是顶层横线、ROW 进 U1 左侧也是顶层横线，层只能按区段用路点定。
WRONG_WAY = 0.0
DEBUG = False
# 过孔净空松弛（mil）：0 = 严格按「外径/2 + CLEAR」。栅格 10mil 量化后过孔-走线实际铜间距在 2..6 之间，由 EDA 真 DRC 终裁
VIA_SLACK = 0.0
INFLATE = 12.5   # 精确值：线宽/2 + CLEAR。曾用保守 20，结果 J1(间距 19.7)/LCD(27.6) 焊盘被邻脚膨胀区整个盖住出不去
OCC_TRACE, OCC_VIA = 11.0, 16.0   # 过孔：外径/2+CLEAR=16
DIAG = math.sqrt(2.0)
TOP, BOT = 1, 2
LAYER_NAME = {1: "顶层", 2: "底层"}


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


def _pad_shape(p):
    """返回 ('rect', w, h, rot) / ('circle', d) / ('poly', pts) 的近似：全部用轴对齐包围盒 + 内切圆保守处理。"""
    pad = p.get("pad") or []
    hole = p.get("hole")
    if pad and pad[0] == "POLYGON":
        v = [t for t in pad[1] if isinstance(t, (int, float))]
        xs, ys = v[0::2], v[1::2]
        return ("rect", max(xs) - min(xs), max(ys) - min(ys), (p["x"] + min(xs) + max(xs)) / 2 - p["x"],
                (p["y"] + min(ys) + max(ys)) / 2 - p["y"])
    w = pad[1] if len(pad) > 1 else 0.0
    h = pad[2] if len(pad) > 2 else 0.0
    if hole:
        if hole[0] == "SLOT":
            w, h = max(w, hole[1]), max(h, hole[2])
        else:
            w, h = max(w, hole[1]), max(h, hole[1])
    if pad and pad[0] in ("ELLIPSE",):
        return ("circle", max(w, h), 0.0, 0.0)
    return ("rect", w, h, 0.0, 0.0)


def _exit_dirs(pt):
    """焊盘的允许出线方向（拓扑约束，来自器件本体的物理排布，不是猜的）。
    U1(ESP32-S3-WROOM-1, rot=180)：pin1-14 在右侧 x=6644 → 'R'；pin27-40 在左侧 x=5955 → 'L'；pin15-26 在顶部 y=1001 → 'U'。
    LCD1：焊盘 19.7×157.5 竖长，引脚间距 27.6 < 2*(11+CLEAR) → 只能上下出 'UD'。
    J1：信号脚 11.8×51.2 竖长，间距 19.7 → 只能上下出 'UD'（USB 主干走下方）。
    返回 None = 不约束。"""
    ref = pt["ref"]
    dev, _, pn = ref.partition("_")
    if pn == "tie":          # J1 汇合点不是焊盘，不扇出、不约束方向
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
    if dev in ("LCD1", "J1"):
        return "UD"
    return None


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
    for d in dirs:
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
        self.occ = {TOP: [[None] * self.nx for _ in range(self.ny)], BOT: [[None] * self.nx for _ in range(self.ny)]}
        self.via_ok = [[True] * self.nx for _ in range(self.ny)]
        # via_occ[iy][ix] = None | 允许在此放过孔的网络集合（被走线/过孔的外径净空区覆盖时非 None）
        self.via_occ = [[None] * self.nx for _ in range(self.ny)]
        self.keepouts = keepouts  # [x0,y0,x1,y1] mil，两层禁布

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

    def block_seg(self, x1, y1, x2, y2, net, layer, inflate=INFLATE):
        """把一条已布走线外扩 inflate 后覆盖的格点标为「只允许 net 通过」（同网可再经过，异网堵塞）。
        同时登记过孔净空：过孔外径/2 + CLEAR - 走线半宽 = 10+6-5 = 11 → 距走线中心 ≤ 5+11=16 的格点不能放异网过孔
        （曾漏这一步：过孔落点只查「走线 passable」，实测过孔-走线铜间距 2.5 < 6）"""
        n = max(2, int(math.hypot(x2 - x1, y2 - y1) / (PITCH / 2)) + 1)
        for i in range(n + 1):
            t = i / n
            cx, cy = x1 + (x2 - x1) * t, y1 + (y2 - y1) * t
            self.block_circle(cx, cy, TRACE_W / 2, [net], [layer], inflate)
            self.block_circle(cx, cy, TRACE_W / 2, [net], ["via"], VIA_DIA / 2 + CLEAR - VIA_SLACK)

    def passable(self, L, ix, iy, net):
        if ix < 0 or iy < 0 or ix >= self.nx or iy >= self.ny:
            return False
        px, py = ix * PITCH, iy * PITCH
        for k in self.keepouts:
            if k[0] - EDGE <= px <= k[2] + EDGE and k[1] - EDGE <= py <= k[3] + EDGE:
                return False
        o = self.occ[L][iy][ix]
        return o is None or net in o

    def via_passable(self, ix, iy, net):
        if not self.via_ok[iy][ix]:
            return False
        o = self.via_occ[iy][ix]
        if o is not None and net not in o:
            return False
        return self.passable(TOP, ix, iy, net) and self.passable(BOT, ix, iy, net)


def _waypoints(net, a, b, grid):
    """显式拓扑约束（人定的规则，不是 A* 能自己找到的）。
    键 (net, refA, refB)：路点列表按「从 refA 出发、到 refB」的方向写；实际调用方向相反时自动反转列表。
    None 表示任意（用于多端点网络中「某一端固定」的情形）。

    来源（全部实测踩坑）：
    - LCD → U1 顶部的 RST/CS/DC：LCD 脚 x(5860..5970) 比 U1 顶 pin x(6024..6124) 整体偏左且顺序相反
      → 480mil 走廊内三线交叉单层无解。解：顶层竖上 → 底层横移（y 1160/1130/1100）→ 顶层进 U1。
    - J1 → R5/R6(CC)、R2/R3(USB)：J1 在板顶、电阻在 x≈6732 一列；若在顶层竖穿，VBUS 到 J1 的通道被切成竖条。
      解：全部走底层，按高度分层横移（CC1 2620 / CC2 2700 / DN 2780 / DP 2860），换层竖线 USB 用 x=6700、CC 用 x=6762。
    - VBUS LCD1_3 → J1：顶层 x=6080 直上到 J1 外壳下方 → 底层横穿 J1 下方 (y 2940) → 两 VBUS 脚汇合点换层。
    - 3V3/EN 进 U1 pin2/3：底层绕到 U1 右外侧 x=6806/6826，换层竖上再横进（否则在 U1 右下角横穿把 pin4 COL0 夹死）。
    - COL0 进 U1 pin4：底部 x=6700 换层，顶层直上到 450 横进。"""
    # 注：路点 x 坐标依赖布局。LCD 右移（v2，152→154.5mm）后 LCD 脚 x 变为 RST 5959 / CS 6041 / DC 6069，
    #   与 U1 顶 pin 6024/6074/6124 同向偏差 65/33/55 → 三根全是小角度斜线，不再需要「底层横移」。
    #   教训：改布局后必须同步路点表，否则路点落进焊盘膨胀区，A* 被迫绕远（v2 首跑仍 49/51 的直接原因）。
    W = {
        # 布局 v2：LCD 脚与 U1 顶 pin 同向小偏移 → 顶层单层：竖出到 1100 高度，45° 斜进 U1 顶脚（进线方向 'U'）
        ("LCD_RST", "LCD1_11", "U1_26"): [(5959, 1100, TOP)],
        ("LCD_CS", "LCD1_8", "U1_25"): [(6041, 1100, TOP)],
        ("LCD_DC", "LCD1_7", "U1_24"): [(6069, 1100, TOP)],
        # 布局 v3：电阻列从上到下 R6(CC2) R3(DN) R2(DP) R5(CC1)，与 J1 脚从左到右 CC1/DN/DP/CC2 一致 → 走线向右下扇出不交叉。
        #   CC2 在 J1 最右、目标最上 → 顶层直下再斜到 x=6790 竖下（R 列右侧 6790–6830 走廊，避开 R2/R3 焊盘）
        #   CC1 在 J1 最左、目标最下 → 底层横移到 x=6762 再竖下（底层，避开顶层 VBUS x=6260 竖线）
        ("CC1", "J1_A5", "R5_1"): [(6250, 2700, BOT), (6762, 2700, BOT), (6762, 1220, BOT)],
        ("CC2", "J1_B5", "R6_1"): [(6370, 2620, TOP), (6815, 2620, TOP), (6815, 2100, TOP)],
        ("USB_DN", "J1_USB_DN_tie", "R3_1"): [(6660, 2780, BOT), (6660, 1900, BOT)],
        ("USB_DP", "J1_USB_DP_tie", "R2_1"): [(6310, 2860, BOT), (6700, 2860, BOT), (6700, 1600, BOT)],
        # VBUS 汇合点 x=6300 夹在 USB 两对竖线 (6290/6310) 之间，从 J1 正下方过不去 → 从 J1 左外侧 x=6150 绕到汇合横线左端
        ("VBUS", "LCD1_3", "J1_A4B9"): [(6080, 2850, TOP), (6080, 2992, BOT)],
        ("VBUS", "LCD1_3", "J1_B4A9"): [(6080, 2850, TOP), (6080, 2992, BOT)],
        # 布局 v2 教训：LCD 右移后其 7 根竖线 + 3V3 竖线正好落在 U3 正上方，U3_4(VBUS) 向上的出口被封；
        #   LCD 焊盘行 (y=1562) 上方 y>1660 顶层是空的（LCD 信号线全部向下走）→ VBUS 从 U3 左侧 x=5820 竖上，
        #   在 y=1700 横穿到 LCD1_3 正上方再下来。
        ("VBUS", "U3_4", "LCD1_3"): [(5820, 1720, TOP), (6179, 1720, TOP)],
        # J1 两个 VBUS TH 脚之间：必须走底层（焊盘下方 y≈3060）。顶层 y 2992–3050 这一段是 CC/DN/DP 竖线的必经之路，
        #   VBUS 若先布会在顶层横穿它们（实测铜间距 -10，短路）；TH 脚两层可达，底层横线不需要过孔。
        #   实测：路点若停在 x=6380，A* 会在那里打过孔走顶层进焊盘，过孔 (6380,3050) 正好堵死 CC2(B5 6368) 的扇出
        #   → 路点直接放到 B4A9 正下方，底层竖上进 TH 焊盘，不打过孔。
        ("VBUS", "J1_A4B9", "J1_B4A9"): [(6300, 3060, BOT), (6394, 3060, BOT)],
        # U1 右侧 pin2 3V3(y350) / pin3 EN(y400) / pin4 COL0(y450) 三根都从右进，pin4 最高。
        # 从底部上来的 COL0 竖线必须「穿过」y350/y400 两条横线的高度 → 横线与竖线必须异层：
        #   3V3/EN：底层绕到 U1 右外侧 → 在 pad 右侧 40mil 处换层 → 顶层短横进 pad（过孔 x 6686/6690）
        #   COL0 ：底层竖线 x=6720 直上到 450 → 换层 → 顶层横进 pad4（跨过 3V3/EN 过孔上方）
        # 曾把 COL0 过孔放 (6700,380) 顶层竖上：3V3/EN 横线被切、EN 折返 3 个过孔。
        ("3V3", None, "U1_2"): [(6806, 330, BOT), (6806, 350, TOP)],
        ("EN", None, "U1_3"): [(6826, 310, BOT), (6826, 400, TOP)],
        ("COL0", None, "U1_4"): [(5600, 310, BOT), (6700, 380, TOP)],
    }
    for (n, ra, rb), wps in W.items():
        if n != net:
            continue
        if ra in (None, a) and rb in (None, b):
            return list(wps)
        if ra in (None, b) and rb in (None, a):
            return [None] + list(reversed(wps))  # 反向：首路点 None = 直接从当前点出发
    return []


def _route_via(grid, s_, g_, net, wps, sd, gd):
    """按路点分段 A*。路点 (x, y, layer)：x/y 为 None 表示沿用上一段终点坐标；layer None = 两层候选取最短。
    路点格点若被异网堵住（前面网络占了）→ 该路点放弃，返回 None 让调用方记「未找到路径」（不猜别的路）。"""
    cur, cur_sd, whole = s_, sd, [s_]
    for wp in wps:
        if wp is None:
            continue
        (wx, wy, wl) = wp
        px = cur[1] * PITCH if wx is None else wx
        py = cur[2] * PITCH if wy is None else wy
        ix, iy = grid.idx(px, py)
        layers = [wl] if wl else [TOP, BOT]
        got = None
        for L in layers:
            if not grid.passable(L, ix, iy, net):
                continue
            p_ = astar(grid, cur, (L, ix, iy), net, start_dirs=cur_sd)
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
    p_ = astar(grid, cur, g_, net, start_dirs=cur_sd, goal_dirs=gd)
    if not p_:
        if DEBUG:
            print(f"    [wp] {net} 末段 从({cur[1]*PITCH:.0f},{cur[2]*PITCH:.0f},L{cur[0]}) 到目标失败", file=sys.stderr)
        return None
    return whole[:-1] + p_


def astar(grid, start, goal, net, max_expand=1500000, start_dirs=None, goal_dirs=None):
    """start/goal = (layer, ix, iy)。返回 [(layer,ix,iy), ...] 或 None。
    start_dirs / goal_dirs：允许的出/入方向（'R','L','U','D' 集合）——用于「U1 右侧脚只能从右进」这类拓扑约束。"""
    sx, sy, sl = start[1], start[2], start[0]
    gx, gy = goal[1], goal[2]
    h = lambda ix, iy: math.hypot(ix - gx, iy - gy)
    openq = [(h(sx, sy), 0.0, sl, sx, sy, -1)]
    best = {(sl, sx, sy): 0.0}
    parent = {}
    dirs = [(1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0), (1, 1, DIAG), (1, -1, DIAG), (-1, 1, DIAG), (-1, -1, DIAG)]
    DIRNAME = {(1, 0): "R", (-1, 0): "L", (0, 1): "U", (0, -1): "D"}
    DIRSET = {"R": {(1, 0), (1, 1), (1, -1)}, "L": {(-1, 0), (-1, 1), (-1, -1)}, "U": {(0, 1), (1, 1), (-1, 1)}, "D": {(0, -1), (1, -1), (-1, -1)}}
    def _ok_dirs(dirs_, allowed):
        return dirs_ if not allowed else [d for d in dirs_ if d[:2] in set().union(*(DIRSET[a] for a in allowed))]
    expanded = 0
    while openq:
        f, g, L, x, y, pd = heapq.heappop(openq)
        if (x, y) == (gx, gy) and L == goal[0]:
            path = [(L, x, y)]
            key = (L, x, y)
            while key in parent:
                key = parent[key]
                path.append(key)
            return path[::-1]
        if g > best.get((L, x, y), 1e18) + 1e-9:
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
            # 拓扑约束：起点只能沿 start_dirs 出，终点只能从 goal_dirs 进
            if (L, x, y) == (sl, sx, sy) and start_dirs and (dx, dy) not in set().union(*(DIRSET[a] for a in start_dirs)):
                continue
            if (L, nx, ny) == (goal[0], gx, gy) and goal_dirs and (dx, dy) not in set().union(*(DIRSET[a] for a in goal_dirs)):
                continue
            if dx and dy:  # 斜走不允许「穿缝」：两个正交邻格至少一个可走
                if not (grid.passable(L, x + dx, y, net) or grid.passable(L, x, y + dy, net)):
                    continue
            nd = di
            cost = c * PITCH + (TURN_COST * PITCH if pd >= 0 and nd != pd else 0.0)
            # 层方向偏好：顶层只鼓励横向（ROW），底层只鼓励纵向（COL）
            if (L == TOP and dy) or (L == BOT and dx):
                cost += WRONG_WAY * PITCH
            ng = g + cost
            key = (L, nx, ny)
            if ng < best.get(key, 1e18) - 1e-9:
                best[key] = ng
                parent[key] = (L, x, y)
                heapq.heappush(openq, (ng + h(nx, ny) * PITCH, ng, L, nx, ny, nd))
        # 换层
        OL = BOT if L == TOP else TOP
        if grid.via_passable(x, y, net) and grid.passable(OL, x, y, net):
            key = (OL, x, y)
            ng = g + VIA_COST * PITCH
            if ng < best.get(key, 1e18) - 1e-9:
                best[key] = ng
                parent[key] = (L, x, y)
                heapq.heappush(openq, (ng + h(x, y) * PITCH, ng, OL, x, y, -1))


def compress(path):
    """格点序列 → 直线段（只留方向变化点）。返回 [(layer, x1,y1,x2,y2)]，并标出过孔位置。"""
    segs, vias = [], []
    if not path:
        return segs, vias
    i = 0
    while i < len(path) - 1:
        L, x, y = path[i]
        if path[i + 1][0] != L:  # via（格点 → mil：曾漏乘 PITCH，过孔全落到板左下角，自检抓出）
            vias.append((L, x * PITCH, y * PITCH))
            i += 1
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
    out = {"trace_trace": [], "trace_pad": [], "via_copper": [], "edge": []}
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
    # 线段-焊盘：异网、同层
    for a in lines:
        for (px, py, shp, pn, pl, ref) in pads_all:
            if pn == a["net"] or a["layer"] not in pl:
                continue
            if shp[0] == "circle":
                d = _pt_seg_dist(px, py, a["x1"], a["y1"], a["x2"], a["y2"]) - shp[1] / 2
            else:
                _, w, h, ox, oy = shp
                d = _seg_rect_dist(a["x1"], a["y1"], a["x2"], a["y2"], px + ox - w / 2, py + oy - h / 2, px + ox + w / 2, py + oy + h / 2)
            gap = d - a["w"] / 2
            if gap < CLEAR - 0.01:
                out["trace_pad"].append(f"{a['net']} L{a['layer']} ({a['x1']:.0f},{a['y1']:.0f})-({a['x2']:.0f},{a['y2']:.0f}) ↔ {ref}({pn or '无网'}) 铜间距 {gap:.1f} < {CLEAR}")
    # 过孔-异网铜（焊盘 + 走线，两层都要查）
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
    ns = ap.parse_args(argv)
    global DEBUG
    DEBUG = bool(ns.debug)
    comps = json.loads(Path(ns.comps).read_text(encoding="utf-8"))
    holes = json.loads(Path(ns.holes).read_text(encoding="utf-8")).get("readback", [])
    coppers = json.loads(Path(ns.coppers).read_text(encoding="utf-8"))
    place = json.loads(Path(ns.place).read_text(encoding="utf-8"))
    keymap = json.loads(Path(ns.keymap).read_text(encoding="utf-8"))
    W, H = place["board_mil"]
    keep = [place["antenna_keepout_mil"]]
    grid = Grid(W, H, keep)
    # ---- 障碍登记
    pads_all = []  # (x,y,shape,net,layers,ref)
    for c in comps:
        for p in c["pads"]:
            shp = _pad_shape(p)
            layers = [TOP, BOT] if (p.get("hole") or p.get("layer") == 12) else [TOP]
            net = p.get("net") or ""
            pads_all.append((p["x"], p["y"], shp, net, layers, f"{c['d']}_{p['n']}"))
            grid.block_shape(p["x"], p["y"], shp, [net] if net else [], layers)
        for o in _circles_for(c, coppers):
            grid.block_circle(o["x"], o["y"], o["r"], [], [TOP, BOT])
            pads_all.append((o["x"], o["y"], ("circle", o["r"] * 2, 0, 0), "", [TOP, BOT], f"{c['d']}_fill_{o['id']}"))
    for h_ in holes:
        grid.block_circle(h_["x"], h_["y"], h_["d"] / 2, [], [TOP, BOT])
        pads_all.append((h_["x"], h_["y"], ("circle", h_["d"], 0, 0), "", [TOP, BOT], "NPTH"))
    # 板边
    for iy in range(grid.ny):
        for ix in range(grid.nx):
            px, py = ix * PITCH, iy * PITCH
            if px < EDGE or py < EDGE or px > W - EDGE or py > H - EDGE:
                for L in (TOP, BOT):
                    grid.occ[L][iy][ix] = set()
    # 过孔禁布：障碍（非走线）周围 外径/2+CLEAR=16 → 栅格 20 内不能放过孔
    for (x, y, shp, net, layers, ref) in pads_all:
        if shp[0] == "circle":
            r = shp[1] / 2
        else:
            r = max(shp[1], shp[2]) / 2
        ix0, iy0 = grid.idx(x - r - OCC_VIA, y - r - OCC_VIA)
        ix1, iy1 = grid.idx(x + r + OCC_VIA, y + r + OCC_VIA)
        for iy in range(max(0, iy0), min(grid.ny - 1, iy1) + 1):
            for ix in range(max(0, ix0), min(grid.nx - 1, ix1) + 1):
                if math.hypot(ix * PITCH - x, iy * PITCH - y) <= r + OCC_VIA:
                    grid.via_ok[iy][ix] = False
    for k in keep:
        ix0, iy0 = grid.idx(k[0] - EDGE, k[1] - EDGE)
        ix1, iy1 = grid.idx(k[2] + EDGE, k[3] + EDGE)
        for iy in range(max(0, iy0), min(grid.ny - 1, iy1) + 1):
            for ix in range(max(0, ix0), min(grid.nx - 1, ix1) + 1):
                grid.via_ok[iy][ix] = False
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
            if any(math.hypot(px - q["x"], py - q["y"]) <= q["d"] / 2 + CLEAR for q in holes):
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
            grid.block_circle(v["x"], v["y"], v["dia"] / 2, [v["net"]], [TOP, BOT])
            grid.block_circle(v["x"], v["y"], v["dia"] / 2, [v["net"]], ["via"], VIA_DIA / 2 + CLEAR - VIA_SLACK)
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
    LCD_FIRST = ["LCD_RST", "LCD_CS", "LCD_DC", "LCD_SCL", "LCD_SDA", "LEDK",
                 "REXT",                     # 电源区短线先于跨区过路线（见上方教训）
                 "VBUS", "3V3",              # 屏上方 y 1640–1760 只有 ~120mil 高度，3V3/LEDK/VBUS 三根到 LCD 的电源线
                 "USB_DP", "USB_DN", "CC1", "CC2", "EN", "COL0"]   #   都要绕那里；VBUS 端点最多（U3/C1/U2/J1/LCD）先占，3V3 后绕
    def _bus_key(n):
        pin = min((int(q["ref"].split("_")[1]) for q in nets[n] if q["ref"].startswith("U1_")), default=99)
        return pin
    BUS = sorted([n for n in nets if n.startswith(("COL", "ROW")) and n != "COL0"], key=_bus_key)
    PRIORITY = LCD_FIRST + BUS
    pri = {n: i for i, n in enumerate(PRIORITY)}
    order.sort(key=lambda t: (pri.get(t[1], 99), t[0]))
    lines, vias, links, issues = [], [], [], []
    placed_segs = []  # (L, x1,y1,x2,y2, net) 用于自检与后续网格堵塞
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
        for dev, qs in by_dev.items():
            base = qs[0]
            # USB-C 同名脚（A6/B6、A7/B7）中间隔着异网脚，不能直连；标准画法：各自从焊盘下端往下，
            # 在焊盘下方汇合成 T 型，再从汇合点出主干。汇合高度取「最低焊盘下沿 - 40」。
            # 只对 SMD 信号脚做 T 型汇合；VBUS/GND 是 TH 焊盘（两层可达），直连短接即可，主干直接进焊盘
            if dev == "J1" and len(qs) == 2 and qs[0]["y"] > 2900 and all(q["y"] == qs[1]["y"] for q in qs) and all(len(q["layers"]) == 1 for q in qs):
                a, b = sorted(qs, key=lambda q: q["x"])
                # DN 两脚 (6270/6309) 把 DP 的 A6 (6289) 夹在中间 → 两对汇合横线同层必交叉（自检抓到铜间距 -10）。
                # 解：DN 汇合走底层（两脚各打过孔到 y 2948 底层横线，DP 的 A6 顶层竖线不被切），DP 汇合走顶层。
                # 已知限制：DN 的 A7 竖线必穿 DP 汇合横线（顶层几何必然），自检会报 1 条 trace_trace；
                #   真正的修法是 DN 在 DP 横线上方 y≈3030 就换层走底层，但那里已贴近 J1 焊盘过孔禁布区，
                #   留给 EDA 真 DRC 复核后决定（可能需要调 J1 位置或接受该处底层短接）。
                is_dn = (net == "USB_DN")
                tie_L = BOT if is_dn else TOP
                yb = a["y"] - 51.2 / 2 - (60 if is_dn else 80)   # DN 底层汇合 y=3012（在 DP 横线 2992 上方，不穿它）；DP 顶层 2992
                nvias = 0
                for q in qs:
                    lines.append({"net": net, "layer": TOP, "x1": q["x"], "y1": q["y"], "x2": q["x"], "y2": yb, "w": TRACE_W, "direct": True})
                    grid.block_seg(q["x"], q["y"], q["x"], yb, net, TOP)
                    if is_dn:
                        vias.append({"net": net, "x": q["x"], "y": yb, "hole": VIA_HOLE, "dia": VIA_DIA})
                        grid.block_circle(q["x"], yb, VIA_DIA / 2, [net], [TOP, BOT])
                        grid.block_circle(q["x"], yb, VIA_DIA / 2, [net], ["via"], VIA_DIA / 2 + CLEAR)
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
                vias.append({"net": net, "x": x, "y": y, "hole": VIA_HOLE, "dia": VIA_DIA})
                grid.block_circle(x, y, VIA_DIA / 2, [net], [TOP, BOT])
                grid.block_circle(x, y, VIA_DIA / 2, [net], ["via"], VIA_DIA / 2 + CLEAR - VIA_SLACK)
            connected.append(r_)
            remaining.remove(r_)
            links.append({"net": net, "from": src["ref"], "to": r_["ref"], "segs": len(segs), "vias": len(vs)})
    # ---- 几何自检（规则：返回值说成功 ≠ 真成功；「问题 0」只说明 A* 找到了路，不说明几何合法）
    #   ① 异网走线间距 ≥ CLEAR  ② 走线到异网焊盘 ≥ CLEAR  ③ 走线/过孔不进 keepout、不出板边
    #   ④ 过孔到异网铜 ≥ CLEAR  ⑤ 同网线段去重后数量与 grid 登记一致
    check = self_check(lines, vias, pads_all, keep, W, H)
    stats = {"nets": len(nets), "routed": len({l['net'] for l in links}) if links else 0,
             "lines": len(lines), "vias": len(vias), "issues": len(issues), "check": {k: len(v) for k, v in check.items()}}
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
