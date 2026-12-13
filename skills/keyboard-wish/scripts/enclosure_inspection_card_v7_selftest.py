# -*- coding: utf-8 -*-
"""检验卡生成器 v7 变异：2026-12-13 ECR-008（顶盖 USB 槽改两段式）新增断言的反向验证。

纪律「加断言必加变异」：本轮给 enclosure_inspection_card.py 加了两类断言——
  (A) 几何自洽断言（盲坑段后沿接贯通段起点、盲坑顶距连接器顶 ≥ fit、剩余顶厚 ≥ min_feature、
      roof_left/depth 与 z_top_case 自洽、贯通段包住盲坑段、S20 四项实测与 plan 一致）；
  (B) 输出文本独立重算（写盘前校验：5.2 必须写「贯通段 + 盲坑段」「只挖背面」「分两段量」
      「必须连续无孔」，且不得再写 v6 的「往内收窄槽」口径）。

每条变异都钉住【拒绝理由】，防止被旧断言提前拦下而假通过（2026-12-13 首版 v6 自检的教训）。

用法：python enclosure_inspection_card_v7_selftest.py   退出码 0 = 全部符合预期
"""
import copy, json, os, shutil, subprocess, sys, tempfile

ROOT = r"D:/dianzi/嘉立创大赛/"
S = ROOT + "skills/keyboard-wish/scripts/enclosure_inspection_card.py"
E = ROOT + "Temp/jlc_contest/ecr008/"
STK = ROOT + "skills/keyboard-wish/data/mechanical_stackup.json"
BASE = ["--plan", E + "plan_v7.json", "--build-out", E + "build_v7_out.json",
        "--build-log", E + "build_v7/build_log.txt", "--verify", E + "verify_v7/verify_step.json",
        "--meta", E + "inspection_card_meta_v7.json", "--stackup", STK]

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
    print("%-42s exit=%d wrote=%s  %s" % (tag, r.returncode, wrote, last))
    return r.returncode, wrote


def load(p):
    return json.load(open(p, encoding="utf-8"))


