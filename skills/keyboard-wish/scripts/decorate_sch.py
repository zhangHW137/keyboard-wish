#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""原理图分区装饰：区块标题 + 区块边框（带样式）。在 rebuild_sch + wire_sch 之后单独跑。

为什么要单独一步（实测，2026-12-05）：
  Source API（sch_SourcePrimitive*.add/remove）故意不提供样式参数——
  sch_SourcePrimitiveRectangle.add 建的矩形 color/fillColor/lineWidth 全为 null 且【渲染不可见】；
  sch_SourcePrimitiveText.add 建的标题 fontSize/bold 为 null，默认小字整页渲染不可读。
  带样式要用旧图元 API（sch_PrimitiveText.create / sch_PrimitiveRectangle.create），
  但旧图元 API 改的是画布对象：同一脚本里只要有 Source 写入（删/放器件），画布重建时会把它建的图元整体丢弃。
  所以顺序必须是：rebuild_sch（Source）→ wire_sch（Source）→ 【本脚本】（画布）。

落盘（2026-12-09 判别实验，推翻了「waitForPersistReady = 磁盘最新」的旧认识）：
  旧图元 API 的写入走编辑器脏状态：waitForAllDocsConsistent ok、waitForPersistReady ok，
  但【磁盘 md5 一字不变】，--destroy 后装饰丢失。图元写入后必须显式 sch_Document.save()。
  waitForPersistReady 只覆盖 Source 接口（wire_sch 187 导线实测 md5 变化）。
  所以本脚本的落盘判据是【磁盘 md5 变化】（--esch2 必填）；屏障与返回值都不算证据。

用法：
  python decorate_sch.py --session <id> --titles 区块标题.json --placement 放置清单.json --esch2 P1.esch2 [--out 返回.json]
  两个文件都由 zone_layout.py 产出。rect 在放置清单 zones[].rect，是左下角坐标；
  旧图元 API 的 create 要左上角且 y 不翻转，这里换算 topLeftY = y + height。
退出码：0 全部建成、回读数量一致、磁盘 md5 已变化；1 有失败 / 回读不符 / 未落盘；2 调用或参数失败。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import find_cli, invoke  # noqa: E402
from eda_cli import CliError  # noqa: E402
from ensure_sch_active import ensure_sch_active  # noqa: E402
from sch_pages import dup_pages  # noqa: E402

JS = (HERE / "js" / "decorate_sch.js").read_text(encoding="utf-8")


def resolve_kinds(titles) -> tuple[list, list]:
    """给每条标题定 kind（title/note），返回 (带 kind 的清单, 问题列表)。

    2026-12-10 独立审查 M-04：旧写法是
        kind = t.get("kind") or ("title" if i % 2 == 0 else "note")
    按下标奇偶猜。而 zone_layout.build_titles() 的真实产出是「每区块 1 条 title + N 条 note」，
    N 不固定（note 折行后可以 >1）。N≠1 时必然错位：说明文字变成 11 号粗体、标题变成 9 号常规，
    渲染图层级全乱 —— 而回读校验只比内容与条数，照样全绿。

    修法：缺 kind 时按【内容】推断，与 build_titles 的产出规则同源 —— title 必以圆圈数字开头
    （build_titles 里 title 取自 z["title"]，而标题带 ①②③ 序号；note 是 wrap_note 的折行片段）。
    content 也缺就报错（rc 2 路径），不猜。
    """
    out, probs = [], []
    for i, t in enumerate(titles):
        if not isinstance(t, dict):
            probs.append("titles[%d] 不是对象：%r" % (i, t))
            continue
        text = t.get("text")
        if not isinstance(text, str) or not text:
            probs.append("titles[%d] 缺 text（或不是非空字符串）：%r" % (i, t))
            continue
        kind = t.get("kind")
        if kind not in ("title", "note"):
            if kind is not None:
                probs.append("titles[%d]（%s）的 kind=%r 不是 title/note" % (i, text, kind))
                continue
            # 缺 kind：按内容推断（圆圈数字开头 = 区块标题）
            kind = "title" if _TITLE_RE.match(text) else "note"
        out.append(dict(t, kind=kind))
    return out, probs


