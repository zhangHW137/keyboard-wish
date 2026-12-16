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
    """底壳：圆角外形 + 内腔 + PCB 四周卡槽（默认关）+ 板托 + 5 个顶盖螺柱（全在板外留边里）+ 刚性侧挡块 + USB-C 开口。返回 (shape, meta)。"""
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

    # 【12-08 v3 取消 PCB 卡槽】v1/v2 沿内壁一圈 1.0 深的卡槽：槽底在板底下 fit、上不封口——板只被托、什么都卡不住
    #（用户看 v2 实物：『只垫起来了』）。v3 = 板托托底 + 刚性侧挡块框住 x/y（plan.stops）+ 顶盖压条压顶。
    # zs（板托顶 = 坐实板底）保留：板托、S8、变异都依赖。设 plan.outer.slot=True 可恢复旧几何
    slot_h = pcb_t + fit
    slot_d = 0.0
    zs = z0 + p["z"]["pcb_bottom"] - fit
    if p["outer"].get("slot", False):
        slot_d = 1.0
        slots = [_box(cx0 - 1, cy0 - 1, cx0 + slot_d, cy1 + 1, zs, zs + slot_h),
                 _box(cx1 - slot_d, cy0 - 1, cx1 + 1, cy1 + 1, zs, zs + slot_h),
                 _box(cx0 - 1, cy0 - 1, cx1 + 1, cy0 + slot_d, zs, zs + slot_h),
                 _box(cx0 - 1, cy1 - slot_d, cx1 + 1, cy1 + 1, zs, zs + slot_h)]
        base = base.cut(lib["fuse_all"](slots))

    # 板托：4 个方台从地板顶到槽底，托住板（板无安装孔）。位置取 plan.supports（规划脚本避开所有朝下件）
    ledges = [_box(r[0] + ox, r[1] + oy, r[2] + ox, r[3] + oy, floor_t, zs) for r in p["supports"]["rects"]]
    # 中部防挠台留有间隙，四个板托仍然是唯一静态支承面。
    mid = p["supports"].get("midspan")
    if mid:
        if not 0 < mid["gap"] < zs - floor_t:
            raise ValueError("中部防挠台间隙超出板下空间")
        ledges.extend(_box(x0 + ox, y0 + oy, x1 + ox, y1 + oy, floor_t, zs - mid["gap"])
                      for x0, y0, x1, y1 in mid["rects"])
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
    # v6 USB-C 后壁护套局部贯通让位（消除 10×5 与 12.35×6.50 护套顶后壁）
    br = p.get("usb_boot_relief")
    if br:
        usb_br = _box(br["x"][0], br["y"][0], br["x"][1], W + 1, br["z_bottom_case"], Hb + 1)
        base = base.cut(usb_br).removeSplitter()

    # 刚性侧挡块（用户 2026-12-08 定：『底壳固定、上壳压电路板』；弹性挡块 pcb_latch 已被可行性探针证伪，见 stackup）：
    # 底壳 = 托（板托）+ 框（侧挡块定位 x/y）；上壳 = 压（压条压顶）。侧挡块从内壁/后壁伸到板边 + fit，z 盖住板厚，无弹性件。
    # 在板托/柱/USB 之后融合：左右挡块穿过 5 根柱身（柱是根，实心不悬空）；S14 直接对最终 base 量「底壳对板的 x/y 约束」
    stops = build_stops(p)
    if stops:
        base = base.fuse(lib["fuse_all"](stops)).removeSplitter()

    meta = {"boss_pts": boss_pts, "slot_zs": zs, "slot_h": slot_h, "slot_d": slot_d,
            "supports": p["supports"]["rects"], "R": R, "n_stops": len(stops)}
    return base, meta


