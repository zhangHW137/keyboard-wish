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
    ok, why = judge_rebuild(r, len(plan["items"]))
    return {"ok": ok, "pageName": page, "detail": r, "why": why}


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
    # 多份清单必须同工程同原理图、页名不重复（zip 会静默截短、页名重复会互相覆盖）
    probs = check_plans(plans, ns.placement)
    for x in probs:
        print("输入错误：" + x, file=sys.stderr)
    if probs:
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


# ---------------------------------------------------------------------------
# 纯逻辑（可离线 selftest）：本页成功判据 + 多份清单一致性
# ---------------------------------------------------------------------------
def judge_rebuild(r: dict, n_items: int):
    """由 JS 返回值判定本页重建是否成功，返回 (ok, 未过原因列表)。

    2026-12-09 #48 加固：旧判据只有 placed == len(items)，抓不到【静默改名】——
    第二页放 SW00 而 P1 已有同名件时，编辑器悄悄改成 SW1，add 仍返回 ok、placed 照样 +1。
    图上位号是错的而脚本全绿。所以必须按位号读回：readback.ok == n_items 且 mismatched 为空。
    """
    b = r.get("barriers") or {}
    rb = r.get("readback") or {}
    mism = rb.get("mismatched") or []
    why = []
    if r.get("failed"):
        why.append("有器件放置失败 %d 颗" % len(r["failed"]))
    if r.get("placed") != n_items:
        why.append("placed %s ≠ items %d" % (r.get("placed"), n_items))
    if not _persist_ok(b.get("persist")):
        why.append("磁盘屏障未过")
    if not _ok(b.get("afterRemove")):
        why.append("清空后画布屏障未过")
    if not _ok(b.get("afterAdd")):
        why.append("放置后画布屏障未过")
    if rb.get("ok") != n_items:
        why.append("按位号读回 %s ≠ items %d" % (rb.get("ok"), n_items))
    if mism:
        why.append("读回不符 %d 颗：%s" % (len(mism), [m.get("designator") for m in mism][:5]))
    return (not why), why


def check_plans(plans: list, paths: list) -> list:
    """多份放置清单的一致性：同工程同原理图、页名不重复。返回问题列表（空 = 通过）。

    为什么要查：zip 会静默截短，页名重复时后一页的结果会覆盖前一页，
    projectId 不同则说明拿错了工程——两种都是「命令成功但改错对象」。
    """
    probs = []
    base = (plans[0]["projectId"], plans[0]["schematicName"])
    for p, pl in zip(paths[1:], plans[1:]):
        cur = (pl["projectId"], pl["schematicName"])
        if cur != base:
            probs.append("%s 的 projectId/schematicName 与第一份不同（%s/%s ≠ %s/%s）" % (
                p, cur[0][:8], cur[1], base[0][:8], base[1]))
    pages = [pl["pageName"] for pl in plans]
    if len(set(pages)) != len(pages):
        probs.append("页名重复 %s" % (pages,))
    return probs


