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
VIA_HOLE_J1, VIA_DIA_J1 = 8.0, 18.0   # J1 (USB-C 16pin) 同名脚汇合过孔：用户决定局部 Ø18/孔 8（嘉立创 4 层常规最小 0.45mm=17.7）
                                      #   原因：A6/B6 竖线间缝 39.4，Ø20 两侧各 4.7 < 6；Ø18 + DP 竖线 9mil → 6.2
VIA_COST = 80.0          # 换层代价（单位 = PITCH 格）：≈ 多走 800mil，逼它只在必要时打过孔
INNER_HOP = 2.0          # 多层板内层之间换层的额外代价因子（抑制 IN1↔IN2 抖动；见 astar 换层注释）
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
        self.occ = {L: [[None] * self.nx for _ in range(self.ny)] for L in ALL_LAYERS}
        self.via_ok = [[True] * self.nx for _ in range(self.ny)]
        # via_occ[iy][ix] = None | 允许在此放过孔的网络集合（被走线/过孔的外径净空区覆盖时非 None）
        self.via_occ = [[None] * self.nx for _ in range(self.ny)]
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
        if L == TOP:
            for k in self.top_keepouts:
                if k[0] <= px <= k[2] and k[1] <= py <= k[3]:
                    return False
        o = self.occ[L][iy][ix]
        return o is None or net in o

    def via_passable(self, ix, iy, net):
        """通孔过孔贯穿全部铜层 → 每一层该格点都必须对本网络放行。"""
        if not self.via_ok[iy][ix]:
            return False
        o = self.via_occ[iy][ix]
        if o is not None and net not in o:
            return False
        return all(self.passable(L, ix, iy, net) for L in ALL_LAYERS)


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
        # VBUS LCD1_3 → J1_A4B9：顶层 x=6080 直上到 y2850 → 顶层斜到 A4B9 正下方 (6205,3040) 竖上进 TH 脚。
        #   两层时曾在 (6080,2992) 换底层横穿 J1 下方；4 层时那段 A* 选了 IN1 与 DN 汇合横线 (IN1 y3040) 撞车。
        #   J1_A4B9 在 x=6205，DN/DP 竖线在 x≥6270，顶层直进不交叉 → 两层/四层统一走顶层。
        ("VBUS", "LCD1_3", "J1_A4B9"): [(6080, 2850, TOP), (6205, 3040, TOP)],
        ("VBUS", "LCD1_3", "J1_B4A9"): [(6080, 2850, TOP), (6205, 3040, TOP), (6394, 3075 if len(ALL_LAYERS) == 4 else 3060, IN2 if len(ALL_LAYERS) == 4 else BOT)],
        # 布局 v2 教训：LCD 右移后其 7 根竖线 + 3V3 竖线正好落在 U3 正上方，U3_4(VBUS) 向上的出口被封；
        #   LCD 焊盘行 (y=1562) 上方 y>1660 顶层是空的（LCD 信号线全部向下走）→ VBUS 从 U3 左侧 x=5820 竖上，
        #   在 y=1700 横穿到 LCD1_3 正上方再下来。
        ("VBUS", "U3_4", "LCD1_3"): [(5820, 1720, TOP), (6179, 1720, TOP)],
        # J1 两个 VBUS TH 脚之间：必须走非顶层（焊盘下方 y≈3060）。顶层 y 2992–3050 这一段是 CC/DN/DP 竖线的必经之路，
        #   VBUS 若先布会在顶层横穿它们（实测铜间距 -10，短路）；TH 脚两层可达，横线不需要过孔。
        #   4 层板：DN 汇合横线占 IN1 (y3040)，VBUS 横线走 IN2 避开；y=3075（TH 焊盘 3072–3123 内）让 DN 过孔 (顶 3050) 距 ≥20（曾 3060 → 4.7）。
        #   实测：路点若停在 x=6380，A* 会在那里打过孔走顶层进焊盘，过孔 (6380,3050) 正好堵死 CC2(B5 6368) 的扇出
        #   → 路点直接放到 B4A9 正下方，底层竖上进 TH 焊盘，不打过孔。
        ("VBUS", "J1_A4B9", "J1_B4A9"): [(6205, 3075 if len(ALL_LAYERS) == 4 else 3060, IN2 if len(ALL_LAYERS) == 4 else BOT), (6394, 3075 if len(ALL_LAYERS) == 4 else 3060, IN2 if len(ALL_LAYERS) == 4 else BOT)],
        # U1 右侧 pin2 3V3(y350) / pin3 EN(y400) / pin4 COL0(y450) 三根都从右进，pin4 最高。
        # 从底部上来的 COL0 竖线必须「穿过」y350/y400 两条横线的高度 → 横线与竖线必须异层：
        #   3V3/EN：底层绕到 U1 右外侧 → 在 pad 右侧 40mil 处换层 → 顶层短横进 pad（过孔 x 6686/6690）
        #   COL0 ：底层竖线 x=6720 直上到 450 → 换层 → 顶层横进 pad4（跨过 3V3/EN 过孔上方）
        # 曾把 COL0 过孔放 (6700,380) 顶层竖上：3V3/EN 横线被切、EN 折返 3 个过孔。
        #   4 层板：电源区三根不再需要绕行路点——3V3/EN 在内层横移、COL0 在 BOT 竖上，天然不冲突；
        #   进 U1 右侧 pad 的「从右进」由 _exit_dirs 保证。实测保留两层的绕行路点反而让 A* 在内层乱跳。
    }
    if len(ALL_LAYERS) == 2:
        W.update({
            ("3V3", None, "U1_2"): [(6806, 330, BOT), (6806, 350, TOP)],
            ("EN", None, "U1_3"): [(6826, 310, BOT), (6826, 400, TOP)],
            ("COL0", None, "U1_4"): [(5600, 310, BOT), (6700, 380, TOP)],
        })
    else:
        # ===== 4 层板：3V3/EN（pin2/3）、USB_DN/DP_MCU（pin13/14）进 U1 右侧 =====
        #   pad 59×59 的过孔禁布半径 30+16=46 → 过孔只能放 x≥6690；IN1 走到 (6690, pin_y) 打孔、顶层 46mil 横进。
        #   实测不加约束：COL4 顶层 x=6690 竖走封死 pin10/13 过孔位；COL5 IN2 沿 6690 竖下封死 pin13/14。
        #   COL0–5 不用路点——主干「显式铺线」（见 main() 的 reps_extra 注入段）。
        _R = 6690
        for _pin, _y in ((2, 350), (3, 400), (13, 900), (14, 950)):
            W[(None, None, f"U1_{_pin}")] = [(_R, _y, IN1)]
        # LCD_SDA 进 U1_33 (5955,650)：A* 默认在 (5910,680) 打孔，过孔右缘 5920 距 U1_32 pad 左缘 5925 仅 5 → 路点钉到 (5890,680)（右缘 5900，距 25）
        W[("LCD_SDA", None, "U1_33")] = [(5890, 680, TOP)]   # 层=顶层：强制在此换层（层=IN1 时 A* 会再横到 5910 才打孔）
        # COL0–4 进 stub 左端前的「同层引路」路点：左端左侧 80mil、同高度同层。
        #   没有它时 A* 从右上方斜插到左端，在横线带内竖走/打孔穿其它 COL 的横线（实测 COL4 x=4820 竖下 240→150 穿 COL1–3，-10/-15）。
        #   几何参数（y_h/x_l）必须与 main() 显式铺线段一致。
        for _k in range(5):
            _xl = 5520 - 30 * _k
            # 引路点 x：COL1–4 放 x_l-300（5100–5190），它们的进线从键区上方斜下、在此竖降到自己的 y_h；
            #   COL0 放 5360（最后布）——它从底部 y≈80 升到 270，必须在 COL4 横线左端 (5400,150) 左侧 ≥21 处穿 y=150，
            #   且在 COL1–4 的引路竖线右侧（否则 y=270 横线穿那些竖线；实测引路竖线在 5310–5370 时 COL0 无解）。
            _xa = 5360 if _k == 0 else _xl - 300
            W[("COL%d" % _k, None, "U1_COL%d_stub" % _k)] = [(_xa, 270 - 30 * _k, IN2)]
        W[("COL5", None, "U1_COL5_stub")] = [(4920, 1040, BOT)]
    for (n, ra, rb), wps in W.items():
        if n is not None and n != net:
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
        layers = [wl] if wl else list(ALL_LAYERS)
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
            if (L in HORIZ_LAYERS and dy) or (L not in HORIZ_LAYERS and dx):
                cost += WRONG_WAY * PITCH
            ng = g + cost
            key = (L, nx, ny)
            if ng < best.get(key, 1e18) - 1e-9:
                best[key] = ng
                parent[key] = (L, x, y)
                heapq.heappush(openq, (ng + h(nx, ny) * PITCH, ng, L, nx, ny, nd))
        # 换层：通孔过孔贯穿全部铜层，任一层可直接换到任一层（代价按跨越的层数：相邻层 VIA_COST，跨 2 层 2×）
        #   多层板再加 INNER_HOP 因子：4 层时 IN1↔IN2 之间没有阻焊/介质差异，A* 会在两内层间「抖动」换层
        #   （实测 COL4 一根线 5 个过孔、横线在 IN1/IN2 间来回跳，把别的 COL 的路点位占死）。
        if grid.via_passable(x, y, net):
            for OL in ALL_LAYERS:
                if OL == L or not grid.passable(OL, x, y, net):
                    continue
                key = (OL, x, y)
                n_span = abs(ALL_LAYERS.index(OL) - ALL_LAYERS.index(L))
                ng = g + VIA_COST * n_span * PITCH * (INNER_HOP if (len(ALL_LAYERS) == 4 and L in (IN1, IN2) and OL in (IN1, IN2)) else 1.0)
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
    ap.add_argument("--layers", type=int, default=2, choices=(2, 4), help="铜层数：2（默认）或 4（内层 15/16）")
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
    keep = [place["antenna_keepout_mil"]]
    grid = Grid(W, H, keep)
    # ---- 障碍登记
    pads_all = []  # (x,y,shape,net,layers,ref)
    for c in comps:
        for p in c["pads"]:
            shp = _pad_shape(p)
            # SMD 只在顶层；TH 焊盘贯穿全部铜层（4 层板时含内层）
            layers = list(ALL_LAYERS) if (p.get("hole") or p.get("layer") == 12) else [TOP]
            net = p.get("net") or ""
            pads_all.append((p["x"], p["y"], shp, net, layers, f"{c['d']}_{p['n']}"))
            grid.block_shape(p["x"], p["y"], shp, [net] if net else [], layers)
        for o in _circles_for(c, coppers):
            grid.block_circle(o["x"], o["y"], o["r"], [], list(ALL_LAYERS))
            pads_all.append((o["x"], o["y"], ("circle", o["r"] * 2, 0, 0), "", list(ALL_LAYERS), f"{c['d']}_fill_{o['id']}"))
    for h_ in holes:
        grid.block_circle(h_["x"], h_["y"], h_["d"] / 2, [], list(ALL_LAYERS))
        pads_all.append((h_["x"], h_["y"], ("circle", h_["d"], 0, 0), "", list(ALL_LAYERS), "NPTH"))
    # 板边
    for iy in range(grid.ny):
        for ix in range(grid.nx):
            px, py = ix * PITCH, iy * PITCH
            if px < EDGE or py < EDGE or px > W - EDGE or py > H - EDGE:
                for L in ALL_LAYERS:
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
    # ---- U1（ESP32-S3-WROOM 模块）本体下方顶层禁布：屏蔽罩下有晶振/flash/天线匹配，顶层走线会短路或干扰射频；
    #   内层与模块之间有半固化片介质，可以走线。区域 = 模块焊盘两列之间、上下两排 pin 之间（由焊盘几何推算）。
    #   教训（4 层首跑）：去掉电源区绕行路点后 A* 抄近路从模块本体横穿到右侧 pin，_exit_dirs 的 'R' 只约束「最后一步方向」拦不住。
    #   只在 4 层板启用：两层板没有内层，U1 本体下方是必经通道（实测两层加此禁布 51→48）。
    u1 = next((c for c in comps if c["d"] == "U1"), None) if len(ALL_LAYERS) == 4 else None
    if u1:
        xs = [p["x"] for p in u1["pads"]]; ys = [p["y"] for p in u1["pads"]]
        # 边界：pad 内侧 ±40（实测 ±20 太紧 4 根线无解，±70 过孔贴 pad 内侧 4.3mil 违规；40 = pad 内侧 10 + 过孔 Ø20 + 余量 10）
        #   pad 外侧 +45：U1 pad 59×59 的过孔禁布半径 30+16=46 → 过孔只能放 x≥6690；顶层 x 6650–6689 若走竖线
        #   会封死相邻 pin 的过孔位（实测 COL4 顶层竖线 x=6690 y680–880 让 COL5 进 pin10 无解）。顶层只留 pad→6690 的短横。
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
            grid.block_circle(v["x"], v["y"], v["dia"] / 2, [v["net"]], list(ALL_LAYERS))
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
    if len(ALL_LAYERS) == 4:
        # 4 层板 COL 全部按 BUS 顺序（高 pin 先布）：两层板把 COL0 放在 LCD_FIRST 是为了让它先占底部 y=110 通道；
        #   4 层板 COL 主干是显式铺线，COL0 若仍最先布，其引路进线会占死 COL4/COL1 的引路路点（实测 2 断）。
        LCD_FIRST = [n for n in LCD_FIRST if n != "COL0"]
        BUS = [n for n in BUS if not n.startswith("COL")] + [n for n in BUS if n.startswith("COL")][::-1]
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
            u1p = next((q for q in pts if q["ref"] == f"U1_{ {'COL0':4,'COL1':5,'COL2':6,'COL3':7,'COL4':8,'COL5':10}[net] }"), None)
            if u1p:
                k = int(net[3])
                py = round(u1p["y"])
                # 反梯形（高 pin 横线更低）：COL_k (k=0..4 ↔ pin 4..8) y_h = 270-30k、x_k = 6720+20k、左端 x_l = 5520-30k
                #   横线高度带约束（x 4700–6800）：U1 pin40 GND (5955,300) 下缘 282 → y ≤ 270；D35 焊盘上缘 140 → y ≥ 150（x≥4700 已无 D35）；
                #   ROW0/ROW1 过孔 (5880,360)/(5910,410) 在 y≥360 ✓；轴心铜圆 e9 (4394,206) 右缘 4428 < 4700 ✓
                #   间距 30：A* 到达左端前在同层横进，左端附近可能打过孔 → 过孔缘 10+6 = 16 + 线半宽 5 → 中心距 ≥ 21 < 30 ✓（间距 20 实测 -5）
                #   左端 x 错开方向 = 「高 pin 更靠左」(5520-30k)：A* 到达左端引路路点 (x_l-120, y_h) 前的斜线从右上方下来、过孔落在路点附近，
