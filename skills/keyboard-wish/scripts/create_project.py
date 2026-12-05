#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""新建 .eprj3 工程骨架（工程创建 + 原理图创建 + PCB 创建）。

用法：
  python create_project.py <工程友好名> [--description 文本] [--json]

行为（实测，客户端 4.1.126，见 ../references/project-rules.md）：
- 用可见窗口会话执行；无头会话工程不加载；
- createProject 落在客户端 APP_PROJECT_DIR（本机 D:/OneDrive/Desktop/00.dianzi）；
- 本机 createProject 已自带 Board1 + Schematic1 + P1 + PCB1，脚本只校验不再重建；
- 完成后关闭自己开的会话，输出工程 UUID 与各文档 UUID。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import close_session, find_cli, invoke, run  # noqa: E402

JS_DIR = HERE / "js"


def find_project_path(friendly_name):
    """在客户端 APP_PROJECT_DIR 下找 <friendly_name>/<friendly_name>.eprj3。"""
    code = "return await eda.sys_FileSystem.getProjectsPaths();"
    env = run_cli_for_paths(code)
    for root in env:
        cand = Path(root) / friendly_name / (friendly_name + ".eprj3")
        if cand.exists():
            return str(cand).replace("\\", "/")
    raise FileNotFoundError("未找到工程文件: " + friendly_name)


def run_cli_for_paths(code):
    env = run(find_cli(os.environ.get("LCEDA_PRO")), "open", "--headless", "false")
    sid = env["value"]["sessionId"]
    try:
        return invoke(find_cli(os.environ.get("LCEDA_PRO")), sid, code)
    finally:
        close_session(find_cli(os.environ.get("LCEDA_PRO")), sid)


def main(argv=None):
    ap = argparse.ArgumentParser(description="新建 eprj3 工程骨架")
    ap.add_argument("friendly_name")
    ap.add_argument("--description", default="")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)
    cli = find_cli(ns.cli or os.environ.get("LCEDA_PRO"))

    # 阶段 1：可见窗口会话里创建并落盘
    env = run(cli, "open", "--headless", "false")
    sid = env["value"]["sessionId"]
    try:
        created = invoke(cli, sid, (JS_DIR / "create_project.js").read_text(encoding="utf-8"),
                         args={"friendlyName": ns.friendly_name, "description": ns.description}, timeout_ms=120000)
    finally:
        close_session(cli, sid)
    # 阶段 2：新会话从磁盘打开（编辑器此时补建 Board/Schematic/PCB），轮询校验骨架完整
    import time
    time.sleep(2)
    path = find_project_path(ns.friendly_name)
    env = run(cli, "open", "--path", path, "--headless", "false")
    sid = env["value"]["sessionId"]
    try:
        r = invoke(cli, sid, (JS_DIR / "verify_project.js").read_text(encoding="utf-8"), timeout_ms=120000)
    finally:
        close_session(cli, sid)
    r["path"] = path
    if ns.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0
    print("工程 %s  uuid=%s" % (r["name"], r["projectUuid"]))
    print("  路径 " + r["path"])
    b = r["boards"][0]
    print("  Board %s (%s)" % (b["board"], b["boardUuid"]))
    print("  原理图 %s (%s)  图页 %s (%s)" % (b["schematic"], b["schematicUuid"], b["pages"][0]["name"], b["pages"][0]["uuid"]))
    print("  PCB %s (%s)" % (b["pcb"], b["pcbUuid"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
