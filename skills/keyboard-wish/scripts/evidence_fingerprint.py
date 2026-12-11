#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""证据指纹：记录证据是「对着哪几份输入跑的」，供 gate_check 判新鲜度。

为什么需要（2026-12-11 第 45 个缺陷）：
  门禁 assert 类只看「字段值对不对」，不看「这份证据是不是对当前输入跑的」。
  G3-02/G3-03 读的是 12-05 的证据（单页 176 引脚），而它检查的网表 12-09 已换成
  两页版（91+96）——门禁对着一个已不存在的设计状态报 pass，selftest 全绿也发现不了。

为什么单独一个模块（自检模型须与实际画法同源）：
  门禁比对指纹、证据脚本写指纹，如果两边各写一份 md5 实现，改了一边另一边不会红，
  就会退化成「指纹永远相符」的恒真检查。这里只留一份实现，两边都 import 它。

指纹口径：文件内容 md5（不是 mtime）。mtime 会被复制/解压/同步改写，不能代表内容。
"""
from __future__ import annotations

import hashlib
from pathlib import Path


def file_md5(path) -> str:
    """文件内容 md5。分块读，避免大文件一次性进内存。"""
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def build_fingerprint(paths) -> dict:
    """对一组输入文件建指纹表 {文件名: md5}。

    只用文件名（不含目录）做键：证据与门禁清单可能放在不同目录树里，
    用全路径做键会因目录不同而误判「证据里没有该源的指纹」。

    读不到的文件不记进表（由调用方决定是否报错）——这里不吞异常，
    因为「输入文件不存在」通常意味着调用方参数写错，应当早失败。
    """
    fp = {}
    for p in paths:
        p = Path(p)
        fp[p.name] = file_md5(p)
    return fp


# ---- selftest ----
def selftest() -> int:
    import tempfile
    res = []

    def case(label, ok):
        print(f"  {'✓' if ok else '✗'} {label}")
        res.append(ok)

    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        a = td / "网表.json"
        b = td / "几何.json"
        a.write_text('{"nets":[]}', encoding="utf-8")
        b.write_text('{"J1":{}}', encoding="utf-8")

        # 1. 同内容 → 同指纹（md5 稳定）
        a2 = td / "copy.json"
        a2.write_text('{"nets":[]}', encoding="utf-8")
        case("同内容不同文件名 → 指纹相同（md5 认内容不认名字）",
             file_md5(a) == file_md5(a2))

        # 2. 内容变 → 指纹变
        before = file_md5(a)
        a.write_text('{"nets":[{"n":"X"}]}', encoding="utf-8")
        case("内容改动 → 指纹改变", file_md5(a) != before)

        # 3. build_fingerprint 键是文件名不含目录
        fp = build_fingerprint([a, b])
        case("指纹表键是纯文件名（不含目录）",
             set(fp) == {"网表.json", "几何.json"} and all("/" not in k and "\\" not in k for k in fp))

        # 4. 指纹值是 32 位十六进制
        case("指纹值是 32 位十六进制",
             all(len(v) == 32 and all(c in "0123456789abcdef" for c in v) for v in fp.values()))

        # 5. 文件不存在 → 抛异常（不静默返回空表）
        try:
            build_fingerprint([td / "不存在.json"])
            ok = False
        except OSError:
            ok = True
        case("输入文件不存在 → 抛异常（不静默返回空表）", ok)

        # 6. 大文件分块读结果与一次性读一致
        big = td / "big.bin"
        data = b"x" * (65536 * 3 + 17)
        big.write_bytes(data)
        h = hashlib.md5(data).hexdigest()
        case("分块读与一次性读 md5 一致（>128KB）", file_md5(big) == h)

        # 7. 空文件也有指纹（不是 None/空串）
        empty = td / "empty.json"
        empty.write_bytes(b"")
        case("空文件也有 32 位指纹", len(file_md5(empty)) == 32)

    n = sum(res)
    print(f"\n{n}/{len(res)} 通过")
    return 0 if n == len(res) else 1


if __name__ == "__main__":
    import sys
    sys.exit(selftest())
