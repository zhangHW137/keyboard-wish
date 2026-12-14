# -*- coding: utf-8 -*-
"""v8 检验卡生成器自测：正例 + 变异（2026-12-14 ECR-008b）。
钉住 v8 新口径：
  5.5 屏窗两段口径（直壁段 vs 顶面外扩开口，含 45° 外扩倒角与分两段量）
  5.5b 托钩行（4 钩齐全判据）
  悬挑角断言（外扩/z_span atan ≤ 50°，min_feature 误用已修正）
  章节数（v8+ 11 头：8 切片指引 + 8b 已知限制 + 9 键帽约束）
  §9 键帽约束引用复审登记运动学（stem 顶 EDA 15.2→按到底 12.0），缺 switch_stem_top 拒写
"""
import copy, json, os, shutil, subprocess, sys, tempfile

E = r"D:/dianzi/嘉立创大赛/Temp/jlc_contest/ecr008/"
S = r"D:/dianzi/嘉立创大赛/skills/keyboard-wish/scripts/enclosure_inspection_card.py"
STK = r"D:/dianzi/嘉立创大赛/skills/keyboard-wish/data/mechanical_stackup.json"
BASE = ["--plan", E + "plan_v8.json", "--build-out", E + "build_v8_out.json",
        "--build-log", E + "build_v8/build_log.txt", "--verify", E + "verify_v8/verify_step.json",
        "--meta", E + "inspection_card_meta_v8.json", "--stackup", STK]

tmp = tempfile.mkdtemp()
ok = True
n = 0


def run(tag, out):
    global ok, n
    n += 1
    a = BASE + ["--out", out]
    r = subprocess.run([sys.executable, S] + a, capture_output=True, text=True, encoding="utf-8")
    w = os.path.exists(out)
    print("%-42s exit=%d wrote=%s" % (tag, r.returncode, w))
    return r.returncode, w


