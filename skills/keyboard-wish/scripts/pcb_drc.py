#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跑 PCB DRC 并按 (errorType, errorObjType, 器件) 汇总，输出 JSON 报告。布局阶段只看非 No-Connection 类。

为什么要独立一步：
  PCB_Drc.check(true,false,true) 返回嵌套树（name/list 一层层套），直接看原始返回根本读不出数量。
  本脚本把它摊平成叶子，按类型 + 涉及器件计数，并把 No Connection 单列（没走线时必然有，不算布局错）。

DRC 返回的坑（实测 4.1.126）：
  - 叶子在 errData 里：errorType / errorObjType / obj1Suffix / obj2Suffix / minDistance / clearance
  - errData.position 是【画布坐标 ÷10】的 mm…不是，是内部单位；不要拿它当绝对坐标，用对象后缀（D00_2、J1_A5）定位
  - 「Slot Region」可能是封装里的多层铜圆 FILL（SW-TH_MX1A-11NW 自带 3 个），不一定是槽孔

用法：
  python pcb_drc.py --session <id> --out DRC_PCB.json [--ignore-no-connection]
退出码：0 无（非 No-Connection）违规；1 有；2 调用失败。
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

JS = r"""
const d = await eda.pcb_Drc.check(true, false, true);
return { n: d.length, items: d.map(x => { try { return typeof x === 'string' ? x : JSON.stringify(x); } catch (e) { return String(x); } }) };
"""


def leaves(node):
    if isinstance(node, dict):
        if "errData" in node:
            yield node
        else:
            for v in node.values():
                yield from leaves(v)
    elif isinstance(node, list):
        for x in node:
            yield from leaves(x)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--ignore-no-connection", action="store_true", default=True)
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)
    r = invoke(find_cli(ns.cli), ns.session, JS, args={}, timeout_ms=300000)
    rows, by_type, by_obj = [], Counter(), Counter()
    for s in r.get("items", []):
        try:
            o = json.loads(s)
        except Exception:
            o = {"errData": {"errorType": "unparsed", "raw": s[:200]}}
        for n in leaves(o):
            ed = n["errData"]
            key = (ed.get("errorType"), ed.get("errorObjType"))
            by_type[key] += 1
            if ed.get("errorType") == "No Connection":
                continue
            obj = ed.get("obj1Suffix", "") + " ↔ " + ed.get("obj2Suffix", "")
            by_obj[(key[0], key[1], obj)] += 1
            rows.append({"type": key[0], "objType": key[1], "obj": obj, "min": ed.get("minDistance"), "need": ed.get("clearance"),
                         "objs": [ed.get("obj1"), ed.get("obj2")], "pos": ed.get("position")})   # pos=内部单位，只用于分区域，不当绝对坐标
    real = sum(v for k, v in by_type.items() if k[0] != "No Connection")
    rep = {"note": "pcb_drc.py 汇总", "n_top": r.get("n"), "by_type": [{"errorType": k[0], "errorObjType": k[1], "count": v} for k, v in by_type.most_common()],
           "real_violations": real, "rows": rows}
    Path(ns.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"DRC：No Connection {by_type.get(('No Connection', None), 0)} 条（走线前预期）；实质违规 {real} 条")
    for (t, ot, obj), v in by_obj.most_common(20):
        print(f"  {v:3d}  {t} / {ot} / {obj}")
    return 1 if real else 0


if __name__ == "__main__":
    sys.exit(main())