def decorate_page(cli, session, titles, zones, project_id, esch2, md5_wait_s, out=None):
    """装饰一页。返回 (ok, 返回值 dict)。落盘判据 = 该页 esch2 的磁盘 md5 变化。"""
    resolved, kind_probs = resolve_kinds(titles)
    if kind_probs:
        for p in kind_probs:
            print("输入错误：" + p, file=sys.stderr)
        return False, {"error": "bad titles", "problems": kind_probs}
    args = {
        "titles": resolved,
        "rects": build_rects(zones),
    }
    if not args["rects"]:
        print("放置清单 zones 里没有 rect；请用新版 zone_layout.py 重新生成", file=sys.stderr)
        return False, {"error": "no rects"}
    if project_id:
        args["projectId"] = project_id   # 磁盘屏障需要；没有它装饰可能在 --destroy 时丢失

    md5_before = hashlib.md5(Path(esch2).read_bytes()).hexdigest()
    r = invoke(cli, session, JS, args=args, timeout_ms=180000)
    if r.get("titleListErr") or r.get("rectListErr") or "verify" not in r:
        print("装饰调用失败：", json.dumps(r, ensure_ascii=False)[:300], file=sys.stderr)
        return False, r
    v = r.get("verify", {})
    print(f"清理前文字 {r.get('textsBefore')} 条 → 清除 {r.get('removedTitles')}（本脚本建的，按颜色+圆圈数字+清单内容识别），"
          f"保留外来 {len(r.get('foreignTextsKept') or [])} 条")
    for c in (r.get("foreignTextsKept") or [])[:6]:
        print("  [保留，非本脚本建]", c)
    # M-07：矩形清理/回读现在也按颜色过滤，外来矩形要报出来（旧写法静默全删且无报告）
    print(f"清理前矩形 {r.get('rectsBefore')} 个 → 清除 {r.get('removedRects')}（本脚本色），"
          f"保留外来 {len(r.get('foreignRectsKept') or [])} 个")
    for c in (r.get("foreignRectsKept") or [])[:6]:
        print("  [保留，非本脚本建矩形]", json.dumps(c, ensure_ascii=False)[:160])
    print(f"建标题 {r.get('titles')}/{len(args['titles'])}，建边框 {r.get('rects')}/{len(args['rects'])}；"
          f"回读 本脚本色文字 {v.get('mineTotal')}/{v.get('titlesExpected')}（缺 {len(v.get('missing') or [])} "
          f"重 {len(v.get('dup') or [])} 多 {len(v.get('extra') or [])}）"
          f"边框 {v.get('rects')}/{v.get('rectsExpected')}")
    for b in (r.get("titleFailed") or [])[:6] + (r.get("rectFailed") or [])[:6]:
        print("  失败：", json.dumps(b, ensure_ascii=False)[:200], file=sys.stderr)
    for c in (v.get("missing") or [])[:6]:
        print("  ✗ 回读缺失：", json.dumps(c, ensure_ascii=False)[:120], file=sys.stderr)
    for d in (v.get("dup") or [])[:6]:
        print("  ✗ 回读重复（叠影）：", json.dumps(d, ensure_ascii=False)[:160], file=sys.stderr)
    for c in (v.get("extra") or [])[:6]:
        print("  ✗ 回读多出（本脚本色但不在清单）：", c[:80], file=sys.stderr)
    # M-05：JS 侧 titlesExpected 已改成「不去重的计划总条数」，两侧判据同源。
    # missing/dup 现在是 {text, got, want} 形态（多重集比对），任一非空即失败。
    text_exact = (not v.get("missing") and not v.get("dup") and not v.get("extra")
                  and v.get("mineTotal") == len(args["titles"]) and v.get("titles") == len(args["titles"]))
    pers = r.get("persist")
    pers_ok = isinstance(pers, dict) and (pers.get("ok") is True or pers.get("notApplicable") is True)
    bar_ok = not r.get("barrierAfterClean") and not r.get("barrierAfterCreate")
    save_ok = r.get("saved") is True
    md5_after, waited = md5_before, 0
    for i in range(md5_wait_s):
        md5_after = hashlib.md5(Path(esch2).read_bytes()).hexdigest()
        if md5_after != md5_before:
            waited = i + 1
            break
        time.sleep(1)
    md5_ok = md5_after != md5_before
    r["disk"] = {"esch2": str(esch2), "md5_before": md5_before, "md5_after": md5_after,
                 "ok": md5_ok, "waitedS": waited}
    print(f"屏障：画布 {'ok' if bar_ok else '✗'}  save() {'true' if save_ok else '✗ ' + json.dumps(r.get('saved'), ensure_ascii=False)}  "
          f"磁盘 md5 {md5_before[:8]} → {md5_after[:8]} {'ok (+' + str(waited) + 's)' if md5_ok else '✗ 未变化（未落盘）'}")
    if r.get("barrierAfterClean"):
        print("  ", json.dumps(r["barrierAfterClean"], ensure_ascii=False)[:200], file=sys.stderr)
    if r.get("barrierAfterCreate"):
        print("  ", json.dumps(r["barrierAfterCreate"], ensure_ascii=False)[:200], file=sys.stderr)
    if pers is not None and not pers_ok:
        print("  (persist 仅记录) ", json.dumps(pers, ensure_ascii=False)[:200], file=sys.stderr)
    ok = (not r.get("titleFailed") and not r.get("rectFailed") and bar_ok and save_ok and md5_ok
          and text_exact
          and v.get("rects") == len(args["rects"])
          and (pers is None or pers_ok))
    return ok, r


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", default=None)
    ap.add_argument("--titles", default=None, nargs="+",
                    help="zone_layout.py --titles-out 的输出。多页给多份（与 --placement 一一对应）")
    ap.add_argument("--placement", default=None, nargs="+",
                    help="zone_layout.py --out 的输出（含 zones[].rect）。多页给多份")
    ap.add_argument("--esch2", default=None, nargs="+",
                    help="各页磁盘文件；md5 变化是唯一落盘判据（必填，与 --placement 一一对应）")
    ap.add_argument("--out", default=None)
    ap.add_argument("--md5-wait-s", type=int, default=30)
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--selftest2", action="store_true", help="多页参数份数与矩形换算的自检")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)
    if ns.selftest:
        return _selftest()
    if ns.selftest2:
        return _selftest2()
    if not ns.titles or not ns.placement or not ns.session:
        ap.error("--session、--titles、--placement 必填（或 --selftest）")
    if not ns.esch2:
        ap.error("必须给 --esch2：旧图元 API 写入后 waitForPersistReady 仍 ok 却不落盘，只有磁盘 md5 变化算证据")
    probs = check_arg_counts(len(ns.titles), len(ns.placement), len(ns.esch2))
    for x in probs:
        print("输入错误：" + x, file=sys.stderr)
    if probs:
        return 2

    cli = find_cli(ns.cli)
    # 先把所有清单读进内存并做页名唯一检查（M-06），再动 EDA。
    # 旧写法边读边装饰：两份同 pageName 的清单会让 results[page] 静默覆盖，
    # 而装饰是「当前页先清后建」—— 第二次调用把第一次建的标题/边框全部清掉重建，
    # 最终只剩第二份的装饰，--out 报告只有 1 个 key，命令 exit 0。
    plans = []
    try:
        for tpath, ppath in zip(ns.titles, ns.placement):
            titles = json.loads(Path(tpath).read_text(encoding="utf-8"))
            pl = json.loads(Path(ppath).read_text(encoding="utf-8"))
            if not isinstance(titles, list):
                print("输入错误：%s 的 titles 不是数组（实际 %s）" % (tpath, type(titles).__name__),
                      file=sys.stderr)
                return 2
            if not isinstance(pl, dict):
                print("输入错误：%s 顶层不是对象（实际 %s）" % (ppath, type(pl).__name__),
                      file=sys.stderr)
                return 2
            plans.append((tpath, ppath, titles, pl))
    except (OSError, json.JSONDecodeError) as exc:
        print("输入错误：%s" % exc, file=sys.stderr)
        return 2
    probs = dup_pages([p[3].get("pageName") or "(未给)" for p in plans])
    for x in probs:
        print("输入错误：" + x, file=sys.stderr)
    if probs:
        return 2

    results, all_ok = {}, True
    for tpath, ppath, titles, pl, esch2 in zip(
            [p[0] for p in plans], [p[1] for p in plans],
            [p[2] for p in plans], [p[3] for p in plans], ns.esch2):
        page = pl.get("pageName") or "(未给)"
        # 装饰是「当前页先清后建」：sch_PrimitiveText/Rectangle.getAll() 无页参数。
        # 不激活就会把【别的页】的标题清掉 —— 必须逐页激活。
        try:
            ensure_sch_active(cli, ns.session, page_name=page)
        except CliError as exc:
            print(f"页 {page} 未激活：{exc}", file=sys.stderr)
            return 2
        print(f"=== 页 {page} ===")
        ok, r = decorate_page(cli, ns.session, titles, pl.get("zones") or {},
                              pl.get("projectId"), esch2, ns.md5_wait_s)
        if r.get("error") == "bad titles":
            # 清单本身有问题（缺 text / kind 非法）—— 是输入错误不是装饰失败
            return 2
        results[page] = {"ok": ok, "result": r}
        if not ok:
            all_ok = False
        print(f"  装饰结果：{'成功 ✅（回读一致 + 磁盘已变化）' if ok else '未完全成功 ❌'}")
    if ns.out:
        try:
            Path(ns.out).write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError as exc:
            print("写不出（--out %s）：%s" % (ns.out, exc), file=sys.stderr)
            return 2
    print("总结果：", "成功 ✅" if all_ok else "未完全成功 ❌")
    return 0 if all_ok else 1


