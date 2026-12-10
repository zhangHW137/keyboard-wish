#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""重建原理图页（只做 Source 操作）：清空导线与器件（保留图框）→ 按放置清单重放 → 按位号读回核验。

什么时候用：
  - 分区布局调整后（zone_layout.py 产出新的放置清单）
  - 有器件被 update() 变成「空壳」（DRC 报 MISSDEVICE / MISSFOOTPRINT）
不要用 update 移动器件：它返回 ok:true 却会清空 component.uuid / footprint.uuid。

多页（2026-12-09 #48）：
  --placement 接受【多份】放置清单（每页一份），按页依次重建。
  单份时行为与旧版完全一致（旧命令不用改）。
  ⚠ 每页重建前必须 ensure_sch_active：清空走 sch_PrimitiveWire/Component.getAll()，
    这两个接口【没有页参数、取当前激活页】（Component.getAll 虽有 allSchematicPages，
    但官方文档明写「不会主动加载未打开的图页」）。不激活就会清到别的页上。

成功判据（2026-12-09 #48 加固）：
  旧判据 placed == len(items) 抓不到【静默改名】——实测第二页放 SW00 而 P1 已有同名件时，
  编辑器悄悄改成 SW1，add 仍返回 ok、placed 照样 +1。结果图上位号是错的而脚本全绿。
  现在要求 readback.ok == len(items) 且 readback.mismatched 为空（按位号查回 + 坐标比对）。

完整流程（顺序不能乱）：
  create_sch_page.py（建页）→ rebuild_sch.py → wire_sch.py → decorate_sch.py（标题+边框，旧图元 API）
  → verify_sch.py（几何）→ sch_drc.py（官方 DRC）→ render_sch.py（留档）
  几何校验 + DRC 都过才算完成。

用法：
  python rebuild_sch.py --session <id> --placement 放置清单_P1.json [放置清单_P2.json ...] [--out 返回.json]
      放置清单 = zone_layout.py 的输出（--out 或 --pages-out-dir）
退出码：0 全部页成功；1 有页失败；2 参数错误 / 中止（未改动任何图元）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import CliError, find_cli, invoke  # noqa: E402
from ensure_sch_active import ensure_sch_active  # noqa: E402

JS = (HERE / "js" / "rebuild_sch.js").read_text(encoding="utf-8")
NEED_KEYS = ("projectId", "schematicName")
ITEM_KEYS = ("libraryUuid", "name", "x", "y", "designator")


def _load_plan(path: str) -> dict:
    """读一份放置清单 -> {projectId, schematicName, pageName, items}。缺必需键抛 ValueError。"""
    pl = json.loads(Path(path).read_text(encoding="utf-8"))
    items = pl["items"] if isinstance(pl, dict) else pl
    if not isinstance(pl, dict) or any(k not in pl for k in NEED_KEYS):
        raise ValueError(f"{path}：顶层缺 {'/'.join(NEED_KEYS)}")
    if not pl.get("pageName"):
        raise ValueError(f"{path}：顶层缺 pageName（多页重建靠它分页）")
    if not isinstance(items, list) or not items:
        raise ValueError(f"{path}：items 为空")
    return {"projectId": pl["projectId"], "schematicName": pl["schematicName"],
            "pageName": pl["pageName"], "items": items}


def _ok(x) -> bool:
    return isinstance(x, dict) and x.get("ok") is True


def _persist_ok(p) -> bool:
    return isinstance(p, dict) and (p.get("ok") is True or p.get("notApplicable") is True)


