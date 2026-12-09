#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""背光开关核对：恒流 IC 的电流设定、串联 N-MOSFET 的压降/功耗/驱动余量、USB 枚举前电流。

为什么要有这个脚本（2026-12-09，ECR-003 §1.1 / §1.6）：
  R4 料号选错（180 Ω ≠ 设计 18 Ω）→ 背光只有 15 mA；修对之后背光 60 mA 常亮，
  上电到枚举之间 VBUS 侧电流 118 mA > USB 2.0 未配置上限 100 mA，且固件关不掉背光。
  解法是 U3 的 GND 脚串一颗 N-MOSFET。这个脚本把「R → I_LED → Q1 压降/功耗 → 枚举前电流」
  串成一次机器判定，输入参数必须带来源。

用法：
  python backlight_switch_check.py --data data/backlight_driver.json [--esp-ma 47.6] [--esp-src "..."] [--json]
  python backlight_switch_check.py --data data/backlight_driver.json --r4 180      # 变异：看事故值
  python backlight_switch_check.py --selftest

判定：
  I_LED = V_DROP / (R_INT ∥ R_EXT)                         —— 恒流 IC 手册公式
  I_Q1  = I_LED + I_GND(IC 的 GND/Enable 脚自身电流)
  V_DS  = I_Q1 × Rds(on) ；P_Q1 = I_Q1² × Rds(on)
  压头  = VBUS_min − V_DS − Vf_max ≥ V_SMIN 才恒流
  Vgs − Vgs(th)_max ≥ 余量 才算驱动充分（Vgs(th) 是 µA 级门槛，不是导通电压）
  枚举前电流 = ESP 上电电流 + 屏 VDD + 背光(未加开关时) ≤ USB 未配置上限

  FAIL（设计不成立）：I_LED 不在 IC 工作范围 / 偏离目标 > 10% / R_EXT 超额定功率 / Q1 超额定 /
                      Vgs 驱动余量不足 / 枚举前电流超上限（未加开关）
  WARN （边界，告知用户）：VBUS 最低时压头不足（电流低于设定，不损坏）
