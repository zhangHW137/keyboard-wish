#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""评审门执行器：按 data/gates.json 逐项检查，产出评审记录。门未过，退出码非 0。

为什么需要它（2026-12-08）：
  Skill 里有 40 多个检查脚本，但「什么时候跑哪些、跑完算不算过门」没有定义，
  于是 Agent 可以带着问题进下一阶段。实例：R2/R3 料号放错（10kΩ 当 1kΩ），
  网表自检、几何校验、原理图 DRC、PCB 布局断言、真 DRC 全部通过，
  直到导出 BOM 对照计划才发现——因为「BOM 对照」不在任何一道门里。
  **第二层**：对照计划抓到料号放错后，准备改回 1kΩ——升版前查乐鑫设计指南才发现
  「计划值 1kΩ」本身也是错的（应为 22/33Ω）。交叉核对抓不到「计划本身错」，
  所以 G2 另有「计划每颗料有无选型依据」（G2-06），与 G3 的「板 ↔ 计划」分开。
  硬件工程师靠评审门防止这种事；本脚本把评审门做成可执行、可留档的形式。

检查项类型（data/gates.json）：
  cmd     跑一条命令，看退出码。0 通过，非 0 失败。
  assert  对一个 JSON 证据文件做字段断言：{"file": 路径, "equals": {"real_violations": 0}, "max": {...}, "min": {...}, "empty_list": [...]}
          不依赖 EDA 会话，适合复核别人（或过去）留下的证据。
  manual  人工项（看渲染图、试插实物、核库存）。默认「未验证」。
          用 --accept-unverified "理由" 显式放行并留痕；不能静默变成通过。

结果四态：pass / fail / unverified / skipped。
退出码：0 门通过；1 有失败项；2 有未验证项（未显式放行）或清单本身有问题。

用法：
  python gate_check.py --gate G3 --project examples/keyboard [--out 评审记录.md] [--json 记录.json]
  python gate_check.py --list                                  # 列出所有门
  python gate_check.py --gate G3 --accept-unverified "已看过渲染图"  # 放行人工项
  python gate_check.py --selftest
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shlex
import subprocess
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
DEFAULT_GATES = SKILL / "data" / "gates.json"


class GateError(RuntimeError):
    """清单或输入有问题。"""


def _resolve(path: str, project: Path, skill: Path) -> Path:
    """清单里的路径：以 skill:// 开头相对 Skill 根；以 project:// 开头相对工程目录；否则相对工程目录。"""
    p = path.strip()
    if p.startswith("skill://"):
        return skill / p[len("skill://"):]
    if p.startswith("project://"):
        return project / p[len("project://"):]
    return project / p


def _subst(s: str, project: Path, skill: Path) -> str:
    """命令里的 {project} {skill} 占位符替换成绝对路径（加引号，防中文与空格路径被拆开）。

    路径统一用正斜杠：shlex.split(posix=True) 会把 Windows 的反斜杠当转义符吃掉
    （2026-12-08 实测：`D:\\dianzi\\嘉立创大赛\\...` 被拆成 `D:dianzi嘉立创大赛...`，
    门禁报「文件不存在」——失败原因在执行器而不在设计，最容易误判）。"""
    p = str(project).replace("\\", "/")
    k = str(skill).replace("\\", "/")
    return s.replace("{project}", '"' + p + '"').replace("{skill}", '"' + k + '"')


def run_cmd(spec: dict, project: Path, skill: Path, cwd: Path) -> dict:
    cmd = _subst(spec["cmd"], project, skill)
    # 清单里的 python 指「当前解释器」，保证用的是同一套环境
    tokens = shlex.split(cmd, posix=True)
    if tokens and tokens[0] in ("python", "python3", "py"):
        tokens[0] = sys.executable
    try:
        r = subprocess.run(tokens, cwd=str(cwd), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=spec.get("timeout", 900))
    except FileNotFoundError as e:
        return {"result": "fail", "detail": f"命令不存在: {e}"}
    except subprocess.TimeoutExpired:
        return {"result": "fail", "detail": f"超时 {spec.get('timeout', 900)}s"}
    tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()[-6:]
    ok = (r.returncode == 0)
    # 退出码 2 = 脚本自己声明「输入错误」（文件没生成/坏 JSON），与「设计不通过」1 分开记（library-rules §18）。
    # 门禁结论一样是不通过——不能因为读回文件没生成就放行——但评审记录里要能分清是哪类问题。
    result = "pass" if ok else ("input_error" if r.returncode == 2 else "fail")
    return {"result": result, "exit": r.returncode,
            "detail": "\n".join(l for l in tail if l.strip())}


