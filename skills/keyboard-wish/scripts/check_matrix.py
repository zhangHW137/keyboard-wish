#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""矩阵键盘两项一致性检查（2026-12-08，ECR-003 引出；对应 agent 建议 K-09 / K-11）。

  --floating  悬空豁免表 ↔ 网表反查：豁免表写「悬空」的脚，网表里不得接信号网（GND 不算）。
              事故：J1 B7,B6 写「悬空」实际已接 USB_DN/DP；J1 1,2,3,4 写「悬空」实际全接 GND。
              豁免表是 DRC 门禁输入，照错表重建 = 只剩一对差分。
  --scan      二极管电流方向 ↔ 引脚分配表扫描声明：网表推出「哪侧是阳极网、哪侧是阴极网」，
              引脚分配表必须声明 drive/read/drive_level/read_pull，两个**独立**判据只过一个不算通过：
                ① 方向：每颗二极管阳极/阴极网必须能追到 ROW/COL 侧（追不到 = 结构断链）
                ② 电平：由 drive_level/read_pull 推出源侧/汇侧，**源侧必须是阳极侧、汇侧必须是阴极侧**
              事故（2026-12-12，第 57 号教训）：旧版只验「阳极在驱动侧」，隐含「驱动侧=源侧」，
              该假设只在 high-active+pull-down 下成立；low-active+pull-up 时驱动侧是汇、
              读取侧才是源 → 旧判据把读不到键的错误设计放行、把正确设计判死。
              ECR-003 §1.2 四种约定枚举表 4/4 登记反，根因即此。

用法：
  python check_matrix.py --netlist 网表.json --floating 悬空豁免.json
  python check_matrix.py --netlist 网表.json --pins 引脚分配表.json --scan
  python check_matrix.py --selftest
退出码：0 通过；1 发现问题；2 参数/解析错误。
设计约束（library-rules §12 / enclosure-rules §6b）：
  - n_checked == 0 判不通过（防恒真）；每个检查在 selftest 里配正例 + 至少一条变异。
  - 判定逻辑不读「注释文字」，只读 pin ↔ net 事实；文字只用于报告。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

POWER_NETS = {"GND", "VBUS", "3V3", "VCC", "VDD"}

# 电平维度：驱动侧电平 / 读取侧上下拉 → 该侧在回路里是「源」还是「汇」
#   low-active  = 驱动侧拉低到地      → 汇（sink）
#   high-active = 驱动侧拉高到 VDD    → 源（source）
#   pull-up     = 读取侧上拉到 VDD    → 源（source）
#   pull-down   = 读取侧下拉到地      → 汇（sink）
# 二极管只允许 阳极(A) → 阴极(K) 导通，所以 **源侧必须是阳极侧、汇侧必须是阴极侧**。
# 与方向维度（哪一侧接阳极）是两个独立判据，只验一个不算通过（2026-12-12 第 57 号教训）。
DRIVE_ROLE = {"low-active": "sink", "high-active": "source"}
READ_ROLE = {"pull-up": "source", "pull-down": "sink"}


