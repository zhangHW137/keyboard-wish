#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""原理图布线器：按网络表给每个引脚拉短引线并放同名网络标号。

输入：
  comps.json    read_sch.py 的输出：designator -> {x,y,pins[{pinNumber,pinName,x,y}]}（引脚绝对坐标）
  geometry.json 符号几何：designator -> {pins[{pinNumber,side,...}]}（side 取自 lib_Symbol.getGeometry，权威）
  netlist.json  {"projectId","schematicName","pageName","nets":[{"net":"3V3","pins":["U1.2",...]},...]}

做法：
  每个引脚从连接点沿符号库给定的 side 向外拉一段导线，末端放网络标号；跨器件连接全靠同名标号。
  不画长导线——24 键矩阵若用导线连接，图面不可读且极易接错。

引线长度（实测得出的核心规则）：
  引线过长会与相邻引脚或相邻器件的引线共线重叠，编辑器把重叠导线并成一组，
  addNetLabel 即报 PARAM_INVALID「网络名冲突：目标名称 X 与已连接导线组不一致」。
  所以长度 = min(STUB_MAX, 同轴线上相邻引脚间距/2)，向下取整。
  典型值：主控引脚间距 10 -> 引线 5；按键/二极管等间距 >= 30 -> 引线 10。

拉线方向：
  必须用 getGeometry 的 side，不能用「引脚相对器件锚点的方位」猜——
  USB-C 符号高 110、引脚全在左侧，锚点法会把离锚点远的引脚误判成 top/bottom，引线直接短接相邻引脚。

用法：
  python wire_sch.py comps.json geometry.json netlist.json --session <id> --dry-run
  python wire_sch.py comps.json geometry.json netlist.json --session <id>
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import find_cli, invoke  # noqa: E402
from eda_cli import CliError  # noqa: E402
from sch_pages import DEFAULT_PAGE  # noqa: E402

STUB_MAX = 10
ROT = {"left": 180, "right": 0, "top": 90, "bottom": 270}
VEC = {"left": (-1, 0), "right": (1, 0), "top": (0, 1), "bottom": (0, -1)}

JS = r"""
const a = __CLI__.args;
const id = {projectId:a.projectId, schematicName:a.schematicName, pageName:a.pageName};
const out = {wires:[], labels:[], errors:[]};
for (const w of a.wires) {
  let r;
  try { r = await eda.sch_SourcePrimitiveWire.add({...id, line:w.line, net:w.net}); }
  catch (e) { r = {ok:false, error:String(e && e.message || e)}; }
  if (!r || r.ok === false) out.errors.push({kind:'wire', net:w.net, line:w.line, r});
  else out.wires.push(r);
}
for (const l of a.labels) {
  let r;
  try { r = await eda.sch_SourcePrimitiveAttribute.addNetLabel({...id, net:l.net, x:l.x, y:l.y, rotation:l.rotation||0}); }
  catch (e) { r = {ok:false, error:String(e && e.message || e)}; }
  if (!r || r.ok === false) out.errors.push({kind:'label', net:l.net, x:l.x, y:l.y, r});
  else out.labels.push(r);
}
// 收尾屏障（2026-12-09 教训）：会话 --destroy 会丢弃未持久化的写入。
// waitForAllDocsConsistent 只保证画布一致；磁盘最新须 waitForPersistReady。两者结果都上报，由 Python 侧判。
try { out.barrier = await eda.sch_Document.waitForAllDocsConsistent(); } catch (e) { out.barrier = {ok:false, error:String(e && e.message || e).slice(0,120)}; }
try { out.persist = await eda.sch_SourceDocument.waitForPersistReady({projectId:a.projectId, timeoutMs:60000}); }
catch (e) { out.persist = {ok:false, error:String(e && e.message || e).slice(0,120)}; }
return {wires: out.wires.length, labels: out.labels.length, errors: out.errors.slice(0,10), errorCount: out.errors.length,
        barrier: out.barrier, persist: out.persist};
"""


def _min_gap(vals):
    vs = sorted(set(vals))
    return min((b - a for a, b in zip(vs, vs[1:])), default=float("inf"))


