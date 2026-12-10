#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读回原理图上【可见属性文字】（位号 / 值）的真实锚点偏移，供 zone_layout.py 的文字框断言使用。

为什么需要它：
  2026-12-09 渲染图上 R2/R3 的值与下一位号叠成一团（无源件纵向间距 20）。要断言「文字不叠」，
  先得知道文字【真实】画在哪——不是「位号在锚点上方 +6…+17」这种经验框。
  事实（EDA 读回，接口取自 `doc api --class-name ISCH_PrimitiveAttribute`）：
    - 位号/值是 Attribute 图元，key = "Designator" / "Name"，锚点 = 左下角（align 3），
      偏移是【每种符号的常量】：R (−10,+5)/(−10,−15)，C (−10,+10)/(−10,−20)，SW (+15,−5)/(+15,−15)…
      同型号 24 颗读回完全一致（2026-12-09，69/69 颗读到）。
    - 值文字是模板：Name = "={Value}" 或 "={Manufacturer Part}"，渲染时替换成实例属性。
    - 网标不是独立图元，是 wire 端点的 NET 属性（align LEFT_BOTTOM，rotation 0/90/180/270）；
      锚点 = 引线端点，由 wire_sch.build() 按同一引线规则推导（本脚本不管网标，不另写一套）。

用法：
  python attr_text_offsets.py --session <id> --comps comps.json --out attr_offsets.json        # 开会话读回
  python attr_text_offsets.py --from-attr-json attr_positions.json --comps comps.json --out ... # 用已读回的原始 Attribute 列表
  只读：不改画布、不保存。

产出：{"items": {designator: {"Designator": [dx, dy], "Name": [dx, dy, 显示文字]}}}
      dx/dy 相对器件锚点；布局平移时按「新锚点 + 偏移」跟随（同型号偏移不随位置变）。
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import find_cli, invoke  # noqa: E402
from eda_cli import CliError  # noqa: E402
from ensure_sch_active import ensure_sch_active  # noqa: E402

JS = r"""
const ats = await eda.sch_PrimitiveAttribute.getAll() || [];
const rows = [];
for (const a of ats) {
  const r = { pid: a.getState_PrimitiveId(), x: a.getState_X(), y: a.getState_Y(),
              key: a.getState_Key(), val: a.getState_Value(),
              vv: a.getState_ValueVisible(), kv: a.getState_KeyVisible(),
              parent: a.getState_ParentPrimitiveId() };
  rows.push(r);
}
return rows;
"""


def offsets_from_attrs(attrs: list, comps: dict) -> tuple[dict, list]:
    """attrs = 全部 Attribute 图元（含库内隐藏属性）；comps = read_sch 输出（designator → primitiveId/x/y/properties）。
    返回 (offsets, problems)。每颗器件要求恰有 1 个可见 Designator 与 ≤1 个可见 Name。"""
    by_parent: dict = {}
    for a in attrs:
        by_parent.setdefault(a.get("parent"), []).append(a)
    offsets: dict = {}
    problems = []
    for des, c in comps.items():
        rows = by_parent.get(c.get("primitiveId")) or []
        d_rows = [a for a in rows if a.get("key") == "Designator" and a.get("vv")]
        n_rows = [a for a in rows if a.get("key") == "Name" and a.get("vv") and (a.get("val") or "")]
        if len(d_rows) != 1:
            problems.append(f"{des}：可见 Designator 属性 {len(d_rows)} 个（应为 1）"); continue
        off = {"Designator": [d_rows[0]["x"] - c["x"], d_rows[0]["y"] - c["y"]]}
        if len(n_rows) > 1:
            problems.append(f"{des}：可见 Name 属性 {len(n_rows)} 个（应为 0 或 1）"); continue
        if n_rows:
            off["Name"] = [n_rows[0]["x"] - c["x"], n_rows[0]["y"] - c["y"],
                           resolve_template(n_rows[0]["val"], c.get("properties") or {})]
        offsets[des] = off
    return offsets, problems


