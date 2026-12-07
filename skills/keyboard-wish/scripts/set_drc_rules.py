#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 PCB 的 DRC 规则配置设为「嘉立创四/六层板工艺」：过孔 孔 ≥0.2mm / 外径 ≥0.45mm（用户决定 2026-12-07）。

为什么需要：
  工程 PCB 从 ⑤ 建板起一直挂着 **JLCPCB Capability(Two Layers Board)** 模板（viaSize 孔 0.3 / 外径 0.5）。
  J1 USB-C 信号脚间距 19.7mil，Ø0.6 过孔放不进脚正下方 → 扇出死结。嘉立创官方《制造工艺要求》
  （https://www.jlc.com/portal/q7i35541.html，2026-12-07 查证）：「四层和六层板最小过孔：内径 0.2mm / 外径 0.45mm（极限 0.40）」。
  → 设计规则模板 ≠ 工艺极限；规则与工艺对齐才是真合规。本脚本只改 viaSize 两项，其余规则保持嘉立创多层模板原值。

实测坑（2026-12-07，EDA 4.1.126）：
  1. 改 .epcb2 源码里的 RULE_TEMPLATE 名字（Two Layers → Multiple Layers）**只改名字不改数值**：读回 viaSize 仍 0.3/0.5。
  2. `overwriteCurrentRuleConfiguration` 对**系统配置**（名字以 JLCPCB Capability 开头）静默返回 false / undefined。
     先对系统配置原样 overwrite 一次 → EDA 派生一个「自定义配置」副本 → 之后才可改。
  3. `saveRuleConfiguration` 的配置名含 `/` `(` `)` 时**静默返回 false**。用 ASCII + 连字符。
  4. 手动把 `viaSize.isSetDefault` 置 false 会让 overwrite 静默失败——它是 EDA 内部标记，不要碰。
  5. overwrite 生效后，`getCurrentRuleConfiguration().name` 显示为「自定义配置」（EDA 不保留来源名），不影响规则值；
     判定成功要看**读回的数值**，不要看名字。rename 对这个派生副本返回 false。

用法：
  python set_drc_rules.py --session <id> [--hole-mm 0.2] [--dia-mm 0.45]
退出码：0 规则已是目标值；1 写入后读回不符；2 调用失败。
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
const NAME = a.name;
const log = [];
const getForm = c => c && c.config && c.config.Physics && c.config.Physics['Via Size'] && c.config.Physics['Via Size'].viaSize && c.config.Physics['Via Size'].viaSize.form;
// EDA 存的是单精度近似（0.2 → 0.19999959999999997，0.45 → 0.45000164），容差 1e-6 会把成功判成失败、幂等判定也失效 → 用 1e-4mm（0.1µm）
const same = (f) => !!f && Math.abs(f.viaInnerdiameterMin - a.hole) < 1e-4 && Math.abs(f.viaOuterdiameterMin - a.dia) < 1e-4;
let cur = await eda.pcb_Drc.getCurrentRuleConfiguration();
if (!cur || !cur.config) return { ok: false, error: '读当前规则配置失败' };
log.push('start: name=' + cur.name + ' via in=' + getForm(cur).viaInnerdiameterMin + ' out=' + getForm(cur).viaOuterdiameterMin);
if (same(getForm(cur))) {
  return { ok: true, changed: false, currentName: cur.name, viaMin: { hole: getForm(cur).viaInnerdiameterMin, dia: getForm(cur).viaOuterdiameterMin }, log };
}
// 系统配置不可改：先原样 overwrite 一次，让 EDA 派生自定义副本
if (/^JLCPCB Capability/.test(cur.name)) {
  const r0 = await eda.pcb_Drc.overwriteCurrentRuleConfiguration(cur.config);
  log.push('derive custom copy from system config -> ' + r0);
  cur = await eda.pcb_Drc.getCurrentRuleConfiguration();
  if (/^JLCPCB Capability/.test(cur.name)) return { ok: false, error: '派生自定义副本失败，当前仍是系统配置 ' + cur.name, log };
  log.push('now: name=' + cur.name);
}
const cfg = JSON.parse(JSON.stringify(cur.config));
const via = cfg.Physics['Via Size'].viaSize;
via.form.viaInnerdiameterMin = a.hole;
via.form.viaOuterdiameterMin = a.dia;
// 不改 via.isSetDefault（EDA 内部标记，手动置 false → overwrite 静默失败）
const saved = await eda.pcb_Drc.saveRuleConfiguration(cfg, NAME, true);
const wr = await eda.pcb_Drc.overwriteCurrentRuleConfiguration(cfg);
log.push('save -> ' + saved + ' ; overwrite -> ' + wr);
const back = await eda.pcb_Drc.getCurrentRuleConfiguration();
const f = getForm(back);
const tr = back.config.Physics.Track;
return { ok: saved === true && wr === true && same(f), changed: true, saved, wr, currentName: back.name,
         viaMin: { hole: f.viaInnerdiameterMin, dia: f.viaOuterdiameterMin },
         trackMin_mm: { '1oz': tr.copperThickness1oz.form.strokeWidthMin, '0.5oz_inner': tr['copperThickness0.5oz'] ? tr['copperThickness0.5oz'].form.strokeWidthMin : null },
         configs: ((await eda.pcb_Drc.getAllRuleConfigurations()) || []).map(c => c.name), log };
"""


def set_drc_rules(cli, session, hole_mm=0.2, dia_mm=0.45, name="JLCPCB-4L-via-0.2-0.45"):
    r = invoke(cli, session, JS, args={"hole": hole_mm, "dia": dia_mm, "name": name}, timeout_ms=90000)
    if not r.get("ok"):
        raise CliError("DRC 规则设置失败: " + json.dumps(r, ensure_ascii=False))
    return r


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--hole-mm", type=float, default=0.2)
    ap.add_argument("--dia-mm", type=float, default=0.45)
    ap.add_argument("--cli", default=None)
    ns = ap.parse_args(argv)
    try:
        r = set_drc_rules(find_cli(ns.cli), ns.session, ns.hole_mm, ns.dia_mm)
    except CliError as e:
        print(str(e), file=sys.stderr)
        return 2
    print(json.dumps(r, ensure_ascii=False, indent=1))
    if not r["ok"]:
        return 1
    print(("已改：" if r["changed"] else "已是目标值：") + f"过孔 孔≥{r['viaMin']['hole']:.3f}mm / 外径≥{r['viaMin']['dia']:.3f}mm")
    return 0


if __name__ == "__main__":
    sys.exit(main())
