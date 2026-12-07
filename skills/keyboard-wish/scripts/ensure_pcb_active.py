#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""确保目标 PCB 文档处于「已打开 + 已就绪 + 已激活」，返回 tabId。之后才能用图元遍历 / DRC / 网表 API。

为什么需要（2026-12-06 教训）：
  `pcb_PrimitiveComponent.getAll()` / DRC 等只对「当前激活的文档」生效。打开过封装编辑器（lib_Footprint.openInEditor）
  或别的标签页后，当前激活文档就不是 PCB 了——此时 getAll() 返回空/null，脚本误报「板上找不到 SW00」。
  DMT_EditorControl.openDocument 文档原文：「网表、DRC、图元遍历、区域查询等接口仅对已打开并激活的文档有效」。

用法（库）：
    from ensure_pcb_active import ensure_pcb_active
    tab = ensure_pcb_active(cli, session, pcb_uuid)          # 失败抛 CliError
用法（命令行）：
    python ensure_pcb_active.py --session <id> [--pcb-uuid <uuid>]   # 不传 uuid 则取工程里第一个 PCB；打印 tabId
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
let uuid = a.uuid;
// 工程配置是异步加载的：刚 open 的会话里 getAllPcbsInfo() 头几秒返回空数组（2026-12-07 实测：poll0 空、10s 后出现）。
// 这不是「工程里没有 PCB」，也不需要调用方自己写轮询——在这里等，最多 waitMs。
const waitMs = a.waitMs || 60000;
let pcbs = [], waitedMs = 0;
for (;;) {
  pcbs = (await eda.dmt_Pcb.getAllPcbsInfo()) || [];
  if (pcbs.length || (uuid !== undefined && uuid !== null && uuid !== "")) break;
  if (waitedMs >= waitMs) return { ok: false, error: "工程里没有 PCB（已等 " + waitedMs + "ms，工程配置仍未加载出任何 PCB）" };
  await new Promise(r => setTimeout(r, 2000)); waitedMs += 2000;
}
if (!uuid) uuid = pcbs[0].uuid;
const tabId = await eda.dmt_EditorControl.openDocument(uuid);
if (!tabId) return { ok: false, error: "openDocument 返回空 uuid=" + uuid };
const ready = await eda.dmt_EditorControl.waitForDocumentReady(tabId, a.timeoutMs || 60000);
if (!ready) return { ok: false, error: "PCB 文档未就绪（同工程被别的窗口打开=工程锁？）", tabId: tabId, uuid: uuid };
const act = await eda.dmt_EditorControl.activateDocument(tabId);
const n = ((await eda.pcb_PrimitiveComponent.getAll()) || []).length;
return { ok: !!act, tabId: tabId, uuid: uuid, activated: act, comps: n, waitedMs: waitedMs };
"""


def ensure_pcb_active(cli, session, pcb_uuid=None, timeout_ms=60000, wait_ms=60000):
    """pcb_uuid 已知时直接开；未知时先等工程配置加载出 PCB（最多 wait_ms）再取第一个。
    返回值含 waitedMs：>0 说明工程配置是刚加载出来的，调用方据此知道之前的空结果只是时序。"""
    r = invoke(cli, session, JS, args={"uuid": pcb_uuid, "timeoutMs": timeout_ms, "waitMs": wait_ms},
               timeout_ms=timeout_ms + wait_ms + 30000)
    if not r.get("ok"):
        raise CliError(f"PCB 未激活: {r.get('error')}")
    return r


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--pcb-uuid", default=None)
    ap.add_argument("--wait-ms", type=int, default=60000, help="等工程配置加载出 PCB 的最长时间（不传 uuid 时生效）")
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)
    try:
        r = ensure_pcb_active(find_cli(ns.cli), ns.session, ns.pcb_uuid, wait_ms=ns.wait_ms)
    except CliError as e:
        print(str(e), file=sys.stderr); return 1
    print(json.dumps(r, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
