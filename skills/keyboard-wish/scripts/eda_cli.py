#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""keyboard-wish 公共模块：定位 lceda-pro 命令行并调用。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CANDIDATES = [
    "lceda-pro",
    "D:/1111111/lceda-pro/lceda-pro.exe",
    "D:/1111111/lceda-pro/lceda-pro",
    "C:/Program Files/lceda-pro/lceda-pro.exe",
    "C:/Program Files/JLCEDA Pro/lceda-pro.exe",
]
PROCESS_TIMEOUT_SEC = 1800


class CliError(RuntimeError):
    """命令行调用失败，或返回信封 ok=false。"""


def find_cli(explicit=None):
    """返回可执行的 lceda-pro 路径。找不到时抛 CliError。"""
    if explicit:
        if shutil.which(explicit) or Path(explicit).exists():
            return explicit
        raise CliError("指定的 lceda-pro 不存在: " + explicit)
    for cand in CANDIDATES:
        found = shutil.which(cand) or (cand if Path(cand).exists() else None)
        if found:
            return found
    raise CliError(
        "未找到 lceda-pro。请安装嘉立创EDA专业版 4.1.70 及以上，"
        "或用环境变量 LCEDA_PRO 指定可执行文件路径。"
    )


def _last_json_line(text):
    """取 stdout 最后一个非空行并解析为 JSON 信封。"""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise CliError("命令没有输出 JSON（stdout 为空）")
    try:
        env = json.loads(lines[-1])
    except json.JSONDecodeError as exc:
        raise CliError("输出不是 JSON: " + lines[-1][:500]) from exc
    return env


def run(cli, *args):
    """执行一条 lceda-pro 命令并解析 JSON 信封。ok=false 时抛 CliError。"""
    cmd = [cli, *args]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=PROCESS_TIMEOUT_SEC,
        )
    except FileNotFoundError as exc:
        raise CliError("无法执行 " + cli + ": " + str(exc)) from exc
    except subprocess.TimeoutExpired as exc:
        raise CliError("命令超时(%ds): %s" % (PROCESS_TIMEOUT_SEC, " ".join(cmd))) from exc
    env = _last_json_line(proc.stdout)
    if not env.get("ok"):
        raise CliError("lceda-pro 返回失败: " + json.dumps(env.get("error"), ensure_ascii=False))
    return env


def invoke(cli, session, code, args=None, timeout_ms=60000):
    """在会话中执行一段 async 函数体源码，返回信封中的 value。

    args 为 dict，经 --args 以 JSON 对象传入，源码内用 __CLI__.args 读取。
    args 序列化后超过 _ARGS_INLINE_LIMIT 字符时，自动改为把 `const __CLI__ = {args: ...};` 内嵌进源码，
    走 --code-file（Windows 命令行上限约 32KB，超了在 spawn 阶段就报 WinError 206，连 JSON 信封都没有）。
    2026-12-06 实测：布线写入 531 段线 + 96 过孔 ≈ 80KB，必须内嵌。
    """
    fd, path = tempfile.mkstemp(suffix=".js", text=True)
    inline = args is not None and len(json.dumps(args, ensure_ascii=True)) > _ARGS_INLINE_LIMIT
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            if inline:
                # __CLI__ 是 CLI 注入的保留标识符，不能重新声明（SYNTAX_ERROR: already been declared）。
                # 不传 --args 时 CLI 给的 __CLI__.args 是 undefined，这里给它赋值即可。
                fh.write("var __KW_ARGS = " + json.dumps(args, ensure_ascii=True) + ";\n"
                         "__CLI__.args = __KW_ARGS;\n")
            fh.write(code)
        cmd = ["invoke", "--session", session, "--code-file", path, "--timeout", str(timeout_ms)]
        if args is not None and not inline:
            cmd += ["--args", json.dumps(args, ensure_ascii=True)]
        env = run(cli, *cmd)
    finally:
        Path(path).unlink(missing_ok=True)
    # L-09（2026-12-10 独立审查）：旧写法 `return env["value"]` 在信封 ok=true 但【没有
    # value 键】时抛 KeyError。调用方全都只 `except CliError` → KeyError 逃出去变成
    # 未捕获异常或 rc 1，被门禁当成「设计不通过」，而真实原因是「EDA 没给结果」。
    # 探针（_probe_l09.py）确认：只有「缺 value 键」会 KeyError；value 为 null / 0 /
    # 空串 / 空列表都是合法返回，不动它们。
    if "value" not in env:
        raise CliError("lceda-pro 信封 ok=true 但没有 value 键（无法取结果）："
                       + json.dumps(env, ensure_ascii=False)[:500])
    return env["value"]


_ARGS_INLINE_LIMIT = 20000   # Windows 命令行上限约 32KB，留余量


def open_session(cli, path=None, headless=True):
    """打开一个会话（默认无头），返回 sessionId。调用方负责 close_session。"""
    args = ["open", "--headless", "true" if headless else "false"]
    if path:
        args += ["--path", path]
    env = run(cli, *args)
    sid = (env.get("value") or {}).get("sessionId")
    if not sid:
        raise CliError("open 未返回 sessionId: " + json.dumps(env, ensure_ascii=False))
    return sid


def close_session(cli, sid):
    """只关闭 CLI 自己开的会话。origin=user 的窗口属于用户，禁止关闭。"""
    if not sid:
        return
    try:
        run(cli, "session", "close", "--session", sid, "--destroy", "true")
    except CliError as exc:
        print("[warn] 关闭会话 " + sid + " 失败: " + str(exc), file=sys.stderr)


