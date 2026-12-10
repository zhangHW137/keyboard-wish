#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AST 未定义名扫描：找出函数内被读取、但在任何外层作用域都不存在的名字。

为什么需要它（2026-12-10 事故）：
  verify_sch.py 把 main() 的判定逻辑抽成纯函数 judge_page() 时，只替换了部分打印行，
  漏掉两行引用旧局部变量 mism/no_pin/count_diff/missing_nets/unnamed 的打印语句。
  结果 main() 任何运行都 NameError、--out 报告永远写不出；
  而 --selftest 12/12 全绿——selftest 只测纯函数，从不调 main()。
  补丁脚本自己的「残留旧变量」断言清单也不完整（只查 len(wires) 这类带调用的写法，
  没查裸变量名），所以补丁自检也通过了。
  这类「局部变量搬走后的残留引用」用作用域分析能一次扫出来，成本远低于端到端复现。

边界（故意做的取舍）：
  · 只查 NameError，不查 UnboundLocalError（先用后赋）。宁漏勿误报：门禁误报会被关掉。
  · 作用域链按词法规则走：函数体不进入嵌套 def/class；嵌套函数能看到外层函数的局部名。
  · 类体里的名字对方法可见（保守，避免误报；Python 实际不可见，但本仓库无此写法）。
  · 出现 `from x import *` 时作用域无法静态确定 -> 退出码 2（不作判定），不猜。

用法：
  python scan_undefined.py                # 扫本目录全部 .py（不含 __pycache__）
  python scan_undefined.py a.py b.py      # 只扫指定文件
