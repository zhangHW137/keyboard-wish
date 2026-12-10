#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""多页原理图的【按页拆分】公共模块（纯函数，不碰 EDA，可 selftest + 反向变异）。

为什么需要（2026-12-09）：
  矩阵区单独一页后，八个脚本（rebuild / wire / read / verify / render / sch_drc / decorate / attr_text_offsets）
  仍是「单个 pageName」寻址。要让它们按页工作，必须先回答三个问题：
    ① 这一页有哪些器件？           -> split_items
    ② 这一页要拉哪些网络引脚？     -> split_nets（跨页网络拆成多份）
    ③ 这一页的区块/标题是哪些？    -> split_zones
  三个问题答案不同源就必然出错，所以集中在这里一份实现，脚本只调用，不各自重写。

关键事实（doc api 核过，2026-12-09）：
  图元读接口【没有可靠的页参数】：
    sch_PrimitiveWire.getAll(net?)                  —— 无页参数，取当前激活页
    sch_PrimitiveAttribute.getAll(parentId?)        —— 无页参数，取当前激活页
    sch_PrimitiveText.getAll() / Rectangle.getAll() —— 无页参数，取当前激活页
    sch_PrimitiveComponent.getAll(type?, allSchematicPages?) —— 有页参数，但文档明写
      「allSchematicPages=true 时本接口不会主动加载未打开的图页，只返回已加载图页中的器件」
  sch_Drc.check 也是「作用于当前激活的原理图」。
  => 按页循环时【每页都必须先 ensure_sch_active】，不能指望一次全读。

跨页网络怎么接（2026-12-09 p8 探针实证）：
  同名网络标号跨页自动并网。所以 ROW0（U1 在 P1、6 颗 D 在 P2）拆成
  P1 一份 {"net":"ROW0","pins":["U1.x"]} + P2 一份 {"net":"ROW0","pins":[6 个 D 的 pin1]}，
  两页各拉引线、各放同名网标，EDA 自动并成一个网络。
  反样本 ZZ_PROBE_ONLY（全工程不存在）实测不会误并入任何网络。

用法（库）：
    from sch_pages import pages_of_items, split_items, split_nets, split_zones, check_split
用法（命令行）：
    python sch_pages.py --selftest
退出码：0 通过；1 有不一致。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

DEFAULT_PAGE = "P1"


def pages_of_items(items) -> list:
    """有序页名：P1 若存在排第一，其余按首次出现顺序。空清单 -> [P1]。"""
    seen, out = set(), []
    for it in items:
        p = it.get("page") or DEFAULT_PAGE
        if p not in seen:
            seen.add(p)
            out.append(p)
    if DEFAULT_PAGE in seen:
        out.remove(DEFAULT_PAGE)
        out.insert(0, DEFAULT_PAGE)
    return out or [DEFAULT_PAGE]


def split_items(items) -> dict:
    """{页名: [item...]}。item 缺 page 归 P1。"""
    out = {}
    for it in items:
        out.setdefault(it.get("page") or DEFAULT_PAGE, []).append(it)
    return out


def page_of(items) -> dict:
    """{位号: 页名}。缺 page 归 P1。"""
    return {it["designator"]: (it.get("page") or DEFAULT_PAGE) for it in items}


def split_zones(zones) -> dict:
    """{页名: {区块键: 区块}}。区块缺 page 归 P1。"""
    out = {}
    for k, z in (zones or {}).items():
        out.setdefault(z.get("page") or DEFAULT_PAGE, {})[k] = z
    return out


def split_nets(nets, page_of_map) -> dict:
    """按引脚所属器件的页拆分网络：{页名: [{"net":..., "pins":[本页引脚...]}]}。

    跨页网络拆成多份（每页一份，net 名不变）——靠同名网标跨页并网。
    某页没有引脚的网络不产出。页内顺序与原网表一致，net 顺序与原网表一致。
    """
    out = {}
    for n in nets:
        for ref in n["pins"]:
            d = ref.split(".", 1)[0]
            p = page_of_map.get(d)
            if p is None:
                continue                      # 器件不在任何页：由 check_split 报错，这里不猜
            bucket = out.setdefault(p, {})
            if n["net"] not in bucket:
                bucket[n["net"]] = {"net": n["net"], "pins": []}
            bucket[n["net"]]["pins"].append(ref)
    return {p: list(v.values()) for p, v in out.items()}