def _get(obj, dotted: str):
    """按 a.b.c 取嵌套字段；列表下标用数字。取不到返回 (False, None)。"""
    cur = obj
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return False, None
    return True, cur


def run_assert(spec: dict, project: Path, skill: Path) -> dict:
    f = _resolve(spec["file"], project, skill)
    if not f.is_file():
        return {"result": "fail", "detail": f"证据文件不存在: {f}"}
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except ValueError as e:
        return {"result": "fail", "detail": f"证据文件不是合法 JSON: {e}"}
    problems, notes = [], []
    for key, want in (spec.get("equals") or {}).items():
        ok, got = _get(data, key)
        if not ok:
            problems.append(f"缺字段 {key}（应 = {want}）")
        elif got != want and str(got) != str(want):
            problems.append(f"{key} = {got!r}，应 = {want!r}")
        else:
            notes.append(f"{key} = {got}")
    for key, lim in (spec.get("max") or {}).items():
        ok, got = _get(data, key)
        if not ok or not isinstance(got, (int, float)) or got > lim:
            problems.append(f"{key} = {got!r}，应 ≤ {lim}")
        else:
            notes.append(f"{key} = {got} ≤ {lim}")
    for key, lim in (spec.get("min") or {}).items():
        ok, got = _get(data, key)
        if not ok or not isinstance(got, (int, float)) or got < lim:
            problems.append(f"{key} = {got!r}，应 ≥ {lim}")
        else:
            notes.append(f"{key} = {got} ≥ {lim}")
    for key in (spec.get("empty_list") or []):
        ok, got = _get(data, key)
        if not ok or not isinstance(got, list):
            problems.append(f"{key} 不是列表或不存在: {got!r}")
        elif got:
            problems.append(f"{key} 应为空，实际 {len(got)} 项: {str(got[:3])[:160]}")
        else:
            notes.append(f"{key} = []")
    if problems:
        return {"result": "fail", "detail": "; ".join(problems)}
    return {"result": "pass", "detail": "; ".join(notes) or "字段存在且相符", "file": str(f)}


def check_gate(gate: dict, project: Path, skill: Path, accept_unverified: str | None = None,
               skip_pattern: str | None = None) -> dict:
    """执行一道门。返回 {gate, title, results:[{id, title, type, result, detail}], summary}。"""
    results = []
    for i, item in enumerate(gate.get("items") or [], 1):
        iid = item.get("id") or f"{gate['gate']}-{i:02d}"
        typ = item.get("type")
        rec = {"id": iid, "title": item.get("title", ""), "type": typ, "result": "skipped", "detail": ""}
        if skip_pattern and re.search(skip_pattern, iid):
            rec["detail"] = "--skip 匹配"; results.append(rec); continue
        if typ == "cmd":
            rec.update(run_cmd(item, project, skill, cwd=project))
        elif typ == "assert":
            rec.update(run_assert(item, project, skill))
        elif typ == "manual":
            rec["detail"] = item.get("how", "人工确认")
            if accept_unverified:
                rec["result"] = "pass"; rec["detail"] += f"｜人工放行：{accept_unverified}"
            else:
                rec["result"] = "unverified"
        else:
            rec["result"] = "fail"; rec["detail"] = f"未知检查项类型 {typ!r}"
        results.append(rec)

    if not (gate.get("items") or []):
        # 空清单不能算通过：没有任何检查的门是恒真门
        results = [{"id": f"{gate['gate']}-00", "title": "门禁清单为空", "type": "none",
                    "result": "fail", "detail": "这道门没有任何检查项，不能判通过"}]
        return {"gate": gate["gate"], "title": gate.get("title", ""), "stage": gate.get("stage", ""),
                "results": results, "verdict": "不通过",
                "summary": {"pass": 0, "fail": 1, "input_error": 0, "unverified": 0, "skipped": 0}}

    n = {k: sum(1 for r in results if r["result"] == k) for k in ("pass", "fail", "input_error", "unverified", "skipped")}
    if n["fail"] or n["input_error"]:
        verdict = "不通过"
    elif n["unverified"]:
        verdict = "待人工确认"
    elif n["pass"] == 0:
        # 没有任何一项真正通过（全被跳过）→ 不能算门通过
        verdict = "未执行"
    else:
        verdict = "通过"
    return {"gate": gate["gate"], "title": gate.get("title", ""), "stage": gate.get("stage", ""),
            "results": results, "summary": n, "verdict": verdict}


