#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""修正 PCB 器件的 3D 模型平移（属性 `3D Model Transform`），让 3D 模型轴心落到封装真实轴心上。

为什么需要（2026-12-07，用户看 3D 图发现「按键整体偏下」）：
  商城库把 3D 模型挂在**器件**上，偏移存在器件属性 `3D Model Transform`（9 个数：尺寸×3, 旋转×3, 平移×3，单位 mil），
  不在封装源码里（封装源码里没有任何 3D 图元）。12-06 把封装方框从假中心 (25,-150) 归位到轴心 (-25.039,+150.039) 时，
  这个属性没跟着改 → 模型仍按旧假中心摆放，偏 (50,-300) mil = (1.27,-7.62) mm。
  `fix_mx_footprint.py` 的 importChanges(force) 也不会刷新它（它从原理图/器件库带入，与封装图元无关）。

原理：模型原点在封装原点 (0,0) 附近（实测：旧平移 (24.409,-150.59) 时模型轴心落在 (−0.63,−0.55) mil ≈ 封装原点）。
  要让模型轴心 = 真实轴心 AX，平移就 = AX。即 tx=-25.039, ty=+150.039。
  ⚠ 第一次我算成 (+25.039,-150.039)——把「平移 + NPTH 偏置 ≈ 0」误读成「模型已在假中心」。方向反了，且与旧值只差 0.02mm，
  改了等于没改。教训：**修正值必须用渲染图验证**，代数自洽 ≠ 几何正确（shot_3d.py 正俯视）。

做法（全部走 EDA API，`PCB_PrimitiveComponent.modify(id, {otherProperty})`，其它属性原样保留）：
  1. 读每颗目标器件的 otherProperty，解析 Transform 的 9 个字段；
  2. 只改第 7、8 位（平移 x/y），尺寸、旋转、z 平移不动；
  3. 写回 → 重新 get 回读 → 断言：字段数 9、非目标字段逐项相等、目标字段 = 期望、**非目标器件的 Transform 一个没变**；
  4. --apply 才 save；验收必须在新会话里重读（本脚本 --verify）。
用法：
  python fix_3d_model_offset.py --project <.eprj3> --designator-regex '^SW\d\d$' --tx -25.039 --ty 150.039 --out report.json [--apply]
  python fix_3d_model_offset.py --project <.eprj3> --designator-regex '^SW\d\d$' --tx -25.039 --ty 150.039 --verify --out report.json
退出码：0 成功（或 --verify 全部一致）；1 有失败；2 参数错误。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import CliError, find_cli, open_session, close_session, invoke  # noqa: E402
from ensure_pcb_active import ensure_pcb_active  # noqa: E402

KEY = "3D Model Transform"

JS = r"""
const a = __CLI__.args;
const out = { targets: [], others: {}, errors: [], saved: null };
const parse = s => String(s).split(',').map(Number);
const fmt = v => v.map(n => String(n)).join(',');
const cs = await eda.pcb_PrimitiveComponent.getAll();
const re = new RegExp(a.re);
for (const c of cs) {
  const d = c.getState_Designator() || '';
  const id = c.getState_PrimitiveId();
  const p = await eda.pcb_PrimitiveComponent.get(id);
  const op = p.otherProperty || {};
  const tf = op[a.key];
  if (!re.test(d)) { out.others[d] = tf; continue; }       // 非目标：记下原值，验收时比对
  if (tf === undefined) { out.errors.push(d + ': 无 ' + a.key + ' 属性（器件未关联 3D 模型？）'); continue; }
  const before = parse(tf);
  if (before.length !== 9) { out.errors.push(d + ': Transform 字段数 ' + before.length + ' ≠ 9: ' + tf); continue; }
  const want = before.slice(); want[6] = a.tx; want[7] = a.ty;
  if (a.verify) { out.targets.push({ d, tf, ok: before[6] === a.tx && before[7] === a.ty }); continue; }
  const op2 = Object.assign({}, op); op2[a.key] = fmt(want);
  await eda.pcb_PrimitiveComponent.modify(id, { otherProperty: op2 });
  const q = await eda.pcb_PrimitiveComponent.get(id);
  const after = parse((q.otherProperty || {})[a.key]);
  const sameOthers = before.every((v, i) => i === 6 || i === 7 || v === after[i]);
  out.targets.push({ d, before: tf, after: (q.otherProperty || {})[a.key], ok: after.length === 9 && after[6] === a.tx && after[7] === a.ty && sameOthers && Object.keys(q.otherProperty || {}).length === Object.keys(op).length });
}
if (a.apply) { try { out.saved = await eda.pcb_Document.save(); } catch (e) { out.saved = 'ERR ' + e.message; } }
return out;
"""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", required=True)
    ap.add_argument("--designator-regex", required=True)
    ap.add_argument("--tx", type=float, required=True)
    ap.add_argument("--ty", type=float, required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--apply", action="store_true", help="写盘保存（默认只改内存并回读，关会话即丢弃）")
    ap.add_argument("--verify", action="store_true", help="只读验收：新会话里重读，不修改")
    ns = ap.parse_args(argv)
    cli = find_cli(None)
    sid = open_session(cli, path=str(Path(ns.project).resolve()), headless=True)
    try:
        ensure_pcb_active(cli, sid)
        r = invoke(cli, sid, JS, args={"re": ns.designator_regex, "tx": ns.tx, "ty": ns.ty, "apply": ns.apply, "verify": ns.verify, "key": KEY})
        r["mode"] = "verify" if ns.verify else ("apply" if ns.apply else "dry-run")
        r["expect"] = {"tx": ns.tx, "ty": ns.ty}
        Path(ns.out).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
        bad = [t for t in r["targets"] if not t["ok"]]
        print("mode=%s targets=%d ok=%d bad=%d errors=%d saved=%s others=%d" % (
            r["mode"], len(r["targets"]), len(r["targets"]) - len(bad), len(bad), len(r["errors"]), r["saved"], len(r["others"])))
        for t in bad[:10]:
            print("  BAD", json.dumps(t, ensure_ascii=False))
        for e in r["errors"][:10]:
            print("  ERR", e)
        return 0 if (r["targets"] and not bad and not r["errors"] and (r["saved"] is True if ns.apply else True)) else 1
    except CliError as exc:
        print("[FAIL]", exc, file=sys.stderr)
        return 1
    finally:
        close_session(cli, sid)


if __name__ == "__main__":
    sys.exit(main())