def dump(obj, p):
    json.dump(obj, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def dump_plan(obj, idx):
    """变异 plan 必须叫 plan_v7.json——生成器有「命令行 --plan 文件名须与 verify/meta 的 plan 同名」
    断言（2026-12-12 第 56 号教训），改名会被那条旧断言提前拦下，测不到本轮新增的几何断言。"""
    d = os.path.join(tmp, "p%d" % idx)
    os.makedirs(d, exist_ok=True)
    pth = os.path.join(d, "plan_v7.json")
    dump(obj, pth)
    return pth.replace("\\", "/")


def expect_reject_by(tag, keyword, **over):
    """必须 exit 1、不写盘，且拒绝理由含 keyword（钉住本轮新断言）。"""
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


# ---------------------------------------------------------------- 正例（v7 必须能生成）
n += 1
rc, w = run("baseline v7", tmp + "/ok_v7.md")
ok &= (rc == 0 and w)
if rc != 0:
    print("   ^^ v7 正例生成失败，后续变异无意义")

# ---------------------------------------------------------------- (A) 几何自洽断言的变异
p = load(E + "plan_v7.json")
b = load(E + "build_v7_out.json")

# M1 盲坑段后沿与贯通段起点脱开（两段之间留 0.5 mm 缝 → 护套段进不去）
m = copy.deepcopy(p)
m["usb_boot_relief"]["lid_pocket"]["y"][1] -= 0.5
expect_reject_by("M1 盲坑段与贯通段脱开", "盲坑段后沿必须正好接贯通段起点", plan=dump_plan(m, 1))

# M2 盲坑段 y 区间反向（y0 > y1）
#   首版把 y 整体对调 → y1 变 70.39，被前一条「后沿必须正好接贯通段起点」先拦，没测到本条。
#   改为：保持 y1 = 77.95（不触发 M1），把 y0 推到 y1 之后 → 只触发「y 区间反向」。
m = copy.deepcopy(p)
lp = m["usb_boot_relief"]["lid_pocket"]
lp["y"][0] = lp["y"][1] + 1.0
expect_reject_by("M2 盲坑段 y 区间反向", "盲坑段 y 区间反向", plan=dump_plan(m, 2))

# M3 盲坑顶距连接器顶小于配合间隙（本体会顶进顶盖）
m = copy.deepcopy(p)
lp = m["usb_boot_relief"]["lid_pocket"]
lp["conn_clearance"] = 0.05
expect_reject_by("M3 盲坑顶间隙 < fit", "盲坑顶距连接器顶小于配合间隙", plan=dump_plan(m, 3))

# M4 盲坑挖穿顶面（剩余顶厚 < min_feature）
m = copy.deepcopy(p)
lp = m["usb_boot_relief"]["lid_pocket"]
lp["roof_left"] = 0.3
expect_reject_by("M4 剩余顶厚 < min_feature", "盲坑挖穿顶面", plan=dump_plan(m, 4))

# M5 roof_left 与 z_top_case 不自洽（只改 z_top_case，roof_left 不动）
m = copy.deepcopy(p)
m["usb_boot_relief"]["lid_pocket"]["z_top_case"] += 0.5
expect_reject_by("M5 roof_left 与 z_top_case 不自洽", "剩余顶厚与 z_top_case 不自洽", plan=dump_plan(m, 5))

# M6 depth_from_lid_bottom 与 z_top_case 不自洽
m = copy.deepcopy(p)
m["usb_boot_relief"]["lid_pocket"]["depth_from_lid_bottom"] += 0.4
expect_reject_by("M6 盲坑深与 z_top_case 不自洽", "盲坑深与 z_top_case 不自洽", plan=dump_plan(m, 6))

# M7 贯通段未包住盲坑段（护套进不去）
#   首版把 br.x[0] 右移 1.5 → 先被旧断言「后壁让位未包住顶盖贯通槽」拦下；
#   二版只收窄 plug_channel → 又被更早的「未包住底壳连接器口」拦下（那条用 usb.width）。
#   三版：usb / plug_channel 收到 0.6 宽、盲坑 1.0 宽（同心），
#   br.x[0] 取在「usb 左缘与盲坑左缘之间」→ 旧断言全满足（仍包住 usb 与 plug_channel），
#   唯一触发「贯通段未包住盲坑段」。
m = copy.deepcopy(p)
br_m7 = m["usb_boot_relief"]
lp = br_m7["lid_pocket"]
ox_m7 = m["outer"]["pcb_origin"][0]
cx = br_m7["usb_center_x_case"]
m["usb"]["width"] = 0.6
m["plug_channel"]["x"] = [round(cx - ox_m7 - 0.3, 3), round(cx - ox_m7 + 0.3, 3)]
m["plug_channel"]["width"] = 0.6
lp["x"] = [round(cx - 0.5, 3), round(cx + 0.5, 3)]
lp["width"] = 1.0
br_m7["x"] = [round(cx - 0.4, 3), round(cx + 0.9, 3)]        # x0 落在 usb 左缘(-0.3) 与盲坑左缘(-0.5) 之间
br_m7["width"] = round(br_m7["x"][1] - br_m7["x"][0], 3)
expect_reject_by("M7 贯通段未包住盲坑段", "贯通段未包住盲坑段", plan=dump_plan(m, 7))

# M8 建模 S20(a)：连接器本体包络撞顶盖
mb = copy.deepcopy(b)
mb["results"]["_S20"]["conn_hit_should_0"] = 2.5
dump(mb, tmp + "/m8_build.json")
expect_reject_by("M8 S20(a) 本体包络撞顶盖", "连接器本体包络撞顶盖", **{"build-out": tmp + "/m8_build.json"})

# M9 建模 S20(c)：实测顶厚与 plan 不一致
mb = copy.deepcopy(b)
mb["results"]["_S20"]["roof_thickness_measured"] = 1.2
dump(mb, tmp + "/m9_build.json")
expect_reject_by("M9 S20(c) 实测顶厚与 plan 不符", "S20(c) 实测顶厚与 plan 不一致", **{"build-out": tmp + "/m9_build.json"})

# M10 建模 S20(d)：贯通段被封住
mb = copy.deepcopy(b)
mb["results"]["_S20"]["thru_section_should_0"] = 1.8
dump(mb, tmp + "/m10_build.json")
expect_reject_by("M10 S20(d) 贯通段被封住", "贯通段被封住", **{"build-out": tmp + "/m10_build.json"})

# ---------------------------------------------------------------- (B) 输出文本口径的变异
src = open(S, encoding="utf-8").read()


def mutated_script(tag, old, new, keyword):
    """改坏生成器的模板串再跑。必须 exit 1、不写盘，且拒绝理由含 keyword。"""
    global ok, n
    n += 1
    if old not in src:
        print("%-42s **变异构造失败**：模板串不在脚本里" % tag)
        ok = False
        return
    pth = tmp + "/mut%d.py" % n
    open(pth, "w", encoding="utf-8").write(src.replace(old, new, 1))
    a = list(BASE) + ["--out", tmp + "/mut%d.md" % n]
    r = subprocess.run([sys.executable, pth] + a, capture_output=True, text=True, encoding="utf-8")
    wrote = os.path.exists(tmp + "/mut%d.md" % n)
    msg = (r.stdout + r.stderr).strip()
    last = msg.split("\n")[-1][:140]
    print("%-42s exit=%d wrote=%s  %s" % (tag, r.returncode, wrote, last))
    good = (r.returncode == 1 and not wrote and keyword in msg)
    ok &= good
    if not good:
        print("   ^^ 预期「exit=1、不写盘、且理由含 %r」，实际 exit=%d wrote=%s" % (keyword, r.returncode, wrote))


# M11 5.2 标题退回单段贯通槽写法（参数里仍带「盲坑段」字样——首版只判关键词存在，漏网）
mutated_script("M11 5.2 标题退回单段写法",
               'A("| 5.2 | USB-C 顶盖开口（**两段式**） | **贯通段**（后壁）宽 %s',
               'A("| 5.2 | USB-C 顶盖开口 | **贯通段**（后壁）宽 %s',
               "5.2 检查项名未标「两段式」")

# M12 5.2 漏写「只挖背面」（会被误读成顶面也有开口）
mutated_script("M12 5.2 漏写「只挖背面」",
               '**只挖背面**到 z %s，顶面保留厚 %s',
               '到 z %s，顶面保留厚 %s',
               "5.2 未写盲坑段只挖背面")

# M13 5.2 删掉「分两段量」
mutated_script("M13 5.2 删掉「分两段量」",
               '| **分两段量**：卡尺在 y ≥ %s 处量贯通口净宽',
               '| 卡尺在 y ≥ %s 处量贯通口净宽',
               "5.2 未要求分两段量")

# M14 5.2 删掉「顶面必须连续无孔」（两段式的核心判据）
mutated_script("M14 5.2 删掉「必须连续无孔」",
               '顶面在 y %s–%s 段**必须连续无孔**；',
               '顶面在 y %s–%s 段；',
               "5.2 未判「盲坑段顶面必须连续无孔」")

# M15 5.2 退回 v6「往内收窄槽」口径（v7 该段已是背面盲坑）
#   首版替换串多写了 %s 占位 → 参数个数不匹配，TypeError 掩盖了判据。
#   改为只把「**贯通段**（后壁）」换成含「往内」且占位个数不变的写法。
mutated_script("M15 5.2 退回 v6「往内收窄」口径",
               '**贯通段**（后壁）宽 %s，y %s → 外壳后缘，贯穿顶盖；**盲坑段**',
               '**贯通段**宽 %s，y %s → 外壳后缘；**往内**收窄段；**盲坑段**',
               "5.2 仍写 v6「往内收窄槽」口径")

shutil.rmtree(tmp)
print()
print("变异 %d 条（含 v7 正例 1 条）" % n)
print("ALL EXPECTED" if ok else "UNEXPECTED RESULT")
sys.exit(0 if ok else 1)