def exit_code(report: dict) -> int:
    s = report["summary"]
    if s["fail"] or s.get("input_error", 0):
        return 1
    if s["unverified"]:
        return 2
    if s["pass"] == 0:
        return 2
    return 0


MARK = {"pass": "通过", "fail": "失败", "input_error": "输入错误", "unverified": "未验证", "skipped": "跳过"}


def render_markdown(report: dict, project: Path, doc_no: str) -> str:
    g, s = report["gate"], report["summary"]
    today = datetime.now().strftime("%Y-%m-%d %H:%M")
    L = []
    L.append(f"# {g} {report['title']} · 评审记录")
    L.append("")
    L.append("| 文档编号 | 版本 | 日期 | 状态 | 编制 | 审核 |")
    L.append("|---|---|---|---|---|---|")
    L.append(f"| {doc_no} | v1 | {today} | {'评审中' if report['verdict'] != '通过' else '待批准'} | "
             f"Agent（gate_check.py） | 待用户确认 |")
    L.append("")
    L.append(f"**结论：{report['verdict']}**　通过 {s['pass']} / 失败 {s['fail']} / 输入错误 {s.get('input_error', 0)} / "
             f"未验证 {s['unverified']} / 跳过 {s['skipped']}")
    L.append("")
    L.append("| 检查项 | 内容 | 类型 | 结果 | 依据 |")
    L.append("|---|---|---|---|---|")
    for r in report["results"]:
        detail = (r.get("detail") or "").replace("\n", "；").replace("|", "／")
        if len(detail) > 260:
            detail = detail[:260] + "…"
        L.append(f"| {r['id']} | {r['title']} | {r['type']} | {MARK[r['result']]} | {detail} |")
    L.append("")
    L.append("## 修订记录")
    L.append("")
    L.append("| 版本 | 日期 | 修订人 | 内容 |")
    L.append("|---|---|---|---|")
    L.append(f"| v1 | {today} | Agent | 首次执行 gate_check.py，工程目录 `{project}` |")
    L.append("")
    L.append("> 人工项由用户确认后用 `--accept-unverified \"理由\"` 放行；放行理由写入「依据」列。")
    return "\n".join(L)


def load_gates(path: Path = DEFAULT_GATES) -> list:
    if not path.is_file():
        raise GateError(f"门禁清单不存在: {path}")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise GateError(f"门禁清单不是合法 JSON: {e}") from e
    gates = doc.get("gates") if isinstance(doc, dict) else doc
    if not isinstance(gates, list) or not gates:
        raise GateError("门禁清单里没有 gates 数组")
    ids = [g.get("gate") for g in gates]
    if len(set(ids)) != len(ids):
        raise GateError(f"门编号重复: {ids}")
    return gates


