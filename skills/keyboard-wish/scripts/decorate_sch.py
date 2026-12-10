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

JS = (HERE / "js" / "decorate_sch.js").read_text(encoding="utf-8")


def decorate_page(cli, session, titles, zones, project_id, esch2, md5_wait_s, out=None):
    """装饰一页。返回 (ok, 返回值 dict)。落盘判据 = 该页 esch2 的磁盘 md5 变化。"""
    args = {
        "titles": [dict(t, kind=t.get("kind") or ("title" if i % 2 == 0 else "note")) for i, t in enumerate(titles)],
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
    print(f"建标题 {r.get('titles')}/{len(args['titles'])}，建边框 {r.get('rects')}/{len(args['rects'])}；"
          f"回读 本脚本色文字 {v.get('mineTotal')}/{v.get('titlesExpected')}（缺 {len(v.get('missing') or [])} "
          f"重 {len(v.get('dup') or [])} 多 {len(v.get('extra') or [])}）"
          f"边框 {v.get('rects')}/{v.get('rectsExpected')}")
    for b in (r.get("titleFailed") or [])[:6] + (r.get("rectFailed") or [])[:6]:
        print("  失败：", json.dumps(b, ensure_ascii=False)[:200], file=sys.stderr)
    for c in (v.get("missing") or [])[:6]:
        print("  ✗ 回读缺失：", c[:80], file=sys.stderr)
    for d in (v.get("dup") or [])[:6]:
        print("  ✗ 回读重复（叠影）：", json.dumps(d, ensure_ascii=False)[:120], file=sys.stderr)
    for c in (v.get("extra") or [])[:6]:
        print("  ✗ 回读多出（本脚本色但不在清单）：", c[:80], file=sys.stderr)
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
    results, all_ok = {}, True
    for tpath, ppath, esch2 in zip(ns.titles, ns.placement, ns.esch2):
        titles = json.loads(Path(tpath).read_text(encoding="utf-8"))
        pl = json.loads(Path(ppath).read_text(encoding="utf-8"))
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
        results[page] = {"ok": ok, "result": r}
        if not ok:
            all_ok = False
        print(f"  装饰结果：{'成功 ✅（回读一致 + 磁盘已变化）' if ok else '未完全成功 ❌'}")
    if ns.out:
        Path(ns.out).write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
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

        n_ok = 0
        for name, fn in cases:
            try:
                ok, msg = fn()
            except Exception as exc:                  # noqa: BLE001
                ok, msg = False, "异常 %s: %s" % (type(exc).__name__, exc)
            n_ok += bool(ok)
            print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name, ("  <- " + msg) if not ok else ""))
    finally:
        pass
    print("decorate_sch selftest2 %d/%d" % (n_ok, len(cases)))
    return 0 if n_ok == len(cases) else 1


# ---------------------------------------------------------------------------
# 纯函数镜像 JS 里的清理/回读规则，供 --selftest 用真实事故数据做变异测试。
# 规则若改，两侧必须同步（JS 是实际执行的，这里只是为了让规则可被测试）。
# ---------------------------------------------------------------------------
import re as _re

_TITLE_RE = _re.compile(r"^[①②③④⑤⑥⑦⑧⑨⑩]")
_COLOR = "#1E6FD9"


def is_mine_py(text: str, color: str) -> bool:
    """与 decorate_sch.js 的 isMine 同规则（内容清单那一层由调用方并入）。"""
    return str(color or "").upper() == _COLOR or bool(_TITLE_RE.match(str(text or "")))


def verify_texts_py(canvas: list, plan_texts: list) -> dict:
    """canvas = [{content, color}]；返回 missing/dup/extra/mineTotal。
    叠印 = 同一内容出现 >1 次；孤儿 = 本脚本色但不在清单。"""
    want = set(plan_texts)
    mine = [t for t in canvas if is_mine_py(t.get("content"), t.get("color")) or t.get("content") in want]
    cnt = {}
    for t in mine:
        cnt[t["content"]] = cnt.get(t["content"], 0) + 1
    missing = [w for w in want if cnt.get(w, 0) == 0]
    dup = [{"text": w, "n": cnt[w]} for w in want if cnt.get(w, 0) > 1]
    extra = [t["content"] for t in mine if t["content"] not in want]
    return {"missing": missing, "dup": dup, "extra": extra, "mineTotal": len(mine), "expected": len(want)}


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
    cases.append(("变异：n1 叠印 3 次 → dup", any(d["text"] == "n1" and d["n"] == 3 for d in r["dup"]), True))
    r = verify_texts_py([t for t in canvas_good if t["content"] != "n4"], list(new))
    cases.append(("变异：n4 缺失 → missing", r["missing"] == ["n4"], True))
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
    n = 0
    for name, got, want in cases:
        ok = got == want; n += ok
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}")
    print(f"selftest {n}/{len(cases)}")
    return 0 if n == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
