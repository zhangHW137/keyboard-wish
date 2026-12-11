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
退出码：0 全部通过；1 有不一致；2 输入错误 / 调用失败 / 页未激活。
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
from sch_pages import dup_pages  # noqa: E402
from evidence_fingerprint import build_fingerprint  # noqa: E402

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

    # 先整体读入并校验：任一份非法就整批 rc 2，不做「跑一半才报错」的半程工作
    docs = []
    for path in ns.netlist:
        try:
            docs.append((path, load_netlist_doc(path)))
        except (ValueError, json.JSONDecodeError, OSError) as exc:
            print("输入错误：%s" % exc, file=sys.stderr)
            return 2
    # 两份同页名会让报告互相覆盖（后一份静默顶掉前一份，命令照样 exit 0）
    probs = dup_pages([nl.get("pageName") or "(未给)" for _, nl in docs])
    for x in probs:
        print("输入错误：" + x, file=sys.stderr)
    if probs:
        return 2

    cli = find_cli(ns.cli)
    reports, all_pass = {}, True
    for path, nl in docs:
        page = nl.get("pageName") or "(未给)"
        # 读接口无页参数、取当前激活页 -> 每页必须先激活
        try:
            ensure_sch_active(cli, ns.session, page_name=page)
        except CliError as exc:
            print(f"页 {page} 未激活：{exc}", file=sys.stderr)
            return 2
        args = {k: nl[k] for k in ("projectId", "schematicName", "pageName") if k in nl}
        try:
            r = invoke(cli, ns.session, JS, args=args, timeout_ms=180000)
        except CliError as exc:
            # 调用失败必须 rc 2：与「设计不通过」rc 1 区分开，调用方才知道该重试会话
            print(f"页 {page} 读取调用失败：{exc}", file=sys.stderr)
            return 2
        if not isinstance(r, dict):
            print(f"页 {page} 读取返回不是对象：{r!r}", file=sys.stderr)
            return 2
        if r.get("errors"):
            print(f"页 {page} 读取失败：", r["errors"][:5], file=sys.stderr)
            return 2

        report = judge_page(r, nl)
        reports[page] = report
        print(f"=== 页 {page} ===")
        print(f"导线 {report['wires_in_schematic']} 根，器件 {report['parts_read']} 颗，"
              f"网表引脚引用 {report['refs_expected']} 个")
        print(f"  引脚-网络不一致：{len(report['pin_net_mismatches'])}"
              f"   引脚不存在：{len(report['refs_without_pin'])}"
              f"   每网络导线数差异：{len(report['wire_count_per_net_diff'])}")
        print(f"  网表有而图中无的网络：{len(report['nets_missing_in_schematic'])}"
              f"   无网络名的导线：{report['wires_without_net']}")
        for k in ("structure_problems", "pin_net_mismatches", "refs_without_pin",
                  "wire_count_per_net_diff", "nets_missing_in_schematic"):
            if report[k]:
                print("   ", k, json.dumps(report[k], ensure_ascii=False)[:600])
        print("  校验结果：", "通过 ✅" if report["pass"] else "未通过 ❌")
        if not report["pass"]:
            all_pass = False

    if ns.out:
        # 第 45 个缺陷：证据须记下「是对哪几份输入跑的」，否则门禁无法判新鲜度
        try:
            fp = build_fingerprint(list(ns.netlist))
        except OSError as exc:
            print("输入错误：建不了证据指纹（%s）：%s" % (ns.out, exc), file=sys.stderr)
            return 2
        try:
            Path(ns.out).write_text(
                json.dumps({"pass": all_pass, "pages": reports,
                            "source_fingerprint": fp}, ensure_ascii=False, indent=1),
                encoding="utf-8")
        except OSError as exc:
            print("报告写不出（--out %s）：%s" % (ns.out, exc), file=sys.stderr)
            return 2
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

    三条不能用字典推导的规则（2026-12-10 独立审查）：
      ① 同一引脚出现在两个网络 = 真实短路。原写法 want = {ref: net for ...} 会被后者覆盖，
         一个引脚同时接 A、B 两网络时 pass=True。必须保留全部 (ref, net) 对并点名重复。
      ② 同名 net 出现两条记录时 want_count 会被覆盖，导线数期望只剩最后一条 -> 要累加。
      ③ 缺键（wire 无 net、net 无 pins、pin 无 x/y）不能抛 KeyError
         （未捕获异常 rc=1，与「设计不通过」同码），要变成报告里的结构问题。
    """
    wires = r.get("wires") or []
    pins = r.get("pins") or {}
    struct = []

    endpoint = {}
    for i, w in enumerate(wires):
        if not isinstance(w, dict) or "line" not in w or "net" not in w:
            struct.append("读回的导线 #%d 缺 line 或 net：%r" % (i, w))
            continue
        try:
            x1, y1, x2, y2 = w["line"]
        except (TypeError, ValueError):
            struct.append("读回的导线 #%d 的 line 不是 4 个数：%r" % (i, w["line"]))
            continue
        endpoint.setdefault((x1, y1), []).append(w["net"])
        endpoint.setdefault((x2, y2), []).append(w["net"])

    want = []                     # [(ref, net)]，故意不去重
    want_count = {}
    net_first = {}
    dup_nets = []
    for i, n in enumerate(nl["nets"]):
        if not isinstance(n, dict) or "net" not in n or not isinstance(n.get("pins"), list):
            struct.append("网表 nets[%d] 缺 net 或 pins 不是列表：%r" % (i, n))
            continue
        nm = n["net"]
        if nm in net_first:
            dup_nets.append(nm)
            struct.append("网表里网络 %s 出现多次（第 %d 与第 %d 条），导线数期望按累加算"
                          % (nm, net_first[nm], i))
        else:
            net_first[nm] = i
        want_count[nm] = want_count.get(nm, 0) + len(n["pins"])
        for ref in n["pins"]:
            want.append((ref, nm))

    ref_count = Counter(ref for ref, _ in want)
    dup_refs = sorted(ref for ref, c in ref_count.items() if c > 1)
    for ref in dup_refs:
        nets_of = sorted({nm for r2, nm in want if r2 == ref})
        struct.append("网表里引脚 %s 被列进 %d 个网络（%s）——同一引脚接两个网络是短路"
                      % (ref, ref_count[ref], "/".join(nets_of)))

    mism, no_pin = [], []
    for ref, net in want:
        if not isinstance(ref, str) or "." not in ref:
            struct.append("网表引脚引用 %r 不是 位号.引脚号 形态" % (ref,))
            continue
        d, pn = ref.split(".", 1)
        ps = pins.get(d)
        if ps is None:
            no_pin.append(ref)
            continue
        # pinNumber 归一化成 str：EDA 原始值可能是数字型，直接 == 会误报「无引脚」
        p = next((q for q in ps if str(q.get("pinNumber")) == pn), None)
        if p is None:
            no_pin.append(ref)
            continue
        if "x" not in p or "y" not in p:
            struct.append("读回的引脚 %s 缺 x 或 y：%r" % (ref, p))
            continue
        nets_at = endpoint.get((p["x"], p["y"]), [])
        if nets_at.count(net) != 1:
            mism.append({"ref": ref, "want": net, "wires_at_pin": nets_at})

    wire_count = Counter(w.get("net") for w in wires if isinstance(w, dict))
    count_diff = {k: (want_count.get(k, 0), v) for k, v in wire_count.items()
                  if want_count.get(k, 0) != v}
    missing_nets = [k for k in want_count if k not in wire_count]
    unnamed = wire_count.get("", 0) + wire_count.get(None, 0)

    return {
        "pageName": nl.get("pageName") or "(未给)",
        "wires_in_schematic": len(wires),
        "parts_read": len(pins),
        "refs_expected": len(want),
        "structure_problems": struct,
        "dup_refs": dup_refs,
        "dup_nets": sorted(set(dup_nets)),
        "pin_net_mismatches": mism,
        "refs_without_pin": no_pin,
        "wire_count_per_net_diff": count_diff,
        "nets_missing_in_schematic": missing_nets,
        "wires_without_net": unnamed,
        "pass": not (struct or mism or no_pin or count_diff or missing_nets or unnamed),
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

        # ---- 字典推导会掩盖的三类问题（2026-12-10 独立审查 S-03 / M-12 / M-19）----
        def _v13():
            # 同一引脚被列进两个网络 = 短路。旧写法 want={ref:net} 后者覆盖前者 -> pass=True
            nl2 = {"pageName": "P1", "nets": [{"net": "A", "pins": ["U1.1"]},
                                              {"net": "B", "pins": ["U1.1"]}]}
            r2 = {"wires": [{"line": [10, 20, 20, 20], "net": "A"},
                            {"line": [10, 20, 10, 30], "net": "B"}],
                  "pins": {"U1": [{"pinNumber": "1", "x": 10, "y": 20}]}}
            rep = judge_page(r2, nl2)
            return expect((not rep["pass"]) and rep["dup_refs"] == ["U1.1"]
                          and any("短路" in x and "U1.1" in x for x in rep["structure_problems"]),
                          "pass=%s dup_refs=%s struct=%s" % (rep["pass"], rep["dup_refs"],
                                                             rep["structure_problems"]))
        case("V13 同一引脚列进两个网络：判不通过并点名短路（S-03）", _v13)

        def _v14():
            # 同名 net 两条记录：导线数期望必须累加（3 脚 2 线），不能被覆盖成 1
            nl2 = {"pageName": "P1", "nets": [{"net": "3V3", "pins": ["U1.2", "R1.1"]},
                                              {"net": "3V3", "pins": ["U1.4"]}]}
            rep = judge_page(read_ok, nl2)
            got = rep["wire_count_per_net_diff"].get("3V3")
            return expect((not rep["pass"]) and rep["dup_nets"] == ["3V3"] and got == (3, 2),
                          "dup_nets=%s diff=%s" % (rep["dup_nets"], rep["wire_count_per_net_diff"]))
        case("V14 同名 net 两条记录：期望按累加算并点名重复（M-12）", _v14)

        def _v15():
            # JS 侧 net:undefined 经 JSON.stringify 会丢键 -> 不能 KeyError
            r2 = {"wires": [{"line": [10, 20, 20, 20]}], "pins": {}}
            rep = judge_page(r2, {"pageName": "P1", "nets": []})
            return expect((not rep["pass"]) and any("缺 line 或 net" in x for x in rep["structure_problems"]),
                          "struct=%s" % (rep["structure_problems"],))
        case("V15 读回的导线缺 net 键：不抛 KeyError，记为结构问题（M-19）", _v15)

        def _v16():
            rep = judge_page(read_ok, {"pageName": "P1", "nets": [{"net": "A"}]})
            return expect((not rep["pass"]) and any("缺 net 或 pins" in x for x in rep["structure_problems"]),
                          "struct=%s" % (rep["structure_problems"],))
        case("V16 网表 net 缺 pins：不抛 KeyError，记为结构问题（M-19）", _v16)

        def _v17():
            # pinNumber 若是数字型（EDA 原始值），必须归一化成 str 再比，否则误报「无引脚」
            r2 = {"wires": read_ok["wires"],
                  "pins": {"U1": [{"pinNumber": 2, "x": 10, "y": 20}, {"pinNumber": 4, "x": 50, "y": 20}],
                           "R1": [{"pinNumber": 1, "x": 30, "y": 20}]}}
            rep = judge_page(r2, nl_p1)
            return expect(rep["pass"] and rep["refs_without_pin"] == [],
                          "refs_without_pin=%s" % (rep["refs_without_pin"],))
        case("V17 pinNumber 是数字型：归一化后正常比对，不误报无引脚", _v17)

        # ---- main() 层端到端（2026-12-10 元发现：selftest 只测纯函数，main() 零覆盖）----
        # S-01（main() 引用已搬走的局部变量）就是在这层逃掉的：12/12 全绿而脚本必崩。
        import e2e_stub
        mod = sys.modules[__name__]

        def _e2e(argv, **kw):
            return e2e_stub.run_main(mod, argv, **kw)

        def _v18():
            p = w("e2e_ok.json", nl_p1)
            outp = str(td / "e2e_ok_report.json")
            rc, out, err, calls, exc = _e2e([p, "--session", "S", "--out", outp], invoke_ret=read_ok)
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            if not Path(outp).exists():
                return (False, "rc=%s 但 --out 报告没写出；out=%s err=%s" % (rc, out[-300:], err[-300:]))
            doc = json.loads(Path(outp).read_text(encoding="utf-8"))
            # 第 45 个缺陷：证据须带 source_fingerprint，否则门禁无法判新鲜度
            fp = doc.get("source_fingerprint")
            if not isinstance(fp, dict) or "e2e_ok.json" not in fp:
                return (False, "报告缺 source_fingerprint 或没记 e2e_ok.json：%r" % (fp,))
            return expect(rc == 0 and doc["pass"] is True and list(doc["pages"]) == ["P1"],
                          "rc=%s doc=%s" % (rc, {k: doc[k] for k in ("pass",)}))
        case("V18 main() 端到端：正常页 rc=0 且 --out 报告写出（S-01 靠这条钉住；含 source_fingerprint）", _v18)

        def _v23():
            # 第 45 个缺陷端到端：指纹值必须等于输入文件的真实 md5（不能是占位/自造）
            p = w("e2e_fp.json", nl_p1)
            outp = str(td / "e2e_fp_report.json")
            rc, out, err, calls, exc = _e2e([p, "--session", "S", "--out", outp], invoke_ret=read_ok)
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            if not Path(outp).exists():
                return (False, "rc=%s 但 --out 报告没写出" % rc)
            doc = json.loads(Path(outp).read_text(encoding="utf-8"))
            fp = doc.get("source_fingerprint") or {}
            from evidence_fingerprint import file_md5 as _fm
            want = _fm(p)
            got = fp.get("e2e_fp.json")
            if got != want:
                return (False, "指纹值 %r 不等于输入文件真实 md5 %r" % (got, want))
            return (True, "")
        case("V23 main() 端到端：指纹值等于输入文件真实 md5（第 45 个缺陷）", _v23)

        def _v19():
            p = w("e2e_bad.json", nl_p1)
            rc, out, err, calls, exc = _e2e([p, "--session", "S"],
                                            invoke_ret={"wires": [], "pins": {}, "errors": []})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 1 and "未通过" in out, "rc=%s out=%s err=%s" % (rc, out[-300:], err[-300:]))
        case("V19 main() 端到端：读回为空 -> rc=1「设计不通过」（不是崩溃）", _v19)

        def _v20():
            p1 = w("e2e_dup1.json", nl_p1)
            p2 = w("e2e_dup2.json", dict(nl_p1, pageName="P1"))
            rc, out, err, calls, exc = _e2e([p1, p2, "--session", "S"], invoke_ret=read_ok)
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 2 and len(calls) == 0 and "输入错误" in err,
                          "rc=%s calls=%d err=%s" % (rc, len(calls), err[-300:]))
        case("V20 main() 两份同页名：rc=2 且一次 EDA 都不调（M-11）", _v20)

        def _v21():
            p = w("e2e_cli.json", nl_p1)
            rc, out, err, calls, exc = _e2e([p, "--session", "S"],
                                            invoke_exc=CliError("会话超时"))
            if exc is not None:
                return (False, "CliError 冒泡了（应转 rc 2）：%s" % (exc,))
            return expect(rc == 2 and "调用失败" in err, "rc=%s err=%s" % (rc, err[-300:]))
        case("V21 main() invoke 抛 CliError：rc=2 而非冒泡（M-16）", _v21)

        def _v22():
            rc, out, err, calls, exc = _e2e([str(td / "不存在.json"), "--session", "S"])
            if exc is not None:
                return (False, "文件不存在却抛异常：%s" % (exc,))
            return expect(rc == 2 and "输入错误" in err, "rc=%s err=%s" % (rc, err[-300:]))
        case("V22 main() 网表文件不存在：rc=2（M-17）", _v22)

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
