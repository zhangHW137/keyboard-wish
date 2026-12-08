#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""外壳与 PCB 的独立干涉核对（在 FreeCAD execute_code 里跑）。

为什么独立于 build：enclosure_build 的 S1–S12 用的「板」是我自己按 plan 拼的盒（pcb_box_seated），
板长宽高、板底 z 都来自同一份数据链——代数自洽 ≠ 几何正确（12-07 教训）。
本脚本的板 = 用户从嘉立创 EDA 导出的 PCB 3D STEP（含全部器件实体），壳 = 导出的壳体 STEP，
两者只靠「板坐实在板托上」这一条装配关系对齐，其余全是布尔结果。

用法（FreeCAD execute_code）：
    lib = r"...\\enclosure_verify_step.py"
    with open(lib, encoding="utf-8") as f: exec(compile(f.read(), lib, "exec"))
    r = verify(pcb_step, case_step, plan_json, out_dir)

对齐：PCB STEP 坐标系 = 板左下角原点、板顶 z=0（嘉立创导出约定）；壳体坐标 = 外壳左下角底面。
      平移 = (pcb_origin.x, pcb_origin.y, 板托顶) ；板托顶 = plan.z.eda_to_case + plan.z.pcb_bottom − fit。
      这三个数是「装配关系」，不是板的几何——板的几何（含器件）全部来自 STEP。
