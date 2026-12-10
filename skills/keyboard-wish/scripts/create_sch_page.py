#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在原理图里建页并改名（幂等）：已存在同名页则不建、只回读。

为什么需要（2026-12-09）：
  矩阵区单独一页后，工作副本只有 P1。重建前必须先把 P2 建出来，否则 rebuild 第二页会
  PROJECT_NOT_FOUND / 放到 P1 上。之前这件事是探针里的一段一次性 JS（Temp 留档 p2/p3），
  没有可重复调用的脚本。

接口事实（doc api 核过，2026-12-09）：
  createSchematicPage(schematicUuid) -> string | undefined     # 建页，返回图页 uuid
  modifySchematicPageName(pageUuid, name) -> boolean           # 改名，参数顺序是 (uuid, name)
  getSchematicPageInfo(pageUuid) -> IDMT_SchematicPageItem     # 回读
  getAllSchematicPagesInfo() -> Array<IDMT_SchematicPageItem>   # 全工程清单
  dmt_Project.waitForReady(projectUuid?, timeoutMs?) -> boolean # 工程树就绪
  ⚠ 工程树是【强制异步刷新】的：建页/改名后立即读会拿到旧名称或旧列表。
    官方文档要求先 waitForReady 再回读；上一轮 p3 探针实测「改名返回 false」——所以
    【返回值不算证据，一律回读核对】。

幂等语义（关键）：
  已存在同名页 -> 不建、不改名，只回读并报 uuid。这样重放脚本可以无条件先跑本脚本，
  不用人工判断「P2 建过没有」。
  改名可能【失败也可能被归一化成小写】（官方示例按不区分大小写比较）——回读按大小写不敏感比。

用法：
  python create_sch_page.py --session <id> --schematic Schematic1 --name P2 [--out 返回.json]
退出码：0 目标页已存在且回读一致；1 建页或改名后回读不符；2 调用失败 / 原理图找不到。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import find_cli, invoke  # noqa: E402

JS = r"""
const a = __CLI__.args;
const out = {steps: []};
const msg = e => String(e && e.message || e).slice(0, 300);
const sleep = ms => new Promise(r => setTimeout(r, ms));
const waitTree = async () => { try { return await eda.dmt_Project.waitForReady(undefined, a.timeoutMs || 30000); }
                               catch (e) { out.steps.push({step: 'waitForReady', error: msg(e)}); return false; } };
const listPages = async () => { try { return (await eda.dmt_Schematic.getAllSchematicPagesInfo()) || []; }
                                catch (e) { out.steps.push({step: 'listPages', error: msg(e)}); return []; } };
const want = String(a.name || '');
const wantLower = want.toLowerCase();

// 1) 工程树就绪 + 拿图页清单（工程刚打开头几秒为空是时序，不是「没有图页」）
await waitTree();
let pages = [];
for (let i = 0; i < 20; i++) {
  pages = await listPages();
  if (pages.length) break;
  await sleep(1000);
}
out.pagesBefore = pages.map(p => ({uuid: p.uuid, name: p.name}));

// 2) 定位原理图 uuid（按名称；不给名字就用第一张原理图）
//    M-15：必须在幂等判断【之前】取到 —— 否则「同名页已存在」判据只看全工程，
//    另一张原理图里的同名页会被误当成目标页，返回一个属于别张原理图的 uuid。
let schUuid = null;
try {
  const all = (await eda.dmt_Schematic.getAllSchematicsInfo()) || [];
  out.schematics = all.map(s => ({uuid: s.uuid, name: s.name}));
  if (a.schematicName) schUuid = (all.find(s => s.name === a.schematicName) || {}).uuid || null;
  else if (all.length) schUuid = all[0].uuid;
} catch (e) { out.steps.push({step: 'getAllSchematicsInfo', error: msg(e)}); }
if (!schUuid) { out.error = '找不到原理图 ' + (a.schematicName || '(任意)'); return out; }
out.schematicUuid = schUuid;

// 3) 幂等：【本原理图内】已有同名页就不建
//    判据 = 页名（大小写不敏感，官方示例如此）且 该页所属原理图 == 目标原理图。
//    页的 schematicUuid 取自 getSchematicPageInfo（清单项里没有这个字段）。
const cands = pages.filter(p => String(p.name || '').toLowerCase() === wantLower);
out.sameNameInOtherSchematic = [];
let hit = null, hitInfo = null;
for (const c of cands) {
  let info = null;
  try { info = await eda.dmt_Schematic.getSchematicPageInfo(c.uuid); }
  catch (e) { out.steps.push({step: 'getSchematicPageInfo', uuid: c.uuid, error: msg(e)}); }
  const owner = info && (info.schematicUuid || info.schematicUUID || null);
  if (owner && owner !== schUuid) {
    // 同名页属于【别的】原理图 —— 不能当命中，记下来继续找
    out.sameNameInOtherSchematic.push({uuid: c.uuid, name: c.name, schematicUuid: owner});
    continue;
  }
  hit = c; hitInfo = info; break;
}
if (hit) {
  out.existed = true;
  out.uuid = hit.uuid;
  out.name = hit.name;
  out.verified = !!hitInfo && String(hitInfo.name || '').toLowerCase() === wantLower;
  out.verifiedName = hitInfo && hitInfo.name;
  // L-07：回读页名与 --name 大小写不同 → 显式报出，不静默当成功。
  // （ensure_sch_active 用 === 敏感比较；建页若接受 p2==P2，后续激活必失败）
  out.caseExact = !!hitInfo && String(hitInfo.name || '') === want;
  return out;
}

// 4) 建页 -> 等就绪 -> 清单里出现 -> 改名 -> 等就绪 -> 回读
let newUuid = null;
try { newUuid = await eda.dmt_Schematic.createSchematicPage(schUuid); }
catch (e) { out.error = 'createSchematicPage 异常：' + msg(e); return out; }
out.created = newUuid || null;
if (!newUuid) { out.error = 'createSchematicPage 返回空（建页失败）'; return out; }

await waitTree();
let after = [];
for (let i = 0; i < 20; i++) {
  after = await listPages();
  if (after.some(p => p.uuid === newUuid)) break;
  await sleep(1000);
}
out.inListAfterCreate = after.some(p => p.uuid === newUuid);

// 改名最多试 a.tries 次：返回 false 也可能只是异步没刷，所以每次都 waitForReady + 回读
out.renameAttempts = [];
for (let t = 1; t <= (a.tries || 3); t++) {
  let ret = null, err = null;
  try { ret = await eda.dmt_Schematic.modifySchematicPageName(newUuid, want); }
  catch (e) { err = msg(e); }
  const ready = await waitTree();
  let info = null;
  try { info = await eda.dmt_Schematic.getSchematicPageInfo(newUuid); } catch (e) { err = err || msg(e); }
  const got = info && String(info.name || '');
  const verified = !!info && got.toLowerCase() === wantLower;
  out.renameAttempts.push({try: t, ret: ret, error: err, ready: ready, readBack: got, verified: verified});
  if (verified) break;
  await sleep(1500);
}
const last = out.renameAttempts[out.renameAttempts.length - 1] || {};
out.uuid = newUuid;
out.name = last.readBack || null;
out.verified = !!last.verified;
// L-07：页名被 EDA 归一化（如 P2 -> p2）时，--name 与回读大小写不同。
// 必须显式暴露：ensure_sch_active 用 === 敏感比较，大小写不一致会让后续整条链断。
out.caseExact = !!last.readBack && String(last.readBack) === want;
return out;
"""


