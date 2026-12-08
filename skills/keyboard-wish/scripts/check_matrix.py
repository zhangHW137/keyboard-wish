#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""矩阵键盘两项一致性检查（2026-12-08，ECR-003 引出；对应 agent 建议 K-09 / K-11）。

  --floating  悬空豁免表 ↔ 网表反查：豁免表写「悬空」的脚，网表里不得接信号网（GND 不算）。
              事故：J1 B7,B6 写「悬空」实际已接 USB_DN/DP；J1 1,2,3,4 写「悬空」实际全接 GND。
              豁免表是 DRC 门禁输入，照错表重建 = 只剩一对差分。
  --scan      二极管电流方向 ↔ 引脚分配表扫描声明：网表推出「哪侧是阳极网、哪侧是阴极网」，
              引脚分配表必须声明 drive_side / read_side 且与之相容（驱动侧 = 阳极侧）。
              事故：区块标题写「ROW 扫描 / COL 回读」，而二极管阴极在行线侧 → 24 键失效。

用法：
  python check_matrix.py --netlist 网表.json --floating 悬空豁免.json
  python check_matrix.py --netlist 网表.json --pins 引脚分配表.json --scan
  python check_matrix.py --selftest
退出码：0 通过；1 发现问题；2 参数/解析错误。
设计约束（library-rules §12 / enclosure-rules §6b）：
  - n_checked == 0 判不通过（防恒真）；每个检查在 selftest 里配正例 + 至少一条变异。
  - 判定逻辑不读「注释文字」，只读 pin ↔ net 事实；文字只用于报告。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

POWER_NETS = {"GND", "VBUS", "3V3", "VCC", "VDD"}


