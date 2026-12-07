#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PCB 3D 预览截图（headless 会话可用，2026-12-07 实测 4.1.126）。验收 3D 模型位置、导出演示图用。

为什么要有它（与 pcb-rules.md §14.7 的关系）：
  §14.7 说的是 **2D 画布** `getCurrentRenderedAreaImage` 不可靠（返回旧帧）。3D 预览页不同——实测可靠：
  同一相机连拍两张字节数一致、`pcb_3DPreview.getCamera()` 能读回真实姿态，可作为「看图」的取证手段。

相机规则（全部实测，违反任意一条 setCamera 整体不生效、静默回到默认姿态）：
  1. 单位 = mil，z 朝上；板平面 = EDA 的 (x, y)，target 落在画面中心。
  2. `up` 必须与视线垂直：正俯视（相机在正上方）用 up=(0,1,0)；45° 斜俯视用 up=(0,0.7071,0.7071)。
     up=(0,0,1) 配正上方视线 = 平行 → 拒绝。
  3. `scale` 越大视野越小（默认 0.0938 ≈ 整块 174mm 板）。正俯视时 画面宽(2160px) ≈ scale × 69 px/mil，即
     px/mm ≈ 69 × scale / 0.0254 … 不要背，用已知尺寸标定（白框 15.63mm）。
  4. `isOrth: true` 正交投影才能做像素测量；透视只用来出效果图。
  5. 关掉 3D 预览后，再调器件接口前要 `dmt_EditorControl.activateDocument(pcbTab)` 重新激活 PCB，否则 getAll 返回 null。

用法：
  python shot_3d.py --project <.eprj3> --out <png> --target <x_mil> <y_mil> [--z 0] [--mode top|tilt] [--scale 0.5]
  python shot_3d.py --project <.eprj3> --out <png> --default          # 默认姿态（整板透视图）
退出码：0 出图；1 失败；2 参数错误。
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import CliError, find_cli, open_session, close_session, invoke  # noqa: E402
from ensure_pcb_active import ensure_pcb_active  # noqa: E402

JS = r"""
const a = __CLI__.args;
const p3 = await eda.dmt_EditorControl.openPcb3DPreview(a.tab);
if (!p3) return { ok: false, error: "openPcb3DPreview 返回空" };
try { await eda.dmt_EditorControl.waitForDocumentReady(p3, 30000); } catch (e) {}
await new Promise(r => setTimeout(r, 2500));
let err = null;
if (!a.default) {
  const cfg = a.mode === "top"
    ? { position: { x: a.tgt[0], y: a.tgt[1], z: 20000 }, target: { x: a.tgt[0], y: a.tgt[1], z: a.tgt[2] }, up: { x: 0, y: 1, z: 0 }, scale: a.scale, isOrth: true }
    : (() => { const k = 6000 * 0.70710678; return { position: { x: a.tgt[0], y: a.tgt[1] - k, z: a.tgt[2] + k }, target: { x: a.tgt[0], y: a.tgt[1], z: a.tgt[2] }, up: { x: 0, y: 0.70710678, z: 0.70710678 }, scale: a.scale, isOrth: true }; })();
  try { await eda.pcb_3DPreview.setCamera(cfg); } catch (e) { err = e.message; }
  await new Promise(r => setTimeout(r, 2500));
}
const cam = (await eda.pcb_3DPreview.getCamera())?.message ?? null;
const blob = await eda.dmt_EditorControl.getCurrentRenderedAreaImage(p3);
let b64 = null;
if (blob) {
  const buf = new Uint8Array(await blob.arrayBuffer());
  let s = ""; for (let i = 0; i < buf.length; i += 0x8000) s += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
  b64 = btoa(s);
}
try { await eda.dmt_EditorControl.closeDocument(p3); } catch (e) {}
// 把焦点还给 PCB 文档（规则 5）
try { await eda.dmt_EditorControl.activateDocument(a.tab); } catch (e) {}
return { ok: !!b64, err, cam, bytes: b64 ? b64.length : 0, b64 };
"""


def shot(cli, session, tab, out_png, target=None, mode="top", scale=0.5, z=0.0, default=False, timeout_ms=180000):
    args = {"tab": tab, "tgt": [target[0], target[1], z] if target else None, "mode": mode, "scale": scale, "default": default}
    r = invoke(cli, session, JS, args=args, timeout_ms=timeout_ms)
    b64 = r.pop("b64", None)
    if not r.get("ok"):
        raise CliError("3D 截图失败: " + json.dumps(r, ensure_ascii=False))
    Path(out_png).write_bytes(base64.b64decode(b64))
    r["out"] = str(out_png)
    return r


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--target", nargs=2, type=float, metavar=("X_MIL", "Y_MIL"))
    ap.add_argument("--z", type=float, default=0.0)
    ap.add_argument("--mode", choices=("top", "tilt"), default="top")
    ap.add_argument("--scale", type=float, default=0.5)
    ap.add_argument("--default", action="store_true")
    ns = ap.parse_args(argv)
    if not ns.default and not ns.target:
        ap.error("需要 --target 或 --default")
    cli = find_cli(None)
    sid = open_session(cli, path=str(Path(ns.project).resolve()), headless=True)
    try:
        info = ensure_pcb_active(cli, sid)
        r = shot(cli, sid, info["tabId"], ns.out, ns.target, ns.mode, ns.scale, ns.z, ns.default)
        print(json.dumps({k: r[k] for k in ("ok", "err", "cam", "bytes", "out")}, ensure_ascii=False, indent=1))
        return 0
    except CliError as exc:
        print("[FAIL]", exc, file=sys.stderr)
        return 1
    finally:
        close_session(cli, sid)


if __name__ == "__main__":
    sys.exit(main())
