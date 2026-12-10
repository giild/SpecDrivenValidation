#!/usr/bin/env python3
"""Scan Python source for function-hygiene problems common in LLM-generated code.

Rules
-----
NESTED_IMPORT        import statement inside a function body
NESTED_FUNCTION      def inside a function (warning if returned as a closure/decorator)
NESTED_CLASS         class inside a function body
MISSING_PARAM_TYPE   parameter without a type annotation
MISSING_RETURN_TYPE  function without a return annotation
MISSING_DOCSTRING    function without a docstring
UNDOCUMENTED_RAISE   function raises an exception its docstring does not mention
SILENT_EXCEPT        bare `except:` or a handler that swallows the error (pass/...)
BROAD_EXCEPT         `except Exception` that never re-raises
FUNCTION_TOO_LONG    too many code lines (warning, then error at the hard limit)
TOO_MANY_PARAMS      too many parameters
TOO_COMPLEX          cyclomatic complexity too high
DEEP_NESTING         control flow nested too deeply

Suppress a finding with a comment on the `def` line or the offending line:
    # fn-hygiene: ignore[NESTED_IMPORT]      (one or more rule ids, comma-separated)
    # fn-hygiene: ignore                     (all rules on that line)

Usage
-----
    python scan_functions.py PATH [PATH ...] [--format text|json] [thresholds...]
    cat file.py | python scan_functions.py -

Exit code: 0 = no errors, 1 = at least one error-severity finding, 2 = a file could not be parsed.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Iterator

FuncNode = (ast.FunctionDef, ast.AsyncFunctionDef)
SCOPE_BOUNDARY = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
BRANCH_NODES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.IfExp, ast.ExceptHandler, ast.Assert)
NESTING_NODES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.With, ast.AsyncWith)
DEFAULT_EXCLUDES = {".git", ".venv", "venv", "env", "node_modules", "__pycache__", "build", "dist", ".tox"}
IGNORE_RE = re.compile(r"#\s*fn-hygiene:\s*ignore(?:\[([A-Z_,\s]+)\])?")


@dataclass
class Thresholds:
    """Limits used by the size and complexity rules."""

    warn_lines: int = 50
    max_lines: int = 100
    max_params: int = 5
    warn_complexity: int = 10
    max_complexity: int = 20
    max_depth: int = 4


@dataclass
class Finding:
    """A single rule violation."""

    file: str
    line: int
    function: str
    rule: str
    severity: str
    message: str


@dataclass
class FileReport:
    """All findings for one file, plus a parse error if the file was not valid Python."""

    file: str
    functions_scanned: int = 0
    findings: list[Finding] = field(default_factory=list)
    parse_error: str | None = None


def iter_own_nodes(func: ast.AST) -> Iterator[ast.AST]:
    """Yield every node in a function body without descending into nested scopes.

    Nested defs, classes and lambdas are yielded themselves, but their bodies are not.
    """
    stack = list(reversed(getattr(func, "body", [])))
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, SCOPE_BOUNDARY):
            continue
        stack.extend(reversed(list(ast.iter_child_nodes(node))))


def suppressed_rules(lines: list[str], lineno: int) -> set[str] | None:
    """Return the rule ids suppressed on a line, {'*'} for all, or None if none."""
    if not 1 <= lineno <= len(lines):
        return None
    match = IGNORE_RE.search(lines[lineno - 1])
    if not match:
        return None
    if not match.group(1):
        return {"*"}
    return {r.strip() for r in match.group(1).split(",") if r.strip()}


def exception_name(node: ast.expr | None) -> str | None:
    """Best-effort name of the exception in a `raise` statement."""
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def code_line_count(func: ast.AST, lines: list[str]) -> int:
    """Count non-blank, non-comment lines of a function, excluding its docstring."""
    start, end = func.lineno, func.end_lineno or func.lineno
    doc_lines: set[int] = set()
    body = func.body
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
            and isinstance(body[0].value.value, str):
        doc_lines = set(range(body[0].lineno, (body[0].end_lineno or body[0].lineno) + 1))
    count = 0
    for n in range(start, end + 1):
        text = lines[n - 1].strip() if n <= len(lines) else ""
        if text and not text.startswith("#") and n not in doc_lines:
            count += 1
    return count


def complexity(func: ast.AST) -> int:
    """Approximate McCabe cyclomatic complexity of a function's own body."""
    score = 1
    for node in iter_own_nodes(func):
        if isinstance(node, BRANCH_NODES):
            score += 1
        elif isinstance(node, ast.BoolOp):
            score += len(node.values) - 1
        elif isinstance(node, ast.comprehension):
            score += 1 + len(node.ifs)
        elif hasattr(ast, "match_case") and isinstance(node, ast.match_case):
            score += 1
    return score


