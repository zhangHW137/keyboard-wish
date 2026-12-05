#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""网表自检：唯一性 + 完备性。在布线前跑，比 DRC 早一步拦住网表错误。

背景：会计键盘第一版网表只做了「引脚不重复」断言，结果 C5、R2、R3 整颗不在网表、
BCR401U 的 VS 脚漏接，几何校验全部通过（它只查网表里有的引脚），最后靠 DRC CHECKFLOATPIN 才发现。

检查项：
  1) 每个 (designator, pin) 只出现在一个网络
  2) 【完备性】每个非 NC 引脚必须出现在网表中（允许悬空的要显式列在 --allow-float）
  3) 引脚在符号几何中存在
  4) 常识规则：受电 USB-C 的 CC1/CC2 必须各有一个下拉电阻到 GND（网表里出现 J*.A5 / B5 时检查）

用法：
  python check_netlist.py 网表.json --geometry 符号几何.json \
      --allow-float U2.4 --allow-float J1.B8 --allow-float J1.A8 \
      --allow-float-ref U1:9,10,12,15,16,17,18,19,20,21,22,23,27,28,29,30,31,36,37
退出码：0 通过；1 有问题；2 输入错误。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("netlist")
    ap.add_argument("--geometry", required=True, help="symbol_geometry.py 输出")
    ap.add_argument("--allow-float", action="append", default=[], help="允许悬空的引脚，形如 U2.4")
    ap.add_argument("--allow-float-ref", action="append", default=[],
                    help="允许某器件的一组引脚悬空，形如 U1:9,10,12（未用 GPIO）")
    ns = ap.parse_args(argv)

    nl = json.loads(Path(ns.netlist).read_text(encoding="utf-8"))
    geo = json.loads(Path(ns.geometry).read_text(encoding="utf-8"))
    nets = nl["nets"]
    problems = []

    # 1) 唯一性
    seen = {}
    for n in nets:
        for ref in n["pins"]:
            if ref in seen:
                problems.append(f"引脚 {ref} 同时在 {seen[ref]} 与 {n['net']}")
            seen[ref] = n["net"]

    # 3) 引脚存在
    for ref in seen:
        d, pn = ref.split(".", 1)
        pins = {p["pinNumber"] for p in (geo.get(d) or {}).get("pins", [])}
        if d not in geo:
            problems.append(f"{ref}：器件 {d} 不在符号几何中")
        elif pn not in pins:
            problems.append(f"{ref}：{d} 无引脚 {pn}（有 {sorted(pins)}）")

    # 2) 完备性
    allow = set(ns.allow_float)
    for spec in ns.allow_float_ref:
        d, _, pns = spec.partition(":")
        for pn in pns.split(","):
            if pn.strip(): allow.add(f"{d.strip()}.{pn.strip()}")
    floating = []
    for d, g in geo.items():
        for p in g.get("pins", []):
            ref = f"{d}.{p['pinNumber']}"
            if ref not in seen and ref not in allow:
                floating.append(f"{ref}({p.get('pinName','')})")
    if floating:
        problems.append("网表外悬空引脚（漏接或需显式 --allow-float）：" + ", ".join(floating))

    # 4) USB-C CC 下拉
    net_of = dict(seen)
    gnd = {n["net"] for n in nets if n["pins"] and n["net"].upper() in ("GND",)}
    for d, g in geo.items():
        names = {p["pinNumber"] for p in g.get("pins", [])}
        if {"A5", "B5"} <= names:  # 16P USB-C
            for cc in ("A5", "B5"):
                ref = f"{d}.{cc}"
                if ref not in net_of:
                    problems.append(f"{ref}（CC）未连接"); continue
                ccnet = net_of[ref]
                partners = [r for n in nets if n["net"] == ccnet for r in n["pins"] if not r.startswith(d + ".")]
                if not partners:
                    problems.append(f"{ccnet}：CC 没有下拉电阻（{ref} 只连了自己）"); continue
                ok = False
                for pr in partners:
                    pd, pp = pr.split(".", 1)
                    other = [p for p in (geo.get(pd) or {}).get("pins", []) if p["pinNumber"] != pp]
                    if other and net_of.get(f"{pd}.{other[0]['pinNumber']}") in gnd:
                        ok = True
                if not ok:
                    problems.append(f"{ccnet}：CC 电阻 {partners} 另一端没接 GND")

    total = sum(len(n["pins"]) for n in nets)
    print(f"网络 {len(nets)} 个，引脚引用 {total} 个，允许悬空 {len(allow)} 个")
    if problems:
        print(f"网表自检发现 {len(problems)} 个问题：", file=sys.stderr)
        for p in problems: print("  -", p, file=sys.stderr)
        return 1
    print("网表自检通过：无重复、无漏接、CC 下拉正确 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
