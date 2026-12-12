#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_matrix.py 电平维度的反向变异测试（2026-12-12）。

为什么需要它：`--selftest` 全绿 ≠ 脚本对（SKILL.md「脚本自测与反向变异纪律」）。
本文件对 check_scan() 的关键判据做源码级替换，每条变异必须让 selftest **变红**；
若某条变异后 selftest 仍全绿，说明该判据没有用例守住，属「漏网」。

用法：  python test_check_matrix_level.py
退出码：0 全部变异都被抓到；1 有变异漏网。
"""
from __future__ import annotations

import io
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE / "check_matrix.py"

# (名称, 期望, 替换规则)  期望 = selftest 是否应变红
MUTATIONS = [
    # M1：把「驱动侧=汇/源」映射整体对调 → 正确与错误声明全部判反，四组测试必红
    ("M1 源/汇映射对调",
     [(r'DRIVE_ROLE = \{"low-active": "sink", "high-active": "source"\}',
       'DRIVE_ROLE = {"low-active": "source", "high-active": "sink"}')]),
    # M2：删掉电平判据（src_side 恒为 None → 判据②整体失效）→ 错误声明会被放行
    ("M2 删电平判据",
     [(r'if src_side is not None:', 'if False:')]),
    # M3：把「源侧必须是阳极侧」改成「源侧必须是阴极侧」→ 方向判反
    ("M3 源汇要求判反",
     [(r'if a_side != src_side or k_side != snk_side:',
       'if a_side != snk_side or k_side != src_side:')]),
    # M4：遗漏字段不再报错 → 遗漏字段用例必红。
    #     必须整段替换：只把 append 换成 pass 会让后面 `DRIVE_ROLE[dl]` 抛 KeyError，
    #     表现为崩溃而非用例变红（纪律「变异没触发先怀疑变异构造」）。
    ("M4 不报缺字段",
     [(r'        if val is None or val == "":', '        if False:')]),
    # M5：同源同汇不再报错 → 声明级判据失效
    ("M5 不报同源同汇",
     [(r'if d_role == r_role:', 'if False:')]),
    # M6：非法取值不再报错（白名单失效，未知电平写法被静默接受）
    #     期望：判据失效后 `DRIVE_ROLE[dl]` 抛 KeyError → selftest 崩溃 = 判据被移除的**直接后果**，
    #     算「抓到」。判定见 main()：崩溃与用例变红同等对待。
    ("M6 不报非法取值",
     [(r'elif val not in table:', 'elif False:')]),
    # M7：单颗命中后提前返回 → 「两颗接反精确抓 2 条」必红（防只判第一颗）
    ("M7 命中第一颗即返回",
     [(r'( +)if a_side != src_side or k_side != snk_side:\n',
       r'\1if a_side != src_side or k_side != snk_side:\n\1    return {"ok": False, "n_checked": n, "hits": hits}\n')]),
    # M8：电平问题不影响 ok（problems 不参与判定）→ 遗漏字段/同源同汇用例必红
    ("M8 problems 不参与判定",
     [(r'ok = \(not hits\) and \(not problems\)', 'ok = (not hits)')]),
    # M9：结构断链不再判不通过 → 「开关断链被抓」必红
    ("M9 断链放行",
     [(r'if a_side is None or k_side is None:', 'if False:')]),
    # M10：无 Dxx 不再判不通过（恒真防线失效）
    ("M10 无 Dxx 放行",
     [(r'return \{"ok": False, "n_checked": 0, "hits": \[\], "reason": "网表里没有 Dxx 位号，检查恒真"\}',
       'return {"ok": True, "n_checked": 0, "hits": []}')]),
    # M11（已删除，2026-12-12）：原为「main 参数校验后置」。
    #   删除理由：main 补了读盘 try/except（返回 2）后，这条变异的行为与基线**一字不变**
    #   ——第二道防线已覆盖，属等价变异。纪律「等价变异直接删」，留记录说明为何不配。
    #   若将来去掉 main 的 try/except，这条要加回来。
    # M12：类型校验失效 → JSON 里把 drive_level 写成数组会抛 TypeError，用例必红
    ("M12 不做类型校验",
     [(r'elif not isinstance\(val, str\):', 'elif False:')]),
    # M13：单颗接反的 kind 标错 → 断言 kind=="level" 的用例必红（防 struct/level 混用掩盖）
    ("M13 命中 kind 标成 struct",
     [(r'"kind": "level",', '"kind": "struct",')]),
    # M14：_run_main 把异常收敛成 0 → 元测试「遇 main 异常记 -1」必红
    ("M14 _run_main 异常收敛成 0",
     [(r'        except Exception:\n            return -1', '        except Exception:\n            return 0')]),
    # M15：读盘失败不再返回 2（异常外泄成退出码 1，与「发现问题」混淆）→ 用例必红
    #     锚点须连 `try:` 一起替换成 `if True:`，只删 except 会留下裸 try（语法错）。
    ("M15 读盘失败不收敛为 2",
     [(r'    try:\n        nl = _load\(ns\.netlist\)', '    if True:\n        nl = _load(ns.netlist)'),
      (r'    except \(OSError, ValueError, KeyError, TypeError\) as e:\n'
       r'        print\(f"读取输入失败（\{type\(e\)\.__name__\}: \{e\}）", file=sys\.stderr\); return 2\n', '')]),
    # M16：结构错误不再收敛为 2 → 用例必红
    ("M16 结构错误不收敛为 2",
     [(r'    try:\n        reports = \{\}', '    if True:\n        reports = {}'),
      (r'    except \(KeyError, TypeError, AttributeError\) as e:\n'
       r'        print\(f"输入结构不符合约定（\{type\(e\)\.__name__\}: \{e\}）", file=sys\.stderr\); return 2\n', '')]),
    # M17：--json-out 写盘失败不返回 2 → 用例必红（否则报告没落盘却当成功）
    ("M17 报告写盘失败不返回 2",
     [(r'        try:\n            Path\(ns\.json_out\)\.write_text', '        if True:\n            Path(ns.json_out).write_text'),
      (r'        except OSError as e:\n'
       r'            print\(f"报告写入失败（\{type\(e\)\.__name__\}: \{e\}）", file=sys\.stderr\); return 2\n', '')]),
    # 等价变异不配：删掉 `_run_main` 的 redirect_stdout 只影响打印不影响退出码；
    # 把 `d_role == r_role` 改成 `d_role != r_role` 会被后续 else 支等价覆盖。
    # 见 SKILL.md「等价变异直接删」，留注释说明为何不配。
]


def _selftest_pass(src_text: str) -> bool:
    """把变异后的源码写进临时模块并跑 selftest，返回是否全绿。"""
    import importlib.util
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "check_matrix_mut.py"
        p.write_text(src_text, encoding="utf-8")
        spec = importlib.util.spec_from_file_location("check_matrix_mut", p)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["check_matrix_mut"] = mod
        spec.loader.exec_module(mod)
        buf = io.StringIO()
        import contextlib
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            ok = mod.selftest()
        sys.modules.pop("check_matrix_mut", None)
        return bool(ok)


def main() -> int:
    base = SRC.read_text(encoding="utf-8")
    if not _selftest_pass(base):
        print("基线 selftest 未通过 —— 变异测试无意义，先修基线")
        return 1
    print("基线 selftest 通过 ✓（变异后应全部变红）\n")

    bad = []
    for name, rules in MUTATIONS:
        src = base
        applied = 0
        for pat, rep in rules:
            src, n = re.subn(pat, rep, src, count=1)
            applied += n
        if applied != len(rules):
            bad.append(f"{name}: 变异锚点未命中（{applied}/{len(rules)}）—— 锚点写法已过期")
            print(f"  ⚠ {name}: 锚点未命中")
            continue
        # 语法错 = 锚点只替换了半句（纪律「变异没触发先怀疑变异构造」）→ 属变异构造问题，算漏网
        try:
            compile(src, "<mut>", "exec")
        except SyntaxError as e:
            bad.append(f"{name}: 变异后语法错（{e}）—— 锚点只替换了半句")
            print(f"  ⚠ {name}: 语法错 {e}")
            continue
        # 语法已过、运行期崩溃 = 判据被移除后的直接后果（用例依赖的那道防线没了）→ 算抓到
        try:
            still_pass = _selftest_pass(src)
        except Exception as e:
            print(f"  ✅ {name}: 抓到（判据移除后 selftest 崩溃 {type(e).__name__}）")
            continue
        if still_pass:
            bad.append(f"{name}: selftest 仍全绿 → 该判据无用例守住（漏网）")
            print(f"  ❌ {name}: 漏网")
        else:
            print(f"  ✅ {name}: 抓到")

    print(f"\n变异 {len(MUTATIONS) - len(bad)}/{len(MUTATIONS)} 被抓到")
    for b in bad:
        print("  漏网明细:", b)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
