#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""EDA 层打桩：让脚本的 main() 在不连编辑器的条件下走完整流程，供端到端 selftest 用。

为什么需要它（2026-12-10 元发现）：
  11 个 --selftest 全部通过，而 5 个严重缺陷全部逃过。根因是 selftest 只覆盖纯函数层，
  main() 的拼装、打印、报告写入、退出码这一整层零测试。
  纯函数层测不出「main() 引用了已搬走的局部变量」（verify_sch S-01）、
  「JS 返回值与 Python 判据互相矛盾」（rebuild_sch S-08）这类跨层问题；
  后者更隐蔽：selftest 直接构造了被测代码不可能产生的输入形态。

用法（写在被测脚本自己的 _selftest() 里）：
    import e2e_stub
    rc, out, err, calls, exc = e2e_stub.run_main(
        sys.modules[__name__], ["--netlist", p, "--session", "S"],
        invoke_ret={"wires": [], "pins": {}, "errors": []})
    # rc 是 main() 的返回值；exc 是 main() 抛出的异常（正常应 None）
    # calls 是每次 invoke 收到的 (args, kwargs)，用来断言「实际调了哪几页」

打桩范围：find_cli / invoke / ensure_sch_active（模块里存在才打）。
不动文件系统的真实读写——要验报告是否写出，就把 --out 指到临时目录再判 Path.exists()。
"""
from __future__ import annotations

import contextlib
import io


def run_main(mod, argv, invoke_ret=None, invoke_exc=None, ensure_exc=None,
             find_cli_ret="STUB-CLI", invoke_rets=None, entry="main", ensure_parts=None):
    """打桩后调用 mod.<entry>(argv)。

    invoke_rets：可选的「按调用次序返回不同结果」列表；给了就优先于 invoke_ret。
    ensure_parts：可选 {页名: part 数}。给了，ensure_sch_active 桩的返回里就带 parts=<数>（缺的页为 None）；
      不给则【不带】parts 字段 —— 与真实接口「没读回」同形态（第 48 个缺陷：sch_drc 的覆盖判据靠它）。
    返回 (rc, out, err, calls, exc)：rc/exc 在 main 抛异常时分别为 None / 异常对象。
    """
    calls = []
    seq = list(invoke_rets) if invoke_rets is not None else None

    def fake_find_cli(_cli=None):
        return find_cli_ret

    def fake_invoke(cli, session, js, args=None, timeout_ms=None, **kw):
        calls.append({"cli": cli, "session": session, "args": args, "timeout_ms": timeout_ms})
        if invoke_exc is not None:
            raise invoke_exc
        if seq is not None:
            return seq.pop(0) if seq else invoke_ret
        return invoke_ret

    def fake_ensure(cli, session, page_name=None, **kw):
        calls.append({"ensure": page_name})
        if ensure_exc is not None:
            raise ensure_exc
        r = {"ok": True, "pageName": page_name}
        if ensure_parts is not None:
            r["parts"] = ensure_parts.get(page_name)       # 没列的页 -> None：读不回器件数
        return r

    saved = {}
    for name, fn in (("find_cli", fake_find_cli), ("invoke", fake_invoke),
                     ("ensure_sch_active", fake_ensure)):
        if hasattr(mod, name):
            saved[name] = getattr(mod, name)
            setattr(mod, name, fn)
    out, err = io.StringIO(), io.StringIO()
    rc, exc = None, None
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = getattr(mod, entry)(list(argv))
    except BaseException as e:                      # noqa: BLE001 —— 端到端要抓未捕获异常
        exc = e
    finally:
        for name, fn in saved.items():
            setattr(mod, name, fn)
    return rc, out.getvalue(), err.getvalue(), calls, exc
