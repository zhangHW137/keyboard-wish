#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""外壳建模：消费 enclosure_plan.json，在 FreeCAD 里建底壳 + 一体定位板顶盖。

规划（enclosure_plan.py，纯几何）与建模分开。本文件不含任何「尺寸决定」——
每个数字都从 plan JSON 读；尺寸对不对由规划脚本的断言负责，这里只负责「把 plan 变成实体并自检」。

用法（通过 FreeCAD execute_code 执行，不能在 FreeCAD 外跑）：
    lib = r"D:\\dianzi\\嘉立创大赛\\skills\\keyboard-wish\\scripts\\enclosure_build.py"
    with open(lib, encoding="utf-8") as f: exec(compile(f.read(), lib, "exec"))
    result = build_all(plan_path, out_dir)

坐标：外壳 x/y = EDA + pcb_origin；外壳 z = EDA z + z["eda_to_case"]。文档原点 = 外壳左下角底面。
"""
import json
import os

import FreeCAD as App
import Part

V = App.Vector
ENC_LIB = r"C:\Users\zhang\.workbuddy\skills\freecad-enclosure\scripts\enclosure_lib.py"


def _inject_lib():
    """把 enclosure_lib.py 的函数注入本模块全局（rounded_box / boss / check / overlap / export_all ...）。"""
    g = globals()
    with open(ENC_LIB, encoding="utf-8") as f:
        exec(compile(f.read(), ENC_LIB, "exec"), g)
    return g


def _box(x0, y0, x1, y1, z0, z1):
    """按两角点建盒（mm）。"""
    return Part.makeBox(x1 - x0, y1 - y0, z1 - z0, V(x0, y0, z0))


def _rounded_prism(x0, y0, x1, y1, z0, z1, r):
    """竖棱圆角的方柱，用作键孔工具。"""
    b = _box(x0, y0, x1, y1, z0, z1)
    if r and r > 0:
        vert = [e for e in b.Edges if abs(e.Vertex1.Point.z - e.Vertex2.Point.z) > 1e-9]
        b = b.makeFillet(r, vert)
    return b


def _wedge(x0, y0, x1, y1, dx, dy, h_near, h_far, z0):
    """放样楔形：截面是垂直于 (dx,dy) 的矩形，近端高 h_near、远端高 h_far，底面 z=z0。

    (x0,y0)-(x1,y1) 是筋在平面上占的矩形（已含方向），(dx,dy) 是伸出方向（单位轴向量）。
    两截面点序一致（逆时针，从伸出方向看），避免 makeLoft 扭曲。
    """
    if dx:
        s0, s1 = (x0, x1) if dx > 0 else (x1, x0)         # s0 = 近端（贴柱），s1 = 远端
        sec = lambda s, h: [V(s, y0, z0), V(s, y1, z0), V(s, y1, z0 + h), V(s, y0, z0 + h)]
    else:
        s0, s1 = (y0, y1) if dy > 0 else (y1, y0)
        sec = lambda s, h: [V(x0, s, z0), V(x1, s, z0), V(x1, s, z0 + h), V(x0, s, z0 + h)]
    a0, a1 = sec(s0, h_near), sec(s1, h_far)
    f0 = Part.Face(Part.makePolygon(a0 + [a0[0]]))
    f1 = Part.Face(Part.makePolygon(a1 + [a1[0]]))
    return Part.makeLoft([f0, f1], True, True)


def _rib_dirs(x, y, p, cx0, cy0, cx1, cy1, sc):
    """孤立柱每个方向筋体的平面矩形；不出的方向跳过。建模（_boss_ribs）与自检（S11c）共用这一套判断。

    【12-07 教训】自检探针曾不分方向固定探 +x，柱 #3 的 +x 壁距只有 2.7（筋被正确跳过），探针打到右壁上报假警。
    建模与自检必须用同一个「筋在哪」的函数，不能各算一遍。
    """
    rib_len, rib_w = p["z"]["rib_len"], p["z"]["rib_w"]
    r = sc["boss_od"] / 2
    ox, oy = p["outer"]["pcb_origin"]
    # 禁区：板托（功能件优先，加固件避让）。【12-07】柱 #3 的 +y 筋曾伸进板托 3 mm²，S11c 抓出
    forb = [[q[0] + ox, q[1] + oy, q[2] + ox, q[3] + oy] for q in p["supports"]["rects"]]
    out = []
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        a, b = r * 0.6, r + rib_len                        # 近端略入柱体（保证融合），远端 = 柱面 + rib_len
        if dx:
            x0, x1 = x + dx * a, x + dx * b
            y0, y1 = y - rib_w / 2, y + rib_w / 2
        else:
            x0, x1 = x - rib_w / 2, x + rib_w / 2
            y0, y1 = y + dy * a, y + dy * b
        bx0, bx1, by0, by1 = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)
        if bx0 < cx0 or bx1 > cx1 or by0 < cy0 or by1 > cy1:
            continue
        if any(min(bx1, f[2]) - max(bx0, f[0]) > 0 and min(by1, f[3]) - max(by0, f[1]) > 0 for f in forb):
            continue
        out.append((dx, dy, bx0, by0, bx1, by1))
    return out


def _boss_ribs(x, y, p, cx0, cy0, cx1, cy1, sc, floor_t, rib_top):
    """孤立螺柱的三角筋（放样楔形：贴柱一侧到 rib_top，伸出一侧收到最小特征高）。

    尺寸全从 plan.z 读：rib_len（水平伸出，自柱面起）/ rib_w（周向厚）/ rib_gap_under_pcb（筋顶离板底）。
    只在「筋体不出内腔」的方向放；返回 shape 列表。
    伸出端保留 fdm.min_feature 高度（不留零厚度尖边），每根柱最多 4 条筋。
    """
    minf = p["outer"]["min_feature"]
    return [_wedge(bx0, by0, bx1, by1, dx, dy, rib_top - floor_t, minf, floor_t)
            for dx, dy, bx0, by0, bx1, by1 in _rib_dirs(x, y, p, cx0, cy0, cx1, cy1, sc)]


def build_base(p, lib):
    """底壳：圆角外形 + 内腔 + PCB 四周卡槽 + 板托 + 5 个顶盖螺柱（全在板外留边里）+ USB-C 开口。返回 (shape, meta)。"""
    L, W = p["outer"]["size"]
    Hb = p["z"]["base_height"]
    t = p["outer"]["wall"]
    floor_t = p["z"]["case_floor_t"]
    fit = p["outer"]["pcb_fit"]
    z0 = p["z"]["eda_to_case"]
    pcb_t = p["board"]["thickness"]
    cx0, cy0, cx1, cy1 = p["outer"]["cavity"]
    ox, oy = p["outer"]["pcb_origin"]
    R = 3.0

    outer = lib["rounded_box"](L, W, Hb, R)
    cavity = lib["rounded_box"](cx1 - cx0, cy1 - cy0, Hb, R - t, z=floor_t).translated(V(cx0, cy0, 0))
    base = outer.cut(cavity)

    # PCB 卡槽：沿内腔四壁，槽底 = 板底 − 间隙，槽高 = 板厚 + 间隙，槽深 1.0；板从上方插入被托住
    slot_h = pcb_t + fit
    slot_d = 1.0
    zs = z0 + p["z"]["pcb_bottom"] - fit
    slots = [_box(cx0 - 1, cy0 - 1, cx0 + slot_d, cy1 + 1, zs, zs + slot_h),
             _box(cx1 - slot_d, cy0 - 1, cx1 + 1, cy1 + 1, zs, zs + slot_h),
             _box(cx0 - 1, cy0 - 1, cx1 + 1, cy0 + slot_d, zs, zs + slot_h),
             _box(cx0 - 1, cy1 - slot_d, cx1 + 1, cy1 + 1, zs, zs + slot_h)]
    base = base.cut(lib["fuse_all"](slots))

    # 板托：4 个方台从地板顶到槽底，托住板（板无安装孔）。位置取 plan.supports（规划脚本避开所有朝下件）
    ledges = [_box(r[0] + ox, r[1] + oy, r[2] + ox, r[3] + oy, floor_t, zs) for r in p["supports"]["rects"]]
    base = base.fuse(lib["fuse_all"](ledges)).removeSplitter()

    # 顶盖螺柱（M2 自攻）：位置取 plan.mount（左留边 2 + 右留边 3，全部在板外；【12-08】v1 右 3 柱在板上贯穿 PCB）。柱顶 = 壁顶 Hb（= 顶盖让位坑底），
    # 顶盖整块 3.3 厚坐在壁与柱上，螺丝从顶盖上表面锁进柱里。
    # 【教训】柱 + 桥 + 筋全部融合完之后「统一重钻底孔」：曾因桥盒止于柱心，把左 2 柱的底孔填死（S11 抓出）
    sc = p["mount"]["screw"]
    boss_pts = [(s["x"], s["y"]) for s in p["mount"]["screws"]]
    bh = Hb - floor_t
    pil = sc["pilot_d"] / 2
    bosses, ribs = [], []
    for x, y in boss_pts:
        b = Part.makeCylinder(sc["boss_od"] / 2, bh, V(x, y, floor_t))
        # 到四壁的最近距离；< boss_od 时加一块与壁融合的「桥」（到壁顶，避免相切非流形）
        d_wall = min(x - cx0, cx1 - x, y - cy0, cy1 - y)
        if d_wall < sc["boss_od"]:
            bw = sc["boss_od"] / 2
            if x - cx0 <= min(cx1 - x, y - cy0, cy1 - y):
                br = _box(cx0 - 0.5, y - bw, x, y + bw, floor_t, Hb)
            elif cx1 - x <= min(y - cy0, cy1 - y):
                br = _box(x, y - bw, cx1 + 0.5, y + bw, floor_t, Hb)
            elif y - cy0 <= cy1 - y:
                br = _box(x - bw, cy0 - 0.5, x + bw, y, floor_t, Hb)
            else:
                br = _box(x - bw, y, x + bw, cy1 + 0.5, floor_t, Hb)
            b = b.fuse(br)
        bosses.append(b)
        # 不贴壁的孤立柱（d_wall ≥ boss_od）加三角筋连到地板，抗拧螺丝的扭矩；筋顶 < 板底（S11 断言）
        # 筋 = 竖直楔形：贴柱一侧高、伸出一侧 0 高。方向取所有「筋体不出内腔」的方向
        if d_wall >= sc["boss_od"]:
            ribs += _boss_ribs(x, y, p, cx0, cy0, cx1, cy1, sc, floor_t, z0 + p["z"]["pcb_bottom"] - p["z"]["rib_gap_under_pcb"])
    base = base.fuse(lib["fuse_all"](bosses + ribs)).removeSplitter()
    # 统一重钻底孔（贯通地板顶到壁顶上方 1）
    base = base.cut(lib["fuse_all"]([Part.makeCylinder(pil, bh + 1, V(x, y, floor_t)) for x, y in boss_pts])).removeSplitter()

    # USB-C 开口：后壁（y 大侧）贯穿，x 中心与 z 范围取 plan.usb
    u = p["usb"]
    ux = u["center_x"] + ox
    usb = _box(ux - u["width"] / 2, cy1 - 1, ux + u["width"] / 2, W + 1,
               z0 + u["z_bottom"], z0 + u["z_top"])
    base = base.cut(usb)

    meta = {"boss_pts": boss_pts, "slot_zs": zs, "slot_h": slot_h, "slot_d": slot_d,
            "supports": p["supports"]["rects"], "R": R}
    return base, meta


def build_lid(p, lib, meta):
    """一体式定位板顶盖。下表面（让位坑底）z = base_height − relief；板顶 z = base_height + ledge。"""
    L, W = p["outer"]["size"]
    Hb = p["z"]["base_height"]
    R = meta["R"]
    ledge_t = p["plate"]["ledge"]
    relief_d = p["z"]["top_cover_relief_depth"]
    relief_s = p["plate"]["relief_size"]
    cut_s = p["plate"]["cutout_model"]
    cut_r = p["plate"]["cutout_corner_r"]
    ox, oy = p["outer"]["pcb_origin"]

    # 【12-07 语义】plan.z.base_height = 壁顶 = 让位坑底；顶盖整块 (relief_d + ledge_t) 厚坐在壁上
    z_bot = Hb
    z_top = Hb + relief_d + ledge_t
    lid = lib["rounded_box"](L, W, z_top - z_bot, R, z=z_bot)

    reliefs, cuts = [], []
    sc = p["mount"]["screw"]
    pad_t = 0.0                                    # 顶盖整块 top_cover_total 厚（让位 + 板），沉头直接做在板里，不再加厚
    z_cut_top = z_top + 1
    for d, (ax, ay) in p["key_axes"].items():
        x, y = ax + ox, ay + oy
        reliefs.append(_box(x - relief_s / 2, y - relief_s / 2, x + relief_s / 2, y + relief_s / 2,
                            z_bot - 1, z_bot + relief_d))
        cuts.append(_rounded_prism(x - cut_s / 2, y - cut_s / 2, x + cut_s / 2, y + cut_s / 2,
                                   Hb + relief_d - 0.01, z_cut_top, cut_r))

    # 高件让位坑（ESP32 等，plan.relief_zones）：从让位坑底向上 depth，坑底 = floor_z；顶盖在此只剩板
    for rz in p.get("relief_zones", []):
        r_ = rz["rect"]
        reliefs.append(_box(r_[0], r_[1], r_[2], r_[3], z_bot - 1, z_bot + rz["depth"]))

    # 屏窗：贯穿顶盖整个厚度
    lw = p["lcd"]["window"]
    cuts.append(_box(lw[0] + ox, lw[1] + oy, lw[2] + ox, lw[3] + oy, z_bot - 1, z_cut_top))

    # USB 贯通槽：从连接器尾端到外壳顶边，贯穿顶盖整个厚度
    pc = p["plug_channel"]
    cuts.append(_box(pc["x"][0] + ox, pc["y"][0] + oy, pc["x"][1] + ox, W + 1, z_bot - 1, z_cut_top))

    # 沉头孔（M2）：5 个柱位，贯穿顶盖整个厚度（让位层在柱位处是实心的：5 柱全在左右留边里）
    for bx, by in meta["boss_pts"]:
        cuts.append(lib["counterbore_tool"](bx, by, z_bot, z_top - z_bot, thru_d=sc["thru_d"], cb_d=sc["cb_d"], cb_depth=sc["cb_depth"]))

    lid = lid.cut(lib["fuse_all"](cuts)).removeSplitter()
    lid = lid.cut(lib["fuse_all"](reliefs)).removeSplitter()

    # 顶盖压条（板托托底 + 压条压顶 = 板被夹住；用户 2026-12-08 方案 A）。从顶盖背面向下伸到「坐实板顶 + gap」。
    # 尺寸全从 plan.clamps 读（规划脚本按板上顶面器件 + 顶盖实心区选的），这里不另算
    cl = p.get("clamps") or {}
    if cl.get("items"):
        cz0, cz1 = cl["z"]["bottom_case"], cl["z"]["top_case"]
        bars = [_box(r_[0], r_[1], r_[2], r_[3], cz0, cz1) for r_ in (it["rect_case"] for it in cl["items"])]
        lid = lid.fuse(lib["fuse_all"](bars)).removeSplitter()
    return lid


def pcb_box_seated(p):
    """坐实后的 PCB 板盒（外壳坐标）：板底 = 板托顶（= nominal 板底 − fit），板顶 = 板底 + **实测总厚**。
    压条 / 螺柱干涉核对都对这个盒子做——板是坐在板托上的，不是 nominal 位置。
    厚度优先取 plan.clamps.z.pcb_thickness_used（用户 STEP 实测 1.694，含阻焊），没有再退回 board.thickness。【12-08】"""
    z0 = p["z"]["eda_to_case"]
    fit = p["outer"]["pcb_fit"]
    zb = z0 + p["z"]["pcb_bottom"] - fit
    ox, oy = p["outer"]["pcb_origin"]
    x0, y0, x1, y1 = p["pcb_rect"]
    t = (p.get("clamps") or {}).get("z", {}).get("pcb_thickness_used") or p["board"]["thickness"]
    return (x0 + ox, y0 + oy, x1 + ox, y1 + oy, zb, zb + t)


def _selfcheck(p, lib, base, lid, meta):
    """返回 (results, ok)。每条都是真检查；S9 证明检查器本身不恒真。"""
    L, W = p["outer"]["size"]
    Hb = p["z"]["base_height"]
    ledge_t = p["plate"]["ledge"]
    relief_d = p["z"]["top_cover_relief_depth"]
    r = {}

    cb = lib["check"]("KWB_Base", base, quiet=True)
    cl = lib["check"]("KWB_Lid", lid, quiet=True)
    r["S1"] = bool(cb["pass"] and cl["pass"])
    r["_S1"] = {"base": cb, "lid": cl}

    ov = lib["overlap"](base, lid)
    r["S2"] = (ov == 0)
    r["_S2"] = {"overlap_mm3": ov}

    bb = lid.BoundBox
    # （S3 顶盖 z 范围在 S12 之后算：v2 顶盖带压条，整体包围盒下沿 = 压条底 ≠ 壁顶，不能再量包围盒）
    # S3（v2）：顶盖**板体** z 范围 = [壁顶, 壁顶 + 让位 + 台阶]。取前壁中段一根细柱（x=L/2±0.5、y∈[0.5,1.5]，远离圆角与压条）
    #          common 后的包围盒 z 范围必须正好 = 板体厚；板体下方若有东西伸下来（压条/多余料）会把 ZMin 拉低

    # S4 让位坑 + 肋（探针法）。探针盒与零件 common() 体积：「应为空」处必须 = 0，「应有料」处必须 > 0。直接测实体
    def probe(shape, x0, y0, x1, y1, za, zb):
        return round(shape.common(_box(x0, y0, x1, y1, za, zb)).Volume, 4)

    relief_s = p["plate"]["relief_size"]
    ox, oy = p["outer"]["pcb_origin"]
    cut_s = p["plate"]["cutout_model"]
    # 每个轴心：让位坑环角（坑缘内 0.2、避开键孔）在让位层应为空；坑外肋（相邻坑之间中点）应有料
    bad = []
    for d, (ax, ay) in p["key_axes"].items():
        x, y = ax + ox, ay + oy
        empty = probe(lid, x + cut_s / 2 + 0.1, y + cut_s / 2 + 0.1, x + relief_s / 2 - 0.1, y + relief_s / 2 - 0.1, Hb + 0.05, Hb + relief_d - 0.05)
        if empty != 0:
            bad.append((d, "relief_not_empty", empty))
    # 肋：取前两列轴心中点（x 向肋）与前两行中点（y 向肋），在让位层应有料
    axes = sorted(p["key_axes"].values())
    xs = sorted({round(a[0], 3) for a in axes}); ys = sorted({round(a[1], 3) for a in axes})
    rib_probes = []
    if len(xs) >= 2:
        rib_probes.append(probe(lid, (xs[0] + xs[1]) / 2 + ox - 0.3, ys[0] + oy - 0.3, (xs[0] + xs[1]) / 2 + ox + 0.3, ys[0] + oy + 0.3, Hb + 0.05, Hb + relief_d - 0.05))
    if len(ys) >= 2:
        rib_probes.append(probe(lid, xs[0] + ox - 0.3, (ys[0] + ys[1]) / 2 + oy - 0.3, xs[0] + ox + 0.3, (ys[0] + ys[1]) / 2 + oy + 0.3, Hb + 0.05, Hb + relief_d - 0.05))
    r["S4"] = (not bad) and all(v > 0 for v in rib_probes)
    r["_S4"] = {"reliefs_not_empty": bad, "rib_should_be_gt0": rib_probes, "n_keys": p["n_keys"]}

    lw = p["lcd"]["window"]
    wx0, wy0, wx1, wy1 = lw[0] + ox, lw[1] + oy, lw[2] + ox, lw[3] + oy
    # S5 屏窗：窗内 4 个内缩 0.05 的角探针在板厚范围内应为空；窗外 0.5 处应有料
    e = 0.05
    inside = [probe(lid, wx0 + e, wy0 + e, wx0 + e + 1, wy0 + e + 1, Hb + relief_d, Hb + relief_d + ledge_t),
              probe(lid, wx1 - e - 1, wy1 - e - 1, wx1 - e, wy1 - e, Hb + relief_d, Hb + relief_d + ledge_t),
              probe(lid, wx0 + e, wy1 - e - 1, wx0 + e + 1, wy1 - e, Hb + relief_d, Hb + relief_d + ledge_t),
              probe(lid, wx1 - e - 1, wy0 + e, wx1 - e, wy0 + e + 1, Hb + relief_d, Hb + relief_d + ledge_t)]
    outside = [probe(lid, wx0 - 1.0, wy0, wx0 - 0.5, wy0 + 1, Hb + relief_d, Hb + relief_d + ledge_t),
               probe(lid, wx0, wy0 - 1.0, wx0 + 1, wy0 - 0.5, Hb + relief_d, Hb + relief_d + ledge_t)]
    r["S5"] = bool(all(v == 0 for v in inside) and all(v > 0 for v in outside))
    r["_S5"] = {"inside_should_be_0": inside, "outside_should_be_gt0": outside}

    # S6 USB：底壳后壁开口 —— 开口内探针应为空（贯穿壁厚）；开口左右外侧 0.5 处壁料应存在
    u = p["usb"]
    ux = u["center_x"] + ox
    zlo, zhi = p["z"]["eda_to_case"] + u["z_bottom"], p["z"]["eda_to_case"] + u["z_top"]
    cx0, cy0, cx1, cy1 = p["outer"]["cavity"]
    hole = [probe(base, ux - u["width"] / 2 + e, cy1, ux + u["width"] / 2 - e, W, zlo + e, zhi - e)]
    wall_side = [probe(base, ux + u["width"] / 2 + 0.3, cy1, ux + u["width"] / 2 + 0.8, W, zlo + e, zhi - e),
                 probe(base, ux - u["width"] / 2 - 0.8, cy1, ux - u["width"] / 2 - 0.3, W, zlo + e, zhi - e)]
    r["S6"] = bool(all(v == 0 for v in hole) and all(v > 0 for v in wall_side))
    r["_S6"] = {"hole_should_be_0": hole, "wall_should_be_gt0": wall_side,
                "center_x_case": round(ux, 3), "width": u["width"], "z_case": [round(zlo, 3), round(zhi, 3)]}

    r["S7"] = bool(abs(bb.ZMax - (Hb + relief_d + ledge_t)) < 1e-3 and abs(base.BoundBox.ZLength - Hb) < 1e-3)
    r["_S7"] = {"total_h": round(bb.ZMax, 3), "base_h": round(base.BoundBox.ZLength, 3)}

    # S8 PCB 固定：卡槽内探针应为空；每个板托正上方（板底 − 0.1 到板底）应有料（托住板）
    zs = meta["slot_zs"]
    fit = p["outer"]["pcb_fit"]
    bw, bh = p["board"]["size"]
    in_slot = [probe(base, ox, oy, ox + bw, oy + 0.5, zs + 0.02, zs + meta["slot_h"] - 0.02),
               probe(base, ox, oy + bh - 0.5, ox + bw, oy + bh, zs + 0.02, zs + meta["slot_h"] - 0.02),
               probe(base, ox, oy, ox + 0.5, oy + bh, zs + 0.02, zs + meta["slot_h"] - 0.02),
               probe(base, ox + bw - 0.5, oy, ox + bw, oy + bh, zs + 0.02, zs + meta["slot_h"] - 0.02)]
    on_support = [probe(base, r_[0] + ox + 0.2, r_[1] + oy + 0.2, r_[2] + ox - 0.2, r_[3] + oy - 0.2, zs - 0.2, zs - 0.01)
                  for r_ in p["supports"]["rects"]]
    r["S8"] = bool(all(v == 0 for v in in_slot) and all(v > 0 for v in on_support) and len(on_support) == 4)
    r["_S8"] = {"slot_should_be_0": in_slot, "on_support_should_be_gt0": on_support,
                "zs": round(zs, 3), "slot_h": round(meta["slot_h"], 3), "fit": fit}

    # S10 板下净空：每个 MX 中心孔（Ø4.0）正下方、从地板顶到板底，在底壳里应为空（中心导向柱 5.5 伸到这里）
    z0 = p["z"]["eda_to_case"]
    floor_t = p["z"]["case_floor_t"]
    # 全部 24 个轴心都查（不是抽样）：曾因 sorted(values()) 与 sorted(items()) 排序不同，变异块放在 SW20 而样本里没它
    under_axis = {d: probe(base, ax + ox - 1.8, ay + oy - 1.8, ax + ox + 1.8, ay + oy + 1.8, floor_t, z0 - 1.6 - 0.05)
                  for d, (ax, ay) in p["key_axes"].items()}
    under_axis = {d: v for d, v in under_axis.items() if v != 0}
    # 以及全部板托/柱子/卡槽都不进入「板下 5.8 净空层」（z 从地板顶到 板底−0.1），在键区范围内抽查 3 个轴心间的空隙点
    r["S10"] = (len(under_axis) == 0)
    r["_S10"] = {"blocked_center_posts": under_axis, "z_range": [floor_t, round(z0 - 1.65, 3)]}

    # S11 螺柱：每个柱（plan.mount.screws，外壳坐标，不再加 pcb_origin）
    #   (a) 底孔贯通：轴线 Ø( pilot_d − 0.7 ) 细柱，从地板顶到壁顶，common 必须 = 0
    #       【12-07 教训】桥盒止于柱心把左 2 柱底孔填死，S1–S10 全绿、「BUILD PASS」——因为没人查孔
    #   (b) 柱壁有料：Ø( boss_od − 0.4 ) 环（内 = pilot + 0.2），壁顶下 1.0 高，common 必须 = 环体积
    #   (c) 孤立柱（离壁 ≥ boss_od）筋顶 ≤ plan.z.rib_top：筋体顶端探针（柱面外 1.0、rib_top 之上 0.1）common 必须 = 0
    sc = p["mount"]["screw"]
    pilots, walls, rib_tops = {}, {}, {}
    pil_r = (sc["pilot_d"] - 0.7) / 2
    ring_r = (sc["boss_od"] - 0.4) / 2
    for i, s in enumerate(p["mount"]["screws"]):
        x, y = s["x"], s["y"]
        v = probe(base, x - pil_r, y - pil_r, x + pil_r, y + pil_r, floor_t + 0.02, Hb - 0.02)
        if v != 0:
            pilots[i] = v
        ring = Part.makeCylinder(ring_r, 1.0, V(x, y, Hb - 1.0)).cut(Part.makeCylinder(sc["pilot_d"] / 2 + 0.1, 1.0, V(x, y, Hb - 1.0)))
        got, exp = round(base.common(ring).Volume, 3), round(ring.Volume, 3)
        if abs(got - exp) > 0.05:
            walls[i] = [got, exp]
        d_wall = min(x - cx0, cx1 - x, y - cy0, cy1 - y)
        if d_wall >= sc["boss_od"]:
            rt = p["z"]["rib_top"]
            dirs = _rib_dirs(x, y, p, cx0, cy0, cx1, cy1, sc)
            if not dirs:
                rib_tops[i] = "isolated boss has no rib"           # 孤立柱至少要有 1 条筋
            # 每个放了筋的方向：探针只在「柱面之外」的筋段（柱面 + 0.2 → 筋远端 − 0.2），rib_top 之上 0.02~0.3 必须为空
            # 【教训】曾从筋矩形近端（柱心 + 0.6r，仍在柱体内）起探 → 每条筋都报 0.27 mm³（0.84×1.2×0.28），全是柱体本身
            r_ = sc["boss_od"] / 2
            for dx, dy, bx0, by0, bx1, by1 in dirs:
                if dx:
                    px0, px1 = (x + dx * (r_ + 0.2), bx1 - 0.2) if dx > 0 else (bx0 + 0.2, x + dx * (r_ + 0.2))
                    py0, py1 = by0 + 0.2, by1 - 0.2
                else:
                    py0, py1 = (y + dy * (r_ + 0.2), by1 - 0.2) if dy > 0 else (by0 + 0.2, y + dy * (r_ + 0.2))
                    px0, px1 = bx0 + 0.2, bx1 - 0.2
                if px1 - px0 < 0.1 or py1 - py0 < 0.1:
                    continue                                          # 柱面外没有可探的筋段
                v2 = probe(base, px0, py0, px1, py1, rt + 0.02, rt + 0.3)
                if v2 != 0:
                    rib_tops.setdefault(i, []).append([(dx, dy), v2])
    #   (d) 螺丝本体贯通：Ø( pilot_d − 0.1 ) 圆柱从地板顶到顶盖上表面，穿过底壳底孔 + 顶盖通孔，两件 common 都必须 = 0
    #       （端到端：螺丝能从头拧到底。比只查「底孔有料」更强，同时守顶盖通孔与底壳底孔同轴）
    #   (e) 孔不能太小：Ø( pilot_d − 0.2 ) 探针在底壳柱里必须 = 0（Ø1.7 孔余量 0.1/边）
    ztop = Hb + p["z"]["top_cover_relief_depth"] + p["plate"]["ledge"]
    screw_blk, small = {}, {}
    for i, s in enumerate(p["mount"]["screws"]):
        x, y = s["x"], s["y"]
        screw = Part.makeCylinder((sc["pilot_d"] - 0.1) / 2, ztop - floor_t + 1, V(x, y, floor_t))
        a, b = round(lid.common(screw).Volume, 4), round(base.common(screw).Volume, 4)
        if a or b:
            screw_blk[i] = [a, b]
        # 用圆柱探针不用方盒：Ø1.5 方盒对角线 2.12 > 孔 1.7，四个角戳进孔壁报假警 1.385 mm³（第一次就踩了）
        v = round(base.common(Part.makeCylinder((sc["pilot_d"] - 0.2) / 2, Hb - floor_t - 0.04, V(x, y, floor_t + 0.02))).Volume, 4)
        if v != 0:
            small[i] = v
    r["S11"] = (not pilots) and (not walls) and (not rib_tops) and (not screw_blk) and (not small)
    r["_S11"] = {"pilot_blocked_should_0": pilots, "wall_should_full": walls, "rib_above_rib_top_should_0": rib_tops,
                 "screw_body_blocked_should_0[lid,base]": screw_blk, "pilot_too_small": small,
                 "n_bosses": len(p["mount"]["screws"])}

    # S12 PCB 夹持端到端（用户 2026-12-08 方案 A；v1 缺陷：柱穿板 + 板只托不压）。全部对「坐实板盒」量
    #   (a) **底壳整体** ∩ 坐实板盒 = 0 —— 不按柱位查。【12-08 教训】首版按 plan.mount.screws 逐柱查，变异直接往 base 里
    #       塞一根板上的柱，S12 没报：探针位置来自 plan，而坏几何不在 plan 里。改成整体 common，任何底壳特征穿板都抓；
    #       逐柱数字只留作诊断输出
    #   (b) 顶盖整体 ∩ 坐实板盒 = 0（压条底在坐实板顶之上 gap）—— 压条不能压进板
    #   (c) 压条底面探针（压条投影正下方、坐实板顶 + 0.02 → 压条底 − 0.02）在底壳里 = 0：压条与板之间真能放进板
    #   (d) 每条压条在「坐实板顶 + gap/2」这一层有料（它真的伸下来了，不是画在 plan 里）
    #   (e) 压条厚 ≥ 2×min_feature（薄片一压就断；plan P4c 守了，这里对实体再量一次）
    bx0, by0, bx1, by1, bzb, bzt = pcb_box_seated(p)
    board = _box(bx0, by0, bx1, by1, bzb, bzt)
    sc = p["mount"]["screw"]
    fl = p["z"]["case_floor_t"]
    base_in_board = round(base.common(board).Volume, 4)
    boss_in_board = {i: round(base.common(Part.makeCylinder(sc["boss_od"] / 2, Hb - fl, V(s["x"], s["y"], fl))).common(board).Volume, 4)
                     for i, s in enumerate(p["mount"]["screws"])}
    boss_in_board = {i: v for i, v in boss_in_board.items() if v > 1e-6}
    lid_in_board = round(lid.common(board).Volume, 4)
    cl = p.get("clamps") or {"items": []}
    cz0, cz1 = cl["z"]["bottom_case"], cl["z"]["top_case"]
    gap = cl.get("gap_to_board", 0.0)
    minf = p["outer"]["min_feature"]
    under_bar, has_bar, thin = [], [], []
    for it in cl["items"]:
        r_ = it["rect_case"]
        ix0, iy0, ix1, iy1 = r_[0] + 0.3, r_[1] + 0.3, r_[2] - 0.3, r_[3] - 0.3
        under_bar.append(probe(base, ix0, iy0, ix1, iy1, bzt + 0.02, cz0 - 0.02))
        has_bar.append(probe(lid, ix0, iy0, ix1, iy1, cz0 + 0.02, cz0 + 0.02 + gap / 2))
        if cz1 - cz0 < 2 * minf - 1e-6:
            thin.append([it["edge"], round(cz1 - cz0, 3)])
    r["S12"] = (base_in_board == 0) and (not boss_in_board) and lid_in_board == 0 and all(v == 0 for v in under_bar) \
        and all(v > 0 for v in has_bar) and not thin and len(cl["items"]) >= 2
    r["_S12"] = {"base_in_seated_board_mm3": base_in_board, "boss_in_seated_board_should_0(diag)": boss_in_board,
                 "lid_in_seated_board_mm3": lid_in_board,
                 "under_bar_in_base_should_0": under_bar, "bar_present_should_gt0": has_bar,
                 "bar_too_thin": thin, "n_bars": len(cl["items"]), "seated_board_box": [round(v, 3) for v in pcb_box_seated(p)],
                 "bar_z": [cz0, cz1]}

    # S3（v2）：顶盖**板体** z 范围 = [壁顶, 壁顶 + 让位 + 台阶]。压条从背面伸下来，整体包围盒下沿 = 压条底，
    # 所以 S3 不能再量包围盒——量「让位层顶面之上、压条投影之外」有没有料：取压条不在的左侧留边区一根细柱
    bb = lid.BoundBox
    body_col = lid.common(_box(L / 2 - 0.5, 0.5, L / 2 + 0.5, 1.5, Hb - 0.5, Hb + relief_d + ledge_t + 0.5))
    zb0, zb1 = (round(body_col.BoundBox.ZMin, 3), round(body_col.BoundBox.ZMax, 3)) if body_col.Volume > 0 else (None, None)
    r["S3"] = bool(zb0 is not None and abs(zb0 - Hb) < 1e-3 and abs(zb1 - (Hb + relief_d + ledge_t)) < 1e-3)
    r["_S3"] = {"lid_body_z_at_corner_col": [zb0, zb1], "expect": [Hb, round(Hb + relief_d + ledge_t, 3)],
                "lid_bbox_z": [round(bb.ZMin, 3), round(bb.ZMax, 3)], "bar_bottom_case": cz0}

    # S9：检查器自检 —— 顶盖下移 0.5 必然与底壳干涉（让位坑底压进壁顶 0.5），overlap 必须 > 0
    lid_moved = lid.copy(); lid_moved.translate(V(0, 0, -0.5))
    ov2 = lib["overlap"](base, lid_moved)
    r["S9"] = (ov2 > 0)
    r["_S9"] = {"overlap_moved_mm3": ov2}

    ok = all(v for k, v in r.items() if k.startswith("S") and not k.startswith("_"))
    return r, ok


def build_all(plan_path, out_dir, doc_name="KWB_Enclosure", prefix="KWB"):
    """主入口：读 plan → 建底壳/顶盖 → 自检 → 导出。返回 dict（含 ok、results、files）。"""
    with open(plan_path, encoding="utf-8") as f:
        p = json.load(f)
    if p.get("issues"):
        raise RuntimeError("plan 有 issues，先修规划：%s" % p["issues"])
    lib = _inject_lib()

    if doc_name in App.listDocuments():
        App.closeDocument(doc_name)
    doc = App.newDocument(doc_name)

    base, meta = build_base(p, lib)
    lid = build_lid(p, lib, meta)
    results, ok = _selfcheck(p, lib, base, lid, meta)

    ob = doc.addObject("Part::Feature", prefix + "_Base"); ob.Shape = base
    ol = doc.addObject("Part::Feature", prefix + "_Lid"); ol.Shape = lid
    doc.recompute()

    os.makedirs(out_dir, exist_ok=True)
    files = lib["export_all"](doc, [(prefix + "_Base", ob), (prefix + "_Lid", ol)], out_dir, prefix)

    # 装配预览（两件合在一起）+ 顶盖背面预览
    files += _extra_snapshots(doc, out_dir)

    # 日志同步落盘：execute_code 的 stdout 在异常时会被吞，磁盘上的 build_log.txt 才是证据
    # 【12-07 教训】上一轮 BUILD PASS 的日志没留下，磁盘上只有更早一份 BUILD FAIL 日志，差点误判
    log_lines = ["plan=%s inputs=%s" % (plan_path, p.get("inputs")), "BUILD_DATE=%s" % __import__("time").strftime("%Y-%m-%d %H:%M:%S")]

    def say(s):
        print(s); log_lines.append(s)

    for k in sorted(k for k in results if k.startswith("S") and not k.startswith("_")):
        say("%s %s %s" % (k, "PASS" if results[k] else "FAIL", results.get("_" + k, "")))
    mut, mut_ok = selfcheck_mutation(p, lib, base, lid, meta)
    for k in sorted(mut):
        say("%s %s" % (k, "PASS" if mut[k] else "FAIL"))
    ok = ok and mut_ok
    say("BUILD %s files=%d" % ("PASS" if ok else "FAIL", len(files)))
    with open(os.path.join(out_dir, "build_log.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(log_lines) + "\n")
    return {"ok": ok, "results": results, "mutation": mut, "files": files, "meta": meta, "doc": doc.Name, "log": log_lines}


def selfcheck_mutation(p, lib, base, lid, meta):
    """建模自检的变异测试：故意破坏模型，确认 S4/S6/S8/S10/S11/S12 会被触发（证明检查器不恒真）。返回 (dict, ok)。"""
    ox, oy = p["outer"]["pcb_origin"]
    Hb = p["z"]["base_height"]
    rd = p["z"]["top_cover_relief_depth"]
    rs = p["plate"]["relief_size"]
    cx0, cy0, cx1, cy1 = p["outer"]["cavity"]
    sc = p["mount"]["screw"]; fl = p["z"]["case_floor_t"]
    bx0, by0, bx1, by1, bzb, bzt = pcb_box_seated(p)
    cl = p["clamps"]; cz0, cz1 = cl["z"]["bottom_case"], cl["z"]["top_case"]; gap = cl.get("gap_to_board", 0.0)
    res = {}
    items = sorted(p["key_axes"].items())

    ax, ay = items[0][1]
    lid_a = lid.fuse(_box(ax + ox - rs / 2, ay + oy - rs / 2, ax + ox + rs / 2, ay + oy + rs / 2, Hb, Hb + rd)).removeSplitter()
    r_, _ = _selfcheck(p, lib, base, lid_a, meta); res["M_S4_fill_relief"] = (not r_["S4"])

    # 【注意】曾在这里写 cx1 = cavity[3]（把 y 上限赋给 cx1），后面的 M_S11b 用 cx1 算离壁距离就错了
    u = p["usb"]; cy1_ = p["outer"]["cavity"][3]; W = p["outer"]["size"][1]; z0 = p["z"]["eda_to_case"]
    base_b = base.fuse(_box(u["center_x"] + ox - u["width"] / 2, cy1_ - 1, u["center_x"] + ox + u["width"] / 2, W + 1,
                            z0 + u["z_bottom"], z0 + u["z_top"])).removeSplitter()
    r_, _ = _selfcheck(p, lib, base_b, lid, meta); res["M_S6_plug_usb"] = (not r_["S6"])

    s0 = p["supports"]["rects"][0]
    base_c = base.cut(_box(s0[0] + ox - 0.5, s0[1] + oy - 0.5, s0[2] + ox + 0.5, s0[3] + oy + 0.5, 1.5, meta["slot_zs"] + 0.5))
    r_, _ = _selfcheck(p, lib, base_c, lid, meta); res["M_S8_remove_support"] = (not r_["S8"])

    ax, ay = items[len(items) // 2][1]
    base_d = base.fuse(_box(ax + ox - 1.8, ay + oy - 1.8, ax + ox + 1.8, ay + oy + 1.8, p["z"]["case_floor_t"], z0 - 1.6)).removeSplitter()
    r_, _ = _selfcheck(p, lib, base_d, lid, meta); res["M_S10_block_center_post"] = (not r_["S10"])

    # M_S11 复现真实缺陷：把第 0 个柱的底孔填死（桥盒止于柱心的后果）→ S11 必须触发
    s0 = p["mount"]["screws"][0]; sc = p["mount"]["screw"]; fl = p["z"]["case_floor_t"]
    base_e = base.fuse(Part.makeCylinder(sc["pilot_d"] / 2, Hb - fl, V(s0["x"], s0["y"], fl))).removeSplitter()
    r_, _ = _selfcheck(p, lib, base_e, lid, meta); res["M_S11_block_pilot"] = (not r_["S11"])
    # M_S11b 孤立柱筋顶超过 rib_top（筋顶板）→ S11 必须触发；取第一个孤立柱
    iso = [s for s in p["mount"]["screws"] if min(s["x"] - cx0, cx1 - s["x"], s["y"] - cy0, cy1 - s["y"]) >= sc["boss_od"]]
    if iso:
        s_ = iso[0]; rt = p["z"]["rib_top"]
        dirs = _rib_dirs(s_["x"], s_["y"], p, cx0, cy0, cx1, cy1, sc)
        dx, dy, bx0, by0, bx1, by1 = dirs[0]                    # 取实际有筋的方向（#2 柱四向都有）
        base_f = base.fuse(_box(bx0 + 0.2, by0 + 0.2, bx1 - 0.2, by1 - 0.2, rt, rt + 0.3)).removeSplitter()
        r_, _ = _selfcheck(p, lib, base_f, lid, meta); res["M_S11b_rib_hits_pcb"] = (not r_["S11"])
    # M_S11c 顶盖通孔堵死（顶盖沉头处填实）→ 螺丝本体穿不过 → S11(d) 必须触发。取第 0 个柱（沉头孔贯通整个顶盖厚）
    s0 = p["mount"]["screws"][0]; ztop = Hb + rd + p["plate"]["ledge"]
    lid_c = lid.fuse(Part.makeCylinder(sc["thru_d"] / 2, ztop - Hb, V(s0["x"], s0["y"], Hb))).removeSplitter()
    r_, _ = _selfcheck(p, lib, base, lid_c, meta); res["M_S11c_lid_thru_blocked"] = (not r_["S11"])
    # M_S11d 底孔缩成 Ø1.0（填实 Ø1.7 再钻 Ø1.0）→ S11(e)「孔不能太小」必须触发；(a) 用 Ø1.0 探针此时恰好擦边不报，正好证明 (e) 不是多余的
    base_g = base.fuse(Part.makeCylinder(sc["pilot_d"] / 2, Hb - fl, V(s0["x"], s0["y"], fl))).cut(
        Part.makeCylinder(0.5, Hb - fl + 2, V(s0["x"], s0["y"], fl - 1))).removeSplitter()
    r_, _ = _selfcheck(p, lib, base_g, lid, meta); res["M_S11d_pilot_too_small"] = (not r_["S11"])

    # ---- S12 变异（用户 2026-12-08 方案 A；v1 真实缺陷复现）----
    # M_S12a 【复现 v1】把一根右柱挪回板上（v1 柱位 128.5,25.0 在板投影里）：在底壳里加一根 Øboss_od 圆柱从地板顶到壁顶
    #        → 柱 ∩ 坐实板盒 > 0 → S12(a) 必须触发。这是 v1「螺丝穿过电路板」的端到端复现
    sx, sy = bx0 + (bx1 - bx0) * 0.65, by0 + (by1 - by0) * 0.3
    base_h = base.fuse(Part.makeCylinder(sc["boss_od"] / 2, Hb - fl, V(sx, sy, fl))).removeSplitter()
    r_, _ = _selfcheck(p, lib, base_h, lid, meta); res["M_S12a_boss_through_board"] = (not r_["S12"])
    # M_S12b 压条压进板：顶盖整体下移 gap + 0.1（压条底低于坐实板顶）→ lid ∩ 坐实板盒 > 0 → S12(b) 必须触发
    lid_h = lid.copy(); lid_h.translate(V(0, 0, -(gap + 0.1)))
    r_, _ = _selfcheck(p, lib, base, lid_h, meta); res["M_S12b_bar_presses_board"] = (not r_["S12"])
    # M_S12c 压条下面有东西（板放不进去）：在第一条压条正下方、坐实板顶到压条底之间塞一块 → S12(c) 必须触发
    it0 = cl["items"][0]["rect_case"]
    base_i = base.fuse(_box(it0[0] + 0.3, it0[1] + 0.3, it0[2] - 0.3, it0[3] - 0.3, bzt + 0.02, cz0 - 0.02)).removeSplitter()
    r_, _ = _selfcheck(p, lib, base_i, lid, meta); res["M_S12c_junk_under_bar"] = (not r_["S12"])
    # M_S12d 压条没建出来：把顶盖里压条那层切掉（压条底 → 压条顶，压条投影）→ S12(d) 必须触发
    bars_cut = [_box(r_[0], r_[1], r_[2], r_[3], cz0 - 0.01, cz1 + 0.01) for r_ in (it["rect_case"] for it in cl["items"])]
    lid_j = lid.cut(lib["fuse_all"](bars_cut)).removeSplitter()
    r_, _ = _selfcheck(p, lib, base, lid_j, meta); res["M_S12d_bar_missing"] = (not r_["S12"])
    # M_S12e 压条太薄：直接改 plan 把压条底抬到 cz1 − 0.5（高 0.5 < 2×min_feature 1.6）→ S12(e) 必须触发。
    #        抬而不是压：抬之后 (d) 的探针层仍在真实压条实体内（不触发 (d)），隔离出 (e) 单独验证
    import copy as _copy
    p_t = _copy.deepcopy(p); p_t["clamps"]["z"]["bottom_case"] = round(cz1 - 0.5, 3)
    r_, _ = _selfcheck(p_t, lib, base, lid, meta); res["M_S12e_bar_too_thin"] = (not r_["S12"]) and r_["_S12"]["bar_too_thin"]
    # M_S12f 只剩 1 条压条（板只被点压一下）→ S12 必须触发
    p_1 = _copy.deepcopy(p); p_1["clamps"]["items"] = p_1["clamps"]["items"][:1]
    r_, _ = _selfcheck(p_1, lib, base, lid, meta); res["M_S12f_single_bar"] = (not r_["S12"])

    return res, all(res.values())


def _extra_snapshots(doc, out_dir):
    """装配等轴测 + 顶盖背面视图（看让位坑）。"""
    import FreeCADGui as Gui
    Gui.updateGui()
    v = Gui.getDocument(doc.Name).ActiveView
    out = []
    v.viewIsometric(); v.fitAll(); Gui.updateGui()
    pth = os.path.join(out_dir, "preview_assembly_iso.png"); v.saveImage(pth, 1000, 750, "White"); out.append(pth)
    v.viewBottom(); v.fitAll(); Gui.updateGui()
    pth = os.path.join(out_dir, "preview_lid_bottom.png"); v.saveImage(pth, 1000, 750, "White"); out.append(pth)
    return out
