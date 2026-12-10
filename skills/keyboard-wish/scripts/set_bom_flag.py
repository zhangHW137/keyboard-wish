#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把「不进 BOM」的器件（测试盘等）的 Add into BOM 关掉，并回读确认。

为什么单独一个脚本（2026-12-09 教训）：
  1. `Add into BOM` / `Convert to PCB` 不是器件实例上的属性键。它存在 DEVICE 子文档的
     META.attributes 里（.esch2 明文可见：`"Add into BOM":"yes"`），实例上没有对应 ATTR 记录。
     所以 `sch_SourcePrimitiveAttribute.update({key:"Add into BOM"})` 必然报
     `ATTRIBUTE_KEY_NOT_FOUND`——不是调用姿势问题，是入口错了。
  2. 正确入口是器件图元的 `ISCH_PrimitiveComponent.setState_AddIntoBom(false)`（beta）。
     它是异步模式接口：`c.toAsync(); c.setState_AddIntoBom(false); await c.done();`
  3. 图元接口只对【已打开 + 已就绪 + 已激活】的图页生效 → 先 ensure_sch_active。
  4. ⚠ 图元接口的写入【不会自动落盘】（2026-12-09 判别实验）：
       setState_AddIntoBom(false)+done() → 画布读到 false、waitForAllDocsConsistent ok、
       waitForPersistReady ok（pendingDocs 空）—— 但磁盘 md5 一字不变，关会话后改动丢失。
       再调一次 sch_Document.save() → 1 秒内 md5 变化。
     结论：waitForPersistReady 只覆盖 Source 接口的写入；图元接口改动后必须显式 save()，
     并且【磁盘 md5 变化才是成功判据】—— 返回值与屏障都不算。本脚本因此把 --esch2 设为必填。

安全闸：
  - 目标位号必须 ⊆ 计划的 non_bom 位号集合（从 BOM 计划文件读）。计划里没有 non_bom 段就不允许关任何东西。
  - 关之前先把全部 part 的 (ref, bom, pcb) 读一遍存档；关之后重新 getAll 读回，逐颗比对：
      目标 → bom 必须 false；非目标 → bom 必须与关之前一致（不许误伤）。
  - 落盘链：waitForAllDocsConsistent（画布=源）→ sch_Document.save()（写文件）→ 轮询磁盘 md5 变化。
    waitForPersistReady 仍记录但【不作为判据】（对图元写入它恒 ok 却不落盘）。
  - 磁盘判据：--esch2 指向目标图页文件，运行前记 md5，save 后最多等 30s 必须变化；不变 → 退出码 1。
    例外（幂等）：本次没有任何器件需要改（目标本来就已全部 false，done 为空）→ 不要求 md5 变化。
    实测 sch_Document.save() 在无脏改动时不重写文件——所以 md5 判据是严格的「内容变了」，
    不会因为 save 本身而虚假通过。

用法：
  python set_bom_flag.py --session <id> --plan bom_v1.json --esch2 <P1.esch2> [--out 返回.json] [--dry-run]
      --dry-run 只打印将要关闭的位号与当前状态，不写（此时 --esch2 可省）。
退出码：0 成功（回读通过 且 磁盘 md5 已变化）；1 失败（回读不符 / save 返回 false / md5 不变）；
        2 输入或参数错误。
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import pathlib
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import CliError, find_cli, invoke  # noqa: E402
from ensure_sch_active import ensure_sch_active  # noqa: E402

JS_READ = r"""
const a = __CLI__.args;
const cs = (await eda.sch_PrimitiveComponent.getAll()) || [];
const out = [];
for (const c of cs) {
  if (c.componentType !== "part") continue;
  out.push({ref: c.getState_Designator(), pid: c.getState_PrimitiveId(),
            bom: c.getState_AddIntoBom(), pcb: c.getState_AddIntoPcb()});
}
return out;
"""

