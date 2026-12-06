#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PCB 截图留档：激活窗口 → zoomToBoardOutline → getCurrentRenderedAreaImage → PNG。

为什么要独立一步：
  「modify 返回成功」不等于摆对了。PCB 没有 renderRegion（原理图才有），只有可视窗口的
  getCurrentRenderedAreaImage(tabId)，所以本脚本要求 --headless false 的会话。

两个坑（实测 4.1.126，2026-12-05）：
  1. 窗口在后台/被遮挡时画布不重绘：navigateToRegion / zoomToBoardOutline 都返回 true，
     但截到的是旧帧（器件还在导入前的位置）。必须先 `lceda-pro activate` 把窗口拉到前台。
  2. getAllOpenedDocuments 不存在；tabId 直接用 openDocument(pcbUuid) 的返回值，不要猜。
  3. 判断截图是否「新帧」：比对文件大小/md5，连续两次完全相同就是没重绘。

用法：
  python render_pcb.py --session <id> --pcb-uuid <uuid> --out PCB.png
退出码：0 成功；1 截图失败。
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import find_cli, invoke  # noqa: E402

JS = r"""
const a = __CLI__.args;
const tabId = await eda.dmt_EditorControl.openDocument(a.pcbUuid);
await eda.dmt_EditorControl.waitForDocumentReady(tabId, 30000);
await eda.dmt_EditorControl.activateDocument?.(tabId);
await new Promise(r => setTimeout(r, a.waitMs));
let zoomed, view;
if (a.region) {
  // 局部放大：--region x0,y0,x1,y1（数据坐标 mil）。zoomToRegion 用的是画布坐标，先换算（画布原点≠数据原点时会偏）。
  const [x0, y0, x1, y1] = a.region;
  const p0 = await eda.pcb_Document.convertDataOriginToCanvasOrigin(x0, y0);
  const p1 = await eda.pcb_Document.convertDataOriginToCanvasOrigin(x1, y1);
  zoomed = await eda.dmt_EditorControl.zoomToRegion(p0.x, p1.x, p0.y, p1.y, tabId);
  view = { x0, y0, x1, y1 };
} else {
  zoomed = await eda.pcb_Document.zoomToBoardOutline?.();
}
await new Promise(r => setTimeout(r, a.waitMs));
const img = await eda.dmt_EditorControl.getCurrentRenderedAreaImage(tabId);
if (!img) return { error: 'getCurrentRenderedAreaImage 返回空（会话是否 headless？）', tabId };
const buf = new Uint8Array(await img.arrayBuffer());
let bin = ''; for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
return { size: img.size, type: img.type, tabId, zoomed, view, b64: btoa(bin) };
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--pcb-uuid", required=True, help="dmt_Pcb.getAllPcbsInfo() 的 uuid")
    ap.add_argument("--wait-ms", type=int, default=1500, help="激活/缩放后的重绘等待")
    ap.add_argument("--region", default=None, help="局部放大 x0,y0,x1,y1（数据坐标 mil，原点=板左下，y 向上）；不传=整板")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)
    region = None
    if ns.region:
        try:
            region = [float(v) for v in ns.region.split(",")]
            assert len(region) == 4 and region[0] < region[2] and region[1] < region[3]
        except Exception:
            print("--region 格式应为 x0,y0,x1,y1 且 x0<x1、y0<y1", file=sys.stderr); return 2
    # 先把窗口拉到前台，否则画布不重绘、截到旧帧
    import subprocess
    subprocess.run([find_cli(ns.cli), "activate"], capture_output=True)
    r = invoke(find_cli(ns.cli), ns.session, JS, args={"pcbUuid": ns.pcb_uuid, "waitMs": ns.wait_ms, "region": region}, timeout_ms=180000)
    if r.get("error"):
        print(r["error"], file=sys.stderr); return 1
    Path(ns.out).write_bytes(base64.b64decode(r["b64"]))
    print(f"截图 {r['size']} 字节 → {ns.out}（tabId {r.get('tabId')}{'，区域 ' + str(r.get('view')) if r.get('view') else ''}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
