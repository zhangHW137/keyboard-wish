# -*- coding: utf-8 -*-
"""检验卡生成器的变异：喂错配/过期产物，必须拒绝写盘（exit 1）。"""
import json, os, subprocess, sys, tempfile, shutil
ROOT = r"D:/dianzi/嘉立创大赛/"
S = ROOT + "skills/keyboard-wish/scripts/enclosure_inspection_card.py"
E = ROOT + "examples/keyboard/evidence/05c_enclosure/v4/"
STK = ROOT + "skills/keyboard-wish/data/mechanical_stackup.json"
args = ["--plan", E + "plan_v4.json", "--build-out", E + "build_out.json", "--build-log", E + "build_log.txt",
        "--verify", E + "verify/v4/verify_step.json", "--meta", E + "inspection_card_meta.json", "--stackup", STK]
def run(tag, out, **over):
    a = list(args)
    for k, v in over.items():
        a[a.index("--" + k) + 1] = v
    a += ["--out", out]
    r = subprocess.run([sys.executable, S] + a, capture_output=True, text=True, encoding="utf-8")
    wrote = os.path.exists(out)
    print("%-34s exit=%d wrote=%s  %s" % (tag, r.returncode, wrote, (r.stdout + r.stderr).strip().split("\n")[-1][:150]))
    return r.returncode, wrote
tmp = tempfile.mkdtemp()
ok = True
# 正例
rc, w = run("baseline", tmp + "/ok.md"); ok &= (rc == 0 and w)
# 变异：旧算式 plan（板托顶 3.8 那版）
rc, w = run("M1 OLD plan (superseded)", tmp + "/m1.md", plan=E + "superseded_formula_bug/plan_v4_OLD_eda_to_case_missing_floor.json"); ok &= (rc == 1 and not w)
# 变异：核对器换成对照 D（板右移，FAIL）
rc, w = run("M2 verify = ctl_D (FAIL)", tmp + "/m2.md", verify=E + "verify/ctl_D_shiftx1p0/verify_step.json"); ok &= (rc == 1 and not w)
# 变异：build_out 换成旧版（S16 不存在 / z 链不同）
rc, w = run("M3 OLD build_out", tmp + "/m3.md", **{"build-out": E + "superseded_formula_bug/build_out_OLD.json"}); ok &= (rc == 1 and not w)
# 变异：build_log 换成旧 v3 日志（变异数不同、无 S16）
rc, w = run("M4 v3 build_log", tmp + "/m4.md", **{"build-log": ROOT + "examples/keyboard/evidence/05c_enclosure/v3/build_log.txt"}); ok &= (rc == 1 and not w)
# 变异：stackup 登记被改（reserve 3.0）但 plan 没重跑
ms = json.load(open(ROOT + "skills/keyboard-wish/data/mechanical_stackup.json", encoding="utf-8"))
ms["below_pcb"]["reserve_mm"] = 3.0
json.dump(ms, open(tmp + "/ms.json", "w", encoding="utf-8"), ensure_ascii=False)
rc, w = run("M5 stackup reserve 3.0 (no rerun)", tmp + "/m5.md", stackup=tmp + "/ms.json"); ok &= (rc == 1 and not w)
shutil.rmtree(tmp)
print("ALL EXPECTED" if ok else "UNEXPECTED RESULT")
sys.exit(0 if ok else 1)