def build(comps, geometry, nets, stub_max=STUB_MAX):
    """返回 (wires, labels, problems)。problems 非空时不应实跑。"""
    problems = []
    seen = {}
    plan = []  # (net, d, pn, side, px, py)

    for net in nets:
        for ref in net["pins"]:
            d, pn = ref.split(".", 1)
            c = comps.get(d)
            if c is None:
                problems.append("网络 %s：器件 %s 不在原理图中" % (net["net"], d)); continue
            # pinNumber 归一化成 str 再比：EDA 原始值可能是数字型（verify_sch 侧用 String()，
            # 两侧不一致会让同一份 comps.json 在 wire_sch 误报「无引脚」而在 verify_sch 正常）
            pin = next((p for p in c.get("pins", []) if str(p.get("pinNumber")) == pn), None)
            if pin is None:
                problems.append("网络 %s：%s 无引脚 %s（可用：%s）" % (
                    net["net"], d, pn, [p["pinNumber"] for p in c.get("pins", [])])); continue
            if (d, pn) in seen:
                prev = seen[(d, pn)]
                if prev == net["net"]:
                    # 同一网络里重复列同一脚：只是冗余，不是短路，报文要能区分
                    problems.append("引脚 %s 在网络 %s 里重复列出（冗余，非短路）" % (ref, net["net"]))
                else:
                    problems.append("引脚 %s 同时接入 %s 与 %s（短路）" % (ref, prev, net["net"]))
                continue
            seen[(d, pn)] = net["net"]
            g = (geometry.get(d) or {}).get("pins", [])
            gp = next((p for p in g if str(p.get("pinNumber")) == pn), None)
            side = gp.get("side") if gp else None
            if side not in VEC:
                problems.append("%s：符号几何缺 side，无法确定拉线方向" % ref); continue
            plan.append((net["net"], d, pn, side, pin["x"], pin["y"]))

    # 引线长度：只在「同一拉线轴线」上局部竞争——
    # left/right 引线沿水平方向延伸，同一水平线(y 相同)上的引脚互为邻居；
    # top/bottom 引线沿竖直方向延伸，同一垂直线(x 相同)上的互为邻居。
    # 长度 = min(stub_max, 同轴最近邻间距 / 2)。这样主控的 10 间距只约束主控自己，不会拖累全图。
    # 键必须带方向前缀（"h"/"v"）：否则水平线 y=680 与垂直线 x=680 会撞键，
    # 把毫不相干的两个引脚当成邻居，引线被压到 2、末端落在非栅格点（DRC NETOBJECTONGRID）。
    lines = {}
    for net, d, pn, side, px, py in plan:
        horiz = side in ("left", "right")
        key = ("h" if horiz else "v", py if horiz else px)
        lines.setdefault(key, []).append(px if horiz else py)
    nbr = {k: _min_gap(v) / 2 for k, v in lines.items()}

    wires, labels = [], []
    for net, d, pn, side, px, py in plan:
        horiz = side in ("left", "right")
        key = ("h" if horiz else "v", py if horiz else px)
        # 长度必须落在 5 栅格上：下限取 5（旧写法 max(2, ...) 在间距 2~9 时算出的
        # 2/3/4 都不是 5 的倍数，末端落在非栅格点 -> DRC NETOBJECTONGRID）。
        # 空间不够 5 就按 5 画——宁可比邻居长也不能出非栅格点；若因此与邻居重叠，
        # 下面的重叠断言会拦下，换拓扑而不是换参数。
        n = int(max(5, math.floor(min(stub_max, nbr[key]) / 5.0) * 5))
        vx, vy = VEC[side]
        ex, ey = px + vx * n, py + vy * n
        wires.append({"line": [px, py, ex, ey], "net": net, "ref": "%s.%s" % (d, pn), "side": side})
        labels.append({"net": net, "x": ex, "y": ey, "rotation": ROT[side]})

    # 断言一：不同网络的引线不得共线重叠（含端点相接）
    for i in range(len(wires)):
        for j in range(i + 1, len(wires)):
            a, b = wires[i], wires[j]
            if a["net"] == b["net"]:
                continue
            ax1, ay1, ax2, ay2 = a["line"]; bx1, by1, bx2, by2 = b["line"]
            same_h = ay1 == ay2 == by1 == by2
            same_v = ax1 == ax2 == bx1 == bx2
            if same_h and max(ax1, ax2) >= min(bx1, bx2) and max(bx1, bx2) >= min(ax1, ax2):
                problems.append("引线重叠 %s(%s) 与 %s(%s)" % (a["ref"], a["net"], b["ref"], b["net"]))
            elif same_v and max(ay1, ay2) >= min(by1, by2) and max(by1, by2) >= min(ay1, ay2):
                problems.append("引线重叠 %s(%s) 与 %s(%s)" % (a["ref"], a["net"], b["ref"], b["net"]))

    # 断言二：引线不得穿过【其它网络】引脚的连接点（2026-12-10 独立审查 S-02）。
    # 旧断言只比「导线 vs 导线」的同轴重叠，而「水平引线 vs 垂直引线」永远不同轴，
    # 所以一条引线横穿另一网络引脚的连接点时完全无检查 —— EDA 会把穿过的导线与该引脚并网，
    # 两个网络被短接而 build() 返回 problems=[]、verify_sch 的几何校验同样全绿。
    # 这里用「点在线段上」判断（含端点），把连接点当成零长度线段处理。
    for w in wires:
        x1, y1, x2, y2 = w["line"]
        for net2, d2, pn2, _side2, px2, py2 in plan:
            if net2 == w["net"]:
                continue
            if _point_on_segment(px2, py2, x1, y1, x2, y2):
                problems.append("引线 %s(%s) 穿过 %s.%s 的连接点 (%s,%s)（属网络 %s）——两网络会被并网短接"
                                % (w["ref"], w["net"], d2, pn2, px2, py2, net2))

    return wires, labels, problems


