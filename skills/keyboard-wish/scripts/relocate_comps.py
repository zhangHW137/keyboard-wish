#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按 pcb_layout.py 的规划把「原始焊盘读数」离线变换成新布局下的焊盘坐标，供 pcb_route.py 做布线预检。

为什么要有它（教训）：
  改布局 → 写 EDA → read_pcb → 布线预检，一轮要几分钟且会动真实工程；
  布局是否合理要看布线能不能通，所以需要「不碰 EDA 就知道这块布局能不能布」。
  本脚本只做刚体变换（平移 + 绕原点旋转 + 器件自身旋转），不碰 EDA。

用法：
  python relocate_comps.py --comps pcb_comps.json --place pcb_place.json --out pcb_comps_relocated.json
输入 pcb_comps.json 必须是 read_pcb.py 的输出（每颗带 x/y/rot/pads[]，pads 为绝对 mil）。
输出与 read_pcb.py 同结构，可直接喂 pcb_route.py --comps。
限制：器件 rot 只认 0/90/180/270（本项目全部如此）。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path


def rot_pt(x, y, deg):
    r = math.radians(deg)
    return x * math.cos(r) - y * math.sin(r), x * math.sin(r) + y * math.cos(r)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--comps", required=True, help="read_pcb.py 输出（布局前原始读数）")
    ap.add_argument("--place", required=True, help="pcb_layout.py 输出")
    ap.add_argument("--out", required=True)
    ns = ap.parse_args(argv)
    comps = json.loads(Path(ns.comps).read_text(encoding="utf-8"))
    place = json.loads(Path(ns.place).read_text(encoding="utf-8"))
    place = place.get("place", place)
    out, missing = [], []
    for c in comps:
        d = c["d"]
        if d not in place:
            missing.append(d)
            continue
        tgt = place[d]
        drot = tgt["rot"] - c.get("rot", 0)
        nc = dict(c)
        nc["x"], nc["y"], nc["rot"] = tgt["x"], tgt["y"], tgt["rot"]
        pads = []
        for p in c["pads"]:
            # 焊盘相对器件中心 → 随器件旋转 → 加新中心
            rx, ry = rot_pt(p["x"] - c["x"], p["y"] - c["y"], drot)
            q = dict(p)
            q["x"], q["y"] = tgt["x"] + rx, tgt["y"] + ry
            pad = p.get("pad")
            if pad and pad[0] == "POLYGON":
                pts = []
                it = iter(pad[1])
                for v in it:
                    if isinstance(v, (int, float)):
                        v2 = next(it)
                        px, py = rot_pt(v - c["x"], v2 - c["y"], drot)
                        pts += [tgt["x"] + px, tgt["y"] + py]
                    else:
                        pts.append(v)
                q["pad"] = ["POLYGON", pts]
            elif pad and pad[0] in ("RECT", "OVAL") and drot % 180 == 90:
                q["pad"] = [pad[0], pad[2], pad[1]] + list(pad[3:])
            pads.append(q)
        nc["pads"] = pads
        out.append(nc)
    Path(ns.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"变换 {len(out)} 颗 → {ns.out}" + (f"；未规划位置：{missing}" if missing else ""))
    return 0 if not missing else 1


if __name__ == "__main__":
    sys.exit(main())