# ---------------------------------------------------------------------------
# 纯逻辑（可离线 selftest）：多页装饰的三份参数必须一一对应
# ---------------------------------------------------------------------------
def check_arg_counts(n_titles, n_placement, n_esch2) -> list:
    """--titles / --placement / --esch2 份数必须一致，返回问题列表（空 = 通过）。

    为什么要查（2026-12-09 #48）：三个参数是 zip 起来逐页用的。份数不等时 zip 静默截短——
    比如给了 2 份 titles 但只给 1 份 esch2，第二页的装饰会拿第一页的磁盘文件做 md5 判据，
    于是「md5 变了」其实是别的东西变了，落盘判据失效而命令照样成功。
    """
    if n_titles == n_placement == n_esch2:
        return []
    return ["--titles(%d) / --placement(%d) / --esch2(%d) 份数必须一致" % (
        n_titles, n_placement, n_esch2)]


def build_rects(zones) -> list:
    """区块 -> 旧图元 API 需要的左上角矩形列表。

    换算：放置清单 zones[].rect 是左下角坐标；旧图元 API 的 create 要左上角且 y 不翻转，
    所以 topLeftY = y + height。缺 rect 的区块跳过。
    """
    return [{"x": z["rect"]["x"], "y": z["rect"]["y"] + z["rect"]["height"],
             "width": z["rect"]["width"], "height": z["rect"]["height"]}
            for z in zones.values() if z.get("rect")]


