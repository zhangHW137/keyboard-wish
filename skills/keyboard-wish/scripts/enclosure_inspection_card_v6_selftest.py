# -*- coding: utf-8 -*-
"""检验卡生成器 v6 变异：2026-12-13 ECR-006 独立复审 §4 的 5 处错误量法修复后新增断言的反向验证。

纪律「加断言必加变异」：本轮给 enclosure_inspection_card.py 加了两类断言——
  (A) 几何自洽断言（后壁窗包住连接器口/贯通槽、S19 护套零碰撞、键区让位深 = relief−drop、
      S18 卡扣厚与 plan 一致、四边单侧缝 = fit）；
  (B) 输出文本独立重算（写盘前校验：卡片不得再写 v5 的 9.44 宽口 / 10.19 全高槽 / z=9.3 台肩 /
      整面让位深 1.80 / 通道高 6.50 / 「游隙 ≤ x」）。
每条断言配一条变异：把 plan 或 build_out 改坏，生成器必须 exit 1 且不写盘。

判定口径（沿用 test_check_matrix_level.py）：语法错 = 变异构造问题算漏网；
运行期崩溃 = 判据移除的直接后果算抓到；行为与基线一字不变 = 等价变异，删并留记录。

用法：python enclosure_inspection_card_v6_selftest.py   退出码 0 = 全部符合预期
"""
import copy, json, os, shutil, subprocess, sys, tempfile

ROOT = r"D:/dianzi/嘉立创大赛/"
S = ROOT + "skills/keyboard-wish/scripts/enclosure_inspection_card.py"
E = ROOT + "examples/keyboard/evidence/05c_enclosure/v6/"
STK = ROOT + "skills/keyboard-wish/data/mechanical_stackup.json"
BASE = ["--plan", E + "plan_v6.json", "--build-out", E + "build_out.json",
        "--build-log", E + "build_log.txt", "--verify", E + "verify_step.json",
        "--meta", E + "inspection_card_meta.json", "--stackup", STK]

tmp = tempfile.mkdtemp()
ok = True
n = 0


def run(tag, out, **over):
    a = list(BASE)
    for k, v in over.items():
        a[a.index("--" + k) + 1] = v
    a += ["--out", out]
    r = subprocess.run([sys.executable, S] + a, capture_output=True, text=True, encoding="utf-8")
    wrote = os.path.exists(out)
    last = (r.stdout + r.stderr).strip().split("\n")[-1][:140]
    print("%-40s exit=%d wrote=%s  %s" % (tag, r.returncode, wrote, last))
    return r.returncode, wrote


def load(p):
    return json.load(open(p, encoding="utf-8"))