def _point_on_segment(px, py, x1, y1, x2, y2) -> bool:
    """点 (px,py) 是否落在线段 (x1,y1)-(x2,y2) 上（含两端）。线段为轴对齐时精确判定。"""
    if x1 == x2 == px:
        return min(y1, y2) <= py <= max(y1, y2)
    if y1 == y2 == py:
        return min(x1, x2) <= px <= max(x1, x2)
    # 非轴对齐（本模块只生成轴对齐引线，此分支只为不静默放过）
    dx, dy = x2 - x1, y2 - y1
    cross = (px - x1) * dy - (py - y1) * dx
    if cross != 0:
        return False
    return (min(x1, x2) <= px <= max(x1, x2)) and (min(y1, y2) <= py <= max(y1, y2))


def normalize_page_of(obj):
    """把 --page-of 读到的对象规整成 {位号: 页名}；认不出返回 None（不猜）。

    两种形态都要认（2026-12-10）：
      ① {位号: 页名}                       —— 手写或 sch_pages.page_of() 的输出
      ② {"items": {页名: [位号...]}}        —— sch_pages.py --out 的产物（方向相反）
    旧代码只做 obj.get("items", obj)，把 ② 原样当 ① 用：page_of_map.get("SW00") 返回 None，
    守卫把 SW00 归 P1，于是 P2 的网表被误报成「页错」——守卫在真实流程里等于不可用。
    """
    if not isinstance(obj, dict):
        return None
    if "items" in obj:
        # 形态 ②：顶层有 items 键 -> 一定是 sch_pages --out 的产物，items 段是 {页名: [位号]}。
        # 判别依据用「有没有 items 键」而不是「值是不是 str」——后者有歧义：
        # {位号: 页名} 与 {页名: 位号} 都是 dict[str, str]，结构上分不开（首版因此把
        # {"items": {"P1": "U1"}} 误解释成 {位号 P1: 页名 U1}）。值不是列表就是畸形，不猜。
        inner = obj["items"]
        if not isinstance(inner, dict) or not inner:
            return None
        if not all(isinstance(v, list) for v in inner.values()):
            return None
        out = {}
        for pg, des_list in inner.items():
            for d in des_list:
                out[d] = pg
        return out
    # 形态 ①：顶层没有 items 键 -> 裸映射 {位号: 页名}
    if not obj or not all(isinstance(v, str) for v in obj.values()):
        return None
    return dict(obj)


