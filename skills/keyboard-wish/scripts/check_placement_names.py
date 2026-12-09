#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""放置清单器件名核对：每个 item 的 name 必须逐字等于「该料号在 EDA 库里登记的 Device 名」。

为什么需要（2026-12-09 事故）：
  `sch_SourcePrimitiveComponent.add({libraryUuid, name, ...})` 按 name 字符串解析 Device。
  库里同名器件可以有多个（官方用 `_C编号` 后缀区分，如 `AMS1117-3.3_C6186`），
  `lib_Device.getByLcscIds` 文档原文：「同一个库内匹配到多个相同 C 编号的器件，将只会返回第一个结果」。
  放置清单把 name 写成型号名 `AMS1117-3.3`，EDA 解析到了 C2891839——正是 12-05 被否决、ECR-003 明确不用的那颗。
  放置成功、位号对、符号形状也对，错在「是哪颗料」，直到读回 subPartName 才暴露。
  同批：Q1 `AO3400A`→C700953（计划 C20917）、C6 `CL21A106KAYNNNE`→C2980800（计划 C15850）、
  R7 `0805W8F1002T5E`→C38522（计划 C17414）。
  规则：name 是否带后缀【由库决定】，不能手写、不能猜；本检查用库的返回值做唯一事实。

用法：
  python check_placement_names.py --placement 放置清单.json --lib-devices lib_devices_by_lcsc.json
      lib-devices = lookup_devices.py 的输出：{lcsc: [ {name, uuid, ...} ] 或 {name, uuid, ...} }
      放置清单每个 item 须带 lcsc（或与 BOM 计划 designators 对齐，见 --plan）。
退出码：0 全部一致；1 有不一致；2 输入错误（如 item 缺 lcsc / 库名单缺该料）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _norm(v):
    """库返回可能是 list、dict-of-list 或单个 dict；统一成 [dict]。"""
    if v is None:
        return []
    if isinstance(v, dict):
        if "name" in v or "uuid" in v:
            return [v]
        out = []
        for x in v.values():
            out.extend(x if isinstance(x, list) else [x])
        return [x for x in out if isinstance(x, dict)]
    return [x for x in v if isinstance(x, dict)]


def lib_name_map(lib: dict) -> dict[str, tuple[str, str]]:
    """lcsc -> (name, uuid)。一个料号在库里匹配到多个 Device 且 name 不同 → 无法唯一定位，记错。"""
    out, errs = {}, {}
    for lcsc, v in lib.items():
        ds = _norm(v)
        names = {d.get("name") for d in ds if d.get("name")}
        if len(names) != 1:
            errs[lcsc] = f"库里匹配到 {len(names)} 个不同 name：{sorted(names)}"
            continue
        uuids = {d.get("uuid") or d.get("deviceUuid") for d in ds}
        if len(uuids) != 1:
            errs[lcsc] = f"同 name 对应多个 uuid：{[str(u)[:12] for u in uuids]}"
            continue
        out[lcsc] = (ds[0]["name"], next(iter(uuids)))
    return out, errs