# ---------------------------------------------------------------------------
# selftest（登记式，分母 = 登记条数）
# ---------------------------------------------------------------------------
def _selftest() -> int:
    cases = []

    def case(name, fn):
        cases.append((name, fn))

    def expect(cond, msg=""):
        return (True, "") if cond else (False, msg or "条件为假")

    def mk(placed=3, failed=None, persist=None, after_remove=None, after_add=None, rb_ok=3, mism=None):
        return {"placed": placed, "failed": failed or [],
                "barriers": {"persist": persist if persist is not None else {"ok": True},
                             "afterRemove": after_remove if after_remove is not None else {"ok": True},
                             "afterAdd": after_add if after_add is not None else {"ok": True}},
                "readback": {"ok": rb_ok, "mismatched": mism or []}}

    import json as _json
    import shutil
    import tempfile
    td = Path(tempfile.mkdtemp(prefix="rebuild_sch_selftest_"))

    def w(name, obj):
        p = td / name
        p.write_text(_json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        return str(p)

    def raises(fn):
        try:
            fn()
        except ValueError as exc:
            return str(exc)
        return None

    def plan(pid="PID", sch="Schematic1", page="P1", items=None):
        d = {"projectId": pid, "schematicName": sch, "pageName": page}
        if items is not None:
            d["items"] = items
        return d

    try:
        case("R1 全部正常：判定成功", lambda: expect(judge_rebuild(mk(), 3)[0],
                                                    "得到 %s" % (judge_rebuild(mk(), 3),)))

        # 核心：静默改名 —— placed 满、屏障全 ok，但按位号读回少一颗
        def _r2():
            ok, why = judge_rebuild(mk(rb_ok=2, mism=[{"designator": "SW00", "kind": "not_found"}]), 3)
            return expect((not ok) and any("读回不符" in x for x in why)
                          and any("SW00" in x for x in why), "ok=%s why=%s" % (ok, why))
        case("R2 静默改名（读回少一颗）：判失败并点名", _r2)

        # 只数 readback.ok 会漏：ok 数相等但 mismatched 非空
        def _r3():
            ok, why = judge_rebuild(mk(rb_ok=3, mism=[{"designator": "SW01", "kind": "position"}]), 3)
            return expect((not ok) and any("读回不符" in x for x in why), "ok=%s why=%s" % (ok, why))
        case("R3 readback.ok 相等但 mismatched 非空：仍判失败（只数 ok 会漏）", _r3)

        # R2b：数量检查的【独立】判别力。R2 同时给了 rb_ok=2 与 mismatched 非空，
        # 两个检查互相遮蔽（反向变异 MR1 实测漏网）。这里把 mismatched 清空，
        # 只剩「数量对不上」这一条线索 —— 对应 JS 漏 push mismatched 的情形。
        def _r2b():
            ok, why = judge_rebuild(mk(rb_ok=2, mism=[]), 3)
            return expect((not ok) and any("按位号读回" in x for x in why),
                          "ok=%s why=%s" % (ok, why))
        case("R2b 读回数量不足但 mismatched 为空（JS 漏 push）：数量检查独立拦下", _r2b)

        case("R4 placed 不足：判失败", lambda: expect(
            not judge_rebuild(mk(placed=2), 3)[0], ""))
        case("R5 有放置失败记录：判失败", lambda: expect(
            not judge_rebuild(mk(failed=[{"designator": "U1"}]), 3)[0], ""))
        case("R6 persist notApplicable：仍算过", lambda: expect(
            judge_rebuild(mk(persist={"notApplicable": True}), 3)[0], ""))
        case("R7 persist ok=False：判失败", lambda: expect(
            not judge_rebuild(mk(persist={"ok": False}), 3)[0], ""))
        case("R8 清空后屏障未过：判失败", lambda: expect(
            not judge_rebuild(mk(after_remove={"ok": False}), 3)[0], ""))
        case("R9 放置后屏障未过：判失败", lambda: expect(
            not judge_rebuild(mk(after_add={"ok": False}), 3)[0], ""))

        # ---- _load_plan 输入校验 ----
        good = w("good.json", plan(items=[{"designator": "U1", "x": 1, "y": 2}]))
        no_page = w("nopage.json", {"projectId": "PID", "schematicName": "S", "items": [{"designator": "U1"}]})
        no_pid = w("nopid.json", {"schematicName": "S", "pageName": "P1", "items": [{"designator": "U1"}]})
        empty = w("empty.json", plan(items=[]))

        case("R10 _load_plan 正常：返回四键", lambda: expect(
            sorted(_load_plan(good)) == ["items", "pageName", "projectId", "schematicName"],
            "得到 %s" % (sorted(_load_plan(good)),)))
        case("R11 _load_plan 缺 pageName：拦下", lambda: expect(
            raises(lambda: _load_plan(no_page)) is not None
            and "pageName" in raises(lambda: _load_plan(no_page)), ""))
        case("R12 _load_plan 缺 projectId：拦下", lambda: expect(
            raises(lambda: _load_plan(no_pid)) is not None, ""))
        case("R13 _load_plan items 为空：拦下", lambda: expect(
            raises(lambda: _load_plan(empty)) is not None
            and "items" in raises(lambda: _load_plan(empty)), ""))

        # ---- check_plans 多份一致性 ----
        p1, p2 = _load_plan(good), _load_plan(good)
        p2 = dict(p2, pageName="P2")
        case("R14 check_plans 两页正常：无问题", lambda: expect(
            check_plans([p1, p2], ["a", "b"]) == [], "得到 %s" % (check_plans([p1, p2], ["a", "b"]),)))
        case("R15 check_plans 页名重复：拦下", lambda: expect(
            any("页名重复" in x for x in check_plans([p1, dict(p1)], ["a", "b"])), ""))
        case("R16 check_plans projectId 不同：拦下", lambda: expect(
            any("projectId" in x for x in check_plans([p1, dict(p2, projectId="OTHER")], ["a", "b"])), ""))
        case("R17 check_plans schematicName 不同：拦下", lambda: expect(
            any("schematicName" in x for x in check_plans([p1, dict(p2, schematicName="Other")], ["a", "b"])), ""))

        n_ok = 0
        for name, fn in cases:
            try:
                ok, msg = fn()
            except Exception as exc:                  # noqa: BLE001
                ok, msg = False, "异常 %s: %s" % (type(exc).__name__, exc)
            n_ok += bool(ok)
            print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name, ("  <- " + msg) if not ok else ""))
    finally:
        shutil.rmtree(td, ignore_errors=True)
    print("rebuild_sch selftest %d/%d" % (n_ok, len(cases)))
    return 0 if n_ok == len(cases) else 1


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    sys.exit(main())
