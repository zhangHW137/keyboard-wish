#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""核对立创贴片库（jlc-smt.com）库存：一颗料能不能贴。

背景：EDA 库接口（search / getByLcscIds）不返回库存，`JLCPCB Part Class` 也不代表有货。
贴片库详情页 `https://www.jlc-smt.com/lcsc/detail/<C编号>.html` 右栏有「库存总量」与操作按钮：

  - 「加入购物车」可点        → 有货
  - 「我要邮寄」/ 按钮置灰    → 库存 0，须用户自购后寄厂

**推荐用法（稳定通道）**：用浏览器（宽窗口，约 2000 px）打开详情页，把可见 DOM 快照或
页面全文存成文本，再交给脚本解析：

    python smt_stock.py --snapshot dom_C2892570.txt
    python smt_stock.py --snapshot dom_C2892570.txt --json

快照文件里需含 `lcsc/detail/<C编号>` 或编号本身，脚本据此识别是哪颗料。

**不推荐：直接 HTTP 抓取**（`python smt_stock.py C2913202 C2892570`）。
实测（2026-12-05）详情页数据全部由前端异步加载，无 Cookie 的裸请求拿到的是 16 KB
「滑动验证页面」，**同一 URL 不同时刻返回不同页面**，判定不可复现。此模式仅作探测：
触发验证时一律报 `blocked=True`，**绝不给出有货/无货结论**。

连续打开详情页约 6 页会触发滑块验证，**不绕过**，等一段时间再查或分批。

退出码：0 全部有货 / 1 存在无货或触发验证 / 2 调用失败。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.request

from pathlib import Path

DETAIL_URL = "https://www.jlc-smt.com/lcsc/detail/{code}.html"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

# 库存数字在页面里出现的形式（实测 2026-12-05）：右栏「库存总量」后跟数字，或内嵌 JSON 的 stockCount 字段
STOCK_PATTERNS = (
    re.compile(r'"stockCount"\s*:\s*"?(\d+)"?'),
    re.compile(r'"stock"\s*:\s*"?(\d+)"?'),
    re.compile(r'库存总量[^0-9]{0,40}?\s*(\d[\d,]*)\s*PCS', re.S),
)
TITLE_RE = re.compile(r"<title>(.*?)</title>", re.S)
NO_STOCK_BUTTON = "我要邮寄"
OK_BUTTON = "加入购物车"
SLIDER_TITLE = "滑动验证"