# ---------------------------------------------------------------------------
# selftest（登记式，分母 = 登记条数）
# ---------------------------------------------------------------------------
def _selftest2() -> int:
    cases = []

    def case(name, fn):
        cases.append((name, fn))

    def expect(cond, msg=""):
        return (True, "") if cond else (False, msg or "条件为假")

    import shutil
    import tempfile
    td = Path(tempfile.mkdtemp(prefix="decorate_selftest2_"))
    try:
        case("DC1 三份都是 1：无问题", lambda: expect(check_arg_counts(1, 1, 1) == [], ""))
        case("DC2 三份都是 2：无问题", lambda: expect(check_arg_counts(2, 2, 2) == [], ""))

        def _dc3():
            pr = check_arg_counts(2, 1, 1)
            return expect(len(pr) == 1 and "titles(2)" in pr[0] and "placement(1)" in pr[0],
                          "得到 %s" % (pr,))
        case("DC3 titles 多一份：拦下并点名三处份数", _dc3)

        case("DC4 esch2 少一份：拦下", lambda: expect(len(check_arg_counts(2, 2, 1)) == 1, ""))
        case("DC5 placement 多一份：拦下", lambda: expect(len(check_arg_counts(1, 2, 1)) == 1, ""))
        case("DC6 全为 0：拦下", lambda: expect(len(check_arg_counts(0, 0, 0)) == 0
                                                and len(check_arg_counts(0, 0, 1)) == 1, ""))

        def _dc7():
            zones = {"a": {"rect": {"x": 10, "y": 20, "width": 100, "height": 30}},
                     "b": {"rect": {"x": 10, "y": 60, "width": 100, "height": 40}}}
            got = build_rects(zones)
            return expect(got == [{"x": 10, "y": 50, "width": 100, "height": 30},
                                  {"x": 10, "y": 100, "width": 100, "height": 40}],
                          "得到 %s" % (got,))
        case("DC7 build_rects：左下角 -> 左上角（y + height）", _dc7)

        case("DC8 build_rects：缺 rect 的区块跳过", lambda: expect(
            build_rects({"a": {"rect": {"x": 1, "y": 2, "width": 3, "height": 4}},
                         "b": {"bbox": [0, 0, 1, 1]}}) == [{"x": 1, "y": 6, "width": 3, "height": 4}],
            "得到 %s" % (build_rects({"a": {"rect": {"x": 1, "y": 2, "width": 3, "height": 4}},
                                      "b": {"bbox": [0, 0, 1, 1]}}),)))

        case("DC9 build_rects：全部缺 rect -> 空（调用方须判空并报错）", lambda: expect(
            build_rects({"a": {"bbox": [0, 0, 1, 1]}}) == [], ""))

        # ---- M-04：kind 不得按下标奇偶猜 ----
        def _dc10():
            # 审查报告原始样本（已抹掉 kind）：['① USB', 'note-a', 'note-b', '② 电源']
            # 旧写法按下标奇偶 -> note-b 被当 title、② 电源 被当 note
            got, probs = resolve_kinds([{"text": "① USB"}, {"text": "note-a"},
                                        {"text": "note-b"}, {"text": "② 电源"}])
            kinds = [(t["text"], t["kind"]) for t in got]
            return expect(probs == [] and kinds == [("① USB", "title"), ("note-a", "note"),
                                                    ("note-b", "note"), ("② 电源", "title")],
                          "probs=%s kinds=%s" % (probs, kinds))
        case("DC10 缺 kind 时按内容推断（圆圈数字=title），不按下标奇偶（M-04）", _dc10)

        def _dc11():
            # 显式给了 kind 就照用，不覆盖
            got, probs = resolve_kinds([{"text": "note-a", "kind": "title"},
                                        {"text": "① USB", "kind": "note"}])
            return expect(probs == [] and [t["kind"] for t in got] == ["title", "note"],
                          "probs=%s got=%s" % (probs, got))
        case("DC11 显式 kind 原样保留（不按内容改写）", _dc11)

        def _dc12():
            # build_titles 的真实产出每条都带 kind —— 走这条路径必须零改动
            real = [{"kind": "title", "text": "① USB", "x": 55, "y": 730},
                    {"kind": "note", "text": "无", "x": 55, "y": 718, "line": 0},
                    {"kind": "note", "text": "第二行", "x": 55, "y": 706, "line": 1}]
            got, probs = resolve_kinds(real)
            return expect(probs == [] and got == real, "probs=%s got=%s" % (probs, got))
        case("DC12 build_titles 真实产出：原样通过", _dc12)

        def _dc13():
            # kind 非法值 / 缺 text / 不是对象：都报出来，不猜
            for label, bad in (("kind 非法", [{"text": "x", "kind": "big"}]),
                               ("缺 text", [{"x": 1, "y": 2}]),
                               ("text 空串", [{"text": ""}]),
                               ("text 非字符串", [{"text": 123}]),
                               ("不是对象", ["① USB"])):
                got, probs = resolve_kinds(bad)
                if not probs or got:
                    return (False, "%s 未被拦下：probs=%s got=%s" % (label, probs, got))
            return (True, "")
        case("DC13 kind 非法 / 缺 text / 非对象：报出问题且不产出条目", _dc13)

        # ---- main() 层端到端 ----
        import e2e_stub
        mod = sys.modules[__name__]

        def _mk(name, obj):
            p = td / name
            p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
            return str(p)

        def _pl(page, rect=True):
            z = {"rect": {"x": 10, "y": 20, "width": 100, "height": 30}} if rect else {}
            return {"projectId": "PID", "schematicName": "S", "pageName": page,
                    "zones": {"a": z} if rect else {}}

        def _dc14():
            # M-06：两份同 pageName -> rc 2 且一次 EDA 都不调
            t1 = _mk("t14a.json", [{"text": "① A", "kind": "title"}])
            t2 = _mk("t14b.json", [{"text": "① B", "kind": "title"}])
            p1 = _mk("p14a.json", _pl("P1"))
            p2 = _mk("p14b.json", _pl("P1"))
            e1 = str(td / "e14a.esch2")
            e2 = str(td / "e14b.esch2")
            for f in (e1, e2):
                Path(f).write_text("x", encoding="utf-8")
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--session", "S", "--titles", t1, t2, "--placement", p1, p2,
                      "--esch2", e1, e2])
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 2 and "重复" in err and not calls,
                          "rc=%s calls=%s err=%s" % (rc, calls, err[-300:]))
        case("DC14 main() 两份同 pageName：rc=2 且不调 EDA（M-06）", _dc14)

        def _dc15():
            # 两页不同名：dup_pages 放行（这是正常多页）
            t1 = _mk("t15a.json", [{"text": "① A", "kind": "title"}])
            t2 = _mk("t15b.json", [{"text": "① B", "kind": "title"}])
            p1 = _mk("p15a.json", _pl("P1"))
            p2 = _mk("p15b.json", _pl("P2"))
            e1, e2 = str(td / "e15a.esch2"), str(td / "e15b.esch2")
            for f in (e1, e2):
                Path(f).write_text("x", encoding="utf-8")
            # 装饰调用失败（返回里没有 verify）-> 早退，不进 md5 等待循环
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--session", "S", "--titles", t1, t2, "--placement", p1, p2,
                      "--esch2", e1, e2],
                invoke_ret={"titleListErr": "stub"})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            pages = [c["ensure"] for c in calls if "ensure" in c]
            return expect(rc == 1 and pages == ["P1", "P2"],
                          "rc=%s pages=%s err=%s" % (rc, pages, err[-300:]))
        case("DC15 main() 两页不同名：逐页激活，dup_pages 不误拦", _dc15)

        def _dc16():
            # 清单 titles 缺 text -> rc 2（输入错误，不是装饰失败）
            t1 = _mk("t16.json", [{"x": 1, "y": 2}])
            p1 = _mk("p16.json", _pl("P1"))
            e1 = str(td / "e16.esch2")
            Path(e1).write_text("x", encoding="utf-8")
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--session", "S", "--titles", t1, "--placement", p1, "--esch2", e1],
                invoke_ret={"verify": {}})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 2 and "输入错误" in err, "rc=%s err=%s" % (rc, err[-300:]))
        case("DC16 main() titles 缺 text：rc=2 输入错误", _dc16)

        def _dc17():
            for label, argv in (
                    ("titles 不存在", ["--session", "S", "--titles", str(td / "没有.json"),
                                    "--placement", _mk("p17a.json", _pl("P1")),
                                    "--esch2", str(td / "e17.esch2")]),
                    ("placement 顶层是数组", ["--session", "S",
                                          "--titles", _mk("t17.json", [{"text": "① A", "kind": "title"}]),
                                          "--placement", _mk("p17b.json", [1, 2]),
                                          "--esch2", str(td / "e17.esch2")]),
                    ("titles 不是数组", ["--session", "S",
                                      "--titles", _mk("t17b.json", {"a": 1}),
                                      "--placement", _mk("p17c.json", _pl("P1")),
                                      "--esch2", str(td / "e17.esch2")])):
                rc, out, err, calls, exc = e2e_stub.run_main(mod, argv)
                if exc is not None:
                    return (False, "%s 却抛异常 %s: %s" % (label, type(exc).__name__, exc))
                if rc != 2 or "输入错误" not in err:
                    return (False, "%s：rc=%s err=%s" % (label, rc, err[-200:]))
            return (True, "")
        case("DC17 main() 文件不存在 / 顶层非对象 / titles 非数组：rc=2 不冒泡", _dc17)

        def _dc18():
            # --out 写不出 -> rc 2（装饰本身早退，不进 md5 等待）
            t1 = _mk("t18.json", [{"text": "① A", "kind": "title"}])
            p1 = _mk("p18.json", _pl("P1"))
            e1 = str(td / "e18.esch2")
            Path(e1).write_text("x", encoding="utf-8")
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--session", "S", "--titles", t1, "--placement", p1, "--esch2", e1,
                      "--out", str(td / "没有这个目录" / "r.json")],
                invoke_ret={"titleListErr": "stub"})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 2 and "写不出" in err, "rc=%s err=%s" % (rc, err[-200:]))
        case("DC18 main() --out 写不出：rc=2 而非 exit 1", _dc18)

        def _dc19():
            # ensure_sch_active 抛 CliError -> rc 2
            t1 = _mk("t19.json", [{"text": "① A", "kind": "title"}])
            p1 = _mk("p19.json", _pl("P1"))
            e1 = str(td / "e19.esch2")
            Path(e1).write_text("x", encoding="utf-8")
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--session", "S", "--titles", t1, "--placement", p1, "--esch2", e1],
                ensure_exc=CliError("页找不到"))
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 2 and "未激活" in err, "rc=%s err=%s" % (rc, err[-200:]))
        case("DC19 main() 页未激活：rc=2", _dc19)

        def _dc20():
            # zones 全缺 rect -> 报「请用新版 zone_layout 重新生成」，rc=1（装饰失败不是输入错误）
            t1 = _mk("t20.json", [{"text": "① A", "kind": "title"}])
            p1 = _mk("p20.json", _pl("P1", rect=False))
            e1 = str(td / "e20.esch2")
            Path(e1).write_text("x", encoding="utf-8")
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--session", "S", "--titles", t1, "--placement", p1, "--esch2", e1],
                invoke_ret={"verify": {}})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 1 and "rect" in err, "rc=%s err=%s" % (rc, err[-300:]))
        case("DC20 main() zones 全缺 rect：rc=1 并指向 zone_layout", _dc20)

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
    print("decorate_sch selftest2 %d/%d" % (n_ok, len(cases)))
    return 0 if n_ok == len(cases) else 1