#   若低 pin 左端更靠左 (5400+30k)，过孔正好压在低 pin 横线左端上（实测 COL4 过孔 (5440,240) 压 COL1 横线 y=240 x≥5430，-10/-15）。
#   反向后每个过孔落点都在所有更高 y 横线的左端左侧、离更低 y 横线 ≥90（x 4300–5400 内层基本空，两层定稿 COL0/COL2 就在这里走底部），否则后布的线竖穿先布横线的左端（实测 -10）
                if k <= 4:
                    xk, yh, xl, hl = 6720 + 20 * k, 270 - 30 * k, 5520 - 30 * k, IN2
                else:
                    # COL5：轴心 SW35 正右方 y<360 全被 e9/SW35 焊盘封死 → 高架。横线走 BOT y=1040（CC1 过孔 (6730,1160)、LCD_SDA 过孔 (5990,1100) 处曾 -5/-15）
                    #   （两层定稿走 y=1380 高架；BOT 上 CC1 竖线 x=6762 从 y1220 起、R5 pad 在顶层 → y=1150 不碰）
                    #   x=6820：R 列 pad 右缘 6799+6+5=6810 ≤ 6820 ≤ 板边 6850-20-5；竖线 BOT 下到 750 再横到 (6690,750) 打孔
                    xk, yh, xl, hl = 6820, 1040, 5000, BOT
                segs_fixed = [(TOP, 6690, py, u1p["x"], u1p["y"]), (hl, 6690, py, xk, py), (hl, xk, py, xk, yh), (hl, xk, yh, xl, yh)]
                for (L, x1, y1, x2, y2) in segs_fixed:
                    lines.append({"net": net, "layer": L, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "w": TRACE_W, "direct": True})
                    grid.block_seg(x1, y1, x2, y2, net, L)
                vias.append({"net": net, "x": 6690, "y": py, "hole": VIA_HOLE, "dia": VIA_DIA})
                grid.block_circle(6690, py, VIA_DIA / 2, [net], list(ALL_LAYERS))
                grid.block_circle(6690, py, VIA_DIA / 2, [net], ["via"], VIA_DIA / 2 + CLEAR)
                merged.add(u1p["ref"])
                for (qx, qy) in ((6690, py), (xk, py), (xk, yh), (xl, yh)):
                    ix, iy = grid.idx(qx, qy)
                    for L in ([hl] if (qx, qy) == (xl, yh) else ALL_LAYERS):
                        cur = grid.occ[L][iy][ix]
                        grid.occ[L][iy][ix] = (set(cur) if cur else set()) | {net}
                reps_extra.append({"x": xl, "y": yh, "ref": f"U1_{net}_stub", "layers": [hl]})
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
                four = len(ALL_LAYERS) == 4
                if four:
                    # ===== 4 层板：两对同名脚各用一个内层汇合，过孔高度错开 =====
                    # 几何死结（两层板）：DN 两脚 (6270/6309) 把 DP 的 A6 (6289) 夹在中间，DP 两脚把 DN 的 A7 夹在中间；
                    #   过孔 Ø20 + 间距 6 → 中心距 ≥26 > 脚距 19.7 → 同一高度放不下两个过孔；哪对走顶层汇合都穿另一对竖线。
                    # 解：DN 竖线短（到 y=3040 焊盘下 32）、DP 竖线长（到 2992）；两对过孔高度差 48 → 中心距 ≥52 ✓。
                    #   DN 汇合横线走 IN1、DP 走 IN2：DN 横线 (y3040) 与 DP 顶层竖线 (6289) 异层，不交叉。
                    #   A7 的 DN 竖线从 6309 到过孔 (6311,3040)：右偏 2mil 让过孔左缘 (6301) 离 A6 竖线右缘 (6294) 有 7 ≥ 6。
                    tie_L = IN1 if is_dn else IN2
                    yb = a["y"] - 51.2 / 2 - (32 if is_dn else 80)   # DN 3040 / DP 2992
                    # J1 处两对同名脚的过孔几何（4 层）：pad 间距 19.7、缝 7.9 → 同名脚竖线间的缝只有 30（A6 6289 右缘 6294 ～ B6 6329 左缘 6324），
                    #   Ø20 过孔 + 两侧 6 = 32 > 30 → 差 2mil 几何无解。B7 过孔左移 10 会擦 A5(CC1) pad（实测 4.2 且堵死 CC1 起点）→ 不动。
                    #   解（用户决定）：J1 汇合过孔局部 Ø18/孔 8（VIA_DIA_J1）+ DP 竖线 9mil，其余过孔 Ø20、走线 10mil。
                    for q in qs:
                        # 几何（实测坐标）：A6 6289.4 / B6 6328.8（缝 39.4）、A7 过孔放正中 6309.1、B7 6269.7
                        #   DN 过孔 Ø18：A7 两侧各 (39.4-18)/2 - 线宽/2 → DP 竖线 10mil 时 5.7 ✗；**DP 竖线宽 9mil** → 6.2 ✓
                        #   B7 过孔右缘 6278.7 ↔ A6 竖线左缘 6289.4-4.5=6284.9 → 6.2 ✓（用户决定：J1 局部过孔 Ø18/孔 8）
                        vx = q["x"] + ((6309.1 - q["x"]) if (is_dn and q["x"] > 6300) else 0)
                        vw = 9.0 if not is_dn else TRACE_W
                        lines.append({"net": net, "layer": TOP, "x1": q["x"], "y1": q["y"], "x2": vx, "y2": yb, "w": vw, "direct": True})
                        grid.block_seg(q["x"], q["y"], vx, yb, net, TOP)
                        vias.append({"net": net, "x": vx, "y": yb, "hole": VIA_HOLE_J1, "dia": VIA_DIA_J1})
                        grid.block_circle(vx, yb, VIA_DIA_J1 / 2, [net], list(ALL_LAYERS))
                        grid.block_circle(vx, yb, VIA_DIA_J1 / 2, [net], ["via"], VIA_DIA_J1 / 2 + CLEAR)
                    xa = a["x"] + (2 if (is_dn and a["x"] > 6300) else 0)
                    xb = b["x"] + (2 if (is_dn and b["x"] > 6300) else 0)
                    lines.append({"net": net, "layer": tie_L, "x1": xa, "y1": yb, "x2": xb, "y2": yb, "w": TRACE_W, "direct": True})
                    grid.block_seg(xa, yb, xb, yb, net, tie_L)
                    links.append({"net": net, "from": a["ref"], "to": b["ref"], "segs": 3, "vias": 2, "direct": True})
                    merged.update(q["ref"] for q in qs)
                    tie = {"x": (xa + xb) / 2, "y": yb, "ref": f"J1_{net}_tie", "layers": [tie_L]}
                    ix, iy = grid.idx(tie["x"], tie["y"])
                    cur = grid.occ[tie_L][iy][ix]
                    grid.occ[tie_L][iy][ix] = (set(cur) if cur else set()) | {net}
                    reps_extra.append(tie)
                    continue
                tie_L = BOT if is_dn else TOP
                yb = a["y"] - 51.2 / 2 - (60 if is_dn else 80)   # DN 底层汇合 y=3012（在 DP 横线 2992 上方，不穿它）；DP 顶层 2992
                nvias = 0
                for q in qs:
                    lines.append({"net": net, "layer": TOP, "x1": q["x"], "y1": q["y"], "x2": q["x"], "y2": yb, "w": TRACE_W, "direct": True})
                    grid.block_seg(q["x"], q["y"], q["x"], yb, net, TOP)
                    if is_dn:
                        vias.append({"net": net, "x": q["x"], "y": yb, "hole": VIA_HOLE, "dia": VIA_DIA})
                        grid.block_circle(q["x"], yb, VIA_DIA / 2, [net], list(ALL_LAYERS))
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
                grid.block_circle(x, y, VIA_DIA / 2, [net], list(ALL_LAYERS))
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
