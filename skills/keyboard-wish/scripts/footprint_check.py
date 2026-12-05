#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读取立创库封装的焊盘几何，并与期望值核对。

用法：
  python footprint_check.py <封装UUID> <封装库UUID> [--expect pads=12,pitch=0.7,pad_w=0.5,pad_l=4.0] [--json]

期望值单位为 mm（来自规格书），返回的几何单位为 mil（1 mm = 39.37 mil）。

规则（实测得出）：
- getGeometry 的 libraryUuid 必须是封装所在库（器件记录的 footprint.libraryUuid），
  传器件库 UUID 不报错，直接返回 undefined；
- 焊盘以 padNumber 为键，x 方向相邻焊盘中心距即 pitch。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import close_session, find_cli, invoke, open_session  # noqa: E402

MIL_PER_MM = 39.37
JS_DIR = HERE / "js"


def parse_expect(text):
    expect = {}
    for pair in (text or "").split(","):
        if not pair.strip():
            continue
        k, _, v = pair.partition("=")
        expect[k.strip()] = float(v)
    return expect


def summarize(geometry):
    """把 getGeometry 的结果压成可读摘要（mil 与 mm 双单位）。"""
    pads = sorted(geometry.get("pads") or [], key=lambda p: (float(p.get("x", 0)), str(p.get("padNumber"))))
    pitch_mil = None
    if len(pads) >= 2:
        xs = sorted({round(float(p["x"]), 3) for p in pads})
        if len(xs) >= 2:
            pitch_mil = min(b - a for a, b in zip(xs, xs[1:]))
    first = pads[0] if pads else {}
    return {
        "padCount": len(pads),
        "pitchMil": pitch_mil,
        "pitchMm": None if pitch_mil is None else round(pitch_mil / MIL_PER_MM, 4),
        "padWidthMm": round(float(first.get("width", 0)) / MIL_PER_MM, 4) if first else None,
        "padLengthMm": round(float(first.get("height", 0)) / MIL_PER_MM, 4) if first else None,
        "bodyBBoxMil": geometry.get("bodyBBox"),
        "pads": pads,
    }


def check(summary, expect):
    """逐项比对，容差 0.05 mm（库内 mil 取整带来的误差）。"""
    results = []
    tol = 0.05
    pairs = [
        ("pads", summary["padCount"], expect.get("pads")),
        ("pitch", summary["pitchMm"], expect.get("pitch")),
        ("pad_w", summary["padWidthMm"], expect.get("pad_w")),
        ("pad_l", summary["padLengthMm"], expect.get("pad_l")),
    ]
    for key, got, want in pairs:
        if want is None:
            continue
        if key == "pads":
            ok = int(got) == int(want)
        else:
            ok = got is not None and abs(got - want) <= tol
        results.append({"item": key, "expected": want, "measured": got, "pass": ok})
    return results


def main(argv=None):
    ap = argparse.ArgumentParser(description="封装焊盘几何核对")
    ap.add_argument("footprint_uuid")
    ap.add_argument("library_uuid")
    ap.add_argument("--expect", default="", help="形如 pads=12,pitch=0.7,pad_w=0.5,pad_l=4.0（mm）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)

    cli = find_cli(ns.cli or os.environ.get("LCEDA_PRO"))
    sid = open_session(cli)
    try:
        res = invoke(cli, sid, (JS_DIR / "footprint_geometry.js").read_text(encoding="utf-8"),
                     args={"footprintUuid": ns.footprint_uuid, "libraryUuid": ns.library_uuid, "withSource": False})
    finally:
        close_session(cli, sid)
    if res.get("error"):
        print("读取封装失败：" + res["error"])
        return 2
    summary = summarize(res["geometry"])
    results = check(summary, parse_expect(ns.expect))
    if ns.json:
        print(json.dumps({"summary": summary, "checks": results}, ensure_ascii=False, indent=2))
        return 0
    print("焊盘数 {padCount}  间距 {pitchMm} mm  单焊盘 {padWidthMm} x {padLengthMm} mm".format(**summary))
    if not results:
        print("未提供 --expect，跳过核对。")
        return 0
    all_ok = True
    for r in results:
        mark = "通过" if r["pass"] else "不符"
        all_ok = all_ok and r["pass"]
        print("[{mark}] {item}: 期望 {expected}  实测 {measured}".format(mark=mark, **r))
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
