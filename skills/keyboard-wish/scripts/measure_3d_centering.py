#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""量 3D 正俯视截图里「器件是否对准它的物理基准点」（键轴 → 轴心）。像素层验收，独立于 fix_3d_model_offset.py --verify。

为什么要有它（2026-12-07 三次教训）：
  1. `--verify` 只证明「Transform 的值 = 我给的」，**分不清方向反的错值**（变异 M2）。几何对不对只有图能证。
  2. 人眼看图会骗：跨相机目测三次结论互相矛盾；只认同会话、同相机、只改一个变量的图。
  3. 自动找框连败三次（阈值把邻居键白框 / 轴体高光 / 丝印文字都算进来）→ 本脚本不用阈值搜框，
     改用「沿过 target 的两条扫描线做 run-length，取**离中心最近**的 B-W-B 段」定白框四边，再把每段打出来供人核。
  4. 探针落点选错会得到恒真结论：±6 mm 探针落在轴体上（轴体几乎填满白框）；上方 9 mm 落在板外黑背景。
     判别探针必须放在「白框外、但旧偏移模型会覆盖到」的位置，并且要有能失败的对照（剖面 0–4 mm = X、5–10 mm = B）。

用法（先 shot_3d.py 出图，target 必须是真实轴心，坐标从 read_pcb.py + mx_axis.py 来，不要手抄）：
  python shot_3d.py --project <.eprj3> --out sw.png --target <axis_x_mil> <axis_y_mil> --mode top --scale 0.5
  python measure_3d_centering.py --image sw.png --box-mm 15.63 [--offset-x-mm 1.27 --offset-y-mm -7.62] --out m.json
    --box-mm        白框（丝印框）边长，作为比例尺。MX 轴封装丝印框 = 15.63 mm
    --offset-*-mm   （可选）若旧的错误偏移仍在，模型相对轴心的偏移量（EDA 坐标，y 向上）。给了就加判别探针