def _load(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def pin2net(netlist):
    m = {}
    for n in netlist["nets"]:
        for p in n["pins"]:
            m[p] = n["net"]
    return m


# ------------------------------------------------------------------ --floating
def check_floating(exempt, netlist, power_nets=POWER_NETS):
    """返回 dict(ok, n_checked, hits=[...], reason)."""
    m = pin2net(netlist)
    hits, n = [], 0
    for e in exempt:
        pins = [x.strip() for x in str(e.get("pins", "")).split(",") if x.strip()]
        for pn in pins:
            n += 1
            net = m.get(f"{e['ref']}.{pn}")
            if net is None:
                continue                      # 真悬空
            if net in power_nets:
                continue                      # 接电源/地不算「接了信号」
            hits.append({"ref": e["ref"], "pin": pn, "net": net, "why": e.get("why", "")})
    if n == 0:
        return {"ok": False, "n_checked": 0, "hits": [], "reason": "豁免表没有任何脚，检查恒真"}
    return {"ok": not hits, "n_checked": n, "hits": hits}


# ------------------------------------------------------------------ --scan
def _side_of(net, m, net_prefixes, sw_prefix="SW", depth=0):
    """网 → 它最终落在哪一侧（'ROW'/'COL'/None）。
    直接过 ROW/COL 前缀 → 即该侧；否则若是开关节点 Kxy，沿 SWxy 的另一脚再走一跳（最多 2 跳）。"""
    if net is None:
        return None
    s = next((x for x in net_prefixes if net.startswith(x)), None)
    if s:
        return s
    if depth >= 2 or not (net[:1] == "K" and net[1:].isdigit()):
        return None
    sw = sw_prefix + net[1:]
    pins_on_net = [p for p in m if p.startswith(sw + ".") and m[p] == net]
    if not pins_on_net:
        return None                      # 开关没有脚在这个网上 → 断链，不能假设连通
    for o in (m[p] for p in m if p.startswith(sw + ".") and m[p] != net):
        s = _side_of(o, m, net_prefixes, sw_prefix, depth + 1)
        if s:
            return s
    return None


def check_scan(netlist, pins_cfg, pin_k="1", pin_a="2", net_prefixes=("ROW", "COL")):
    """netlist: 网表；pins_cfg: 引脚分配表 dict，须含 _scan = {drive: 'COL'|'ROW', read: ...}。
    判定：二极管阳极最终落在驱动侧（直接接 COL/ROW，或经 Kxy→SWxy→COL/ROW），阴极落在读取侧。
    （二极管只允许电流 阳极 → 阴极；键盘扫描必须 驱动侧 → 开关 → 二极管 → 读取侧。）"""
    m = pin2net(netlist)
    decl = pins_cfg.get("_scan")
    if not decl or not decl.get("drive") or not decl.get("read"):
        return {"ok": False, "n_checked": 0, "hits": [], "reason": "引脚分配表缺 _scan.drive/_scan.read 声明（24 键失效级接口，必须显式写）"}
    drive, read = decl["drive"], decl["read"]
    if drive == read:
        return {"ok": False, "n_checked": 0, "hits": [], "reason": f"_scan.drive 与 read 相同（{drive}）"}
    diodes = {}
    for p in m:
        ref, _, pn = p.rpartition(".")
        if ref.startswith("D") and ref[1:].isdigit() and len(ref) == 3:
            diodes.setdefault(ref, {})[pn] = m[p]
    if not diodes:
        return {"ok": False, "n_checked": 0, "hits": [], "reason": "网表里没有 Dxx 位号，检查恒真"}
    hits, n = [], 0
    for ref in sorted(diodes):
        nk, na = diodes[ref].get(pin_k), diodes[ref].get(pin_a)
        n += 1
        if nk is None or na is None:
            hits.append({"ref": ref, "k_net": nk, "a_net": na, "why": "二极管两脚未都入网表"}); continue
        a_side = _side_of(na, m, net_prefixes)
        k_side = _side_of(nk, m, net_prefixes)
        if a_side is None or k_side is None:
            hits.append({"ref": ref, "k_net": nk, "a_net": na, "why": "阳极/阴极网追溯不到 ROW/COL 侧（阳极应经 Kxy→SWxy→COL，阴极应直接在 ROW），无法判方向"}); continue
        if a_side != drive or k_side != read:
            hits.append({"ref": ref, "k_net": nk, "a_net": na,
                         "why": f"阳极在 {a_side} 侧、阴极在 {k_side} 侧 → 只能 {a_side} 驱动/{k_side} 读取，与声明 drive={drive}/read={read} 不相容"})
    return {"ok": not hits, "n_checked": n, "hits": hits}


# ------------------------------------------------------------------ selftest
def _netlist(nets):
    return {"nets": [{"net": k, "pins": v} for k, v in nets.items()]}


def selftest():
    res = []
    # ---------- --floating ----------
    ex_ok = [{"ref": "J1", "pins": "B8,A8"}, {"ref": "U2", "pins": "4"}]
    nl_ok = _netlist({"GND": ["J1.1"], "VBUS": ["J1.A4"]})
    r = check_floating(ex_ok, nl_ok); res.append(("float 正例放行", r["ok"] and r["n_checked"] == 3))
    # 真实事故：B7,B6 写悬空实际接 USB
    ex_bad = [{"ref": "J1", "pins": "B7,B6", "why": "第二对差分不用"}]
    nl_bad = _netlist({"USB_DN": ["J1.B7", "U1.19"], "USB_DP": ["J1.B6", "U1.20"]})
    r = check_floating(ex_bad, nl_bad)
    res.append(("float 抓到 B7/B6 接 USB", (not r["ok"]) and {h["pin"] for h in r["hits"]} == {"B7", "B6"}))
    # 接 GND 不算信号
    r = check_floating([{"ref": "J1", "pins": "1,2,3,4"}], _netlist({"GND": ["J1.1", "J1.2", "J1.3", "J1.4"]}))
    res.append(("float 接 GND 放行", r["ok"]))
    # 恒真：空表
    r = check_floating([{"ref": "LCD1", "pins": ""}], nl_ok)
    res.append(("float 空表判不通过", (not r["ok"]) and r["n_checked"] == 0))

    # ---------- --scan ----------
    def mk_nl(a_on_rows):
        """一颗二极管 D00：K00 网 = 开关节点（SW00.2），SW00.1 = COL0，ROW0 只经 D00 入网。
        pin1=K、pin2=A（库事实）。a_on_rows=False → 阴极在 ROW（本项目接法）。"""
        nets = {"COL0": ["SW00.1"], "K00": ["SW00.2"], "ROW0": []}
        if a_on_rows:
            nets["ROW0"] = ["D00.2"]; nets["K00"].append("D00.1")     # A 在 ROW，K 在 K 网
        else:
            nets["ROW0"] = ["D00.1"]; nets["K00"].append("D00.2")     # K 在 ROW（本项目）
        return _netlist(nets)
    cfg_ok = {"_scan": {"drive": "COL", "read": "ROW"}}
    r = check_scan(mk_nl(False), cfg_ok)
    res.append(("scan 本项目接法 + COL 驱动 声明 相容", r["ok"] and r["n_checked"] == 1))
    cfg_bad = {"_scan": {"drive": "ROW", "read": "COL"}}
    r = check_scan(mk_nl(False), cfg_bad)
    res.append(("scan 抓到 ROW 驱动 声明（=区块标题写法）", (not r["ok"]) and len(r["hits"]) == 1))
    r = check_scan(mk_nl(True), cfg_bad)
    res.append(("scan 翻转硬件后 ROW 驱动 相容", r["ok"]))
    r = check_scan(mk_nl(False), {"U1": {"IO1": "ROW0"}})
    res.append(("scan 缺声明判不通过", (not r["ok"]) and r["n_checked"] == 0))
    # 无 Dxx：网表里一个 D 位号都没有 → 恒真，判不通过
    r = check_scan(_netlist({"ROW0": ["U1.3"], "COL0": ["U1.4"], "K00": ["SW00.2"]}), cfg_ok)
    res.append(("scan 无 Dxx 判不通过", (not r["ok"]) and r["n_checked"] == 0))
    # 开关断链：K00 网上没有 SW00 → 阳极追溯不到驱动侧
    r = check_scan(_netlist({"ROW0": ["D00.1"], "K00": ["D00.2"], "COL0": ["SW00.1"]}), cfg_ok)
    res.append(("scan 开关断链被抓", (not r["ok"]) and len(r["hits"]) == 1 and "追溯不到" in r["hits"][0]["why"]))
    # 真实形态：24 颗、阳极经 Kxy→SWxy→COL（用本项目接法），正例必须放行
    nets = {}
    for rr in range(4):
        for cc in range(6):
            k = f"K{rr}{cc}"
            nets.setdefault(f"ROW{rr}", []).append(f"D{rr}{cc}.1")
            nets[k] = [f"D{rr}{cc}.2", f"SW{rr}{cc}.2"]
            nets.setdefault(f"COL{cc}", []).append(f"SW{rr}{cc}.1")
    r = check_scan(_netlist(nets), {"_scan": {"drive": "COL", "read": "ROW"}})
    res.append(("scan 24 键真实形态 + COL 驱动 放行", r["ok"] and r["n_checked"] == 24))
    r = check_scan(_netlist(nets), {"_scan": {"drive": "ROW", "read": "COL"}})
    res.append(("scan 24 键真实形态 + ROW 驱动 24 条全抓", (not r["ok"]) and len(r["hits"]) == 24))

    n_ok = sum(1 for _, ok in res if ok)
    for name, ok in res:
        print(("  ✅ " if ok else "  ❌ ") + name)
    print(f"selftest {n_ok}/{len(res)}")
    return n_ok == len(res)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--netlist"); ap.add_argument("--floating"); ap.add_argument("--pins"); ap.add_argument("--scan", action="store_true")
    ap.add_argument("--selftest", action="store_true"); ap.add_argument("--json-out")
    ns = ap.parse_args(argv)
    if ns.selftest:
        return 0 if selftest() else 1
    if not ns.netlist:
        print("需要 --netlist", file=sys.stderr); return 2
    nl = _load(ns.netlist)
    reports = {}
    if ns.floating:
        reports["floating"] = check_floating(_load(ns.floating), nl)
    if ns.scan:
        if not ns.pins:
            print("--scan 需要 --pins", file=sys.stderr); return 2
        reports["scan"] = check_scan(nl, _load(ns.pins))
    if not reports:
        print("至少指定 --floating 或 --scan", file=sys.stderr); return 2
    bad = 0
    for k, r in reports.items():
        tag = "PASS" if r["ok"] else "FAIL"
        print(f"[{tag}] {k}: 检查 {r['n_checked']} 项" + (f"  原因: {r['reason']}" if r.get("reason") else ""))
        for h in r["hits"]:
            print("   ❌", json.dumps(h, ensure_ascii=False)); bad += 1
        if r.get("reason") and not r["ok"]:
            bad += 1
    if ns.json_out:
        Path(ns.json_out).write_text(json.dumps({"ok": all(r["ok"] for r in reports.values()), "reports": reports}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0 if all(r["ok"] for r in reports.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