def check(items: list, libmap: dict, designator_lcsc: dict | None = None, deviation: dict | None = None,
          designator_libname: dict | None = None) -> dict:
    """deviation: ref -> lcsc。该位号按这颗料核对（清单 name 仍须等于它在库里的名），并单独计数不混入不一致。
    designator_libname: ref -> 库 Device 名（系统库件无料号时用）。"""
    checked, mism, nolcsc, dev_used = 0, [], [], 0
    for it in items:
        d = it["designator"]
        lcsc = it.get("lcsc") or (designator_lcsc or {}).get(d)
        if (deviation or {}).get(d):
            lcsc = deviation[d]; dev_used += 1
        if not lcsc:
            ln = (designator_libname or {}).get(d)
            if ln:
                checked += 1
                if it.get("name") != ln:
                    mism.append({"ref": d, "lcsc": None, "placement_name": it.get("name"), "lib_name": ln, "why": "系统库件 name 与库 Device 名不一致"})
            else:
                nolcsc.append(d)
            continue
        ent = libmap.get(lcsc)
        if ent is None:
            mism.append({"ref": d, "lcsc": lcsc, "placement_name": it.get("name"), "lib_name": None, "why": "库名单无此料"})
            continue
        lib_name, lib_uuid = ent
        checked += 1
        if it.get("name") != lib_name:
            mism.append({"ref": d, "lcsc": lcsc, "placement_name": it.get("name"), "lib_name": lib_name, "why": "name 与库 Device 名不一致"})
    return {"checked": checked, "mismatches": mism, "no_lcsc": nolcsc, "deviations": dev_used,
            "pass": checked > 0 and not mism and not nolcsc}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--placement")
    ap.add_argument("--lib-devices")
    ap.add_argument("--plan", default=None, help="BOM 计划；item 无 lcsc 时按 designators 推 lcsc")
    ap.add_argument("--allow-deviation", default=None,
                    help='JSON：[{"ref":"R2","lcsc":"C17414","why":"ECR-001 待批：板上 10kΩ，目标 22Ω C17557"}]。'
                         '豁免的含义：该位号此刻【故意】装的是另一颗已登记的料，且清单 name 必须等于那颗料在库里的名')
    ap.add_argument("--fix-out", default=None, help="把 name 改成库名后另存（不覆盖原文件；目标存在则拒跑）")
    ap.add_argument("--selftest", action="store_true")
    ns = ap.parse_args(argv)
    if ns.selftest:
        return _selftest()
    if not ns.placement or not ns.lib_devices:
        ap.error("--placement 与 --lib-devices 必填")
    pl = json.loads(Path(ns.placement).read_text(encoding="utf-8"))
    lib = json.loads(Path(ns.lib_devices).read_text(encoding="utf-8"))
    libmap, lerrs = lib_name_map(lib)
    if lerrs:
        print("库名单本身有歧义：", json.dumps(lerrs, ensure_ascii=False)[:400], file=sys.stderr)
        return 2
    des_lcsc = None
    if ns.plan:
        plan = json.loads(Path(ns.plan).read_text(encoding="utf-8"))
        des_lcsc, des_libname = {}, {}
        for p in plan.get("parts", []) + plan.get("non_bom", []):
            lcsc = p.get("lcsc")
            if not lcsc and p.get("eda_symbol_from"):
                # 轴体等 user_buy 行 lcsc 为 null，料号记在 eda_symbol_from（如 "C3316924 (MX1A-11NW)"）
                import re
                m = re.match(r"\s*(C\d+)", p["eda_symbol_from"])
                lcsc = m.group(1) if m else None
            for d in p.get("designators") or []:
                des_lcsc[d] = lcsc
                if not lcsc and p.get("lib_device_name"):
                    des_libname[d] = p["lib_device_name"]   # 系统库件（无立创编号）：直接登记库 Device 名
    dev = {}
    if ns.allow_deviation:
        for x in json.loads(Path(ns.allow_deviation).read_text(encoding="utf-8")):
            assert x.get("why"), "豁免必须写理由"
            dev[x["ref"]] = x["lcsc"]
    rep = check(pl["items"], libmap, des_lcsc, dev, des_libname)
    for m in rep["mismatches"]:
        print(f"  ✗ {m['ref']:<5} {m['lcsc']:<10} 清单 name={m['placement_name']!r}  库 Device 名={m['lib_name']!r}  ({m['why']})")
    if rep["no_lcsc"]:
        print("  ✗ 无法确定料号（item 无 lcsc 且计划无 designators）：", rep["no_lcsc"][:20], "…" if len(rep["no_lcsc"]) > 20 else "")
    print(f"放置清单器件名核对 {rep['checked']} 颗：不一致 {len(rep['mismatches'])}，料号未知 {len(rep['no_lcsc'])}，已登记偏差 {rep['deviations']}"
          + ("  PASS" if rep["pass"] else "  FAIL"))
    if ns.fix_out:
        dst = Path(ns.fix_out)
        if dst.exists():
            print("目标已存在，拒跑：", dst, file=sys.stderr)
            return 2
        fixed = dict(pl)
        def _l(it):
            return it.get("lcsc") or dev.get(it["designator"]) or des_lcsc.get(it["designator"])
        fixed["items"] = [dict(it, name=libmap[_l(it)][0], lcsc=_l(it)) if _l(it) in libmap else dict(it) for it in pl["items"]]
        for i, it in enumerate(pl["items"]):
            ln = des_libname.get(it["designator"])
            if ln and fixed["items"][i]["name"] != ln:
                fixed["items"][i] = dict(fixed["items"][i], name=ln)
        dst.write_text(json.dumps(fixed, ensure_ascii=False, indent=1), encoding="utf-8")
        # 回读自检：另存文件必须通过
        rep2 = check(fixed["items"], libmap, des_lcsc, dev, des_libname)
        assert rep2["pass"], "修正后的清单仍不通过"
        print(f"修正版已另存 → {dst}（回读自检 {rep2['checked']} 颗 PASS）")
    return 0 if rep["pass"] else 1