def _selftest() -> int:
    """登记式自测：分母 = 登记条数。2026-12-10 为 L-09 加。"""
    cases = []

    def case(name, fn):
        cases.append((name, fn))

    def ok(msg=""):
        return (True, "")

    def bad(msg):
        return (False, msg)

    real_run = run

    def with_env(env):
        """临时把 run 换成返回固定信封的假实现。"""
        global run
        run = lambda cli, *a, **kw: env          # noqa: E731

    def restore():
        global run
        run = real_run

    def _ret(env):
        try:
            with_env(env)
            return ok("返回 %r" % (invoke("c", "s", "code"),))
        except BaseException as exc:              # noqa: BLE001
            return bad("抛了 %s: %s" % (type(exc).__name__, exc))
        finally:
            restore()

    case("E1 正常信封 → 返回 value", lambda: _ret({"ok": True, "value": {"a": 1}}))
    case("E2 value 为 null → 返回 None（合法）", lambda: _ret({"ok": True, "value": None}))
    case("E3 value 为 0 → 返回 0（假值但合法，不能用 or 判空）",
         lambda: _ret({"ok": True, "value": 0}))
    case("E4 value 为空串 → 返回空串", lambda: _ret({"ok": True, "value": ""}))
    case("E5 value 为空列表 → 返回空列表", lambda: _ret({"ok": True, "value": []}))

    def _e6():
        try:
            with_env({"ok": True})
            invoke("c", "s", "code")
            return bad("没抛异常（缺 value 应当抛 CliError）")
        except CliError:
            return ok()
        except KeyError as exc:
            return bad("抛了 KeyError 而非 CliError（L-09 未修）：%s" % exc)
        finally:
            restore()
    case("E6 缺 value 键 → 抛 CliError 不是 KeyError（L-09）", _e6)

    def _e7():
        # ⚠ 不能用 with_env：假 run 直接返回信封，绕过了【真 run 的 ok 检查】，
        # 于是 invoke 拿到的 env 已是「ok=false 但被当成功返回」—— 测的是假实现。
        # 这里必须让【真 run】跑，只是把 subprocess 换掉。
        import subprocess as _sp
        real_sp_run = _sp.run

        class _FakeProc:
            returncode = 0
            stdout = '{"ok": false, "error": {"code": "X"}}'
            stderr = ""

        def _fake_run(cmd, **kw):
            return _FakeProc()

        _sp.run = _fake_run
        try:
            invoke("c", "s", "code")
            return bad("ok=false 应当抛 CliError")
        except CliError as exc:
            return ok() if "X" in str(exc) else bad("报文没带 error 原文：%s" % exc)
        except BaseException as exc:              # noqa: BLE001
            return bad("抛了 %s" % type(exc).__name__)
        finally:
            _sp.run = real_sp_run
            restore()
    case("E7 ok=false → 真 run 抛 CliError（不经过假 run）", _e7)

    def _e8():
        try:
            _last_json_line("")
            return bad("空 stdout 应当抛 CliError")
        except CliError:
            return ok()
        except BaseException as exc:              # noqa: BLE001
            return bad("抛了 %s" % type(exc).__name__)
    case("E8 _last_json_line：stdout 空 → CliError", _e8)

    def _e9():
        try:
            _last_json_line("不是 JSON")
            return bad("末行非 JSON 应当抛 CliError")
        except CliError:
            return ok()
        except BaseException as exc:              # noqa: BLE001
            return bad("抛了 %s" % type(exc).__name__)
    case("E9 _last_json_line：末行不是 JSON → CliError", _e9)

    def _e10():
        got = _last_json_line('{\"a\":1}\n\n{\"ok\":true,\"value\":7}\n\n')
        return ok() if got == {"ok": True, "value": 7} else bad("得到 %r" % (got,))
    case("E10 _last_json_line：多行取最后一个非空行", _e10)

    def _e11():
        try:
            with_env({"ok": True, "trace": "abc"})
            invoke("c", "s", "code")
            return bad("没抛异常")
        except CliError as exc:
            return ok() if "trace" in str(exc) and "abc" in str(exc) \
                else bad("报文没保留信封原文：%s" % exc)
        finally:
            restore()
    case("E11 缺 value 的报文保留信封原文（便于定位）", _e11)

    def _e12():
        try:
            with_env({"ok": True})
            open_session("c")
            return bad("没抛异常")
        except CliError as exc:
            return ok() if "sessionId" in str(exc) else bad("报文异常：%s" % exc)
        finally:
            restore()
    case("E12 open_session 缺 value → CliError 且点名 sessionId", _e12)

    n_ok = 0
    for name, fn in cases:
        try:
            good, msg = fn()
        except Exception as exc:                  # noqa: BLE001
            good, msg = False, "异常 %s: %s" % (type(exc).__name__, exc)
        n_ok += bool(good)
        print("  [%s] %s%s" % ("PASS" if good else "FAIL", name,
                               ("  <- " + msg) if not good else ""))
    print("eda_cli selftest %d/%d" % (n_ok, len(cases)))
    return 0 if n_ok == len(cases) else 1


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--selftest" in argv:
        return _selftest()
    if not argv:
        print(__doc__)
        return 2
    cli = find_cli(os.environ.get("LCEDA_PRO"))
    print(json.dumps(run(cli, *argv), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
