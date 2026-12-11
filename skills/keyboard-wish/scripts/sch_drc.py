#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""原理图 DRC：用官方 SCH_Drc.check 跑出违规清单，并按级别汇总。

实测要点（2026-12-05，4.1.126）：
  1) 参数是【位置参数】check(strict, userInterface, includeVerboseError)，
     不是对象。传对象 {strict, ui, verbose} 时字段名对不上，得到无意义结果。
  2) 调用前必须等画布落稳：sch_Document.waitForAllDocsConsistent()。
     DRC 依赖画布重建结果，紧随 Source API 写入就调会读到旧快照。
  3) includeVerboseError=true 返回违规数组 ISCH_DrcError[]；false 返回布尔门禁
     （strict=true 时 warn 也计为不通过）。
  4) 「只有 warn 却返回 false」是预期行为，不是缺陷。

【第 48 个缺陷更正（2026-12-11）】下面这段「恒查第一页」的结论【已被证伪】，保留原文只作教训：
sch_Drc.check 查的是【全工程】。当时四路探针都没在 P2 上制造违规，对两个假设没有区分力。
现在的覆盖判据见 judge_coverage：靠「DRC 执行前本页在会话里读回的器件数 == 显式预期」。

第 42 个缺陷（2026-12-11，四路探针实证）：sch_Drc.check 【恒查第一页】，与当前激活页、
标签页开关、页清单顺序都无关。官方文档写「作用于当前激活的原理图」与实测不符。
所以本脚本按返回里 primitives[].sheet 过滤出本页违规，并把没被 DRC 查到的页
【显式登记为未覆盖】（drc_uncovered_pages），未覆盖一律让总结果不通过 ——
没验过的页不能算通过。详见 references/schematic-rules.md §13.10。

DRC 是网表完备性的唯一自动把关：几何校验只证明「网表里有的引脚接对了」，
查不出「器件漏进网表」（C5/R2/R3 整颗悬空、BCR401U 的 VS 脚漏接都是 DRC CHECKFLOATPIN 抓出来的）。

用法：
  python sch_drc.py --netlist 网表.json --session <id> [--out 报告.json] [--allow-float-from 悬空豁免.json]
退出码：0 无 error/fatalError 且无未豁免 warn；1 有；2 调用失败。

豁免语义（2026-12-05 纠正）：
  DRC 把同类违规打包成一条：22 个悬空引脚只在一条 CHECKFLOATPIN 里。
  旧逻辑「命中一个豁免对象就整条放行」会把 22 个脚全部放过——其中真有漏接也看不见
  （COL5 接错脚那次就是这样被 --allow U1.9,U1.10 整条掩盖的）。
  现在：一条违规【所有】目标都在豁免清单内才放行，否则整条算未豁免。
  豁免清单用 check_netlist.py 同一份 悬空豁免.json，保证「网表阶段放行的」和「DRC 阶段放行的」是同一组脚。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import find_cli, invoke  # noqa: E402
from eda_cli import CliError  # noqa: E402
from ensure_sch_active import ensure_sch_active  # noqa: E402
from sch_pages import dup_pages  # noqa: E402
from evidence_fingerprint import build_fingerprint  # noqa: E402

JS = r"""
const a = __CLI__.args;
const out = {};
try { out.consistent = await eda.sch_Document.waitForAllDocsConsistent(); }
catch (e) { out.consistentErr = String(e && e.message || e).slice(0,200); }
try {
  const v = await eda.sch_Drc.check(true, false, true);
  out.violations = Array.isArray(v) ? v : {__notArray: JSON.stringify(v).slice(0,300)};
} catch (e) { out.drcErr = String(e && e.message || e).slice(0,300); }
try { out.passed = await eda.sch_Drc.check(true, false, false); } catch (e) { out.passedErr = String(e.message).slice(0,200); }
// 第 48 个缺陷：DRC 查全工程（第 42 个缺陷的「恒查第一页」已证伪）。
// 把页清单带回来：Python 侧按页名反查本页 uuid，用来把违规按 primitives[].sheet 归到各页。
try {
  const ps = (await eda.dmt_Schematic.getAllSchematicPagesInfo()) || [];
  out.pages = ps.map(p => ({uuid: p.uuid, name: p.name || p.title}));
} catch (e) { out.pagesErr = String(e && e.message || e).slice(0,200); }
return out;
"""