def check_split(items, zones, nets) -> list:
    """分页拆分自检，返回问题列表（空 = 通过）。

    ① 位号全工程唯一（跨页也不许重）
    ② 每颗器件恰属一页且页非空
    ③ 器件所属区块与器件同页
    ④ 网表引脚引用的器件都在某一页
    ⑤ 网表覆盖到每一页（2026-12-10 独立审查 S-04 新增）

    ⚠ 这里【没有】「拆分后引脚引用 == 原网表引脚引用」的守恒检查，已删。原因不是它恒真，
      而是它【被 ④ 完全蕴含】：split_nets 只跳过「器件不在任何页」的引脚引用，而 ④ 恰好把所有
      这类器件点了名；「重复」则只可能来自网表自身重复，与拆分无关。所以它没有独立判别力，
      加了也配不出独立变异。拆分守恒改由 selftest S5 直接测 split_nets（反向变异 M3 把关）。

    ⑤ 为什么必须有（S-04）：
      旧 check_split 只查「网表→器件」方向（④），反方向（器件→网表）没有任何检查。
      而 main() 的 --netlist-out-dir 对「有器件但没有引脚要拉的页」直接 continue ——
      既不写文件也不打印提示，命令仍 exit 0。下游 verify_sch / sch_drc / render_sch
      全靠这些网表文件逐页驱动，于是【这一页永远不会被 DRC】。
      DRC 是唯一能查「器件漏进网表」的关口（模块 docstring 自己写明），
      漏掉一页就等于把这一页的漏接、悬空引脚完全放过去。
      所以：某页有器件但网表里没有任何该页器件的引脚 -> 报出来，不静默 continue。
    """
    probs, seen = [], {}
    for it in items:
        d = it["designator"]
        pg = it.get("page")
        if d in seen:
            probs.append("位号重复 %s（%s 与 %s）" % (d, seen[d], pg))
        seen[d] = pg
        if not pg:
            probs.append("%s 没有页" % d)
        # item 完全没有 zone 键 = 「没有区块归属」（装饰页器件、非分区器件），
        # 与「引用了不存在的区块」是两件事。旧写法两者都报「区块 None 未定义」，误导排查方向。
        if "zone" not in it:
            pass                               # 没有区块归属：正常，不报
        else:
            z = (zones or {}).get(it.get("zone"))
            if z is None:
                probs.append("%s 的区块 %s 未定义" % (d, it.get("zone")))
            elif (z.get("page") or DEFAULT_PAGE) != (pg or DEFAULT_PAGE):
                probs.append("%s 在页 %s，但区块 %s 在页 %s" % (
                    d, pg or DEFAULT_PAGE, it.get("zone"), z.get("page") or DEFAULT_PAGE))

    pm = page_of(items)
    unknown = sorted({ref.split(".", 1)[0] for n in nets for ref in n["pins"]} - set(pm))
    for d in unknown:
        probs.append("网表引脚引用的器件 %s 不在任何页" % d)
    # ⑤ 反方向：每页有器件的页，网表里必须至少有一个该页器件的引脚
    if nets:
        covered = {pm.get(ref.split(".", 1)[0]) for n in nets for ref in n["pins"]}
        for pg in sorted(set(pm.values())):
            if pg and pg not in covered:
                des = sorted(d for d, p in pm.items() if p == pg)
                probs.append("页 %s 有 %d 颗器件（%s 等）但网表里没有任何该页引脚 —— "
                             "该页不会产出网表文件，下游 DRC/校验/渲染都会漏掉这一页"
                             % (pg, len(des), des[:3]))
    return probs


def dup_pages(pages) -> list:
    """多份网表/清单的页名重复检查，返回问题列表（空 = 通过）。

    为什么需要（2026-12-09 #48 收尾）：verify_sch / sch_drc / render_sch 都是
    「按页名存报告 / 按页名定输出文件名」。喂两份同名页（如手滑给了两次 网表_P1.json）时，
    后一份会【静默覆盖】前一份：报告里只剩一页、渲染图只剩一张，而命令照样 exit 0。
    三处规则相同，所以集中在这里一份实现。
    """
    seen, probs = {}, []
    for i, p in enumerate(pages, 1):
        if p in seen:
            probs.append("页名 %s 重复（第 %d 份与第 %d 份）：报告会互相覆盖" % (p, seen[p], i))
        else:
            seen[p] = i
    return probs


def safe_page_name(pg):
    """页名可安全拼进文件名则原样返回，否则返回 None。

    为什么要它（2026-12-10 独立审查 M-14）：
      main() 把清单里的页名直接拼进输出路径（网表_%s.json）。页名含 / \\ .. 时
      会路径穿越（写到 out_dir 之外）或抛未捕获的 FileNotFoundError。
      zone_layout.py 对同类拼接【有】re.fullmatch(r"[A-Za-z0-9_-]+", pg) 检查，
      这里补上同一规则。只放行 ASCII 字母数字下划线连字符 —— 页名是程序标识符，
      不需要中文或空格；真需要时改这条规则并同步 zone_layout。
    """
    if not isinstance(pg, str) or not pg:
        return None
    if not re.fullmatch(r"[A-Za-z0-9_-]+", pg):
        return None
    return pg


