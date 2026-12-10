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
# 传给 JS 的字段白名单。2026-12-10 独立审查 M-18：旧白名单只有 5 个键，
# zone_layout 产出的 symbolUuid / lcsc / rotation / mirror 被【静默丢弃】、无任何输出，
# 器件按默认姿态放置而布局预期不是这样。改为「不静默丢」：不在白名单的键一律报出来。
ITEM_KEYS = ("libraryUuid", "name", "x", "y", "designator")
# 已知的、不该传给 add 的键（说明它们为什么不在白名单里，出现在清单里不算意外）
KNOWN_DROP = {"zone": "区块归属，add 不认", "page": "页归属，由 pageName 决定",
              "symbolUuid": "add 按 libraryUuid+name 解析 Device，symbolUuid 冗余",
              "lcsc": "仅供 check_placement_names 核对 name"}
# 姿态键：一旦清单里出现，说明布局真要改朝向 —— 必须显式报错而不是默默按默认放
POSE_KEYS = ("rotation", "mirror")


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
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            raise ValueError(f"{path}：items[{i}] 不是对象")
        miss = [k for k in ITEM_KEYS if k not in it]
        if miss:
            # 旧写法在 rebuild_page 里直接 it[k] -> 未捕获 KeyError rc=1（应为 2）
            raise ValueError(f"{path}：items[{i}]（{it.get('designator', '?')}）缺 {'/'.join(miss)}")
    return {"projectId": pl["projectId"], "schematicName": pl["schematicName"],
            "pageName": pl["pageName"], "items": items}


def _ok(x) -> bool:
    return isinstance(x, dict) and x.get("ok") is True


def _persist_ok(p) -> bool:
    return isinstance(p, dict) and (p.get("ok") is True or p.get("notApplicable") is True)


def check_item_keys(items: list, path: str = "") -> list:
    """清单里出现白名单外的键时返回问题列表（空 = 通过）。

    为什么要报而不是静默丢（2026-12-10 M-18）：
      旧白名单只留 5 个键，symbolUuid / lcsc / rotation / mirror 被丢掉且无任何输出。
      「器件朝向与分区设计不符」这件事没有任何地方会报出来。
    姿态键（rotation / mirror）直接判失败：清单说要转，脚本却按默认放，
    属于「命令成功但改错对象」，必须由用户决定是加接口支持还是改清单。
    其它未知键只警告（打印出来），不阻断。
    """
    probs = []
    unknown = {}
    for it in items:
        for k in it:
            if k in ITEM_KEYS or k in KNOWN_DROP:
                continue
            unknown.setdefault(k, []).append(it.get("designator", "?"))
    for k, des in sorted(unknown.items()):
        if k in POSE_KEYS:
            probs.append("%s：清单含姿态键 %s（%s 等 %d 颗）——本脚本不传姿态，会按默认朝向放置。"
                         "请先确认 add 是否支持该参数，或从清单里去掉" % (path, k, des[0], len(des)))
        else:
            probs.append("%s：清单含未知键 %s（%s 等 %d 颗），不会传给 EDA" % (path, k, des[0], len(des)))
    return probs