退出码：0 无未定义名；1 有；2 用法错误或无法判定。
"""
from __future__ import annotations

import argparse
import ast
import builtins
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

# 模块级隐式存在的名字
MODULE_EXTRA = {"__name__", "__file__", "__doc__", "__package__", "__spec__",
                "__loader__", "__builtins__", "__class__"}
BUILTINS = set(dir(builtins))


class _Undecidable(Exception):
    """出现星号导入，作用域无法静态确定。"""


def _iter_fields_skip(node, skip):
    """遍历 node 的子 AST 节点，跳过 skip 里的字段名（如 body）。"""
    for field, val in ast.iter_fields(node):
        if field in skip:
            continue
        if isinstance(val, list):
            for x in val:
                if isinstance(x, ast.AST):
                    yield x
        elif isinstance(val, ast.AST):
            yield val


def _walk_own(body):
    """遍历语句树，但不进入嵌套 def/class/lambda 的体。

    嵌套函数的装饰器、默认参数、基类在外层作用域求值，所以 body 之外的字段照常遍历。
    首版用 iter_child_nodes 判 child 是不是 FunctionDef —— 错：FunctionDef 的 body 字段
    展开后是「一条条语句」而不是 FunctionDef 本身，于是内层函数体被整个遍历进来，
    报出几百条假未定义名。必须按字段名跳过 body。
    """
    stack = list(body)
    while stack:
        n = stack.pop()
        yield n
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            stack.extend(_iter_fields_skip(n, ("body",)))
        else:
            stack.extend(ast.iter_child_nodes(n))


def _store_names(node):
    """取赋值目标里的名字。`a.b = 1` 里的 a 是 Load，不能算。"""
    return {n.id for n in ast.walk(node)
            if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del))}


def _comprehension_targets(generators):
    """推导式各 for 子句绑定的目标名。"""
    names = set()
    for g in generators:
        names |= _store_names(g.target)
    return names


def _collect_defined(nodes, extra=()):
    names = set(extra)
    for n in nodes:
        if isinstance(n, ast.Assign):
            for t in n.targets:
                names |= _store_names(t)
        elif isinstance(n, (ast.AugAssign, ast.AnnAssign)):
            names |= _store_names(n.target)
        elif isinstance(n, (ast.For, ast.AsyncFor)):
            names |= _store_names(n.target)
        elif isinstance(n, (ast.With, ast.AsyncWith)):
            for it in n.items:
                if it.optional_vars is not None:
                    names |= _store_names(it.optional_vars)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            names.add(n.name)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for al in n.names:
                if al.name == "*":
                    raise _Undecidable("出现 from ... import *")
                names.add((al.asname or al.name).split(".")[0])
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(n.name)
        elif isinstance(n, ast.NamedExpr):
            names |= _store_names(n.target)
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            names |= set(n.names)
        elif isinstance(n, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            # 推导式有独立作用域：最外层 for 的目标名在本推导式内可见。
            # 这里并入「可见」，代价是推导式外面误用它不会被报（宁漏勿误报）。
            names |= _comprehension_targets(n.generators)
    return names


def _param_names(fn):
    a = fn.args
    names = {arg.arg for arg in list(a.posonlyargs) + list(a.args) + list(a.kwonlyargs)}
    if a.vararg:
        names.add(a.vararg.arg)
    if a.kwarg:
        names.add(a.kwarg.arg)
    return names


def _own_defined(fn):
    return _collect_defined(_walk_own(fn.body), _param_names(fn))


def _own_used(fn):
    out = {}
    for n in _walk_own(fn.body):
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Load, ast.Del)):
            out.setdefault(n.id, n.lineno)
    return out


def _module_defined(tree):
    return _collect_defined(_walk_own(tree.body), MODULE_EXTRA)


def scan_source(src: str, label: str):
    """返回 [(label, 作用域名, 未定义名, 行号)]。"""
    tree = ast.parse(src, filename=label)
    mod_names = _module_defined(tree)
    findings = []

    def visit(node, enclosing):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            own = _own_defined(node)
            visible = own | mod_names | BUILTINS
            for s in enclosing:
                visible |= s
            for nm, ln in sorted(_own_used(node).items()):
                if nm not in visible:
                    findings.append((label, node.name, nm, ln))
            inner = enclosing + [own]
            for child in ast.iter_child_nodes(node):
                visit(child, inner)
            return
        if isinstance(node, ast.ClassDef):
            own = _collect_defined(_walk_own(node.body))
            inner = enclosing + [own]
            for child in ast.iter_child_nodes(node):
                visit(child, inner)
            return
        if isinstance(node, ast.Lambda):
            # lambda 体是表达式：可见集 = 参数 + 外层作用域 + 模块名 + 内置。
            # 只遍历 lambda 的 body 字段（args 已计入参数），不能 ast.walk(node) ——
            # 那会把参数定义节点也算进遍历，但参数是 Store 不会被误报；
            # 真正的问题是 lambda 体内若套推导式，目标名要并入可见集。
            own = _param_names(node)
            visible = own | mod_names | BUILTINS
            for s in enclosing:
                visible |= s
            for sub in _iter_fields_skip(node, ("args",)):
                for deeper in ast.walk(sub):
                    if isinstance(deeper, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
                        visible |= _comprehension_targets(deeper.generators)
                    elif isinstance(deeper, ast.NamedExpr):
                        visible |= _store_names(deeper.target)
            for sub in _iter_fields_skip(node, ("args",)):
                for n in ast.walk(sub):
                    if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Load, ast.Del)):
                        if n.id not in visible:
                            findings.append((label, "<lambda>", n.id, n.lineno))
            return
        for child in ast.iter_child_nodes(node):
            visit(child, enclosing)

    for child in ast.iter_child_nodes(tree):
        visit(child, [])
    return findings


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="*", help="要扫的 .py；不给则扫本目录全部 .py")
    ns = ap.parse_args(argv)

    if ns.paths:
        files = [Path(p) for p in ns.paths]
    else:
        files = sorted(p for p in HERE.glob("*.py") if p.name != "scan_undefined.py")
    if not files:
        print("没有可扫的文件", file=sys.stderr)
        return 2

    all_findings = []
    for f in files:
        try:
            src = f.read_text(encoding="utf-8")
        except OSError as exc:
            print("读不了 %s：%s" % (f, exc), file=sys.stderr)
            return 2
        try:
            all_findings.extend(scan_source(src, f.name))
        except _Undecidable as exc:
            print("无法判定 %s：%s" % (f.name, exc), file=sys.stderr)
            return 2
        except SyntaxError as exc:
            print("语法错 %s：%s" % (f.name, exc), file=sys.stderr)
            return 2

    for label, scope, nm, ln in all_findings:
        print("%s:%d  作用域 %s  未定义名 %s" % (label, ln, scope, nm))
    print("scan_undefined：扫 %d 个文件，未定义名 %d 处" % (len(files), len(all_findings)))
    return 1 if all_findings else 0


if __name__ == "__main__":
    sys.exit(main())
