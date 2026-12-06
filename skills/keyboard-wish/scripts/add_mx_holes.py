#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""给 24 颗 MX 轴确保 3 个非金属化孔（中心定位 Ø4.0 + 两固定脚 Ø1.7），共 72 个 NPTH，在板上且只出现一次。

两种来源都合法（2026-12-06 起）：
  ① 封装自带——工程库封装修正后（fix_mx_footprint.py），SW 器件每颗 5 个 pad = 2 PTH + 3 NPTH，孔随器件走（首选）。
  ② 独立孔——封装没改时的旧方案 B：在 PCB 上逐键放独立 NPTH（mx_axis.py 算孔位）。
本脚本保证：72 个目标位上都有同径 NPTH（①已满足就不建），且板上**没有**落在目标位之外的独立 NPTH（清上一轮旧孔）。
封装内的孔属于器件，本脚本永远不删不建。

NPTH 的做法（实测 4.1.126）：
  eda.pcb_PrimitivePad.create(12, '', x, y, 0, ['ELLIPSE', d, d], '', ['ROUND', d], 0, 0, 0, /*metallization*/false, 0)
  - layer 12 = 多层；padNumber 空串；net 空串；焊盘直径 = 孔径（非金属化孔的「焊盘」只是阻焊开窗，同径即可）
  - 回读 getState_Metallization() 必须是 false，否则就是 PTH 了

独立 / 封装内 NPTH 怎么分（实测 4.1.126）：Pad.getAll() 两者都返回，getParent 都为空；区别只在 id——
  封装内图元 id = <16 位器件 id> + 子图元 id；独立 pad 是随机 16 位。用「id 是否以某器件 id 开头」区分。

幂等（自包含，不依赖外部报告）：板上所有「独立 NPTH 且不在本次目标位置/孔径上」的一律删除；目标位上已有同径孔（独立或封装内）则不重建。
  --prev-report 只做交叉校验。教训：旧版靠「上次报告的 id」删旧孔，两次实战都传错文件 → 删旧 0 → 板上 144 个孔。
用法：
  python add_mx_holes.py --session <id> --axis mx_axis.json --out mx_holes_report.json [--dry-run] [--prev-report 上次报告]
退出码：0 全部建成且回读一致；1 有问题；2 输入错误。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import find_cli, invoke  # noqa: E402

