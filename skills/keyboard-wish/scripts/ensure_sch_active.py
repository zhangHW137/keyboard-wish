#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""确保目标原理图图页处于「已打开 + 已就绪 + 已激活」，返回 tabId。之后才能用图元遍历 / DRC / 渲染 API。

为什么需要（2026-12-09 教训）：
  `sch_PrimitiveComponent.getAll()` / `sch_PrimitiveWire.getAll()` / DRC 只对「当前激活的图页」生效。
  会话 `open --path` 之后图页并不会自动加载（lazy：激活前不加载），直接读会报
  「获取所有器件失败。请先调用 dmt_EditorControl.openDocument(<原理图图页 uuid>) 激活目标图页」。
  `sch_Source*` 系列接口不要求打开文档——所以放器件/拉线能在未激活时成功，而随后的 verify 却读到 0 颗，
  这种「写成功、读为空」的组合极易被误判成写入丢失。
  另：图页清单在工程刚打开的头几秒返回空（2026-12-09 实测：第 4–6 秒才出现），要轮询等。
  ⚠ openDocument 的参数是【裸字符串 uuid】，不是 {documentUuid: uuid} 对象——文档 params 表写的是 name: documentUuid，
  但 example 代码是 openDocument(pages[0].uuid)。传对象时【不报错、静默返回 undefined】，readyState 恒 notLoaded，
  极易被误判成「headless 加载不了图页」或「工程锁」。2026-12-09 实测：字符串形式在 headless 会话里 PCB 与原理图页都能开。
  工程锁的真实表现是 waitForDocumentReady 超时（返回 false），不是 openDocument 返回空。

用法（库）：
    from ensure_sch_active import ensure_sch_active
    tab = ensure_sch_active(cli, session, page_uuid)      # 失败抛 CliError
    tab = ensure_sch_active(cli, session, page_name="P1") # 按 title 找
用法（命令行）：
    python ensure_sch_active.py --session <id> [--page-uuid <uuid>] [--page-name P1]
退出码：0 已激活；1 失败（含 headless 不可用的明确原因）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import CliError, find_cli, invoke  # noqa: E402

JS = r"""
const a = __CLI__.args;
// 1) 等工程配置加载出图页清单（头几秒为空是时序，不是「没有图页」）
const waitMs = a.waitMs || 60000;
let pages = [], waitedMs = 0;
for (;;) {
  try { pages = (await eda.dmt_Schematic.getAllSchematicPagesInfo()) || []; } catch (e) { pages = []; }
  if (pages.length || (a.uuid !== undefined && a.uuid !== null && a.uuid !== "")) break;
  if (waitedMs >= waitMs) return { ok: false, error: "工程里没有原理图图页（已等 " + waitedMs + "ms）", waitedMs: waitedMs };
  await new Promise(r => setTimeout(r, 1000)); waitedMs += 1000;
}
// 2) 定位目标图页
let target = null;
if (a.uuid) target = pages.find(p => p.uuid === a.uuid) || null;
else if (a.pageName) target = pages.find(p => (p.name || p.title) === a.pageName) || null;
else target = pages[0] || null;
if (!target) return { ok: false, error: "找不到目标图页", uuid: a.uuid || null, pageName: a.pageName || null,
                       available: pages.map(p => ({uuid: p.uuid, name: p.name || p.title})) };
// 3) 打开 → 就绪 → 激活。openDocument 只收裸字符串 uuid；传对象不报错但返回 undefined
// 参数是裸字符串（见模块说明）。传对象会静默返回 undefined。
const tabId = await eda.dmt_EditorControl.openDocument(target.uuid);
if (!tabId) {
  return { ok: false, error: "openDocument 返回空（图页 uuid 不存在，或调用方传了对象而非字符串）",
           uuid: target.uuid, waitedMs: waitedMs };
}
const ready = await eda.dmt_EditorControl.waitForDocumentReady(tabId, a.timeoutMs || 60000);
if (!ready) {
  const st = await eda.dmt_EditorControl.getDocumentReadyState(tabId);
  return { ok: false, error: "图页未在超时前就绪", tabId: tabId, uuid: target.uuid, state: st, waitedMs: waitedMs };
}
const act = await eda.dmt_EditorControl.activateDocument(tabId);
// 4) 用真实读数确认（不信返回值）
const cs = await eda.sch_PrimitiveComponent.getAll();
const parts = (cs || []).filter(c => c.componentType === "part");
const wires = ((await eda.sch_PrimitiveWire.getAll()) || []).length;
return { ok: !!act, tabId: tabId, uuid: target.uuid, name: target.name || target.title, activated: act,
         parts: parts.length, sheets: (cs || []).length - parts.length, wires: wires, waitedMs: waitedMs };
"""


def ensure_sch_active(cli, session, page_uuid=None, page_name=None, timeout_ms=60000, wait_ms=60000):
    """返回 dict（含 tabId/parts/wires/waitedMs）；失败抛 CliError。
    调用方拿到后应断言 parts/wires 与预期一致——「激活成功」不等于「图页内容对」。"""
    r = invoke(cli, session, JS,
               args={"uuid": page_uuid, "pageName": page_name, "timeoutMs": timeout_ms, "waitMs": wait_ms},
               timeout_ms=timeout_ms + wait_ms + 30000)
    if not r.get("ok"):
        raise CliError(f"原理图图页未激活: {r.get('error')} | {json.dumps({k: v for k, v in r.items() if k != 'error'}, ensure_ascii=False)}")
    return r


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--page-uuid", default=None)
    ap.add_argument("--page-name", default=None)
    ap.add_argument("--wait-ms", type=int, default=60000)
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)
    try:
        r = ensure_sch_active(find_cli(ns.cli), ns.session, ns.page_uuid, ns.page_name, wait_ms=ns.wait_ms)
    except CliError as e:
        print(str(e), file=sys.stderr)
        return 1
    print(json.dumps(r, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
