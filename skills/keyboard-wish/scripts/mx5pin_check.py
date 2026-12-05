#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""核对封装是否满足一颗 5 针 MX 轴的机械要求。

背景（2026-12-05 实测）：立创库里的 MX 轴封装（CHERRY SW-TH_MX1A-11NW、凯华 CPG15xx 系列）
只有 2 个引脚通孔，没有中心定位孔和两根塑料固定脚孔。3 针轴能插，5 针轴插不进去。
用户买的是 5 针轴时，PCB 必须自己补 3 个非金属化孔。

用法：
  python mx5pin_check.py <footprint_json>            # footprint_json 由 eda.lib_Footprint.getGeometry 的返回保存
  python mx5pin_check.py --selftest                  # 用 data/ 里的标准数据自检

退出码：0 封装可用（已有 3 孔）；1 缺孔（需补，脚本会打印要补的孔）；2 调用失败
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data" / "mx_switch_5pin_holes.json"
MIL_PER_MM = 39.37
TOL_MM = 0.15  # 孔位容差


def load_ref():
    return json.loads(DATA.read_text(encoding="utf-8"))


def mil_to_mm(v):
    return v / MIL_PER_MM if isinstance(v, (int, float)) else v


def extract_pads(geom):
    """从 getGeometry 返回里抽出 (x_mm, y_mm, drill_mm, plated)。兼容两种输入：原始 mil 或已是 mm。"""
    pads = []
    for p in geom.get("pads") or []:
        x, y = p.get("x"), p.get("y")
        if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
            continue
        d = p.get("holeDiameter")
        # getGeometry 的 x/y 单位是 mil；若数值明显是 mm（< 50）则视为已换算
        scale = 1.0 if abs(x) < 50 and abs(y) < 50 else MIL_PER_MM
        pads.append({
            "x": x / scale, "y": y / scale,
            "drill": (d / scale) if isinstance(d, (int, float)) else None,
            "plated": bool(p.get("plated")),
            "shape": p.get("shape"), "holeType": p.get("holeType"),
            "padNumber": p.get("padNumber"),
        })
    return pads


def find_hole(pads, ref, tol=TOL_MM):
    for q in pads:
        if abs(q["x"] - ref["x"]) <= tol and abs(q["y"] - ref["y"]) <= tol:
            return q
    return None


def check(geom, ref=None):
    ref = ref or load_ref()
    pads = extract_pads(geom)
    holes = ref["holes_mm"]
    report = {"pads_found": len(pads), "required": {}, "missing": [], "ok": True}
    for name in ("pin2", "center", "fixA", "fixB"):
        h = holes[name]
        hit = find_hole(pads, h)
        need_plated = bool(h.get("plated"))
        status = "absent"
        if hit:
            dia_ok = hit["drill"] is None or abs(hit["drill"] - h["drill"]) <= 0.3
            plate_ok = hit["plated"] == need_plated
            status = "ok" if (dia_ok and plate_ok) else f"mismatch(drill={hit['drill']}, plated={hit['plated']})"
        if status != "ok":
            report["ok"] = False
            if status == "absent":
                report["missing"].append(h)
        report["required"][name] = {"expect": h, "status": status}
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description="MX 5 针轴封装机械核对")
    ap.add_argument("footprint_json", nargs="?", help="getGeometry 返回保存的 JSON")
    ap.add_argument("--selftest", action="store_true")
    ns = ap.parse_args(argv)
    if ns.selftest:
        ref = load_ref()
        # 正例：封装已含全部孔
        good = {"pads": [
            {"padNumber": "1", "x": -3.175 * MIL_PER_MM, "y": -1.27 * MIL_PER_MM, "holeDiameter": 1.5 * MIL_PER_MM, "plated": True},
            {"padNumber": "2", "x": 3.175 * MIL_PER_MM, "y": 1.27 * MIL_PER_MM, "holeDiameter": 1.5 * MIL_PER_MM, "plated": True},
            {"x": -0.635 * MIL_PER_MM, "y": 3.81 * MIL_PER_MM, "holeDiameter": 4.0 * MIL_PER_MM, "plated": False},
            {"x": 4.445 * MIL_PER_MM, "y": 3.81 * MIL_PER_MM, "holeDiameter": 1.7 * MIL_PER_MM, "plated": False},
            {"x": -5.715 * MIL_PER_MM, "y": 3.81 * MIL_PER_MM, "holeDiameter": 1.7 * MIL_PER_MM, "plated": False},
        ]}
        # 反例：立创库原始封装，只有两个引脚
        bad = {"pads": [
            {"padNumber": "1", "x": -3.175 * MIL_PER_MM, "y": -1.27 * MIL_PER_MM, "holeDiameter": 1.5 * MIL_PER_MM, "plated": True},
            {"padNumber": "2", "x": 3.175 * MIL_PER_MM, "y": 1.27 * MIL_PER_MM, "holeDiameter": 1.5 * MIL_PER_MM, "plated": True},
        ]}
        rg, rb = check(good, ref), check(bad, ref)
        print("[自检] 含 3 孔封装 ->", "通过" if rg["ok"] else "失败(不应发生)")
        print("[自检] 立创库原始封装 ->", "失败(不应发生)" if rb["ok"] else "正确判为缺孔，缺 %d 个" % len(rb["missing"]))
        return 0 if (rg["ok"] and not rb["ok"]) else 1
    if not ns.footprint_json:
        ap.error("需要 footprint_json 或 --selftest")
    try:
        obj = json.loads(Path(ns.footprint_json).read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        print("读取失败：", e)
        return 2
    geom = obj.get("value", obj)
    if isinstance(geom, dict) and "geom" in geom:
        geom = geom["geom"]
    rep = check(geom)
    print("封装焊盘数：%d" % rep["pads_found"])
    for name, r in rep["required"].items():
        print("  %-6s 期望 (x=%+.3f, y=%+.3f, Ø%.1f, %s)  -> %s" % (
            name, r["expect"]["x"], r["expect"]["y"], r["expect"]["drill"],
            "PTH" if r["expect"].get("plated") else "NPTH", r["status"]))
    if rep["missing"]:
        print("\n需补的非金属化孔（mm，封装坐标系）：")
        for h in rep["missing"]:
            print("  x=%+.3f  y=%+.3f  Ø%.1f  NPTH" % (h["x"], h["y"], h["drill"]))
    print("\n结论：", "封装可直接用于 5 针 MX 轴" if rep["ok"] else "封装缺孔，必须补孔后才能插 5 针轴")
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