# ---------------------------------------------------------------- selftest
def selftest() -> int:
    import tempfile
    print("gate_check 变异测试：")
    res = []

    def case(label, ok):
        print(f"  {'✓' if ok else '✗'} {label}")
        res.append(ok)

    with tempfile.TemporaryDirectory() as td:
        proj = Path(td); skill = Path(td) / "skill"; skill.mkdir()
        ev = proj / "ev"; ev.mkdir()
        (ev / "good.json").write_text(json.dumps({"real_violations": 0, "n_no_connection": 0, "bad": []}), encoding="utf-8")
        (ev / "bad.json").write_text(json.dumps({"real_violations": 3, "n_no_connection": 0, "bad": ["x"]}), encoding="utf-8")
        (ev / "nokey.json").write_text(json.dumps({"other": 1}), encoding="utf-8")
        (ev / "broken.json").write_text("{not json", encoding="utf-8")

        def g(items):
            return {"gate": "GX", "title": "测试门", "items": items}

        # baseline: 全过
        r = check_gate(g([{"id": "a", "type": "cmd", "title": "必过命令", "cmd": "python -c \"import sys; sys.exit(0)\""},
                          {"id": "b", "type": "assert", "title": "证据相符", "file": "ev/good.json",
                           "equals": {"real_violations": 0}, "empty_list": ["bad"]}]), proj, skill)
        case("baseline 全过 → 退出码 0", r["verdict"] == "通过" and exit_code(r) == 0)
        # 命令失败
        r = check_gate(g([{"id": "a", "type": "cmd", "title": "必败命令", "cmd": "python -c \"import sys; sys.exit(1)\""}]), proj, skill)
        case("命令退出码 1 → 失败，退出码 1", r["verdict"] == "不通过" and exit_code(r) == 1)
        # 命令退出码 2 = 脚本声明输入错误：与「设计失败」分开计数，但门同样不通过（2026-12-09 G3-12 事故）
        r = check_gate(g([{"id": "a", "type": "cmd", "title": "输入错误命令", "cmd": "python -c \"import sys; sys.exit(2)\""},
                          {"id": "b", "type": "cmd", "title": "必败命令", "cmd": "python -c \"import sys; sys.exit(1)\""}]), proj, skill)
        case("命令退出码 2 → 记「输入错误」且与「失败」分开计数；门仍不通过、退出码 1",
             r["results"][0]["result"] == "input_error" and r["results"][1]["result"] == "fail"
             and r["summary"]["input_error"] == 1 and r["summary"]["fail"] == 1
             and r["verdict"] == "不通过" and exit_code(r) == 1
             and MARK["input_error"] == "输入错误")
        # 只有输入错误、没有失败项：也不能放行（不能因为读回文件没生成就判门通过）
        r = check_gate(g([{"id": "a", "type": "cmd", "title": "输入错误命令", "cmd": "python -c \"import sys; sys.exit(2)\""}]), proj, skill)
        case("只有输入错误 → 门不通过，退出码 1", r["verdict"] == "不通过" and exit_code(r) == 1 and r["summary"]["fail"] == 0)
        # 旧评审记录（summary 无 input_error 键）仍能算退出码
        case("旧记录无 input_error 键 → exit_code 不崩", exit_code({"summary": {"pass": 1, "fail": 0, "unverified": 0, "skipped": 0}}) == 0)
        # 证据不符
        r = check_gate(g([{"id": "b", "type": "assert", "title": "证据不符", "file": "ev/bad.json",
                           "equals": {"real_violations": 0}, "empty_list": ["bad"]}]), proj, skill)
        case("证据字段不符 → 失败", r["verdict"] == "不通过" and r["results"][0]["result"] == "fail")
        # 证据缺字段（恒真防线：不能因为「读不到」而通过）
        r = check_gate(g([{"id": "b", "type": "assert", "title": "缺字段", "file": "ev/nokey.json", "equals": {"real_violations": 0}}]), proj, skill)
        case("证据缺字段 → 失败（不恒真）", r["results"][0]["result"] == "fail")
        # 证据文件缺失
        r = check_gate(g([{"id": "b", "type": "assert", "title": "文件缺失", "file": "ev/none.json", "equals": {"a": 1}}]), proj, skill)
        case("证据文件缺失 → 失败", r["results"][0]["result"] == "fail")
        # 证据不是 JSON
        r = check_gate(g([{"id": "b", "type": "assert", "title": "坏 JSON", "file": "ev/broken.json", "equals": {"a": 1}}]), proj, skill)
        case("证据不是 JSON → 失败", r["results"][0]["result"] == "fail")
        # manual 默认未验证 → 退出码 2（不能静默通过）
        r = check_gate(g([{"id": "m", "type": "manual", "title": "看图"}]), proj, skill)
        case("人工项默认未验证 → 退出码 2", r["verdict"] == "待人工确认" and exit_code(r) == 2)
        r = check_gate(g([{"id": "m", "type": "manual", "title": "看图"}]), proj, skill, accept_unverified="已看")
        case("人工项显式放行 → 通过且留痕", r["verdict"] == "通过" and "已看" in r["results"][0]["detail"])
        # 失败优先于未验证
        r = check_gate(g([{"id": "m", "type": "manual", "title": "看图"},
                          {"id": "a", "type": "cmd", "title": "必败", "cmd": "python -c \"import sys; sys.exit(3)\""}]), proj, skill)
        case("有失败项时结论为不通过（不被未验证掩盖）", r["verdict"] == "不通过" and exit_code(r) == 1)
        # 命令不存在
        r = check_gate(g([{"id": "a", "type": "cmd", "title": "不存在", "cmd": "definitely_not_a_cmd_xyz --flag"}]), proj, skill)
        case("命令不存在 → 失败", r["results"][0]["result"] == "fail")
        # 未知类型
        r = check_gate(g([{"id": "u", "type": "magic", "title": "未知"}]), proj, skill)
        case("未知检查类型 → 失败", r["results"][0]["result"] == "fail")
        # 空 items → 不算通过
        r = check_gate(g([]), proj, skill)
        case("空清单 → 判不通过（防空门恒真）", r["verdict"] == "不通过" and exit_code(r) == 1)
        # 全部被 --skip → 没有任何一项真检查过，不能算通过
        r = check_gate(g([{"id": "a", "type": "cmd", "title": "x", "cmd": "python -c \"import sys; sys.exit(0)\""}]), proj, skill, skip_pattern="a")
        case("全部检查项被跳过 → 不判通过，退出码 2", r["verdict"] == "未执行" and exit_code(r) == 2)
        # 真实清单可加载、结构合法
        try:
            gates = load_gates()
            ok = bool(gates) and all(g.get("gate") and g.get("items") for g in gates)
            case(f"真实清单 data/gates.json 可加载（{len(gates)} 道门）", ok)
        except GateError as e:
            case(f"真实清单加载失败: {e}", False)
    n = sum(res)
    print(f"\n{n}/{len(res)} 通过")
    return 0 if n == len(res) else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="评审门执行器")
    ap.add_argument("--gate", help="门编号，如 G3")
    ap.add_argument("--project", help="工程目录（examples/<项目>）")
    ap.add_argument("--out", help="评审记录 Markdown 输出")
    ap.add_argument("--json", help="评审记录 JSON 输出")
    ap.add_argument("--list", action="store_true", help="列出所有门")
    ap.add_argument("--accept-unverified", default=None, metavar="理由", help="放行全部人工项，理由写入记录")
    ap.add_argument("--skip", default=None, metavar="正则", help="跳过匹配的检查项编号（记为 skipped，不计通过）")
    ap.add_argument("--gates-file", default=None)
    ap.add_argument("--selftest", action="store_true")
    ns = ap.parse_args(argv)
    if ns.selftest:
        return selftest()
    try:
        gates = load_gates(Path(ns.gates_file) if ns.gates_file else DEFAULT_GATES)
    except GateError as e:
        print(str(e), file=sys.stderr); return 2
    if ns.list:
        for g in gates:
            print(f"{g['gate']:4s} {g.get('stage',''):4s} {g.get('title','')}  （{len(g.get('items') or [])} 项）")
        return 0
    if not ns.gate or not ns.project:
        ap.print_usage(); return 2
    gate = next((g for g in gates if g["gate"] == ns.gate.upper()), None)
    if not gate:
        print(f"没有门 {ns.gate}，可用: {[g['gate'] for g in gates]}", file=sys.stderr); return 2
    project = Path(ns.project).resolve()
    if not project.is_dir():
        print(f"工程目录不存在: {project}", file=sys.stderr); return 2
    report = check_gate(gate, project, SKILL, accept_unverified=ns.accept_unverified, skip_pattern=ns.skip)
    report["project"] = str(project)
    doc_no = f"REV-{ns.gate.upper()}-{datetime.now().strftime('%Y%m%d-%H%M')}"
    md = render_markdown(report, project, doc_no)
    if ns.out:
        Path(ns.out).parent.mkdir(parents=True, exist_ok=True)
        Path(ns.out).write_text(md, encoding="utf-8", newline="\n")
    if ns.json:
        Path(ns.json).parent.mkdir(parents=True, exist_ok=True)
        Path(ns.json).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    print(md)
    print(f"\n{'已写入 ' + ns.out if ns.out else ''}{'  ' + ns.json if ns.json else ''}")
    return exit_code(report)


if __name__ == "__main__":
    sys.exit(main())
