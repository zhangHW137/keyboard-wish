#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""原理图布线校验：用编辑器实际读回的导线与引脚，对照网表逐引脚核对。

为什么需要它：
  引脚图元不携带网络名，sch_Net.getAllNets 在 CLI 会话里返回空，
  所以「每个引脚是否接到了正确网络」只能用几何法证明：
    每个引脚的连接点 (x,y) 必须恰好是一根 net==N 的导线的端点，N 为网表指定的网络。
  导线是编辑器读回的（不是布线器的计划），所以这是对 EDA 真实状态的校验。

读接口的坑（实测）：
  sch_Primitive*.getAll() 不传参数才返回全部；传 {} 会被当成过滤条件返回 0 条。
  sch_PrimitiveComponent.getAll() 含图框(componentType=="sheet")，要过滤 componentType=="part"。

用法：
  python verify_sch.py netlist.json --session <id>
退出码：0 全部通过；1 有不一致；2 读取失败。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import find_cli, invoke  # noqa: E402
from eda_cli import CliError  # noqa: E402
from ensure_sch_active import ensure_sch_active  # noqa: E402

JS = r"""
const a = __CLI__.args;
const out = {wires:[], pins:{}, errors:[]};
const id = {projectId:a.projectId, schematicName:a.schematicName, pageName:a.pageName};
try {
  const ws = await eda.sch_PrimitiveWire.getAll();
  out.wires = (ws||[]).map(w => ({primitiveId:w.primitiveId, line:w.line, net:w.net}));
} catch (e) { out.errors.push('wire:'+String(e.message).slice(0,150)); }
try {
  const comps = await eda.sch_PrimitiveComponent.getAll();
  for (const c of (comps||[])) {
    if (c.componentType !== 'part' || !c.designator) continue;
    try {
      const ps = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(c.primitiveId);
      out.pins[c.designator] = (ps||[]).map(p => ({pinNumber:String(p.pinNumber), x:p.x, y:p.y}));
    } catch (e) { out.errors.push('pin:'+c.designator+':'+String(e.message).slice(0,100)); }
  }
} catch (e) { out.errors.push('comp:'+String(e.message).slice(0,150)); }
return out;
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("netlist", nargs="+",
                    help="网表 JSON。多页给多份（每页一份，sch_pages --netlist-out-dir 的产物）")
    ap.add_argument("--session", required=True)
    ap.add_argument("--out", default=None, help="校验报告 JSON（多页时含 pages 段）")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)
    cli = find_cli(ns.cli)

    reports, all_pass = {}, True
    for path in ns.netlist:
        try:
            nl = load_netlist_doc(path)
        except (ValueError, json.JSONDecodeError) as exc:
            print("输入错误：%s" % exc, file=sys.stderr)
            return 2
        page = nl.get("pageName") or "(未给)"
        # 读接口无页参数、取当前激活页 -> 每页必须先激活
        try:
            ensure_sch_active(cli, ns.session, page_name=page)
        except CliError as exc:
            print(f"页 {page} 未激活：{exc}", file=sys.stderr)
            return 2
        args = {k: nl[k] for k in ("projectId", "schematicName", "pageName") if k in nl}
        r = invoke(cli, ns.session, JS, args=args, timeout_ms=180000)
        if r.get("errors"):
            print(f"页 {page} 读取失败：", r["errors"][:5], file=sys.stderr)
            return 2

        report = judge_page(r, nl)
        reports[page] = report
        print(f"=== 页 {page} ===")
        print(f"导线 {report['wires_in_schematic']} 根，器件 {report['parts_read']} 颗，网表引脚引用 {report['refs_expected']} 个")
        print(f"  引脚-网络不一致：{len(mism)}   引脚不存在：{len(no_pin)}   每网络导线数差异：{len(count_diff)}")
        print(f"  网表有而图中无的网络：{len(missing_nets)}   无网络名的导线：{unnamed}")
        for k in ("pin_net_mismatches", "refs_without_pin", "wire_count_per_net_diff", "nets_missing_in_schematic"):
            if report[k]:
                print("   ", k, json.dumps(report[k], ensure_ascii=False)[:600])
        print("  校验结果：", "通过 ✅" if report["pass"] else "未通过 ❌")
        if not report["pass"]:
            all_pass = False

    if ns.out:
        Path(ns.out).write_text(json.dumps({"pass": all_pass, "pages": reports}, ensure_ascii=False, indent=1),
                                encoding="utf-8")
    print("总结果：", "通过 ✅" if all_pass else "未通过 ❌")
    return 0 if all_pass else 1

# ---------------------------------------------------------------------------
# 纯逻辑（可离线 selftest）：输入结构校验 + 单页报告判定
# ---------------------------------------------------------------------------
def load_netlist_doc(path: str) -> dict:
    """读一份网表并校验结构。非法抛 ValueError（调用方 rc 2，区别于「设计不通过」rc 1）。"""
    nl = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(nl, dict) or not isinstance(nl.get("nets"), list):
        top = list(nl)[:6] if isinstance(nl, dict) else type(nl).__name__
        raise ValueError("%s 应是含 nets 的网表对象（实际顶层键 %s）" % (path, top))
    return nl


def judge_page(r: dict, nl: dict) -> dict:
    """由「本页读回的导线/引脚」与「本页网表」判定本页是否通过，返回报告 dict。

    多页要点：每网络导线数【只对本页成立】——跨页网络在两页各有一份（同名网标并网），
    所以比的是「本页网表里该网络的引脚数」与「本页读回的该网络导线数」。
    """
    wires, pins = r["wires"], r["pins"]
    endpoint = {}
    for w in wires:
        x1, y1, x2, y2 = w["line"]
        endpoint.setdefault((x1, y1), []).append(w["net"])
        endpoint.setdefault((x2, y2), []).append(w["net"])

    want = {ref: n["net"] for n in nl["nets"] for ref in n["pins"]}
    mism, no_pin = [], []
    for ref, net in want.items():
        d, pn = ref.split(".", 1)
        ps = pins.get(d)
        if ps is None:
            no_pin.append(ref)
            continue
        p = next((q for q in ps if q["pinNumber"] == pn), None)
        if p is None:
            no_pin.append(ref)
            continue
        nets_at = endpoint.get((p["x"], p["y"]), [])
        if nets_at.count(net) != 1:
            mism.append({"ref": ref, "want": net, "wires_at_pin": nets_at})

    wire_count = Counter(w["net"] for w in wires)
    want_count = {n["net"]: len(n["pins"]) for n in nl["nets"]}
    count_diff = {k: (want_count.get(k, 0), v) for k, v in wire_count.items() if want_count.get(k, 0) != v}
    missing_nets = [k for k in want_count if k not in wire_count]
    unnamed = wire_count.get("", 0) + wire_count.get(None, 0)

    return {
        "pageName": nl.get("pageName") or "(未给)",
        "wires_in_schematic": len(wires),
        "parts_read": len(pins),
        "refs_expected": len(want),
        "pin_net_mismatches": mism,
        "refs_without_pin": no_pin,
        "wire_count_per_net_diff": count_diff,
        "nets_missing_in_schematic": missing_nets,
        "wires_without_net": unnamed,
        "pass": not (mism or no_pin or count_diff or missing_nets or unnamed),
    }


# ---------------------------------------------------------------------------
# selftest（登记式，分母 = 登记条数）
# ---------------------------------------------------------------------------
def _selftest() -> int:
    cases = []

    def case(name, fn):
        cases.append((name, fn))

    def expect(cond, msg=""):
        return (True, "") if cond else (False, msg or "条件为假")

    import shutil
    import tempfile
    td = Path(tempfile.mkdtemp(prefix="verify_sch_selftest_"))

    def w(name, obj):
        p = td / name
        p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        return str(p)

    def raises(fn):
        try:
            fn()
        except ValueError as exc:
            return str(exc)
        return None

    # 夹具：U1.2(3V3) 与 R1.1(3V3) 各有一根引线；ROW0 只有 U1.4 一脚在 P1（跨页网络）
    nl_p1 = {"projectId": "PID", "schematicName": "Schematic1", "pageName": "P1",
             "nets": [{"net": "3V3", "pins": ["U1.2", "R1.1"]},
                      {"net": "ROW0", "pins": ["U1.4"]}]}
    read_ok = {"wires": [{"primitiveId": "w1", "line": [10, 20, 20, 20], "net": "3V3"},
                         {"primitiveId": "w2", "line": [30, 20, 40, 20], "net": "3V3"},
                         {"primitiveId": "w3", "line": [50, 20, 60, 20], "net": "ROW0"}],
               "pins": {"U1": [{"pinNumber": "2", "x": 10, "y": 20},
                               {"pinNumber": "4", "x": 50, "y": 20}],
                        "R1": [{"pinNumber": "1", "x": 30, "y": 20}]}}

    try:
        case("V1 正常页：通过", lambda: expect(
            judge_page(read_ok, nl_p1)["pass"], "得到 %s" % (judge_page(read_ok, nl_p1),)))

        # 核心：跨页网络本页只有 1 脚、1 根导线 —— 若拿「全工程引脚数」比就会误报差异
        def _v2():
            rep = judge_page(read_ok, nl_p1)
            return expect(rep["wire_count_per_net_diff"] == {} and rep["nets_missing_in_schematic"] == [],
                          "得到 %s" % (rep["wire_count_per_net_diff"],))
        case("V2 跨页网络只比本页（ROW0 本页 1 脚 1 线，不误报）", _v2)

        def _v3():
            r2 = dict(read_ok, wires=[w_ for w_ in read_ok["wires"] if w_["net"] != "ROW0"])
            rep = judge_page(r2, nl_p1)
            return expect((not rep["pass"]) and rep["nets_missing_in_schematic"] == ["ROW0"],
                          "得到 %s" % (rep["nets_missing_in_schematic"],))
        case("V3 跨页网络本页缺导线：报缺网络", _v3)

        def _v4():
            r2 = dict(read_ok, wires=[dict(w_, net="GND") if w_["net"] == "ROW0" else w_
                                      for w_ in read_ok["wires"]])
            rep = judge_page(r2, nl_p1)
            return expect((not rep["pass"])
                          and any(m["ref"] == "U1.4" and m["want"] == "ROW0" for m in rep["pin_net_mismatches"]),
                          "得到 %s" % (rep["pin_net_mismatches"],))
        case("V4 引脚接错网络：报引脚-网络不一致", _v4)

        def _v5():
            r2 = dict(read_ok, wires=[dict(w_, net="") if w_["net"] == "ROW0" else w_
                                      for w_ in read_ok["wires"]])
            rep = judge_page(r2, nl_p1)
            return expect((not rep["pass"]) and rep["wires_without_net"] == 1, "得到 %s" % (rep,))
        case("V5 导线无网络名：计为未通过", _v5)

        def _v6():
            nl2 = dict(nl_p1, nets=[{"net": "3V3", "pins": ["U1.2", "R1.1", "U1.9"]}])
            rep = judge_page(read_ok, nl2)
            return expect((not rep["pass"]) and "U1.9" in rep["refs_without_pin"],
                          "得到 %s" % (rep["refs_without_pin"],))
        case("V6 网表引用的引脚号不存在：报引脚不存在", _v6)

        def _v7():
            nl2 = dict(nl_p1, nets=[{"net": "3V3", "pins": ["U1.2", "R1.1", "NOPE.1"]}])
            rep = judge_page(read_ok, nl2)
            return expect((not rep["pass"]) and "NOPE.1" in rep["refs_without_pin"], "")
        case("V7 网表引用的器件不在本页读回：报引脚不存在", _v7)

        def _v8():
            # 同一点接了两根同名网络导线 -> count != 1 -> 不一致
            r2 = dict(read_ok, wires=read_ok["wires"] + [{"primitiveId": "w9", "line": [10, 20, 10, 30], "net": "3V3"}])
            rep = judge_page(r2, nl_p1)
            return expect((not rep["pass"]) and any(m["ref"] == "U1.2" for m in rep["pin_net_mismatches"]),
                          "得到 %s" % (rep["pin_net_mismatches"],))
        case("V8 同一引脚点叠两根同名网络导线：报不一致", _v8)

        def _v9():
            r2 = dict(read_ok, wires=read_ok["wires"] + [{"primitiveId": "wx", "line": [100, 100, 110, 100], "net": "3V3"}])
            rep = judge_page(r2, nl_p1)
            return expect((not rep["pass"]) and "3V3" in rep["wire_count_per_net_diff"],
                          "得到 %s" % (rep["wire_count_per_net_diff"],))
        case("V9 多出一根导线：报每网络导线数差异", _v9)

        # ---- load_netlist_doc 输入校验 ----
        good = w("good.json", nl_p1)
        not_dict = w("list.json", [{"net": "A", "pins": ["U1.1"]}])
        no_nets = w("nonets.json", {"projectId": "PID", "pageName": "P1", "items": []})
        case("V10 load_netlist_doc 正常：返回原对象", lambda: expect(
            load_netlist_doc(good)["pageName"] == "P1", ""))
        case("V11 load_netlist_doc 顶层是数组：拦下", lambda: expect(
            raises(lambda: load_netlist_doc(not_dict)) is not None, ""))
        case("V12 load_netlist_doc 缺 nets：拦下并点名实际顶层键", lambda: expect(
            raises(lambda: load_netlist_doc(no_nets)) is not None
            and "items" in raises(lambda: load_netlist_doc(no_nets)), ""))

        n_ok = 0
        for name, fn in cases:
            try:
                ok, msg = fn()
            except Exception as exc:                  # noqa: BLE001
                ok, msg = False, "异常 %s: %s" % (type(exc).__name__, exc)
            n_ok += bool(ok)
            print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name, ("  <- " + msg) if not ok else ""))
    finally:
        shutil.rmtree(td, ignore_errors=True)
    print("verify_sch selftest %d/%d" % (n_ok, len(cases)))
    return 0 if n_ok == len(cases) else 1


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    sys.exit(main())