def check_page_consistency(nets, comps, page_name, page_of_map=None):
    """网表里所有引脚的器件都必须属于 page_name 这一页，否则返回问题列表。

    为什么需要（2026-12-09 #48 查出的真危险）：
      wire_sch.main() 按【网表顶层的 pageName】往 EDA 写引线与网标。喂整份网表
      （pageName=P1，nets 含 P2 的 48 颗矩阵件）时，自检 0 问题、返回成功，
      但那 96 根引线全部画到了 P1 上 —— 图面错而脚本全绿。
      这类「返回成功 ≠ 真成功」必须用【跨源比对】拦：网表说写到哪页 vs 器件实际在哪页。

    page_of_map = {位号: 页名}（sch_pages.page_of 的输出）。不给则只做「器件都在 comps 里」的弱检查。
    """
    probs = []
    missing = sorted({ref.split(".", 1)[0] for n in nets for ref in n["pins"]} - set(comps or {}))
    for d in missing:
        probs.append("网表引用的器件 %s 不在 comps 里（读回与网表不同源）" % d)
    if page_of_map:
        wrong = sorted({ref.split(".", 1)[0] for n in nets for ref in n["pins"]
                        if (page_of_map.get(ref.split(".", 1)[0]) or DEFAULT_PAGE) != page_name})
        for d in wrong:
            probs.append("器件 %s 属于页 %s，却要画到页 %s（喂错网表：应喂按页拆分后的网表）" % (
                d, page_of_map.get(d) or DEFAULT_PAGE, page_name))
    return probs


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("comps"); ap.add_argument("geometry"); ap.add_argument("netlist")
    ap.add_argument("--session", required=True)
    ap.add_argument("--dry-run", action="store_true", help="只自检不写入 EDA")
    ap.add_argument("--out", default=None, help="导线/标号清单 JSON（供复核）")
    ap.add_argument("--stub", type=int, default=STUB_MAX, help="引线最大长度，默认 10")
    ap.add_argument("--cli", default=None)
    ap.add_argument("--page-of", default=None,
                    help="位号->页名 JSON（sch_pages 的 --out 产物的 items 段，或 {位号:页名}）。给出则校验网表里的器件都属于本页")
    ns = ap.parse_args(argv)

    try:
        comps = json.loads(Path(ns.comps).read_text(encoding="utf-8"))
        geometry = json.loads(Path(ns.geometry).read_text(encoding="utf-8"))
        nl = json.loads(Path(ns.netlist).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print("输入错误：%s" % exc, file=sys.stderr)
        return 2
    if not isinstance(nl, dict) or not isinstance(nl.get("nets"), list):
        print("输入错误：网表应是含 nets 的对象（实际顶层键 %s）" % (list(nl)[:6] if isinstance(nl, dict)
                                                              else type(nl).__name__), file=sys.stderr)
        return 2
    if not isinstance(comps, dict) or not isinstance(geometry, dict):
        print("输入错误：comps / geometry 应是 {位号: {...}} 对象", file=sys.stderr)
        return 2
    # 网表缺 pageName 时守卫会收到 None，任何器件的页都不是 None -> 必报「却要画到页 None」，
    # 报文误导（说「喂错网表」而实际是缺键），下面实跑还会 KeyError。直接当输入错误拦下。
    if not isinstance(nl.get("pageName"), str) or not nl["pageName"]:
        print("输入错误：网表缺 pageName（按页拆分后每份网表都必须带页名）", file=sys.stderr)
        return 2
    page_of_map = None
    if ns.page_of:
        try:
            raw = json.loads(Path(ns.page_of).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print("输入错误：%s" % exc, file=sys.stderr)
            return 2
        page_of_map = normalize_page_of(raw)
        if page_of_map is None:
            print("输入错误：--page-of 认不出格式（应为 {位号: 页名} 或 sch_pages --out 的产物）",
                  file=sys.stderr)
            return 2
    guard = check_page_consistency(nl["nets"], comps, nl["pageName"], page_of_map)
    if guard:
        print("页一致性检查 %d 个问题：" % len(guard), file=sys.stderr)
        for g in guard[:12]:
            print("  -", g, file=sys.stderr)
        return 1
    wires, labels, problems = build(comps, geometry, nl["nets"], ns.stub)
    print("网络 %d 个，引脚引用 %d 个 -> 导线 %d 根，标号 %d 个" % (
        len(nl["nets"]), sum(len(n["pins"]) for n in nl["nets"]), len(wires), len(labels)))
    if problems:
        print("自检发现 %d 个问题：" % len(problems), file=sys.stderr)
        for p in problems: print("  -", p, file=sys.stderr)
        return 1
    print("自检通过：引脚存在、无重复接入、跨网络引线无共线重叠、无引线穿过异网络连接点")
    if ns.out:
        try:
            Path(ns.out).write_text(json.dumps({"wires": wires, "labels": labels}, ensure_ascii=False, indent=1),
                                    encoding="utf-8")
        except OSError as exc:
            print("清单写不出（--out %s）：%s" % (ns.out, exc), file=sys.stderr)
            return 2
    if ns.dry_run:
        return 0

    args = {k: nl[k] for k in ("projectId", "schematicName", "pageName") if k in nl}
    if not args.get("projectId") or not args.get("schematicName"):
        print("输入错误：实跑需要网表带 projectId 与 schematicName", file=sys.stderr)
        return 2
    args.update({"wires": [{k: w[k] for k in ("line", "net")} for w in wires], "labels": labels})
    try:
        res = invoke(find_cli(ns.cli), ns.session, JS, args=args, timeout_ms=240000)
    except CliError as exc:
        # 调用失败必须 rc 2：与「设计不通过」rc 1 区分开，调用方才知道该重试会话
        print("写入调用失败：%s" % exc, file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False))
    bar_ok = isinstance(res.get("barrier"), dict) and res["barrier"].get("ok") is True
    pers = res.get("persist")
    pers_ok = isinstance(pers, dict) and (pers.get("ok") is True or pers.get("notApplicable") is True)
    print(f"屏障：画布 {'ok' if bar_ok else '✗'}  磁盘 {'ok' if pers_ok else '✗'}")
    return 0 if (not res.get("errors") and res.get("wires") == len(wires) and bar_ok and pers_ok) else 1


# ---------------------------------------------------------------------------
# selftest：页一致性守卫（2026-12-09 #48）。登记式，分母 = 登记条数。
# ---------------------------------------------------------------------------
def _selftest() -> int:
    cases = []

    def case(name, fn):
        cases.append((name, fn))

    def expect(cond, msg=""):
        return (True, "") if cond else (False, msg or "条件为假")

    # 夹具：P1 两颗、P2 两颗；ROW0 跨页
    comps = {"U1": {"x": 0, "y": 0, "pins": []}, "R1": {"x": 0, "y": 0, "pins": []},
             "SW00": {"x": 0, "y": 0, "pins": []}, "D00": {"x": 0, "y": 0, "pins": []}}
    pm = {"U1": "P1", "R1": "P1", "SW00": "P2", "D00": "P2"}
    nets_p1 = [{"net": "3V3", "pins": ["U1.2", "R1.1"]}, {"net": "ROW0", "pins": ["U1.4"]}]
    nets_p2 = [{"net": "ROW0", "pins": ["SW00.2", "D00.1"]}]
    nets_all = [{"net": "3V3", "pins": ["U1.2", "R1.1"]},
                {"net": "ROW0", "pins": ["U1.4", "SW00.2", "D00.1"]}]

    case("W1 本页网表 + 页映射：无问题", lambda: expect(
        check_page_consistency(nets_p1, comps, "P1", pm) == [],
        "得到 %s" % (check_page_consistency(nets_p1, comps, "P1", pm),)))

    case("W2 P2 网表配 P2：无问题", lambda: expect(
        check_page_consistency(nets_p2, comps, "P2", pm) == [],
        "得到 %s" % (check_page_consistency(nets_p2, comps, "P2", pm),)))

    # 核心：整份网表当 P1 喂 —— 必须报「页错」，且点名是哪个器件、属于哪页
    def _w3():
        pr = check_page_consistency(nets_all, comps, "P1", pm)
        wrong = [x for x in pr if "却要画到页" in x]
        return expect(len(wrong) == 2
                      and any("SW00" in x and "P2" in x for x in wrong)
                      and any("D00" in x and "P2" in x for x in wrong),
                      "页错 %d 条：%s" % (len(wrong), wrong))
    case("W3 整份网表当 P1：拦下 2 个跨页器件（会画错页的真危险）", _w3)

    # 页错必须与「器件不在 comps」区分开：comps 齐全时只剩页错
    def _w4():
        pr = check_page_consistency(nets_all, comps, "P1", pm)
        return expect(all("不在 comps 里" not in x for x in pr),
                      "comps 齐全却报了缺件：%s" % (pr,))
    case("W4 comps 齐全时只有页错、无缺件误报", _w4)

    # 缺件独立可报
    def _w5():
        pr = check_page_consistency([{"net": "X", "pins": ["NOPE.1"]}], comps, "P1", pm)
        return expect(len(pr) == 1 and "不在 comps 里" in pr[0], "得到 %s" % (pr,))
    case("W5 网表引用 comps 里没有的器件：报缺件", _w5)

    # 不给页映射时只做弱检查（不猜页）
    def _w6():
        pr = check_page_consistency(nets_all, comps, "P1", None)
        return expect(pr == [], "不给页映射却报了问题：%s" % (pr,))
    case("W6 不给 --page-of：只查缺件，不猜页", _w6)

    # 缺 page 的器件按 P1 归（与 sch_pages 一致）
    def _w7():
        pm2 = {"U1": "P1", "R1": "P1", "SW00": "P2", "D00": None}
        pr = check_page_consistency([{"net": "ROW0", "pins": ["D00.1"]}], comps, "P1", pm2)
        return expect(pr == [], "缺 page 归 P1 却报错：%s" % (pr,))
    case("W7 页映射里 page 为空：按 P1 归（与 sch_pages 同规则）", _w7)

    # ---- normalize_page_of：两种页映射形态都要认 ----
    case("W8 normalize_page_of：{位号: 页名} 原样返回", lambda: expect(
        normalize_page_of({"U1": "P1", "SW00": "P2"}) == {"U1": "P1", "SW00": "P2"},
        "得到 %s" % (normalize_page_of({"U1": "P1", "SW00": "P2"}),)))

    # sch_pages --out 的 items 段是 {页名: [位号...]}，方向相反。
    # 旧代码只做 _po.get("items", _po)，喂分页.json 时 page_of_map 变成 {页名: [位号]}，
    # page_of_map.get("SW00") 返回 None -> 归 P1 -> P2 网表被误报成页错。
    def _w9():
        got = normalize_page_of({"pages": ["P1", "P2"], "items": {"P1": ["U1", "R1"], "P2": ["SW00", "D00"]}})
        return expect(got == {"U1": "P1", "R1": "P1", "SW00": "P2", "D00": "P2"},
                      "得到 %s" % (got,))
    case("W9 normalize_page_of：sch_pages --out 形态（{页名: [位号]}）要反转", _w9)

    def _w10():
        pm = normalize_page_of({"items": {"P1": ["U1", "R1"], "P2": ["SW00", "D00"]}})
        pr = check_page_consistency(nets_p2, comps, "P2", pm)
        return expect(pr == [], "P2 网表被误报：%s" % (pr,))
    case("W10 喂分页.json 时 P2 网表不得误报（旧代码的 bug）", _w10)

    def _w11():
        pm = normalize_page_of({"items": {"P1": ["U1", "R1"], "P2": ["SW00", "D00"]}})
        pr = check_page_consistency(nets_all, comps, "P1", pm)
        wrong = [x for x in pr if "却要画到页" in x]
        return expect(len(wrong) == 2 and any("SW00" in x for x in wrong), "页错 %d 条：%s" % (len(wrong), wrong))
    case("W11 喂分页.json 时整份网表当 P1 仍要拦下 2 个页错（反转后守卫不失效）", _w11)

    case("W12 normalize_page_of：非 dict 返回 None（不猜）", lambda: expect(
        normalize_page_of([1, 2, 3]) is None, ""))

    case("W13 normalize_page_of：页名段的值不是列表 -> 认不出就返回 None", lambda: expect(
        normalize_page_of({"items": {"P1": "U1"}}) is None,
        "得到 %s" % (normalize_page_of({"items": {"P1": "U1"}}),)))

    # W14：裸映射的值不是页名字符串（如数字、None）-> 必须返回 None，不能当页名用。
    #      反向变异 MP4（裸映射不查值类型）靠这条钉住。
    def _w14():
        got = normalize_page_of({"U1": 123})
        return expect(got is None, "得到 %s" % (got,))
    case("W14 normalize_page_of：裸映射的值不是 str -> 返回 None", _w14)

    # ---- build()：S-02 短接漏检（2026-12-10 独立审查）----
    def mk_comps(entries):
        """entries = [(位号, [(引脚号, x, y)])] -> comps 形态"""
        return {d: {"x": 0, "y": 0, "pins": [{"pinNumber": pn, "x": x, "y": y} for pn, x, y in ps]}
                for d, ps in entries}

    def mk_geo(entries):
        """entries = [(位号, [(引脚号, side)])]"""
        return {d: {"pins": [{"pinNumber": pn, "side": side} for pn, side in ps]} for d, ps in entries}

    def _w15():
        # 审查给的复现样本：U1.2 在 (0,20) side=right 拉水平线到 (10,20)；
        # R1.1 在 (5,20) side=top 拉竖线 —— 它的连接点落在 A 引线【内部】。
        # 旧断言只比同轴重叠，水平 vs 竖直永远不同轴 -> problems=[]，两网络被 EDA 并网短接。
        comps2 = mk_comps([("U1", [("2", 0, 20)]), ("R1", [("1", 5, 20)])])
        geo2 = mk_geo([("U1", [("2", "right")]), ("R1", [("1", "top")])])
        nets2 = [{"net": "A", "pins": ["U1.2"]}, {"net": "B", "pins": ["R1.1"]}]
        _w, _l, probs = build(comps2, geo2, nets2)
        hit = [p for p in probs if "穿过" in p and "R1.1" in p and "短接" in p]
        return expect(len(hit) == 1, "probs=%s" % (probs,))
    case("W15 引线穿过异网络引脚连接点：报短接（S-02，水平线 vs 竖线的盲区）", _w15)

    def _w16():
        # 同网络不报：同一网络的两根引线即使一条穿过另一条的连接点也是同一网络，不算短接
        comps2 = mk_comps([("U1", [("2", 0, 20)]), ("R1", [("1", 5, 20)])])
        geo2 = mk_geo([("U1", [("2", "right")]), ("R1", [("1", "top")])])
        nets2 = [{"net": "A", "pins": ["U1.2", "R1.1"]}]
        _w, _l, probs = build(comps2, geo2, nets2)
        return expect(probs == [], "同网络却被报：%s" % (probs,))
    case("W16 同网络引线穿过同网络连接点：不报（不误报）", _w16)

    def _w17():
        # 端点落在异网络连接点上（不只是内部）也要拦。
        # 夹具必须让断言一（同轴重叠）不触发，否则这条用例测的是断言一而不是端点分支 ——
        # 首版用 left/right 同轴摆放，被断言一提前拦下，反向变异 MW9（去掉端点等号）因此漏网。
        # 这里：U1.2 从 (0,20) 向右拉到 (10,20)；R1.1 连接点正在 (10,20)，向上拉竖线。
        # 一水平一竖直 -> 断言一不触发；只有 _point_on_segment 的端点分支能拦。
        comps2 = mk_comps([("U1", [("2", 0, 20)]), ("R1", [("1", 10, 20)])])
        geo2 = mk_geo([("U1", [("2", "right")]), ("R1", [("1", "top")])])
        nets2 = [{"net": "A", "pins": ["U1.2"]}, {"net": "B", "pins": ["R1.1"]}]
        ws, _l, probs = build(comps2, geo2, nets2)
        lines_ = [x["line"] for x in ws]
        hit = [p for p in probs if "穿过" in p and "R1.1" in p]
        return expect(len(hit) == 1 and lines_ == [[0, 20, 10, 20], [10, 20, 10, 30]],
                      "probs=%s lines=%s" % (probs, lines_))
    case("W17 异网络连接点正好落在引线端点：也拦（含端点，且断言一不触发）", _w17)

    def _w27():
        # 竖直引线的端点被异网络连接点命中 —— _point_on_segment 的【垂直分支】。
        # W15/W17 走的都是水平分支；首版变异只改垂直分支的等号就漏网了，
        # 因为垂直分支没有任何用例覆盖端点。这条专门钉住它。
        comps2 = mk_comps([("U1", [("2", 20, 0)]), ("R1", [("1", 20, 10)])])
        geo2 = mk_geo([("U1", [("2", "top")]), ("R1", [("1", "right")])])
        nets2 = [{"net": "A", "pins": ["U1.2"]}, {"net": "B", "pins": ["R1.1"]}]
        ws, _l, probs = build(comps2, geo2, nets2)
        lines_ = [x["line"] for x in ws]
        hit = [p for p in probs if "穿过" in p and "R1.1" in p]
        return expect(len(hit) == 1 and lines_ == [[20, 0, 20, 10], [20, 10, 30, 10]],
                      "probs=%s lines=%s" % (probs, lines_))
    case("W27 竖直引线端点被异网络连接点命中：也拦（垂直分支的端点）", _w27)

    def _w18():
        # L-01：引线【长度】必须恒为 5 的倍数且 >= 5。
        # 不能断言「末端坐标在 5 栅格」—— 引脚连接点坐标来自 EDA 读回，起点本身可能不在栅格上，
        # 那不是 wire_sch 的责任。wire_sch 能保证的只有长度。
        # 旧写法 n = max(2, floor(min(stub, nbr))) 在间距 2~9 时算出 2/3/4，都不是 5 的倍数。
        for gap in (2, 5, 6, 8, 9, 10, 20, 30):
            comps2 = mk_comps([("U1", [("1", 10, 20)]), ("R1", [("1", 10 + gap, 20)])])
            geo2 = mk_geo([("U1", [("1", "right")]), ("R1", [("1", "right")])])
            nets2 = [{"net": "A", "pins": ["U1.1"]}, {"net": "B", "pins": ["R1.1"]}]
            ws, _l, _p = build(comps2, geo2, nets2)
            for w in ws:
                x1, y1, x2, y2 = w["line"]
                n = abs(x2 - x1) + abs(y2 - y1)
                if n % 5 or n < 5:
                    return (False, "间距 %d：引线长 %d 不是 5 的倍数或 < 5；线=%s" % (gap, n, w["line"]))
        return (True, "")
    case("W18 引线长度恒为 5 的倍数且 >= 5（L-01：旧写法间距 2~9 时出 2/3/4）", _w18)

    def _w19():
        # L-02：pinNumber 是数字型时不得误报「无引脚」
        comps2 = {"U1": {"x": 0, "y": 0, "pins": [{"pinNumber": 2, "x": 0, "y": 20}]}}
        geo2 = mk_geo([("U1", [("2", "right")])])
        _w, _l, probs = build(comps2, geo2, [{"net": "A", "pins": ["U1.2"]}])
        return expect(probs == [], "数字型 pinNumber 被误报：%s" % (probs,))
    case("W19 pinNumber 是数字型：归一化后不误报无引脚（L-02）", _w19)

    def _w20():
        # L-04：同一网络重复列同一脚 -> 报文要区分「冗余」与「短路」，
        # 不能写「同时接入 A 与 A」这种字面自相矛盾的报文。
        comps2 = mk_comps([("U1", [("1", 0, 20)])])
        geo2 = mk_geo([("U1", [("1", "right")])])
        _w, _l, probs = build(comps2, geo2, [{"net": "A", "pins": ["U1.1", "U1.1"]}])
        # 判据用「同时接入」而不是「短路」—— 报文里含「非短路」，子串会误命中
        return expect(len(probs) == 1 and "冗余" in probs[0] and "同时接入" not in probs[0],
                      "probs=%s" % (probs,))
    case("W20 同网络重复列同一脚：报冗余而非「同时接入 A 与 A」（L-04）", _w20)

    def _w21():
        # 异网络同一脚仍是短路，报文要带「短路」二字
        comps2 = mk_comps([("U1", [("1", 0, 20)])])
        geo2 = mk_geo([("U1", [("1", "right")])])
        _w, _l, probs = build(comps2, geo2, [{"net": "A", "pins": ["U1.1"]},
                                             {"net": "B", "pins": ["U1.1"]}])
        return expect(len(probs) == 1 and "短路" in probs[0] and "A" in probs[0] and "B" in probs[0],
                      "probs=%s" % (probs,))
    case("W21 异网络同一脚：报短路并点名两个网络", _w21)

    # ---- main() 层端到端（selftest 只测纯函数时 main() 零覆盖，S-01 就这样逃掉）----
    import json as _json
    import shutil as _shutil
    import tempfile as _tempfile
    import e2e_stub
    mod = sys.modules[__name__]
    td = Path(_tempfile.mkdtemp(prefix="wire_sch_selftest_"))

    def dump(name, obj):
        p = td / name
        p.write_text(_json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        return str(p)

    def _w22():
        # 真实形态：P1 网表 + 分页.json 页映射 + dry-run
        c = dump("comps.json", {"U1": {"x": 0, "y": 0, "pins": [{"pinNumber": "2", "x": 0, "y": 20}]}})
        g = dump("geo.json", {"U1": {"pins": [{"pinNumber": "2", "side": "right"}]}})
        n = dump("nl.json", {"projectId": "PID", "schematicName": "Schematic1", "pageName": "P1",
                             "nets": [{"net": "3V3", "pins": ["U1.2"]}]})
        pof = dump("pageof.json", {"pages": ["P1"], "items": {"P1": ["U1"]}})
        outp = str(td / "plan.json")
        rc, out, err, calls, exc = e2e_stub.run_main(
            mod, [c, g, n, "--session", "S", "--dry-run", "--page-of", pof, "--out", outp])
        if exc is not None:
            return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
        if not Path(outp).exists():
            return (False, "rc=%s 但 --out 清单没写出；out=%s err=%s" % (rc, out[-300:], err[-300:]))
        return expect(rc == 0 and "自检通过" in out, "rc=%s out=%s err=%s" % (rc, out[-300:], err[-300:]))
    case("W22 main() 端到端 dry-run：rc=0 且 --out 清单写出", _w22)

    def _w23():
        # S-02 在 main() 层的表现：短接必须让 main() 返回 1（设计不通过），不是 0
        c = dump("c2.json", {"U1": {"x": 0, "y": 0, "pins": [{"pinNumber": "2", "x": 0, "y": 20}]},
                             "R1": {"x": 0, "y": 0, "pins": [{"pinNumber": "1", "x": 5, "y": 20}]}})
        g = dump("g2.json", {"U1": {"pins": [{"pinNumber": "2", "side": "right"}]},
                             "R1": {"pins": [{"pinNumber": "1", "side": "top"}]}})
        n = dump("n2.json", {"projectId": "PID", "schematicName": "Schematic1", "pageName": "P1",
                             "nets": [{"net": "A", "pins": ["U1.2"]}, {"net": "B", "pins": ["R1.1"]}]})
        rc, out, err, calls, exc = e2e_stub.run_main(mod, [c, g, n, "--session", "S", "--dry-run"])
        if exc is not None:
            return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
        return expect(rc == 1 and "穿过" in err and len(calls) == 0,
                      "rc=%s calls=%d err=%s" % (rc, len(calls), err[-300:]))
    case("W23 main() 端到端：短接 -> rc=1 且一次 EDA 都不调", _w23)

    def _w24():
        # L-03：网表缺 pageName -> rc=2 输入错误，不能报「却要画到页 None」误导
        c = dump("c3.json", {"U1": {"x": 0, "y": 0, "pins": [{"pinNumber": "2", "x": 0, "y": 20}]}})
        g = dump("g3.json", {"U1": {"pins": [{"pinNumber": "2", "side": "right"}]}})
        n = dump("n3.json", {"projectId": "PID", "schematicName": "Schematic1",
                             "nets": [{"net": "3V3", "pins": ["U1.2"]}]})
        rc, out, err, calls, exc = e2e_stub.run_main(mod, [c, g, n, "--session", "S", "--dry-run"])
        if exc is not None:
            return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
        return expect(rc == 2 and "缺 pageName" in err and "却要画到页 None" not in err,
                      "rc=%s err=%s" % (rc, err[-300:]))
    case("W24 main() 网表缺 pageName：rc=2 且不报误导性「页 None」（L-03）", _w24)

    def _w25():
        # M-17：输入文件不存在 / JSON 损坏 -> rc=2，不冒泡
        for label, arg in (("文件不存在", str(td / "没有.json")), ("JSON 损坏", dump("bad.json", "x") + "{")):
            rc, out, err, calls, exc = e2e_stub.run_main(mod, [arg, arg, arg, "--session", "S", "--dry-run"])
            if exc is not None:
                return (False, "%s 却抛异常 %s: %s" % (label, type(exc).__name__, exc))
            if rc != 2 or "输入错误" not in err:
                return (False, "%s：rc=%s err=%s" % (label, rc, err[-200:]))
        return (True, "")
    case("W25 main() 输入文件不存在/JSON 损坏：rc=2 不冒泡（M-17）", _w25)

    def _w26():
        # M-16：invoke 抛 CliError -> rc=2，不冒泡
        c = dump("c4.json", {"U1": {"x": 0, "y": 0, "pins": [{"pinNumber": "2", "x": 0, "y": 20}]}})
        g = dump("g4.json", {"U1": {"pins": [{"pinNumber": "2", "side": "right"}]}})
        n = dump("n4.json", {"projectId": "PID", "schematicName": "Schematic1", "pageName": "P1",
                             "nets": [{"net": "3V3", "pins": ["U1.2"]}]})
        rc, out, err, calls, exc = e2e_stub.run_main(mod, [c, g, n, "--session", "S"],
                                                     invoke_exc=CliError("会话超时"))
        if exc is not None:
            return (False, "CliError 冒泡了（应转 rc 2）：%s" % (exc,))
        return expect(rc == 2 and "调用失败" in err, "rc=%s err=%s" % (rc, err[-300:]))
    case("W26 main() invoke 抛 CliError：rc=2 而非冒泡（M-16）", _w26)

    n_ok = 0
    for name, fn in cases:
        try:
            ok, msg = fn()
        except Exception as exc:                      # noqa: BLE001
            ok, msg = False, "异常 %s: %s" % (type(exc).__name__, exc)
        n_ok += bool(ok)
        print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name, ("  <- " + msg) if not ok else ""))
    _shutil.rmtree(td, ignore_errors=True)
    print("wire_sch selftest %d/%d" % (n_ok, len(cases)))
    return 0 if n_ok == len(cases) else 1


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    sys.exit(main())