def _targets(v):
    out = []
    for p in v.get("primitives", []):
        des = p.get("designator") or p.get("name") or ""
        pin = p.get("name") if p.get("designator") else None
        out.append(f"{des}.{pin}" if pin else des)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--netlist", required=True, nargs="+",
                    help="网表 JSON，提供 projectId/schematicName/pageName。多页给多份，逐页跑 DRC 后汇总")
    ap.add_argument("--session", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--allow", action="append", default=[],
                    help="（兼容）允许的悬空引脚，形如 CHECKFLOATPIN:U1.9,U1.10。整条违规全部目标都在豁免内才放行")
    ap.add_argument("--allow-float-from", default=None,
                    help="悬空豁免清单 JSON（与 check_netlist.py 同一份），CHECKFLOATPIN 的豁免对象从这里来")
    ap.add_argument("--expect-parts", action="append", default=[],
                    help="页名=器件数，可多次。覆盖判据的预期值：DRC 执行前本页在会话里读回的 part 数须等于它。"
                         "必须来自读回（器件读回_P*.json 的颗数），不要抄网表。多页工程不给 -> 全部判未覆盖")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)

    expect_parts = {}
    for spec in ns.expect_parts:
        page, sep, num = spec.partition("=")
        if not sep or not page.strip() or not num.strip().isdigit() or int(num) < 1:
            # 写错格式不能静默当成「没给预期」然后判未覆盖 —— 那会把输入错误伪装成设计结论
            print("输入错误：--expect-parts %r 格式应为 页名=正整数（如 P2=48）" % spec, file=sys.stderr)
            return 2
        expect_parts[page.strip()] = int(num)

    allowed = set()
    for spec in ns.allow:
        rule, sep, objs = spec.partition(":")
        if not sep or not rule.strip() or not objs.strip():
            # 旧写法静默失效：--allow U1.9,U1.10（漏写规则名）时 objs 为空串，
            # allowed 保持空集，用户以为放行了实际一条都没豁免。必须当输入错误拦下。
            print("输入错误：--allow %r 格式应为 规则名:对象,对象（漏了冒号或规则名/对象为空）" % spec,
                  file=sys.stderr)
            return 2
        for o in objs.split(","):
            if o.strip(): allowed.add((rule.strip(), o.strip()))
    if ns.allow_float_from:
        try:
            raw_allow = json.loads(Path(ns.allow_float_from).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print("输入错误：--allow-float-from %s" % exc, file=sys.stderr)
            return 2
        # 顶层可能是 list，也可能是 {"items": [...]}（与其它清单同形态）。
        # 旧写法假定 list，dict 形态直接 TypeError: string indices must be integers。
        if isinstance(raw_allow, dict):
            raw_allow = raw_allow.get("items", raw_allow.get("rows"))
        if not isinstance(raw_allow, list):
            print("输入错误：--allow-float-from 顶层应是数组或 {\"items\": [...]}（实际 %s）"
                  % type(raw_allow).__name__, file=sys.stderr)
            return 2
        for row in raw_allow:
            if not isinstance(row, dict) or "ref" not in row or "pins" not in row:
                print("输入错误：--allow-float-from 的条目缺 ref 或 pins：%r" % (row,), file=sys.stderr)
                return 2
            for pn in str(row["pins"]).split(","):
                if pn.strip(): allowed.add(("CHECKFLOATPIN", f"{row['ref']}.{pn.strip()}"))

    cli = find_cli(ns.cli)
    # 多份网表页名重复会让报告互相覆盖（后一份静默顶掉前一份，命令照样 exit 0）
    try:
        docs = [(p, load_netlist_doc(p)) for p in ns.netlist]
    except (ValueError, json.JSONDecodeError, OSError) as exc:
        print("输入错误：%s" % exc, file=sys.stderr)
        return 2
    probs = dup_pages([nl.get("pageName") or "(未给)" for _, nl in docs])
    for x in probs:
        print("输入错误：" + x, file=sys.stderr)
    if probs:
        return 2
    pages, all_pass = {}, True
    # ---- 阶段一：逐页激活并收集原始 DRC 返回（不判定，先把证据凑齐）----
    # 覆盖判定必须等所有页都跑完：DRC 恒查第一页，某页是否被查到要靠【本次全部返回】
    # 里的 sheet 反推，边跑边判会把「P1 有违规」误当成「P2 也验过了」。
    raw_by_page, page_uuid_by_name, page_list, parts_seen = {}, {}, None, {}
    for path, nl in docs:
        page = nl.get("pageName") or "(未给)"
        # 激活仍然要做：它顺带确认图页能打开就绪，且写操作类脚本都依赖它。
        # 但【不要】以为激活就能让 DRC 查到本页 —— 第 42 个缺陷实证激活无效。
        try:
            act = ensure_sch_active(cli, ns.session, page_name=page)
        except CliError as exc:
            print(f"页 {page} 未激活：{exc}", file=sys.stderr)
            return 2
        # 第 48 个缺陷：这个读回是「本页在会话里真有东西」的唯一正面证据，以前被丢掉。
        # 只认 part（componentType=="part"），图框不算。
        parts_seen[page] = act.get("parts")
        args = {k: nl[k] for k in ("projectId", "schematicName", "pageName") if k in nl}
        try:
            r = invoke(cli, ns.session, JS, args=args, timeout_ms=180000)
        except CliError as exc:
            # 调用失败必须 rc 2：与「设计不通过」rc 1 区分开，调用方才知道该重试会话
            print(f"页 {page} DRC 调用失败：{exc}", file=sys.stderr)
            return 2
        if not isinstance(r, dict):
            print(f"页 {page} DRC 返回不是对象：{r!r}", file=sys.stderr)
            return 2
        if r.get("drcErr") or not isinstance(r.get("violations"), list):
            print(f"页 {page} DRC 调用失败：", r.get("drcErr") or r.get("violations"), file=sys.stderr)
            return 2
        if r.get("passedErr"):
            # 布尔门禁是独立于违规数组的第二证据源。调用抛异常时它给不出结论，
            # 这时不能当「门禁通过」，必须 rc 2（少一道把关不能装作有）。
            print(f"页 {page} 布尔门禁调用失败：{r['passedErr']}", file=sys.stderr)
            return 2
        if r.get("pagesErr"):
            # 页清单拿不到 -> 无法反查本页 uuid -> 覆盖判定无依据，不能装作覆盖了
            print(f"页 {page} 页清单读取失败：{r['pagesErr']}", file=sys.stderr)
            return 2
        if page_list is None:
            page_list = r.get("pages") if isinstance(r.get("pages"), list) else None
        raw_by_page[page] = r

    # 页名 -> uuid。页清单各次返回应一致；取第一份非空的。
    for p in (page_list or []):
        if isinstance(p, dict) and p.get("name") and p.get("uuid"):
            page_uuid_by_name.setdefault(p["name"], p["uuid"])
    uuid_by_page = {pg: page_uuid_by_name.get(pg) for pg in raw_by_page}
    seen = collect_seen_sheets(list(raw_by_page.values()))
    seen_names = [p.get("name") for p in (page_list or [])
                  if isinstance(p, dict) and p.get("uuid") in seen]

    # ---- 阶段二：按 sheet 过滤 + 覆盖判定 + 报告 ----
    uncovered = []
    for page, r in raw_by_page.items():
        puuid = uuid_by_page.get(page)
        mine, other, unknown = split_by_page(r["violations"], puuid)
        # 归属未知的违规算本页（从严）：宁可多报一条，不可漏掉一条。
        mine_strict = mine + unknown
        covered, reason = judge_coverage(puuid, page_list, parts_seen.get(page), expect_parts.get(page))
        # 第 49 个缺陷：门禁是否决要看【整个工程】的原始数组，不是本页过滤后的
        report = judge_drc_page(mine_strict, r.get("passed"), allowed, page,
                                raw_total=len(mine) + len(other) + len(unknown))
        report["drc_covered"] = covered
        report["drc_coverage_reason"] = reason
        report["parts_read_before_drc"] = parts_seen.get(page)       # 第 48 个缺陷：覆盖的正面证据
        report["parts_expected"] = expect_parts.get(page)
        # 旁证（不是依据）：本页 sheet 出现在违规里 -> 它一定被查了；没出现不说明任何问题
        report["sheet_seen_in_violations"] = bool(puuid and puuid in seen)
        report["other_page_violations"] = len(other)
        report["unknown_sheet_violations"] = len(unknown)
        if not covered:
            uncovered.append({"pageName": page, "pageUuid": puuid, "reason": reason})
        pages[page] = report
        print(f"=== 页 {page} ===")
        print(f"违规 {report['total']} 条（另有 {len(other)} 条属他页、已排除）："
              f"{report['by_type']}；规则分布 {report['by_rule']}")
        print(f"  error/fatalError {report['hard_errors']} 条，未豁免 warn {report['unallowed_warnings']} 条，"
              f"已豁免 {report['allowed_warnings']} 条"
              + (f"（其中部分豁免 {report['partially_allowed']} 条：整条算未豁免）"
                 if report["partially_allowed"] else "")
              + (f"  ⚠ 级别不明 {report['unknown_type']} 条（按硬错处理）" if report["unknown_type"] else ""))
        for x in report["violations"]:
            if x["type"] in ("error", "fatalError"):
                flag = "  ❌"
            elif x["type"] == "warn":
                flag = "  [已豁免]" if x["fully_allowed"] else "  ⚠"
            else:
                flag = "  ❓"
            un = [t for t in x["targets"] if t not in x["allowed"]] if not x["fully_allowed"] else []
            tail = f"  未豁免：{', '.join(un[:10])}{' …' if len(un) > 10 else ''}" if un else ""
            print(f"{flag} {str(x['type']):10s} {str(x['rule']):18s} {len(x['targets'])} 个目标{tail}")
        print("  DRC 覆盖：", "已覆盖 ✅" if covered else "未覆盖 ❌", f"（{reason}）",
              f"| DRC 前读回 part {parts_seen.get(page)} / 预期 {expect_parts.get(page, '未给')}")
        print("  DRC 结果：", "通过 ✅" if report["pass"] else "未通过 ❌",
              "（布尔门禁 %s）" % report["gate_boolean"])
        if not report["pass"]:
            all_pass = False

    # 未覆盖的页一律让总结果不通过：没验过的页不能算通过（方案 A 的核心）。
    if uncovered:
        all_pass = False
        print("⚠ 以下页未被 DRC 覆盖（缺「DRC 执行前本页在会话里读回一致」的证据）：")
        for u in uncovered:
            print(f"  ❌ {u['pageName']}（uuid {u['pageUuid']}）：{u['reason']}")

    if ns.out:
        # 第 45 个缺陷：证据须记下「是对哪几份输入跑的」，否则门禁无法判新鲜度
        # （12-11 事故：G3-03 读 12-05 的证据，而网表 12-09 已换两页版，门禁仍报 pass）
        try:
            fp = build_fingerprint(list(ns.netlist)
                                   + ([ns.allow_float_from] if ns.allow_float_from else []))
        except OSError as exc:
            print("输入错误：建不了证据指纹（%s）：%s" % (ns.out, exc), file=sys.stderr)
            return 2
        try:
            Path(ns.out).write_text(json.dumps(
                {"pass": all_pass, "pages": pages, "drc_uncovered_pages": uncovered,
                 "drc_covered_sheets": sorted(seen), "drc_page_list": page_list,
                 "source_fingerprint": fp},
                ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError as exc:
            print("报告写不出（--out %s）：%s" % (ns.out, exc), file=sys.stderr)
            return 2
    print("总结果：", "通过 ✅" if all_pass else "未通过 ❌")
    return 0 if all_pass else 1


# ---------------------------------------------------------------------------
# 纯逻辑（可离线 selftest）：输入结构校验 + 单页 DRC 报告判定
# ---------------------------------------------------------------------------
def load_netlist_doc(path: str) -> dict:
    """读一份网表并校验结构。非法抛 ValueError（调用方 rc 2，区别于「设计不通过」rc 1）。"""
    nl = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(nl, dict) or not isinstance(nl.get("nets"), list):
        top = list(nl)[:6] if isinstance(nl, dict) else type(nl).__name__
        raise ValueError("%s 应是含 nets 的网表对象（实际顶层键 %s）" % (path, top))
    return nl


# ---------------------------------------------------------------------------
# 第 42 个缺陷（【结论已被第 48 个缺陷证伪】，2026-12-11）：sch_Drc.check 恒查第一页
# ---------------------------------------------------------------------------
# ⚠ 下面这段是当时的记录，【结论是错的】，保留是因为「错在哪」比结论更有用：
#   四路探针操纵的都是激活页 / 页序 / 标签页，观测的都是「返回里出现了谁的 sheet」，
#   而 P2 上【没有被制造任何违规】。在「查全工程」和「恒查 P1」两个假设下，观测结果完全相同。
#   实验对假设没有区分力 —— 这是「恒真断言」在实验设计层面的同类错误。
#   正确做法：要证伪「DRC 不查 P2」，必须在 P2 上放一个【已知应该违规】的对象做阳性对照。
#
# 当时的四路探针（返回的 primitives[].sheet 恒为 P1 的 uuid —— 因为只有 P1 有违规）：
#   ① 交替 ensure_sch_active P1/P2          -> sheet 恒 P1
#   ② reorderSchematicPages 把 P2 排第一     -> sheet 恒 P1（reorder 本身 ok=true 且回读生效）
#   ③ 只开 P2 的标签页、关掉 P1              -> sheet 恒 P1（splitTree 确认 P1 已不在标签页）
#   ④ P2 排第一 + 激活 P1 / 激活 P2          -> sheet 恒 P1
# 官方文档写「DRC 作用于当前激活的原理图」，实测只覆盖第一页 —— 文档与行为不符。
# sch_Drc 只有 check 一个方法、无页参数；check(false,false,true) 返回 None。
#
# 因此【记忆里「sch_Drc.check 取当前激活页」这条是错的】，按它实现的逐页激活没有生效：
# 多页工程里 P2 的 DRC 结论被 P1 的违规完全遮蔽（本次 P1 与 P2 的 violations 逐字节相同，
# 22 条目标全是 R1/R2/R3/C1/C2/C3/GND/U1.*/J1.*，无一条 SW/D —— P2 的 48 颗器件一条没查）。
#
# 当时据此定的覆盖判据（「本页 sheet 不在返回里 = 未覆盖」）把干净页一律判成假红，
# 已被 judge_coverage 的新语义取代（靠会话读回 + 显式预期）。


def _sheets_of(v):
    """一条违规里出现的 sheet uuid 集合；判不出来时返回 None（归属未知）。

    任一图元缺 sheet 就返回 None —— 不能因为「有图元带 sheet」而认定归属已知，
    也不能因为缺字段就把它丢掉（漏报比误报危险）。
    """
    prims = v.get("primitives")
    if not isinstance(prims, list):
        return None
    out = set()
    for p in prims:
        if not isinstance(p, dict) or not p.get("sheet"):
            return None
        out.add(p["sheet"])
    return out or None            # primitives 为空列表：没有图元可判，归属未知


def split_by_page(violations, page_uuid):
    """按 primitives[].sheet 把违规拆成 (本页, 他页, 归属未知)。从严：未知由调用方算进本页。

    判据：
      · 违规不是对象 / page_uuid 没拿到        -> 未知
      · 任一图元缺 sheet 或 primitives 非列表   -> 未知
      · sheet 集合含 page_uuid（含本页+他页混合）-> 本页（混合算本页，不漏报）
      · sheet 集合全是别的页                    -> 他页
    """
    mine, other, unknown = [], [], []
    for v in violations:
        if page_uuid is None or not isinstance(v, dict):
            unknown.append(v)
            continue
        sh = _sheets_of(v)
        if sh is None:
            unknown.append(v)
            continue
        (mine if page_uuid in sh else other).append(v)
    return mine, other, unknown


def collect_seen_sheets(results):
    """本次 DRC 实际查到哪些 sheet（并集）。results 是各页 invoke 的返回 dict 列表。

    只收「确实带 sheet 的图元」；缺字段的图元不贡献证据（它不能证明任何页被查过）。
    """
    seen = set()
    for r in results:
        if not isinstance(r, dict):
            continue
        vs = r.get("violations")
        if not isinstance(vs, list):
            continue
        for v in vs:
            if not isinstance(v, dict):
                continue
            prims = v.get("primitives")
            if not isinstance(prims, list):
                continue
            for p in prims:
                if isinstance(p, dict) and p.get("sheet"):
                    seen.add(p["sheet"])
    return seen


def judge_coverage(page_uuid, all_pages, parts_seen=None, parts_expected=None):
    """(covered, reason)。第 48 个缺陷：DRC 查全工程，返回里只有【违规】——
    对一页没有违规的图纸，它永远给不出「这页被查过」的正面证据（页是空的 / 没加载，返回一模一样）。
    所以覆盖不能从返回值反推，必须另找正面证据：

      covered = 页 uuid 拿到 ∧ 本页在会话里读回的 part 数 == 显式预期

    · 工程只有一页：DRC 查全工程 = 查本页，必然覆盖（干净的单页工程不误报）
    · 页 uuid 没拿到（页清单里找不到）：未覆盖
    · 没给预期（parts_expected is None）：未覆盖。不设默认值——无从判断就不能装作覆盖了
    · 读回不是非负整数（None/畸形）：未覆盖
    · 读回 != 预期：未覆盖。读回 0 = 页是空的或没加载；偏多偏少都说明会话里的图不是要验的那张
    · 读回 == 预期 且 > 0：覆盖

    【不再使用】返回里的 sheet 集合：本页 sheet 出现在违规里只证明「有违规时它被查了」，
    没出现不说明任何问题。旧版据此判「未覆盖」，把干净页一律判成假红（第 42 个缺陷的错误根源）。
    """
    pages = all_pages if isinstance(all_pages, list) else None
    if pages is not None and len(pages) == 1:
        return True, "工程只有一页：DRC 查全工程，即本页"
    if not page_uuid:
        return False, "页清单里找不到本页 uuid，无法判定是否被 DRC 覆盖"
    if parts_expected is None:
        return False, "未给 --expect-parts 预期：无从判断本页在会话里是否有内容（多页工程不给即判未覆盖）"
    if not isinstance(parts_seen, int) or isinstance(parts_seen, bool) or parts_seen < 0:
        return False, "DRC 执行前未读回本页器件数（%r）" % (parts_seen,)
    if parts_seen != parts_expected:
        return False, ("DRC 执行前本页读回 part %d，预期 %d：页是空的 / 没加载，或会话里的图不是要验的那张"
                       % (parts_seen, parts_expected))
    return True, "DRC 查全工程；执行前本页读回 part %d == 预期 %d" % (parts_seen, parts_expected)


HARD_TYPES = ("error", "fatalError")
WARN_TYPE = "warn"


def judge_drc_page(violations, gate, allowed, page, raw_total=None) -> dict:
    """由「本页违规数组 + 布尔门禁 + 豁免集合」判定本页，返回报告 dict。

    raw_total（第 49 个缺陷）：DRC 返回的【过滤前】原始违规条数。门禁 gate 是全工程布尔值，
    「本页 0 行 + gate False」不再足以否决——gate False 可能完全由他页一条已豁免的 warn 解释。
    否决只在 gate False 且【整个工程的原始数组为空】时成立（门禁说没过，数组却给不出任何解释）。
    raw_total=None 表示调用方没有过滤（单页工程 / 旧调用），此时原始数组就是本页数组，行为不变。

    豁免语义（2026-12-05 纠正，多页未改）：
      DRC 把同类违规打包成一条（22 个悬空引脚只在一条 CHECKFLOATPIN 里）。
      「命中一个豁免对象就整条放行」会把 22 个脚全部放过——其中真有漏接也看不见。
      所以：一条违规【所有】目标都在豁免内才放行，命中一部分仍算未豁免。

    两条必须「白名单外从严」的规则（2026-12-10 独立审查 S-06 / S-07）：
      ① type 不在 {error, fatalError, warn} 内的违规，旧写法既不进 hard 也不进
         warn_unallowed -> 计入 total 却完全不影响 pass，DRC 判「通过 ✅」。
         大小写差异（Warning/WARN）、新增级别、null 都可能撞上。未知级别一律按硬错。
      ② 官方布尔门禁 gate 是独立于违规数组的第二证据源。旧写法只把它写进报告，
         pass 完全由 violations 重算 -> 数组为空而门禁为 false 时脚本判通过。

    为什么 gate 不能无条件否决（首版写错的地方）：
      门禁是 sch_Drc.check(strict=true)，warn 也计为不通过，而它【不知道】Python 侧的豁免。
      一条 warn 被我们显式豁免时门禁照样是 false。若「gate is False 即不通过」，
      整个豁免机制作废（D2 因此回归失败）。
      所以 gate 只在【违规数组给不出任何解释】时作独立否决 —— 即数组为空（或全是非对象）。
      数组非空时，任何真实违规都已在数组里被判定，pass 由数组决定。
    """
    rows = []
    for i, v in enumerate(violations):
        if not isinstance(v, dict):
            rows.append({"type": None, "rule": "(非对象 #%d)" % i, "targets": [],
                         "allowed": [], "fully_allowed": False})
            continue
        tg = _targets(v)
        rule = v.get("rule")
        if rule is None:
            # 缺 rule 不能 KeyError（未捕获异常 rc=1，与「设计不通过」同码）
            rule = "(缺 rule #%d)" % i
        hits = [t for t in tg if (rule, t) in allowed]
        fully = bool(tg) and len(hits) == len(tg)
        rows.append({"type": v.get("type"), "rule": rule, "targets": tg,
                     "allowed": hits, "fully_allowed": fully})
    hard = [x for x in rows if x["type"] in HARD_TYPES]
    warn_unallowed = [x for x in rows if x["type"] == WARN_TYPE and not x["fully_allowed"]]
    unknown = [x for x in rows if x["type"] not in HARD_TYPES and x["type"] != WARN_TYPE]
    partially = [x for x in rows if x["allowed"] and not x["fully_allowed"]]
    by_type = Counter(str(x["type"]) for x in rows)
    by_rule = Counter(str(x["rule"]) for x in rows)
    # 门禁独立否决只在【整个工程的原始数组】给不出解释时生效（见 docstring；第 49 个缺陷）
    # raw_total 只认非 bool 的非负整数；None / 畸形值回落到本页行数（= 没过滤，单页语义，从严）
    if isinstance(raw_total, int) and not isinstance(raw_total, bool) and raw_total >= 0:
        unexplained_total = raw_total
    else:
        unexplained_total = len(rows)
    gate_veto = (gate is False) and not unexplained_total
    passed = (len(hard) == 0 and len(warn_unallowed) == 0 and len(unknown) == 0
              and not gate_veto)
    return {"pageName": page, "gate_boolean": gate, "gate_veto": gate_veto, "raw_total": unexplained_total, "total": len(rows),
            "by_type": dict(by_type), "by_rule": dict(by_rule),
            "hard_errors": len(hard), "unallowed_warnings": len(warn_unallowed),
            "unknown_type": len(unknown),
            "allowed_warnings": sum(1 for x in rows if x["type"] == WARN_TYPE and x["fully_allowed"]),
            "partially_allowed": len(partially), "pass": passed, "violations": rows}


# ---------------------------------------------------------------------------
# selftest（登记式，分母 = 登记条数）
# ---------------------------------------------------------------------------
def _selftest() -> int:
    cases = []

    def case(name, fn):
        cases.append((name, fn))

    def expect(cond, msg=""):
        return (True, "") if cond else (False, msg or "条件为假")

    P1U, P2U = "u-p1", "u-p2"

    def pages_info():
        """JS 里 getAllSchematicPagesInfo 的真实形态（只带 uuid/name）。"""
        return [{"uuid": P1U, "name": "P1"}, {"uuid": P2U, "name": "P2"}]

    def vio_sheet(t, rule, targets, sheet):
        """带 primitives[].sheet 的违规 —— DRC 真实返回形态。"""
        v = vio(t, rule, targets)
        for p in v["primitives"]:
            p["sheet"] = sheet
        return v

    def ret(violations, passed=True, pages=None):
        """invoke 的完整返回形态：违规数组 + 布尔门禁 + 页清单。"""
        return {"violations": violations, "passed": passed,
                "pages": pages_info() if pages is None else pages}

    def vio(t, rule, targets):
        """targets = ["U1.9", "R7", ...] -> primitives 形态（designator + 可选 name）。
        无点号的整体目标（整颗器件）不能强拆成 designator.name，否则 split 会 ValueError。"""
        prims = []
        for x in targets:
            if "." in x:
                d, p = x.split(".", 1)
                prims.append({"designator": d, "name": p})
            else:
                prims.append({"designator": x})
        return {"type": t, "rule": rule, "primitives": prims}

    def allow(pairs):
        return set(pairs)

    try:
        case("D1 无违规：通过", lambda: expect(
            judge_drc_page([], True, set(), "P1")["pass"], ""))

        def _d2():
            vs = [vio("warn", "CHECKFLOATPIN", ["U1.9", "U1.10"])]
            rep = judge_drc_page(vs, False, allow([("CHECKFLOATPIN", "U1.9"), ("CHECKFLOATPIN", "U1.10")]), "P1")
            return expect(rep["pass"] and rep["allowed_warnings"] == 1 and rep["unallowed_warnings"] == 0,
                          "得到 %s" % ({k: rep[k] for k in ("pass", "allowed_warnings", "unallowed_warnings")},))
        case("D2 整条目标全在豁免内：放行", _d2)

        # 核心：22 个脚打包成一条，只豁免 2 个 -> 必须仍算未豁免（COL5 接错脚那次就是这样被掩盖的）
        def _d3():
            tg = ["U1.%d" % i for i in range(1, 23)]
            vs = [vio("warn", "CHECKFLOATPIN", tg)]
            rep = judge_drc_page(vs, False, allow([("CHECKFLOATPIN", "U1.9"), ("CHECKFLOATPIN", "U1.10")]), "P1")
            return expect((not rep["pass"]) and rep["unallowed_warnings"] == 1
                          and rep["partially_allowed"] == 1 and rep["allowed_warnings"] == 0,
                          "得到 %s" % ({k: rep[k] for k in ("pass", "unallowed_warnings", "partially_allowed")},))
        case("D3 只豁免 22 个里的 2 个：整条仍算未豁免（不得掩盖漏接）", _d3)

        def _d4():
            vs = [vio("warn", "CHECKFLOATPIN", ["U1.9"])]
            rep = judge_drc_page(vs, False, allow([("CHECKFLOATPIN", "U1.10")]), "P1")
            return expect((not rep["pass"]) and rep["partially_allowed"] == 0,
                          "得到 %s" % (rep["partially_allowed"],))
        case("D4 豁免清单里没有这条违规的对象：未豁免", _d4)

        def _d5():
            vs = [vio("error", "MISSDEVICE", ["R7"])]
            rep = judge_drc_page(vs, False, allow([("MISSDEVICE", "R7")]), "P1")
            return expect((not rep["pass"]) and rep["hard_errors"] == 1,
                          "得到 %s" % (rep["hard_errors"],))
        case("D5 error 即使目标全在豁免内：仍不通过（豁免只管 warn）", _d5)

        def _d6():
            vs = [vio("fatalError", "X", ["U1"])]
            rep = judge_drc_page(vs, False, set(), "P1")
            return expect((not rep["pass"]) and rep["hard_errors"] == 1, "")
        case("D6 fatalError：不通过", _d6)

        def _d7():
            # 目标为空的违规：不能因为「没有未豁免目标」而放行
            vs = [{"type": "warn", "rule": "CHECKFLOATPIN", "primitives": []}]
            rep = judge_drc_page(vs, False, set(), "P1")
            return expect((not rep["pass"]) and rep["unallowed_warnings"] == 1,
                          "得到 %s" % (rep["unallowed_warnings"],))
        case("D7 目标为空的 warn：不得放行", _d7)

        def _d8():
            vs = [vio("warn", "CHECKFLOATPIN", ["U1.9"]), vio("warn", "CHECKFLOATPIN", ["R2.1"])]
            rep = judge_drc_page(vs, False, allow([("CHECKFLOATPIN", "U1.9")]), "P1")
            return expect((not rep["pass"]) and rep["allowed_warnings"] == 1 and rep["unallowed_warnings"] == 1,
                          "得到 %s" % (rep,))
        case("D8 两条违规一条全豁免一条未豁免：整体不通过", _d8)

        def _d9():
            rep = judge_drc_page([vio("warn", "A", ["U1.1"]), vio("warn", "B", ["U1.2"])], False, set(), "P2")
            return expect(rep["pageName"] == "P2" and rep["by_type"] == {"warn": 2}
                          and rep["by_rule"] == {"A": 1, "B": 1}, "得到 %s" % (rep,))
        case("D9 报告带页名与分类计数", _d9)

        def _d10():
            return expect(_targets(vio("warn", "R", ["U1.9"])) == ["U1.9"], "")
        case("D10 _targets：designator.name", _d10)

        def _d11():
            v = {"type": "warn", "rule": "R", "primitives": [{"name": "整块"}]}
            return expect(_targets(v) == ["整块"], "得到 %s" % (_targets(v),))
        case("D11 _targets：无 designator 时退回 name（不拼成 None.x）", _d11)

        case("D12 dup_pages 两页不同名：无问题", lambda: expect(
            dup_pages(["P1", "P2"]) == [], ""))
        case("D13 dup_pages 页名重复：拦下", lambda: expect(
            len(dup_pages(["P1", "P1"])) == 1, ""))

        # ---- S-06：type 白名单外必须从严（2026-12-10 独立审查）----
        def _d14():
            # 审查逐个投喂的五个白名单外 type：旧写法全部 pass=True（计入 total 却不影响 pass）
            bad = []
            for t in ("warning", "Warning", "info", None, "WARN"):
                rep = judge_drc_page([vio(t, "CHECKFLOATPIN", ["U1.9"])], True, set(), "P1")
                if rep["pass"] or rep["unknown_type"] != 1:
                    bad.append("%r -> pass=%s unknown=%s" % (t, rep["pass"], rep["unknown_type"]))
            return expect(not bad, "白名单外仍放行：%s" % (bad,))
        case("D14 type 白名单外（warning/Warning/info/None/WARN）：一律按硬错（S-06）", _d14)

        def _d15():
            # 白名单外的违规即使目标全在豁免内也不放行——豁免只管 warn
            rep = judge_drc_page([vio("warning", "CHECKFLOATPIN", ["U1.9"])], True,
                                 allow([("CHECKFLOATPIN", "U1.9")]), "P1")
            return expect((not rep["pass"]) and rep["unknown_type"] == 1, "得到 %s" % (rep,))
        case("D15 白名单外 type 即使目标全豁免：仍不通过", _d15)

        # ---- S-07：官方布尔门禁必须参与判定 ----
        def _d16():
            # 违规数组为空但门禁为 false —— 旧写法 pass=True，官方门禁判不通过而脚本判通过
            rep = judge_drc_page([], False, set(), "P1")
            return expect((not rep["pass"]) and rep["gate_boolean"] is False and rep["gate_veto"],
                          "得到 pass=%s gate=%s veto=%s" % (rep["pass"], rep["gate_boolean"], rep["gate_veto"]))
        case("D16 违规数组空但布尔门禁 false：不通过（S-07）", _d16)

        def _d17():
            # gate 为 None（未取到）时不猜，由 violations 决定
            rep = judge_drc_page([], None, set(), "P1")
            return expect(rep["pass"] and not rep["gate_veto"],
                          "gate=None 且无违规却判不通过：%s" % (rep["pass"],))
        case("D17 布尔门禁未取到（None）：不猜，由违规数组决定", _d17)

        def _d18():
            # gate=True 且无违规：通过（正向，确认门禁没把正常情况误伤）
            return expect(judge_drc_page([], True, set(), "P1")["pass"], "")
        case("D18 布尔门禁 true 且无违规：通过", _d18)

        def _d29():
            # 门禁否决的边界：数组非空时 gate false 不得否决 —— 否则豁免机制作废
            # （strict=true 的门禁不知道 Python 侧豁免，一条已豁免的 warn 也会让门禁 false）
            vs = [vio("warn", "CHECKFLOATPIN", ["U1.9"])]
            rep = judge_drc_page(vs, False, allow([("CHECKFLOATPIN", "U1.9")]), "P1")
            return expect(rep["pass"] and not rep["gate_veto"],
                          "已豁免的 warn 被门禁否决了：pass=%s veto=%s" % (rep["pass"], rep["gate_veto"]))
        case("D29 数组非空且已豁免：gate false 不否决（否则豁免机制失效）", _d29)

        def _d30():
            # 数组非空且有未豁免违规：gate false 也不额外否决（数组已经判不通过）
            vs = [vio("warn", "CHECKFLOATPIN", ["U1.9"])]
            rep = judge_drc_page(vs, False, set(), "P1")
            return expect((not rep["pass"]) and not rep["gate_veto"],
                          "pass=%s veto=%s" % (rep["pass"], rep["gate_veto"]))
        case("D30 数组非空且未豁免：不通过由数组给出，门禁不重复否决", _d30)

        # ---- M-19：违规对象缺 rule 不能 KeyError ----
        def _d19():
            rep = judge_drc_page([{"type": "warn", "primitives": [{"designator": "U1", "name": "9"}]}],
                                 True, set(), "P1")
            return expect((not rep["pass"]) and "缺 rule" in str(rep["by_rule"]),
                          "得到 %s" % (rep["by_rule"],))
        case("D19 违规缺 rule：不抛 KeyError，记为结构问题（M-19）", _d19)

        def _d20():
            rep = judge_drc_page(["不是对象"], True, set(), "P1")
            return expect((not rep["pass"]) and rep["unknown_type"] == 1, "得到 %s" % (rep,))
        case("D20 违规数组里混入非对象：不抛异常，按级别不明处理", _d20)

        # ---- main() 层端到端（selftest 只测纯函数时 main() 零覆盖）----
        import json as _json
        import shutil as _shutil
        import tempfile as _tempfile
        import e2e_stub
        mod = sys.modules[__name__]
        td = Path(_tempfile.mkdtemp(prefix="sch_drc_selftest_"))

        def dump(name, obj):
            p = td / name
            p.write_text(_json.dumps(obj, ensure_ascii=False), encoding="utf-8")
            return str(p)

        nl_ok = {"projectId": "PID", "schematicName": "Schematic1", "pageName": "P1", "nets": []}

        def _d21():
            p = dump("nl.json", nl_ok)
            outp = str(td / "rep.json")
            # 单页工程：DRC 恒查第一页即本页 -> 覆盖成立 -> rc=0
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--netlist", p, "--session", "S", "--out", outp],
                invoke_ret={"violations": [], "passed": True,
                            "pages": [{"uuid": P1U, "name": "P1"}]})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            if not Path(outp).exists():
                return (False, "rc=%s 但 --out 报告没写出" % rc)
            doc = _json.loads(Path(outp).read_text(encoding="utf-8"))
            # 第 45 个缺陷：证据须带 source_fingerprint，否则门禁无法判新鲜度
            fp = doc.get("source_fingerprint")
            if not isinstance(fp, dict) or "nl.json" not in fp:
                return (False, "报告缺 source_fingerprint 或没记 nl.json：%r" % (fp,))
            return expect(rc == 0 and doc["pass"] is True, "rc=%s doc=%s" % (rc, doc.get("pass")))
        case("D21 main() 端到端：无违规 -> rc=0 且 --out 写出（含 source_fingerprint）", _d21)

        def _d45():
            # 第 45 个缺陷端到端：指纹值必须等于输入文件的真实 md5（不能是占位/自造）
            p = dump("nl45.json", nl_ok)
            outp = str(td / "rep45.json")
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--netlist", p, "--session", "S", "--out", outp],
                invoke_ret={"violations": [], "passed": True,
                            "pages": [{"uuid": P1U, "name": "P1"}]})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            if not Path(outp).exists():
                return (False, "rc=%s 但 --out 报告没写出" % rc)
            doc = _json.loads(Path(outp).read_text(encoding="utf-8"))
            fp = doc.get("source_fingerprint") or {}
            from evidence_fingerprint import file_md5 as _fm
            want = _fm(p)
            got = fp.get("nl45.json")
            if got != want:
                return (False, "指纹值 %r 不等于输入文件真实 md5 %r" % (got, want))
            return (True, "")
        case("D45 main() 端到端：指纹值等于输入文件真实 md5（第 45 个缺陷）", _d45)

        def _d22():
            # S-06 在 main() 层：白名单外 type 必须让 main() 返回 1
            p = dump("nl2.json", nl_ok)
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--netlist", p, "--session", "S"],
                invoke_ret={"violations": [vio("warning", "CHECKFLOATPIN", ["U1.9"])], "passed": True})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 1 and "级别不明" in out, "rc=%s out=%s" % (rc, out[-300:]))
        case("D22 main() 白名单外 type：rc=1 并打印「级别不明」（S-06）", _d22)

        def _d23():
            # S-07 在 main() 层：门禁 false 必须让 main() 返回 1
            p = dump("nl3.json", nl_ok)
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--netlist", p, "--session", "S"],
                invoke_ret={"violations": [], "passed": False})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 1 and "布尔门禁 False" in out, "rc=%s out=%s" % (rc, out[-300:]))
        case("D23 main() 违规空但门禁 false：rc=1（S-07）", _d23)

        def _d24():
            # 布尔门禁调用抛异常（passedErr）：少一道把关不能装作有 -> rc=2
            p = dump("nl4.json", nl_ok)
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--netlist", p, "--session", "S"],
                invoke_ret={"violations": [], "passedErr": "boom"})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 2 and "布尔门禁调用失败" in err, "rc=%s err=%s" % (rc, err[-300:]))
        case("D24 main() passedErr：rc=2（门禁拿不到结论不算通过）", _d24)

        def _d25():
            # M-20：--allow 漏冒号必须 rc=2，不能静默失效
            p = dump("nl5.json", nl_ok)
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--netlist", p, "--session", "S", "--allow", "U1.9"],
                invoke_ret={"violations": [], "passed": True})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 2 and "漏了冒号" in err and len(calls) == 0,
                          "rc=%s calls=%d err=%s" % (rc, len(calls), err[-300:]))
        case("D25 main() --allow 漏冒号：rc=2 而非静默失效（M-20）", _d25)

        def _d26():
            # M-20：--allow-float-from 顶层是 dict（{"items": [...]}）要能吃，不能 TypeError。
            # 豁免成功 -> rc=0（不是 1）：门禁 false 也不得否决，因为数组非空且已全豁免（D29 同理）
            p = dump("nl6.json", nl_ok)
            fa = dump("fa.json", {"items": [{"ref": "U1", "pins": "9,10"}]})
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--netlist", p, "--session", "S", "--allow-float-from", fa],
                invoke_ret={"violations": [vio_sheet("warn", "CHECKFLOATPIN",
                                                     ["U1.9", "U1.10"], P1U)],
                            "passed": False,
                            "pages": [{"uuid": P1U, "name": "P1"}]})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 0 and "已豁免 1 条" in out and "通过" in out,
                          "rc=%s out=%s err=%s" % (rc, out[-400:], err[-300:]))
        case("D26 main() --allow-float-from 是 {\"items\":[...]}：能吃并正确豁免（M-20）", _d26)

        def _d27():
            # M-16：invoke 抛 CliError -> rc=2
            p = dump("nl7.json", nl_ok)
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--netlist", p, "--session", "S"], invoke_exc=CliError("会话超时"))
            if exc is not None:
                return (False, "CliError 冒泡了（应转 rc 2）：%s" % (exc,))
            return expect(rc == 2 and "调用失败" in err, "rc=%s err=%s" % (rc, err[-300:]))
        case("D27 main() invoke 抛 CliError：rc=2 而非冒泡（M-16）", _d27)

        def _d28():
            # M-17：网表文件不存在 / 顶层是数组 -> rc=2
            arr = dump("arr.json", [{"net": "A", "pins": ["U1.1"]}])
            for label, arg in (("文件不存在", str(td / "没有.json")), ("顶层是数组", arr)):
                rc, out, err, calls, exc = e2e_stub.run_main(mod, ["--netlist", arg, "--session", "S"])
                if exc is not None:
                    return (False, "%s 却抛异常 %s: %s" % (label, type(exc).__name__, exc))
                if rc != 2 or "输入错误" not in err:
                    return (False, "%s：rc=%s err=%s" % (label, rc, err[-200:]))
            return (True, "")
        case("D28 main() 网表不存在/顶层是数组：rc=2 不冒泡（M-17）", _d28)

        # ---- 第 48 个缺陷：DRC 查全工程；覆盖 = 会话读回 == 显式预期 ----
        # 拆分（split_by_page）照旧：返回的是全工程违规，按 sheet 归到各页是对的。
        # 变的只是「覆盖」：不再看本页 sheet 有没有出现，改看 DRC 执行前的读回。
        def _d31():
            # 核心：P2 的返回里全是 P1 的违规（本次实测 P1/P2 violations 逐字节相同）
            # -> 过滤后本页 0 条，且判未覆盖
            vs = [vio_sheet("warn", "NETOBJECTONGRID", ["R6"], P1U),
                  vio_sheet("warn", "CHECKFLOATPIN", ["U1.9"], P1U)]
            mine, other, unknown = split_by_page(vs, P2U)
            # P2 干净：拆分后本页 0 条。覆盖【不再】因此判未覆盖 —— P2 读回 48 == 预期 48 就是覆盖
            cov, why = judge_coverage(P2U, pages_info(), parts_seen=48, parts_expected=48)
            return expect(mine == [] and len(other) == 2 and unknown == [] and cov,
                          "mine=%s other=%d cov=%s why=%s" % (mine, len(other), cov, why))
        case("D31 P2 干净（返回全是 P1 违规）：拆分后本页 0 条，读回一致则判已覆盖（第 48 个缺陷）", _d31)

        def _d32():
            # P1 本页：违规带本页 sheet -> 认本页且覆盖
            vs = [vio_sheet("warn", "NETOBJECTONGRID", ["R6"], P1U)]
            mine, other, unknown = split_by_page(vs, P1U)
            cov, why = judge_coverage(P1U, pages_info(), parts_seen=21, parts_expected=21)
            return expect(len(mine) == 1 and other == [] and cov, "mine=%d cov=%s" % (len(mine), cov))
        case("D32 本页违规带本页 sheet：认本页且判已覆盖", _d32)

        def _d33():
            # 混合 sheet（一条违规同时含两页图元）：算本页，不漏报
            vs = [vio("warn", "X", ["U1.9", "SW00.1"])]
            for p in vs[0]["primitives"]:
                p["sheet"] = P1U
            vs[0]["primitives"][1]["sheet"] = P2U
            mine, other, unknown = split_by_page(vs, P2U)
            return expect(len(mine) == 1 and other == [], "mine=%d other=%d" % (len(mine), len(other)))
        case("D33 一条违规跨两页（混合 sheet）：算本页，不漏报", _d33)

        def _d34():
            # 图元缺 sheet -> 归属未知 -> 由调用方算进本页（从严）
            vs = [vio("warn", "X", ["U1.9"])]          # 无 sheet 字段
            mine, other, unknown = split_by_page(vs, P1U)
            return expect(mine == [] and len(unknown) == 1 and other == [],
                          "mine=%d unknown=%d other=%d" % (len(mine), len(unknown), len(other)))
        case("D34 图元缺 sheet：归属未知（调用方算本页，从严）", _d34)

        def _d35():
            # page_uuid 为 None（页清单里找不到本页）-> 全部未知 + 未覆盖
            vs = [vio_sheet("warn", "X", ["U1.9"], P1U)]
            mine, other, unknown = split_by_page(vs, None)
            cov, why = judge_coverage(None, pages_info(), parts_seen=21, parts_expected=21)
            return expect(mine == [] and other == [] and len(unknown) == 1 and not cov,
                          "unknown=%d cov=%s" % (len(unknown), cov))
        case("D35 页清单里找不到本页 uuid：全部未知且判未覆盖", _d35)

        def _d36():
            # 单页工程：DRC 恒查第一页即本页 -> 必然覆盖（干净单页工程不误报）
            cov, why = judge_coverage(P1U, [{"uuid": P1U, "name": "P1"}])
            return expect(cov, "cov=%s why=%s" % (cov, why))
        case("D36 单页工程：判已覆盖（干净单页工程不误报）", _d36)

        def _d37():
            # 多页工程：读回 == 预期 -> 覆盖（旧版在这里因「零违规无法反推」判未覆盖 —— 假红）
            cov, why = judge_coverage(P2U, pages_info(), parts_seen=48, parts_expected=48)
            return expect(cov and "48" in why, "cov=%s why=%s" % (cov, why))
        case("D37 多页工程读回==预期：判已覆盖（旧版因零违规判未覆盖 = 假红）", _d37)

        def _d58():
            # 没给预期：无从判断 -> 未覆盖。不设默认值（恒真防线：删掉这条判断就会全绿）
            cov, why = judge_coverage(P2U, pages_info(), parts_seen=48)
            return expect(not cov and "--expect-parts" in why, "cov=%s why=%s" % (cov, why))
        case("D58 没给 --expect-parts 预期：判未覆盖（不设默认值）", _d58)

        def _d59():
            # 读回 0：页是空的 / 没加载。旧版与「干净页」分不开；新版必须判未覆盖
            cov, why = judge_coverage(P2U, pages_info(), parts_seen=0, parts_expected=48)
            # 读回 != 预期（偏多）：会话里的图不是要验的那张
            cov2, why2 = judge_coverage(P2U, pages_info(), parts_seen=49, parts_expected=48)
            return expect(not cov and not cov2, "cov=%s cov2=%s" % (cov, why2))
        case("D59 读回 0 / 读回≠预期：判未覆盖（空页、没加载、图不对）", _d59)

        def _d60():
            # 读回缺失或畸形（stub 没给 / True / "48" / 负数）：一律未覆盖。
            # bool 是 int 的子类 —— True == 1 会被当「读回 1 颗」，必须单独挡
            # 预期值要【等于读回值】再测，否则「读回 != 预期」那条会先挡下，类型检查根本没被考到
            # （M5 变异漏网的根因：删掉 bool 检查后 True 配预期 1 被判覆盖，而旧用例全用预期 48）
            bad = [(None, None), (True, 1), (False, 0), ("48", 48), (48.0, 48), ([48], 48)]
            wrongly = [v for v in bad if judge_coverage(P2U, pages_info(), parts_seen=v[0], parts_expected=v[1])[0]]
            # 负数没有「相等且合法」的预期（--expect-parts 不接受 <1），单列
            if judge_coverage(P2U, pages_info(), parts_seen=-1, parts_expected=-1)[0]:
                wrongly.append(-1)
            return expect(not wrongly, "这些畸形读回被判成覆盖了：%r" % (wrongly,))
        case("D60 读回缺失/畸形（None、bool、字符串、浮点、列表、负数；预期取相等值）：判未覆盖", _d60)

        def _d38():
            # collect_seen_sheets：只收确实带 sheet 的图元；缺字段不贡献证据
            vs = [vio_sheet("warn", "A", ["U1.9"], P1U), vio("warn", "B", ["U1.10"])]
            seen = collect_seen_sheets([{"violations": vs}, {"violations": "不是数组"},
                                        "不是对象", {"violations": [None, 42]}])
            return expect(seen == {P1U}, "seen=%s" % (seen,))
        case("D38 collect_seen_sheets：只认带 sheet 的图元，畸形输入不贡献证据", _d38)

        def _d39():
            # _sheets_of：primitives 非列表 / 空列表 / 任一图元缺 sheet -> None
            bad = []
            for v in ({"primitives": "x"}, {"primitives": []},
                      {"primitives": [{"sheet": P1U}, {"designator": "R1"}]},
                      {"primitives": [{"designator": "R1"}]}):
                if _sheets_of(v) is not None:
                    bad.append(v)
            return expect(not bad and _sheets_of({"primitives": [{"sheet": P1U}]}) == {P1U},
                          "误判为已知：%s" % (bad,))
        case("D39 _sheets_of：非列表/空/任一缺 sheet -> 归属未知（None）", _d39)

        # ---- main() 层：未覆盖必须让总结果不通过 ----
        TWO = ["--netlist", dump("nl40a.json", dict(nl_ok, pageName="P1")),
               dump("nl40b.json", dict(nl_ok, pageName="P2")), "--session", "S"]
        BOTH = {"P1": 21, "P2": 48}
        EXP = ["--expect-parts", "P1=21", "--expect-parts", "P2=48"]

        def _d40():
            # 今天的真实形态：P2 干净、读回 48==48 -> P2 已覆盖。rc 由违规决定（这里 P1 有 1 条未豁免 warn -> rc=1）
            outp = str(td / "rep40.json")
            same = [vio_sheet("warn", "NETOBJECTONGRID", ["R6"], P1U)]
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, TWO + EXP + ["--out", outp], invoke_ret=ret(same), ensure_parts=BOTH)
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            doc = _json.loads(Path(outp).read_text(encoding="utf-8"))
            p2 = doc["pages"]["P2"]
            return expect(doc.get("drc_uncovered_pages") == [] and p2["drc_covered"] is True
                          and p2["parts_read_before_drc"] == 48 and p2["parts_expected"] == 48
                          and p2["sheet_seen_in_violations"] is False        # 旁证：没出现，但照样覆盖
                          and p2["total"] == 0 and doc["pages"]["P1"]["total"] == 1
                          and doc["pages"]["P1"]["sheet_seen_in_violations"] is True,
                          "uncovered=%s P2=%s" % (doc.get("drc_uncovered_pages"), p2))
        case("D40 main() 两页、P2 干净且读回一致：P2 已覆盖（旧版在此假红，第 48 个缺陷端到端）", _d40)

        def _d61():
            # 读回不符（P2 只读回 0 颗 = 空页/没加载）：即使 DRC 零违规也必须未覆盖 + rc=1
            outp = str(td / "rep49.json")
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, TWO + EXP + ["--out", outp], invoke_ret=ret([]),
                ensure_parts={"P1": 21, "P2": 0})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            doc = _json.loads(Path(outp).read_text(encoding="utf-8"))
            names = [u["pageName"] for u in doc.get("drc_uncovered_pages", [])]
            return expect(rc == 1 and doc["pass"] is False and names == ["P2"], "rc=%s names=%s" % (rc, names))
        case("D61 main() P2 读回 0 颗（空页/没加载）：未覆盖且 rc=1（新判据真正要防的）", _d61)

        def _d62():
            # 多页工程不给 --expect-parts：全部未覆盖 + rc=1（显式要求，不给不许过）
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, TWO, invoke_ret=ret([]), ensure_parts=BOTH)
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 1 and out.count("未覆盖") >= 2 and "--expect-parts" in out,
                          "rc=%s out=%s" % (rc, out[-300:]))
        case("D62 main() 多页工程不给 --expect-parts：全部未覆盖，rc=1", _d62)

        def _d63():
            # --expect-parts 格式错：rc=2（输入错误），不能静默当成「没给」
            bad = []
            for spec in ("P2", "P2=0", "P2=x", "=48", "P2=-1", "P2="):
                rc, out, err, calls, exc = e2e_stub.run_main(mod, TWO + ["--expect-parts", spec])
                if exc is not None or rc != 2 or "输入错误" not in err:
                    bad.append((spec, rc, exc))
            return expect(not bad, "bad=%r" % (bad,))
        case("D63 main() --expect-parts 格式错（缺=、0、非整数、空）：rc=2", _d63)

        # ================= 第 49 个缺陷：布尔门禁是全工程值，按页过滤后不得否决干净页 =================
        def _d64():
            # 真实复现（2026-12-11 17:25）：全工程唯一违规是 P1 一条已豁免 warn，P2 过滤后 0 行
            vs = [vio("warn", "CHECKFLOATPIN", ["U1.9"])]
            p1 = judge_drc_page(vs, False, allow([("CHECKFLOATPIN", "U1.9")]), "P1", raw_total=1)
            p2 = judge_drc_page([], False, set(), "P2", raw_total=1)
            return expect(p1["pass"] and not p1["gate_veto"] and p2["pass"] and not p2["gate_veto"]
                          and p2["raw_total"] == 1 and p2["total"] == 0,
                          "P1=%s P2=%s" % ({k: p1[k] for k in ("pass", "gate_veto")}, {k: p2[k] for k in ("pass", "gate_veto", "raw_total", "total")}))
        case("D64 他页一条已豁免 warn：干净页 0 行不得被门禁否决（真实复现）", _d64)

        def _d65():
            # 门禁 false 且【整个工程】原始数组为空：仍必须否决（S-07 的本意不变）
            rep = judge_drc_page([], False, set(), "P2", raw_total=0)
            return expect((not rep["pass"]) and rep["gate_veto"] and rep["raw_total"] == 0, "得到 %s" % (rep,))
        case("D65 原始数组也为空且门禁 false：仍否决（S-07 保留）", _d65)

        def _d66():
            # 他页有【未豁免】违规、本页干净：本页通过（他页的不通过由他页那份数组给出，不重复否决）
            vs = [vio("error", "NETOBJECTONGRID", ["R1"])]
            p2 = judge_drc_page([], False, set(), "P2", raw_total=len(vs))
            p1 = judge_drc_page(vs, False, set(), "P1", raw_total=len(vs))
            return expect(p2["pass"] and not p2["gate_veto"] and (not p1["pass"]) and p1["hard_errors"] == 1,
                          "P1=%s P2=%s" % (p1["pass"], p2["pass"]))
        case("D66 他页有未豁免 error、本页干净：本页通过，他页不通过", _d66)

        def _d67():
            # raw_total=None（调用方没过滤 / 单页）：与旧行为逐项一致——D16/D29/D30 的语义不变
            a = judge_drc_page([], False, set(), "P1")
            b = judge_drc_page([vio("warn", "CHECKFLOATPIN", ["U1.9"])], False, allow([("CHECKFLOATPIN", "U1.9")]), "P1")
            c = judge_drc_page([vio("warn", "CHECKFLOATPIN", ["U1.9"])], False, set(), "P1")
            return expect(a["gate_veto"] and (not b["gate_veto"]) and (not c["gate_veto"])
                          and a["raw_total"] == 0 and b["raw_total"] == 1 and c["raw_total"] == 1,
                          "a=%s b=%s c=%s" % (a["gate_veto"], b["gate_veto"], c["gate_veto"]))
        case("D67 不传 raw_total：与旧行为一致（数组空才否决）", _d67)

        def _d68():
            # raw_total 畸形值不能把否决弄没：负数 / 非整数 / True 一律当作「解释不清」-> 仍否决
            bad = []
            for v in (-1, True, "1", 1.5, [1], {}):
                rep = judge_drc_page([], False, set(), "P2", raw_total=v)
                if not rep["gate_veto"]:
                    bad.append(repr(v))
            return expect(not bad, "这些 raw_total 让空页逃过了门禁否决：%s" % (bad,))
        case("D68 raw_total 畸形（负数/bool/字符串/浮点/列表）：按解释不清处理，空页仍否决", _d68)

        def _d69():
            # 2026-12-11 17:25 真实形态端到端：全工程门禁 False，唯一违规是 P1 一条【已豁免】warn，P2 干净。
            # 第 48 版在这里 rc=1（P2 被门禁否决）。杀 M5「main() 不传 raw_total」：那条变异在其余 68 条下都绿。
            outp = str(td / "rep69.json")
            vs = [vio_sheet("warn", "CHECKFLOATPIN", ["U1.9"], P1U)]
            allowf = str(td / "allow69.json")
            Path(allowf).write_text(_json.dumps({"items": [{"ref": "U1", "pins": "9"}]}), encoding="utf-8")
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, TWO + EXP + ["--allow-float-from", allowf, "--out", outp],
                invoke_ret=ret(vs, passed=False), ensure_parts=BOTH)
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            if rc != 0:
                return (False, "rc=%s（P2 被门禁否决 = 第 49 个缺陷）out=%s err=%s" % (rc, out[-400:], err[-200:]))
            doc = _json.loads(Path(outp).read_text(encoding="utf-8"))
            p1, p2 = doc["pages"]["P1"], doc["pages"]["P2"]
            return expect(doc["pass"] is True and doc["drc_uncovered_pages"] == []
                          and p1["pass"] is True and p1["gate_veto"] is False and p1["total"] == 1 and p1["allowed_warnings"] == 1
                          and p2["pass"] is True and p2["gate_veto"] is False and p2["total"] == 0
                          and p1["gate_boolean"] is False and p2["gate_boolean"] is False
                          and p1["raw_total"] == 1 and p2["raw_total"] == 1,
                          "rc=%s P1=%s P2=%s" % (rc, {k: p1.get(k) for k in ("pass", "gate_veto", "total", "raw_total")},
                                                 {k: p2.get(k) for k in ("pass", "gate_veto", "total", "raw_total")}))
        case("D69 main() 门禁 False、P1 一条已豁免 warn、P2 干净：两页都通过 rc=0（真实复现端到端，杀 M5）", _d69)

        def _d41():
            # 两页零违规 + 读回一致：两页都覆盖 -> rc=0（旧版判 rc=1：把干净当没查）
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, TWO + EXP, invoke_ret=ret([]), ensure_parts=BOTH)
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 0 and out.count("已覆盖") == 2, "rc=%s out=%s" % (rc, out[-300:]))
        case("D41 main() 两页零违规且读回一致：两页已覆盖，rc=0（旧版 rc=1 = 假红）", _d41)

        def _d42():
            # 页清单读取失败（pagesErr）-> rc=2（少一道证据不能装作有）
            p1 = dump("nl42.json", dict(nl_ok, pageName="P1"))
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--netlist", p1, "--session", "S"],
                invoke_ret={"violations": [], "passed": True, "pagesErr": "boom"})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 2 and "页清单读取失败" in err, "rc=%s err=%s" % (rc, err[-300:]))
        case("D42 main() 页清单读取失败：rc=2（覆盖判定无依据）", _d42)

        def _d43():
            # 单页工程干净：覆盖成立 -> rc=0（正向，确认新逻辑没误伤单页）
            p1 = dump("nl43.json", dict(nl_ok, pageName="P1"))
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--netlist", p1, "--session", "S"],
                invoke_ret={"violations": [], "passed": True,
                            "pages": [{"uuid": P1U, "name": "P1"}]})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            return expect(rc == 0 and "已覆盖" in out, "rc=%s out=%s" % (rc, out[-300:]))
        case("D43 main() 单页工程干净：已覆盖 -> rc=0（单页不需要 --expect-parts）", _d43)
        def _d44():
            # 归属未知的违规必须在 main() 层被算进本页（MD8 挖出：D34 只测纯函数，
            # 测不到 main() 里 mine_strict = mine + unknown 这一行被删掉）
            p1 = dump("nl44.json", dict(nl_ok, pageName="P1"))
            outp = str(td / "rep44.json")
            # 图元没有 sheet 字段 -> 归属未知 -> 必须算进本页并让 rc=1
            vs = [vio("warn", "NETOBJECTONGRID", ["R6"])]
            rc, out, err, calls, exc = e2e_stub.run_main(
                mod, ["--netlist", p1, "--session", "S", "--out", outp],
                invoke_ret={"violations": vs, "passed": False, "pages": pages_info()})
            if exc is not None:
                return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
            if not Path(outp).exists():
                return (False, "rc=%s 但 --out 没写出" % rc)
            doc = _json.loads(Path(outp).read_text(encoding="utf-8"))
            rep = doc["pages"]["P1"]
            return expect(rc == 1 and rep["total"] == 1 and rep["unknown_sheet_violations"] == 1
                          and rep["unallowed_warnings"] == 1,
                          "rc=%s total=%s unknown=%s unallowed=%s"
                          % (rc, rep.get("total"), rep.get("unknown_sheet_violations"),
                             rep.get("unallowed_warnings")))
        case("D44 main() 归属未知的违规：必须算进本页并 rc=1（MD8 挖出，纯函数层测不到）", _d44)
        n_ok = 0
        for name, fn in cases:
            try:
                ok, msg = fn()
            except Exception as exc:                  # noqa: BLE001
                ok, msg = False, "异常 %s: %s" % (type(exc).__name__, exc)
            n_ok += bool(ok)
            print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name, ("  <- " + msg) if not ok else ""))
        _shutil.rmtree(td, ignore_errors=True)
    finally:
        pass
    print("sch_drc selftest %d/%d" % (n_ok, len(cases)))
    return 0 if n_ok == len(cases) else 1


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    sys.exit(main())
