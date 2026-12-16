#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""把 EDA 导出的 3D OBJ（zip 包）拆成按材质的二进制 STL，供 3D 打印 / 外壳配合核对。

为什么要它（2026-12-08）：
  · EDA 的 `pcb_ManufactureData.get3DShellFile`（stl/step/obj）在 CLI 无头会话里返回 null，不出文件；
    `get3DFile` 只支持 step / obj，**没有 stl**。OBJ 导出实际是个 zip（.mtl + .obj），且 OBJ 里全是三角面——
    不需要 CAD 内核，按材质分组写成 STL 即可，不必拿 STEP 去 FreeCAD 重新细分。
  · 材质分组有规律（按 EDA 的器件/层分组，每颗器件重复出现一次 usemtl）：
      mtl22 = 板本体（三角数最多、bbox = 板框 174×75.2）；每颗 MX 轴 = 3 组（外壳 / 轴体 / 顶盖）各出现 24 次；
      阻容 / USB-C / ESP32 各 1–3 组。**分组号随工程变化，不要背**——用 bbox 尺寸与三角数核对（见 --inspect）。
  · 导出的坐标：z = 0 是板**顶面**，板体在 z ∈ [−1.76, 0]，元件朝 +z。打印前把最低点平移到 z = 0（板底朝下）。

用法：
  python export_3d.py --project <.eprj3> --out-dir <目录> [--name KWB_PCB_3D]            # 从 EDA 导出 STEP + OBJ(zpp)
  python export_3d.py --obj-zip <KWB_PCB_3D_obj.zip> --out-dir <目录> --inspect            # 只看材质分组（不改）
  python export_3d.py --obj-zip <KWB_PCB_3D_obj.zip> --out-dir <目录> --board-mtl mtl22     # 写 STL（整板 / 板本体 / 元件）
退出码：0 成功；1 失败。
"""
from __future__ import annotations

import argparse
import base64
import collections
import json
import os
import struct
import sys
import zipfile
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import CliError, find_cli, open_session, close_session, invoke  # noqa: E402
from ensure_pcb_active import ensure_pcb_active  # noqa: E402

CHUNK = 6_000_000   # invoke 返回值上限 8 MB（RESULT_TOO_LARGE），base64 分片取


def export_from_eda(cli, project: str, out_dir: Path, name: str) -> dict:
    """开无头会话导出 STEP + OBJ；大文件在会话里转 base64 缓存后分片取回。"""
    sid = open_session(cli, path=str(Path(project).resolve()), headless=True)
    out = {}
    try:
        ensure_pcb_active(cli, sid)
        for kind, ftype in (("step", "step"), ("obj", "obj")):
            r = invoke(cli, sid, r"""
