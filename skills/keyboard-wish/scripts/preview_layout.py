#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 pcb_layout.py 的规划画成 SVG 预览图（不依赖 EDA 会话、不依赖第三方库）。

为什么要这一步（规则：「返回值说成功 ≠ 真成功，要看图」）：
  布局 v3 的 4 个硬伤（轴体超框 / USB 朝内 / 二极管压轴体 / 阻容挤）断言全过，
  用户一眼从渲染图看出——断言只能证明「写了的规则」，图能暴露「没写的」。
  这个脚本把规划 JSON 画成 SVG：轴体真实障碍（焊盘 + 铜圆）画黑、二极管画红、
  天线净空画橙虚线，带 mm 刻度。布局改完先看这张图，再写进 EDA。

用法：
  python preview_layout.py --place pcb_place.json --out layout.svg [--png layout.png]
  --png 需要 Edge（headless --screenshot），没有就只出 SVG。
退出码：0 成功；2 输入错误。
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

MIL = 0.0254
COLOR = {"switch": "#999999", "diode": "#e04040", "passive": "#30c090", "lcd": "#3080ff",
         "mcu": "#ff9020", "connector": "#c060ff"}
EDGE_CANDIDATES = [
    "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
]


def render_svg(plan: dict, scale: int = 8, zoom=None, comps=None) -> str:
    pl = plan["place"]
    W, H = [v * MIL for v in plan["board_mil"]]
    pad_top = 10.0                       # 板顶上方留给 J1 伸出量
    zx0, zy0 = (0.0, -4.0) if not zoom else (zoom[0], zoom[1])      # zoom=[x0,y0,x1,y1] mm：只画这个窗口
    X = lambda x: (x - zx0) * scale
    Y = lambda y: (H + pad_top - y) * scale if not zoom else (zoom[3] - y) * scale
    vw = (W + 8) if not zoom else (zoom[2] - zoom[0])
    vh = (H + pad_top + 8) if not zoom else (zoom[3] - zoom[1])
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{vw * scale}" height="{vh * scale}" font-family="sans-serif">',
         f'<rect width="100%" height="100%" fill="#111"/>',
         f'<rect x="{X(0)}" y="{Y(H)}" width="{W * scale}" height="{H * scale}" fill="#0a2a0a" stroke="#d020f0" stroke-width="2"/>']
    for d, v in sorted(pl.items()):
        b = [x * MIL for x in v["bbox_mil"]]
        k = v["kind"]
        o.append(f'<rect x="{X(b[0]):.1f}" y="{Y(b[3]):.1f}" width="{(b[2] - b[0]) * scale:.1f}" '
                 f'height="{(b[3] - b[1]) * scale:.1f}" fill="{COLOR.get(k, "#fff")}" '
                 f'fill-opacity="{0.18 if k == "switch" else 0.75}" stroke="#fff" stroke-width="0.6"/>')
        if k == "switch":
            for (cx, cy, r) in v.get("obstacles_mil", []):
                o.append(f'<circle cx="{X(cx * MIL):.1f}" cy="{Y(cy * MIL):.1f}" r="{r * MIL * scale:.1f}" fill="#000"/>')
            # NPTH（中心孔 Ø4.0 + 两固定脚 Ø1.7）：画成红边空心圈。教训：v4 预览没画孔，「本体全在板内」看了图却漏掉中心孔超板顶。
            for (cx, cy, drill) in v.get("npth_mil", []):
                o.append(f'<circle cx="{X(cx * MIL):.1f}" cy="{Y(cy * MIL):.1f}" r="{drill / 2 * scale:.1f}" fill="none" stroke="#ff4040" stroke-width="1.2"/>')
            o.append(f'<text x="{X(v["axis_mil"][0] * MIL):.1f}" y="{Y(v["axis_mil"][1] * MIL) + 4:.1f}" '
                     f'font-size="11" fill="#ff0" text-anchor="middle">+</text>')
        else:
            o.append(f'<text x="{X((b[0] + b[2]) / 2):.1f}" y="{Y((b[1] + b[3]) / 2) + 3:.1f}" '
                     f'font-size="{6 if k == "diode" else 9}" fill="#fff" text-anchor="middle">{d}</text>')
    n_diff = 0
    if comps:
        # 「规划 vs EDA 实际」叠加：青色 = read_pcb 回读的实际状态（器件原点 ×、焊盘实心方块、NPTH 红叉），与规划错位一眼可见。
        # 用途：封装修正/导入变更后确认 PCB 上真摆对了；headless 会话截图不重绘时，这是唯一可信的「看图」。
        for c in comps:
            d = c["d"]
            if d not in pl:
                continue
            v = pl[d]
            o.append(f'<line x1="{X(c["x"] * MIL) - 5:.1f}" y1="{Y(c["y"] * MIL) - 5:.1f}" x2="{X(c["x"] * MIL) + 5:.1f}" y2="{Y(c["y"] * MIL) + 5:.1f}" stroke="#40f0f0" stroke-width="1.2"/>')
            o.append(f'<line x1="{X(c["x"] * MIL) - 5:.1f}" y1="{Y(c["y"] * MIL) + 5:.1f}" x2="{X(c["x"] * MIL) + 5:.1f}" y2="{Y(c["y"] * MIL) - 5:.1f}" stroke="#40f0f0" stroke-width="1.2"/>')
            for p in c.get("pads", []):
                is_npth = (p.get("met") is False) and not (p.get("n") or "")
                if is_npth:
                    hd = (p.get("hole") or [None, 0])[1] * MIL
                    o.append(f'<circle cx="{X(p["x"] * MIL):.1f}" cy="{Y(p["y"] * MIL):.1f}" r="{hd / 2 * scale:.1f}" fill="none" stroke="#40f0f0" stroke-width="1.0"/>')
                else:
                    o.append(f'<rect x="{X(p["x"] * MIL) - 2:.1f}" y="{Y(p["y"] * MIL) - 2:.1f}" width="4" height="4" fill="#40f0f0"/>')
            if abs(c["x"] - v["x"]) > 1 or abs(c["y"] - v["y"]) > 1 or abs((c["rot"] - v["rot"]) % 360) > 0.01:
                n_diff += 1
                o.append(f'<text x="{X(c["x"] * MIL):.1f}" y="{Y(c["y"] * MIL) - 7:.1f}" font-size="9" fill="#ff0" text-anchor="middle">⚠{d}</text>')
    for c in plan.get("cutouts_mil", []):          # 板框切割区（天线净空）：画成背景色 + 红虚线
        c = [v * MIL for v in c]
        o.append(f'<rect x="{X(c[0]):.1f}" y="{Y(c[3]):.1f}" width="{(c[2] - c[0]) * scale:.1f}" '
                 f'height="{(c[3] - c[1]) * scale:.1f}" fill="#111" stroke="#ff3030" stroke-width="1.5" stroke-dasharray="5,4"/>')
        o.append(f'<text x="{X((c[0] + c[2]) / 2):.1f}" y="{Y(c[1]) - 5:.1f}" font-size="11" fill="#ff6060" text-anchor="middle">切割区(天线净空)</text>')
    k = plan.get("antenna_keepout_mil")
    if k:
        k = [v * MIL for v in k]
        o.append(f'<rect x="{X(k[0]):.1f}" y="{Y(k[3]):.1f}" width="{(k[2] - k[0]) * scale:.1f}" '
                 f'height="{(k[3] - k[1]) * scale:.1f}" fill="none" stroke="orange" stroke-width="2" stroke-dasharray="6,4"/>')
    for x in (range(0, int(W) + 1, 20) if not zoom else []):
        o.append(f'<text x="{X(x)}" y="{(H + pad_top + 2) * scale}" font-size="11" fill="#ccc" text-anchor="middle">{x}</text>')
    for y in (range(0, int(H) + 1, 20) if not zoom else []):
        o.append(f'<text x="{X(0) - 14}" y="{Y(y) + 4}" font-size="11" fill="#ccc" text-anchor="end">{y}</text>')
    o.append(f'<text x="10" y="18" font-size="14" fill="#fff">pcb_layout {W}×{H} mm  '
             f'黑=轴体真实障碍(焊盘+铜圆)  红=二极管  橙虚线=天线段  红虚线=板框切割区  单位 mm  issues={len(plan.get("issues", []))}'
             + (f'  青=EDA 回读实际(器件 ×/焊盘 ▪/NPTH ○)  ⚠=与规划错位 {n_diff} 颗' if comps else '') + '</text>')
    o.append("</svg>")
    return "\n".join(o)


