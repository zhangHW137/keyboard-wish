#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线核对 .epcb2：按键用到的封装是否干净（不需要开 EDA 会话，不受工程锁/截图问题影响）。

为什么要离线（2026-12-06 教训）：
  用户从画面发现按键「多出几个圈」，而真 DRC 报 0——那几个圈在文档层（layerId 13），DRC 根本不查。
  画布截图又不可靠（headless 不重绘；OS 截屏抓不到 GPU 画布）。磁盘上的 .epcb2 是明文 `header||body`
  记录，且**内嵌了 PCB 用到的 SYMBOL / FOOTPRINT / DEVICE 子文档**，直接解析即可断言。

.epcb2 结构（实测 4.1.126）：
  记录以 `|\\n` 分隔，每条 `{"type":..,"ticket":..,"id":..}||{body}`。
  文件 = 多个子文档顺序拼接，每个子文档以 DOCHEAD 开头（body.docType ∈ SYMBOL/FOOTPRINT/DEVICE/PCB）。
  PCB 子文档里：COMPONENT 记录只有坐标/角度/attrs/`footprintPrimitives:true`，**没有封装图元的独立记录**；
  位号在 ATTR(key=Designator, parentId=器件id)；封装引用在 ATTR(key=Footprint, value=封装 uuid)。
  → 封装图元以 FOOTPRINT 子文档为准，板上所有实例共用它。

断言（任一不满足 → 退出码 1）：
  A. 目标位号的器件都存在，且引用的封装 uuid 唯一（同一封装的拷贝）
  B. 该 FOOTPRINT 子文档存在（内嵌）
  C. 文档层（layerId 13）POLY 数 = 0        —— 旧假孔位圆环
  D. 多层铜（layerId 12）FILL 数 = 0          —— 旧铜圆（真 DRC 能查到的那个）
  E. PAD：plated 2 + NPTH（plated:false）3；POLY 2（48 器件外形 + 3 丝印）；FILL 3（49 定位点 + 50 焊接指示 ×2）
  默认期望值针对 MX 轴体封装；其它封装用 --expect 覆盖，例如 --expect pad=2,npth=0,poly=2,fill=3

用法：
  python check_pcb_source.py --pcb <PCB1.epcb2> [--designator-regex '^SW\\d+$']
退出码：0 通过；1 有违规；2 文件/解析错误。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter

DEFAULT_EXPECT = {"pad": 2, "npth": 3, "poly": 2, "fill": 3}
DOC_LAYER, CU_LAYER = 13, 12  # 文档层 / 多层铜


def parse(text: str):
    out = []
    for rec in text.split("|\n"):
        if "||" not in rec:
            continue
        h, _, b = rec.partition("||")
        try:
            hd, bd = json.loads(h), (json.loads(b) if b else None)
        except Exception:
            continue
        out.append((hd.get("type"), hd.get("id"), bd))
    return out


def split_docs(recs):
    """按 DOCHEAD 切子文档 → [(docType, uuid, [(type,id,body)..])]"""
    docs, cur = [], None
    for t, i, b in recs:
        if t == "DOCHEAD":
            cur = (b.get("docType"), b.get("uuid"), [])
            docs.append(cur)
        elif cur is not None:
            cur[2].append((t, i, b))
    return docs


def check(path: str, desig_re: str, expect=None):
    expect = dict(DEFAULT_EXPECT, **(expect or {}))
    recs = parse(open(path, encoding="utf-8", errors="replace").read())
    docs = split_docs(recs)
    pcb = next((d for d in docs if d[0] == "PCB"), None)
    if not pcb:
        return 2, {"error": "文件里没有 PCB 子文档（这是封装文件？请传 PCB1.epcb2）"}
    desig, fp_of = {}, {}
    for t, _i, b in pcb[2]:
        if t == "ATTR" and b:
            if b.get("key") == "Designator":
                desig[b.get("parentId")] = b.get("value")
            elif b.get("key") == "Footprint":
                fp_of[b.get("parentId")] = b.get("value")
    sw = {cid: d for cid, d in desig.items() if d and re.match(desig_re, d)}
    if not sw:
        return 2, {"error": f"PCB 里找不到位号匹配 {desig_re} 的器件"}
    fp_uuids = sorted({fp_of.get(c) for c in sw})
    bad = []
    if None in fp_uuids or len(fp_uuids) != 1:
        bad.append(f"位号 {desig_re} 引用的封装不唯一: {fp_uuids}（None=器件缺 Footprint 属性）")
    report = {"file": path, "n_switches": len(sw), "footprint_uuids": fp_uuids, "bad": bad}
    for u in fp_uuids:
        if not u:
            continue
        fp = next((d for d in docs if d[0] == "FOOTPRINT" and d[1] == u), None)
        if not fp:
            bad.append(f"封装 {u} 未内嵌在文件里（系统库封装？CLI 会话内用 lib_Footprint.getDocumentSource 核对）")
            continue
        # 空 body = 已删图元留下的墓碑（tombstone，header 还在、无坐标无层），不是图元：
        # 单独列出供人判断，不计入断言。例：FILL e9/e10/e11、POLY e2/e3/e4
        items = [(t, b) for t, _i, b in fp[2] if t in ("PAD", "FILL", "POLY") and b is not None]
        tomb = sorted(f"{t} {i}" for t, i, b in fp[2] if t in ("PAD", "FILL", "POLY") and b is None)
        c = Counter((t, b.get("layerId")) for t, b in items)
        n = {
            "pad": sum(1 for t, b in items if t == "PAD" and b.get("plated") is True),
            "npth": sum(1 for t, b in items if t == "PAD" and b.get("plated") is False),
            "poly": sum(1 for t, _b in items if t == "POLY"),
            "fill": sum(1 for t, _b in items if t == "FILL"),
        }
        n["poly_doc"], n["fill_cu"] = c.get(("POLY", DOC_LAYER), 0), c.get(("FILL", CU_LAYER), 0)
        report[u] = {"by_layer": [[t, l, v] for (t, l), v in sorted(c.items(), key=str)], "tombstones": tomb, **n}
        if n["poly_doc"]:
            bad.append(f"封装 {u}: 文档层({DOC_LAYER}) POLY ×{n['poly_doc']}（旧假孔位圆环，DRC 不查）")
        if n["fill_cu"]:
            bad.append(f"封装 {u}: 多层铜({CU_LAYER}) FILL ×{n['fill_cu']}（旧铜圆）")
        for k in ("pad", "npth", "poly", "fill"):
            if n[k] != expect[k]:
                bad.append(f"封装 {u}: {k}={n[k]} ≠ 期望 {expect[k]}")
    return (1 if bad else 0), report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pcb", required=True, help="PCB1.epcb2 路径")
    ap.add_argument("--designator-regex", default=r"^SW\d+$")
    ap.add_argument("--expect", default=None, help="覆盖期望值，如 pad=2,npth=3,poly=2,fill=3")
    ns = ap.parse_args(argv)
    expect = {k: int(v) for k, v in (kv.split("=") for kv in ns.expect.split(","))} if ns.expect else None
    try:
        code, rep = check(ns.pcb, ns.designator_regex, expect)
    except Exception as e:
        print(f"读取/解析失败: {e}", file=sys.stderr)
        return 2
    print(json.dumps(rep, ensure_ascii=False, indent=1))
    return code


if __name__ == "__main__":
    sys.exit(main())