JS_WRITE = r"""
const a = __CLI__.args;
// 哨兵：写之前先证明 projectId 在本会话有效（工作副本路径派生出新 projectId，旧值会 PROJECT_NOT_FOUND）
const ps = await eda.sch_SourceDocument.getPersistState({projectId: a.projectId});
if (!ps || ps.ok === false) return { abort: "projectId 无效：" + JSON.stringify(ps && ps.error).slice(0, 150) };
const cs = (await eda.sch_PrimitiveComponent.getAll()) || [];
const done = [], skipped = [];
for (const c of cs) {
  if (c.componentType !== "part") continue;
  const ref = c.getState_Designator();
  if (!a.refs.includes(ref)) continue;
  const pid = c.getState_PrimitiveId();
  if (c.getState_AddIntoBom() === false) { skipped.push({ref: ref, pid: pid, why: "已经是 false"}); continue; }
  const ac = c.toAsync();
  ac.setState_AddIntoBom(false);
  await ac.done();
  done.push({ref: ref, pid: pid});
}
const barrier = await eda.sch_Document.waitForAllDocsConsistent();
const persist = await eda.sch_SourceDocument.waitForPersistReady({projectId: a.projectId, timeoutMs: 60000});
// 图元写入不自动落盘（见模块说明第 4 条）——必须显式 save
const saved = await eda.sch_Document.save();
return { done: done, skipped: skipped, barrier: barrier, persist: persist, saved: saved };
"""

JS_PID = r"""
for (;;) {
  const info = await eda.dmt_Project.getCurrentProjectInfo();
  if (info && info.uuid) return info.uuid;
  await new Promise(r => setTimeout(r, 1000));
}
"""


def non_bom_refs(plan: dict) -> set:
    """BOM 计划里登记为 non_bom 的位号集合。空集合 = 计划没登记，调用方必须拒跑。"""
    out = set()
    for p in plan.get("non_bom", []) or []:
        for d in p.get("designators") or []:
            out.add(str(d).strip())
    return out


def diff_flags(before: list, after: list, targets: set) -> dict:
    """纯函数：比对关前/关后读回。
    - 目标位号：after.bom 必须是 False（关之前是什么不管，幂等）
    - 非目标位号：after.bom 必须与 before.bom 完全一致（防误伤）；after.pcb 同样不许变
    - 任何一颗在 before 有、after 没有（或反过来）→ 列为 missing
    返回 {ok, problems:[...], changed:[...]}"""
    b = {x["ref"]: x for x in before}
    a = {x["ref"]: x for x in after}
    problems, changed = [], []
    for ref in sorted(set(b) | set(a)):
        if ref not in a:
            problems.append({"ref": ref, "why": "关后读回缺失"}); continue
        if ref not in b:
            problems.append({"ref": ref, "why": "关后多出器件"}); continue
        if ref in targets:
            if a[ref].get("bom") is not False:
                problems.append({"ref": ref, "why": "目标件 Add into BOM 仍非 false", "bom": a[ref].get("bom")})
            if b[ref].get("bom") != a[ref].get("bom"):
                changed.append(ref)
        else:
            if b[ref].get("bom") != a[ref].get("bom"):
                problems.append({"ref": ref, "why": "非目标件 bom 被改动", "before": b[ref].get("bom"), "after": a[ref].get("bom")})
        if b[ref].get("pcb") != a[ref].get("pcb"):
            problems.append({"ref": ref, "why": "Convert to PCB 被改动", "before": b[ref].get("pcb"), "after": a[ref].get("pcb")})
    return {"ok": not problems, "problems": problems, "changed": changed}