JS = r"""
const a = __CLI__.args;
const out = { deleted: 0, created: [], errors: [] };
const isNpth = p => { try { return p.getState_Layer() === 12 && p.getState_Metallization() === false && !p.getState_Net() && !(p.getState_PadNumber?.() || '').length; } catch (e) { return false; } };
// 封装内 NPTH 与独立 NPTH 的区分（实测 4.1.126）：两者在 Pad.getAll() 里长得一样，getState_ParentComponentPrimitiveId() 都为空；
// 区别只在 id——封装内图元 id = <16 位器件 id> + <封装内子图元 id>（如 980d533ec66caaa37d53eedb53f8a711），独立 pad 是随机 16 位。
// 封装里的孔属于器件，随器件走，永远不在这里删/建；本脚本只管「独立」孔。
const compIds = (((await eda.pcb_PrimitiveComponent.getAll()) || []).map(c => c.getState_PrimitiveId())).filter(Boolean);
const inFootprint = p => { const id = p.getState_PrimitiveId() || ""; return compIds.some(cid => id.startsWith(cid)); };
const onTarget = p => a.holes.some(h => Math.abs(p.getState_X() - h.x) < 0.5 && Math.abs(p.getState_Y() - h.y) < 0.5 && Math.abs(((p.getState_Hole() || [])[1] || 0) - h.d) < 0.5);
const stale = [];
const kept = [];
if (!a.dryRun) {
  // 1. 幂等（自包含，2026-12-06 改）：板上所有「独立且不在本次目标位置/孔径上」的 NPTH 一律视为旧孔删除。
  //    旧逻辑 = 删 prevIds + 删落在目标位置上的 → 依赖调用方传对「上一次真实写入报告」。两次实战都传错（传了更早一轮的报告 /
  //    预检文件）：旧孔 id 对不上 → 删旧 0 → 板上 144 个孔（新旧各 72）且 DRC 报重叠。现在不依赖外部文件；
  //    prevIds 只用于交叉校验（报告里说上次建了这些，若它们仍在板上且不在目标位，必须都被删掉）。
  //    目标位已被封装内 NPTH 占用时，同位的独立孔也删（封装修正后的过渡态：两份孔重叠）。
  const all0 = (await eda.pcb_PrimitivePad.getAll()) || [];
  const fpXY = all0.filter(p => isNpth(p) && inFootprint(p)).map(p => [p.getState_X(), p.getState_Y(), (p.getState_Hole() || [])[1] || 0]);
  const coveredByFp = p => fpXY.some(([x, y, d]) => Math.abs(x - p.getState_X()) < 0.5 && Math.abs(y - p.getState_Y()) < 0.5 && Math.abs(d - ((p.getState_Hole() || [])[1] || 0)) < 0.5);
  const del = new Set();
  for (const p of all0) {
    if (!isNpth(p) || inFootprint(p)) continue;                       // 封装内的孔不碰
    if (onTarget(p) && !coveredByFp(p)) { kept.push(p.getState_PrimitiveId()); continue; }    // 目标位有它一个 → 保留，不重建
    const id = p.getState_PrimitiveId();
    del.add(id);
    if ((a.prevIds || []).includes(id)) stale.push(id);
  }
  if (del.size) { await eda.pcb_PrimitivePad.delete([...del]); out.deleted = del.size; }
  // 2. 只补目标位上还没有的孔（目标位已被封装孔占用也算「已有」，不补）
  const keptXY = [];
  for (const p of (await eda.pcb_PrimitivePad.getAll()) || []) {
    if (isNpth(p) && onTarget(p)) keptXY.push([p.getState_X(), p.getState_Y(), (p.getState_Hole() || [])[1] || 0]);
  }
  for (const h of a.holes) {
    if (keptXY.some(([x, y, d]) => Math.abs(x - h.x) < 0.5 && Math.abs(y - h.y) < 0.5 && Math.abs(d - h.d) < 0.5)) continue;
    try {
      const p = await eda.pcb_PrimitivePad.create(12, '', h.x, h.y, 0, ['ELLIPSE', h.d, h.d], '', ['ROUND', h.d], 0, 0, 0, false, 0);
      out.created.push(p.getState_PrimitiveId());
    } catch (e) { out.errors.push(`${h.key}: ${String(e && e.message || e)}`); }
  }
}
// 3. 回读：独立 / 封装内分开数
const afterAll = (await eda.pcb_PrimitivePad.getAll()) || [];
const after = afterAll.filter(isNpth);
out.readback = after.map(p => ({ id: p.getState_PrimitiveId(), x: p.getState_X(), y: p.getState_Y(), d: (p.getState_Hole() || [])[1], met: p.getState_Metallization(), inFp: inFootprint(p) }));
out.totalNpth = after.length;
out.standaloneNpth = after.filter(p => !inFootprint(p)).length;
out.inFootprintNpth = after.filter(p => inFootprint(p)).length;
out.staleFromPrev = stale;
return out;
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--axis", required=True, help="mx_axis.py 输出（须用布局后的 pcb_comps 生成）")
    ap.add_argument("--out", required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--prev-report", default=None, help="上次 add_mx_holes.py 的 --out 报告（仅做交叉校验；删除已自包含，不依赖此文件）")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)
    ax = json.loads(Path(ns.axis).read_text(encoding="utf-8"))
    holes = []
    for sw in ax["switches"]:
        for k, h in sw["holes_mil"].items():
            holes.append({"key": f"{sw['d']}.{k}", "x": h["x"], "y": h["y"], "d": h["drill_mm"] / 0.0254})
    if len(holes) != 72:
        print(f"孔数 {len(holes)} ≠ 72（24 键 × 3）", file=sys.stderr); return 2
    prev_ids = []
    if ns.prev_report and Path(ns.prev_report).exists():
        prev_ids = [p["id"] for p in json.loads(Path(ns.prev_report).read_text(encoding="utf-8")).get("readback", []) if p.get("id")]
    r = invoke(find_cli(ns.cli), ns.session, JS, args={"holes": holes, "dryRun": ns.dry_run, "prevIds": prev_ids}, timeout_ms=300000)
    bad = list(r.get("errors", []))
    # 最终态校验在下面（回读集合 == 目标集合）。这里只拦「删了旧孔但 create 全部报错」的真故障；
    # 「删旧 72 / 本次 create 0」是合法的（目标位孔上一轮已建好，走保留分支），曾误报过。
    if r.get("errors") and not r.get("created"):
        bad.append(f"删除了 {r.get('deleted')} 个旧孔且全部 create 失败（板上 NPTH 可能不足，检查 errors）")
    # 最终态校验：① 每个目标位上**恰好一个**同径 NPTH（独立孔或封装孔都算——封装修正后孔在封装里，本脚本不应再补）；
    #             ② 独立 NPTH 不能有不在目标位上的（那是上一轮留下的旧孔，必须已删）；③ 回读里不能有 PTH。
    # 坐标按距离配对（0.5mil 邻域），不要用 round 后的集合比：独立孔 4105.0 与封装孔 4104.9 是同一个孔（取整差），
    # 集合比会把 72 个全判成「缺」+「多」（2026-12-06 实际发生过）。
    rb = r.get("readback", [])
    TOL = 0.5
    def _same(p, h):
        return abs(p["x"] - h["x"]) < TOL and abs(p["y"] - h["y"]) < TOL and abs((p["d"] or 0) - h["d"]) < TOL
    missing, dup = [], []
    for h in holes:
        near = [p for p in rb if _same(p, h)]
        if not near:
            missing.append(h["key"])
        elif len(near) > 1:
            dup.append(f"{h['key']} {len(near)} 个（独立 {sum(1 for p in near if not p.get('inFp'))} / 封装内 {sum(1 for p in near if p.get('inFp'))}）")
    extra_standalone = [p for p in rb if not p.get("inFp") and not any(_same(p, h) for h in holes)]
    if missing:
        bad.append(f"回读缺 {len(missing)} 个孔，例如 {missing[:3]}")
    if extra_standalone:
        bad.append(f"板上有 {len(extra_standalone)} 个不在目标位的独立 NPTH（旧孔未删净），例如 {[(p['x'], p['y']) for p in extra_standalone[:3]]}")
    if dup:
        bad.append(f"{len(dup)} 个目标位上孔重叠（独立 + 封装内同时存在），例如 {dup[:3]}")
    if any(p["met"] for p in rb):
        bad.append("有孔被金属化了（不是 NPTH）")
    rep = {"note": "add_mx_holes.py 写入并回读", "dry_run": ns.dry_run, "n_want": len(holes), "n_total_npth": r.get("totalNpth"),
           "standalone_npth": r.get("standaloneNpth"), "in_footprint_npth": r.get("inFootprintNpth"),
           "deleted": r.get("deleted"), "created": len(r.get("created", [])), "errors": bad, "readback": r.get("readback")}
    Path(ns.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{'核对' if ns.dry_run else '写入'} NPTH：目标 {len(holes)}，板上 {r.get('totalNpth')}（独立 {r.get('standaloneNpth')} / 封装内 {r.get('inFootprintNpth')}），删旧 {r.get('deleted')}，问题 {len(bad)}")
    for b in bad[:10]:
        print("  ✗", b)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
