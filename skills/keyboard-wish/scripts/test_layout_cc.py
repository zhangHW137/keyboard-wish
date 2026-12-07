"""pcb_layout 断言 N（CC 下拉 R5/R6 就近 J1）变异测试。
直接构造 place 字典调用断言逻辑不行（断言在 main 内联），所以用「改常量 → 跑 main → 看 issues」的方式。
用法：python test_layout_cc.py   退出码 0 = 全部变异被抓住且基线通过"""
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

S = Path(r"D:\dianzi\嘉立创大赛\skills\keyboard-wish\scripts")
T = Path(r"C:\Users\zhang\AppData\Local\Temp\jlc_contest")
DATA = S.parent / "data"
KM = Path(r"D:\dianzi\嘉立创大赛\examples\keyboard\keymap.json")
SRC = (S / "pcb_layout.py").read_text(encoding="utf-8")


def run(idx, mut_label, subs, expect_fail):
    src = SRC
    for old, new in subs:
        assert src.count(old) >= 1, f"[{mut_label}] 找不到替换目标: {old[:60]}"
        src = src.replace(old, new, 1)
    # 变异副本必须与 pcb_route.py 同目录（pcb_layout 顶部 sys.path.insert(__file__.parent) 后 import pcb_route）
    tmp = S / f"mut_layout_{idx}.py"
    tmp.write_text(src, encoding="utf-8")
    out = T / "r6" / f"mut_layout_{idx}.json"
    try:
        r = subprocess.run([sys.executable, str(tmp), "--comps", str(T / "pcb_comps_after.json"), "--axis", str(T / "mx_axis_after.json"),
                            "--bodies", str(DATA / "footprint_bodies.json"), "--coppers", str(DATA / "footprint_coppers.json"),
                            "--holes", str(DATA / "mx_switch_5pin_holes.json"), "--keymap", str(KM), "--out", str(out)],
                           capture_output=True, text=True, encoding="utf-8")
    finally:
        tmp.unlink(missing_ok=True)
    txt = r.stdout + r.stderr
    failed = r.returncode != 0
    bad = [l.strip() for l in txt.splitlines() if "✗" in l]
    ok = (failed == expect_fail) and (not failed or bool(bad))   # 期望失败时必须是以断言 ✗ 失败，不是 Traceback
    print(f"  {'✓' if ok else '✗'} {mut_label}: 退出码 {r.returncode}，✗ {len(bad)} 条" + (f"  例: {bad[0][:110]}" if bad else ""))
    if not ok:
        print("     ---- 输出 ----\n" + txt[-1200:])
    return ok


cases = [
    # (名称, 替换, 期望失败)
    ("baseline", [], False),
    # 【2026-12-07 pads_bbox 修复后】真实最小中心距 84mil < A5/B5 脚距 118 → 外推代码不再执行，
    #   原「左外侧」「不推开」两条变异攻击的是外推行，前提消失 → 改为直接攻击放置行与对齐容忍。
    ("R6 挪到 J1 左外侧 1.5mm（离 B5 脚）", [("    for d in (\"R5\", \"R6\"):\n        put(d, cc_pin[d],",
                                            "    for d in (\"R5\", \"R6\"):\n        put(d, cc_pin[d] - (60 if d == 'R6' else 0),")], True),
    ("R5/R6 左右对调（与 J1 A5/B5 顺序反）", [("    for d in (\"R5\", \"R6\"):\n        put(d, cc_pin[d],",
                                               "    for d in (\"R5\", \"R6\"):\n        put(d, cc_pin['R6' if d == 'R5' else 'R5'],")], True),
    ("R5/R6 上移到 y=66mm（顶进扇出过孔）", [("CC_RES_Y_MM = 63.0", "CC_RES_Y_MM = 66.0")], True),
    ("R5/R6 rot 改 90（CC 脚朝下，接错方向）", [("CC_RES_ROT = 270", "CC_RES_ROT = 90")], True),
]
res = []
for i, (name, subs, exp) in enumerate(cases):
    res.append(run(i, name, subs, exp))
print(f"\n{sum(res)}/{len(res)} 通过")
sys.exit(0 if all(res) else 1)