def svg_to_png(svg: Path, png: Path, width: int, height: int) -> bool:
    edge = next((p for p in EDGE_CANDIDATES if Path(p).exists()), None)
    if not edge:
        return False
    url = "file:///" + str(svg.resolve()).replace("\\", "/")
    subprocess.run([edge, "--headless", "--disable-gpu", "--hide-scrollbars", f"--window-size={width},{height}",
                    f"--screenshot={png}", url], capture_output=True, timeout=60)
    return png.exists()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--place", required=True, help="pcb_layout.py 输出")
    ap.add_argument("--out", required=True, help="输出 .svg")
    ap.add_argument("--png", default=None, help="可选：同时输出 .png（需 Edge）")
    ap.add_argument("--scale", type=int, default=8)
    ap.add_argument("--zoom", default=None, help="x0,y0,x1,y1（mm）：只画这个窗口，便于看单个轴体")
    ap.add_argument("--comps", default=None, help="read_pcb.py 输出：叠加 EDA 实际回读（规划 vs 实际）")
    ns = ap.parse_args(argv)
    plan = __import__("json").loads(Path(ns.place).read_text(encoding="utf-8"))
    comps = __import__("json").loads(Path(ns.comps).read_text(encoding="utf-8")) if ns.comps else None
    zoom = [float(v) for v in ns.zoom.split(",")] if ns.zoom else None
    Path(ns.out).write_text(render_svg(plan, ns.scale, zoom, comps), encoding="utf-8")
    print(f"SVG → {ns.out}")
    if ns.png:
        W, H = [v * MIL for v in plan["board_mil"]]
        if zoom:
            W, H = zoom[2] - zoom[0], zoom[3] - zoom[1] + 10
        ok = svg_to_png(Path(ns.out), Path(ns.png), int((W + 8) * ns.scale), int((H + 18) * ns.scale))
        print(("PNG → " + ns.png) if ok else "[warn] 未找到 Edge，未生成 PNG")
    return 0


if __name__ == "__main__":
    sys.exit(main())
