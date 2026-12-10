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

// 2) 幂等：同名页已存在就不建
const hit = pages.find(p => String(p.name || '').toLowerCase() === wantLower);
if (hit) {
  out.existed = true;
  out.uuid = hit.uuid;
  out.name = hit.name;
  const info = await eda.dmt_Schematic.getSchematicPageInfo(hit.uuid);
  out.verified = !!info && String(info.name || '').toLowerCase() === wantLower;
  out.verifiedName = info && info.name;
  return out;
}

// 3) 定位原理图 uuid（按名称；不给名字就用第一张原理图）
let schUuid = null;
try {
  const all = (await eda.dmt_Schematic.getAllSchematicsInfo()) || [];
  out.schematics = all.map(s => ({uuid: s.uuid, name: s.name}));
  if (a.schematicName) schUuid = (all.find(s => s.name === a.schematicName) || {}).uuid || null;
  else if (all.length) schUuid = all[0].uuid;
} catch (e) { out.steps.push({step: 'getAllSchematicsInfo', error: msg(e)}); }
if (!schUuid) { out.error = '找不到原理图 ' + (a.schematicName || '(任意)'); return out; }
out.schematicUuid = schUuid;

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
return out;
"""


def main(argv=None) -> int:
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
        print("页 %s 已存在（uuid %s），未改动；回读 %s" % (
            r.get("name"), r.get("uuid"), "一致" if r.get("verified") else "不一致 ✗"))
        return 0 if r.get("verified") else 1
    print("建页 uuid %s（原理图 %s）" % (r.get("uuid"), r.get("schematicUuid")))
    print("  建页后出现在清单：%s" % ("是" if r.get("inListAfterCreate") else "否 ✗"))
    for a in (r.get("renameAttempts") or []):
        print("  改名第 %d 次：返回 %s  就绪 %s  回读 %r  %s" % (
            a["try"], a["ret"], a["ready"], a["readBack"], "一致" if a["verified"] else "不一致"))
    ok = bool(r.get("verified")) and bool(r.get("inListAfterCreate"))
    print("结果：", "成功 ✅（回读一致）" if ok else "未成功 ❌")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