"""
import json
import os

import FreeCAD as App
import Part

V = App.Vector


def _load_step(path):
    shape = Part.Shape()
    shape.read(path)
    return shape


def _solid_boxes(shape):
    """每个 Solid 的 (bbox, volume)。STEP 可能是多 Solid 复合。"""
    out = []
    for s in shape.Solids:
        b = s.BoundBox
        out.append(([round(b.XMin, 3), round(b.YMin, 3), round(b.ZMin, 3), round(b.XMax, 3), round(b.YMax, 3), round(b.ZMax, 3)],
                    round(s.Volume, 3)))
    return out


def verify(pcb_step, case_step, plan_path, out_dir):
    with open(plan_path, encoding="utf-8") as f:
        p = json.load(f)
    os.makedirs(out_dir, exist_ok=True)
    lines = []

    def say(s):
        print(s); lines.append(s)

    pcb_raw = _load_step(pcb_step)
    case = _load_step(case_step)
    say("PCB STEP solids=%d  case STEP solids=%d" % (len(pcb_raw.Solids), len(case.Solids)))

    # ---- 1. 从 STEP 自身读板的几何（不信 plan） ----
    bb_all = pcb_raw.BoundBox
    say("PCB STEP bbox (raw): x[%.3f, %.3f] y[%.3f, %.3f] z[%.3f, %.3f]" % (
        bb_all.XMin, bb_all.XMax, bb_all.YMin, bb_all.YMax, bb_all.ZMin, bb_all.ZMax))
    # 板本体 = 体积最大的 solid（器件都比板小）
    sols = sorted(pcb_raw.Solids, key=lambda s: -s.Volume)
    board_body = sols[0]
    bb = board_body.BoundBox
    bw, bh, bt = bb.XLength, bb.YLength, bb.ZLength
    say("board body (largest solid): %.3f×%.3f×%.3f  vol=%.1f  bbox z[%.3f, %.3f]" % (bw, bh, bt, board_body.Volume, bb.ZMin, bb.ZMax))
    # 与 plan 登记的板框/板厚比。板框容差 0.05（嘉立创导出的板边有倒角，包围盒内缩 ~0.025）；
    # 板厚比 thickness_total（实测总厚含阻焊），不是板基——【12-08】首版拿 1.694 比 1.6 报假 FAIL
    pw, ph = p["board"]["size"]; pt = p["board"].get("thickness_total") or p["board"]["thickness"]
    say("plan board: %.3f×%.3f×%.3f (thickness_total)" % (pw, ph, pt))
    size_ok = abs(bw - pw) < 0.05 and abs(bh - ph) < 0.05 and abs(bt - pt) < 0.02
    say("V1 板框/板厚 STEP vs plan 一致：%s  (diff x %.3f y %.3f t %.3f)" % (
        "是" if size_ok else "否 ←←← 查 plan 输入版本", bw - pw, bh - ph, bt - pt))
    # 板原点 = 板本体包围盒左下角、板顶 z（嘉立创导出：板顶 0、板体 z<0）
    origin = V(bb.XMin, bb.YMin, bb.ZMax)
    say("PCB origin (board-body bbox min-xy, zmax) = (%.3f, %.3f, %.3f)" % (origin.x, origin.y, origin.z))

    # ---- 2. 装配平移：板左下角 → pcb_origin；板底(zmin of body) → 板托顶 ----
    ox, oy = p["outer"]["pcb_origin"]
    z0 = p["z"]["eda_to_case"]
    fit = p["outer"]["pcb_fit"]
    seated_bottom = z0 + p["z"]["pcb_bottom"] - fit          # 板托顶 = 坐实后的板底（外壳 z）
    # STEP 里板本体 z 范围 [bb.ZMin, bb.ZMax]，板底 = bb.ZMin
    tx, ty, tz = ox - origin.x, oy - origin.y, seated_bottom - bb.ZMin
    say("seat translate = (%.3f, %.3f, %.3f)   board bottom (seated) z=%.3f  top z=%.3f" % (tx, ty, tz, seated_bottom, seated_bottom + bt))
    pcb = pcb_raw.copy(); pcb.translate(V(tx, ty, tz))

    # ---- 3. 壳体拆成底壳/顶盖：按 z 分。底壳 = z ≤ base_height；顶盖 = 其余 ----
    Hb = p["z"]["base_height"]
    cz0 = (p.get("clamps") or {}).get("z", {}).get("bottom_case", Hb)   # v1 无压条 → 用壁顶
    base_solids = [s for s in case.Solids if s.BoundBox.ZMin < Hb - 0.01 and s.BoundBox.ZMax <= Hb + 0.01]
    lid_solids = [s for s in case.Solids if s.BoundBox.ZMin >= cz0 - 0.01]
    # 【12-08 v4】壳与 plan 不对应时（如拿 v3 壳套 v4 plan）切分会得到空列表 → 以明确 FAIL 返回，不让 IndexError 掩盖原因
    if not base_solids or not lid_solids:
        say("VERIFY FAIL：壳体按 plan.z.base_height=%.3f 切不出底壳/顶盖（base %d / lid %d）——壳 STEP 与 plan 不对应"
            % (Hb, len(base_solids), len(lid_solids)))
        res = {"ok": False, "why": "case_plan_mismatch", "lines": lines, "pcb_step": pcb_step, "case_step": case_step,
               "plan": plan_path, "base_solids": len(base_solids), "lid_solids": len(lid_solids), "plan_base_height": Hb}
        # 【12-08 v4】FAIL 分支同样落盘——对照组的证据不能只在终端里（首版只 return 不写文件，对照 A/B 目录是空的）
        with open(os.path.join(out_dir, "verify_step.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=1)
        with open(os.path.join(out_dir, "verify_step.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        return res
    base = Part.makeCompound(base_solids) if len(base_solids) > 1 else base_solids[0]
    lid = Part.makeCompound(lid_solids) if len(lid_solids) > 1 else lid_solids[0]
    say("case split: base solids=%d (z≤%.1f)  lid solids=%d (zmin≥%.1f)  other=%d" % (
        len(base_solids), Hb, len(lid_solids), cz0, len(case.Solids) - len(base_solids) - len(lid_solids)))

    # ---- 4. 布尔 ----
    res = {}
    ib = base.common(pcb); il = lid.common(pcb)
    res["base_x_pcb_mm3"] = round(ib.Volume, 4)
    res["lid_x_pcb_mm3"] = round(il.Volume, 4)
    res["base_x_pcb_solids"] = len(ib.Solids)
    res["lid_x_pcb_solids"] = len(il.Solids)
    say("底壳 ∩ PCB 裸板(STEP) = %.4f mm³ (%d solids)" % (res["base_x_pcb_mm3"], res["base_x_pcb_solids"]))
    say("顶盖 ∩ PCB 裸板(STEP) = %.4f mm³ (%d solids)" % (res["lid_x_pcb_mm3"], res["lid_x_pcb_solids"]))
    if ib.Volume > 0:
        for s in ib.Solids[:10]:
            b = s.BoundBox
            say("   base∩pcb piece vol=%.3f  at x[%.2f,%.2f] y[%.2f,%.2f] z[%.2f,%.2f]" % (
                s.Volume, b.XMin, b.XMax, b.YMin, b.YMax, b.ZMin, b.ZMax))
    if il.Volume > 0:
        for s in il.Solids[:10]:
            b = s.BoundBox
            say("   lid∩pcb piece vol=%.3f  at x[%.2f,%.2f] y[%.2f,%.2f] z[%.2f,%.2f]" % (
                s.Volume, b.XMin, b.XMax, b.YMin, b.YMax, b.ZMin, b.ZMax))

    # ---- 5. 逐柱：Ø boss_od 圆柱 ∩ 板本体盒（板本体 = 从 STEP 读的 bbox，不是 plan） ----
    sc = p["mount"]["screw"]
    fl = p["z"]["case_floor_t"]
    board_box = Part.makeBox(bw, bh, bt, V(ox, oy, seated_bottom))
    per_boss = []
    for i, s in enumerate(p["mount"]["screws"]):
        cyl = Part.makeCylinder(sc["boss_od"] / 2, Hb - fl, V(s["x"], s["y"], fl))
        v = round(cyl.common(board_box).Volume, 4)
        per_boss.append([i, [s["x"], s["y"]], v])
    res["boss_x_boardbox"] = per_boss
    res["boss_hits"] = [b for b in per_boss if b[2] > 0]
    say("5 柱 Ø%.1f ∩ 板本体盒：%s" % (sc["boss_od"], ["#%d %.3f" % (b[0], b[2]) for b in per_boss]))

    # ---- 6. 压条：底面到坐实板顶的间隙（用 STEP 板顶 z 量，不用 plan 的 gap）----
    # 【范围说明】用户导出的 STEP 只有裸板（1 个 solid、无器件），所以这里核对的是「壳 ∩ 板本体」与「柱 ∩ 板本体」；
    # 板上/板下器件的干涉由规划层 top_obstacles 禁区 + 建模层 S12 守，不在本脚本
    top_z = seated_bottom + bt
    bars = []
    for it in (p.get("clamps") or {}).get("items") or []:
        r_ = it["rect_case"]
        # 压条底 = 壳体 lid 在压条投影内的最低点
        col = lid.common(Part.makeBox(r_[2] - r_[0], r_[3] - r_[1], 10, V(r_[0], r_[1], cz0 - 2)))
        zmin = col.BoundBox.ZMin if col.Volume > 0 else None
        # 板顶在压条投影内的最高点
        pcol = pcb.common(Part.makeBox(r_[2] - r_[0], r_[3] - r_[1], 10, V(r_[0], r_[1], top_z - 1)))
        zp = pcol.BoundBox.ZMax if pcol.Volume > 0 else None
        bars.append({"edge": it["edge"], "bar_bottom_z": round(zmin, 3) if zmin is not None else None,
                     "pcb_top_z_under_bar": round(zp, 3) if zp is not None else None,
                     "gap_mm": round(zmin - zp, 3) if (zmin is not None and zp is not None) else None})
    res["bars"] = bars
    res["n_bars"] = len(bars)
    for b in bars:
        say("压条 %s: 底 z=%s  板顶 z=%s  间隙=%s" % (b["edge"], b["bar_bottom_z"], b["pcb_top_z_under_bar"], b["gap_mm"]))
    if not bars:
        say("压条：0 条（plan 无 clamps —— v1 形态：板只被托住没被压住）")

    # ---- 6b. 底壳单独框住板（V8；用户 2026-12-08：『底壳固定、上壳压板』）。【不信 plan 的挡块位置】----
    # 做法：沿板四边各取一条「贴板缝外侧」的探针带（离板边 fit … fit+0.1，z = 坐实板厚范围），按 0.5 步长扫，
    #       底壳在每步有没有料 → 有料段总长 / 最长有料段。板要被框住：左、右、后各至少 1 段 ≥ min_len 且总长 ≥ 阈值；前边 = 前内壁（留边 = fit）。
    #       v1/v2 壳：那里只有 1.0 深卡槽的槽底（z 在板底以下）→ 板厚层无料 → 必须 FAIL。
    #       探针带 z 用 STEP 板本体实测 z 范围内缩 0.1，x/y 用 STEP 板本体 bbox 外扩 fit —— 全部从 STEP 读，不用 plan.stops
    step = 0.5
    band_w = 0.1
    z_lo, z_hi = seated_bottom + 0.1, seated_bottom + bt - 0.1
    def scan(axis, fixed_lo, fixed_hi, start, end, outward):
        """axis: 'x' 扫 x（前后边）或 'y' 扫 y（左右边）。fixed_*: 探针带在垂直方向的 [lo,hi]。返回 (有料段列表, 总长)。"""
        hits, cur, s_ = [], None, start
        t = start
        while t <= end + 1e-9:
            if axis == "x":
                box = Part.makeBox(step, fixed_hi - fixed_lo, z_hi - z_lo, V(t, fixed_lo, z_lo))
            else:
                box = Part.makeBox(fixed_hi - fixed_lo, step, z_hi - z_lo, V(fixed_lo, t, z_lo))
            has = base.common(box).Volume > 1e-6
            if has and cur is None:
                cur = t
            if (not has) and cur is not None:
                hits.append((round(cur, 2), round(t, 2))); cur = None
            t += step
        if cur is not None:
            hits.append((round(cur, 2), round(t, 2)))
        return hits, round(sum(b - a for a, b in hits), 3)
    bx0, by0, bx1, by1 = ox, oy, ox + bw, oy + bh
    edges = {}
    edges["left"] = scan("y", bx0 - fit - band_w, bx0 - fit, by0, by1, -1)
    edges["right"] = scan("y", bx1 + fit, bx1 + fit + band_w, by0, by1, +1)
    edges["back"] = scan("x", by1 + fit, by1 + fit + band_w, bx0, bx1, +1)
    edges["front"] = scan("x", by0 - fit - band_w, by0 - fit, bx0, bx1, -1)
    min_len = 8.0
    res["side_stops_STEP"] = {e: {"runs": v[0], "total": v[1], "longest": round(max((b - a for a, b in v[0]), default=0), 2)} for e, v in edges.items()}
    for e, v in res["side_stops_STEP"].items():
        say("侧挡 %-5s 贴板缝探针带内有料段 %s  总长 %.1f  最长 %.1f" % (e, v["runs"], v["total"], v["longest"]))
    framed = all(res["side_stops_STEP"][e]["longest"] >= min_len for e in ("left", "right", "back", "front"))
    res["framed_by_base_alone"] = framed
    say("V8 底壳单独框住板（左/右/后/前 各有 ≥%.0f 长贴板挡块）：%s" % (min_len, "是" if framed else "否 ←←← 板能平移（v1/v2 形态：只托不框）"))

    # ---- 7. 判定 ----
    res["ok"] = (size_ok and res["base_x_pcb_mm3"] == 0 and res["lid_x_pcb_mm3"] == 0 and not res["boss_hits"]
                 and res["n_bars"] >= 2
                 and all(b["gap_mm"] is not None and b["gap_mm"] >= 0.1 for b in bars)
                 and framed)
    why = []
    if not size_ok: why.append("V1 板框/板厚")
    if res["base_x_pcb_mm3"]: why.append("底壳∩板 %.3f mm³" % res["base_x_pcb_mm3"])
    if res["lid_x_pcb_mm3"]: why.append("顶盖∩板 %.3f mm³" % res["lid_x_pcb_mm3"])
    if res["boss_hits"]: why.append("柱穿板 %s" % [b[0] for b in res["boss_hits"]])
    if res["n_bars"] < 2: why.append("压条 %d 条 < 2" % res["n_bars"])
    if any(b["gap_mm"] is None or b["gap_mm"] < 0.1 for b in bars): why.append("压条间隙不足")
    if not framed: why.append("V8 底壳没框住板 %s" % {e: v["longest"] for e, v in res["side_stops_STEP"].items()})

    say("VERIFY %s" % ("PASS" if res["ok"] else "FAIL"))
    if why: say("FAIL 原因：" + "；".join(why))
    res["pcb_step"] = pcb_step; res["case_step"] = case_step; res["plan"] = plan_path
    res["lines"] = lines
    with open(os.path.join(out_dir, "verify_step.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    with open(os.path.join(out_dir, "verify_step.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return res
