#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批量立创库检索：每个关键词单独开/关一个 bare-editor 会话，输出 JSON 候选表。
为什么每个词一个会话：同一 bare 会话里连续 search，第二个词起实测会挂到超时（2026-12-09），
且被外部 timeout 杀掉时会漏会话。逐词开会话，挂一个只丢一个，finally 必关。
用法：python batch_find.py 关键词1 关键词2 ... --out 候选.json [--limit 8]
"""
import json, sys, argparse
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from eda_cli import find_cli, invoke, open_session, close_session  # noqa

ap = argparse.ArgumentParser()
ap.add_argument("kws", nargs="+"); ap.add_argument("--out", required=True); ap.add_argument("--limit", type=int, default=8)
ap.add_argument("--timeout", type=int, default=90000)
ns = ap.parse_args()
cli = find_cli(None)
JS = (HERE / "js" / "find_part.js").read_text(encoding="utf-8")
out = Path(ns.out); res = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
for kw in ns.kws:
    if kw in res and not res[kw].get("error"):
        print(f"{kw:22} 已有，跳过"); continue
    sid = None
    try:
        sid = open_session(cli)
        r = invoke(cli, sid, JS, args={"kw": kw, "limit": ns.limit}, timeout_ms=ns.timeout)
    except Exception as e:
        r = {"keyword": kw, "error": str(e)[:400]}
    finally:
        if sid:
            try: close_session(cli, sid)
            except Exception: pass
    res[kw] = r
    n = (1 if r.get("exact") else 0) + len(r.get("candidates") or [])
    print(f"{kw:22} -> {n} 条" + (f"  ERR {r['error'][:100]}" if r.get("error") else ""))
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
print("写入", ns.out)
