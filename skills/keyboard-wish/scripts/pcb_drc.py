#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跑 PCB DRC 并按 (父类 > 子类, 涉及对象) 汇总，输出 JSON 报告。

为什么要独立一步：
  PCB_Drc.check(true,false,true) 返回嵌套树（name/list 一层层套），直接看原始返回根本读不出数量。
  本脚本把它摊平成叶子，按「分类路径 + 涉及器件」计数，No Connection 单列明细。

DRC 返回的坑（实测 4.1.126）：
  - 叶子在 errData 里：errorType / obj1Type / obj2Type / obj1Suffix / obj2Suffix / minDistance / clearance
  - **不是每个叶子都有 errorType**：「Physical Error > Via Diameter」(name=viaSize) 的 errorType 是空的。
    只按 errorType 分类会把它们算成「(None, None)」——所以分类键用**父路径**（> 连接的 name 链）。
  - errData.position 是内部画布单位（mil/10），不要当 mil 用；定位用 obj1/obj2 的 id 与后缀。
  - 「Slot Region」可能是封装/器件的多层槽孔（如 USB-C 外壳脚），不一定是走线障碍里的「孔」。

**飞线缓存坑（2026-12-06 实测，布线阶段的最大假象）**：
  批量 pcb_PrimitiveLine.create / pcb_PrimitiveVia.create 之后，EDA 的连通图（ratline）不会同步更新，
  DRC 会把每个过孔两端报成「No Connection」——96 个过孔 → 168 条假的 No Connection（174 条里 168 条）。
  几何上完全重合（端点距过孔中心 0.0），不是真断线。证据：
    · 受控实验：新建「线-过孔-线」立即查 → 0 条；板上旧线 → 全部报
    · 调 eda.pcb_Document.startCalculatingRatline() 强制重算后 → No Connection 从 174 降到 6（全是真 GND 孤岛）
  → **本脚本在 DRC 前先刷新飞线**；apply_pcb_route.py 写入后也要刷新，再跑 DRC。

用法：
  python pcb_drc.py --session <id> --out DRC_PCB.json
退出码：0 无实质违规；1 有；2 调用失败。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import find_cli, invoke  # noqa: E402

JS_REFRESH = r"""
// 刷新飞线（连通图）。不刷 → 过孔两端被报成 No Connection（陈旧缓存）。
await eda.pcb_Document.startCalculatingRatline();
return true;
"""

JS = r"""
const d = await eda.pcb_Drc.check(true, false, true);
// 摊平并带上父路径（父节点 name 用 > 连接），errorType 为空的叶子靠路径分类
const out = [];
const walk = (n, path) => {
  if (!n || typeof n !== 'object') return;
  if (Array.isArray(n)) { n.forEach(c => walk(c, path)); return; }
  if (n.errData) { out.push({ path: path.join('>'), e: n.errData }); return; }
  for (const [k, v] of Object.entries(n)) if (v && typeof v === 'object') walk(v, n.name ? path.concat(n.name) : path);
};
walk(d, []);
return out;
"""


def classify(path, ed):
    """把叶子归到 (大类, 小类)。

    实测路径形态：
      Clearance Error > Fill Region to Track         间距（大类=父，小类=子）
      Connection Error > <网络名>                    未连接
      Physical Error > Via Diameter                  物理尺寸
    小类可能是网络名，所以分类用 (大类, errorType or 父名, 子名)。
    """
    parts = [p for p in (path or "").split(">") if p]
    cat = parts[0] if parts else (ed.get("errorType") or "?")
    sub = parts[1] if len(parts) > 1 else ""
    et = ed.get("errorType") or ""
    if et == "No Connection" or cat == "Connection Error":
        return "No Connection", sub
    if et:
        return et, sub           # Safe Spacing / Other Spacing：小类是「对象对」类型
    return cat, sub               # Physical Error 等无 errorType 的：用父名


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--no-refresh", action="store_true", help="跳过飞线刷新（仅用于复现缓存假象）")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)
    try:
        if not ns.no_refresh:
            invoke(find_cli(ns.cli), ns.session, JS_REFRESH, timeout_ms=120000)
            time.sleep(2.0)          # startCalculatingRatline 是「启动时触发一次」，等它算完
        r = invoke(find_cli(ns.cli), ns.session, JS, timeout_ms=600000)
    except Exception as e:      # noqa: BLE001
        print(f"EDA 调用失败: {e}", file=sys.stderr)
        return 2
    by_path, by_pair, rows, nconn = Counter(), Counter(), [], []
    for x in r:
        ed = x.get("e") or {}
        path = x.get("path") or ""
        cat, sub = classify(path, ed)
        if cat == "No Connection":
            nconn.append({"net": sub, "obj": ed.get("obj1Suffix") or "", "objType": ed.get("obj1Type"),
                          "objId": ed.get("obj1"), "pos": ed.get("position")})
            continue
        obj = (ed.get("obj1Suffix") or "") + " ↔ " + (ed.get("obj2Suffix") or "")
        by_path[path or cat] += 1
        by_pair[(cat, sub, obj)] += 1
        rows.append({"cat": cat, "sub": sub, "path": path, "obj": obj, "min": ed.get("minDistance"), "need": ed.get("clearance"),
                     "rule": ed.get("name"), "objs": [ed.get("obj1"), ed.get("obj2")], "layer": ed.get("layerIds"),
                     "pos": ed.get("position"),
                     **({"radius": ed.get("radius"), "minRadius": ed.get("minRadius")} if ed.get("radius") is not None else {})})
    real = sum(by_path.values())
    rep = {"note": "pcb_drc.py 汇总（DRC 前已刷新飞线）" if not ns.no_refresh else "pcb_drc.py 汇总（未刷新飞线）",
           "refreshed": not ns.no_refresh, "real_violations": real, "n_no_connection": len(nconn),
           "by_path": [{"path": p, "count": n} for p, n in by_path.most_common()],
           "no_connection": nconn, "rows": rows}
    Path(ns.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"DRC：未连接 {len(nconn)} 条；实质违规 {real} 条")
    for p, n in by_path.most_common(30):
        print(f"  {n:3d}  {p}")
    if nconn:
        c = Counter((q["net"], q["obj"]) for q in nconn)
        print("  未连接明细（前 12）:")
        for (net, obj), n in c.most_common(12):
            print(f"    {n:3d}  {net} / {obj}")
    return 1 if (real or nconn) else 0


if __name__ == "__main__":
    sys.exit(main())
