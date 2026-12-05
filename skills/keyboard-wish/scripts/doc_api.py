#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""查 eda 命名空间的 API 文档，输出精简结果。

用法：
  python doc_api.py --search DRC                 # 关键字找类 / 方法
  python doc_api.py --class-name PCB_Drc         # 列类的方法
  python doc_api.py --class-name PCB_Drc --method-name check   # 单方法详情
  python doc_api.py --class-name PCB_Drc --method-name check --raw   # 原始 JSON

规则：
  --class-name 用类型名（如 LIB_Footprint）；代码里的调用路径看返回的 callPath（如 eda.lib_Footprint）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import find_cli, run  # noqa: E402


def print_search(value):
    print("关键字：%s  命中 %d 项" % (value.get("query"), value.get("total", len(value.get("matches", [])))))
    for m in value.get("matches", []):
        line = "  %-36s %s" % (m.get("name"), m.get("comment") or "")
        if m.get("matchedMethods"):
            line += "  -> " + ", ".join(m["matchedMethods"])
        print(line)


def print_class(value):
    print("%s（%s，%s）  callPath: %s" % (value.get("title"), value.get("comment") or "", value.get("visibility"), value.get("callPath", "")))
    for m in value.get("methods", []):
        flag = "" if m.get("visibility") == "public" else " [%s]" % m.get("visibility")
        print("  %-34s %s%s" % (m.get("name"), m.get("comment") or "", flag))


def print_method(value):
    print("%s  %s（%s）" % (value.get("title"), value.get("name", ""), value.get("visibility")))
    print("参数：")
    for p in value.get("params", []):
        req = "必填" if p.get("required") else "可选"
        print("  %-22s %-10s %s  %s" % (p.get("name"), req, p.get("type"), (p.get("description") or "").replace("\n", " ")[:80]))
    ret = value.get("returns") or {}
    print("返回：%s  %s" % (ret.get("type"), (ret.get("description") or "").replace("\n", " ")[:120]))
    if value.get("remarks"):
        print("说明：" + value["remarks"].replace("\n", " ")[:600])
    if value.get("example"):
        print("示例：")
        print(value["example"])


def main(argv=None):
    ap = argparse.ArgumentParser(description="eda API 文档查询")
    ap.add_argument("--search")
    ap.add_argument("--class-name")
    ap.add_argument("--method-name")
    ap.add_argument("--raw", action="store_true")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)
    cli = find_cli(ns.cli or os.environ.get("LCEDA_PRO"))
    args = ["doc", "api"]
    if ns.search:
        args += ["--search", ns.search]
    else:
        if not ns.class_name:
            ap.error("需要 --search 或 --class-name")
        args += ["--class-name", ns.class_name]
        if ns.method_name:
            args += ["--method-name", ns.method_name]
    env = run(cli, *args)
    if ns.raw:
        print(json.dumps(env["value"], ensure_ascii=False, indent=2))
        return 0
    v = env["value"]
    if ns.search:
        print_search(v)
    elif ns.method_name:
        print_method(v)
    else:
        print_class(v)
    return 0


if __name__ == "__main__":
    sys.exit(main())