def main(argv=None) -> int:
    if "--selftest" in (list(sys.argv[1:]) if argv is None else list(argv)):
        return _selftest()
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--name", required=True, help="目标图页名，如 P2")
    ap.add_argument("--schematic", default=None, help="原理图名（默认取第一张）")
    ap.add_argument("--out", default=None)
    ap.add_argument("--tries", type=int, default=3, help="改名重试次数（异步刷新，可能要几次）")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)
    if not ns.name.strip():
        print("--name 不能为空", file=sys.stderr)
        return 2
    # L-06（2026-12-10）：JS 侧是 `a.tries || 3` —— 给 0 会被兜底成 3。用户显式写
    # `--tries 0`（想「只试一次不重试」）反而试 3 次，与意图相反。
    # 在 Python 侧直接判输入错误；JS 的 `|| 3` 保留，只防 args 缺字段。
    if ns.tries < 1:
        print("输入错误：--tries 必须 >= 1（给了 %d）。"
              "旧行为会被 JS 的 `|| 3` 兜底成 3 次，与你的意图相反" % ns.tries,
              file=sys.stderr)
        return 2
    args = {"name": ns.name, "schematicName": ns.schematic, "tries": ns.tries}
    try:
        r = invoke(find_cli(ns.cli), ns.session, JS, args=args, timeout_ms=180000)
    except Exception as exc:  # noqa: BLE001
        print("调用失败：" + str(exc), file=sys.stderr)
        return 2
    if ns.out:
        Path(ns.out).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    if r.get("error"):
        print("失败：" + r["error"], file=sys.stderr)
        return 2
    if r.get("existed"):
        # M-15：同名页在【别张原理图】里时不再当命中（JS 已过滤），这里只做汇报。
        _other = r.get("sameNameInOtherSchematic") or []
        if _other:
            print("注意：其它原理图里也有同名页（已排除，未当作命中）：%s"
                  % ", ".join("%s@%s" % (x.get("name"), x.get("schematicUuid")) for x in _other))
        print("页 %s 已存在（uuid %s），未改动；回读 %s" % (
            r.get("name"), r.get("uuid"), "一致" if r.get("verified") else "不一致 ✗"))
        # L-07：回读页名与 --name 大小写不同 → rc 1（不静默当成功）。
        # ensure_sch_active 用 === 敏感比较，大小写不一致会让后续整条链断。
        if r.get("verified") and not r.get("caseExact"):
            print("⚠ 页名大小写与 --name 不一致：要求 %r，实际 %r —— "
                  "ensure_sch_active 是大小写敏感比较，后续激活会找不到该页"
                  % (ns.name, r.get("name")), file=sys.stderr)
            return 1
        return 0 if r.get("verified") else 1
    print("建页 uuid %s（原理图 %s）" % (r.get("uuid"), r.get("schematicUuid")))
    print("  建页后出现在清单：%s" % ("是" if r.get("inListAfterCreate") else "否 ✗"))
    for a in (r.get("renameAttempts") or []):
        print("  改名第 %d 次：返回 %s  就绪 %s  回读 %r  %s" % (
            a["try"], a["ret"], a["ready"], a["readBack"], "一致" if a["verified"] else "不一致"))
    ok = bool(r.get("verified")) and bool(r.get("inListAfterCreate"))
    # L-07：页名被 EDA 归一化（如 P2 -> p2）时 caseExact=false → 不算成功。
    if r.get("verified") and not r.get("caseExact"):
        print("⚠ 页名大小写与 --name 不一致：要求 %r，实际 %r —— "
              "ensure_sch_active 是大小写敏感比较，后续激活会找不到该页"
              % (ns.name, r.get("name")), file=sys.stderr)
        ok = False
    print("结果：", "成功 ✅（回读一致）" if ok else "未成功 ❌")
    return 0 if ok else 1