# ---------------------------------------------------------------------------
# 纯函数镜像 JS 里的清理/回读规则，供 --selftest 用真实事故数据做变异测试。
# 规则若改，两侧必须同步（JS 是实际执行的，这里只是为了让规则可被测试）。
# 2026-12-10 M-05：两侧同时改成【多重集】比对 —— 计划里同一文本可以出现多次。
# ---------------------------------------------------------------------------
import re as _re

_TITLE_RE = _re.compile(r"^[①②③④⑤⑥⑦⑧⑨⑩]")
_COLOR = "#1E6FD9"


def is_mine_py(text: str, color: str) -> bool:
    """与 decorate_sch.js 的 isMine 同规则（内容清单那一层由调用方并入）。"""
    return str(color or "").upper() == _COLOR or bool(_TITLE_RE.match(str(text or "")))


def is_mine_rect_py(color: str) -> bool:
    """与 decorate_sch.js 的 isMineRect 同规则（M-07）：只看边框颜色。"""
    return str(color or "").upper() == _COLOR


def verify_texts_py(canvas: list, plan_texts: list) -> dict:
    """canvas = [{content, color}]；返回 missing/dup/extra/mineTotal/expected。

    判据是【多重集相等】（2026-12-10 M-05）：
      · 计划里同一文本可以出现多次（两个区块的 note 文本相同是合法的）
      · got < want → missing（少建了）
      · got > want → dup（多建了 = 叠印重影）
      · 计划里没有的内容 → extra（本脚本色孤儿）
    旧写法用 set 去重：计划 2 条「无」、画布 2 条「无」被判成 dup 失败；
    而真正的 3 条叠印却因为 Set 计数只数 1 次而发现不了。
    """
    plan = {}
    for w in plan_texts:
        plan[w] = plan.get(w, 0) + 1
    mine = [t for t in canvas
            if is_mine_py(t.get("content"), t.get("color")) or t.get("content") in plan]
    cnt = {}
    for t in mine:
        cnt[t["content"]] = cnt.get(t["content"], 0) + 1
    missing, dup, matched = [], [], 0
    for w, want_n in plan.items():
        got = cnt.get(w, 0)
        matched += min(got, want_n)
        if got < want_n:
            missing.append({"text": w, "got": got, "want": want_n})
        elif got > want_n:
            dup.append({"text": w, "n": got, "want": want_n})
    extra = [t["content"] for t in mine if t["content"] not in plan]
    return {"missing": missing, "dup": dup, "extra": extra,
            "mineTotal": len(mine), "matched": matched, "expected": len(plan_texts)}