def max_nesting(nodes: list[ast.stmt], depth: int = 0) -> int:
    """Deepest level of nested control-flow blocks, not crossing into nested scopes."""
    deepest = depth
    for node in nodes:
        if isinstance(node, SCOPE_BOUNDARY):
            continue
        inner = depth + 1 if isinstance(node, NESTING_NODES) else depth
        orelse = getattr(node, "orelse", []) or []
        if isinstance(node, ast.If) and len(orelse) == 1 and isinstance(orelse[0], ast.If):
            deepest = max(deepest, max_nesting(orelse, depth))  # elif: same level as the if
            orelse = []
        for block in (getattr(node, "body", []) or [], orelse, getattr(node, "finalbody", []) or []):
            deepest = max(deepest, max_nesting(block, inner))
        for handler in getattr(node, "handlers", []) or []:
            deepest = max(deepest, max_nesting(handler.body, inner))
        for case in getattr(node, "cases", []) or []:
            deepest = max(deepest, max_nesting(case.body, inner + 1))
    return deepest


def is_static(func: ast.AST) -> bool:
    """True if the function is decorated with @staticmethod."""
    return any(isinstance(d, ast.Name) and d.id == "staticmethod" for d in func.decorator_list)


def contract_params(func: ast.AST, in_class: bool) -> list[ast.arg]:
    """Parameters that should carry type hints (drops a leading self/cls on methods)."""
    a = func.args
    params = [*a.posonlyargs, *a.args]
    if in_class and params and not is_static(func) and params[0].arg in ("self", "cls"):
        params = params[1:]
    return params + a.kwonlyargs + [p for p in (a.vararg, a.kwarg) if p]


def is_public(name: str) -> bool:
    """True for public names and dunder methods; False for _private ones."""
    return not name.startswith("_") or (name.startswith("__") and name.endswith("__"))


def raised_exceptions(own: list[ast.AST]) -> list[str]:
    """Sorted names of exceptions explicitly raised (ignores bare re-raise and NotImplementedError)."""
    names = {exception_name(r.exc) for r in own if isinstance(r, ast.Raise) and r.exc is not None}
    return sorted(n for n in names if n and n != "NotImplementedError")


def handler_swallows(handler: ast.ExceptHandler) -> bool:
    """True if an except block does nothing but pass / ... / continue."""
    for stmt in handler.body:
        if isinstance(stmt, (ast.Pass, ast.Continue)):
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            continue
        return False
    return True


def handler_reraises(handler: ast.ExceptHandler) -> bool:
    """True if an except block contains any raise statement."""
    return any(isinstance(n, ast.Raise) for n in ast.walk(handler))


