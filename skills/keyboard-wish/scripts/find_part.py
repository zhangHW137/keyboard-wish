#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按型号在立创库检索器件，输出结构化候选表。

用法：
  python find_part.py <型号关键词或立创编号> [--limit 10] [--json]

检索规则（实测得出，见 ../references/library-rules.md）：
- 关键词必须带厂商型号前缀（如 ZJY169T、ESP32-S3-WROOM-1），泛词噪声极大；
- 输入 C 开头的编号时走 getByLcscIds 精确查询；
- 立创编号在器件记录的顶层 supplierId；
- 器件记录的 footprint.libraryUuid 才是封装所在库，不能拿器件库 UUID 去查封装。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import close_session, find_cli, invoke, open_session  # noqa: E402

JS_DIR = HERE / "js"
FIELDS = ("supplierId", "name", "footprintName", "footprintUuid", "footprintLibraryUuid", "deviceUuid")

def load_js(name):
    return (JS_DIR / name).read_text(encoding="utf-8")


def is_lcsc(text):
    t = text.strip()
    return len(t) > 1 and t[0].upper() == "C" and t[1:].isdigit()


def to_rows(result):
    rows = []
    if result.get("exact"):
        rows.append(result["exact"])
    rows.extend(result.get("candidates") or [])
    return [{k: r.get(k) for k in FIELDS} for r in rows]


def main(argv=None):
    ap = argparse.ArgumentParser(description="立创库器件检索")
    ap.add_argument("keyword", help="型号关键词（带厂商前缀）或立创编号 Cxxxx")
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--json", action="store_true", help="输出完整 JSON")
    ap.add_argument("--cli", default=None, help="lceda-pro 路径，默认自动查找")
    ns = ap.parse_args(argv)

    cli = find_cli(ns.cli or os.environ.get("LCEDA_PRO"))
    sid = open_session(cli)
    try:
        result = invoke(cli, sid, load_js("find_part.js"), args={"kw": ns.keyword, "limit": ns.limit})
    finally:
        close_session(cli, sid)
    if ns.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    rows = to_rows(result)
    if not rows:
        print("未检索到器件。请确认关键词带厂商型号前缀，例如 ZJY169T、ESP32-S3-WROOM-1。")
        return 1
    header = "立创编号  器件名  封装名  封装UUID  封装库UUID  器件UUID"
    print(header)
    for r in rows:
        print("  ".join(str(r.get(k) or "-") for k in FIELDS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
