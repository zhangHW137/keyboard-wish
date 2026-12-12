#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_backlight_topology.py 的反向变异：把判据逐条改坏，selftest 必须由全绿变红。

纪律：加断言必加变异。每条变异对应 check_backlight_topology.py 里一处判据，
去掉/改反/放宽后必须至少有一条 selftest 用例失败 —— 否则说明这条用例没有判别力，
等于没测。

判定口径（沿用 test_check_matrix_level.py）：
  · 语法错（替换后模块导入即失败）      → 变异构造问题，算【漏网】
  · 运行期崩溃（替换后用例抛异常）      → 是判据移除的直接后果，算【抓到】
  · 行为与基线一字不变                  → 【等价变异】，删掉并留记录 + 复活条件

用法：python test_check_backlight_topology.py
退出码：0 全部变异都被抓到；1 有漏网。
"""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE / "check_backlight_topology.py"

# (编号, 说明, [(正则, 替换), ...], 预期抓到的用例编号前缀)
MUTANTS = [
    ("M1", "T1 判据删掉（R4 不再要求跨 VS–REXT）",
     [(r'    # T1：R4 跨 VS–REXT\n    if None in \(vs, rext, r4_1, r4_2\):.*?\n    else:\n        notes\.append\("T1 通过：R4 跨 %s\(VS\)–%s\(REXT\)" % \(vs, rext\)\)\n',
       "    pass\n")],
     ["B1", "B2", "B4", "B5"]),
    ("M2", "T2 判据删掉（OUT 不再要求接 LEDA）",
     [(r'    # T2：OUT 必须是 LED 阳极侧\n    if None in outs or leda is None:.*?\n    else:\n        notes\.append\("T2 通过：U3 OUT\(2/3/5\) 与 LCD1\.3\(LEDA\) 同网 %s" % leda\)\n',
       "    pass\n")],
     ["B1", "B2", "B6", "B7"]),
    ("M3", "T3 判据删掉（LEDK 不再要求接开关漏极）",
     [(r'    # T3：LED 阴极接开关漏极\n    if ledk is None or q_d is None:.*?\n    else:\n        notes\.append\("T3 通过：LCD1\.2\(LEDK\) 与 Q1\.3\(D\) 同网 %s" % ledk\)\n',
       "    pass\n")],
     ["B1", "B2", "B8"]),
    ("M4", "T4 判据删掉（开关源极不再要求接地）",
     [(r'    # T4：开关源极接地\n    gnd_refs = \{r for r, n in net_of\.items\(\) if n\.upper\(\) in \("GND", "VSS"\)\}\n    q2 = "Q1\.2"\n    if q2 not in net_of:.*?\n    else:\n        notes\.append\("T4 通过：Q1\.2\(S\) 接地网 %s" % net_of\[q2\]\)\n',
       "    gnd_refs = {r for r, n in net_of.items() if n.upper() in (\"GND\", \"VSS\")}\n    q2 = \"Q1.2\"\n")],
     ["B1", "B9"]),
    ("M5", "T5 判据删掉（恒流源 GND 脚不再要求直接接地）",
     [(r'    # T5：恒流源 GND 脚直接接地（不得串开关）\n    if u3_gnd is None:.*?\n    else:\n        notes\.append\("T5 通过：U3\.1\(GND\) 直接接地网 %s" % u3_gnd\)\n',
       "    pass\n")],
     ["B1", "B2", "B10"]),
    ("M6", "T6 判据删掉（REXT 节点不再查成员纯度）",
     [(r'    # T6：REXT 节点只由 U3\.6 \+ R4 另一端组成\n    if rext is not None:.*?\n            notes\.append\("T6 通过：REXT 网只含 %s" % members\)\n',
       "    pass\n")],
     ["B1", "B11", "B12"]),
    ("M7", "gnd_refs 改坏（GND 识别成空集，T4/T5 一起失去判据）",
     [(r'gnd_refs = \{r for r, n in net_of\.items\(\) if n\.upper\(\) in \("GND", "VSS"\)\}',
       lambda m: 'gnd_refs = {r for r, n in net_of.items() if n == "ZZZNOPE"}')],
     ["B1", "B9", "B10"]),
    ("M8", "T1 判反（要求 R4 恰好跨 REXT–GND）",
     [(r'    elif \{r4_1, r4_2\} != \{vs, rext\}:',
       '    elif {r4_1, r4_2} == {vs, rext}:')],
     ["B1"]),
    ("M9", "T2 判反（要求 OUT 不等于 LEDA）",
     [(r'    elif any\(o != leda for o in outs\):',
       '    elif all(o == leda for o in outs):')],
     ["B1"]),
    ("M10", "T3 判反（要求 LEDK 与漏极不同网）",
     [(r'    elif ledk != q_d:',
       '    elif ledk == q_d:')],
     ["B1"]),
    ("M11", "build_net_of 不查短路（同一引脚进两网静默后者覆盖）",
     [(r'            if ref in net_of and net_of\[ref\] != n\["net"\]:\n.*?\n.*?\n',
       '            if False:\n                pass\n')],
     ["B14"]),
    ("M12", "build_net_of 不校验引脚引用格式（无点号也收）",
     [(r'            if not isinstance\(ref, str\) or "\." not in ref:\n.*?\n',
       '            if not isinstance(ref, str):\n                raise ValueError("x")\n')],
     ["B15"]),
    ("M13", "main() 把旧接法的 rc 从 1 改成 0（发现拓扑问题却报成功）",
     [(r'    return 0 if rep\["ok"\] else 1\n\n\n# ---',
       '    return 0\n\n\n# ---')],
     ["B16"]),
    ("M14", "main() 读盘失败不收敛为 2（冒泡成 1，与「拓扑不成立」混淆）",
     [(r'    try:\n        nl = json\.loads\(Path\(ns\.netlist\)\.read_text\(encoding="utf-8"\)\)\n    except \(OSError, json\.JSONDecodeError\) as exc:\n        return _fail_input\(str\(exc\)\)\n',
       '    nl = json.loads(Path(ns.netlist).read_text(encoding="utf-8"))\n')],
     ["B16"]),
    ("M15", "main() 报告写盘失败不收敛为 2（返回 0 假装成功）",
     [(r'        except OSError as exc:\n            return _fail_input\("报告写不出（--out %s）：%s" % \(ns\.out, exc\)\)\n',
       '        except OSError:\n            pass\n')],
     ["B16"]),
    ("M16", "T0 缺件守卫删掉（缺 U3 时崩在 KeyError 而不是判不通过）",
     [(r'    missing = \[d for d in REQUIRED_DES if not any\(r\.split\("\.", 1\)\[0\] == d for r in net_of\)\]\n    if missing:\n        return \{"ok": False, "fails": \[\{"code": "T0", "why": "网表缺背光关键器件 %s，无法判定" % missing,\n                                        "pins": \[\]\}\], "notes": notes\}\n',
       '    pass\n')],
     ["B13"]),
    ("M17", "legacy 归因整段删掉（抓得到但说不出是哪个历史方案）",
     # 整段替换成 legacy=[]：只删前两条会留下半截，锚点也更容易因缩进/措辞漂移而失配。
     [(r'    legacy = \[\]\n    if any\(n == "BL_SW".*?legacy\.append\("U3 OUT 接到了 LEDK.*?\)\n',
       '    legacy = []\n')],
     ["B3"]),
]


def _run_selftest(src_text: str, tmp: Path) -> tuple[int, str]:
    p = tmp / "mut_check_backlight_topology.py"
    p.write_text(src_text, encoding="utf-8")
    r = subprocess.run([sys.executable, str(p), "--selftest"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def main() -> int:
    base = SRC.read_text(encoding="utf-8")
    # 基线必须全绿，否则变异结果没有意义
    with tempfile.TemporaryDirectory(prefix="blmut_") as td:
        tmp = Path(td)
        rc, out = _run_selftest(base, tmp)
        if rc == 0:
            print("基线 selftest 全绿 ✅")
        else:
            print("基线 selftest 未通过 ❌（rc=%d），变异结果不可信：\n%s" % (rc, out[-2000:]))
            return 1

        caught, escaped, equivalent = [], [], []
        for mid, desc, subs, expect_cases in MUTANTS:
            text = base
            n_sub = 0
            for pat, rep in subs:
                # rep 可以是 str 或 callable：callable 用来避开替换串里的反斜杠转义陷阱
                #（re.subn 把 repl 里的 \u / \g 当反向引用解析，写字面量会抛 PatternError）。
                text, k = re.subn(pat, rep, text, count=1, flags=re.DOTALL)
                n_sub += k
            if n_sub != len(subs):
                escaped.append((mid, desc, "锚点没命中（%d/%d）——变异未生效，属构造问题" % (n_sub, len(subs))))
                continue
            try:
                rc, out = _run_selftest(text, tmp)
            except Exception as exc:                      # noqa: BLE001
                escaped.append((mid, desc, "运行变异失败：%s" % exc))
                continue
            failed = sorted(set(re.findall(r"\[FAIL\] (B\d+)", out)))
            if rc == 0 and not failed:
                equivalent.append((mid, desc))
                continue
            if "SyntaxError" in out or "IndentationError" in out:
                escaped.append((mid, desc, "语法错 —— 变异构造问题，算漏网"))
                continue
            hit_expect = any(c in failed for c in expect_cases) or rc != 0
            if not failed and rc != 0:
                # 运行期崩溃：判据移除的直接后果
                caught.append((mid, desc, "运行期崩溃 rc=%d（判据移除的直接后果）" % rc))
            elif hit_expect:
                caught.append((mid, desc, "抓到 %s" % (failed or "rc=%d" % rc)))
            else:
                escaped.append((mid, desc, "红了但没命中预期用例（实得 %s，预期 %s）" % (failed, expect_cases)))

    print()
    for mid, desc, how in caught:
        print("  [抓到] %-4s %s —— %s" % (mid, desc, how))
    for mid, desc in equivalent:
        print("  [等价] %-4s %s" % (mid, desc))
    for mid, desc, why in escaped:
        print("  [漏网] %-4s %s —— %s" % (mid, desc, why))

    print("\n变异 %d 条：抓到 %d，等价 %d，漏网 %d"
          % (len(MUTANTS), len(caught), len(equivalent), len(escaped)))
    if equivalent:
        print("⚠ 等价变异按纪律应删除并留记录；这里只报出来，由维护者决定。")
    return 0 if not escaped and not equivalent else 1


if __name__ == "__main__":
    sys.exit(main())
