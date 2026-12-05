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
  5) 【IO 名核对】网表里写的引脚号，其符号引脚名必须是规格要求的那个 IO。
     背景：网表把 COL5 写成 U1.11，而这个模块 11 脚是 IO18、IO17 是 10 脚。
     几何校验只查「网表指定的脚上有没有正确网络名的线」，脚号本身错了它照样通过；
     DRC 要到画完才报「IO17 悬空」，还要人工反查是哪根线。用 IO 名在网表阶段就拦住。

用法：
  python check_netlist.py 网表.json --geometry 符号几何.json \
      --allow-float U2.4 --allow-float J1.B8 --allow-float J1.A8 \
      --allow-float-ref U1:9,10,12,15,16,17,18,19,20,21,22,23,27,28,29,30,31,36,37 \
      --io-map 引脚分配表.json
  引脚分配表.json：{"U1": {"IO17": "COL5", "IO4": "COL0", ...}}（IO 名 -> 网络）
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
    ap.add_argument("--io-map", default=None,
                    help="引脚分配表 JSON：{designator: {IO名: 网络}}。给出时按符号引脚名核对网表引脚号是否指向正确的 IO")
    ap.add_argument("--allow-float-from", default=None,
                    help="悬空豁免清单 JSON：[{\"ref\":\"U1\",\"pins\":\"9,10,12\",\"why\":\"未用 GPIO\"},...]。豁免是设计决定，应入库版本化")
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
    if ns.allow_float_from:
        for row in json.loads(Path(ns.allow_float_from).read_text(encoding="utf-8")):
            for pn in str(row["pins"]).split(","):
                if pn.strip(): allow.add(f"{row['ref']}.{pn.strip()}")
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

    # 5) IO 名核对：规格表里的每个 (IO -> 网络)，网表里该网络的引脚号必须正是这个 IO 的脚
    if ns.io_map:
        spec = json.loads(Path(ns.io_map).read_text(encoding="utf-8"))
        for d, m in spec.items():
            if d.startswith("_") or not isinstance(m, dict):
                continue
            pinname_to_num = {p["pinName"]: p["pinNumber"] for p in (geo.get(d) or {}).get("pins", [])}
            num_to_name = {p["pinNumber"]: p["pinName"] for p in (geo.get(d) or {}).get("pins", [])}
            net_pins = {n["net"]: [r for r in n["pins"] if r.startswith(d + ".")] for n in nets}
            for io, net in m.items():
                if io not in pinname_to_num:
                    problems.append(f"IO 表 {d}.{io}：符号里没有这个引脚名"); continue
                want_ref = f"{d}.{pinname_to_num[io]}"
                got = net_pins.get(net, [])
                if want_ref not in got:
                    where = ", ".join(f"{r}({num_to_name.get(r.split('.')[1], '?')})" for r in got) or "<网表里没接>"
                    problems.append(f"IO 表 {d}.{io} 应接 {net}，但网表里 {net} 接在 {where}；应为 {want_ref}")
            # 反向：这个器件上每个已接网络（电源除外）都必须在 IO 表里，防止 IO 表漏项
            for net, refs in net_pins.items():
                if not refs or net.upper() in ("GND", "3V3", "VBUS", "EN"):
                    continue
                names = {num_to_name.get(r.split(".")[1]) for r in refs}
                if not (names & set(m)):
                    problems.append(f"IO 表漏项：{d} 的 {net} 接在 {sorted(names)}，IO 表里没有对应条目")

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