class FunctionChecker:
    """Runs every rule against each function in a parsed module."""

    def __init__(self, path: str, source: str, limits: Thresholds) -> None:
        self.path = path
        self.lines = source.splitlines()
        self.limits = limits
        self.report = FileReport(file=path)

    def add(self, line: int, func: str, rule: str, severity: str, message: str, def_line: int) -> None:
        """Record a finding unless a suppression comment covers it."""
        for ln in {line, def_line}:
            rules = suppressed_rules(self.lines, ln)
            if rules and ("*" in rules or rule in rules):
                return
        self.report.findings.append(Finding(self.path, line, func, rule, severity, message))

    def walk(self, nodes: list[ast.stmt], prefix: str, in_class: bool) -> None:
        """Visit functions and classes recursively, building qualified names."""
        for node in nodes:
            if isinstance(node, FuncNode):
                qualname = f"{prefix}{node.name}"
                self.check_function(node, qualname, in_class)
                self.walk(node.body, f"{qualname}.<locals>.", in_class=False)
            elif isinstance(node, ast.ClassDef):
                self.walk(node.body, f"{prefix}{node.name}.", in_class=True)
            else:
                for attr in ("body", "orelse", "finalbody"):
                    self.walk(getattr(node, attr, []) or [], prefix, in_class)
                for handler in getattr(node, "handlers", []) or []:
                    self.walk(handler.body, prefix, in_class)

    def check_function(self, func: ast.AST, name: str, in_class: bool) -> None:
        """Apply all rules to one function."""
        self.report.functions_scanned += 1
        own = list(iter_own_nodes(func))
        self.check_nesting(func, name, own)
        self.check_contract(func, name, own, in_class)
        self.check_errors(func, name, own)
        self.check_size(func, name, in_class)

    def check_nesting(self, func: ast.AST, name: str, own: list[ast.AST]) -> None:
        """Rules 1 and 2: nested imports, functions and classes."""
        d = func.lineno
        returned = {n.value.id for n in own if isinstance(n, ast.Return) and isinstance(n.value, ast.Name)}
        for node in own:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                mods = ", ".join(a.name for a in node.names)
                src = f"from {node.module} " if isinstance(node, ast.ImportFrom) and node.module else ""
                self.add(node.lineno, name, "NESTED_IMPORT", "error",
                         f"`{src}import {mods}` inside function; move to module top", d)
            elif isinstance(node, FuncNode):
                if node.name in returned:
                    self.add(node.lineno, name, "NESTED_FUNCTION", "warning",
                             f"nested def `{node.name}` is returned (closure/decorator); "
                             "acceptable if intentional, otherwise lift to module level", d)
                else:
                    self.add(node.lineno, name, "NESTED_FUNCTION", "error",
                             f"nested def `{node.name}`; lift to module level and pass state as arguments", d)
            elif isinstance(node, ast.ClassDef):
                self.add(node.lineno, name, "NESTED_CLASS", "error",
                         f"class `{node.name}` defined inside function; move to module level", d)

    def check_contract(self, func: ast.AST, name: str, own: list[ast.AST], in_class: bool) -> None:
        """Rule 3: inputs (param types), outputs (return type), and documentation."""
        d = func.lineno
        missing = [p.arg for p in contract_params(func, in_class) if p.annotation is None]
        if missing:
            self.add(d, name, "MISSING_PARAM_TYPE", "error",
                     f"parameters without type hints: {', '.join(missing)}", d)
        if func.returns is None and func.name != "__init__":
            self.add(d, name, "MISSING_RETURN_TYPE", "error", "no return type annotation", d)

        doc = ast.get_docstring(func)
        if not doc and func.name != "__init__":
            self.add(d, name, "MISSING_DOCSTRING", "error" if is_public(func.name) else "warning",
                     "no docstring describing purpose, inputs, outputs and errors", d)

        undocumented = [e for e in raised_exceptions(own) if not doc or e not in doc]
        if undocumented:
            self.add(d, name, "UNDOCUMENTED_RAISE", "error",
                     f"raises {', '.join(undocumented)} but the docstring does not document it", d)

    def check_errors(self, func: ast.AST, name: str, own: list[ast.AST]) -> None:
        """Rule 3 (errors): handlers that hide failures."""
        d = func.lineno
        for node in own:
            if not isinstance(node, ast.ExceptHandler):
                continue
            if node.type is None:
                self.add(node.lineno, name, "SILENT_EXCEPT", "error",
                         "bare `except:` catches everything, including KeyboardInterrupt", d)
            elif handler_swallows(node):
                self.add(node.lineno, name, "SILENT_EXCEPT", "error",
                         "exception is caught and silently discarded", d)
            elif exception_name(node.type) in ("Exception", "BaseException") and not handler_reraises(node):
                self.add(node.lineno, name, "BROAD_EXCEPT", "warning",
                         "`except Exception` without re-raise hides the real error contract", d)

    def check_size(self, func: ast.AST, name: str, in_class: bool) -> None:
        """Rule 4: length, parameter count, complexity and nesting depth."""
        d, lim = func.lineno, self.limits
        n_lines = code_line_count(func, self.lines)
        if n_lines > lim.max_lines:
            self.add(d, name, "FUNCTION_TOO_LONG", "error",
                     f"{n_lines} code lines (limit {lim.max_lines}); split into smaller functions", d)
        elif n_lines > lim.warn_lines:
            self.add(d, name, "FUNCTION_TOO_LONG", "warning",
                     f"{n_lines} code lines (soft limit {lim.warn_lines}); consider splitting", d)

        a = func.args
        n_params = len(a.posonlyargs) + len(a.args) + len(a.kwonlyargs)
        if in_class and not is_static(func) and (a.posonlyargs or a.args):
            n_params -= 1
        if n_params > lim.max_params:
            self.add(d, name, "TOO_MANY_PARAMS", "warning",
                     f"{n_params} parameters (limit {lim.max_params}); group into a dataclass or split", d)

        cc = complexity(func)
        if cc > lim.max_complexity:
            self.add(d, name, "TOO_COMPLEX", "error", f"cyclomatic complexity {cc} (limit {lim.max_complexity})", d)
        elif cc > lim.warn_complexity:
            self.add(d, name, "TOO_COMPLEX", "warning",
                     f"cyclomatic complexity {cc} (soft limit {lim.warn_complexity})", d)

        depth = max_nesting(func.body)
        if depth > lim.max_depth:
            self.add(d, name, "DEEP_NESTING", "warning",
                     f"control flow nested {depth} levels deep (limit {lim.max_depth}); use early returns", d)


