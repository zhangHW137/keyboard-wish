#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把计划文件里的 projectId 换成【当前会话真实工程】的 projectId，派生出一份工作副本输入。

为什么需要（2026-12-09 教训）：
  `sch_Source*.add/remove` 的 projectId 是「工程打开后的运行时句柄」，按打开路径派生。
  同一份 .eprj3 复制到别的目录再打开，projectId 就变了。
  后果是最坏组合：rebuild_sch.js 的【清空用的是图元读接口、不需要 projectId】→ 清空成功；
  随后的放置全报 PROJECT_NOT_FOUND → 原理图页被清空而新器件一个没放上。
  12-09 工作副本 Temp/jlc_contest/ecr002/work 上实测：清单里是 71897cb2…（12-05 正式路径派生），
  会话里是 2063ffbf…（工作副本路径派生），0/69 放置。
  取法：`eda.dmt_Project.getCurrentProjectInfo()` 的 uuid（与 tabId 里 `@` 后面的串一致）。

用法：
  python derive_project_inputs.py --session <id> --out-dir <dir> placement.json [netlist.json ...]
      每个输入文件原样复制到 <out-dir>/同名，仅顶层 projectId 被替换；打印新旧值。
      输出目录已存在同名文件则拒跑（防静默覆盖）。
退出码：0 成功；2 参数错误 / 会话取不到 projectId / 目标已存在。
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
const sleep = ms => new Promise(r => setTimeout(r, ms));
// 工程信息在刚打开的头几秒可能为空，轮询等（同 ensure_pcb_active / ensure_sch_active）
for (let i = 0; i < 20; i++) {
  try {
    const p = await eda.dmt_Project.getCurrentProjectInfo();
    if (p && p.uuid) return { projectId: p.uuid, friendlyName: p.friendlyName || null };
  } catch (e) {}
  await sleep(1000);
}
return { projectId: null };
"""


def current_project_id(cli, session):
    r = invoke(cli, session, JS, args=None, timeout_ms=60000)
    pid = r.get("projectId")
    if not pid:
        raise RuntimeError("会话里取不到 projectId（工程未打开或未就绪）")
    return pid


def derive(src: Path, dst: Path, project_id: str) -> dict:
    """复制并替换顶层 projectId。返回 {file, old, new, changed}。"""
    doc = json.loads(src.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or "projectId" not in doc:
        return {"file": src.name, "skipped": "顶层无 projectId"}
    old = doc.get("projectId")
    doc["projectId"] = project_id
    if dst.exists():
        raise FileExistsError(f"目标已存在，拒跑: {dst}")
    dst.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"file": src.name, "old": old, "new": project_id, "changed": old != project_id}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--cli", default=None)
    ap.add_argument("inputs", nargs="+")
    ns = ap.parse_args(argv)
    out_dir = Path(ns.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        pid = current_project_id(find_cli(ns.cli), ns.session)
    except Exception as exc:  # noqa: BLE001
        print(str(exc), file=sys.stderr)
        return 2
    print("会话 projectId =", pid)
    rc = 0
    for f in ns.inputs:
        r = derive(Path(f), out_dir / Path(f).name, pid)
        print(" ", json.dumps(r, ensure_ascii=False))
        if r.get("changed"):
            rc = 0
    return rc


if __name__ == "__main__":
    sys.exit(main())