def selftest() -> int:
    """变异测试：每个断言都要有一个坏样本让它触发。

    2026-12-10 补 B9/B10：原 8 条全是 diff_flags 纯函数层，测不到 main() 里的
    `sys.stdout = io.TextIOWrapper(...)`（第 39 个缺陷：io 没 import → NameError）。
    """
    before = [{"ref": "TP1", "pid": "1", "bom": True, "pcb": True},
              {"ref": "TP2", "pid": "2", "bom": True, "pcb": True},
              {"ref": "U2", "pid": "3", "bom": True, "pcb": True}]
    good_after = [{"ref": "TP1", "pid": "1", "bom": False, "pcb": True},
                  {"ref": "TP2", "pid": "2", "bom": False, "pcb": True},
                  {"ref": "U2", "pid": "3", "bom": True, "pcb": True}]
    T = {"TP1", "TP2"}
    cases = []

    r = diff_flags(before, good_after, T); cases.append(("正例：目标关、非目标不动 → ok", r["ok"], True))
    bad = json.loads(json.dumps(good_after)); bad[0]["bom"] = True
    r = diff_flags(before, bad, T); cases.append(("变异1：目标 TP1 仍 true → 失败", r["ok"], False))
    bad = json.loads(json.dumps(good_after)); bad[2]["bom"] = False
    r = diff_flags(before, bad, T); cases.append(("变异2：非目标 U2 被误关 → 失败", r["ok"], False))
    bad = json.loads(json.dumps(good_after)); bad[1]["pcb"] = False
    r = diff_flags(before, bad, T); cases.append(("变异3：TP2 Convert to PCB 被改 → 失败", r["ok"], False))
    bad = json.loads(json.dumps(good_after)); bad = [x for x in bad if x["ref"] != "U2"]
    r = diff_flags(before, bad, T); cases.append(("变异4：U2 关后缺失 → 失败", r["ok"], False))
    bad = json.loads(json.dumps(good_after)) + [{"ref": "X9", "pid": "9", "bom": True, "pcb": True}]
    r = diff_flags(before, bad, T); cases.append(("变异5：关后多出 X9 → 失败", r["ok"], False))
    # 恒真识别：before == after 且目标本来就 False → ok 且 changed 为空（幂等）
    same = [{"ref": "TP1", "pid": "1", "bom": False, "pcb": True}]
    r = diff_flags(same, json.loads(json.dumps(same)), {"TP1"}); cases.append(("幂等：已关再关 → ok 且 changed 空", r["ok"] and r["changed"] == [], True))
    # 空集合不是恒真：没有 non_bom 时 targets 为空 → 任何 bom 变化都算误伤
    bad = json.loads(json.dumps(before)); bad[0]["bom"] = False
    r = diff_flags(before, bad, set()); cases.append(("变异6：targets 空时 TP1 被关 → 视为误伤", r["ok"], False))

    # ---- B9/B10：main() 层（selftest 早退分支永远走不到 stdout 那几行，必须单独测） ----
    # 第 39 个缺陷（scan_undefined.py 发现）：main() 用 io 但 import 区没有 io → NameError。
    # 8/8 全绿是因为 --selftest 在 parse_args 之后就 return，压根到不了那行。
    # 第 41 个缺陷（B10 挖出）：即使补了 import，`sys.stdout = io.TextIOWrapper(...)`
    # 换掉对象后旧 wrapper 被 GC 会 close 底层 buffer → 同进程后续 print 抛
    # ValueError: I/O operation on closed file。正确写法是 reconfigure（原地改，不换对象）。
    #
    # B9 的判据是【main() 里不得替换 sys.stdout 对象】—— 不是「import 区有 io」。
    # 后者修完第 41 个缺陷后已恒真（import 还在但 main 不再用），是伪断言；
    # 按纪律「恒真断言要换成有判别力的」，改查赋值形态。配套变异 MB1。
    _src = pathlib.Path(__file__).read_text(encoding="utf-8")
    # 判据：不得出现 `sys.stdout = io.`（换对象 = 第 41 个缺陷形态）。
    # 不查裸 `sys.stdout = `：B10 自己的 finally 有 `sys.stdout = _stdout_bak`（还原，不是缺陷）。
    _assigns_stdout = [ln for ln in _src.splitlines()
                       if ln.strip().startswith("sys.stdout = io.")]
    cases.append(("B9 main() 不得替换 sys.stdout 对象（第 41 个缺陷：旧 wrapper 被 GC 会 close buffer）",
                  len(_assigns_stdout), 0))

    # B10：真跑 main()，用 --dry-run + 假 plan，断言【不是 NameError】
    #   缺 --session/--plan 时 argparse 的 ap.error() 会 SystemExit(2)，也碰不到 io；
    #   所以这里必须给齐参数，让它真的走到 reconfigure 那几行（stdout 处理区）。
    # 假 plan 必须是【真文件】：给不存在的路径会在 read_text 抛 FileNotFoundError，
    # 那是用例自己构造错，不是被测代码的问题。
    _td = pathlib.Path(tempfile.mkdtemp(prefix="kw_bomflag_"))
    _plan = _td / "plan.json"
    _plan.write_text(json.dumps({"non_bom": [{"designators": ["TP1"]}]},
                                ensure_ascii=False), encoding="utf-8")
    _rc, _err = None, ""
    _stdout_bak = sys.stdout
    try:
        import contextlib as _ctx
        _buf = io.StringIO()
        with _ctx.redirect_stderr(_buf):
            # --dry-run 仍会走 ensure_sch_active（真调 EDA）→ 找不到 lceda-pro 或会话
            # 失败时 rc 2。关键是【走到 io 那行之后】不 NameError。
            _rc = main(["--session", "__nonexistent__", "--plan", str(_plan), "--dry-run"])
        _err = _buf.getvalue()
    except NameError as exc:
        # 只收 NameError —— 正是第 39 个缺陷的形态。其它异常照常冒出来，
        # 否则「B10 自己崩了」会被误当成通过。
        _rc, _err = "NameError", str(exc)
    except SystemExit as exc:
        _rc, _err = "SystemExit", str(exc)
    finally:
        sys.stdout = _stdout_bak
        import shutil as _sh
        _sh.rmtree(_td, ignore_errors=True)
    _ok_b10 = (_rc in (0, 1, 2)) and "NameError" not in str(_rc) and "NameError" not in _err
    cases.append(("B10 main() 真跑（--dry-run）：不得 NameError（rc 必须是 0/1/2）",
                  _ok_b10, True))

    n_ok = 0
    for name, got, want in cases:
        flag = "PASS" if got == want else "FAIL"
        if got == want: n_ok += 1
        print(f"  [{flag}] {name}  (got ok={got})")
    print(f"selftest {n_ok}/{len(cases)}")
    return 0 if n_ok == len(cases) else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", default=None)
    ap.add_argument("--plan", default=None, help="BOM 计划（含 non_bom 段）")
    ap.add_argument("--esch2", default=None, help="目标图页磁盘文件，用于 md5 落盘判据（非 dry-run 必填）")
    ap.add_argument("--md5-wait-s", type=int, default=30, help="save 后等磁盘 md5 变化的最长秒数")
    ap.add_argument("--out", default=None)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)
    if ns.selftest:
        return selftest()
    if not ns.session or not ns.plan:
        ap.error("--session 与 --plan 必填（或 --selftest）")
    if not ns.dry_run and not ns.esch2:
        ap.error("非 --dry-run 必须给 --esch2（磁盘 md5 是唯一落盘判据，见模块说明第 4 条）")
    # 第 41 个缺陷（2026-12-10 B10 用例挖出）：旧写法
    #     sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    # 有两个问题：① io 没 import 时 NameError（第 39 个缺陷）；
    # ② 换掉对象后旧 wrapper 无引用被 GC，TextIOWrapper.__del__ 会 close 底层 buffer
    #    → 同进程内后续任何 print 抛 ValueError: I/O operation on closed file。
    #    脚本被当模块调用（如 selftest 里的 B10）或被别的脚本 import 时必然踩到。
    # 改用 reconfigure：原地改编码，不换对象、不 close。
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        # 非 TextIOWrapper（如被 redirect 到 StringIO）时没有 reconfigure，忽略即可
        pass
    plan = json.loads(Path(ns.plan).read_text(encoding="utf-8"))
    targets = non_bom_refs(plan)
    if not targets:
        print("✗ 计划里没有 non_bom 段或 designators 为空——不允许关任何器件的 BOM 标志", file=sys.stderr)
        return 2
    # 1) 激活图页
    try:
        st = ensure_sch_active(find_cli(ns.cli), ns.session, page_name="P1")
    except CliError as e:
        print(str(e), file=sys.stderr); return 1
    print(f"图页激活 parts={st['parts']} wires={st['wires']}")
    # 2) 读前
    before = invoke(find_cli(ns.cli), ns.session, JS_READ, args={}, timeout_ms=60000)
    if not isinstance(before, list) or not before:
        print("✗ 读前状态失败", file=sys.stderr); return 1
    cli = find_cli(ns.cli)
    pid = invoke(cli, ns.session, JS_PID, args={}, timeout_ms=90000)
    project_id = pid if isinstance(pid, str) and pid else None
    if not project_id:
        print("✗ 取不到 projectId", file=sys.stderr); return 1
    # 3) 安全闸
    present = {x["ref"] for x in before}
    missing = sorted(targets - present)
    if missing:
        print(f"✗ 计划 non_bom 位号在图上不存在：{missing}", file=sys.stderr); return 1
    md5_before = None
    if ns.esch2:
        md5_before = hashlib.md5(Path(ns.esch2).read_bytes()).hexdigest()
        print(f"磁盘 md5(before) {md5_before[:8]}")
    # 4) 写
    if ns.dry_run:
        rows = [{k: x[k] for k in ("ref", "bom", "pcb")} for x in before if x["ref"] in targets]
        print(json.dumps({"dry_run": True, "targets": sorted(targets), "current": rows}, ensure_ascii=False, indent=1))
        return 0
    res = invoke(cli, ns.session, JS_WRITE, args={"refs": sorted(targets), "projectId": project_id}, timeout_ms=180000)
    if not isinstance(res, dict) or res.get("abort"):
        print("✗ 写入被拒/失败：" + json.dumps(res, ensure_ascii=False)[:600], file=sys.stderr); return 1
    # 5) 读后 + 比对
    after = invoke(cli, ns.session, JS_READ, args={}, timeout_ms=60000)
    d = diff_flags(before, after, targets)
    bar_ok = isinstance(res.get("barrier"), dict) and res["barrier"].get("ok") is True
    save_ok = res.get("saved") is True
    md5_after, waited = md5_before, 0
    if md5_before is not None:
        for i in range(ns.md5_wait_s):
            md5_after = hashlib.md5(Path(ns.esch2).read_bytes()).hexdigest()
            if md5_after != md5_before: waited = i + 1; break
            time.sleep(1)
    n_done = len(res.get("done") or [])
    md5_ok = md5_before is not None and (md5_after != md5_before or n_done == 0)
    ok = d["ok"] and bar_ok and save_ok and md5_ok
    report = {"ok": ok, "targets": sorted(targets), "done": res.get("done"), "skipped": res.get("skipped"),
              "changed": d["changed"], "problems": d["problems"],
              "barriers": {"barrier": res.get("barrier"), "persistRecorded": res.get("persist"), "saved": res.get("saved")},
              "disk": {"esch2": str(ns.esch2), "md5_before": md5_before, "md5_after": md5_after,
                       "changed": md5_after != md5_before, "required": n_done > 0, "ok": md5_ok, "waitedS": waited},
              "note": "waitForPersistReady 对图元写入恒 ok 却不落盘——只记录；落盘判据是 sch_Document.save() 后磁盘 md5 变化"}
    if ns.out:
        Path(ns.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"报告 → {ns.out}")
    if not ok:
        for p in d["problems"]:
            print(f"  ✗ {p['ref']:<5} {p['why']}  {json.dumps({k: v for k, v in p.items() if k not in ('ref', 'why')}, ensure_ascii=False)}")
        if not bar_ok: print("  ✗ 屏障 waitForAllDocsConsistent 不 ok：" + json.dumps(res.get("barrier"), ensure_ascii=False)[:300])
        if not save_ok: print("  ✗ sch_Document.save() 未返回 true：" + json.dumps(res.get("saved"), ensure_ascii=False))
        if not md5_ok: print(f"  ✗ 写了 {n_done} 颗但磁盘 md5 在 {ns.md5_wait_s}s 内未变化（改动未落盘）")
        print(f"✗ 失败：关闭 {len(res.get('done') or [])} 颗，回读问题 {len(d['problems'])} 处")
        return 1
    print(f"关闭 BOM 标志：{d['changed']}（本次实际改动）；skipped={len(res.get('skipped') or [])}")
    print(f"回读比对通过（目标 false、非目标不变、PCB 标志不变）；save()=true")
    if n_done == 0:
        print(f"幂等：目标本已全部 false，无需改动（磁盘 md5 {md5_before[:8]} 不变，符合预期）")
    else:
        print(f"磁盘 md5 {md5_before[:8]} → {md5_after[:8]}（+{waited}s）")
    print("成功 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