const a = __CLI__.args;
const g = await eda.pcb_ManufactureData.get3DFile(a.name, a.ftype, ['Component Model'], 'Outfit', true);
if (!g) return { ok: false };
const buf = new Uint8Array(await g.arrayBuffer());
let s = ""; for (let i = 0; i < buf.length; i += 0x8000) s += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
globalThis.__KW_EXPORT = { b64: btoa(s) };
return { ok: true, size: buf.length, b64len: globalThis.__KW_EXPORT.b64.length };
""", args={"name": name, "ftype": ftype}, timeout_ms=900000)
            if not r.get("ok"):
                out[kind] = {"ok": False}
                continue
            parts, off = [], 0
            while off < r["b64len"]:
                parts.append(invoke(cli, sid, "const a = __CLI__.args; return globalThis.__KW_EXPORT.b64.slice(a.o, a.o + a.n);",
                                    args={"o": off, "n": CHUNK}, timeout_ms=300000))
                off += CHUNK
            invoke(cli, sid, "globalThis.__KW_EXPORT = null; return 1;", args={}, timeout_ms=30000)
            data = base64.b64decode("".join(parts))
            p = out_dir / (name + "_obj.zip" if kind == "obj" else name + ".step")
            p.write_bytes(data)
            out[kind] = {"ok": len(data) == r["size"], "size": len(data), "file": str(p)}
    finally:
        close_session(cli, sid)
    return out


def load_obj_zip(zip_path: Path):
    with zipfile.ZipFile(zip_path) as z:
        name = next(n for n in z.namelist() if n.lower().endswith(".obj"))
        V, groups, cur, bad = [], collections.OrderedDict(), None, 0
        with z.open(name) as f:
            for raw in f:
                line = raw.decode("utf-8", "replace")
                if line.startswith("v "):
                    t = line.split()
                    V.append((float(t[1]), float(t[2]), float(t[3])))
                elif line.startswith("usemtl "):
                    cur = line.split(None, 1)[1].strip()
                    groups.setdefault(cur, [])
                elif line.startswith("f "):
                    idx = [int(t.split("/")[0]) - 1 for t in line.split()[1:]]
                    if len(idx) == 3:
                        groups[cur].append(idx)
                    elif len(idx) == 4:
                        a, b, c, d = idx
                        groups[cur] += [(a, b, c), (a, c, d)]
                    else:
                        bad += 1
    return np.array(V), groups, bad


def write_stl(path: Path, V: np.ndarray, tris) -> int:
    """二进制 STL；三角面法线由顶点算，退化三角（面积为 0）跳过。"""
    T = V[np.asarray(tris, dtype=np.int64)]            # (n,3,3)
    n = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    ln = np.linalg.norm(n, axis=1)
    keep = ln > 1e-12
    T, n, ln = T[keep], n[keep], ln[keep]
    n = n / ln[:, None]
    # 每三角 50 字节 = 法线 3f + 3 顶点 9f + uint16 属性。numpy 的 view 不允许 50 字节末轴换 4 字节 dtype，
    # 用 dtype 字典描述记录（(n,) 结构化数组，每条 50 字节，末尾自动补 2 字节 0）
    dt = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("attr", "<u2")])
    assert dt.itemsize == 50, dt.itemsize
    rec = np.zeros(len(T), dtype=dt)
    rec["n"] = n
    rec["v"] = T
    with open(path, "wb") as fh:
        fh.write(b"keyboard-wish export_3d.py".ljust(80, b"\0"))
        fh.write(struct.pack("<I", len(T)))
        fh.write(rec.tobytes())
    return int(len(T))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", help=".eprj3 路径（从 EDA 导出）")
    ap.add_argument("--obj-zip", help="已导出的 *_obj.zip（只做转换）")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--name", default="KWB_PCB_3D")
    ap.add_argument("--board-mtl", help="板本体的材质组（先 --inspect 核对）")
    ap.add_argument("--inspect", action="store_true")
    ap.add_argument("--keep-pins", action="store_true", help="保留板底以下的轴引脚，以引脚尖为 z 0（默认裁掉、板底 = z 0）")
    ns = ap.parse_args(argv)
    out_dir = Path(ns.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    zip_path = Path(ns.obj_zip) if ns.obj_zip else None
    report = {"source": str(ns.project or ns.obj_zip)}
    if ns.project:
        cli = find_cli(None)
        report["eda"] = export_from_eda(cli, ns.project, out_dir, ns.name)
        print("EDA 导出:", json.dumps(report["eda"], ensure_ascii=False))
        zip_path = out_dir / (ns.name + "_obj.zip")
    if not zip_path or not zip_path.exists():
        print("[FAIL] 没有 OBJ zip", file=sys.stderr)
        return 1

    V, groups, bad = load_obj_zip(zip_path)
    info = {}
    for m, tris in groups.items():
        if not tris:
            continue
        P = V[np.unique(np.asarray(tris).ravel())]
        mn, mx = P.min(0), P.max(0)
        info[m] = {"tris": len(tris), "size_mm": [round(float(v), 2) for v in (mx - mn)], "z": [round(float(mn[2]), 2), round(float(mx[2]), 2)]}
    report["verts"] = int(len(V)); report["tris"] = sum(len(t) for t in groups.values()); report["bad_polys"] = bad
    report["groups"] = info
    allmn, allmx = V.min(0), V.max(0)
    report["bbox_mm"] = {"min": allmn.round(3).tolist(), "max": allmx.round(3).tolist(), "size": (allmx - allmn).round(3).tolist()}
    if ns.inspect:
        print("verts %d tris %d bad %d  bbox %s" % (len(V), report["tris"], bad, report["bbox_mm"]["size"]))
        for m, i in info.items():
            print("  %-5s tris=%7d size=%s z=%s" % (m, i["tris"], i["size_mm"], i["z"]))
        (out_dir / (ns.name + "_groups.json")).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        return 0
    if not ns.board_mtl:
        ap.error("需要 --board-mtl（先 --inspect 看哪个是板本体：三角数最多、bbox = 板框尺寸）")
    if ns.board_mtl not in groups:
        print("[FAIL] 材质组 %s 不存在，可选: %s" % (ns.board_mtl, list(groups)), file=sys.stderr)
        return 1

    z0 = float(allmn[2])   # 全局最低点（MX 轴引脚尖，在板底以下）
    # 坐标：EDA 导出 z=0 是板顶面，板体在 [-1.76, 0]，轴引脚伸到 -3.2。
    # 默认「板底 = z 0」：把板底以下的引脚裁掉（展示/装配核对件不需要穿出板底的引脚，留着会让板悬空 1.44mm 没法打印）。
    # --keep-pins 则保留引脚、以全局最低点为 z 0（给外壳配合核对用：底壳要给引脚留空间）。
    board_idx = np.unique(np.asarray(groups[ns.board_mtl]).ravel())
    z_bottom = float(V[board_idx, 2].min())            # 板底
    Vz = V.copy(); Vz[:, 2] -= z_bottom
    board = groups[ns.board_mtl]
    others = [t for m, tris in groups.items() if m != ns.board_mtl for t in tris]
    if not ns.keep_pins:
        cut = 0.0                                     # 板底
        others = [t for t in others if min(Vz[i, 2] for i in t) >= cut - 1e-6]
        report["pins_cut"] = True
    files = {}
    for label, tris in (("整板装配_含元件", board + others), ("板本体_PCB", board), ("元件_不含板", others)):
        p = out_dir / ("%s_%s.stl" % (ns.name, label))
        n = write_stl(p, Vz, tris)
        files[label] = {"file": str(p), "tris": n, "bytes": p.stat().st_size,
                        "z_min": round(float(Vz[np.unique(np.asarray(tris).ravel()), 2].min()), 3) if tris else None}
        print("  %-14s tris=%7d  %8.1f KB  z_min=%.3f  -> %s" % (label, n, p.stat().st_size / 1024, files[label]["z_min"] or 0, p.name))
    report["stl"] = files; report["z_shift_mm"] = -z_bottom; report["z_bottom_raw"] = z_bottom; report["z_min_raw"] = z0
    report["board_mtl"] = ns.board_mtl; report["keep_pins"] = bool(ns.keep_pins)
    (out_dir / (ns.name + "_export_report.json")).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print("OK  z 平移 %.3f mm（板底 = z0）" % (-z0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