def _selftest() -> int:
    """登记式自测（2026-12-10 #59）：分母 = 登记条数。

    覆盖 Python 侧判据：L-06（--tries<1 → rc 2）、L-07（caseExact=false → rc 1）、
    M-15（别张原理图同名页 → 不当命中）。
    JS 侧判据见 js/create_sch_page_selftest.js（CP1–CP12）。
    """
    cases = []

    def case(name, fn):
        cases.append((name, fn))

    real_invoke = invoke

    def with_ret(ret):
        global invoke
        invoke = lambda cli, session, code, args=None, timeout_ms=None: ret  # noqa: E731

    def restore():
        global invoke
        invoke = real_invoke

    # ---- L-06：--tries < 1 是输入错误 ----
    def _cs1():
        import contextlib as _ctx
        import io as _io
        _buf = _io.StringIO()
        with _ctx.redirect_stderr(_buf):
            rc = main(["--session", "S", "--name", "P2", "--tries", "0"])
        err = _buf.getvalue()
        # 判据要含报文：只查 rc==2 会假通过 —— 删掉守卫后会走到真 EDA，
        # SESSION_NOT_FOUND 也给 rc 2（MC1 首版就是这样假漏网的）。
        return (rc == 2 and "tries" in err and "SESSION_NOT_FOUND" not in err), \
            "rc=%r err=%r" % (rc, err[:160])
    case("CS1 L-06 --tries 0 → rc 2 并点名 tries（且没走到 EDA）", _cs1)

    def _cs2():
        import contextlib as _ctx
        import io as _io
        _buf = _io.StringIO()
        with _ctx.redirect_stderr(_buf):
            rc = main(["--session", "S", "--name", "P2", "--tries", "-1"])
        err = _buf.getvalue()
        return (rc == 2 and "tries" in err and "SESSION_NOT_FOUND" not in err), \
            "rc=%r err=%r" % (rc, err[:160])
    case("CS2 L-06 --tries -1 → rc 2 并点名 tries（且没走到 EDA）", _cs2)

    def _cs3():
        # --name 空 → rc 2（既有行为回归）
        import contextlib as _ctx
        import io as _io
        _buf = _io.StringIO()
        with _ctx.redirect_stderr(_buf):
            rc = main(["--session", "S", "--name", "   "])
        return (rc == 2), "rc=%r" % (rc,)
    case("CS3 --name 空白 → rc 2（回归）", _cs3)

    # ---- 幂等分支的退出码 ----
    def _cs4():
        try:
            with_ret({"existed": True, "uuid": "PX", "name": "P2", "verified": True,
                      "caseExact": True, "sameNameInOtherSchematic": []})
            import contextlib as _ctx
            import io as _io
            _buf = _io.StringIO()
            with _ctx.redirect_stderr(_buf):
                rc = main(["--session", "S", "--name", "P2"])
            return (rc == 0), "rc=%r" % (rc,)
        finally:
            restore()
    case("CS4 幂等命中且大小写一致 → rc 0", _cs4)

    def _cs5():
        # L-07：幂等命中但大小写不同 → rc 1
        try:
            with_ret({"existed": True, "uuid": "PX", "name": "p2", "verified": True,
                      "caseExact": False, "sameNameInOtherSchematic": []})
            import contextlib as _ctx
            import io as _io
            _buf = _io.StringIO()
            with _ctx.redirect_stderr(_buf):
                rc = main(["--session", "S", "--name", "P2"])
            return (rc == 1 and "大小写" in _buf.getvalue()), \
                "rc=%r err=%r" % (rc, _buf.getvalue()[:160])
        finally:
            restore()
    case("CS5 L-07 幂等命中但大小写不同 → rc 1 并点名", _cs5)

    def _cs6():
        # M-15：别张原理图有同名页 → JS 已排除并记录，Python 侧只汇报，rc 不受影响
        try:
            with_ret({"existed": True, "uuid": "PX", "name": "P2", "verified": True,
                      "caseExact": True,
                      "sameNameInOtherSchematic": [{"uuid": "OTHER", "name": "P2",
                                                    "schematicUuid": "SCH2"}]})
            import contextlib as _ctx
            import io as _io
            _buf = _io.StringIO()
            with _ctx.redirect_stdout(_io.StringIO()):
                with _ctx.redirect_stderr(_buf):
                    rc = main(["--session", "S", "--name", "P2"])
            return (rc == 0), "rc=%r" % (rc,)
        finally:
            restore()
    case("CS6 M-15 排除记录不影响 rc（命中的是目标原理图那页）", _cs6)

    # ---- 新建分支 ----
    def _cs7():
        try:
            with_ret({"uuid": "NEW1", "schematicUuid": "SCH1", "name": "P2",
                      "verified": True, "caseExact": True, "inListAfterCreate": True,
                      "renameAttempts": [{"try": 1, "ret": True, "error": None,
                                          "ready": True, "readBack": "P2", "verified": True}]})
            rc = main(["--session", "S", "--name", "P2"])
            return (rc == 0), "rc=%r" % (rc,)
        finally:
            restore()
    case("CS7 新建成功且大小写一致 → rc 0", _cs7)

    def _cs8():
        # L-07：新建后页名被归一化 → rc 1
        try:
            with_ret({"uuid": "NEW1", "schematicUuid": "SCH1", "name": "p2",
                      "verified": True, "caseExact": False, "inListAfterCreate": True,
                      "renameAttempts": [{"try": 1, "ret": True, "error": None,
                                          "ready": True, "readBack": "p2", "verified": True}]})
            import contextlib as _ctx
            import io as _io
            _buf = _io.StringIO()
            with _ctx.redirect_stdout(_io.StringIO()):
                with _ctx.redirect_stderr(_buf):
                    rc = main(["--session", "S", "--name", "P2"])
            return (rc == 1 and "大小写" in _buf.getvalue()), \
                "rc=%r err=%r" % (rc, _buf.getvalue()[:160])
        finally:
            restore()
    case("CS8 L-07 新建后页名归一化 → rc 1 并点名", _cs8)

    def _cs9():
        try:
            with_ret({"error": "找不到原理图 X"})
            import contextlib as _ctx
            import io as _io
            _buf = _io.StringIO()
            with _ctx.redirect_stderr(_buf):
                rc = main(["--session", "S", "--name", "P2"])
            return (rc == 2), "rc=%r" % (rc,)
        finally:
            restore()
    case("CS9 JS 报 error → rc 2", _cs9)

    def _cs10():
        # invoke 抛异常 → rc 2（既有行为回归）
        def _boom(cli, session, code, args=None, timeout_ms=None):
            raise RuntimeError("会话没了")
        try:
            global invoke
            invoke = _boom
            import contextlib as _ctx
            import io as _io
            _buf = _io.StringIO()
            with _ctx.redirect_stderr(_buf):
                rc = main(["--session", "S", "--name", "P2"])
            return (rc == 2 and "调用失败" in _buf.getvalue()), \
                "rc=%r err=%r" % (rc, _buf.getvalue()[:120])
        finally:
            restore()
    case("CS10 invoke 抛异常 → rc 2（回归）", _cs10)

    n_ok = 0
    for name, fn in cases:
        try:
            good, msg = fn()
        except Exception as exc:                  # noqa: BLE001
            good, msg = False, "异常 %s: %s" % (type(exc).__name__, exc)
        n_ok += bool(good)
        print("  [%s] %s%s" % ("PASS" if good else "FAIL", name,
                               ("  <- " + msg) if not good else ""))
    print("create_sch_page selftest %d/%d" % (n_ok, len(cases)))
    return 0 if n_ok == len(cases) else 1


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    sys.exit(main())