def rebuild_page(cli, session, plan: dict) -> dict:
    """重建一页，返回 {ok, pageName, detail}。ok=False 时 detail 说明原因。"""
    page = plan["pageName"]
    # 1) 激活本页：清空用的是「当前激活页」语义的图元读接口
    try:
        act = ensure_sch_active(cli, session, page_name=page)
    except CliError as exc:
        # 2026-12-10 M-01：abort 必须放在【顶层】。旧写法只放在 detail 里，
        # main() 读 res.get("abort") 取不到 -> 打印「清除 None…」误导，且不 break 继续跑下一页。
        return {"ok": False, "pageName": page, "abort": "图页未激活：" + str(exc),
                "detail": {"abort": "图页未激活：" + str(exc)}}
    args = {"projectId": plan["projectId"], "schematicName": plan["schematicName"], "pageName": page,
            "items": [{k: it[k] for k in ITEM_KEYS} for it in plan["items"]]}
    try:
        r = invoke(cli, session, JS, args=args, timeout_ms=300000)
    except CliError as exc:
        return {"ok": False, "pageName": page, "abort": "写入调用失败：" + str(exc),
                "detail": {"abort": "写入调用失败：" + str(exc)}}
    if not isinstance(r, dict):
        return {"ok": False, "pageName": page, "abort": "JS 返回不是对象：%r" % (r,),
                "detail": {"abort": "JS 返回不是对象"}}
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
        except (ValueError, KeyError, json.JSONDecodeError, OSError) as exc:
            print(f"输入错误：{exc}", file=sys.stderr)
            return 2
    # 多份清单必须同工程同原理图、页名不重复、页内位号不重复
    probs = check_plans(plans, ns.placement)
    for pl, p in zip(plans, ns.placement):
        probs.extend(check_item_keys(pl["items"], p))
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
            # abort = 未改动任何图元（或改动不可信），必须 break，不能继续跑下一页
            print("中止（未改动任何图元）：" + str(res["abort"]), file=sys.stderr)
            all_ok = False
            break
        rb = d.get("readback") or {}
        print(f"清除导线 {d.get('removedWires')}/{d.get('wireTotal')}，"
              f"清除器件 {d.get('removedParts')}/{d.get('partTotal')}；放置 {d.get('placed')}/{n}"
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
        for x in (res.get("why") or [])[:10]:
            print("  未过原因：", x, file=sys.stderr)
        if not res["ok"]:
            all_ok = False
            print(f"页 {pl['pageName']} 重建未成功 ❌", file=sys.stderr)
    if ns.out:
        try:
            Path(ns.out).write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError as exc:
            print("存档写不出（--out %s）：%s" % (ns.out, exc), file=sys.stderr)
            return 2
    print("重建结果：", "成功 ✅（磁盘文件仍须用 md5 变化独立核验）" if all_ok else "有页失败 ❌")
    # 中止（未改动任何图元）返回 2，与「有页失败」rc 1 区分开
    if not all_ok and any(r.get("abort") for r in results.values()):
        return 2
    return 0 if all_ok else 1


# ---------------------------------------------------------------------------
# 纯逻辑（可离线 selftest）：本页成功判据 + 多份清单一致性
# ---------------------------------------------------------------------------
def judge_rebuild(r: dict, n_items: int):
    """由 JS 返回值判定本页重建是否成功，返回 (ok, 未过原因列表)。

    2026-12-09 #48 加固：旧判据只有 placed == len(items)，抓不到【静默改名】——
    第二页放 SW00 而 P1 已有同名件时，编辑器悄悄改成 SW1，add 仍返回 ok、placed 照样 +1。
    图上位号是错的而脚本全绿。所以必须按位号读回：readback.ok == n_items 且 mismatched 为空。

    2026-12-10 独立审查补两条：
      · S-08：JS 的 persist 判据已改成与 _persist_ok 一致（ok 或 notApplicable 算过），
        这里仍要求 failed 为空 —— 两侧不再矛盾。
      · M-03：removedWires/removedParts 从不参与判定，「清除 0 根、清除 0 颗」也判成功，
        残图叠加新图。现在与 wireTotal/partTotal 比：读回多少就应清掉多少。
        JS 没给 total（旧版返回）时跳过这一项，不猜。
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
    # 清空是否彻底：JS 给了 total 才判（没给就不猜，避免旧返回形态被误判）
    for got_key, total_key, label in (("removedWires", "wireTotal", "导线"),
                                      ("removedParts", "partTotal", "器件")):
        total = r.get(total_key)
        if isinstance(total, int) and r.get(got_key) != total:
            why.append("%s清除 %s ≠ 图上原有 %d（旧图元会残留叠加新图）"
                       % (label, r.get(got_key), total))
    return (not why), why


def check_plans(plans: list, paths: list) -> list:
    """多份放置清单的一致性：同工程同原理图、页名不重复、页内位号不重复。返回问题列表（空 = 通过）。

    为什么要查：zip 会静默截短，页名重复时后一页的结果会覆盖前一页，
    projectId 不同则说明拿错了工程——两种都是「命令成功但改错对象」。

    2026-12-10 独立审查 S-05：页内位号重复必须拦。
      旧 check_plans 只查 projectId/schematicName/页名，不查位号。
      清单里同一页出现两个 U1 时：第二次 add 被编辑器【静默改名】，
      而 readback 按 designator 查两次都命中第一颗 -> mismatched 为空 -> 全绿 exit 0。
      「静默改名」这个已知事故在清单侧根本没有守卫。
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
    for p, pl in zip(paths, plans):
        des = [it.get("designator") for it in pl["items"]]
        dup = sorted({d for d in des if des.count(d) > 1})
        if dup:
            probs.append("%s（页 %s）页内位号重复 %s —— 第二次 add 会被编辑器静默改名，"
                         "读回按位号查两次都命中第一颗，判不出错" % (p, pl["pageName"], dup))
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

    def mk(placed=3, failed=None, persist=None, after_remove=None, after_add=None, rb_ok=3, mism=None,
           removed_wires=None, removed_parts=None, wire_total=None, part_total=None):
        d = {"placed": placed, "failed": failed or [],
             "barriers": {"persist": persist if persist is not None else {"ok": True},
                          "afterRemove": after_remove if after_remove is not None else {"ok": True},
                          "afterAdd": after_add if after_add is not None else {"ok": True}},
             "readback": {"ok": rb_ok, "mismatched": mism or []}}
        if wire_total is not None:
            d["wireTotal"] = wire_total
            d["removedWires"] = wire_total if removed_wires is None else removed_wires
        if part_total is not None:
            d["partTotal"] = part_total
            d["removedParts"] = part_total if removed_parts is None else removed_parts
        return d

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
        # 夹具必须带全 ITEM_KEYS：M-19 修复后 _load_plan 会校验每个 item 的必需键
        def it(d, x=1, y=2):
            return {"designator": d, "libraryUuid": "L", "name": "N", "x": x, "y": y}

        good = w("good.json", plan(items=[it("U1")]))
        no_page = w("nopage.json", {"projectId": "PID", "schematicName": "S", "items": [it("U1")]})
        no_pid = w("nopid.json", {"schematicName": "S", "pageName": "P1", "items": [it("U1")]})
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

        # ---- S-05：页内位号重复必须拦（2026-12-10 独立审查）----
        def _r18():
            dup_plan = dict(p1, items=[{"designator": "U1", "libraryUuid": "L", "name": "N", "x": 1, "y": 2},
                                       {"designator": "U1", "libraryUuid": "L", "name": "N", "x": 3, "y": 4}])
            probs = check_plans([dup_plan], ["a"])
            return expect(len(probs) == 1 and "位号重复" in probs[0] and "U1" in probs[0]
                          and "静默改名" in probs[0], "probs=%s" % (probs,))
        case("R18 check_plans 页内位号重复：拦下并说明会静默改名（S-05）", _r18)

        def _r19():
            # 位号不重复时不得误报
            ok_plan = dict(p1, items=[{"designator": "U1", "libraryUuid": "L", "name": "N", "x": 1, "y": 2},
                                      {"designator": "U2", "libraryUuid": "L", "name": "N", "x": 3, "y": 4}])
            return expect(check_plans([ok_plan], ["a"]) == [],
                          "不重复却报：%s" % (check_plans([ok_plan], ["a"]),))
        case("R19 check_plans 位号不重复：不误报", _r19)

        # ---- S-08：notApplicable 两侧判据必须一致 ----
        def _r20():
            # JS 的【真实】返回形态：notApplicable 时 JS 不再 push failed（已改），
            # 旧 selftest R6 构造的是 failed=[] + notApplicable —— 那是 JS 永远不会返回的形态。
            # 这条钉住「JS 真实形态 -> judge_rebuild」这条链路。
            real = mk(persist={"notApplicable": True})
            ok, why = judge_rebuild(real, 3)
            return expect(ok and why == [], "JS 真实形态被判失败：why=%s" % (why,))
        case("R20 JS 真实形态（notApplicable 且 failed 空）：判成功（S-08）", _r20)

        def _r21():
            # 反向：persist 既非 ok 也非 notApplicable 时，JS 会 push failed —— 两侧一致判失败
            bad = mk(persist={"ok": False}, failed=[{"step": "persist"}])
            ok, why = judge_rebuild(bad, 3)
            return expect((not ok) and any("放置失败" in x for x in why)
                          and any("磁盘屏障" in x for x in why), "ok=%s why=%s" % (ok, why))
        case("R21 persist 失败：JS 与 Python 两侧一致判失败", _r21)

        # ---- M-03：清空计数必须参与判定 ----
        def _r22():
            # 清除 0 根 / 0 颗而图上原有 2/2 -> 残图叠加新图，旧写法判成功
            r = mk(wire_total=2, removed_wires=0, part_total=2, removed_parts=0)
            ok, why = judge_rebuild(r, 3)
            return expect((not ok) and any("导线清除" in x for x in why)
                          and any("器件清除" in x for x in why), "ok=%s why=%s" % (ok, why))
        case("R22 清空不彻底（清除 0/2）：判失败并点名残留（M-03）", _r22)

        def _r23():
            # 清空彻底时不误报
            r = mk(wire_total=2, removed_wires=2, part_total=2, removed_parts=2)
            ok, why = judge_rebuild(r, 3)
            return expect(ok and why == [], "清空彻底却报：why=%s" % (why,))
        case("R23 清空彻底（2/2）：不误报", _r23)

        def _r24():
            # JS 没给 total（旧版返回形态）时跳过这一项，不猜
            r = mk()   # 无 wireTotal / partTotal
            ok, why = judge_rebuild(r, 3)
            return expect(ok and not any("清除" in x for x in why), "没给 total 却判了：why=%s" % (why,))
        case("R24 JS 未给 total：跳过清空检查，不猜", _r24)

        # ---- M-18：白名单外的键不得静默丢 ----
        def _r25():
            items = [{"designator": "U1", "libraryUuid": "L", "name": "N", "x": 1, "y": 2,
                      "rotation": 90}]
            probs = check_item_keys(items, "a.json")
            return expect(len(probs) == 1 and "rotation" in probs[0] and "姿态" in probs[0],
                          "probs=%s" % (probs,))
        case("R25 清单含 rotation：判失败并说明会按默认朝向放（M-18）", _r25)

        def _r26():
            items = [{"designator": "U1", "libraryUuid": "L", "name": "N", "x": 1, "y": 2,
                      "symbolUuid": "U", "lcsc": "C123", "zone": "power", "page": "P1"}]
            return expect(check_item_keys(items, "a.json") == [],
                          "已知键被误报：%s" % (check_item_keys(items, "a.json"),))
        case("R26 清单含 symbolUuid/lcsc/zone/page（已知不传的键）：不误报", _r26)

        def _r27():
            items = [{"designator": "U1", "libraryUuid": "L", "name": "N", "x": 1, "y": 2,
                      "weirdKey": 1}]
            probs = check_item_keys(items, "a.json")
            return expect(len(probs) == 1 and "weirdKey" in probs[0] and "不会传给 EDA" in probs[0],
                          "probs=%s" % (probs,))
        case("R27 清单含完全未知的键：报出来而不是静默丢（M-18）", _r27)

        # ---- M-19：item 缺必需键不能 KeyError ----
        def _r28():
            bad = w("baditem.json", plan(items=[{"designator": "U1", "x": 1, "y": 2}]))
            msg = raises(lambda: _load_plan(bad))
            return expect(msg is not None and "libraryUuid" in msg and "name" in msg, "msg=%s" % (msg,))
        case("R28 item 缺 libraryUuid/name：_load_plan 拦下而非 KeyError（M-19）", _r28)

        # ---- main() 层端到端 ----
        import e2e_stub
        mod = sys.modules[__name__]

        def _r29():
            # S-05 在 main() 层：清单内位号重复 -> rc=2 且一次 EDA 都不调
            p = w("dup.json", plan(items=[{"designator": "U1", "libraryUuid": "L", "name": "N", "x": 1, "y": 2},
                                           {"designator": "U1", "libraryUuid": "L", "name": "N", "x": 3, "y": 4}]))
            rc, out, err, calls, exc = e2e_stub.run_main(mod, ["--session", "S", "--placement", p],
                                                         invoke_ret=mk())
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 2 and len(calls) == 0 and "位号重复" in err,
                          "rc=%s calls=%d err=%s" % (rc, len(calls), err[-300:]))
        case("R29 main() 清单内位号重复：rc=2 且一次 EDA 都不调（S-05）", _r29)

        def _r30():
            # M-01：ensure_sch_active 抛 CliError -> 顶层有 abort、break 不跑下一页、rc=2
            p1_ = w("m1.json", plan(page="P1", items=[{"designator": "U1", "libraryUuid": "L", "name": "N", "x": 1, "y": 2}]))
            p2_ = w("m2.json", plan(page="P2", items=[{"designator": "U2", "libraryUuid": "L", "name": "N", "x": 1, "y": 2}]))
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--session", "S", "--placement", p1_, p2_], ensure_exc=CliError("页不存在"))
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            n_ensure = len([c for c in calls if "ensure" in c])
            return expect(rc == 2 and n_ensure == 1 and "中止" in err and "清除 None" not in out,
                          "rc=%s ensure调用=%d out=%s err=%s" % (rc, n_ensure, out[-300:], err[-300:]))
        case("R30 main() 图页未激活：rc=2、只试一页就 break、不打印误导性「清除 None」（M-01）", _r30)

        def _r31():
            # M-16：invoke 抛 CliError -> 顶层 abort、rc=2
            p = w("m3.json", plan(items=[{"designator": "U1", "libraryUuid": "L", "name": "N", "x": 1, "y": 2}]))
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--session", "S", "--placement", p], invoke_exc=CliError("会话超时"))
            if exc is not None:
                return (False, "CliError 冒泡了（应转 abort + rc 2）：%s" % (exc,))
            return expect(rc == 2 and "中止" in err and "调用失败" in err,
                          "rc=%s err=%s" % (rc, err[-300:]))
        case("R31 main() invoke 抛 CliError：rc=2 而非冒泡（M-16）", _r31)

        def _r32():
            # 正常页端到端：rc=0
            p = w("m4.json", plan(items=[{"designator": "U1", "libraryUuid": "L", "name": "N", "x": 1, "y": 2}]))
            good = mk(placed=1, rb_ok=1, wire_total=0, part_total=0)
            rc, out, err, calls, exc = e2e_stub.run_main(mod, ["--session", "S", "--placement", p],
                                                         invoke_ret=good)
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 0 and "成功" in out, "rc=%s out=%s err=%s" % (rc, out[-300:], err[-300:]))
        case("R32 main() 端到端正常页：rc=0", _r32)

        def _r33():
            # M-17：清单文件不存在 -> rc=2
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--session", "S", "--placement", str(td / "没有.json")])
            if exc is not None:
                return (False, "文件不存在却抛异常：%s" % (exc,))
            return expect(rc == 2 and "输入错误" in err, "rc=%s err=%s" % (rc, err[-300:]))
        case("R33 main() 清单文件不存在：rc=2（M-17）", _r33)

        def _r34():
            # M-18 在 main() 层：清单含 rotation -> rc=2 且一次 EDA 都不调。
            # R25/R27 只测纯函数 check_item_keys；main() 里那段调用若被删掉，
            # 纯函数用例照样全绿（反向变异 MR8 实测漏网）。这条钉住调用链。
            p = w("pose.json", plan(items=[{"designator": "U1", "libraryUuid": "L", "name": "N",
                                             "x": 1, "y": 2, "rotation": 90}]))
            rc, out, err, calls, exc = e2e_stub.run_main(mod, ["--session", "S", "--placement", p],
                                                         invoke_ret=mk(placed=1, rb_ok=1))
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 2 and len(calls) == 0 and "rotation" in err,
                          "rc=%s calls=%d err=%s" % (rc, len(calls), err[-300:]))
        case("R34 main() 清单含 rotation：rc=2 且一次 EDA 都不调（M-18 的 main() 层）", _r34)

        def _r35():
            # 未知键在 main() 层也要报出来（不静默丢）
            p = w("weird.json", plan(items=[{"designator": "U1", "libraryUuid": "L", "name": "N",
                                              "x": 1, "y": 2, "weirdKey": 1}]))
            rc, out, err, calls, exc = e2e_stub.run_main(mod, ["--session", "S", "--placement", p],
                                                         invoke_ret=mk(placed=1, rb_ok=1))
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 2 and len(calls) == 0 and "weirdKey" in err,
                          "rc=%s calls=%d err=%s" % (rc, len(calls), err[-300:]))
        case("R35 main() 清单含未知键：rc=2 且报出键名（M-18 的 main() 层）", _r35)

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