def _selftest() -> int:
    """2026-12-09 真实事故做坏样本：画布 17 条、计划 12 条、3 条同坐标叠印、2 条孤儿。"""
    new = {"① T1", "n1", "② T2", "n2", "③ T3", "n3", "④ T4", "n4", "⑤ T5", "n5", "⑥ T6", "n6"}
    old_overlay = ["n1-old", "n2-old", "n3-old"]           # 旧版 note，与新 note 同坐标
    old_orphan = ["VBUS → LEDA…旧", "ROW0–3 扫描…旧"]        # 浮在框外的孤儿
    C = _COLOR
    canvas_bad = ([{"content": c, "color": C} for c in new] + [{"content": c, "color": C} for c in old_overlay + old_orphan])
    canvas_good = [{"content": c, "color": C} for c in new]
    canvas_foreign = canvas_good + [{"content": "用户自己写的字", "color": "#FF0000"}]
    cases = []
    r = verify_texts_py(canvas_good, list(new)); cases.append(("正例 12/12", r["mineTotal"] == 12 and not r["missing"] and not r["dup"] and not r["extra"], True))
    r = verify_texts_py(canvas_bad, list(new))
    cases.append(("事故样本：17 条 → 多 5", len(r["extra"]) == 5, True))
    r = verify_texts_py(canvas_good + [{"content": "n1", "color": C}, {"content": "n1", "color": C}], list(new))
    cases.append(("变异：n1 叠印 3 次 → dup", any(d["text"] == "n1" and d["n"] == 3 and d["want"] == 1 for d in r["dup"]), True))
    r = verify_texts_py([t for t in canvas_good if t["content"] != "n4"], list(new))
    cases.append(("变异：n4 缺失 → missing", r["missing"] == [{"text": "n4", "got": 0, "want": 1}], True))
    r = verify_texts_py(canvas_good + [{"content": "新的孤儿", "color": C}], list(new))
    cases.append(("变异：本脚本色孤儿 → extra", r["extra"] == ["新的孤儿"], True))
    # 外来文字不算 ours：不删、不报 extra
    r = verify_texts_py(canvas_foreign, list(new))
    cases.append(("外来文字：不计入、不报多", r["mineTotal"] == 12 and not r["extra"], True))
    # 旧规则（只按内容）在事故样本上的表现：叠印的旧 note 不在清单 → 不会被清；这正是事故成因
    def old_rule_cleanable(c): return c["content"] in new or bool(_TITLE_RE.match(c["content"]))
    cases.append(("旧规则对照：事故样本里 5 条旧 note 一条都清不掉", sum(1 for t in canvas_bad if not old_rule_cleanable(t) and t["content"] not in new) == 5, True))
    # 新规则：5 条全部可清
    cases.append(("新规则：5 条全部可清（按颜色）", all(is_mine_py(t["content"], t["color"]) for t in canvas_bad if t["content"] not in new), True))

    # ---- M-05：多重集（真实数据：②电源 与 ③主控 的 note 都是「无」）----
    plan2 = ["① USB", "无", "② 电源", "无"]
    canvas2 = [{"content": c, "color": C} for c in plan2]
    r = verify_texts_py(canvas2, plan2)
    cases.append(("M-05 计划 2 条「无」画布 2 条：合法，不报 dup/missing",
                  not r["missing"] and not r["dup"] and not r["extra"]
                  and r["mineTotal"] == 4 and r["expected"] == 4 and r["matched"] == 4, True))
    r = verify_texts_py(canvas2 + [{"content": "无", "color": C}], plan2)
    cases.append(("M-05 计划 2 条画布 3 条：报 dup（真叠印）",
                  len(r["dup"]) == 1 and r["dup"][0] == {"text": "无", "n": 3, "want": 2}, True))
    # 画布只留 1 条「无」（计划 2 条）—— 夹具必须精确删掉一条，不能用 != "无" 全删
    # （全删得到 got=0，测不到「少建一半」这个形态；首版就是这么写错的）
    one_wu = [t for t in canvas2 if t["content"] != "无"]
    one_wu.append({"content": "无", "color": C})
    r = verify_texts_py(one_wu, plan2)
    cases.append(("M-05 计划 2 条画布 1 条：报 missing 并给 got/want",
                  r["missing"] == [{"text": "无", "got": 1, "want": 2}]
                  and not r["dup"] and r["mineTotal"] == 3, True))
    # 画布一条「无」都没有（got=0）—— 与上面互补，两种缺失形态都要钉住
    r = verify_texts_py([t for t in canvas2 if t["content"] != "无"], plan2)
    cases.append(("M-05 计划 2 条画布 0 条：报 missing got=0",
                  r["missing"] == [{"text": "无", "got": 0, "want": 2}], True))
    # 旧规则在同样数据上必然误报 —— 钉住「不能退回 set 判据」
    old = {"want": set(plan2), "cnt": {}}
    for t in canvas2:
        old["cnt"][t["content"]] = old["cnt"].get(t["content"], 0) + 1
    old_dup = [w for w in old["want"] if old["cnt"].get(w, 0) > 1]
    cases.append(("M-05 旧 set 规则在合法数据上误报 dup（对照）", old_dup == ["无"], True))

    # ---- M-07：矩形归属只看颜色 ----
    cases.append(("M-07 本脚本色矩形：算自己的",
                  is_mine_rect_py(C) and is_mine_rect_py("#1e6fd9"), True))
    cases.append(("M-07 用户自建矩形（其它颜色）：不算自己的、必须保留",
                  not is_mine_rect_py("#FF0000") and not is_mine_rect_py("") and not is_mine_rect_py(None), True))

    n = 0
    for name, got, want in cases:
        ok = got == want; n += ok
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}")
    print(f"selftest {n}/{len(cases)}")
    return 0 if n == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