def fetch(code: str, timeout: int = 20) -> str:
    req = urllib.request.Request(DETAIL_URL.format(code=code), headers={"User-Agent": UA,
                                                                      "Accept-Language": "zh-CN,zh;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def parse(code: str, text: str) -> dict:
    title_m = TITLE_RE.search(text)
    title = title_m.group(1).strip() if title_m else ""
    out = {"code": code, "title": title, "stock": None, "stock_text": None,
           "part_class": None, "action": None, "basis": None, "blocked": False, "ok": False}

    if SLIDER_TITLE in title or SLIDER_TITLE in text:
        # 验证页不含任何商品信息；必须整体判定为 blocked，不得给出有/无货或库类型
        out["blocked"] = True
        out["reason"] = "触发滑块验证（不绕过）；请稍后重试或改用 --snapshot 模式"
        return out

    # 1) 库存数字（只有页面全文/截图里才有；DOM 可见节点里没有）
    stock = None
    for pat in STOCK_PATTERNS:
        m = pat.search(text)
        if m:
            stock = int(m.group(1).replace(",", ""))
            break
    out["stock"] = stock
    out["stock_text"] = f"{stock:,} PCS" if stock is not None else None

    # 2) 库类型：标题旁标签「扩展库」/「基础库」；列表页筛选区也含这些字样，仅作参考
    if "扩展库" in text:
        out["part_class"] = "扩展库"
    elif "基础库" in text:
        out["part_class"] = "基础库"

    # 3) 主判据：「加入购物车」按钮是否存在且未 disabled（实测 2026-12-05）
    #    - 有货页（C2892570，72,941 PCS）：DOM 里「我要邮寄」与「加入购物车」两个按钮都在，
    #      加入购物车 disabled="false"
    #    - 无货页（C116002，0 PCS）：DOM 里只有「我要邮寄」，「加入购物车」被置灰过滤掉
    #    所以「文本里有『我要邮寄』」不能当无货判据；只能看「加入购物车」是否可点。
    cart = re.search(r'<button[^>]*?disabled="(\w+)"[^>]*>\s*' + OK_BUTTON + r'\s*</button>', text)
    cart_present = cart is not None
    cart_enabled = bool(cart and cart.group(1).lower() == "false")
    mail_present = re.search(r'<button[^>]*>\s*' + NO_STOCK_BUTTON + r'\s*</button>', text) is not None
    if cart_enabled:
        out["action"] = "加入购物车"
    elif mail_present:
        out["action"] = "我要邮寄"
    elif OK_BUTTON in text and NO_STOCK_BUTTON not in text:
        out["action"] = "加入购物车"   # 纯文本快照兜底
    else:
        out["action"] = None

    # 4) 结论：有库存数字以数字为准；否则按按钮
    if stock is not None:
        out["ok"] = stock > 0
        out["basis"] = "库存数字"
        if stock > 0 and not cart_enabled and mail_present:
            # 数字与按钮矛盾时以保守为准并标注，交人工看截图
            out["ok"] = False
            out["basis"] = "按钮(数字与按钮矛盾)"
    else:
        out["ok"] = out["action"] == "加入购物车"
        out["basis"] = "操作按钮"
    if not out["ok"] and not out["blocked"]:
        out["reason"] = "库存为 0 或「加入购物车」不可点"
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="立创贴片库库存核对")
    ap.add_argument("--selftest", action="store_true", help="用内置真实样本回归")
    ap.add_argument("codes", nargs="*", help="立创编号列表，如 C2913202 C2892570")
    ap.add_argument("--snapshot", help="浏览器「可见 DOM 快照」文本文件")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--sleep", type=float, default=2.0, help="两次请求间隔秒，默认 2")
    ns = ap.parse_args(argv)
    if sum((bool(ns.codes), bool(ns.snapshot), ns.selftest)) != 1:
        ap.error("请指定立创编号、--snapshot 或 --selftest，三选一")

    results = []
    if ns.selftest:
        return selftest()
    if ns.snapshot:
        text = Path(ns.snapshot).read_text(encoding="utf-8", errors="replace")
        code_m = re.search(r"lcsc/detail/(C\d+)\.html", text) or re.search(r"\b(C\d{3,})\b", text)
        code = code_m.group(1) if code_m else "unknown"
        results.append(parse(code, text))
    else:
        for code in ns.codes:
            try:
                text = fetch(code)
            except Exception as e:  # noqa: BLE001
                results.append({"code": code, "ok": False, "blocked": False,
                                "reason": f"请求失败: {e.__class__.__name__}: {e}"})
            else:
                results.append(parse(code, text))
            time.sleep(ns.sleep)

    if ns.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0 if all(r["ok"] for r in results) else 1
    print("立创编号  库存  库类型  操作  判据  结论")
    for r in results:
        stock = r.get("stock_text") or "-"
        verdict = "有货" if r["ok"] else ("触发验证" if r["blocked"] else "无货")
        print(f"{r['code']}  {stock}  {r.get('part_class') or '-'}  {r.get('action') or '-'}  "
              f"{r.get('basis') or '-'}  {verdict}")
    return 0 if all(r["ok"] for r in results) else 1


SAMPLES = Path(__file__).resolve().parent.parent / "data" / "samples"


def selftest() -> int:
    """用三份真实样本回归：有货 DOM、无货 DOM、滑块验证页。全部符合预期返回 0。"""
    cases = [
        ("有货 DOM", SAMPLES / "smt_dom_instock_C2892570.txt", "C2892570", True, False),
        ("无货 DOM", SAMPLES / "smt_dom_nostock_C116002.txt", "C116002", False, False),
        ("验证页", SAMPLES / "smt_detail_slider_page.html", None, False, True),
    ]
    failed = 0
    for name, path, code, want_ok, want_blocked in cases:
        if not path.exists():
            print(f"[跳过] {name}: 样本缺失 {path}")
            failed += 1
            continue
        r = parse(code or "C0000", path.read_text(encoding="utf-8", errors="replace"))
        good = (r["ok"] == want_ok and r["blocked"] == want_blocked)
        failed += 0 if good else 1
        print(f"[{'通过' if good else '失败'}] {name}: ok={r['ok']} blocked={r['blocked']} "
              f"action={r['action']} basis={r['basis']}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