def rebuild_page(cli, session, plan: dict) -> dict:
    """重建一页，返回 {ok, pageName, detail}。ok=False 时 detail 说明原因。"""
    page = plan["pageName"]
    # 1) 激活本页：清空用的是「当前激活页」语义的图元读接口
    try:
        act = ensure_sch_active(cli, session, page_name=page)
    except CliError as exc:
        return {"ok": False, "pageName": page, "detail": {"abort": "图页未激活：" + str(exc)}}
    args = {"projectId": plan["projectId"], "schematicName": plan["schematicName"], "pageName": page,
            "items": [{k: it[k] for k in ITEM_KEYS} for it in plan["items"]]}
    r = invoke(cli, session, JS, args=args, timeout_ms=300000)
    r["activated"] = {k: act.get(k) for k in ("tabId", "parts", "wires")}
    if r.get("abort"):
        return {"ok": False, "pageName": page, "detail": r, "abort": r["abort"]}
    b = r.get("barriers") or {}
    rb = r.get("readback") or {}
    mism = rb.get("mismatched") or []
    ok = (not r.get("failed") and r.get("placed") == len(plan["items"])
          and _persist_ok(b.get("persist")) and _ok(b.get("afterRemove")) and _ok(b.get("afterAdd"))
          and rb.get("ok") == len(plan["items"]) and not mism)
    return {"ok": ok, "pageName": page, "detail": r}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--placement", required=True, nargs="+",
                    help="放置清单 JSON。多页给多份（每页一份），按给定顺序依次重建")
    ap.add_argument("--out", default=None, help="返回值存档（多页时为 {页名: 返回}）")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)

    plans = []
    for p in ns.placement:
        try:
            plans.append(_load_plan(p))
        except (ValueError, KeyError, json.JSONDecodeError) as exc:
            print(f"输入错误：{exc}", file=sys.stderr)
            return 2
    # 多份清单必须同工程同原理图，否则是拿错了文件
    base = (plans[0]["projectId"], plans[0]["schematicName"])
    for p, pl in zip(ns.placement[1:], plans[1:]):
        if (pl["projectId"], pl["schematicName"]) != base:
            print(f"输入错误：{p} 的 projectId/schematicName 与第一份不同"
                  f"（{pl['projectId'][:8]}…/{pl['schematicName']} ≠ {base[0][:8]}…/{base[1]}）", file=sys.stderr)
            return 2
    pages = [pl["pageName"] for pl in plans]
    if len(set(pages)) != len(pages):
        print(f"输入错误：页名重复 {pages}", file=sys.stderr)
        return 2

    cli = find_cli(ns.cli)
    results, all_ok = {}, True
    for pl in plans:
        n = len(pl["items"])
        print(f"=== 页 {pl['pageName']}（{n} 颗）===")
        res = rebuild_page(cli, ns.session, pl)
        results[pl["pageName"]] = res
        d = res["detail"]
        if res.get("abort"):
            print("中止（未改动任何图元）：" + res["abort"], file=sys.stderr)
            all_ok = False
            break
        rb = d.get("readback") or {}
        print(f"清除导线 {d.get('removedWires')}，清除器件 {d.get('removedParts')}；放置 {d.get('placed')}/{n}"
              f"；读回 {rb.get('ok')}/{n}"
              + (f"（不符 {len(rb.get('mismatched') or [])}）" if rb.get("mismatched") else ""))
        b = d.get("barriers") or {}
        print(f"屏障：画布(清空后) {'ok' if _ok(b.get('afterRemove')) else '✗'}"
              f"  画布(放置后) {'ok' if _ok(b.get('afterAdd')) else '✗'}"
              f"  磁盘 {'ok' if _persist_ok(b.get('persist')) else '✗'}")
        for x in (d.get("failed") or [])[:10]:
            print("  失败：", json.dumps(x, ensure_ascii=False), file=sys.stderr)
        for x in (rb.get("mismatched") or [])[:10]:
            print("  读回不符：", json.dumps(x, ensure_ascii=False), file=sys.stderr)
        if not res["ok"]:
            all_ok = False
            print(f"页 {pl['pageName']} 重建未成功 ❌", file=sys.stderr)
    if ns.out:
        Path(ns.out).write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print("重建结果：", "成功 ✅（磁盘文件仍须用 md5 变化独立核验）" if all_ok else "有页失败 ❌")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
