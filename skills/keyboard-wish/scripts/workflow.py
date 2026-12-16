"""键盘工程入口。只读正式工程，生成物写到新目录或临时目录。"""
from __future__ import annotations

import argparse
import csv
from collections import Counter
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import eda_cli
import gate_check

HERE = Path(__file__).resolve().parent
DEFAULT = Path("examples/keyboard")


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path, data):
    with path.open("x", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def preflight():
    cli = eda_cli.find_cli(os.getenv("LCEDA_PRO"))
    info = eda_cli.run(cli, "doctor")["value"]
    if not isinstance(info, dict):
        raise ValueError("无法解析 EDA 连接状态")
    if info.get("connected") is not True or info.get("versionMatch") is not True:
        raise ValueError(f"EDA connected={info.get('connected')}，versionMatch={info.get('versionMatch')}")
    sessions = eda_cli.run(cli, "session", "list")["value"]
    if isinstance(sessions, dict):
        sessions = sessions["sessions"]
    if not isinstance(sessions, list):
        raise ValueError("无法解析会话列表")
    live = [s for s in sessions if s["status"] != "closed"]
    users = [s["sessionId"] for s in live if s["origin"] == "user"]
    return {"connected": True, "versionMatch": True, "unclosed": len(live),
            "protected_user_sessions": users}


def run_steps(commands, out, stop=True):
    results = []
    for cmd in commands:
        print("运行", Path(cmd[1]).name, flush=True)
        try:
            p = subprocess.run(cmd, capture_output=True, encoding="utf-8",
                               errors="replace", cwd=out, timeout=180)
            rc, log = p.returncode, p.stdout + p.stderr
        except (OSError, subprocess.TimeoutExpired) as exc:
            rc, log = 2, str(exc)
        results.append({"argv": list(map(str, cmd)), "exit": rc, "log": log})
        print(log.strip()[-850:] if rc else "通过")
        if rc and stop:
            break
    save(out / "steps.json", results)
    return 0 if results and all(r["exit"] == 0 for r in results) else 1


def py(name, *args):
    return [sys.executable, HERE / (name + ".py"), *args]


def selftest(out):
    names = ("eda_cli gate_check smt_stock mx5pin_check sch_pages create_sch_page "
             "rebuild_sch read_sch wire_sch decorate_sch verify_sch sch_drc "
             "render_sch attr_text_offsets zone_layout export_fab").split()
    commands = [py(name, "--selftest") for name in names]
    commands += [py("decorate_sch", "--selftest2"), py("test_workflow"),
                 ["node", HERE / "js/create_sch_page_selftest.js"]]
    return run_steps(commands, out, stop=False)


def pairs(doc):
    return Counter((n["net"], pin) for n in doc["nets"] for pin in n["pins"])


def pages(project, out):
    net = project / "网表_P1_v2.json"
    placements = [project / "放置清单_P1_v2.json", project / "放置清单_P2.json"]
    source = read(net)
    for page, path in zip(("P1", "P2"), placements):
        doc = read(path)
        if doc["pageName"] != page or any(doc[k] != source[k] for k in ("projectId", "schematicName")):
            raise ValueError(f"页名或工程身份不符 {path}")
    cmds = [
        py("check_netlist", net, "--geometry", project / "符号几何_全.json",
           "--allow-float-from", project / "悬空豁免_P1.json",
           "--io-map", project / "引脚分配表_v2.json"),
        py("sch_pages", "--placement", *placements, "--netlist", net,
           "--out", out / "分页.json", "--netlist-out-dir", out / "网表_按页"),
    ]
    if run_steps(cmds, out):
        return 1
    index = read(out / "分页.json")
    if sorted(index["pages"]) != ["P1", "P2"]:
        raise ValueError("未生成完整的两页")
    merged, counts = Counter(), {}
    for page, suffix in (("P1", "P1_v2"), ("P2", "P2")):
        doc = read(out / "网表_按页" / f"网表_{page}.json")
        refs = index["items"][page]
        actual = read(project / f"器件读回_{suffix}.json")
        pins = pairs(doc)
        if not refs or Counter(refs) != Counter(actual.keys()):
            raise ValueError(f"{page} 放置清单与器件读回不一致")
        if doc["pageName"] != page or not pins or any(p.split(".")[0] not in refs for _, p in pins):
            raise ValueError(f"{page} 网表空或存在跨页引脚")
        # 旧 P1 与 v2 在同一目录共存。比对实际连接，不把时间戳和注释当成接线。
        stored = read(project / "网表_按页" / f"网表_{suffix}.json")
        if pins != pairs(stored) or stored["pageName"] != page:
            raise ValueError(f"{page} 当前分网表与全网表不一致")
        counts[page] = {"parts": len(actual), "pins": sum(pins.values())}
        merged.update(pins)
    if merged != pairs(source):
        raise ValueError("拆分页合并后与源网表不符")
    # 本次生成的两页文件与 G3 期望的命名一致。正式存档和指纹均不修改。
    generated = out / "网表_按页"
    (generated / "网表_P1.json").rename(generated / "网表_P1_v2.json")
    print(counts)
    save(out / "page_counts.json", counts)
    return 0


def handoff(project, out):
    """从开发提案提取首批用例。旧包只提供接口定义，不能当作当前制造版本。"""
    from board_snapshot import check
    state = check(project)
    if state["issues"]:
        raise ValueError(str(state["issues"]))
    proposal = project / "AI会计键盘_产品与开发方案_v3"
    base = proposal / "基础功能_v2"
    board = read(base / "board.json")
    mapping = board["gpio_by_net"]
    io = read(project / "引脚分配表_v2.json")["U1"]
    gpio = {f'IO{v["gpio"]}': net for net, v in mapping.items()}
    if (not io or len(gpio) != len(mapping) or gpio != io or
            board["module"] != state["bom_mcu"]):
        raise ValueError("开发提案的主控或 GPIO 与正式工程不一致")
    nets = pairs(read(project / "网表_P1_v2.json"))
    for net, info in mapping.items():
        if nets[net, f'U1.{info["u1_pad"]}'] != 1:
            raise ValueError(f"主控焊盘与网表不符 {net}")
    keys = read(project / "keymap.json")
    if keys != read(base / "keymap.json") or len(keys["keys"]) != 24:
        raise ValueError("提案与当前 24 键定义不一致")
    groups = {}
    for filename, src, field, allowed, expected in [
        ("固件首发.csv", base / "验收用例.csv", "阶段", {"首发"}, 36),
        ("助手首轮.csv", proposal / "AI验收.csv", "范围", {"A01", "A02", "A03", "通用"}, 19),
    ]:
        with src.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            selected = [row for row in reader if row[field] in allowed]
            header = reader.fieldnames
        if len(selected) != expected or len({r["用例"] for r in selected}) != expected:
            raise ValueError(f"{src} 首批用例有变化，请复核分批范围")
        groups[filename] = (header, selected)
    for filename, (header, selected) in groups.items():
        with (out / filename).open("x", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=header)
            writer.writeheader()
            writer.writerows(selected)
    summary = {"pcb_md5": state["source"]["md5"], "proposal_pcb_md5": board["pcb_md5"],
               "module": state["bom_mcu"], "gpio_by_net": mapping, "keys": keys,
               "cases": {name: len(rows) for name, (_, rows) in groups.items()},
               "status": "仅提取首批用例，未执行固件、助手和实机验收"}
    save(out / "接口与用例.json", summary)
    print(summary["module"], len(mapping), "GPIO", summary["cases"], summary["status"])
    return 0


def review(project, out, selection):
    gates = gate_check.load_gates()
    if selection != "all":
        gates = [g for g in gates if g["gate"] == selection]
    if not gates:
        raise ValueError("未找到评审门")
    reports = []
    for gate in gates:
        name = gate["gate"]
        # G3 的两条命令会写 regen 和身份报告。只在本轮独立输入副本执行。
        src = project
        if name == "G3":
            src = out / "G3_work"
            (src / "regen").mkdir(parents=True)
            (src / "evidence").mkdir()
            for path in [*project.glob("*.json"), *project.glob("网表_按页/*.json"),
                         project / "evidence/DRC_多页.json"]:
                if path.is_file():
                    dest = src / path.relative_to(project)
                    dest.parent.mkdir(exist_ok=True)
                    shutil.copyfile(path, dest)
        report = gate_check.check_gate(gate, src, HERE.parent)
        reports.append(report)
        save(out / f"{name}.json", report)
        print(name, report["verdict"], report["summary"], flush=True)
        for row in report["results"]:
            if row["result"] != "pass":
                print(" ", row["id"], row["result"], row["title"], row["detail"][:240])
    # 单独诊断各阶段，未确认的人工项不能掩盖其他阶段的失败。
    codes = [gate_check.exit_code(r) for r in reports]
    return 1 if 1 in codes else max(codes)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for name, help_text in [
        ("preflight", "只读检查 EDA 连接、版本和用户会话"),
        ("selftest", "离线运行 Python 与 Node 自测"),
        ("pages", "检查会计键盘 v2 全网表、拆分两页并对照读回"),
        ("handoff", "核对 v3 提案的引脚和键位，提取首批固件和助手验收用例"),
        ("review", "独立诊断 G1–G6，不自动放行人工项"),
        ("board", "核对正式制造包，可同时核对双层试板副本"),
    ]:
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--out", type=Path, help="新建结果目录，省略则使用临时目录")
        if name in ("pages", "review", "board", "handoff"):
            p.add_argument("--project", type=Path, default=DEFAULT)
        if name == "review":
            p.add_argument("--gate", default="all", choices=["all", *[f"G{i}" for i in range(1, 7)]])
        if name == "board":
            p.add_argument("--trial", type=Path, help="双层试板根目录，内含 project/")
    ns = parser.parse_args(argv)
    os.environ.update(PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    try:
        with tempfile.TemporaryDirectory(prefix="kw_") as tmp:
            out = Path(tmp)
            if ns.out:
                out = ns.out.resolve()
                out.mkdir(parents=True, exist_ok=False)
            if ns.action == "preflight":
                result = preflight()
                save(out / "preflight.json", result)
                print(result)
                return 0
            if ns.action == "selftest":
                return selftest(out)
            project = ns.project.resolve(strict=True)
            if ns.action == "pages":
                return pages(project, out)
            if ns.action == "handoff":
                return handoff(project, out)
            if ns.action == "review":
                return review(project, out, ns.gate)
            from board_snapshot import check
            result = check(project, ns.trial)
            save(out / "board.json", result)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return int(bool(result["issues"]))
    except (OSError, ValueError, KeyError, TypeError, eda_cli.CliError, gate_check.GateError) as exc:
        print(f"输入或环境错误 {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