退出码：0 全过 / 1 有 FAIL / 2 调用错误。
"""
from __future__ import annotations

import argparse
import json
import sys


def _v(x: dict, key: str = "value"):
    """取带来源的数值；缺 src 直接抛错——没有来源的参数不许进计算。"""
    if not isinstance(x, dict) or key not in x:
        raise ValueError(f"参数缺字段 {key}：{x}")
    if not x.get("src"):
        raise ValueError(f"参数缺 src：{x}")
    return float(x[key])


def led_current_ma(ic: dict, r_ext_ohm: float) -> float:
    vdrop = _v(ic["vdrop_v"]); rint = _v(ic["rint_ohm"])
    if r_ext_ohm <= 0:
        raise ValueError(f"R_EXT 必须 > 0，收到 {r_ext_ohm}")
    return vdrop / (rint * r_ext_ohm / (rint + r_ext_ohm)) * 1000.0


def check(ic: dict, fet: dict, bl: dict, env: dict, r_ext_ohm: float, esp_ma: float, esp_src: str,
          lcd_ma: float = 10.0, lcd_src: str = "屏 ZJY169T-IG01 规格书 p7：VDD 10 mA") -> dict:
    if not esp_src:
        raise ValueError("esp_ma 必须带来源（--esp-src），上电电流取哪个表值要写清")
    if lcd_ma and not lcd_src:
        raise ValueError("lcd_ma > 0 必须带 lcd_src")
    vdrop = _v(ic["vdrop_v"])
    i_min, i_max = _v(ic["iout_ma"], "min"), _v(ic["iout_ma"], "max")
    vs_min = _v(ic["vs_min_v"])
    i_gnd = _v(ic["gnd_pin_ma"])
    vf_max = _v(bl["led_vf_max_v"]); target = _v(bl["target_ma"]); r_pd = _v(bl["r4_pd_mw"])
    vth_max = _v(fet["vgs_th_v"], "max"); rds = _v(fet["rds_on_mohm"]) / 1000.0; pd_w = _v(fet["pd_w"])
    rds_at = float(fet["rds_on_mohm"].get("at_vgs_v", 0))          # Rds(on) 的规格测试电压
    assert rds > 0, "Rds(on) 换算后必须 > 0（mΩ → Ω）"
    vbus_nom = _v(env["vbus_nom_v"]); vbus_host = _v(env["vbus_host_min_v"]); vbus_dev = _v(env["vbus_dev_min_v"])
    usb_lim = _v(env["usb_unconfigured_ma"]); vgs = _v(env["gpio_v"]); margin = _v(env["vgs_margin_v"])

    fails, warns = [], []
    out = {"r_ext_ohm": r_ext_ohm, "ok": True, "fails": fails, "warns": warns}

    # ---- 1. LED 电流 ----
    i_led = led_current_ma(ic, r_ext_ohm)
    out["i_led_ma"] = round(i_led, 2)
    dev = (i_led - target) / target
    out["i_led_dev_pct"] = round(dev * 100.0, 1)
    if not (i_min <= i_led <= i_max):
        fails.append(f"I_LED {i_led:.1f} mA 不在恒流 IC 工作范围 {i_min:.0f}–{i_max:.0f} mA")
    if abs(dev) > 0.10:
        fails.append(f"I_LED {i_led:.1f} mA 偏离目标 {target:.0f} mA 达 {dev * 100:+.0f}%（> 10%）")
    p_r = vdrop * vdrop / r_ext_ohm * 1000.0
    out["p_r_ext_mw"] = round(p_r, 1)
    if p_r > r_pd:
        fails.append(f"R_EXT 功耗 {p_r:.0f} mW > 额定 {r_pd:.0f} mW")

    # ---- 2. 串联 MOSFET ----
    i_q = i_led + i_gnd
    v_ds = i_q / 1000.0 * rds
    p_q = (i_q / 1000.0) ** 2 * rds
    out.update({"i_q1_ma": round(i_q, 2), "v_ds_mv": round(v_ds * 1000.0, 3), "p_q1_mw": round(p_q * 1000.0, 4)})
    if p_q > pd_w:
        fails.append(f"Q1 功耗 {p_q * 1000:.1f} mW > 额定 {pd_w * 1000:.0f} mW")
    vgs_m = vgs - vth_max
    out["vgs_margin_v"] = round(vgs_m, 2)
    if vgs_m < margin:
        fails.append(f"Vgs 余量 {vgs_m:.2f} V < {margin:.1f} V（Vgs {vgs:.1f} − Vgs(th)max {vth_max:.2f}）")
    # Vgs(th) 余量只是必要条件：Rds(on) 必须在「≤ 实际驱动电压」的条件下有规格，否则压降/功耗算出来没有依据
    out["rds_spec_vgs_v"] = rds_at
    if rds_at <= 0:
        fails.append("Rds(on) 缺规格测试电压 at_vgs_v（无法判断它在实际驱动电压下是否成立）")
    elif rds_at > vgs:
        fails.append(f"Rds(on) 规格在 Vgs {rds_at:.1f} V 下给出，高于实际驱动 {vgs:.1f} V → 实际压降无规格依据")

    # ---- 3. 压头（边界 → WARN）----
    head = {}
    for name, vb in (("nom", vbus_nom), ("host_min", vbus_host), ("dev_min", vbus_dev)):
        h = vb - v_ds - vf_max
        head[name] = {"vbus_v": vb, "headroom_v": round(h, 3), "constant_current": h >= vs_min}
        if h < vs_min:
            warns.append(f"VBUS {vb:.2f} V（{name}）时压头 {h:.2f} V < V_SMIN {vs_min:.1f} V → 不恒流，电流低于设定（不损坏）")
    out["headroom"] = head
    out["vbus_needed_v"] = round(vf_max + vs_min + v_ds, 2)

    # ---- 4. USB 枚举前电流 ----
    pre_on = esp_ma + lcd_ma + i_led          # 背光直挂、固件关不掉
    pre_off = esp_ma + lcd_ma                 # 加了 Q1，枚举后才开背光
    out["pre_enumeration_ma"] = {
        "esp_ma": esp_ma, "esp_src": esp_src, "lcd_ma": lcd_ma,
        "backlight_always_on": round(pre_on, 1), "with_switch_off": round(pre_off, 1), "limit_ma": usb_lim,
        "always_on_ok": pre_on <= usb_lim, "with_switch_ok": pre_off <= usb_lim,
    }
    if pre_off > usb_lim:
        fails.append(f"即使背光关断，枚举前电流 {pre_off:.1f} mA 仍 > {usb_lim:.0f} mA（ESP + 屏本身超限）")
    out["switch_required"] = pre_on > usb_lim
    if out["switch_required"]:
        out["note"] = f"不加开关时枚举前 {pre_on:.1f} mA 超限 → 必须加使能开关"
    out["ok"] = not fails
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="背光恒流 + 串联 MOSFET 开关核对")
    ap.add_argument("--data", help="data/backlight_driver.json")
    ap.add_argument("--ic", default=None, help="恒流 IC 键名（默认取第一个不含 replaces 以外的顶层 IC 键）")
    ap.add_argument("--fet", default="AO3400A")
    ap.add_argument("--r4", type=float, default=None, help="覆盖 R_EXT（Ω）；用于看事故值")
    ap.add_argument("--esp-ma", type=float, default=47.6, help="ESP 上电电流 mA（默认 Table 6-6 240MHz WAITI Typ2）")
    ap.add_argument("--esp-src", default="ESP32-S3 datasheet v1.8 Table 6-6 Typ2：240MHz WAITI 47.6 mA")
    ap.add_argument("--lcd-ma", type=float, default=10.0)
    ap.add_argument("--lcd-src", default="屏 ZJY169T-IG01 规格书 p7：VDD 10 mA")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    ns = ap.parse_args(argv)
    if ns.selftest:
        return selftest()
    if not ns.data:
        ap.error("需要 --data 或 --selftest")
    d = json.load(open(ns.data, encoding="utf-8"))
    ic_key = ns.ic or next(k for k in d if k not in ("backlight", "envelope") and not k.startswith("_") and "vdrop_v" in d[k])
    ic = d[ic_key]; fet = d[ns.fet]; bl = d["backlight"]; env = d["envelope"]
    r_ext = ns.r4 if ns.r4 is not None else _v(bl["r4_ohm"])
    r = check(ic, fet, bl, env, r_ext, ns.esp_ma, ns.esp_src, lcd_ma=ns.lcd_ma, lcd_src=ns.lcd_src)
    r["ic"] = ic_key; r["fet"] = ns.fet
    if ns.json:
        print(json.dumps(r, ensure_ascii=False, indent=1))
    else:
        print(f"恒流 IC {ic_key}（{_v(ic['vdrop_v']):.2f} V / {_v(ic['rint_ohm']):.0f} Ω）  R_EXT = {r_ext:g} Ω  Q1 = {ns.fet}")
        print(f"I_LED        = {r['i_led_ma']:.2f} mA   （偏离目标 {r['i_led_dev_pct']:+.1f}%）   R_EXT 功耗 {r['p_r_ext_mw']:.1f} mW")
        print(f"I_Q1         = {r['i_q1_ma']:.2f} mA   V_DS {r['v_ds_mv']:.3f} mV   P_Q1 {r['p_q1_mw']:.3f} mW   Vgs 余量 {r['vgs_margin_v']:.2f} V")
        print("压头（VBUS − V_DS − Vf_max 对 V_SMIN）：")
        for k, h in r["headroom"].items():
            print(f"  {k:9s} VBUS {h['vbus_v']:.2f} V → 压头 {h['headroom_v']:.3f} V  {'恒流' if h['constant_current'] else '不恒流'}")
        print(f"恒流所需 VBUS ≥ {r['vbus_needed_v']:.2f} V")
        p = r["pre_enumeration_ma"]
        print(f"枚举前电流（上限 {p['limit_ma']:.0f} mA）：背光常亮 {p['backlight_always_on']:.1f} mA [{'ok' if p['always_on_ok'] else '超'}]；"
              f"开关关断 {p['with_switch_off']:.1f} mA [{'ok' if p['with_switch_ok'] else '超'}]")
        for w in r["warns"]:
            print("WARN", w)
        print("结论：", "通过" if r["ok"] else "不通过 → " + " | ".join(r["fails"]))
        if r.get("note"):
            print("提示：", r["note"])
    return 0 if r["ok"] else 1


# ---------------- selftest：每条变异对应一条判据 ----------------
IC = {"lcsc": "C2678522", "vdrop_v": {"value": 0.91, "src": "DS38542"}, "rint_ohm": {"value": 91, "src": "DS38542"},
      "iout_ma": {"min": 10, "max": 100, "src": "DS38542"}, "vs_min_v": {"value": 1.4, "src": "DS38542"},
      "gnd_pin_ma": {"value": 0.42, "src": "DS38542"}}
FET = {"vgs_th_v": {"min": 0.65, "max": 1.45, "src": "AOS"}, "rds_on_mohm": {"value": 48, "at_vgs_v": 2.5, "src": "AOS"},
       "pd_w": {"value": 1.4, "src": "AOS"}}
BL = {"led_vf_max_v": {"value": 3.2, "src": "屏"}, "target_ma": {"value": 60, "src": "屏 p7"}, "r4_pd_mw": {"value": 125, "src": "库"}}
ENV = {"vbus_nom_v": {"value": 5.0, "src": "USB"}, "vbus_host_min_v": {"value": 4.75, "src": "USB"},
       "vbus_dev_min_v": {"value": 4.40, "src": "USB"}, "usb_unconfigured_ma": {"value": 100, "src": "USB"},
       "gpio_v": {"value": 3.3, "src": "VDD_IO"}, "vgs_margin_v": {"value": 0.5, "src": "自定"}}
SRC = "Table 6-6"


def selftest() -> int:
    rows = []

    def t(name, got, want):
        rows.append((name, got == want, got))

    # 正例：R4 = 18 Ω → 60.6 mA，全部判据过
    r = check(IC, FET, BL, ENV, 18.0, 47.6, SRC)
    t("正例 18Ω 通过", r["ok"], True)
    t("I_LED = 0.91/(91∥18) = 60.56 mA", r["i_led_ma"], 60.56)
    t("R_EXT 功耗 0.91²/18 = 46.0 mW", r["p_r_ext_mw"], 46.0)
    t("I_Q1 = 60.56 + 0.42 = 60.98 mA", r["i_q1_ma"], 60.98)
    t("V_DS = 2.927 mV（留档曾误写成功耗 0.0029mW）", r["v_ds_mv"], 2.927)
    t("P_Q1 = I²R = 0.1785 mW（不是 0.0029）", r["p_q1_mw"], 0.1785)
    # 真实事故：R4 = 180 Ω → 15.1 mA，偏离目标 −75% → FAIL
    r = check(IC, FET, BL, ENV, 180.0, 47.6, SRC)
    t("真实事故 R4=180Ω 判不通过", r["ok"], False)
    t("事故 I_LED = 0.91/(91∥180) = 15.06 mA（ECR 取一位小数写 15.1）", r["i_led_ma"], 15.06)
    t("事故原因含「偏离目标」", any("偏离目标" in f for f in r["fails"]), True)
    # 枚举前电流：不加开关 118 mA 超限 → switch_required
    r = check(IC, FET, BL, ENV, 18.0, 47.6, SRC)
    p = r["pre_enumeration_ma"]
    t("不加开关枚举前 118.2 mA 超限", p["always_on_ok"], False)
    t("加开关枚举前 57.6 mA 合格", p["with_switch_ok"], True)
    t("switch_required = True", r["switch_required"], True)
    # 把 ESP 电流调大到连关断也超限 → 必须 FAIL（防「加了开关就万事大吉」）
    r = check(IC, FET, BL, ENV, 18.0, 95.0, SRC)
    t("ESP 95mA 时关断也超限 → FAIL", r["ok"], False)
    # 压头：5.0 / 4.75 恒流，4.40 不恒流 → WARN 但不 FAIL
    r = check(IC, FET, BL, ENV, 18.0, 47.6, SRC)
    t("4.40V 压头 1.197V 不恒流", r["headroom"]["dev_min"]["constant_current"], False)
    t("4.75V 压头 1.547V 恒流", r["headroom"]["host_min"]["constant_current"], True)
    t("恒流所需 VBUS = 3.2+1.4+0.003 = 4.60 V", r["vbus_needed_v"], 4.6)
    t("压头不足只 WARN 不 FAIL", (len(r["warns"]) >= 1, r["ok"]), (True, True))
    # 2N7002：Vgs(th) 余量 0.80 V 过得了默认 0.5 V——说明余量判据是必要不充分；
    # 它被 ECR 排除的真因是 Rds(on) 只在 Vgs 10 V 下有规格，3.3 V 驱动无依据 → 必须被 at_vgs_v 判据抓到
    N7002 = dict(FET, vgs_th_v={"max": 2.5, "src": "s"}, rds_on_mohm={"value": 7500, "at_vgs_v": 10, "src": "s"})
    r = check(IC, N7002, BL, ENV, 18.0, 47.6, SRC)
    t("2N7002 Vgs 余量 0.80V（过得了 0.5 余量）", r["vgs_margin_v"], 0.8)
    t("2N7002 因 Rds 规格 @10V > 驱动 3.3V 判不通过", any("规格测试电压" not in f and "无规格依据" in f for f in r["fails"]), True)
    t("2N7002 ok = False", r["ok"], False)
    # 缺 at_vgs_v 也判不通过（不许拿没有测试条件的 Rds 算压降）
    r = check(IC, dict(FET, rds_on_mohm={"value": 48, "src": "s"}), BL, ENV, 18.0, 47.6, SRC)
    t("Rds 缺规格电压 → 判不通过", any("缺规格测试电压" in f for f in r["fails"]), True)
    # AO3400A：Rds 规格 @2.5V ≤ 3.3V 驱动 → 这条过
    t("AO3400A Rds 规格 2.5V ≤ 3.3V → 不触发该判据", check(IC, FET, BL, ENV, 18.0, 47.6, SRC)["rds_spec_vgs_v"], 2.5)
    # Vgs 余量判据本身
    r = check(IC, dict(FET, vgs_th_v={"max": 3.0, "src": "s"}), BL, ENV, 18.0, 47.6, SRC)
    t("Vgs(th)max 3.0V → 余量 0.3V < 0.5 → FAIL", any("Vgs 余量" in f for f in r["fails"]), True)
    # R_EXT 超额定：1 Ω → 829 mA 既超范围也超功率
    r = check(IC, FET, BL, ENV, 1.0, 47.6, SRC)
    t("R_EXT=1Ω 超功率被抓", any("R_EXT 功耗" in f for f in r["fails"]), True)
    t("R_EXT=1Ω 超 IC 范围被抓", any("工作范围" in f for f in r["fails"]), True)
    # 偏离目标 ±10% 边界：18Ω → 60.56mA
    r = check(IC, FET, dict(BL, target_ma={"value": 60, "src": "s"}), ENV, 18.0, 47.6, SRC)
    t("目标 60 → 偏离 +0.9% 不判超", (r["i_led_dev_pct"], any("偏离目标" in f for f in r["fails"])), (0.9, False))
    r = check(IC, FET, dict(BL, target_ma={"value": 55, "src": "s"}), ENV, 18.0, 47.6, SRC)
    t("目标 55 → 偏离 +10.1% 判超", (round(r["i_led_dev_pct"], 1), any("偏离目标" in f for f in r["fails"])), (10.1, True))
    r = check(IC, FET, dict(BL, target_ma={"value": 67, "src": "s"}), ENV, 18.0, 47.6, SRC)
    t("目标 67 → 偏离 −9.6% 不判超", (round(r["i_led_dev_pct"], 1), any("偏离目标" in f for f in r["fails"])), (-9.6, False))
    # 参数无来源 → 抛错
    try:
        led_current_ma(dict(IC, vdrop_v={"value": 0.91}), 18.0); raised = False
    except ValueError:
        raised = True
    t("缺 src 报错", raised, True)
    try:
        check(IC, FET, BL, ENV, 18.0, 47.6, ""); raised = False
    except ValueError:
        raised = True
    t("ESP 电流缺来源报错", raised, True)
    try:
        led_current_ma(IC, 0.0); raised = False
    except ValueError:
        raised = True
    t("R_EXT = 0 报错（防除零）", raised, True)
    # Rds 单位换算防线：若漏除 1000，V_DS 会变成 2927 mV——用精确值守
    t("Rds mΩ→Ω 换算正确（V_DS 2.927 不是 2927）", check(IC, FET, BL, ENV, 18.0, 47.6, SRC)["v_ds_mv"] < 10, True)

    bad = [x for x in rows if not x[1]]
    for n, okk, got in rows:
        print(f"[{'通过' if okk else '失败'}] {n}: {got}")
    print(f"\n{len(rows) - len(bad)}/{len(rows)} 通过")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