def dump(obj, p):
    json.dump(obj, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def dump_plan(obj, idx):
    """变异 plan 必须叫 plan_v6.json——生成器有「命令行 --plan 文件名须与 verify/meta 的 plan 同名」
    断言（2026-12-12 第 56 号教训），改名会被那条旧断言提前拦下，测不到本轮新增的几何断言。
    2026-12-13 首版自检就栽在这里：M1–M4/M6/M7/M9/M10 全部报「plan 不是同一版」而非新断言。"""
    d = os.path.join(tmp, "p%d" % idx)
    os.makedirs(d, exist_ok=True)
    pth = os.path.join(d, "plan_v6.json")
    dump(obj, pth)
    return pth.replace("\\", "/")


def expect_reject(tag, **over):
    """必须 exit 1 且不写盘。"""
    global ok, n
    n += 1
    rc, w = run(tag, tmp + "/m%d.md" % n, **over)
    good = (rc == 1 and not w)
    ok &= good
    if not good:
        print("   ^^ 预期「exit=1 且不写盘」，实际 exit=%d wrote=%s" % (rc, w))
    return good


def expect_reject_by(tag, keyword, **over):
    """必须 exit 1 且不写盘，且拒绝理由必须是 keyword 指向的新断言
    （否则说明被旧断言提前拦下，这条变异没有测到新判据）。"""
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
    print("%-40s exit=%d wrote=%s  %s" % (tag, r.returncode, wrote, last))
    good = (r.returncode == 1 and not wrote and keyword in msg)
    ok &= good
    if not good:
        print("   ^^ 预期「exit=1、不写盘、且理由含 %r」，实际 exit=%d wrote=%s" % (keyword, r.returncode, wrote))
    return good


# ---------------------------------------------------------------- 正例（v6 必须能生成）
n += 1
rc, w = run("baseline v6", tmp + "/ok_v6.md")
ok &= (rc == 0 and w)
if rc != 0:
    print("   ^^ v6 正例生成失败，后续变异无意义")

# ---------------------------------------------------------------- (A) 几何自洽断言的变异
# 每条都用 expect_reject_by 钉住拒绝理由——必须命中本轮新增的断言，
# 否则说明被「plan 文件名一致」那条旧断言提前拦下，变异没测到新判据（2026-12-13 首版即此问题）。
# M1 后壁让位窗收窄到包不住连接器口（x0 右移 2 mm）→ 护套仍会顶后壁
p = load(E + "plan_v6.json")
m = copy.deepcopy(p)
m["usb_boot_relief"]["x"][0] += 2.0
m["usb_boot_relief"]["width"] = m["usb_boot_relief"]["x"][1] - m["usb_boot_relief"]["x"][0]
expect_reject_by("M1 后壁窗包不住底壳连接器口", "后壁让位未包住底壳连接器口", plan=dump_plan(m, 1))

# M2 后壁让位窗收窄到包不住顶盖贯通槽（只动 x1，且保持仍包住底壳连接器口，
#    否则会先被 M1 那条断言拦下——2026-12-13 首版 M2 就与 M1 构造重叠，实际测的是 M1）
#    顶盖贯通槽 case x = [164.502, 174.696]；连接器口 case x = [164.879, 174.319]（更窄，被槽包含）。
#    要「包住槽但包不住口」做不到（槽比口宽），所以本条改为：x1 收到 173.0
#    → 仍包住连接器口右缘 174.319？否，173.0 < 174.319 → 会被 M1 拦。
#    结论：底壳口 ⊂ 顶盖槽，故「包住槽」必然「包住口」，M1 已完整覆盖该判据。
#    M2 改为验证【贯通槽判据本身】不恒真：把 plug_channel 加宽到超出后壁窗，
#    此时后壁窗仍包住连接器口，但包不住加宽后的槽 → 必须由 M2 那条断言拦下。
m = copy.deepcopy(p)
m["plug_channel"]["x"][0] -= 1.0          # 槽左缘外移 1 mm，仍在窗内
m["plug_channel"]["x"][1] += 2.0          # 槽右缘外移 2 mm，超出窗右缘 176.199
m["plug_channel"]["width"] = m["plug_channel"]["x"][1] - m["plug_channel"]["x"][0]
expect_reject_by("M2 顶盖贯通槽超出后壁窗", "后壁让位未包住顶盖贯通槽", plan=dump_plan(m, 2))

# M3 后壁让位下沿抬到壁顶之上 → 底壳段不贯通
m = copy.deepcopy(p)
m["usb_boot_relief"]["z_bottom_case"] = m["z"]["base_height"] + 0.5
expect_reject_by("M3 后壁窗下沿高于壁顶（底壳不贯通）", "底壳段开口不贯通", plan=dump_plan(m, 3))

# M4 后壁让位中心与连接器口中心错开
m = copy.deepcopy(p)
m["usb_boot_relief"]["usb_center_x_case"] += 1.0
expect_reject_by("M4 后壁窗中心与连接器口错开", "后壁让位中心与连接器口中心不一致", plan=dump_plan(m, 4))

# M5 建模 S19 报出护套与壳体相交（判据被绕过时的真实后果）
b = load(E + "build_out.json")
mb = copy.deepcopy(b)
mb["results"]["_S19"]["envelopes"]["12.35x6.5"]["lid_mm3"] = 3.2
dump(mb, tmp + "/m5_build.json")
expect_reject_by("M5 S19 护套包络与壳体相交", "护套包络与壳体相交", **{"build-out": tmp + "/m5_build.json"})

# M6 键区让位坑顶没跟着下沉（复现 v5：坑顶仍 11.10）
m = copy.deepcopy(p)
m["plate"]["key_relief_top_case"] = m["z"]["base_height"] + m["z"]["top_cover_relief_depth"]
expect_reject_by("M6 键区让位坑顶未随下沉（v5 复现）", "键区让位深 ≠ relief − drop", plan=dump_plan(m, 6))

# M7 键区卡扣工作厚 ≠ 定位板厚（坑顶降了但键面没降）
m = copy.deepcopy(p)
m["plate"]["key_plate_top_case"] = m["plate"]["key_relief_top_case"] + 1.2
expect_reject_by("M7 卡扣工作厚 ≠ 定位板厚", "键区卡扣工作厚 ≠ 定位板厚", plan=dump_plan(m, 7))

# M8 建模 S18 实测卡扣厚与 plan 不一致
mb = copy.deepcopy(b)
mb["results"]["_S18"]["ledge_thickness_measured"] = 1.38
dump(mb, tmp + "/m8_build.json")
expect_reject_by("M8 S18 实测卡扣厚与 plan 不符", "S18 实测卡扣厚与 plan 不一致", **{"build-out": tmp + "/m8_build.json"})

# M9 左挡块内端没按 fit 定位（单侧缝 0.35 ≠ 0.20）
m = copy.deepcopy(p)
for it in m["stops"]["items"]:
    if it["edge"] == "left":
        it["rect_case"][2] -= 0.15
expect_reject_by("M9 左挡块单侧缝 ≠ fit", "单侧缝 ≠ fit", plan=dump_plan(m, 9))

# M10 前边内壁没按 fit 定位（前向无约束间隙 ≠ 0.20）
m = copy.deepcopy(p)
m["outer"]["cavity"][1] += 0.1
expect_reject_by("M10 前内壁单侧缝 ≠ fit", "单侧缝 ≠ fit", plan=dump_plan(m, 10))

# ---------------------------------------------------------------- (B) 输出文本口径的变异
# 这类断言是对「写盘文本」的独立重算，变异方式是直接改生成器的模板字符串。
# 用 sed 式替换生成一份改坏的脚本副本再跑，证明断言确实能拦住旧口径。
src = open(S, encoding="utf-8").read()

def mutated_script(tag, old, new, keyword):
    """改坏生成器的模板串再跑。必须 exit 1、不写盘，且拒绝理由含 keyword。
    2026-12-13 补：原先只判 exit=1 且不写盘——若被【旧断言】提前拦下也算「通过」，
    等于没测到本轮新判据（首版 M1–M10 就栽在「plan 不是同一版」那条旧断言上）。
    所以文本类变异同样必须钉住拒绝理由。"""
    global ok, n
    n += 1
    if old not in src:
        print("%-40s **变异构造失败**：模板串不在脚本里" % tag)
        ok = False
        return
    pth = tmp + "/mut%d.py" % n
    open(pth, "w", encoding="utf-8").write(src.replace(old, new, 1))
    a = list(BASE) + ["--out", tmp + "/mut%d.md" % n]
    r = subprocess.run([sys.executable, pth] + a, capture_output=True, text=True, encoding="utf-8")
    wrote = os.path.exists(tmp + "/mut%d.md" % n)
    msg = (r.stdout + r.stderr).strip()
    last = msg.split("\n")[-1][:140]
    print("%-40s exit=%d wrote=%s  %s" % (tag, r.returncode, wrote, last))
    good = (r.returncode == 1 and not wrote and keyword in msg)
    ok &= good
    if not good:
        print("   ^^ 预期「exit=1、不写盘、且理由含 %r」，实际 exit=%d wrote=%s" % (keyword, r.returncode, wrote))


# M11 卡片退回 v5 底壳宽口量法（标题改回「宽」，参数仍是新值——检验语义级判据）
mutated_script("M11 5.1 退回「宽」而非「净宽 + 下沿」",
               'A("| 5.1 | USB-C 后壁开口（底壳段） | 净宽 %s',
               'A("| 5.1 | USB-C 开口（底壳段） | 宽 %s',
               "5.1 标称列未按 v6 后壁贯通窗给量法")

# M12 卡片退回 v5 顶盖全高槽量法（不区分外口/往内）
mutated_script("M12 5.2 退回「宽」不区分外口与往内",
               'A("| 5.2 | USB-C 贯通槽（顶盖段） | **外口**宽 %s',
               'A("| 5.2 | USB-C 贯通槽（顶盖段） | 宽 %s',
               "5.2 标称列未区分外口与往内收窄段")

# M13 5.2 删掉「分截面量」要求
mutated_script("M13 5.2 删掉分截面量",
               '**分截面量**：卡尺在 y ≥ %s 处量外口净宽',
               '卡尺在 y ≥ %s 处量外口净宽',
               "5.2 未要求分截面量")

# M14 5.4 把整面让位深当作键区让位深
mutated_script("M14 5.4 用整面让位深当键区让位深",
               'f(p["plate"]["key_relief_top_case"] - Hb, 2), f(Hb, 2), f(p["plate"]["key_relief_top_case"], 2),',
               'f(z["top_cover_relief_depth"], 2), f(Hb, 2), f(p["plate"]["key_relief_top_case"], 2),',
               "5.4 未写键区让位深")

# M15 5.7 退回「通道高 6.50」写法
# 2026-12-13 漏网教训：这条断言原先扫全文，被 v6.1 修订记录里的历史口径追溯满足。
# 改为只看 | 5.7 | 行后复测通过。
mutated_script("M15 5.7 退回通道高 6.50",
               'A("| 5.7 | 插头通道（后壁开顶） | 后壁开口高差 %s',
               'A("| 5.7 | 插头通道 | 高 %s',
               "5.7 未写后壁开口实际高差")

# M16 2.5 退回未标口径的「游隙 ≤ x」
mutated_script("M16 2.5 退回「游隙 ≤ x」",
               'A("| 2.5 | **板不能平移**（x/y） | **单侧**缝 %s',
               'A("| 2.5 | **板不能平移**（x/y） | 游隙 ≤ %s',
               "2.5 仍用未标明单侧/总行程")

# M17 / M18：行数断言的反向验证（5.4b / 5.4c 是本轮新增项，漏行等于漏检卡扣厚与非键区顶面）
mutated_script("M17 5.4b 卡扣工作厚度行丢失",
               'A("| 5.4b | **卡扣工作厚度**（键区定位板） | %s',
               'A("| 5.4d | **卡扣工作厚度**（键区定位板） | %s',
               "5.4/5.4b/5.4c 行数异常")

mutated_script("M18 5.4c 非键区顶面行丢失",
               'A("| 5.4c | 非键区顶面（屏侧/压条区） | z %s',
               'A("| 5.4e | 非键区顶面（屏侧/压条区） | z %s',
               "5.4/5.4b/5.4c 行数异常")

# M19：5.4c 漏写「不随键区下沉」——实测者会误读成整面下沉 0.12
mutated_script("M19 5.4c 漏写「不随键区下沉」",
               '| z %s（不随键区下沉） | 卡尺量屏窗旁顶面高度',
               '| z %s | 卡尺量屏窗旁顶面高度',
               "5.4c 非键区顶面未标")

shutil.rmtree(tmp)
print()
print("变异 %d 条（含 v6 正例 1 条）" % n)
print("ALL EXPECTED" if ok else "UNEXPECTED RESULT")
sys.exit(0 if ok else 1)
