#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""扫描板上全部器件的封装源码，提取「无网络多层铜」（layerId 12 的 FILL），写入 data/footprint_coppers.json。

为什么需要（2026-12-06 两次踩坑）：
  封装里可以用 FILL（不是 PAD）画多层实心圆/区——MX 轴体的 3 个铜圆、USB-C 16pin 的两个中间固定脚孔都是。
  它们：· getAllPins() 列不出（不是 PAD）→ read_pcb.py 的 pads[] 没有
        · PCB DRC 把它们当 Slot Region / Fill Region 查间距
        → 规划器看不见，走线/过孔压上去，真 DRC 才报（USB-C：10 条）。
  规则：**布局/布线前对每个器件跑一次本脚本**，不要靠人工往 json 里补条目（J1 就是这样漏的）。

判据（封装源码 efoo JSON，eda.lib_Footprint.getDocumentSource 的 `|\\n` 分隔记录）：
  type == "FILL" 且 layerId == 12 且 path 为 CIRCLE → 记为圆；其它形状（多边形 FILL on layer 12）报出来由人决定。
  只记「无网络」的（netName 为空）；带网络的多层铜是焊盘连接，另算。

用法：
  python scan_footprint_coppers.py --session <id> [--comps comps.json] --out data/footprint_coppers.json [--cli CLI]
  --comps 给了就只扫 comps 里出现的封装（推荐，和规划同一份数据）；不给就扫板上全部器件。
退出码：0 写入成功；1 调用失败；3 发现未归类形状（已写入但需人看）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import CliError, find_cli, invoke  # noqa: E402

JS = r"""
// 列出板上全部器件：id / 封装名 / 封装 uuid / 库 uuid / 位置 / 旋转，以及封装源码里的 FILL(layerId 12) 记录。
// 记录格式（实测 4.1.126）：按 "|\n" 分隔成记录，**每条记录内部是 head||body 两段 JSON 拼在一行**（"||" 分隔）。
//   第一版按「recs[i] 是 head、recs[i+1] 是 body」解析 → 全部 JSON.parse 失败被 continue 吞掉 → J1 扫出 0 圆（假阴性）。
//   教训：解析失败必须计数并报警，不能静默跳过。
const out = [];
let nRec = 0, nBad = 0, nFill = 0, nDeleted = 0;
for (const c of (await eda.pcb_PrimitiveComponent.getAll()) || []) {
  const fp = c.getState_Footprint();
  const rec = { designator: c.getState_Designator(), x: c.getState_X(), y: c.getState_Y(), rot: c.getState_Rotation(),
                fpName: fp ? fp.name : null, fpUuid: fp ? fp.uuid : null, libUuid: fp ? fp.libraryUuid : null, fills: [], other: [] };
  if (fp && fp.uuid) {
    const src = await eda.lib_Footprint.getDocumentSource(fp.uuid, fp.libraryUuid);
    if (!src) rec.noSource = true;
    else {
      const recs = String(src).split('|\n');
      for (const line of recs) {
        if (!line.startsWith('{')) continue;
        nRec++;
        const bar = line.indexOf('||');
        if (bar < 0) { nBad++; continue; }
        const headTxt = line.slice(0, bar), bodyTxt = line.slice(bar + 2);
        let head, body;
        try { head = JSON.parse(headTxt); } catch (e) { nBad++; continue; }
        // 已删除图元的残留：head 后 body 为空（实测 SW-TH_MX1A-11NW 修正后留 6 条 `{"type":"FILL",...}||`）→ 不算失败
        if (!bodyTxt.trim()) { nDeleted++; continue; }
        try { body = JSON.parse(bodyTxt); } catch (e) { nBad++; continue; }
        if (head.type !== 'FILL') continue;
        nFill++;
        if (body.layerId !== 12) continue;
        const item = { id: head.id, net: body.netName || '', paths: body.path || [] };
        const circles = (body.path || []).filter(p => p[0] === 'CIRCLE');
        if (circles.length && circles.length === (body.path || []).length) rec.fills.push(item);
        else rec.other.push(item);
      }
    }
  }
  out.push(rec);
}
return { comps: out, stat: { nRec, nBad, nFill, nDeleted } };
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--comps", default=None, help="read_pcb.py 输出；给了只扫其中出现的封装")
    ap.add_argument("--out", default=str(HERE.parent / "data" / "footprint_coppers.json"))
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)
    try:
        res = invoke(find_cli(ns.cli), ns.session, JS, timeout_ms=600000)
    except CliError as e:
        print(f"EDA 调用失败: {e}", file=sys.stderr)
        return 1
    recs, stat = res["comps"], res["stat"]
    print(f"封装源码记录 {stat['nRec']} 条，FILL {stat['nFill']} 条，已删除残留 {stat['nDeleted']} 条，解析失败 {stat['nBad']} 条")
    if stat["nBad"]:
        print("  [错误] 有记录解析失败——结果不可信，先查记录格式", file=sys.stderr)
        return 1
    no_src = [r["designator"] for r in recs if r.get("noSource")]
    if no_src:
        print("  [需人工] 取不到封装源码的器件: " + ", ".join(no_src))
    only = None
    if ns.comps:
        comps = json.loads(Path(ns.comps).read_text(encoding="utf-8"))
        only = {c.get("fp") for c in comps}
    out_path = Path(ns.out)
    data = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else {"note": "", "footprints": {}}
    if not data.get("note"):
        data["note"] = ("封装内自带的「无网络多层铜」——read_pcb.py 的 pads[] 里没有它们，但 PCB DRC 会把它们当 Slot Region 查间距。"
                        "坐标相对封装原点，单位 mil，rot=0。由 scan_footprint_coppers.py 生成，勿手改条目（改 why 可以）。")
    seen, warn = set(), []
    for r in recs:
        name = r.get("fpName")
        if not name or (only is not None and name not in only):
            continue
        seen.add(name)
        circles = []
        for f in r["fills"]:
            for p in f["paths"]:
                circles.append({"id": f["id"], "cx": p[1], "cy": p[2], "r": p[3], "layer": 12, "net": f["net"]})
        for f in r["other"]:
            warn.append(f"{name} {f['id']}：layerId 12 的非圆 FILL（{len(f['paths'])} 条 path），需人工决定如何登记")
        old = data["footprints"].get(name, {})
        data["footprints"][name] = {
            "why": old.get("why") or f"scan_footprint_coppers.py 自动扫描 {r['designator']} 的封装源码",
            "supplierId": old.get("supplierId"),
            "designators": sorted({x["designator"] for x in recs if x.get("fpName") == name}),
            "circles": circles,
        }
    # comps 里出现、但板上没扫到的封装 → 报出来（防止「以为扫了其实没有」）
    missing = sorted((only or set()) - seen) if only is not None else []
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    n = sum(len(v["circles"]) for v in data["footprints"].values())
    print(f"扫描 {len(recs)} 个器件 / {len(seen)} 种封装 → 多层铜圆 {n} 个；写入 {out_path}")
    for k, v in data["footprints"].items():
        if k in seen:
            print(f"  {k}: {len(v['circles'])} 圆 {v['designators']}")
    for w in warn:
        print("  [需人工] " + w)
    if missing:
        print("  [警告] comps 里有但板上未扫到的封装: " + ", ".join(missing))
    return 3 if (warn or missing) else 0


if __name__ == "__main__":
    sys.exit(main())