def _load(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def pin2net(netlist):
    m = {}
    for n in netlist["nets"]:
        for p in n["pins"]:
            m[p] = n["net"]
    return m


# ------------------------------------------------------------------ --floating
def check_floating(exempt, netlist, power_nets=POWER_NETS):
    """返回 dict(ok, n_checked, hits=[...], reason)."""
    m = pin2net(netlist)
    hits, n = [], 0
    for e in exempt:
        pins = [x.strip() for x in str(e.get("pins", "")).split(",") if x.strip()]
        for pn in pins:
            n += 1
            net = m.get(f"{e['ref']}.{pn}")
            if net is None:
                continue                      # 真悬空
            if net in power_nets:
                continue                      # 接电源/地不算「接了信号」
            hits.append({"ref": e["ref"], "pin": pn, "net": net, "why": e.get("why", "")})
    if n == 0:
        return {"ok": False, "n_checked": 0, "hits": [], "reason": "豁免表没有任何脚，检查恒真"}
    return {"ok": not hits, "n_checked": n, "hits": hits}


# ------------------------------------------------------------------ --scan
def _side_of(net, m, net_prefixes, sw_prefix="SW", depth=0):
    """网 → 它最终落在哪一侧（'ROW'/'COL'/None）。
    直接过 ROW/COL 前缀 → 即该侧；否则若是开关节点 Kxy，沿 SWxy 的另一脚再走一跳（最多 2 跳）。"""
    if net is None:
        return None
    s = next((x for x in net_prefixes if net.startswith(x)), None)
    if s:
        return s
    if depth >= 2 or not (net[:1] == "K" and net[1:].isdigit()):
        return None
    sw = sw_prefix + net[1:]
    pins_on_net = [p for p in m if p.startswith(sw + ".") and m[p] == net]
    if not pins_on_net:
        return None                      # 开关没有脚在这个网上 → 断链，不能假设连通
    for o in (m[p] for p in m if p.startswith(sw + ".") and m[p] != net):
        s = _side_of(o, m, net_prefixes, sw_prefix, depth + 1)
        if s:
            return s
    return None


def check_scan(netlist, pins_cfg, pin_k="1", pin_a="2", net_prefixes=("ROW", "COL")):
    """netlist: 网表；pins_cfg: 引脚分配表 dict，须含 _scan = {drive, read, drive_level, read_pull}。

    两个**独立**判据，只过一个不算通过（2026-12-12 第 57 号教训）：
      ① 方向：每颗二极管的阳极/阴极网必须能追到 ROW/COL 侧（追不到 → 结构断链，判不通过）
      ② 电平：由 drive_level / read_pull 推出「源侧」与「汇侧」，**源侧必须是阳极侧、汇侧必须是阴极侧**
         （二极管只允许 A→K 导通；驱动拉低 = 汇，驱动拉高 = 源，读取上拉 = 源，读取下拉 = 汇）

    历史 bug：旧版只做「阳极在驱动侧」，隐含假设「驱动侧 = 源侧」，该假设只在
    high-active + pull-down 下成立；low-active + pull-up 时驱动侧是汇、读取侧才是源，
    旧判据会把正确设计判成不通过、把读不到键的错误设计放行（ECR-003 §1.2 枚举表 4/4 登记反）。
    """
    m = pin2net(netlist)
    decl = pins_cfg.get("_scan")
    if not decl or not decl.get("drive") or not decl.get("read"):
        return {"ok": False, "n_checked": 0, "hits": [], "reason": "引脚分配表缺 _scan.drive/_scan.read 声明（24 键失效级接口，必须显式写）"}
    drive, read = decl["drive"], decl["read"]
    if drive == read:
        return {"ok": False, "n_checked": 0, "hits": [], "reason": f"_scan.drive 与 read 相同（{drive}）"}

    # ---------- 电平维度：声明完整性 + 源/汇推导 ----------
    # 取值必须是字符串：JSON 里写成数组/对象时 `in dict` 会抛 TypeError，门禁脚本崩在参数上
    # 等于没检查——所以先判类型再查白名单（判不通过，不抛）。
    problems = []
    dl, rp = decl.get("drive_level"), decl.get("read_pull")
    for key, val, table in (("drive_level", dl, DRIVE_ROLE), ("read_pull", rp, READ_ROLE)):
        if val is None or val == "":
            problems.append(f"缺 _scan.{key}（{'low-active / high-active' if key == 'drive_level' else 'pull-up / pull-down'}）"
                            f"——电平维度未声明，无法判定电流回路")
        elif not isinstance(val, str):
            problems.append(f"_scan.{key}={val!r} 不是字符串（类型 {type(val).__name__}），无法判定电平维度")
        elif val not in table:
            problems.append(f"_scan.{key}={val!r} 不在已知取值 {sorted(table)} 内")

    src_side = snk_side = None
    if not problems:
        d_role, r_role = DRIVE_ROLE[dl], READ_ROLE[rp]
        if d_role == r_role:
            problems.append(f"驱动侧 {dl}（{d_role}）与读取侧 {rp}（{r_role}）同为「{d_role}」→ 回路里没有源/汇之分，"
                            f"二极管无正向偏置通路，任何按键都读不到")
        else:
            other = "ROW" if drive == "COL" else "COL"
            src_side = drive if d_role == "source" else other
            snk_side = drive if d_role == "sink" else other

    diodes = {}
    for p in m:
        ref, _, pn = p.rpartition(".")
        if ref.startswith("D") and ref[1:].isdigit() and len(ref) == 3:
            diodes.setdefault(ref, {})[pn] = m[p]
    if not diodes:
        return {"ok": False, "n_checked": 0, "hits": [], "reason": "网表里没有 Dxx 位号，检查恒真"}

    hits, n = [], 0
    for ref in sorted(diodes):
        nk, na = diodes[ref].get(pin_k), diodes[ref].get(pin_a)
        n += 1
        if nk is None or na is None:
            hits.append({"ref": ref, "k_net": nk, "a_net": na, "kind": "struct", "why": "二极管两脚未都入网表"}); continue
        a_side = _side_of(na, m, net_prefixes)
        k_side = _side_of(nk, m, net_prefixes)
        if a_side is None or k_side is None:
            hits.append({"ref": ref, "k_net": nk, "a_net": na, "kind": "struct",
                         "why": "阳极/阴极网追溯不到 ROW/COL 侧（阳极应经 Kxy→SWxy→COL，阴极应直接在 ROW），无法判方向"}); continue
        # ---------- 判据 ②：源侧必须是阳极侧、汇侧必须是阴极侧（逐颗判，单颗接反也要抓） ----------
        if src_side is not None:
            if a_side != src_side or k_side != snk_side:
                hits.append({"ref": ref, "k_net": nk, "a_net": na, "kind": "level",
                             "why": f"实测阳极在 {a_side} 侧、阴极在 {k_side} 侧（A→K 只能 {a_side}→{k_side}）；"
                                    f"但声明 drive={drive}/{dl} + read={read}/{rp} 要求源侧={src_side}、汇侧={snk_side}"
                                    f"（需 {src_side}→{snk_side}）→ 该键按下时二极管反偏，读不到"})
    ok = (not hits) and (not problems)
    out = {"ok": ok, "n_checked": n, "hits": hits,
           "src_side": src_side, "snk_side": snk_side,
           "decl": {"drive": drive, "read": read, "drive_level": dl, "read_pull": rp}}
    if problems:
        out["reason"] = "；".join(problems)
    return out


# ------------------------------------------------------------------ selftest
def _netlist(nets):
    return {"nets": [{"net": k, "pins": v} for k, v in nets.items()]}


def selftest():
    res = []
    # ---------- --floating ----------
    ex_ok = [{"ref": "J1", "pins": "B8,A8"}, {"ref": "U2", "pins": "4"}]
    nl_ok = _netlist({"GND": ["J1.1"], "VBUS": ["J1.A4"]})
    r = check_floating(ex_ok, nl_ok); res.append(("float 正例放行", r["ok"] and r["n_checked"] == 3))
    # 真实事故：B7,B6 写悬空实际接 USB
    ex_bad = [{"ref": "J1", "pins": "B7,B6", "why": "第二对差分不用"}]
    nl_bad = _netlist({"USB_DN": ["J1.B7", "U1.19"], "USB_DP": ["J1.B6", "U1.20"]})
    r = check_floating(ex_bad, nl_bad)
    res.append(("float 抓到 B7/B6 接 USB", (not r["ok"]) and {h["pin"] for h in r["hits"]} == {"B7", "B6"}))
    # 接 GND 不算信号
    r = check_floating([{"ref": "J1", "pins": "1,2,3,4"}], _netlist({"GND": ["J1.1", "J1.2", "J1.3", "J1.4"]}))
    res.append(("float 接 GND 放行", r["ok"]))
    # 恒真：空表
    r = check_floating([{"ref": "LCD1", "pins": ""}], nl_ok)
    res.append(("float 空表判不通过", (not r["ok"]) and r["n_checked"] == 0))

    # ---------- --scan ----------
    def mk_nl(a_on_rows):
        """一颗二极管 D00：K00 网 = 开关节点（SW00.2），SW00.1 = COL0，ROW0 只经 D00 入网。
        pin1=K、pin2=A（库事实）。a_on_rows=False → 阴极在 ROW（本项目接法）。"""
        nets = {"COL0": ["SW00.1"], "K00": ["SW00.2"], "ROW0": []}
        if a_on_rows:
            nets["ROW0"] = ["D00.2"]; nets["K00"].append("D00.1")     # A 在 ROW，K 在 K 网
        else:
            nets["ROW0"] = ["D00.1"]; nets["K00"].append("D00.2")     # K 在 ROW（本项目）
        return _netlist(nets)

    def mk24(flip=()):
        """本项目真实形态：24 颗，pin1(K)→ROWn、pin2(A)→Kxy→SWxy.2、SWxy.1→COLc。
        flip 里的位号整颗接反（K 接 K 网、A 接 ROW），用于「单颗接反也要抓」。"""
        nets = {}
        for rr in range(4):
            for cc in range(6):
                ref, k = f"D{rr}{cc}", f"K{rr}{cc}"
                if ref in flip:
                    nets.setdefault(f"ROW{rr}", []).append(f"{ref}.2")
                    nets[k] = [f"{ref}.1", f"SW{rr}{cc}.2"]
                else:
                    nets.setdefault(f"ROW{rr}", []).append(f"{ref}.1")
                    nets[k] = [f"{ref}.2", f"SW{rr}{cc}.2"]
                nets.setdefault(f"COL{cc}", []).append(f"SW{rr}{cc}.1")
        return _netlist(nets)

    def cfg(drive, read, dl, rp):
        return {"_scan": {"drive": drive, "read": read, "drive_level": dl, "read_pull": rp}}

    nl24 = mk24()
    # --- 判据 ①：方向（结构）---
    r = check_scan(mk_nl(False), cfg("COL", "ROW", "high-active", "pull-down"))
    res.append(("方向+电平 双过（本项目接法 + high/pull-down）", r["ok"] and r["n_checked"] == 1))
    r = check_scan(mk_nl(False), cfg("COL", "ROW", "low-active", "pull-up"))
    res.append(("方向过但电平不过 → 判不通过（旧版会误放行）", (not r["ok"]) and len(r["hits"]) == 1))
    # 开关断链：K00 网上没有 SW00 → 阳极追溯不到驱动侧
    r = check_scan(_netlist({"ROW0": ["D00.1"], "K00": ["D00.2"], "COL0": ["SW00.1"]}),
                   cfg("COL", "ROW", "high-active", "pull-down"))
    res.append(("scan 开关断链被抓", (not r["ok"]) and len(r["hits"]) == 1 and r["hits"][0]["kind"] == "struct"))
    # --- 判据 ②：电平四组（复核指令指定；硬件固定为 阳极 COL / 阴极 ROW）---
    four = [
        ("COL", "ROW", "low-active",  "pull-up",   False, "组1 COL/低/上拉 失败（当前错误声明）"),
        ("COL", "ROW", "high-active", "pull-down", True,  "组2 COL/高/下拉 通过"),
        ("ROW", "COL", "low-active",  "pull-up",   True,  "组3 ROW/低/上拉 通过（A1 目标）"),
        ("ROW", "COL", "high-active", "pull-down", False, "组4 ROW/高/下拉 失败"),
    ]
    for drive, read, dl, rp, want_ok, name in four:
        r = check_scan(nl24, cfg(drive, read, dl, rp))
        res.append((name, r["ok"] == want_ok and r["n_checked"] == 24
                    and (len(r["hits"]) == 0 if want_ok else len(r["hits"]) == 24)))
    # 同源同汇：驱动与读取同为源或同为汇 → 声明级不通过（reason），不是 24 条 hits
    for dl, rp in (("low-active", "pull-down"), ("high-active", "pull-up")):
        r = check_scan(nl24, cfg("COL", "ROW", dl, rp))
        res.append((f"同源同汇 {dl}+{rp} 声明级判不通过",
                    (not r["ok"]) and not r["hits"] and "没有源/汇之分" in r.get("reason", "")))
    # --- 遗漏字段 / 非法取值 / 非法类型 ---
    r = check_scan(nl24, {"_scan": {"drive": "COL", "read": "ROW", "read_pull": "pull-up"}})
    res.append(("遗漏 _scan.drive_level 判不通过", (not r["ok"]) and "drive_level" in r.get("reason", "") and not r["hits"]))
    r = check_scan(nl24, {"_scan": {"drive": "COL", "read": "ROW", "drive_level": "low-active"}})
    res.append(("遗漏 _scan.read_pull 判不通过", (not r["ok"]) and "read_pull" in r.get("reason", "") and not r["hits"]))
    r = check_scan(nl24, {"_scan": {"drive": "COL", "read": "ROW", "drive_level": "LOW", "read_pull": "pull-up"}})
    res.append(("drive_level 取值非法判不通过", (not r["ok"]) and "不在已知取值" in r.get("reason", "")))
    r = check_scan(nl24, {"_scan": {"drive": "COL", "read": "ROW", "drive_level": "low-active", "read_pull": "float"}})
    res.append(("read_pull 取值非法判不通过", (not r["ok"]) and "不在已知取值" in r.get("reason", "")))
    # 非法类型：JSON 里写成数组/对象 → 不能抛 TypeError 崩掉门禁，必须判不通过
    for bad_v, tag in (([ "low-active" ], "数组"), ({"x": 1}, "对象")):
        r = check_scan(nl24, {"_scan": {"drive": "COL", "read": "ROW", "drive_level": bad_v, "read_pull": "pull-up"}})
        res.append((f"drive_level 类型非法（{tag}）判不通过且不抛",
                    (not r["ok"]) and "不是字符串" in r.get("reason", "")))
    # 空串等价于没写
    r = check_scan(nl24, {"_scan": {"drive": "COL", "read": "ROW", "drive_level": "", "read_pull": "pull-up"}})
    res.append(("drive_level 空串判不通过", (not r["ok"]) and "缺 _scan.drive_level" in r.get("reason", "")))
    # --- 单颗接反：必须精确抓到那一颗，不能只做全量判定 ---
    r = check_scan(mk24(flip=("D05",)), cfg("ROW", "COL", "low-active", "pull-up"))
    res.append(("单颗 D05 接反 → 精确抓 1 条且 ref=D05",
                (not r["ok"]) and [h["ref"] for h in r["hits"]] == ["D05"] and r["hits"][0]["kind"] == "level"))
    r = check_scan(mk24(flip=("D05", "D30")), cfg("ROW", "COL", "low-active", "pull-up"))
    res.append(("两颗接反 → 精确抓 2 条", [h["ref"] for h in r["hits"]] == ["D05", "D30"]))
    # 硬件整板翻二极管（A 在 ROW）→ 只有 high-active+pull-down 的 ROW 驱动才成立
    r = check_scan(mk24(), cfg("COL", "ROW", "high-active", "pull-down"))
    res.append(("硬件不翻 + COL/高/下拉 放行（对照组）", r["ok"]))
    nets_flipped = {}
    for rr in range(4):
        for cc in range(6):
            nets_flipped.setdefault(f"ROW{rr}", []).append(f"D{rr}{cc}.2")
            nets_flipped[f"K{rr}{cc}"] = [f"D{rr}{cc}.1", f"SW{rr}{cc}.2"]
            nets_flipped.setdefault(f"COL{cc}", []).append(f"SW{rr}{cc}.1")
    r = check_scan(_netlist(nets_flipped), cfg("COL", "ROW", "low-active", "pull-up"))
    res.append(("整板翻二极管 + COL/低/上拉 放行（A2 路线自洽）", r["ok"] and r["n_checked"] == 24))
    # --- 防恒真 ---
    r = check_scan(mk_nl(False), {"U1": {"IO1": "ROW0"}})
    res.append(("scan 缺 _scan 声明判不通过", (not r["ok"]) and r["n_checked"] == 0))
    r = check_scan(_netlist({"ROW0": ["U1.3"], "COL0": ["U1.4"], "K00": ["SW00.2"]}),
                   cfg("COL", "ROW", "high-active", "pull-down"))
    res.append(("scan 无 Dxx 判不通过", (not r["ok"]) and r["n_checked"] == 0))
    r = check_scan(nl24, cfg("COL", "COL", "low-active", "pull-up"))
    res.append(("drive==read 判不通过", (not r["ok"]) and "相同" in r.get("reason", "")))

    # ---------- main() 层（纯函数用例测不到 main 里的调用，见 SKILL.md 脚本自测纪律）----------
    import tempfile, os, io, contextlib
    def _run_main(argv):
        """跑 main() 并吞掉它的打印，只取退出码。

        异常收敛成 -1（不是 0，也不是崩溃）：参数校验被破坏时 main 会抛，
        这时用例应判红而不是让整个 selftest 崩溃——否则表现为假「漏网」。
        收敛成 0 会让「main 抛异常」被当成通过，所以这一行本身有变异守着（M14）。
        """
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                rc = main(argv)
        except Exception:
            return -1
        return rc
    def _run_main_files(nets_obj, pins_obj, extra=()):
        with tempfile.TemporaryDirectory() as td:
            pn = os.path.join(td, "n.json"); pp = os.path.join(td, "p.json")
            Path(pn).write_text(json.dumps(nets_obj, ensure_ascii=False), encoding="utf-8")
            Path(pp).write_text(json.dumps(pins_obj, ensure_ascii=False), encoding="utf-8")
            return _run_main(["--netlist", pn, "--pins", pp, "--scan", *extra])
    res.append(("main 正确声明 → 退出码 0", _run_main_files(nl24, cfg("ROW", "COL", "low-active", "pull-up")) == 0))
    res.append(("main 错误声明 → 退出码 1", _run_main_files(nl24, cfg("COL", "ROW", "low-active", "pull-up")) == 1))
    res.append(("main 遗漏 drive_level → 退出码 1",
                _run_main_files(nl24, {"_scan": {"drive": "ROW", "read": "COL", "read_pull": "pull-up"}}) == 1))
    # 参数错误必须先于读盘：网表路径不存在也该返回 2，而不是抛 FileNotFoundError
    res.append(("main --scan 缺 --pins → 退出码 2（不读盘）", _run_main(["--netlist", "不存在的路径.json", "--scan"]) == 2))
    res.append(("main 未指定任何检查项 → 退出码 2", _run_main(["--netlist", "不存在的路径.json"]) == 2))
    # 读盘/解析失败必须是 2，不能是 1（1 的语义是「设计有问题」，混淆会让门禁误判）
    res.append(("main 网表读不到 → 退出码 2（不是 1）",
                _run_main(["--netlist", "不存在的路径.json", "--pins", "也不存在.json", "--scan"]) == 2))
    with tempfile.TemporaryDirectory() as td:
        bad_json = os.path.join(td, "bad.json")
        Path(bad_json).write_text("{不是合法 JSON", encoding="utf-8")
        res.append(("main 网表 JSON 解析失败 → 退出码 2", _run_main(["--netlist", bad_json, "--pins", bad_json, "--scan"]) == 2))
        # 结构错误（合法 JSON 但不是网表结构）也必须 2，不能抛
        arr = os.path.join(td, "arr.json")
        Path(arr).write_text("[1,2,3]", encoding="utf-8")
        res.append(("main 网表结构错误（数组）→ 退出码 2", _run_main(["--netlist", arr, "--pins", arr, "--scan"]) == 2))
        # --json-out 写到不存在的目录 → 2，且不能被当成「检查通过」
        pn = os.path.join(td, "n.json"); pp = os.path.join(td, "p.json")
        Path(pn).write_text(json.dumps(nl24, ensure_ascii=False), encoding="utf-8")
        Path(pp).write_text(json.dumps(cfg("ROW", "COL", "low-active", "pull-up"), ensure_ascii=False), encoding="utf-8")
        res.append(("main --json-out 目录不存在 → 退出码 2",
                    _run_main(["--netlist", pn, "--pins", pp, "--scan",
                               "--json-out", os.path.join(td, "不存在", "o.json")]) == 2))
    with tempfile.TemporaryDirectory() as td:
        pn = os.path.join(td, "n.json"); pp = os.path.join(td, "p.json"); jo = os.path.join(td, "o.json")
        Path(pn).write_text(json.dumps(nl24, ensure_ascii=False), encoding="utf-8")
        Path(pp).write_text(json.dumps(cfg("COL", "ROW", "low-active", "pull-up"), ensure_ascii=False), encoding="utf-8")
        rc = _run_main(["--netlist", pn, "--pins", pp, "--scan", "--json-out", jo])
        rep = json.loads(Path(jo).read_text(encoding="utf-8"))
    res.append(("main --json-out 落盘且 ok=false / 24 条 hits",
                rc == 1 and rep["ok"] is False and len(rep["reports"]["scan"]["hits"]) == 24))
    # 守住 _run_main 自身：main 抛异常必须记 -1。若有人把 -1 改成 0，
    # 所有 main 层用例都会在 main 崩溃时「蒙混过关」——这条是那层保护的元测试。
    _real_main = main
    globals()["main"] = lambda argv: (_ for _ in ()).throw(RuntimeError("模拟 main 崩溃"))
    try:
        res.append(("_run_main 遇 main 异常记 -1（不记 0）", _run_main(["--netlist", "x", "--scan"]) == -1))
    finally:
        globals()["main"] = _real_main

    n_ok = sum(1 for _, ok in res if ok)
    for name, ok in res:
        print(("  ✅ " if ok else "  ❌ ") + name)
    print(f"selftest {n_ok}/{len(res)}")
    return n_ok == len(res)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--netlist"); ap.add_argument("--floating"); ap.add_argument("--pins"); ap.add_argument("--scan", action="store_true")
    ap.add_argument("--selftest", action="store_true"); ap.add_argument("--json-out")
    ns = ap.parse_args(argv)
    if ns.selftest:
        return 0 if selftest() else 1
    if not ns.netlist:
        print("需要 --netlist", file=sys.stderr); return 2
    # 参数组合先于读盘校验：--scan 缺 --pins / 未指定任何检查项，都该是「调用错误」而非抛异常
    if ns.scan and not ns.pins:
        print("--scan 需要 --pins", file=sys.stderr); return 2
    if not ns.floating and not ns.scan:
        print("至少指定 --floating 或 --scan", file=sys.stderr); return 2
    # 读盘/解析失败必须是 2（调用/解析错误），不能让它抛出去变成退出码 1 ——
    # 1 的语义是「检查发现问题」，混淆会让门禁把「文件没读到」误判成「设计有问题」。
    try:
        nl = _load(ns.netlist)
        floating_cfg = _load(ns.floating) if ns.floating else None
        pins_cfg = _load(ns.pins) if ns.scan else None
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"读取输入失败（{type(e).__name__}: {e}）", file=sys.stderr); return 2
    # 结构错误（网表是数组、缺 nets、nets 不是列表…）同样是「输入不可用」，返回 2
    try:
        reports = {}
        if ns.floating:
            reports["floating"] = check_floating(floating_cfg, nl)
        if ns.scan:
            reports["scan"] = check_scan(nl, pins_cfg)
    except (KeyError, TypeError, AttributeError) as e:
        print(f"输入结构不符合约定（{type(e).__name__}: {e}）", file=sys.stderr); return 2
    bad = 0
    for k, r in reports.items():
        tag = "PASS" if r["ok"] else "FAIL"
        print(f"[{tag}] {k}: 检查 {r['n_checked']} 项" + (f"  原因: {r['reason']}" if r.get("reason") else ""))
        for h in r["hits"]:
            print("   ❌", json.dumps(h, ensure_ascii=False)); bad += 1
        if r.get("reason") and not r["ok"]:
            bad += 1
    if ns.json_out:
        try:
            Path(ns.json_out).write_text(json.dumps({"ok": all(r["ok"] for r in reports.values()), "reports": reports}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        except OSError as e:
            print(f"报告写入失败（{type(e).__name__}: {e}）", file=sys.stderr); return 2
    return 0 if all(r["ok"] for r in reports.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