def resolve_template(template: str | None, props: dict) -> str:
    """Name 模板 "={Value}" / "={Manufacturer Part}" → 实例属性值；非模板原样返回。"""
    if not template:
        return ""
    t = template.strip()
    if t.startswith("={") and t.endswith("}"):
        return str(props.get(t[2:-1], ""))
    return t


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--session", help="lceda-pro 会话 id（开会话读回）")
    g.add_argument("--from-attr-json", nargs="+",
                   help="已读回的原始 Attribute 列表 JSON（离线；可给多份，按页各一份，合并）")
    ap.add_argument("--comps", required=True, nargs="+", help="read_sch.py 输出（多页给多份，按位号合并）")
    ap.add_argument("--out", required=True)
    ap.add_argument("--page", nargs="+", default=None,
                    help="页名，可多个；与 --session 合用时逐页激活后读回。不给则只读当前页（单页旧行为）。与 --from-attr-json 合用时【只做份数核对】：份数必须等于页数，否则 rc 2")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)

    try:
        loaded = [(p, json.loads(Path(p).read_text(encoding="utf-8"))) for p in ns.comps]
    except json.JSONDecodeError as exc:
        print("输入错误：--comps 不是合法 JSON：%s" % exc, file=sys.stderr)
        return 2
    comps, probs = merge_comps(loaded)
    for x in probs:
        print("输入错误：" + x, file=sys.stderr)
    if probs:
        return 2

    rows = []
    if ns.session:
        cli = find_cli(ns.cli)
        pages = ns.page or [None]
        for pg in pages:
            # sch_PrimitiveAttribute.getAll() 无页参数、取当前激活页 -> 每页必须先激活
            if pg is not None:
                try:
                    ensure_sch_active(cli, ns.session, page_name=pg)
                except CliError as exc:
                    print(f"页 {pg} 未激活：{exc}", file=sys.stderr)
                    return 2
            res = invoke(cli, ns.session, JS, args={}, timeout_ms=90000)
            got = res if isinstance(res, list) else []
            if not got:
                print(f"页 {pg or '(当前)'} 没读到 Attribute 图元", file=sys.stderr)
                return 1
            rows.extend(got)
            print(f"  页 {pg or '(当前)'}：Attribute {len(got)} 条")
    else:
        # M-21：--page 在离线路径此前被完全忽略。份数与页数不一致必须 rc 2，
        # 否则用户以为按页对应了，实际是全量合并。
        _probs = check_page_arity(len(ns.from_attr_json), ns.page)
        for _x in _probs:
            print("输入错误：" + _x, file=sys.stderr)
        if _probs:
            return 2
        for p in ns.from_attr_json:
            loaded = json.loads(Path(p).read_text(encoding="utf-8"))
            part = loaded.get("attrs") if isinstance(loaded, dict) and "attrs" in loaded else loaded
            if not isinstance(part, list):
                print(f"输入错误：{p} 不是 Attribute 列表", file=sys.stderr)
                return 2
            rows.extend(part)
    if not rows:
        print("没有读到 Attribute 图元", file=sys.stderr)
        return 1

    offsets, problems = offsets_from_attrs(rows, comps)
    Path(ns.out).write_text(json.dumps({"_note": "attr_text_offsets.py：位号/值属性相对器件锚点的偏移（EDA 读回）",
                                        "n_attrs_read": len(rows), "items": offsets},
                                       ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Attribute {len(rows)} 条 → 文字锚点 {len(offsets)} 颗（Name 可见 {sum('Name' in o for o in offsets.values())} 颗）→ {ns.out}")
    if problems:
        print(f"{len(problems)} 个问题：", file=sys.stderr)
        for p in problems:
            print("  -", p, file=sys.stderr)
        return 1
    return 0

def check_page_arity(n_files: int, pages) -> list:
    """M-21 修复：`--from-attr-json` 配了 `--page` 时，份数必须等于页数。

    返回问题列表（空 = 通过）。pages 为 None/空表示没给 --page，不检查（保持旧行为）。
    为什么不检查「页名是否真的对应」：离线 JSON 里没有页名字段，猜不了；
    能判定的只有份数与页数是否一致 —— 不一致时用户必然以为按页对应了。
    """
    if not pages:
        return []
    probs = []
    if n_files != len(pages):
        probs.append("--from-attr-json 给了 %d 份，但 --page 给了 %d 页（%s）—— "
                     "离线路径不按页拆分，份数与页数必须一致才能保证一页一份"
                     % (n_files, len(pages), list(pages)))
    return probs


# ---------------------------------------------------------------------------
# 纯逻辑（可离线 selftest）：多份 comps 合并
# ---------------------------------------------------------------------------
def merge_comps(loaded: list) -> tuple:
    """把多份 read_sch 输出（{位号: {...}}）按位号合并，返回 (comps, 问题列表)。

    规则（2026-12-09 #48）：
      - 同位号内容【完全相同】-> 允许（同一颗器件在两份读回里重复出现，不是错）
      - 同位号内容【不同】  -> 报错。合并后只留一份，等于悄悄丢掉另一份的坐标/引脚，
        而后续 offsets_from_attrs 会照着那一份算文字框，图面与断言就此分叉。
      - 非 dict / 含 __err -> 报错（读取失败的器件不能参与偏移计算）
    """
    comps, probs = {}, []
    for path, d in loaded:
        if not isinstance(d, dict):
            probs.append("%s：--comps 应是 {位号: ...} 对象" % path)
            continue
        for k, v in d.items():
            if k in comps and comps[k] != v:
                probs.append("%s：位号 %s 内容与前面那份不一致" % (path, k))
                continue
            comps[k] = v
    bad = [k for k, v in comps.items() if isinstance(v, dict) and "__err" in v]
    for k in bad:
        probs.append("comps 里有读取失败的器件 %s" % k)
    return comps, probs


# ---------------------------------------------------------------------------
# selftest（登记式，分母 = 登记条数）
# ---------------------------------------------------------------------------
def _selftest() -> int:
    cases = []

    def case(name, fn):
        cases.append((name, fn))

    def expect(cond, msg=""):
        return (True, "") if cond else (False, msg or "条件为假")

    def c(x, y):
        return {"x": x, "y": y, "primitiveId": "pid-%d-%d" % (x, y), "pins": []}

    try:
        case("AT1 单份：无问题", lambda: expect(
            merge_comps([("a.json", {"U1": c(1, 1)})]) == ({"U1": c(1, 1)}, []),
            "得到 %s" % (merge_comps([("a.json", {"U1": c(1, 1)})]),)))

        case("AT2 两份位号不重叠：合并成一份", lambda: expect(
            merge_comps([("a.json", {"U1": c(1, 1)}), ("b.json", {"SW00": c(2, 2)})])[0]
            == {"U1": c(1, 1), "SW00": c(2, 2)}, ""))

        # 同位号内容完全相同：允许（同一颗器件被两份读回都覆盖到）
        case("AT3 同位号内容相同：无问题", lambda: expect(
            merge_comps([("a.json", {"U1": c(1, 1)}), ("b.json", {"U1": c(1, 1)})])[1] == [],
            "得到 %s" % (merge_comps([("a.json", {"U1": c(1, 1)}), ("b.json", {"U1": c(1, 1)})])[1],)))

        # 核心：同位号内容不同 -> 必须报，否则会悄悄用其中一份算文字框
        def _at4():
            comps, probs = merge_comps([("a.json", {"U1": c(1, 1)}), ("b.json", {"U1": c(9, 9)})])
            return expect(len(probs) == 1 and "U1" in probs[0] and "b.json" in probs[0]
                          and comps["U1"] == c(1, 1),
                          "probs=%s" % (probs,))
        case("AT4 同位号内容不同：报错并点名文件（保留先到的那份）", _at4)

        case("AT5 非 dict：报错", lambda: expect(
            any("应是" in x for x in merge_comps([("a.json", [1, 2, 3])])[1]), ""))

        case("AT6 含读取失败器件：报错", lambda: expect(
            any("读取失败" in x and "U1" in x
                for x in merge_comps([("a.json", {"U1": {"__err": "boom"}})])[1]), ""))

        def _at7():
            comps, probs = merge_comps([("a.json", {"U1": {"__err": "boom"}, "R1": c(1, 1)})])
            return expect(len(probs) == 1 and "U1" in probs[0] and "R1" in comps,
                          "probs=%s comps=%s" % (probs, sorted(comps)))
        case("AT7 一颗失败不连累其它器件", _at7)

        case("AT8 空清单：无问题", lambda: expect(merge_comps([]) == ({}, []), ""))

        # offsets_from_attrs 现有逻辑的回归（改 merge_comps 不应影响它）
        def _at9():
            attrs = [{"parent": "p1", "key": "Designator", "x": 90, "y": 105, "val": "R1", "vv": True},
                     {"parent": "p1", "key": "Name", "x": 90, "y": 85, "val": "={Value}", "vv": True}]
            comps = {"R1": {"x": 100, "y": 100, "primitiveId": "p1", "properties": {"Value": "10k"}}}
            off, probs = offsets_from_attrs(attrs, comps)
            return expect(off["R1"]["Designator"] == [-10, 5] and off["R1"]["Name"] == [-10, -15, "10k"]
                          and probs == [], "off=%s probs=%s" % (off, probs))
        case("AT9 offsets_from_attrs 回归：R 的偏移与模板替换", _at9)

        def _at10():
            attrs = [{"parent": "p1", "key": "Designator", "x": 90, "y": 105, "val": "R1", "vv": True},
                     {"parent": "p1", "key": "Designator", "x": 90, "y": 106, "val": "R1", "vv": True}]
            comps = {"R1": {"x": 100, "y": 100, "primitiveId": "p1", "properties": {}}}
            off, probs = offsets_from_attrs(attrs, comps)
            return expect(off == {} and len(probs) == 1 and "2 个" in probs[0], "probs=%s" % (probs,))
        case("AT10 可见 Designator 两个：报错且不产出偏移", _at10)

        # ---- M-21：--from-attr-json 配 --page 的份数核对 ----
        case("AT11 不给 --page：不检查（保持旧行为，多份合并）", lambda: expect(
            check_page_arity(3, None) == [] and check_page_arity(3, []) == [],
            "得到 %s" % (check_page_arity(3, None),)))

        case("AT12 份数 == 页数：通过", lambda: expect(
            check_page_arity(2, ["P1", "P2"]) == [],
            "得到 %s" % (check_page_arity(2, ["P1", "P2"]),)))

        def _at13():
            probs = check_page_arity(1, ["P1", "P2"])
            return expect(len(probs) == 1 and "1 份" in probs[0] and "2 页" in probs[0]
                          and "P1" in probs[0] and "P2" in probs[0],
                          "probs=%s" % (probs,))
        case("AT13 份数 < 页数：报错并点名两页", _at13)

        def _at14():
            probs = check_page_arity(3, ["P1"])
            return expect(len(probs) == 1 and "3 份" in probs[0] and "1 页" in probs[0],
                          "probs=%s" % (probs,))
        case("AT14 份数 > 页数：报错", _at14)

        # ---- AT15：main() 层（纯函数 AT11–AT14 测不到 main() 里的调用） ----
        def _at15():
            import tempfile as _tf
            _td = pathlib.Path(_tf.mkdtemp(prefix="kw_attr_"))
            try:
                (_td / "a.json").write_text(json.dumps(
                    {"U1": {"x": 100, "y": 100, "primitiveId": "p1",
                            "pins": [], "properties": {}}}, ensure_ascii=False),
                    encoding="utf-8")
                (_td / "attr1.json").write_text(json.dumps(
                    [{"parent": "p1", "key": "Designator", "x": 90, "y": 105,
                      "val": "U1", "vv": True}], ensure_ascii=False), encoding="utf-8")
                _out = _td / "o.json"
                _rc = main(["--from-attr-json", str(_td / "attr1.json"),
                            "--comps", str(_td / "a.json"),
                            "--page", "P1", "P2", "--out", str(_out)])
                # 判据：rc 必须是 2，且【不产出 --out】（拦住就什么都不该写）
                return expect(_rc == 2 and not _out.exists(),
                              "rc=%r out存在=%s" % (_rc, _out.exists()))
            finally:
                import shutil as _sh
                _sh.rmtree(_td, ignore_errors=True)
        case("AT15 main() 层：1 份 + 2 页 → rc 2 且不写 --out", _at15)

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
    print("attr_text_offsets selftest %d/%d" % (n_ok, len(cases)))
    return 0 if n_ok == len(cases) else 1


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    sys.exit(main())