def _selftest() -> int:
    lib = {"C6186": [{"name": "AMS1117-3.3_C6186", "uuid": "u1"}], "C15850": {"name": "CL21A106KAYNNNE_C15850", "uuid": "u2"},
           "C20917": {"name": "AO3400A_C20917", "uuid": "u3"}, "C17414": [{"name": "0805W8F1002T5E_C17414", "uuid": "u4"}]}
    lm, errs = lib_name_map(lib)
    assert not errs and lm["C15850"][0] == "CL21A106KAYNNNE_C15850", "dict 单项要归一化"
    good = [{"designator": "U2", "name": "AMS1117-3.3_C6186", "lcsc": "C6186"}, {"designator": "Q1", "name": "AO3400A_C20917", "lcsc": "C20917"}]
    assert check(good, lm)["pass"]
    bad = [dict(good[0], name="AMS1117-3.3")] + good[1:]
    assert not check(bad, lm)["pass"], "变异：型号名无后缀必须失败（12-09 真实事故）"
    bad2 = [good[0], dict(good[1], name="AO3400A_C700953")]
    assert not check(bad2, lm)["pass"], "变异：错料号后缀必须失败"
    assert not check([], lm)["pass"], "变异：空清单必须失败（防恒真）"
    assert not check([{"designator": "X1", "name": "AMS1117-3.3_C6186"}], lm)["pass"], "变异：无 lcsc 必须失败"
    amb, aerrs = lib_name_map({"C1": [{"name": "A_C1", "uuid": "u"}, {"name": "B_C1", "uuid": "v"}]})
    assert aerrs and not amb, "变异：库内歧义必须报错"
    # 按 plan designators 推 lcsc
    des = {"U2": "C6186"}
    no_lcsc = [{"designator": "U2", "name": "AMS1117-3.3_C6186"}]
    assert check(no_lcsc, lm, des)["pass"], "plan 推料号应通过"
    # 豁免：清单 name 必须是「豁免料」的库名
    dev = {"U2": "C17414"}
    ok_dev = [{"designator": "U2", "name": "0805W8F1002T5E_C17414"}]
    r = check(ok_dev, lm, None, dev); assert r["pass"] and r["deviations"] == 1, "豁免正例"
    assert not check([{"designator": "U2", "name": "AMS1117-3.3_C6186"}], lm, None, dev)["pass"], "变异：豁免料的 name 仍须是它的库名"
    print("check_placement_names selftest: 9/9")
    return 0


if __name__ == "__main__":
    sys.exit(main())