def build_stops(p):
    """按 plan.stops.items 建每个刚性侧挡块，返回 [shape]。
    侧挡块 = 一个盒：x/y 从内壁（或后壁）伸到板边 + fit，z 从地板顶到坐实板顶（只框住板厚，不高出板顶）。
    左右挡块穿过 5 根螺柱的柱身（柱是根，实心不悬空）；后挡块从后内壁向前凸出（壁肋）。无弹性件。"""
    out = []
    sp = p.get("stops") or {}
    for it in sp.get("items", []):
        r = it["rect_case"]; z0, z1 = it["z"]
        out.append(_box(r[0], r[1], r[2], r[3], z0, z1))
    return out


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
    drop = float(p["plate"].get("keyfield_drop", 0.0))
    key_relief_d = relief_d - drop
    lid = lib["rounded_box"](L, W, z_top - z_bot, R, z=z_bot)

    reliefs, cuts = [], []
    sc = p["mount"]["screw"]
    pad_t = 0.0                                    # 顶盖整块 top_cover_total 厚（让位 + 板），沉头直接做在板里，不再加厚
    z_cut_top = z_top + 1
    for d, (ax, ay) in p["key_axes"].items():
        x, y = ax + ox, ay + oy
        reliefs.append(_box(x - relief_s / 2, y - relief_s / 2, x + relief_s / 2, y + relief_s / 2,
                            z_bot - 1, z_bot + key_relief_d))
        cuts.append(_rounded_prism(x - cut_s / 2, y - cut_s / 2, x + cut_s / 2, y + cut_s / 2,
                                   Hb + key_relief_d - 0.01, z_cut_top, cut_r))

    # v6 键区定位面局部下沉（与背面台阶同步降 drop，保留 1.50 mm 卡扣厚，非键区保持 z_top 不压 U1/U2 与压条）
    if drop > 0:
        dr = p["plate"]["keyfield_drop_rect_case"]
        cuts.append(_box(dr[0], dr[1], dr[2], dr[3], z_top - drop, z_cut_top))

    # 高件让位坑（ESP32 等，plan.relief_zones）：从让位坑底向上 depth，坑底 = floor_z；顶盖在此只剩板
    for rz in p.get("relief_zones", []):
        r_ = rz["rect"]
        reliefs.append(_box(r_[0], r_[1], r_[2], r_[3], z_bot - 1, z_bot + rz["depth"]))

    # 屏窗：贯穿顶盖整个厚度
    lw = p["lcd"]["window"]
    wx0, wy0, wx1, wy1 = lw[0] + ox, lw[1] + oy, lw[2] + ox, lw[3] + oy
    cuts.append(_box(wx0, wy0, wx1, wy1, z_bot - 1, z_cut_top))
    # v8 屏窗上沿 45° 外扩倒角（独立复审 2026-12-14 采纳）：直壁保持窗口矩形到 chamfer.z_from，
    # 之上做放样楔环——从窗口矩形四边外扩 expand 到顶面（斜视可见显示面，改善观察角度与外观）。
    ch = (p.get("lcd") or {}).get("chamfer")
    if ch:
        e = float(ch["expand"])
        cz0, cz1 = float(ch["z_from"]), float(ch["z_to"])
        assert cz1 <= z_top + 1e-6, "chamfer z_to 超过顶盖顶面"
        inner = Part.Face(Part.makePolygon([V(wx0, wy0, cz0), V(wx1, wy0, cz0), V(wx1, wy1, cz0), V(wx0, wy1, cz0), V(wx0, wy0, cz0)]))
        outer_r = [wx0 - e, wy0 - e, wx1 + e, wy1 + e]
        outer_f = Part.Face(Part.makePolygon([V(outer_r[0], outer_r[1], cz1), V(outer_r[2], outer_r[1], cz1), V(outer_r[2], outer_r[3], cz1), V(outer_r[0], outer_r[3], cz1), V(outer_r[0], outer_r[1], cz1)]))
        cuts.append(Part.makeLoft([inner, outer_f], True, True))
        cuts.append(_box(outer_r[0], outer_r[1], outer_r[2], outer_r[3], cz1, z_cut_top))  # 顶面以上全开
    # v8 屏幕框限位托钩 x4（独立复审 2026-12-14 采纳）：窗四角从窗壁向窗内伸 protrude，
    # 钩体挂在窗壁上（z 上段在顶盖底层内、下段凸出顶盖底面），挡屏幕框振动上移，排线不受拉；不得入 AA 显示区。
    # 注意: 托钩是【加料】，必须在窗/倒角切除之后 fuse 回去——先记平面参数，建模尾部统一加
    hk_spec = None
    hk = (p.get("lcd") or {}).get("hooks")
    if hk:
        s_, inw_, pro_ = float(hk["size_xy"]), float(hk["inset_wall"]), float(hk["protrude"])
        hz0, hz1 = float(hk["z_bot"]), float(hk["z_top"])
        assert hz1 > z_bot + 0.05, "托钩 z_top 必须深入顶盖底层（否则挂不住窗壁）"
        assert hz0 < z_bot, "托钩 z_bot 须低于顶盖底面（向下凸出限位）"
        hk_spec = []
        for cx_, cy_, dx_, dy_ in [(wx0, wy0, 1, 1), (wx1, wy0, -1, 1), (wx0, wy1, 1, -1), (wx1, wy1, -1, -1)]:
            hx0 = cx_ - dx_ * 0.3                      # 向壁体内多吃 0.3，保证 fuse 成一体（不相贴成 5 实体）
            hy0 = cy_ - dy_ * 0.3
            hx1 = cx_ + dx_ * (inw_ + pro_)
            hy1 = cy_ + dy_ * s_
            hk_spec.append((min(hx0, hx1), min(hy0, hy1), max(hx0, hx1), max(hy0, hy1), hz0, hz1))

    # USB 槽：ECR-008（2026-12-13，用户目视「留出的空间太多」）改两段式
    #   盲坑段（板上方，连接器本体所在）：背面挖到 lp.z_top_case，顶面保留 lp.roof_left 厚
    #   贯通段（后壁，护套所在）：贯穿顶盖整个厚度——大护套顶 z=12.374 距顶面 12.60 只剩 0.226 < min_feature 0.80，封不了口
    #   尺寸全从 plan.usb_boot_relief.lid_pocket 读（J6a/J6b/J6c 已在那儿断言过），这里不另算
    pc = p["plug_channel"]
    br = p.get("usb_boot_relief")
    lp = (br or {}).get("lid_pocket")
    if lp:
        cuts.append(_box(lp["x"][0], lp["y"][0], lp["x"][1], lp["y"][1], z_bot - 1, lp["z_top_case"]))
        cuts.append(_box(br["x"][0], lp["y"][1], br["x"][1], W + 1, z_bot - 1, z_cut_top))
    else:
        # 无 v6 护套让位时的旧口径（v5 及以前）：整条 plug_channel 贯通
        cuts.append(_box(pc["x"][0] + ox, pc["y"][0] + oy, pc["x"][1] + ox, W + 1, z_bot - 1, z_cut_top))
        if br:
            cuts.append(_box(br["x"][0], br["y"][0], br["x"][1], W + 1, z_bot - 1, z_cut_top))

    # 沉头孔（M2）：5 个柱位，贯穿顶盖整个厚度（让位层在柱位处是实心的：5 柱全在左右留边里）
    for bx, by in meta["boss_pts"]:
        cuts.append(lib["counterbore_tool"](bx, by, z_bot, z_top - z_bot, thru_d=sc["thru_d"], cb_d=sc["cb_d"], cb_depth=sc["cb_depth"]))

    lid = lid.cut(lib["fuse_all"](cuts)).removeSplitter()
    lid = lid.cut(lib["fuse_all"](reliefs)).removeSplitter()

    # v8 屏幕框限位托钩（加料，在全部切除后 fuse 回去——挂在窗壁角上）
    if hk_spec:
        lid = lid.fuse(lib["fuse_all"]([_box(*t) for t in hk_spec])).removeSplitter()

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
    drop = float(p["plate"].get("keyfield_drop", 0.0))
    key_relief_d = relief_d - drop
    # 每个轴心：让位坑环角（坑缘内 0.2、避开键孔）在让位层应为空；坑外肋（相邻坑之间中点）应有料
    bad = []
    for d, (ax, ay) in p["key_axes"].items():
        x, y = ax + ox, ay + oy
        empty = probe(lid, x + cut_s / 2 + 0.1, y + cut_s / 2 + 0.1, x + relief_s / 2 - 0.1, y + relief_s / 2 - 0.1, Hb + 0.05, Hb + key_relief_d - 0.05)
        if empty != 0:
            bad.append((d, "relief_not_empty", empty))
    # 肋：取前两列轴心中点（x 向肋）与前两行中点（y 向肋），在让位层应有料
    axes = sorted(p["key_axes"].values())
    xs = sorted({round(a[0], 3) for a in axes}); ys = sorted({round(a[1], 3) for a in axes})
    rib_probes = []
    if len(xs) >= 2:
        rib_probes.append(probe(lid, (xs[0] + xs[1]) / 2 + ox - 0.3, ys[0] + oy - 0.3, (xs[0] + xs[1]) / 2 + ox + 0.3, ys[0] + oy + 0.3, Hb + 0.05, Hb + key_relief_d - 0.05))
    if len(ys) >= 2:
        rib_probes.append(probe(lid, xs[0] + ox - 0.3, (ys[0] + ys[1]) / 2 + oy - 0.3, xs[0] + ox + 0.3, (ys[0] + ys[1]) / 2 + oy + 0.3, Hb + 0.05, Hb + key_relief_d - 0.05))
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
    br_s6 = p.get("usb_boot_relief")
    usb_half_clear = max(u["width"], br_s6["width"] if br_s6 else u["width"]) / 2.0
    hole = [probe(base, ux - u["width"] / 2 + e, cy1, ux + u["width"] / 2 - e, W, zlo + e, zhi - e)]
    wall_side = [probe(base, ux + usb_half_clear + 0.3, cy1, ux + usb_half_clear + 0.8, W, zlo + e, zhi - e),
                 probe(base, ux - usb_half_clear - 0.8, cy1, ux - usb_half_clear - 0.3, W, zlo + e, zhi - e)]
    r["S6"] = bool(all(v == 0 for v in hole) and all(v > 0 for v in wall_side))
    r["_S6"] = {"hole_should_be_0": hole, "wall_should_be_gt0": wall_side,
                "center_x_case": round(ux, 3), "width": u["width"], "z_case": [round(zlo, 3), round(zhi, 3)]}

    r["S7"] = bool(abs(bb.ZMax - (Hb + relief_d + ledge_t)) < 1e-3 and abs(base.BoundBox.ZLength - Hb) < 1e-3)
    r["_S7"] = {"total_h": round(bb.ZMax, 3), "base_h": round(base.BoundBox.ZLength, 3)}

    # S8 PCB 固定（v3）：板放得进去 = 板盒四边 0.5 宽带内（板厚 z 范围）无料；每个板托正上方（板底 − 0.2 到板底）应有料（托住板）
    #   （v1/v2 查的是「卡槽内无料」；卡槽取消后同一条断言改量板盒本身——底壳不能伸进板所在的空间）
    zs = meta["slot_zs"]
    fit = p["outer"]["pcb_fit"]
    bw, bh = p["board"]["size"]
    # z 范围用坐实板盒（实测总厚 1.694）；旧写法 zs + slot_h = 板基 1.6 + fit，上沿高出板顶 0.086
    _sx0, _sy0, _sx1, _sy1, _szb, _szt = pcb_box_seated(p)
    in_slot = [probe(base, ox, oy, ox + bw, oy + 0.5, _szb + 0.02, _szt - 0.02),
               probe(base, ox, oy + bh - 0.5, ox + bw, oy + bh, _szb + 0.02, _szt - 0.02),
               probe(base, ox, oy, ox + 0.5, oy + bh, _szb + 0.02, _szt - 0.02),
               probe(base, ox + bw - 0.5, oy, ox + bw, oy + bh, _szb + 0.02, _szt - 0.02)]
    on_support = [probe(base, r_[0] + ox + 0.2, r_[1] + oy + 0.2, r_[2] + ox - 0.2, r_[3] + oy - 0.2, zs - 0.2, zs - 0.01)
                  for r_ in p["supports"]["rects"]]
    r["S8"] = bool(all(v == 0 for v in in_slot) and all(v > 0 for v in on_support) and len(on_support) == 4)
    r["_S8"] = {"board_edges_in_base_should_0": in_slot, "on_support_should_be_gt0": on_support,
                "zs": round(zs, 3), "seated_top": round(_szt, 3), "fit": fit}
    mid = p["supports"].get("midspan")
    if mid:
        gaps = []
        for x0, y0, x1, y1 in mid["rects"]:
            col = base.common(_box(x0 + ox + 0.1, y0 + oy + 0.1, x1 + ox - 0.1, y1 + oy - 0.1, 0, Hb))
            gaps.append(round(zs - col.BoundBox.ZMax, 3) if col.Volume > 0 else None)
        r["S8b"] = bool(gaps) and all(g is not None and g > 0 and abs(g - mid["gap"]) < 0.01 for g in gaps)
        r["_S8b"] = {"midspan_gaps_mm": gaps}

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

    # S15【12-08 v4】登记深度 → 几何，端到端。S10 只量到板底，登记值偏大 3.8 它照样 PASS（enclosure-rules §4）。
    #   做法：每个通孔 pad 按它自己的登记深度 depth 建一个 Ø(孔 − 0.2) 圆柱，z 从地板顶 + 0.05 到 板底 − depth + 0.05，
    #   即「这个件真正伸到的范围」，底壳在这里必须 = 0。pad 归类用几何（离轴心距离 + npth + 半径），不靠器件名猜：
    #     离轴心 ≤ 0.3 且 r ≥ 1.5 的 NPTH → 中心导向柱（mx_switch_center_post）
    #     r ≈ 0.85 的 NPTH            → 固定脚（mx_switch_legs）
    #     离轴心 > 1.5 的 PTH r ≤ 1.2   → 引脚（mx_switch_pins）
    #   其它通孔件（J1 等）没登记深度 → 按最深 + 预留整层查（保守），并在 _S15.unregistered 里点名
    pcb_t = p["z"].get("pcb_thickness_mm", 1.6)
    items = p["z"]["below_pcb_items"]
    reserve = p["z"].get("below_pcb_reserve", 0.0)
    deepest = p["z"]["below_pcb_deepest"]
    board_bot = z0 - 1.6                                   # 板底（外壳 z；板基口径）
    hit, unreg, n_checked = {}, {}, 0
    for b in p["below_pts"]:
        d_, bx, by, br, npth = b["d"], b["x"] + ox, b["y"] + oy, b["r"], b["npth"]
        axy = p["key_axes"].get(d_)
        depth, kind = None, None
        if axy is not None:                                # 轴体的五孔：按几何归类
            dist = ((b["x"] - axy[0]) ** 2 + (b["y"] - axy[1]) ** 2) ** 0.5
            if npth and dist <= 0.3 and br >= 1.5:
                depth, kind = items["mx_switch_center_post"], "center_post"
            elif npth and abs(br * 2 - 1.7) < 0.2:
                depth, kind = items["mx_switch_legs"], "leg"
            elif (not npth) and br <= 1.2 and dist > 1.5:
                depth, kind = items["mx_switch_pins"], "pin"
        if depth is None and d_ == "J1":                   # USB-C：信号脚（Ø0.36 焊盘孔）按焊锡圆角；外壳脚（Ø1.2）按登记值
            if br <= 0.3 and "smd_solder_fillet" in items:
                depth, kind = items["smd_solder_fillet"], "solder_fillet"
            elif "usbc_shell_legs" in items:
                depth, kind = items["usbc_shell_legs"], "usbc_shell"
        if depth is None:                                  # 未登记深度的通孔件：整层保守
            depth, kind = deepest + reserve, "unregistered"
            unreg[d_] = unreg.get(d_, 0) + 1
        if depth <= 0.05:
            continue
        rr = max(br - 0.1, 0.2)                            # 探针比孔小，不戳孔壁（§5：孔类探针用圆柱）
        zt = board_bot - depth + 0.05                      # 件尖端之上 0.05（件伸到的范围）
        if zt - (floor_t + 0.05) <= 0.05:
            continue                                       # 件短于地板厚，够不着，无需查
        cyl = Part.makeCylinder(rr, zt - (floor_t + 0.05), V(bx, by, floor_t + 0.05))
        v = base.common(cyl).Volume
        n_checked += 1
        if v > 1e-6:
            hit[f"{d_}:{kind}@({bx:.1f},{by:.1f})"] = round(v, 4)
    r["S15"] = (len(hit) == 0) and n_checked > 0
    r["_S15"] = {"below_part_should_0": hit, "n_probes": n_checked, "depths": items,
                 "unregistered_through_hole_parts": unreg, "board_bottom": round(board_bot, 3)}

    # S16【12-08 v4】板下净空间 ≥ 最深件 + 预留。S15 只管「件不碰底壳」（引脚尖到地板 0.1 它也 PASS），
    #   查不出「预留丢了」。本项对实体量，两个 z 都不读 plan 的算式：
    #     地板顶 = 板投影内一个远离所有特征的点，沿 z 从底面向上扫，底壳实体结束的高度
    #     板托顶 = 第一个板托投影内，底壳实体的最高点（= 坐实板底；板托从地板砌到这里）
    #   净空间 = 板托顶 − 地板顶，必须 ≥ deepest + reserve。fit/0.1 不算进预留。
    #   【为什么放这里】plan 层净空间就是从 eda_to_case 推的，在那里写断言恒真（12-08 试过，删了）。
    #   【12-08 事故】旧算式 eda_to_case 不含地板厚，板下实际 2.0 而登记 4.0；v1–v3 因登记值偏大 3.8 没出事，
    #   把登记改准后用户要的 2.0 预留丢了，S10/S15 全绿。
    def _col_top(shape, x, y, half, z_from, z_to, step=0.02):
        """(x,y) 处 half×half 竖柱内，shape 实体的最高 z（从 z_from 向上扫到 z_to，遇空即停）。"""
        z = z_from
        while z < z_to - 1e-9:
            if shape.common(_box(x - half, y - half, x + half, y + half, z, z + step)).Volume <= 1e-9:
                break
            z += step
        return round(z, 3)
    ka_ = sorted(p["key_axes"].values())
    xs_ = sorted(set(round(a[0], 1) for a in ka_)); ys_ = sorted(set(round(a[1], 1) for a in ka_))
    mid_eda = ((xs_[0] + xs_[1]) / 2, (ys_[0] + ys_[1]) / 2)           # 两键中点：离两轴 ≈ 9.5 > 固定脚最远 6
    px, py = mid_eda[0] + ox, mid_eda[1] + oy
    floor_top_measured = _col_top(base, px, py, 0.3, 0.0, zs + 0.5)
    s0 = p["supports"]["rects"][0]
    sx0, sy0 = s0[0] + ox, s0[1] + oy
    ledge_top_measured = base.common(_box(sx0 + 0.3, sy0 + 0.3, s0[2] + ox - 0.3, s0[3] + oy - 0.3, 0, Hb + 1)).BoundBox.ZMax
    free_measured = round(ledge_top_measured - floor_top_measured, 3)
    need = round(deepest + reserve, 3)
    r["S16"] = bool(free_measured >= need - 1e-6 and abs(ledge_top_measured - zs) < 0.05)
    r["_S16"] = {"floor_top_measured": floor_top_measured, "ledge_top_measured": round(ledge_top_measured, 3),
                 "free_under_seated_board_measured": free_measured, "need_deepest_plus_reserve": need,
                 "reserve": reserve, "probe_xy": [round(px, 2), round(py, 2)],
                 "plan_free_under_seated_board": p["z"].get("free_under_seated_board"),
                 "why": "板下净空间不足：预留没落到板下（eda_to_case 要含地板厚）" if free_measured < need - 1e-6
                       else ("板托顶 ≠ 坐实板底 zs" if abs(ledge_top_measured - zs) >= 0.05 else "")}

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

    # ---- S14 底壳单独把板【框住】（用户 2026-12-08 定：底壳固定、上壳压板；v2 实物『底座固定不住电路板，只垫起来了』）----
    # v2 真正的缺陷不是没压，是板没被框住：左右各能晃 7.6、前后 0.2/1.2。这里**只用 base**，对坐实板盒量底壳给的 x/y 约束：
    #   (a) 左：每个左挡块投影下、板左边 − fit − 0.05 … 板左边 − 0.02 这层（贴板缝外侧）、板厚 z 范围内有料
    #   (b) 右：同理，板右边 + fit 外侧
    #   (c) 后：每个后挡块贴板缝外侧有料；前：前内壁本身（留边 = fit）在板前边 − fit − 0.05 … − 0.02 有料
    #   (d) 底壳在「每个挡块矩形外扩 1.0 × 坐实板盒」范围内的料 = 0（不穿板）。【12-08 纠错】首版只量 plan 挡块盒本身：
    #       变异把挡块往板内延伸 0.5，料在 plan 盒之外 → 量不到。外扩 1.0 把「挡块附近任何伸进板的料」都抓进来
    #   (e) 挡块 z 顶 ≤ 坐实板顶 + 1e-3（不高出板顶，不进压条层）
    #   (f) USB 开口（内缩 0.05、贯穿后壁 1.0、开口自身 z 范围）在底壳里 = 0（后挡不堵口）。
    #       【12-08 纠错】首版把探针 z 上限写成 min(开口顶, 板顶) − 0.05：开口底 7.40 > 板顶 7.294 → 盒高为负。
    #       开口整个在板顶上方，挡块只要 ≤ 板顶 就碰不到它——探针量开口自身 z 范围才抓得到「挡块高出板顶堵口」
    #   (g) 左/右/后各 ≥ 1 块
    sp = p.get("stops") or {"items": []}
    ox_, oy_ = p["outer"]["pcb_origin"]; W_, H_ = p["board"]["size"]; fit_ = p["outer"]["pcb_fit"]
    sz = sp["z"]; zb_, zt_ = sz["bottom"], sz["top"]; seated_top_ = sz["seated_board_top"]
    side_l, side_r, side_b, side_f, in_board, tops = [], [], [], [], [], []
    eps = 0.05
    for it in sp["items"]:
        rr = it["rect_case"]
        in_board.append(round(base.common(_box(rr[0] - 1.0, rr[1] - 1.0, rr[2] + 1.0, rr[3] + 1.0, zb_, zt_)).common(board).Volume, 4))
        tops.append(round(zt_ - seated_top_, 4))
        if it["edge"] == "left":
            side_l.append(probe(base, ox_ - fit_ - eps, rr[1] + 0.1, ox_ - 0.02, rr[3] - 0.1, zb_ + 0.1, zt_ - 0.1))
        elif it["edge"] == "right":
            side_r.append(probe(base, ox_ + W_ + 0.02, rr[1] + 0.1, ox_ + W_ + fit_ + eps, rr[3] - 0.1, zb_ + 0.1, zt_ - 0.1))
        elif it["edge"] == "back":
            side_b.append(probe(base, rr[0] + 0.1, oy_ + H_ + 0.02, rr[2] - 0.1, oy_ + H_ + fit_ + eps, zb_ + 0.1, zt_ - 0.1))
    cx0_ = p["outer"]["cavity"][0]
    side_f.append(probe(base, cx0_ + W_ / 2 - 10, oy_ - fit_ - eps, cx0_ + W_ / 2 + 10, oy_ - 0.02, zb_ + 0.1, zt_ - 0.1))
    u_ = p["usb"]; ux_ = u_["center_x"] + ox_; cy1_ = p["outer"]["cavity"][3]
    zlo_, zhi_ = p["z"]["eda_to_case"] + u_["z_bottom"], p["z"]["eda_to_case"] + u_["z_top"]
    usb_blk = probe(base, ux_ - u_["width"] / 2 + 0.05, cy1_, ux_ + u_["width"] / 2 - 0.05, cy1_ + 1.0, zlo_ + 0.05, zhi_ - 0.05)
    n_l, n_r, n_b = (sum(1 for it in sp["items"] if it["edge"] == e) for e in ("left", "right", "back"))
    r["S14"] = bool(sp["items"]) and all(v > 0 for v in side_l) and all(v > 0 for v in side_r) \
        and all(v > 0 for v in side_b) and all(v > 0 for v in side_f) and all(v == 0 for v in in_board) \
        and all(v <= 1e-3 for v in tops) and usb_blk == 0 and n_l >= 1 and n_r >= 1 and n_b >= 1
    r["_S14"] = {"left_stop_should_gt0": side_l, "right_stop_should_gt0": side_r, "back_stop_should_gt0": side_b,
                 "front_wall_should_gt0": side_f, "stop_in_board_should_0": in_board, "stop_top_above_seated_should_<=0": tops,
                 "usb_hole_blocked_should_0": usb_blk, "n": {"left": n_l, "right": n_r, "back": n_b},
                 "stop_z": [zb_, zt_], "seated_top": seated_top_, "fit": fit_}

    # S3（v2）：顶盖**板体** z 范围 = [壁顶, 壁顶 + 让位 + 台阶]。压条从背面伸下来，整体包围盒下沿 = 压条底，
    # 所以 S3 不能再量包围盒——量「让位层顶面之上、压条投影之外」有没有料：取压条不在的左侧留边区一根细柱
    bb = lid.BoundBox
    body_col = lid.common(_box(L / 2 - 0.5, 0.5, L / 2 + 0.5, 1.5, Hb - 0.5, Hb + relief_d + ledge_t + 0.5))
    zb0, zb1 = (round(body_col.BoundBox.ZMin, 3), round(body_col.BoundBox.ZMax, 3)) if body_col.Volume > 0 else (None, None)
    r["S3"] = bool(zb0 is not None and abs(zb0 - Hb) < 1e-3 and abs(zb1 - (Hb + relief_d + ledge_t)) < 1e-3)
    r["_S3"] = {"lid_body_z_at_corner_col": [zb0, zb1], "expect": [Hb, round(Hb + relief_d + ledge_t, 3)],
                "lid_bbox_z": [round(bb.ZMin, 3), round(bb.ZMax, 3)], "bar_bottom_case": cz0}

    # S17 高件让位坑端到端（2026-12-12 v5）：对 plan.relief_zones 每项（U1/U2 等）量实体：
    #   (a) 坑内空腔（内缩 margin，z ∈ [Hb+0.02, Hb+depth-0.02]）common(lid) 必须 = 0（确实切出且无残留）
    #   (b) 坑中心 1×1 竖柱（z ∈ [Hb, z_top]）common(lid) 必须有料（没切穿），且 ZMin ≈ Hb+depth（坑深精确）、剩余顶厚 ≥ ledge
    z_top_s17 = Hb + relief_d + ledge_t
    rz_empty_bad, rz_roof_bad, rz_meas = {}, {}, {}
    for rz in p.get("relief_zones") or []:
        part_ = rz.get("part", "?")
        rr_ = rz["rect"]
        dep_ = float(rz["depth"])
        m_ = min(0.2, (rr_[2] - rr_[0]) * 0.1, (rr_[3] - rr_[1]) * 0.1)
        v_emp = probe(lid, rr_[0] + m_, rr_[1] + m_, rr_[2] - m_, rr_[3] - m_, Hb + 0.02, Hb + dep_ - 0.02)
        if v_emp != 0:
            rz_empty_bad[part_] = v_emp
        cx_, cy_ = (rr_[0] + rr_[2]) / 2.0, (rr_[1] + rr_[3]) / 2.0
        hw_ = min(0.5, (rr_[2] - rr_[0]) * 0.2, (rr_[3] - rr_[1]) * 0.2)
        col_ = lid.common(_box(cx_ - hw_, cy_ - hw_, cx_ + hw_, cy_ + hw_, Hb, z_top_s17))
        if col_.Volume <= 1e-6:
            rz_roof_bad[part_] = "pierced_through"
            rz_meas[part_] = {"depth_plan": dep_, "floor_z_measured": None, "roof_t_measured": 0.0}
        else:
            fz_ = round(col_.BoundBox.ZMin, 3)
            rt_ = round(col_.BoundBox.ZMax - col_.BoundBox.ZMin, 3)
            rz_meas[part_] = {"depth_plan": dep_, "floor_z_measured": fz_, "floor_z_plan": round(Hb + dep_, 3), "roof_t_measured": rt_}
            if abs(fz_ - (Hb + dep_)) > 0.02:
                rz_roof_bad[part_] = {"floor_z_mismatch": [fz_, round(Hb + dep_, 3)]}
            elif rt_ < ledge_t - 0.02:
                rz_roof_bad[part_] = {"roof_too_thin": [rt_, ledge_t]}
    r["S17"] = (not rz_empty_bad) and (not rz_roof_bad)
    r["_S17"] = {"empty_bad_should_0": rz_empty_bad, "roof_bad_should_empty": rz_roof_bad, "measured": rz_meas}

    # S18【2026-12-13 v6】键区定位面局部下沉与 1.50 mm 卡扣厚端到端：
    #   实测键区轴间肋顶 z = z_top - drop；实测每个轴孔卡扣台阶环 z ∈ [Hb+relief_d-drop, z_top-drop]，厚 = ledge_t
    z_key_exp = round(Hb + relief_d + ledge_t - drop, 3)
    z_rel_exp = round(Hb + relief_d - drop, 3)
    rib_col = lid.common(_box((xs[0] + xs[1]) / 2 + ox - 0.3, ys[0] + oy - 0.3,
                              (xs[0] + xs[1]) / 2 + ox + 0.3, ys[0] + oy + 0.3, Hb, z_top_s17 + 0.5))
    rib_zmax = round(rib_col.BoundBox.ZMax, 3) if rib_col.Volume > 0 else None
    k0_ax, k0_ay = sorted(p["key_axes"].items())[0][1]
    kx0_, ky0_ = k0_ax + ox, k0_ay + oy
    ledge_col = lid.common(_box(kx0_ + cut_s / 2 + 0.1, ky0_ + cut_s / 2 + 0.1,
                                kx0_ + relief_s / 2 - 0.1, ky0_ + relief_s / 2 - 0.1, Hb, z_top_s17 + 0.5))
    lz0_, lz1_ = (round(ledge_col.BoundBox.ZMin, 3), round(ledge_col.BoundBox.ZMax, 3)) if ledge_col.Volume > 0 else (None, None)
    lt_meas = round(lz1_ - lz0_, 3) if (lz0_ is not None and lz1_ is not None) else None
    r["S18"] = bool(
        rib_zmax is not None and abs(rib_zmax - z_key_exp) < 0.01
        and lz0_ is not None and abs(lz0_ - z_rel_exp) < 0.01
        and abs(lz1_ - z_key_exp) < 0.01
        and abs(lt_meas - ledge_t) < 0.01
    )
    r["_S18"] = {"drop": drop, "rib_zmax_measured": rib_zmax, "expect_key_top": z_key_exp,
                 "ledge_z_measured": [lz0_, lz1_], "expect_ledge_z": [z_rel_exp, z_key_exp],
                 "ledge_thickness_measured": lt_meas, "expect_ledge_t": ledge_t}

    # S19【2026-12-13 v6】USB-C 护套双包络端到端清零：
    #   实测 10×5 与 12.35×6.50 护套包络（自 test_y_front_case_mm 向后伸出）与底壳、顶盖重叠必须均为 0
    br_s19 = p.get("usb_boot_relief")
    if br_s19:
        env_hits = {}
        ux19 = br_s19["usb_center_x_case"]
        uz19 = br_s19["usb_center_z_case"]
        yf19 = br_s19.get("test_y_front_case_mm", 78.25)
        for ew, eh in br_s19.get("test_envelopes_mm", [[10.0, 5.0], [12.35, 6.5]]):
            eb = _box(ux19 - ew / 2.0, yf19, ux19 + ew / 2.0, W + 10.0, uz19 - eh / 2.0, uz19 + eh / 2.0)
            vb_ = round(base.common(eb).Volume, 4)
            vl_ = round(lid.common(eb).Volume, 4)
            env_hits[f"{ew}x{eh}"] = {"base_mm3": vb_, "lid_mm3": vl_}
        r["S19"] = all(v["base_mm3"] == 0 and v["lid_mm3"] == 0 for v in env_hits.values())
        r["_S19"] = {"envelopes": env_hits, "y_front": yf19, "center_xz": [ux19, uz19]}
    else:
        r["S19"] = True
        r["_S19"] = {"skipped": "no usb_boot_relief in plan"}

    # S20【2026-12-13 ECR-008】顶盖 USB 盲坑端到端实测（对实体量，不信 plan 自述）：
    #   (a) 连接器本体包络（坐实板顶 → 本体顶，宽 = plug_channel 宽）∩ 顶盖 = 0 —— v5/v6 是贯通槽天然满足，
    #       改盲坑后盲坑顶高度才成为安全关键量，所以这条是 ECR-008 新引入的缺口补测
    #   (b) 盲坑顶面实测：坑内竖柱 z 范围必须 = [Hb, lp.z_top_case]（坑深精确）
    #   (c) 剩余顶厚实测 ≥ min_feature（没挖穿）
    #   (d) 贯通段顶面实测必须真的通（护套段没被盲坑顶封住）
    lp20 = (br_s19 or {}).get("lid_pocket") if br_s19 else None
    if lp20:
        ux20 = br_s19["usb_center_x_case"]
        ctop20 = lp20["conn_top_case"]
        sbt20 = (p.get("clamps") or {}).get("z", {}).get("seated_board_top_case")
        hw20 = lp20["width"] / 2.0
        # (a) 本体包络：x 用盲坑宽内缩 0.05（与坑壁共面会让 common 返回非零的伪体积），z 从坐实板顶到本体顶
        e20 = 0.05
        cb20 = _box(ux20 - hw20 + e20, lp20["y"][0] + e20, ux20 + hw20 - e20, lp20["y"][1] - e20, sbt20, ctop20)
        conn_hit = round(lid.common(cb20).Volume, 4)
        # (b)(c) 坑内竖柱：取盲坑中心 1×1，z 从 Hb 到顶面；剩余顶厚 = ZMax − ZMin（不能用 体积/全高，那是占比不是厚度）
        ymid20 = (lp20["y"][0] + lp20["y"][1]) / 2.0
        zt20 = Hb + relief_d + ledge_t
        col20 = lid.common(_box(ux20 - 0.5, ymid20 - 0.5, ux20 + 0.5, ymid20 + 0.5, Hb, zt20))
        if col20.Volume > 0:
            zmin20, zmax20b = round(col20.BoundBox.ZMin, 3), round(col20.BoundBox.ZMax, 3)
            roof20 = round(zmax20b - zmin20, 3)
        else:
            zmin20, zmax20b, roof20 = None, None, 0.0
        # (d) 贯通段顶面：取贯通段中心 1×1，全厚应为空
        ymid_thru = (lp20["y"][1] + p["outer"]["size"][1]) / 2.0
        thru20 = round(lid.common(_box(ux20 - 0.5, ymid_thru - 0.5, ux20 + 0.5, ymid_thru + 0.5, Hb, zt20)).Volume, 4)
        r["S20"] = bool(conn_hit == 0
                        and zmin20 is not None and abs(zmin20 - lp20["z_top_case"]) < 0.01
                        and abs(zmax20b - zt20) < 0.01
                        and roof20 >= p["outer"]["min_feature"] - 1e-6
                        and thru20 == 0)
        r["_S20"] = {"conn_hit_should_0": conn_hit, "pocket_roof_z_measured": [zmin20, zmax20b],
                     "pocket_roof_zmin_plan": lp20["z_top_case"], "lid_top_plan": round(zt20, 3),
                     "roof_thickness_measured": roof20, "roof_thickness_plan": lp20["roof_left"],
                     "min_feature": p["outer"]["min_feature"], "thru_section_should_0": thru20,
                     "conn_box_z": [round(sbt20, 3), round(ctop20, 3)],
                     "pocket_y": lp20["y"], "thru_y_probe": round(ymid_thru, 3)}
    else:
        r["S20"] = True
        r["_S20"] = {"skipped": "no usb_boot_relief.lid_pocket in plan（v6 及以前：整条贯通槽）"}

    # S21【2026-12-14 v8】屏窗 45° 外扩倒角 + 屏幕框限位托钩端到端（对实体量）：
    #   (a) 倒角: ①直壁段窗内空 ②顶面开口 = 窗口+2*expand（外扩到位，开口外角点区空）
    #       ③斜面存在: 窗边正外侧（倒角扩出区）在中点高度处应有料——z = (z_from+z_to)/2 时
    #       倒角面在窗口边外 expand/2 处，取该处 0.2×0.2 小柱探料
    #   (b) 托钩: 4 个钩体位置各取中心小柱，common(lid) 必须有料（钩真做出来了且与窗壁连成一体）
    #   (c) 钩不入 AA 区: AA 矩形（内缩 0.05）竖柱 ∩ lid = 0
    lch = (p.get("lcd") or {}).get("chamfer")
    lhk = (p.get("lcd") or {}).get("hooks")
    if lch and lhk:
        wx21, wy21 = wx0, wy0  # case 坐标（build_lid 同源换算）
        e21 = float(lch["expand"])
        czf, czt21 = float(lch["z_from"]), float(lch["z_to"])
        zt21 = Hb + relief_d + ledge_t
        # (a)-1 直壁段窗内空（z_from 下 0.05 处窗角内侧）
        inside_low = probe(lid, wx21 + 0.1, wy21 + 0.1, wx21 + 2.0, wy21 + 2.0, czf - 0.06, czf - 0.01)
        # (a)-2 顶面开口: 顶面下 0.01 处窗中心与外扩角点区均应为空
        top_open = probe(lid, wx21 + 0.2, wy21 + 0.2, wx21 + 2.0, wy21 + 2.0, czt21 - 0.05, czt21)
        top_open2 = probe(lid, wx21 - e21 + 0.1, wy21 - e21 + 0.1, wx21 - e21 + 1.0, wy21 - e21 + 1.0, czt21 - 0.05, czt21)
        # (a)-3 斜面存在: 倒角中点高度 zmid 处，斜面在窗边外 e21/2 处。
        #   探「斜面外侧实体料」: 窗边外 (e21/2+0.4)~(e21/2+0.9) 的 0.5×0.5×0.2 小盒（z 略高于 z_from，
        #   此区在直壁窗口外 → 直壁段这里有料，还证明不了倒角；真正证据是 (a)-2 的顶面外扩开口 + 本项确认斜面外侧壁厚连续）
        #   更硬的判据: z = 倒角中点 (czf+czt21)/2 处，窗边外 0.15~e21-0.15 环带应有料（斜面经过处外侧实体），
        #   而同高度窗边内 0~0.3 应为空（开口已外扩）——两者合起来证明开口边在 e21 附近而不是直壁窗沿
        zmid21 = (czf + czt21) / 2.0
        band = []
        for bx0, by0, bx1, by1 in [
            (wx21 - e21 + 0.15, wy21 + 1.0, wx21 - 0.15, wy21 + 1.5),        # 左斜面外侧: 中点高应有料
            (wx21 + 1.0, wy21 - e21 + 0.15, wx21 + 1.5, wy21 - 0.15),        # 下斜面外侧: 中点高应有料
        ]:
            band.append(round(lid.common(_box(bx0, by0, bx1, by1, zmid21 - 0.1, zmid21 + 0.1)).Volume, 4))
        chamfer_ok = (inside_low == 0 and top_open == 0 and top_open2 == 0 and all(v > 0 for v in band))
        # (b) 托钩实测
        hk_meas = []
        hk_ok = True
        s21, inw21, pro21 = float(lhk["size_xy"]), float(lhk["inset_wall"]), float(lhk["protrude"])
        hz0_21, hz1_21 = float(lhk["z_bot"]), float(lhk["z_top"])
        for cx_, cy_, dx_, dy_ in [(wx21, wy21, 1, 1), (wx21, wy1, 1, -1), (wx1, wy21, -1, 1), (wx1, wy1, -1, -1)]:
            hx0 = cx_ + dx_ * (inw21 + pro21 * 0.5)
            hy0 = cy_ + dy_ * (s21 * 0.5)
            col_hk = lid.common(_box(hx0 - 0.15, hy0 - 0.15, hx0 + 0.15, hy0 + 0.15, hz0_21 - 0.05, hz1_21 + 0.05))
            if col_hk.Volume <= 1e-6:
                hk_ok = False
                hk_meas.append({"at": [round(cx_, 2), round(cy_, 2)], "err": "missing"})
            else:
                zz = (round(col_hk.BoundBox.ZMin, 3), round(col_hk.BoundBox.ZMax, 3))
                if abs(zz[0] - hz0_21) > 0.02 or abs(zz[1] - hz1_21) > 0.02:
                    hk_ok = False
                    hk_meas.append({"at": [round(cx_, 2), round(cy_, 2)], "z_mismatch": zz})
        # (c) 钩不入 AA: AA 内缩 0.05 竖柱（全板厚）∩ lid 必须为 0
        aa = p["lcd"].get("aa")
        aa_ok = True
        aa_hit = None
        if aa:
            ax0, ay0, ax1, ay1 = aa[0] + ox, aa[1] + oy, aa[2] + ox, aa[3] + oy
            aa_hit = round(lid.common(_box(ax0 + 0.05, ay0 + 0.05, ax1 - 0.05, ay1 - 0.05, Hb, zt21)).Volume, 4)
            aa_ok = (aa_hit == 0)
        r["S21"] = bool(chamfer_ok and hk_ok and aa_ok)
        r["_S21"] = {"inside_low_should_0": inside_low, "chamfer_band_should_gt0": band,
                     "top_open_should_0": [top_open, top_open2],
                     "hooks_ok": hk_ok, "hooks_meas": hk_meas,
                     "aa_hit_should_0": aa_hit}
    else:
        r["S21"] = True
        r["_S21"] = {"skipped": "no lcd.chamfer/hooks in plan（v7 及以前）"}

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
    if getattr(App, "GuiUp", False):
        files = lib["export_all"](doc, [(prefix + "_Base", ob), (prefix + "_Lid", ol)], out_dir, prefix)
        # 装配预览（两件合在一起）+ 顶盖背面预览
        files += _extra_snapshots(doc, out_dir)
    else:
        files = _export_headless(doc, [(prefix + "_Base", ob), (prefix + "_Lid", ol)], out_dir, prefix, lib)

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
    drop_m = float(p["plate"].get("keyfield_drop", 0.0))
    lid_a = lid.fuse(_box(ax + ox - rs / 2, ay + oy - rs / 2, ax + ox + rs / 2, ay + oy + rs / 2, Hb, Hb + rd - drop_m)).removeSplitter()
    r_, _ = _selfcheck(p, lib, base, lid_a, meta); res["M_S4_fill_relief"] = (not r_["S4"])

    # 【注意】曾在这里写 cx1 = cavity[3]（把 y 上限赋给 cx1），后面的 M_S11b 用 cx1 算离壁距离就错了
    u = p["usb"]; cy1_ = p["outer"]["cavity"][3]; W = p["outer"]["size"][1]; z0 = p["z"]["eda_to_case"]
    base_b = base.fuse(_box(u["center_x"] + ox - u["width"] / 2, cy1_ - 1, u["center_x"] + ox + u["width"] / 2, W + 1,
                            z0 + u["z_bottom"], z0 + u["z_top"])).removeSplitter()
    r_, _ = _selfcheck(p, lib, base_b, lid, meta); res["M_S6_plug_usb"] = (not r_["S6"])

    s0 = p["supports"]["rects"][0]
    base_c = base.cut(_box(s0[0] + ox - 0.5, s0[1] + oy - 0.5, s0[2] + ox + 0.5, s0[3] + oy + 0.5, 1.5, meta["slot_zs"] + 0.5))
    r_, _ = _selfcheck(p, lib, base_c, lid, meta); res["M_S8_remove_support"] = (not r_["S8"])
    mid = p["supports"].get("midspan")
    if mid:
        x0, y0, x1, y1 = mid["rects"][0]
        too_high = base.fuse(_box(x0 + ox, y0 + oy, x1 + ox, y1 + oy, fl, bzb))
        r_, _ = _selfcheck(p, lib, too_high, lid, meta)
        res["M_S8b_midspan_no_gap"] = not r_["S8b"]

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

    # ---- S14 变异（底壳单独框住板；v2 实物『只垫起来了』的真实缺陷）----
    lt = p["stops"]; lz = lt["z"]
    ox_l, oy_l = p["outer"]["pcb_origin"]; W_l, H_l = p["board"]["size"]
    items0 = lt["items"]
    # M_S14a 【复现 v2】把全部侧挡块从底壳里切掉（只托不框）→ S14(a)(b)(c) 必须触发。v2 的端到端复现
    big = []
    for it in items0:
        rr = it["rect_case"]
        big.append(_box(rr[0] - 0.5, rr[1] - 0.5, rr[2] + 0.5, rr[3] + 0.5, lz["bottom"] - 0.5, lz["top"] + 0.5))
    base_la = base.cut(lib["fuse_all"](big)).removeSplitter()
    r_, _ = _selfcheck(p, lib, base_la, lid, meta); res["M_S14a_no_stop_v2_replay"] = (not r_["S14"])
    # M_S14b 左挡块离板边远 1.0（板能左右晃）：把左挡块贴板面那一侧切掉 1.0（实体）→ 贴板缝探针层 [板边−fit−0.05, 板边−0.02] 无料 → (a) 触发
    #   （首版只改 plan 副本：探针位置按【板边】算不按挡块 rect 算 → plan 改了探针不动、实体没变 → 没触发。变异构造错）
    base_lb = base
    for it in items0:
        if it["edge"] == "left":
            rr = it["rect_case"]
            base_lb = base_lb.cut(_box(rr[2] - 1.0, rr[1] - 0.1, rr[2] + 0.1, rr[3] + 0.1, lz["bottom"] - 0.1, lz["top"] + 0.1)).removeSplitter()
    r_, _ = _selfcheck(p, lib, base_lb, lid, meta); res["M_S14b_stop_away_from_board"] = (not r_["S14"])
    # M_S14c 挡块伸进板盒（穿板）：第 0 个挡块往板内延伸 0.5（实体）→ (d) + S12a 触发
    it0 = items0[0]; r0 = it0["rect_case"]
    if it0["edge"] == "back":
        ext = _box(r0[0], r0[1] - 0.5, r0[2], r0[1], lz["bottom"], lz["top"])
    elif it0["edge"] == "left":
        ext = _box(r0[2], r0[1], r0[2] + 0.5, r0[3], lz["bottom"], lz["top"])
    else:
        ext = _box(r0[0] - 0.5, r0[1], r0[0], r0[3], lz["bottom"], lz["top"])
    base_lc = base.fuse(ext).removeSplitter()
    r_, _ = _selfcheck(p, lib, base_lc, lid, meta); res["M_S14c_stop_through_board"] = (not r_["S14"]) and (not r_["S12"])
    # M_S14d 挡块高出板顶进压条层：第 0 个挡块实体加高到坐实板顶 + 1.0；探针 z 上限从 plan.stops.z.top 读 → plan 副本同步抬 z.top → (e) tops > 0
    #   （只改实体不改 plan：in_board 盒 z 仍 ≤ 板顶，tops 仍 = 0 → (e) 抓不到。plan 与实体必须一起改）
    p_d = _copy.deepcopy(p); p_d["stops"]["z"]["top"] = round(lz["seated_board_top"] + 1.0, 3)
    p_d["stops"]["items"][0]["z"][1] = p_d["stops"]["z"]["top"]
    base_ld = base.fuse(_box(r0[0], r0[1], r0[2], r0[3], lz["top"] - 0.01, p_d["stops"]["z"]["top"])).removeSplitter()
    r_, _ = _selfcheck(p_d, lib, base_ld, lid, meta); res["M_S14d_stop_above_board"] = (not r_["S14"]) and r_["_S14"]["stop_top_above_seated_should_<=0"][0] > 0
    # M_S14e 只剩左边（右/后没有）：plan 副本 items 只留 left → (g) 触发
    p_f = _copy.deepcopy(p); p_f["stops"]["items"] = [it for it in p_f["stops"]["items"] if it["edge"] == "left"]
    r_, _ = _selfcheck(p_f, lib, base, lid, meta); res["M_S14e_no_right_back"] = (not r_["S14"])
    # M_S14f 后挡堵 USB 口：在开口 x 范围、后壁内侧塞一块（z 在开口自身范围 7.40–10.91 内；挡块若高出板顶伸进开口就是这后果）→ (f) usb_blk > 0
    ux0_ = p["usb"]["center_x"] + ox_l - p["usb"]["width"] / 2 + 0.2; cy1_ = p["outer"]["cavity"][3]
    z_lo_m = p["z"]["eda_to_case"] + p["usb"]["z_bottom"] + 0.1; z_hi_m = p["z"]["eda_to_case"] + p["usb"]["z_top"] - 0.1
    base_lg = base.fuse(_box(ux0_, oy_l + H_l + 0.2, ux0_ + 2.0, cy1_ + 0.5, z_lo_m, z_hi_m)).removeSplitter()
    r_, _ = _selfcheck(p, lib, base_lg, lid, meta); res["M_S14f_usb_blocked"] = (not r_["S14"]) and r_["_S14"]["usb_hole_blocked_should_0"] > 0

    # ---- S15 变异（登记深度 → 几何端到端；每条变异写清「哪类件、哪个深度范围」被破坏）----
    # 取 SW00 的引脚/固定脚 pad（EDA mm）与各自登记深度
    items15 = p["z"]["below_pcb_items"]; d_pin, d_leg = items15["mx_switch_pins"], items15["mx_switch_legs"]
    pin_pt = leg_pt = None
    for b_ in p["below_pts"]:
        if b_["d"] != "SW00":
            continue
        if (not b_["npth"]) and b_["r"] <= 1.2 and pin_pt is None:
            pin_pt = b_
        if b_["npth"] and abs(b_["r"] * 2 - 1.7) < 0.2 and leg_pt is None:
            leg_pt = b_
    board_bot15 = p["z"]["eda_to_case"] - 1.6
    ft15 = p["z"]["case_floor_t"]
    # M_S15a 引脚尖端顶到底壳料：在 SW00 一根引脚正下方、z ∈ [板底−引脚深度−0.3, 板底−引脚深度+0.2] 塞 Ø1.0 柱
    #   → 探针 z 上限 = 板底 − 引脚深度 + 0.05，与塞料重叠 → S15 报且键含 'pin'（引脚深度比固定脚长，固定脚探针够不着这里）
    zt_pin = board_bot15 - d_pin + 0.05
    c_pin = Part.makeCylinder(0.5, 0.5, V(pin_pt["x"] + ox_l, pin_pt["y"] + oy_l, zt_pin - 0.3))
    base_sa = base.fuse(c_pin).removeSplitter()
    r_, _ = _selfcheck(p, lib, base_sa, lid, meta)
    res["M_S15a_pin_tip_hits_base"] = (not r_["S15"]) and any(":pin@" in k for k in r_["_S15"]["below_part_should_0"])
    # M_S15b 固定脚尖端顶到底壳料：塞在 板底−固定脚深度 附近、但在 板底−引脚深度 之上（引脚探针够不着）
    #   → 只有 leg 探针能抓到 → 报且键含 'leg'、不含 'pin'（证明两类件各按自己的深度量程）
    zt_leg = board_bot15 - d_leg + 0.05
    c_leg = Part.makeCylinder(0.4, 0.3, V(leg_pt["x"] + ox_l, leg_pt["y"] + oy_l, zt_leg - 0.25))
    base_sb = base.fuse(c_leg).removeSplitter()
    r_, _ = _selfcheck(p, lib, base_sb, lid, meta)
    keys_b = list(r_["_S15"]["below_part_should_0"])
    res["M_S15b_leg_tip_hits_base"] = (not r_["S15"]) and any(":leg@" in k for k in keys_b) and not any(":pin@" in k for k in keys_b)
    # M_S15c 地板加厚 1.5（地板顶逼近板托顶）：所有朝下件都被顶 → 命中数 ≥ 键数×3
    base_sc = base.fuse(_box(p["outer"]["cavity"][0], p["outer"]["cavity"][1], p["outer"]["cavity"][2], p["outer"]["cavity"][3],
                             0.0, ft15 + 1.5)).removeSplitter()
    r_, _ = _selfcheck(p, lib, base_sc, lid, meta)
    res["M_S15c_floor_too_high"] = (not r_["S15"]) and len(r_["_S15"]["below_part_should_0"]) >= p["n_keys"] * 3
    # M_S15d J1 信号脚焊锡顶到底壳料：在 J1 一个 Ø0.36 焊盘孔正下方、z ∈ [板底−0.45, 板底−0.1] 塞 Ø0.2 柱
    #   → 按焊锡圆角 0.5 的量程能抓到 → 报且键含 'solder_fillet'
    j1s = [b_ for b_ in p["below_pts"] if b_["d"] == "J1" and b_["r"] <= 0.3]
    if j1s:
        j_ = j1s[0]; zt_j = board_bot15 - items15["smd_solder_fillet"] + 0.05
        c_j = Part.makeCylinder(0.1, 0.3, V(j_["x"] + ox_l, j_["y"] + oy_l, zt_j - 0.25))
        base_sd = base.fuse(c_j).removeSplitter()
        r_, _ = _selfcheck(p, lib, base_sd, lid, meta)
        res["M_S15d_j1_solder_hits_base"] = (not r_["S15"]) and any(":solder_fillet@" in k for k in r_["_S15"]["below_part_should_0"])
    else:
        res["M_S15d_j1_solder_hits_base"] = False
    # M_S16a【12-08 v4】在板下开阔区（两键中点，无任何朝下件）塞一块料：从地板顶到 地板顶 + 净空间 − 0.5，
    #   即吃掉 0.5 的净空间但不碰任何件 → S15 不触发（那里没件）、S16 必触发。
    #   这证明 S16 抓的是 S15 抓不到的东西：两件都不碰，但预留少了。
    ka16 = sorted(p["key_axes"].values()); xs16 = sorted(set(round(a[0], 1) for a in ka16)); ys16 = sorted(set(round(a[1], 1) for a in ka16))
    ox16, oy16 = p["outer"]["pcb_origin"]
    px_, py_ = (xs16[0] + xs16[1]) / 2 + ox16, (ys16[0] + ys16[1]) / 2 + oy16        # 与 S16 同一个开阔点
    f16 = p["z"]["case_floor_t"]                                                      # 变异构造用 plan 的地板顶（S16 自己量实体）
    need16 = p["z"]["below_pcb_deepest"] + p["z"]["below_pcb_reserve"]
    base16 = base.fuse(_box(px_ - 2.0, py_ - 2.0, px_ + 2.0, py_ + 2.0, f16 - 0.05, f16 + (need16 - 0.5))).removeSplitter()
    r16, _ = _selfcheck(p, lib, base16, lid, meta)
    res["M_S16a_reserve_eaten_S15_blind"] = (not r16["S16"]) and r16["S15"] and r16["_S16"]["free_under_seated_board_measured"] < need16

    # ---- S17 变异（高件让位坑：取最后一个让位坑，v5 为 U2 浅坑，确保新增浅坑也被变异覆盖）----
    rzs17 = p.get("relief_zones") or []
    if rzs17:
        rz_ = rzs17[-1]
        rr_ = rz_["rect"]
        dep_ = float(rz_["depth"])
        ztop17 = Hb + rd + p["plate"]["ledge"]
        # M_S17a 填实高件让位坑 → S17 必触发且 empty_bad 含该件
        lid_17a = lid.fuse(_box(rr_[0], rr_[1], rr_[2], rr_[3], Hb, Hb + dep_)).removeSplitter()
        r17a, _ = _selfcheck(p, lib, base, lid_17a, meta)
        res["M_S17a_fill_relief_zone"] = (not r17a["S17"]) and (rz_["part"] in r17a["_S17"]["empty_bad_should_0"])
        # M_S17b 切穿顶盖（坑切到 ztop+1）→ S17 必触发且 roof_bad 含该件
        lid_17b = lid.cut(_box(rr_[0], rr_[1], rr_[2], rr_[3], Hb - 1, ztop17 + 1)).removeSplitter()
        r17b, _ = _selfcheck(p, lib, base, lid_17b, meta)
        res["M_S17b_relief_zone_pierce_top"] = (not r17b["S17"]) and (rz_["part"] in r17b["_S17"]["roof_bad_should_empty"])
        # M_S17c 让位坑切浅了（坑顶多留一半厚，如 0.15 mm）→ S17 必触发
        sh_ = min(0.15, dep_ / 2.0)
        lid_17c = lid.fuse(_box(rr_[0], rr_[1], rr_[2], rr_[3], Hb + dep_ - sh_, Hb + dep_)).removeSplitter()
        r17c, _ = _selfcheck(p, lib, base, lid_17c, meta)
        res["M_S17c_relief_zone_shallow"] = (not r17c["S17"]) and (rz_["part"] in r17c["_S17"]["roof_bad_should_empty"])

    # ---- S18 变异（键区局部下沉与 1.50 mm 卡扣厚）----
    if drop_m > 0:
        ztop18 = Hb + rd + p["plate"]["ledge"]
        dr18 = p["plate"]["keyfield_drop_rect_case"]
        # M_S18a 填平键区顶面（复现 v5 轴肩高差 0.12 mm）→ S18 必触发
        lid_18a = lid.fuse(_box(dr18[0], dr18[1], dr18[2], dr18[3], ztop18 - drop_m, ztop18)).removeSplitter()
        r18a, _ = _selfcheck(p, lib, base, lid_18a, meta)
        res["M_S18a_fill_keyfield_drop_v5_replay"] = (not r18a["S18"])
        # M_S18b 仅降顶面不降背面台阶（把第 0 键背面切回 Hb+rd → 卡扣厚缩为 1.38 mm）→ S18 必触发
        ax0_, ay0_ = items[0][1]
        lid_18b = lid.cut(_box(ax0_ + ox - rs / 2, ay0_ + oy - rs / 2, ax0_ + ox + rs / 2, ay0_ + oy + rs / 2,
                               Hb + rd - drop_m - 0.01, Hb + rd)).removeSplitter()
        r18b, _ = _selfcheck(p, lib, base, lid_18b, meta)
        res["M_S18b_thin_switch_ledge"] = (not r18b["S18"])
    elif p["plate"].get("flat_seated"):
        # 平面定位板也要能查出局部凸起和台阶过薄。
        ax0, ay0 = items[0][1]
        x0, y0 = ax0 + ox, ay0 + oy
        def ledge_box(lo, hi):
            return _box(x0 - rs / 2, y0 - rs / 2, x0 + rs / 2, y0 + rs / 2, lo, hi)
        raised = lid.fuse(ledge_box(ztop - 0.01, ztop + 0.08))
        thin = lid.cut(ledge_box(Hb + rd - 0.01, Hb + rd + 0.12))
        res["M_S18a_flat_raised"] = not _selfcheck(p, lib, base, raised, meta)[0]["S18"]
        res["M_S18b_thin_switch_ledge"] = not _selfcheck(p, lib, base, thin, meta)[0]["S18"]

    # ---- S19 变异（USB 护套双包络清零）----
    br19 = p.get("usb_boot_relief")
    if br19:
        W19 = p["outer"]["size"][1]
        # M_S19a 底壳护套下沿填回 v5 的 z=7.60（[5.50, 7.60] 填实）→ S19 必触发
        base_19a = base.fuse(_box(br19["x"][0], br19["y"][0], br19["x"][1], W19, br19["z_bottom_case"], 7.60)).removeSplitter()
        r19a, _ = _selfcheck(p, lib, base_19a, lid, meta)
        res["M_S19a_base_usb_boot_blocked_v5_replay"] = (not r19a["S19"])
        # M_S19b 顶盖后壁槽两侧填回 v5 的 10.194 宽 → 12.35×6.50 大护套必撞顶盖 → S19 必触发
        ztop19 = Hb + rd + p["plate"]["ledge"]
        lid_19b = lid.fuse(_box(br19["x"][0], br19["y"][0], br19["x"][0] + 1.5, W19, Hb, ztop19)).removeSplitter()
        r19b, _ = _selfcheck(p, lib, base, lid_19b, meta)
        res["M_S19b_lid_usb_boot_too_narrow_v5_replay"] = (not r19b["S19"])

        # ---- S20 变异（ECR-008 顶盖 USB 盲坑）：每条钉住【具体】失效项，证明判据不是恒真 ----
        lp19 = br19.get("lid_pocket")
        if lp19:
            # M_S20a 盲坑挖得不够深（坑顶降到连接器本体顶以下 0.3）→ 本体包络撞顶盖 → (a) conn_hit > 0
            lid_20a = lid.fuse(_box(lp19["x"][0], lp19["y"][0], lp19["x"][1], lp19["y"][1],
                                     lp19["conn_top_case"] - 0.3, lp19["z_top_case"])).removeSplitter()
            r20a, _ = _selfcheck(p, lib, base, lid_20a, meta)
            res["M_S20a_pocket_too_shallow"] = (not r20a["S20"]) and r20a["_S20"]["conn_hit_should_0"] > 0
            # M_S20b 盲坑挖穿顶面（把顶面那层切掉）→ 剩余顶厚 0 → (c) 触发
            lid_20b = lid.cut(_box(lp19["x"][0], lp19["y"][0], lp19["x"][1], lp19["y"][1],
                                   lp19["z_top_case"] - 0.01, ztop19 + 1)).removeSplitter()
            r20b, _ = _selfcheck(p, lib, base, lid_20b, meta)
            res["M_S20b_pocket_through_roof"] = (not r20b["S20"]) and r20b["_S20"]["roof_thickness_measured"] < p["outer"]["min_feature"]
            # M_S20c 贯通段被盲坑顶封住（把贯通段顶面那层补回来）→ (d) thru > 0，护套插不进
            #   料只补在贯通段内（y 从 lp.y[1] 起），不伸进盲坑段，否则会误触发 (a) 本体包络
            lid_20c = lid.fuse(_box(br19["x"][0], lp19["y"][1], br19["x"][1], W19, ztop19 - 1.0, ztop19)).removeSplitter()
            r20c, _ = _selfcheck(p, lib, base, lid_20c, meta)
            res["M_S20c_thru_section_sealed"] = (not r20c["S20"]) and r20c["_S20"]["thru_section_should_0"] > 0

    # ---- S21 变异（v8 屏窗倒角 + 托钩）----
    lch21 = (p.get("lcd") or {}).get("chamfer")
    lhk21 = (p.get("lcd") or {}).get("hooks")
    if lch21 and lhk21:
        lw21 = p["lcd"]["window"]
        wx21, wy21 = lw21[0] + ox, lw21[1] + oy
        wx1_21, wy1_21 = lw21[2] + ox, lw21[3] + oy
        e21 = float(lch21["expand"])
        ztop21 = Hb + rd + p["plate"]["ledge"]
        # M_S21a 倒角被填平（倒角环带补实心 → 顶面开口缩回直壁窗口）→ (a) band 带在顶面处无料/顶开口外角点有料 → S21 必触发
        #   做法: 把倒角区上方的顶面开口补回——补一个「窗口+expand」的盒到 ztop，与模型并成无倒角直壁
        lid_21a = lid.fuse(_box(wx21 - e21, wy21 - e21, wx1_21 + e21, wy1_21 + e21,
                                ztop21 - float(lch21["z_to"]) + float(lch21["z_from"]), ztop21)).removeSplitter()
        r21a, _ = _selfcheck(p, lib, base, lid_21a, meta)
        res["M_S21a_chamfer_filled"] = (not r21a["S21"])
        # M_S21b 托钩被砍（4 钩全切掉）→ (b) hooks missing → S21 必触发
        s21, inw21, pro21 = float(lhk21["size_xy"]), float(lhk21["inset_wall"]), float(lhk21["protrude"])
        hz0_21, hz1_21 = float(lhk21["z_bot"]), float(lhk21["z_top"])
        cut_tools = []
        for cx_, cy_, dx_, dy_ in [(wx21, wy21, 1, 1), (wx21, wy1_21, 1, -1), (wx1_21, wy21, -1, 1), (wx1_21, wy1_21, -1, -1)]:
            hx0 = cx_ + dx_ * inw21
            hy0 = cy_ + dy_ * inw21
            hx1 = cx_ + dx_ * (inw21 + pro21)
            hy1 = cy_ + dy_ * s21
            cut_tools.append(_box(min(hx0, hx1) - 0.05, min(hy0, hy1) - 0.05, max(hx0, hx1) + 0.05, max(hy0, hy1) + 0.05,
                                   hz0_21 - 0.02, hz1_21 + 0.02))
        lid_21b = lid.cut(lib["fuse_all"](cut_tools)).removeSplitter()
        r21b, _ = _selfcheck(p, lib, base, lid_21b, meta)
        res["M_S21b_hooks_removed"] = (not r21b["S21"])
    return res, all(res.values())


def _export_headless(doc, parts, out_dir, prefix, lib):
    """无 GUI 环境（freecadcmd）导出全套制造与 CAD 文件（STL/STEP/3MF/FCStd），与 enclosure_lib.export_all 等价。"""
    import Import
    import Mesh

    os.makedirs(out_dir, exist_ok=True)
    objs, files = [], []
    for name, o in parts:
        shp = o.Shape if hasattr(o, "Shape") else o
        objs.append(o)
        stl = os.path.join(out_dir, name + ".stl")
        lib["mesh_adaptive"](shp).write(stl)
        files.append(stl)
    doc.recompute()
    step_p = os.path.join(out_dir, prefix + "_Enclosure.step")
    Import.export(objs, step_p); files.append(step_p)
    mf_p = os.path.join(out_dir, prefix + "_Enclosure.3mf")
    Mesh.export(objs, mf_p); files.append(mf_p)
    fc_p = os.path.join(out_dir, prefix + "_Enclosure.FCStd")
    doc.saveAs(fc_p); files.append(fc_p)
    return files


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