def split_netlist_docs(nets, page_of_map, base) -> dict:
    """按页产出【可直接喂给单页脚本】的网表文档：{页名: {projectId, schematicName, pageName, nets}}。

    base = {"projectId":..., "schematicName":...}；pageName 换成该页名，其余顶层键原样保留。
    为什么需要：wire_sch / verify_sch / render_sch / sch_drc 都是「单个 pageName」寻址，
    喂整份网表就会把别的页的引脚算进来。拆成每页一份后：
      - wire_sch 的「跨网络引线共线重叠」断言【天然只比同页】（每页只喂本页引脚），
        不需要再改它的比较逻辑；
      - verify_sch 的「每网络导线数」也只对本页成立。
    ⚠ 跨页网络（如 ROW0：U1 在 P1、D00–D05 在 P2）在两页各有一份，靠同名网标跨页并网
      （2026-12-09 p8 探针实证）。所以【两页都有同一 net 名是正常的，不是重复】。
    """
    sp = split_nets(nets, page_of_map)
    out = {}
    for pg, lst in sp.items():
        doc = dict(base)
        doc["pageName"] = pg
        doc["nets"] = lst
        out[pg] = doc
    return out


# ---------------------------------------------------------------------------
# selftest：登记式（分母 = 登记条数，不手抄）
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# selftest：登记式（分母 = 登记条数，不手抄）
# ---------------------------------------------------------------------------
def _selftest() -> int:
    cases = []

    def case(name, fn):
        cases.append((name, fn))

    def expect(cond, msg=""):
        return (True, "") if cond else (False, msg or "条件为假")

    # 夹具：P1 三颗（U1/R1 + 区块 power），P2 三颗（SW00/SW01/D00 + 区块 matrix）。
    # ROW0 跨页（U1.4 在 P1、SW00.2/D00.1 在 P2）——真实键盘的跨页网络形态。
    items = [
        {"designator": "U1", "x": 100, "y": 700, "zone": "power", "page": "P1"},
        {"designator": "R1", "x": 200, "y": 700, "zone": "power", "page": "P1"},
        {"designator": "SW00", "x": 240, "y": 660, "zone": "matrix", "page": "P2"},
        {"designator": "SW01", "x": 350, "y": 660, "zone": "matrix", "page": "P2"},
        {"designator": "D00", "x": 240, "y": 610, "zone": "matrix", "page": "P2"},
    ]
    zones = {
        "power": {"page": "P1", "bbox": [50, 600, 300, 800]},
        "matrix": {"page": "P2", "bbox": [170, 300, 880, 740]},
    }
    nets = [
        {"net": "3V3", "pins": ["U1.2", "R1.1"]},          # 纯 P1
        {"net": "ROW0", "pins": ["U1.4", "SW00.2", "D00.1"]},   # 跨页
        {"net": "K00", "pins": ["SW00.1", "D00.2"]},       # 纯 P2
        {"net": "COL0", "pins": ["SW01.1", "U1.5"]},       # 跨页
    ]

    case("S1 页序：P1 在前，其余按首次出现", lambda: expect(
        pages_of_items(items) == ["P1", "P2"], "得到 %s" % (pages_of_items(items),)))

    # S1b：items 里 P2 排在 P1 前面时，P1 仍须排第一。
    #      只留 S1 时「P1 提前」这段代码删掉也不变红（等价变异，反向变异 M1 实测漏网），
    #      所以必须有这条把顺序反过来。
    case("S1b 页序：P2 在前时 P1 仍排第一", lambda: expect(
        pages_of_items([{"designator": "A", "page": "P2"},
                        {"designator": "B", "page": "P1"},
                        {"designator": "C", "page": "P2"}]) == ["P1", "P2"],
        "得到 %s" % (pages_of_items([{"designator": "A", "page": "P2"},
                                     {"designator": "B", "page": "P1"},
                                     {"designator": "C", "page": "P2"}]),)))

    # S1c：页内引脚顺序 = 网表原顺序（wire_sch 按顺序拉线，顺序变了图面/复核都对不上）。
    #      反向变异 M12 把 append 改成 insert(0) 时这条必须红。
    def _s1c():
        n = [{"net": "N", "pins": ["U1.1", "R1.1", "U1.2"]}]
        pm = {"U1": "P1", "R1": "P1"}
        got = split_nets(n, pm)["P1"][0]["pins"]
        return expect(got == ["U1.1", "R1.1", "U1.2"], "得到 %s" % (got,))
    case("S1c 页内引脚保序（= 网表原顺序）", _s1c)

    case("S2 split_items：每页颗数正确", lambda: expect(
        {k: len(v) for k, v in split_items(items).items()} == {"P1": 2, "P2": 3},
        "得到 %s" % ({k: len(v) for k, v in split_items(items).items()},)))

    case("S3 split_zones：区块归页正确", lambda: expect(
        {k: sorted(v) for k, v in split_zones(zones).items()} == {"P1": ["power"], "P2": ["matrix"]},
        "得到 %s" % ({k: sorted(v) for k, v in split_zones(zones).items()},)))

    def _s4():
        sp = split_nets(nets, page_of(items))
        p1 = {n["net"]: n["pins"] for n in sp.get("P1", [])}
        p2 = {n["net"]: n["pins"] for n in sp.get("P2", [])}
        return expect(p1.get("3V3") == ["U1.2", "R1.1"]
                      and p1.get("ROW0") == ["U1.4"] and p1.get("COL0") == ["U1.5"]
                      and "K00" not in p1
                      and p2.get("ROW0") == ["SW00.2", "D00.1"]
                      and p2.get("K00") == ["SW00.1", "D00.2"]
                      and p2.get("COL0") == ["SW01.1"]
                      and "3V3" not in p2,
                      "P1=%s P2=%s" % (p1, p2))
    case("S4 split_nets：跨页网络拆成两份，纯页网络不外溢", _s4)

    case("S5 拆分守恒：引脚总数与原网表相同", lambda: expect(
        sum(len(n["pins"]) for v in split_nets(nets, page_of(items)).values() for n in v)
        == sum(len(n["pins"]) for n in nets),
        "拆分后 %d ≠ 原 %d" % (
            sum(len(n["pins"]) for v in split_nets(nets, page_of(items)).values() for n in v),
            sum(len(n["pins"]) for n in nets))))

    case("S6 好样本：check_split 无问题", lambda: expect(
        check_split(items, zones, nets) == [], "得到 %s" % (check_split(items, zones, nets),)))

    case("S7 缺 page 的器件归 P1", lambda: expect(
        page_of([{"designator": "X"}]) == {"X": "P1"}, ""))

    case("S8 空清单页序退回 P1", lambda: expect(
        pages_of_items([]) == ["P1"], ""))

    # ---- 坏样本：每类问题各一条 ----
    case("S9 位号跨页重复被拦", lambda: expect(
        any("位号重复" in p for p in check_split(
            items + [{"designator": "U1", "x": 0, "y": 0, "zone": "matrix", "page": "P2"}], zones, nets)),
        ""))

    case("S10 器件没有页被拦", lambda: expect(
        any("没有页" in p for p in check_split(
            items + [{"designator": "X", "x": 0, "y": 0, "zone": "power"}], zones, [])),
        ""))

    case("S11 器件与区块不同页被拦", lambda: expect(
        any("区块" in p and "页" in p for p in check_split(
            items + [{"designator": "X", "x": 0, "y": 0, "zone": "matrix", "page": "P1"}], zones, [])),
        ""))

    case("S12 网表引用不在任何页的器件被拦", lambda: expect(
        any("不在任何页" in p for p in check_split(
            items, zones, nets + [{"net": "ZZ", "pins": ["NOPE.1"]}])),
        ""))

    case("S13 引用未知器件的引脚不被悄悄塞进任何页", lambda: expect(
        all("NOPE.1" not in [r for n in v for r in n["pins"]]
            for v in split_nets(nets + [{"net": "ZZ", "pins": ["NOPE.1"]}], page_of(items)).values()),
        ""))

    case("S14 器件引用未定义区块被拦", lambda: expect(
        any("未定义" in p for p in check_split(
            items + [{"designator": "X", "x": 0, "y": 0, "zone": "nosuch", "page": "P1"}], zones, [])),
        ""))

    # ---- split_netlist_docs：产出可直接喂单页脚本的网表文档 ----
    def _s15():
        base = {"projectId": "PID", "schematicName": "Schematic1"}
        docs = split_netlist_docs(nets, page_of(items), base)
        p1, p2 = docs.get("P1"), docs.get("P2")
        if p1 is None or p2 is None:
            return False, "缺页：%s" % (sorted(docs),)
        return expect(p1["pageName"] == "P1" and p2["pageName"] == "P2"
                      and p1["projectId"] == "PID" and p1["schematicName"] == "Schematic1"
                      and p2["projectId"] == "PID" and p2["schematicName"] == "Schematic1"
                      and "pageName" in p1 and "nets" in p1,
                      "P1=%s P2=%s" % (p1, p2))
    case("S15 split_netlist_docs：每页一份，projectId/schematicName 保留、pageName 换成该页", _s15)

    # 跨页网络在两页【各有一份同名 net】是正常的（靠同名网标并网），不是重复。
    # 这条钉住「两页都有 ROW0」——否则「合并成一页」的变异会漏网。
    def _s16():
        base = {"projectId": "PID", "schematicName": "Schematic1"}
        docs = split_netlist_docs(nets, page_of(items), base)
        p1n = {n["net"]: n["pins"] for n in docs["P1"]["nets"]}
        p2n = {n["net"]: n["pins"] for n in docs["P2"]["nets"]}
        return expect("ROW0" in p1n and "ROW0" in p2n
                      and p1n["ROW0"] == ["U1.4"] and p2n["ROW0"] == ["SW00.2", "D00.1"]
                      and "K00" not in p1n and "3V3" not in p2n,
                      "P1=%s P2=%s" % (p1n, p2n))
    case("S16 跨页网络在两页各有一份（同名并网，非重复）；纯页网络不外溢", _s16)

    # base 里的键不能被 split_nets 的产物覆盖/丢失：多带一个自定义键必须原样保留。
    def _s17():
        base = {"projectId": "PID", "schematicName": "S", "pin_plan": {"keep": 1}}
        docs = split_netlist_docs(nets, page_of(items), base)
        return expect(all(d.get("pin_plan") == {"keep": 1} for d in docs.values()),
                      "得到 %s" % ({p: d.get("pin_plan") for p, d in docs.items()},))
    case("S17 split_netlist_docs：base 的其它顶层键原样保留", _s17)

    # ---- dup_pages：多份网表页名重复（报告/渲染图会被静默覆盖） ----
    def _s18():
        return expect(dup_pages(["P1", "P2"]) == [], "得到 %s" % (dup_pages(["P1", "P2"]),))
    case("S18 dup_pages 两页不同名：无问题", _s18)

    def _s19():
        pr = dup_pages(["P1", "P2", "P1"])
        return expect(len(pr) == 1 and "P1" in pr[0] and "1" in pr[0] and "3" in pr[0],
                      "得到 %s" % (pr,))
    case("S19 dup_pages 页名重复：拦下并点名第几份", _s19)

    def _s20():
        pr = dup_pages(["P1", "P1", "P1"])
        return expect(len(pr) == 2, "得到 %s" % (pr,))
    case("S20 dup_pages 三份同名：报两条", _s20)

    # ---- S-04：网表必须覆盖每一页（2026-12-10 独立审查）----
    def _s21():
        # P2 有 3 颗器件但网表只含 P1 的引脚 —— 旧写法 check_split 返回 []，
        # main() 的 --netlist-out-dir 对 P2 直接 continue（不写文件不打印），命令 exit 0，
        # P2 永远不会被 DRC。
        nets_p1_only = [{"net": "3V3", "pins": ["U1.2", "R1.1"]}]
        probs = check_split(items, zones, nets_p1_only)
        hit = [p for p in probs if "P2" in p and "不会产出网表" in p]
        return expect(len(hit) == 1 and "SW00" in hit[0], "probs=%s" % (probs,))
    case("S21 某页有器件但网表无该页引脚：报出该页会被漏掉（S-04）", _s21)

    def _s22():
        # 正常网表（每页都有引脚）：不得误报
        return expect(check_split(items, zones, nets) == [],
                      "正常样本被误报：%s" % (check_split(items, zones, nets),))
    case("S22 每页都有引脚：不误报", _s22)

    def _s23():
        # 不给网表（nets 为空）时不做这项检查 —— 没网表就无从谈覆盖
        return expect(check_split(items, zones, []) == [],
                      "无网表却报了覆盖问题：%s" % (check_split(items, zones, []),))
    case("S23 不给网表：不做覆盖检查，不误报", _s23)

    # ---- L-08：item 缺 zone 键 ≠ 引用了不存在的区块 ----
    def _s24():
        probs = check_split([{"designator": "U1", "page": "P1"}], {}, [])
        return expect(probs == [], "缺 zone 却被报：%s" % (probs,))
    case("S24 item 缺 zone 键：没有区块归属，不报（L-08）", _s24)

    def _s25():
        # zone 键存在但值为 None / 空串 —— 那是「引用了未定义区块」，仍要报
        for z in (None, ""):
            probs = check_split([{"designator": "U1", "page": "P1", "zone": z}], {}, [])
            if not any("未定义" in p for p in probs):
                return (False, "zone=%r 未被报：%s" % (z, probs))
        return (True, "")
    case("S25 zone 键存在但为空：仍报未定义（与缺键区分）", _s25)

    # ---- M-13：数组形态清单 vs check_split ----
    def _s26():
        # 裸数组形态：items 里没有 zones 可查，所以「区块」这一项整体不适用。
        # 旧写法对每颗都报「区块 None 未定义」，rc=1 且错误信息指向错误方向。
        arr = [{"designator": "U1", "page": "P1"}, {"designator": "R1", "page": "P1"}]
        probs = check_split(arr, {}, [])
        return expect(probs == [], "裸数组形态被误报：%s" % (probs,))
    case("S26 裸数组形态清单（无 zones）：不误报区块问题（M-13）", _s26)

    # ---- M-14：页名不得直接拼进输出路径 ----
    def _s27():
        from sch_pages import safe_page_name
        for bad in ("../evil", "a/b", "a\\b", "", "..", "a b", "页名?"):
            if safe_page_name(bad) is not None:
                return (False, "%r 被放行" % (bad,))
        for good in ("P1", "P2", "Schematic_1", "page-2"):
            if safe_page_name(good) != good:
                return (False, "%r 被误拦" % (good,))
        return (True, "")
    case("S27 safe_page_name：路径穿越/空/非法字符拦下，正常页名放行（M-14）", _s27)

    # ---- main() 层端到端 ----
    import json as _json
    import shutil as _shutil
    import tempfile as _tempfile
    import e2e_stub
    mod = sys.modules[__name__]
    td = Path(_tempfile.mkdtemp(prefix="sch_pages_selftest_"))

    def dump(name, obj):
        p = td / name
        p.write_text(_json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        return str(p)

    def _s28():
        # S-04 在 main() 层：某页无引脚 -> rc=1 且报错（不是静默 exit 0）
        pl = dump("pl.json", {"items": items, "zones": zones})
        nl = dump("nl.json", {"projectId": "PID", "schematicName": "Schematic1",
                              "nets": [{"net": "3V3", "pins": ["U1.2", "R1.1"]}]})
        od = str(td / "od")
        rc, out, err, calls, exc = e2e_stub.run_main(
            mod, ["--placement", pl, "--netlist", nl, "--netlist-out-dir", od])
        if exc is not None:
            return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
        return expect(rc == 1 and "P2" in err and "不会产出网表" in err,
                      "rc=%s err=%s" % (rc, err[-400:]))
    case("S28 main() 某页无引脚：rc=1 并点名该页（S-04 的 main() 层）", _s28)

    def _s29():
        # 正常：两页都写出网表文件，rc=0
        pl = dump("pl2.json", {"items": items, "zones": zones})
        nl = dump("nl2.json", {"projectId": "PID", "schematicName": "Schematic1", "nets": nets})
        od = str(td / "od2")
        rc, out, err, calls, exc = e2e_stub.run_main(
            mod, ["--placement", pl, "--netlist", nl, "--netlist-out-dir", od])
        if exc is not None:
            return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
        files = sorted(p.name for p in Path(od).glob("*.json")) if Path(od).exists() else []
        return expect(rc == 0 and files == ["网表_P1.json", "网表_P2.json"],
                      "rc=%s files=%s err=%s" % (rc, files, err[-300:]))
    case("S29 main() 正常：两页各写一份网表，rc=0", _s29)

    def _s30():
        # M-14 在 main() 层：页名含 ../ -> rc=2，不写任何文件
        evil_items = [{"designator": "U1", "x": 1, "y": 2, "zone": "power", "page": "../evil"}]
        evil_zones = {"power": {"page": "../evil", "bbox": [0, 0, 10, 10]}}
        pl = dump("evil.json", {"items": evil_items, "zones": evil_zones})
        nl = dump("nl3.json", {"projectId": "PID", "schematicName": "S",
                               "nets": [{"net": "A", "pins": ["U1.1"]}]})
        od = str(td / "od3")
        rc, out, err, calls, exc = e2e_stub.run_main(
            mod, ["--placement", pl, "--netlist", nl, "--netlist-out-dir", od])
        if exc is not None:
            return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
        written = sorted(str(p) for p in Path(od).rglob("*.json")) if Path(od).exists() else []
        return expect(rc == 2 and "页名" in err and not written,
                      "rc=%s written=%s err=%s" % (rc, written, err[-300:]))
    case("S30 main() 页名含 ../：rc=2 且不写任何文件（M-14 的 main() 层）", _s30)

    def _s31():
        # M-17：清单/网表文件不存在 -> rc=2
        for label, argv in (("清单不存在", ["--placement", str(td / "没有.json")]),
                            ("网表不存在", ["--placement", dump("p3.json", {"items": items, "zones": zones}),
                                          "--netlist", str(td / "没有2.json")])):
            rc, out, err, calls, exc = e2e_stub.run_main(mod, argv)
            if exc is not None:
                return (False, "%s 却抛异常 %s: %s" % (label, type(exc).__name__, exc))
            if rc != 2 or "输入错误" not in err:
                return (False, "%s：rc=%s err=%s" % (label, rc, err[-200:]))
        return (True, "")
    case("S31 main() 清单/网表不存在：rc=2 不冒泡（M-17）", _s31)

    def _s27b():
        # 页名来自 JSON，类型不保证是字符串：数字/数组/None/布尔都必须被拦下，
        # 且不能让 re.fullmatch 抛 TypeError —— 在 main() 里那就是未捕获异常。
        # （补这条是因为 safe_page_name 的 isinstance 检查此前无用例覆盖，
        #   删掉它 selftest 照样全绿 = 恒真断言。）
        from sch_pages import safe_page_name
        for bad in (None, 123, 1.5, ["P1"], {"a": 1}, True):
            try:
                got = safe_page_name(bad)
            except Exception as exc:                      # noqa: BLE001
                return (False, "%r 抛异常 %s: %s" % (bad, type(exc).__name__, exc))
            if got is not None:
                return (False, "%r 被放行 -> %r" % (bad, got))
        return (True, "")
    case("S27b safe_page_name：非字符串页名拦下且不抛异常", _s27b)

    def _s32():
        # M-17 另一半：--netlist 顶层是数组 -> rc 2（旧写法直接 .get 抛 AttributeError）
        pl = dump("pl_s32.json", {"items": items, "zones": zones})
        nl = dump("nl_s32.json", [{"net": "3V3", "pins": ["U1.2", "R1.1"]}])
        rc, out, err, calls, exc = e2e_stub.run_main(mod, ["--placement", pl, "--netlist", nl])
        if exc is not None:
            return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
        return expect(rc == 2 and "输入错误" in err, "rc=%s err=%s" % (rc, err[-300:]))
    case("S32 main() 网表顶层是数组：rc=2 不抛 AttributeError（M-17）", _s32)

    def _s33():
        # nets 不是数组 -> rc 2（否则 check_split 里 for n in nets 拿到字符串再 n["pins"] 抛 TypeError）
        pl = dump("pl_s33.json", {"items": items, "zones": zones})
        nl = dump("nl_s33.json", {"projectId": "PID", "schematicName": "S", "nets": {"a": 1}})
        rc, out, err, calls, exc = e2e_stub.run_main(mod, ["--placement", pl, "--netlist", nl])
        if exc is not None:
            return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
        return expect(rc == 2 and "输入错误" in err, "rc=%s err=%s" % (rc, err[-300:]))
    case("S33 main() nets 不是数组：rc=2（M-17）", _s33)

    def _s34():
        # 2026-12-10 探针实测的第 40 个缺陷：空清单 + 空网表 + --netlist-out-dir。
        # 旧写法走到兜底分支报「内部不一致：页 P1 有器件却没拆出网表（check_split ⑤ 应已拦下）」
        # —— 报文三处假：① ⑤ 有 if nets 守卫，网表空时压根不查；② 空清单时 P1 一颗器件都没有；
        # ③ 这其实是输入问题不是内部不一致。修后必须 rc 2 且报文指向「输入错误」。
        pl = dump("pl_s34.json", {"items": [], "zones": {}})
        nl = dump("nl_s34.json", {"projectId": "PID", "schematicName": "S", "nets": []})
        od = str(td / "od_s34")
        rc, out, err, calls, exc = e2e_stub.run_main(
            mod, ["--placement", pl, "--netlist", nl, "--netlist-out-dir", od])
        if exc is not None:
            return (False, "main() 抛异常 %s: %s" % (type(exc).__name__, exc))
        written = sorted(str(p) for p in Path(od).rglob("*")) if Path(od).exists() else []
        return expect(rc == 2 and "输入错误" in err and "内部不一致" not in err and not written,
                      "rc=%s written=%s err=%s" % (rc, written, err[-300:]))
    case("S34 main() nets 为空却要产按页网表：rc=2 输入错误，不谎报内部不一致", _s34)

    n_ok = 0
    for name, fn in cases:
        try:
            ok, msg = fn()
        except Exception as exc:                      # noqa: BLE001
            ok, msg = False, "异常 %s: %s" % (type(exc).__name__, exc)
        n_ok += bool(ok)
        print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name, ("  <- " + msg) if not ok else ""))
    print("selftest %d/%d" % (n_ok, len(cases)))
    return 0 if n_ok == len(cases) else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="多页原理图按页拆分（纯函数）")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--placement", default=None, nargs="+",
                    help="放置清单 JSON（提供 items/zones）。多页给多份，按位号合并成全工程视图")
    ap.add_argument("--netlist", default=None, help="全工程网表 JSON（提供 nets 与 projectId/schematicName）")
    ap.add_argument("--out", default=None, help="按页拆分结果 JSON")
    ap.add_argument("--netlist-out-dir", default=None,
                    help="按页各写一份网表：<dir>/网表_<页名>.json（pageName 换成该页，nets 只含本页引脚）")
    ns = ap.parse_args(argv)
    if ns.selftest:
        return _selftest()
    if not ns.placement:
        ap.error("需要 --selftest 或 --placement")

    items, zones = [], {}
    try:
        for p in ns.placement:
            pl = json.loads(Path(p).read_text(encoding="utf-8"))
            its = pl["items"] if isinstance(pl, dict) else pl
            if not isinstance(its, list):
                print("输入错误：%s 的 items 不是数组（实际 %s）" % (p, type(its).__name__),
                      file=sys.stderr)
                return 2
            items.extend(its)
            if isinstance(pl, dict):
                for k, z in (pl.get("zones") or {}).items():
                    if k in zones and zones[k] != z:
                        print(f"输入错误：区块 {k} 在多份清单里内容不一致", file=sys.stderr)
                        return 2
                    zones[k] = z
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        print("输入错误：%s" % exc, file=sys.stderr)
        return 2

    nl_doc = None
    nets = []
    if ns.netlist:
        try:
            nl_doc = json.loads(Path(ns.netlist).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print("输入错误：%s" % exc, file=sys.stderr)
            return 2
        if not isinstance(nl_doc, dict):
            # 旧写法对数组形态直接 .get -> 未捕获 AttributeError rc=1
            print("输入错误：--netlist %s 顶层应是含 nets 的对象（实际 %s）"
                  % (ns.netlist, type(nl_doc).__name__), file=sys.stderr)
            return 2
        nets = nl_doc.get("nets") or []
        if not isinstance(nets, list):
            print("输入错误：--netlist 的 nets 不是数组", file=sys.stderr)
            return 2
    probs = check_split(items, zones, nets)
    for p in probs:
        print("  -", p, file=sys.stderr)
    if probs:
        print("分页自检 %d 个问题" % len(probs), file=sys.stderr)
        return 1
    pm = page_of(items)
    result = {
        "pages": pages_of_items(items),
        "items": {p: [i["designator"] for i in v] for p, v in split_items(items).items()},
        "zones": {p: sorted(v) for p, v in split_zones(zones).items()},
        "nets": split_nets(nets, pm) if nets else {},
    }
    print("页 %s；器件 %s" % (result["pages"], {p: len(v) for p, v in result["items"].items()}))
    if ns.out:
        try:
            Path(ns.out).write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError as exc:
            print("写不出（--out %s）：%s" % (ns.out, exc), file=sys.stderr)
            return 2

    if ns.netlist_out_dir:
        if not nl_doc:
            print("输入错误：--netlist-out-dir 需要同时给 --netlist", file=sys.stderr)
            return 2
        if not nets:
            # 2026-12-10 探针实测：空清单 + 空网表时，旧写法会走到下面的兜底分支，
            # 报「内部不一致：页 P1 有器件却没拆出网表（check_split ⑤ 应已拦下）」。
            # 这条报文是假的 —— ⑤ 有 if nets: 守卫，网表为空时它压根不做覆盖检查；
            # 而且空清单时 P1 一颗器件都没有，「有器件」也是假的。排查方向被完全带偏。
            # 这个模式的全部目的就是产出按页网表文件，一份都产不出必然是输入问题。
            print("输入错误：--netlist 的 nets 为空，--netlist-out-dir 产不出任何按页网表文件",
                  file=sys.stderr)
            return 2
        # 页名先过白名单再拼路径（M-14）
        bad_pages = [pg for pg in result["pages"] if safe_page_name(pg) is None]
        if bad_pages:
            print("输入错误：页名 %s 含非法字符（只允许字母数字下划线连字符），不能拼进输出路径"
                  % (bad_pages,), file=sys.stderr)
            return 2
        base = {k: v for k, v in nl_doc.items() if k not in ("nets", "pageName")}
        docs = split_netlist_docs(nets, pm, base)
        out_dir = Path(ns.netlist_out_dir)
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            print("输入错误：建不了输出目录 %s：%s" % (out_dir, exc), file=sys.stderr)
            return 2
        for pg in result["pages"]:
            if pg not in docs:
                # 【不可达分支 · 口径漂移探针，不是常设防线】
                # 推演：nets 非空时 ④ 保证每个 ref 的器件都在 pm 里，⑤ 保证每页都在
                # 网表覆盖集合里，而 split_nets 用的是同一个 pm、键集就是覆盖集合
                # => docs 的键 ⊇ pages，本分支不可达，故【不配 selftest 用例、不配变异】
                # （配不出来 = 没有独立判别力）。留着只为：若哪天 split_nets 口径变了，
                # 这里报出来而不是静默 continue —— 静默 continue 正是 S-04 的原始形态。
                print("内部不一致：页 %s 在 pages 里但 split_netlist_docs 没产出该页 —— "
                      "拆分口径与 check_split ⑤ 漂移了" % pg, file=sys.stderr)
                return 2
            fp = out_dir / ("网表_%s.json" % pg)
            try:
                fp.write_text(json.dumps(docs[pg], ensure_ascii=False, indent=1), encoding="utf-8")
            except OSError as exc:
                print("写不出 %s：%s" % (fp, exc), file=sys.stderr)
                return 2
            print("  网表 %s：%d 个网络 %d 个引脚 -> %s" % (
                pg, len(docs[pg]["nets"]), sum(len(n["pins"]) for n in docs[pg]["nets"]), fp))
    return 0

if __name__ == "__main__":
    sys.exit(main())
