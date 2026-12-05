#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""校验键位文件 keymap.json 的结构完整性。

用法：
  python layout_check.py <keymap.json> [--expect-keys 24] [--expect-rows 4] [--expect-cols 6]

检查项（任一失败 exit=1，全部通过 exit=0）：
  1. 键数 == rows * cols，且等于 --expect-keys（若给出）
  2. (row, col) 无重复、不越界
  3. 基础层 label 无重复
  4. 有 FN 层映射时，基础层必须存在 FN 键
  5. fn_layer / long_press 引用的键 id 必须存在
  6. FN 键自身不能有 FN 层映射
  7. 行列数与 --expect-rows / --expect-cols 一致（若给出）
"""
from __future__ import annotations

import argparse
import json
import sys


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def check(data, expect_keys=None, expect_rows=None, expect_cols=None):
    errors = []
    rows, cols = data["rows"], data["cols"]
    keys = data["keys"]
    ids = [k["id"] for k in keys]
    labels = [k["label"] for k in keys]

    if expect_rows is not None and rows != expect_rows:
        errors.append("rows=%d，期望 %d" % (rows, expect_rows))
    if expect_cols is not None and cols != expect_cols:
        errors.append("cols=%d，期望 %d" % (cols, expect_cols))
    if len(keys) != rows * cols:
        errors.append("键数 %d != rows*cols %d" % (len(keys), rows * cols))
    if expect_keys is not None and len(keys) != expect_keys:
        errors.append("键数 %d，期望 %d" % (len(keys), expect_keys))
    if len(set(ids)) != len(ids):
        errors.append("键 id 重复")

    seen = set()
    for k in keys:
        pos = (k["row"], k["col"])
        if pos in seen:
            errors.append("位置重复 %s" % (pos,))
        seen.add(pos)
        if not (0 <= k["row"] < rows and 0 <= k["col"] < cols):
            errors.append("键 %s 越界 %s" % (k["id"], pos))

    dup_labels = sorted({l for l in labels if labels.count(l) > 1})
    if dup_labels:
        errors.append("基础层 label 重复: %s" % ", ".join(dup_labels))

    fn_layer = data.get("fn_layer") or {}
    long_press = data.get("long_press") or {}
    id_set = set(ids)
    for name, table in (("fn_layer", fn_layer), ("long_press", long_press)):
        for kid in table:
            if kid not in id_set:
                errors.append("%s 引用了不存在的键 %s" % (name, kid))

    has_fn_key = "FN" in labels
    if fn_layer and not has_fn_key:
        errors.append("存在 fn_layer 映射，但基础层没有 FN 键")
    if has_fn_key:
        fn_id = next(k["id"] for k in keys if k["label"] == "FN")
        if fn_id in fn_layer:
            errors.append("FN 键 %s 自身不能有 FN 层映射" % fn_id)

    bump = data.get("bump_key")
    if bump and bump not in id_set:
        errors.append("bump_key %s 不存在" % bump)

    return errors


def main(argv=None):
    ap = argparse.ArgumentParser(description="键位文件校验")
    ap.add_argument("keymap")
    ap.add_argument("--expect-keys", type=int, default=None)
    ap.add_argument("--expect-rows", type=int, default=None)
    ap.add_argument("--expect-cols", type=int, default=None)
    ns = ap.parse_args(argv)

    data = load(ns.keymap)
    errors = check(data, ns.expect_keys, ns.expect_rows, ns.expect_cols)
    keys = data["keys"]
    print("键位 %s v%s：%d 键，%d 行 x %d 列，FN 层 %d 项，长按 %d 项" % (
        data.get("name"), data.get("version"), len(keys), data["rows"], data["cols"],
        len(data.get("fn_layer") or {}), len(data.get("long_press") or {})))
    if errors:
        for e in errors:
            print("[不符] " + e)
        return 1
    print("[通过] 结构校验全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