退出码：0 全部通过；1 有不通过；2 读图失败。
注意：画面中心 (W//2, H//2) 就是 target（正俯视正交下 target 落画面中心）。白框不是正方形（宽高比≠1±0.01）→ 直接判失败，
  多半是 --target 给错或相机没生效（shot_3d.py 已回读相机；先看它打印的 cam）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image

BLUE = np.array([0, 97, 190])     # 板底阻焊蓝（嘉立创默认）
WHITE = np.array([255, 255, 255])
TOL_B, TOL_W = 15, 8


def classify(p):
    if np.abs(p - BLUE).max() <= TOL_B:
        return "B"
    if np.abs(p - WHITE).max() <= TOL_W:
        return "W"
    return "X"


def runs(s):
    out, st = [], 0
    for i in range(1, len(s) + 1):
        if i == len(s) or s[i] != s[st]:
            out.append((st, i - 1, s[st]))
            st = i
    return out


def nearest_box_lines(s, c):
    """沿分类串 s，从中心 c 向两侧各取离中心最近的「白框线」，返回 ((l0,l1),(r0,r1))；找不到为 None。

    白框线的判据（2026-12-07 实测修正）：
      · 段是 W，且**外侧**（背离中心一侧）紧邻板底 B —— 这条把「丝印白框线」与「轴体面板高光 / 邻居键内部白」分开；
      · **内侧**只要求不是 W（留白 B 或器件本体 X 都合法：MX 轴体底部外壳会顶到白框内沿）。
    第一版要求两侧都是 B，列方向下白线内侧是 X（轴体底部），直接找不到框。
    """
    rs = runs(s)
    n = len(s)

    def outer_is_board(st, en, side):
        # 外侧允许隔最多 2 个抗锯齿过渡像素（归为 X）再遇到板底 B
        step = -1 if side < 0 else +1
        i = (st - 1) if side < 0 else (en + 1)
        for _ in range(3):
            if not (0 <= i < n):
                return False
            if s[i] == "B":
                return True
            if s[i] != "X":
                return False
            i += step
        return False

    def inner_not_white(st, en, side):
        i = en + 1 if side < 0 else st - 1
        return 0 <= i < n and s[i] != "W"

    left = right = None
    for st, en, k in rs:
        if k != "W":
            continue
        if en < c and outer_is_board(st, en, -1) and inner_not_white(st, en, -1):
            if left is None or st > left[0]:
                left = (st, en)
        if st > c and outer_is_board(st, en, +1) and inner_not_white(st, en, +1):
            if right is None or st < right[0]:
                right = (st, en)
    return left, right


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--image", required=True)
    ap.add_argument("--box-mm", type=float, required=True, help="白框边长(mm)，作比例尺")
    ap.add_argument("--offset-x-mm", type=float, default=None)
    ap.add_argument("--offset-y-mm", type=float, default=None)
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-center-err-mm", type=float, default=0.2, help="白框中心/轴体中心 偏 target 的上限(mm)")
    ns = ap.parse_args(argv)

    try:
        im = np.asarray(Image.open(ns.image).convert("RGB")).astype(int)
    except Exception as exc:  # noqa: BLE001
        print("[FAIL] 读图失败:", exc, file=sys.stderr)
        return 2
    H, W, _ = im.shape
    cx, cy = W // 2, H // 2
    rs = "".join(classify(p) for p in im[cy])
    cs = "".join(classify(p) for p in im[:, cx])
    (L, R) = nearest_box_lines(rs, cx)
    (T, B) = nearest_box_lines(cs, cy)
    rep = {"image": ns.image, "size": [W, H], "center": [cx, cy], "box_mm": ns.box_mm,
           "scanline_runs": {"row": [(a, b, k) for a, b, k in runs(rs) if b - a + 1 >= 3],
                             "col": [(a, b, k) for a, b, k in runs(cs) if b - a + 1 >= 3]},
           "checks": {}}
    ck = rep["checks"]
    if not (L and R and T and B):
        ck["box_found"] = False
        rep["passed"] = False
        Path(ns.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
        print("白框线未找到：L=%s R=%s T=%s B=%s（看 scanline_runs 核对 --target 是否给了物理基准点）" % (L, R, T, B))
        return 1
    ck["box_found"] = True
    Lo, Ro, To, Bo = L[0], R[1], T[0], B[1]
    bw, bh = Ro - Lo + 1, Bo - To + 1
    rep["box_outer"] = [int(Lo), int(To), int(Ro), int(Bo)]
    rep["box_px"] = [int(bw), int(bh)]
    ck["box_is_square"] = abs(bw / bh - 1.0) <= 0.01
    pxmm = (bw + bh) / 2.0 / ns.box_mm
    rep["px_per_mm"] = round(pxmm, 3)
    # 轴体：白框内沿之内、非蓝非白的 2D bbox
    x0, x1, y0, y1 = L[1] + 1, R[0] - 1, T[1] + 1, B[0] - 1
    sub = im[y0:y1 + 1, x0:x1 + 1]
    body = ~((np.abs(sub - BLUE).max(axis=2) <= TOL_B) | (np.abs(sub - WHITE).max(axis=2) <= TOL_W))
    ys, xs = np.nonzero(body)
    if len(xs) == 0:
        ck["body_found"] = False
        rep["passed"] = False
        Path(ns.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
        print("白框内没找到非蓝非白的轴体像素")
        return 1
    ck["body_found"] = True
    bx0, bx1, by0, by1 = int(xs.min() + x0), int(xs.max() + x0), int(ys.min() + y0), int(ys.max() + y0)
    rep["body_bbox"] = [bx0, by0, bx1, by1]
    rep["body_mm"] = [round((bx1 - bx0 + 1) / pxmm, 2), round((by1 - by0 + 1) / pxmm, 2)]
    box_c = ((Lo + Ro) / 2 - cx, (To + Bo) / 2 - cy)
    body_c = ((bx0 + bx1) / 2 - cx, (by0 + by1) / 2 - cy)
    rep["box_center_minus_target_mm"] = [round(v / pxmm, 3) for v in box_c]
    rep["body_center_minus_target_mm"] = [round(v / pxmm, 3) for v in body_c]
    rep["margin_mm"] = [round((bx0 - L[1]) / pxmm, 2), round((R[0] - bx1) / pxmm, 2),
                        round((by0 - T[1]) / pxmm, 2), round((B[0] - by1) / pxmm, 2)]
    ck["box_center_on_target"] = max(abs(v) for v in box_c) / pxmm <= ns.max_center_err_mm
    ck["body_center_on_target"] = max(abs(v) for v in body_c) / pxmm <= ns.max_center_err_mm
    ck["body_covers_target"] = bool(body[cy - y0, cx - x0]) if (y0 <= cy <= y1 and x0 <= cx <= x1) else False
    # 轴体 2D bbox 不得超出白框外沿（超出说明把邻居键/丝印算进来了，测量本身不可信）。
    # 注意是「外沿」不是「内沿」：MX 轴体底部外壳会顶到白框内沿，留白可接近 0。
    ck["body_inside_box"] = L[0] < bx0 and bx1 < R[1] and T[0] < by0 and by1 < B[1]

    # 判别探针：旧偏移若仍在，模型会从 target 沿 offset 方向盖出去到 半框+|offset|。
    # 探针放在 白框外沿 + 1.5 mm（板底留白区；键距 19.05 → 框外留白 1.71 mm），且必须 ≤ 半框+|offset| − 0.5（仍在旧模型覆盖范围内）。
    # 第一版用 半框+|offset|/2 = 11.6 mm，正好落在丝印白框线/邻居键上（X），探针本身错了——探针落点要看剖面数据定，不要心算。
    if ns.offset_x_mm is not None and ns.offset_y_mm is not None:
        half = ns.box_mm / 2.0
        main = "y" if abs(ns.offset_y_mm) >= abs(ns.offset_x_mm) else "x"
        off = ns.offset_y_mm if main == "y" else ns.offset_x_mm
        dist = half + 1.5
        sgn = (-1 if off > 0 else +1) if main == "y" else (1 if off > 0 else -1)   # 屏幕 y 向下 = EDA -y
        reachable = dist <= half + abs(off) - 0.5
        n = int(round(dist * pxmm))
        px = im[cy + sgn * n, cx] if main == "y" else im[cy, cx + sgn * n]
        cls = classify(px)
        # 剖面（沿主方向，从 0 到 半框+|offset|+1 mm，步长 0.5）：必须有 X（轴体）也有 B（留白），否则探针恒真
        prof = {}
        mm = 0.0
        while mm <= half + abs(off) + 1.0:
            k = int(round(mm * pxmm))
            q = im[cy + sgn * k, cx] if main == "y" else im[cy, cx + sgn * k]
            prof["%.1f" % mm] = classify(q)
            mm += 0.5
        ck["probe_reachable_by_old_offset"] = reachable
        ck["probe_outside_box_is_board"] = cls == "B"
        ck["profile_discriminating"] = ("X" in prof.values()) and ("B" in prof.values())
        rep["discriminating_probe"] = {"direction": main, "dist_mm": round(dist, 2), "rgb": [int(v) for v in px], "class": cls,
                                       "expect": "B", "old_offset_would_cover_upto_mm": round(half + abs(off), 2), "profile": prof}
    rep["passed"] = all(ck.values())
    Path(ns.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print("白框 %dpx=%g mm → %.3f px/mm；框中心偏 target %s mm；轴体中心偏 %s mm；留白 L/R/T/B %s mm" % (
        bw, ns.box_mm, pxmm, rep["box_center_minus_target_mm"], rep["body_center_minus_target_mm"], rep["margin_mm"]))
    print("checks:", json.dumps(ck, ensure_ascii=False))
    print("PASSED" if rep["passed"] else "FAILED")
    return 0 if rep["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