def dump(obj, p):
    json.dump(obj, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def dump_plan(obj, idx):
    """变异 plan 必须叫 plan_v8.json（同名断言，56 号教训）。"""
    d = os.path.join(tmp, "p%d" % idx)
    os.makedirs(d, exist_ok=True)
    pth = os.path.join(d, "plan_v8.json")
    dump(obj, pth)
    return pth.replace("\\", "/")


def expect_reject_by(tag, keyword, **over):
    """必须 exit 1、不写盘，且拒绝理由含 keyword。"""
    global ok, n
    n += 1
    a = list(BASE)
    for k, v in over.items():
        a[a.index("--" + k) + 1] = v
    a += ["--out", tmp + "/m%d.md" % n]
    r = subprocess.run([sys.executable, S] + a, capture_output=True, text=True, encoding="utf-8")
    wrote = os.path.exists(tmp + "/m%d.md" % n)
    msg = (r.stdout + r.stderr).strip()
    last = msg.split("\n")[-1][:140]
    print("%-42s exit=%d wrote=%s  %s" % (tag, r.returncode, wrote, last))
    good = (r.returncode == 1 and not wrote and keyword in msg)
    ok &= good
    if not good:
        print("   ^^ 预期「exit=1、不写盘、且理由含 %r」，实际 exit=%d wrote=%s" % (keyword, r.returncode, wrote))
    return good


# ---------------------------------------------------------------- 正例（v8 必须能生成）
n += 1
rc, w = run("baseline v8", tmp + "/ok_v8.md")
ok &= (rc == 0 and w)
if rc != 0:
    print("   ^^ v8 正例生成失败，后续变异无意义")
# 正例文本检查：5.5 两段口径 / 5.5b 托钩 / §9 引用登记运动学
if rc == 0:
    t = open(tmp + "/ok_v8.md", encoding="utf-8").read()
    n += 1
    conds = [
        ("5.5 两段口径", "| 5.5 | 屏窗（**两段口径**）" in t),
        ("5.5 顶面开口数", "32.25 × 39.75" in t),
        ("5.5 分两段量", "分两段量" in t.split("| 5.5 |")[1].split("\n")[0]),
        ("5.5b 托钩行", "| 5.5b | **屏幕框限位托钩 ×4**" in t),
        ("§9 stem 登记值", "stem 顶(EDA) 15.2→按到底 12.0" in t),
        ("§9 无自造 13.70", "13.70" not in t),
        ("§9 净空 0.3", "≥ 0.3" in t),
        ("8 切片指引", "## 8. 切片与支撑指引" in t),
    ]
    for nm, c in conds:
        print("  %-30s %s" % (nm, "✓" if c else "✗"))
        ok &= c

# ---------------------------------------------------------------- (A) 倒角/托钩几何自洽变异
p = load = json.load(open(E + "plan_v8.json", encoding="utf-8"))

# M1 倒角 z_to ≠ 顶盖总高
m = copy.deepcopy(p)
m["lcd"]["chamfer"]["z_to"] = 12.5
expect_reject_by("M1 倒角顶面≠顶盖总高", "倒角顶面 z_to ≠ 顶盖总高", plan=dump_plan(m, 1))

# M2 倒角 z 区间不在顶盖内（z_from < Hb）
m = copy.deepcopy(p)
m["lcd"]["chamfer"]["z_from"] = 9.0
expect_reject_by("M2 倒角 z_from 低于壁顶", "倒角 z 区间不在顶盖范围内", plan=dump_plan(m, 2))

# M3 悬挑角 > 50°（外扩 2.0 / z 跨 0.7 → atan ≈ 70.7°）
m = copy.deepcopy(p)
m["lcd"]["chamfer"]["expand"] = 2.0
expect_reject_by("M3 悬挑角>50°（外扩过大）", "倒角悬挑角 > 50°", plan=dump_plan(m, 3))

# M4 托钩未深入顶盖底层
m = copy.deepcopy(p)
m["lcd"]["hooks"]["z_top"] = 9.0
expect_reject_by("M4 托钩未深入顶盖底层", "托钩未深入顶盖底层", plan=dump_plan(m, 4))

# M5 托钩未凸出顶盖底面（z_bot ≥ Hb）
m = copy.deepcopy(p)
m["lcd"]["hooks"]["z_bot"] = 9.35
expect_reject_by("M5 托钩无限位凸出", "托钩未凸出顶盖底面", plan=dump_plan(m, 5))

# M6 托钩与屏框间隙为负（压框）
m = copy.deepcopy(p)
m["lcd"]["hooks"]["clearance_to_frame"] = -0.1
expect_reject_by("M6 托钩压屏框", "托钩与屏框间隙为负", plan=dump_plan(m, 6))

# ---------------------------------------------------------------- (B) S21 建模结果变异（build_out）
b = json.load(open(E + "build_v8_out.json", encoding="utf-8"))

# M7 建模 S21 托钩缺失
mb = copy.deepcopy(b)
mb["results"]["_S21"]["hooks_ok"] = False
mb["results"]["_S21"]["hooks_meas"] = [{"at": [128.17, 30.34], "err": "missing"}]
json.dump(mb, open(tmp + "/b7.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
expect_reject_by("M7 S21 托钩缺失", "托钩缺失或 z 不符", **{"build-out": tmp + "/b7.json"})

# M8 建模 S21 AA 侵入
mb = copy.deepcopy(b)
mb["results"]["_S21"]["aa_hit_should_0"] = 0.5
json.dump(mb, open(tmp + "/b8.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
expect_reject_by("M8 S21 AA 侵入", "托钩侵入屏 AA 显示区", **{"build-out": tmp + "/b8.json"})

# M9 建模 S21 顶面外扩开口被封
mb = copy.deepcopy(b)
mb["results"]["_S21"]["top_open_should_0"] = [0.0, 1.2]
json.dump(mb, open(tmp + "/b9.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
expect_reject_by("M9 S21 顶面开口被封", "顶面外扩开口被封", **{"build-out": tmp + "/b9.json"})

# ---------------------------------------------------------------- (C) plan 缺登记依据
# M10 plan.z.switch_stem_top 缺失 → 键帽约束无登记依据，拒写
m = copy.deepcopy(p)
del m["z"]["switch_stem_top"]
expect_reject_by("M10 缺 switch_stem_top 拒写", "键帽约束无登记依据", plan=dump_plan(m, 10))

shutil.rmtree(tmp, ignore_errors=True)
print()
print("变异 %d 条（含 v8 正例 1 条）" % n)
print("ALL EXPECTED" if ok else "UNEXPECTED RESULT")
sys.exit(0 if ok else 1)