def scan_source(path: str, source: str, limits: Thresholds) -> FileReport:
    """Parse and check one source string."""
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError as exc:
        return FileReport(file=path, parse_error=f"line {exc.lineno}: {exc.msg}")
    checker = FunctionChecker(path, source, limits)
    checker.walk(tree.body, "", in_class=False)
    checker.report.findings.sort(key=lambda f: (f.line, f.rule))
    return checker.report


def collect_files(paths: list[str], excludes: set[str]) -> list[str]:
    """Expand directories into .py files, skipping excluded directory names."""
    files: list[str] = []
    for p in paths:
        if os.path.isdir(p):
            for root, dirs, names in os.walk(p):
                dirs[:] = sorted(x for x in dirs if x not in excludes)
                files += [os.path.join(root, n) for n in sorted(names) if n.endswith(".py")]
        else:
            files.append(p)
    return files


def render_text(reports: list[FileReport]) -> str:
    """Human-readable report grouped by file, with a per-rule summary."""
    out: list[str] = []
    counts: Counter[str] = Counter()
    sev: Counter[str] = Counter()
    total_funcs = 0
    for r in reports:
        total_funcs += r.functions_scanned
        if r.parse_error:
            out.append(f"\n{r.file}\n  PARSE ERROR {r.parse_error}")
            continue
        if not r.findings:
            continue
        out.append(f"\n{r.file}")
        for f in r.findings:
            counts[f.rule] += 1
            sev[f.severity] += 1
            out.append(f"  {f.line:>5}  {f.severity.upper():<7} {f.rule:<20} {f.function}: {f.message}")
    out.append(f"\nScanned {len(reports)} file(s), {total_funcs} function(s): "
               f"{sev['error']} error(s), {sev['warning']} warning(s)")
    for rule, n in counts.most_common():
        out.append(f"  {rule:<20} {n}")
    return "\n".join(out).lstrip("\n")


def main() -> int:
    """CLI entry point."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+", help="files or directories to scan; '-' reads stdin")
    ap.add_argument("--format", choices=("text", "json"), default="text")
    ap.add_argument("--warn-lines", type=int, default=Thresholds.warn_lines)
    ap.add_argument("--max-lines", type=int, default=Thresholds.max_lines)
    ap.add_argument("--max-params", type=int, default=Thresholds.max_params)
    ap.add_argument("--warn-complexity", type=int, default=Thresholds.warn_complexity)
    ap.add_argument("--max-complexity", type=int, default=Thresholds.max_complexity)
    ap.add_argument("--max-depth", type=int, default=Thresholds.max_depth)
    ap.add_argument("--exclude", action="append", default=[], help="extra directory names to skip")
    args = ap.parse_args()

    limits = Thresholds(args.warn_lines, args.max_lines, args.max_params,
                        args.warn_complexity, args.max_complexity, args.max_depth)
    reports: list[FileReport] = []
    if args.paths == ["-"]:
        reports.append(scan_source("<stdin>", sys.stdin.read(), limits))
    else:
        for path in collect_files(args.paths, DEFAULT_EXCLUDES | set(args.exclude)):
            try:
                with open(path, encoding="utf-8") as fh:
                    reports.append(scan_source(path, fh.read(), limits))
            except (OSError, UnicodeDecodeError) as exc:
                reports.append(FileReport(file=path, parse_error=str(exc)))

    if args.format == "json":
        print(json.dumps([asdict(r) for r in reports], indent=2))
    else:
        print(render_text(reports))

    if any(r.parse_error for r in reports):
        return 2
    return 1 if any(f.severity == "error" for r in reports for f in r.findings) else 0


if __name__ == "__main__":
    sys.exit(main())
