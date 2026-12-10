#!/usr/bin/env python3
"""Deterministic conformance check: does the diff match the change spec?

Usage:
    python check_conformance.py <.change-specs/TICKET-ID> [--repo PATH]
                                [--head REF] [--json] [--out FILE]

Compares the diff from spec.base_commit to --head (default HEAD) against
spec.yaml and reports findings in four groups:

  scope      every changed symbol / config key is declared, every declared
             change happened (Python: symbol level; other code: file level;
             yaml/json/toml: key level). Docstring/comment/formatting-only
             changes are ignored.
  signature  Python parameter names, order, annotations and return type match
             the spec interface (types are normalized before comparison).
  effects    calls added to a changed symbol that read env/clock/randomness/
             files or write files/network/db/subprocess/logs, compared with
             the declared reads/writes.
  hygiene    spec lock, unapproved amendments, size vs estimate, removed
             raise/assert statements.

Exit code 0 when there are no errors, 1 otherwise.
"""
import argparse
import ast
import copy
import fnmatch
import hashlib
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import yaml

CONFIG_EXT = (".yaml", ".yml", ".json", ".toml")
SIZE_LIMIT = {"small": 20, "medium": 80, "large": None}
NONE_VALUES = (None, "none", "None", [], "")


# --------------------------------------------------------------------- git --

def git(repo, *args, check=True):
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout if r.returncode == 0 else None


def parse_diff(text):
    """Return {key: {'old': path|None, 'new': path|None, 'old_lines': set, 'new_lines': set}}"""
    files, cur = {}, None
    old_path = new_path = None
    for line in text.splitlines():
        if line.startswith("diff --git "):
            cur, old_path, new_path = None, None, None
        elif line.startswith("--- "):
            p = line[4:].strip()
            old_path = None if p == "/dev/null" else p[2:]
        elif line.startswith("+++ "):
            p = line[4:].strip()
            new_path = None if p == "/dev/null" else p[2:]
            key = new_path or old_path
            cur = files.setdefault(key, {"old": old_path, "new": new_path,
                                         "old_lines": set(), "new_lines": set()})
        elif line.startswith("@@") and cur is not None:
            m = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
            a, b = int(m.group(1)), int(m.group(2) or 1)
            c, d = int(m.group(3)), int(m.group(4) or 1)
            cur["old_lines"].update(range(a, a + b))
            cur["new_lines"].update(range(c, c + d))
    return files


def renamed_or_binary_only(repo, base, head):
    """Files that changed with no text hunks (pure renames, binary, mode)."""
    out = git(repo, "diff", "--name-status", "-M", base, head)
    entries = []
    for line in out.splitlines():
        parts = line.split("\t")
        status = parts[0]
        entries.append((status, parts[1:]))
    return entries


# ------------------------------------------------------------- python ast --

def symbol_spans(tree):
    """Classes (recursively) and functions directly in a module or class.
    Functions nested inside functions belong to their enclosing function."""
    spans = []

    def visit(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                qual = f"{prefix}.{child.name}" if prefix else child.name
                start = min([child.lineno] + [d.lineno for d in child.decorator_list])
                spans.append((qual, start, child.end_lineno, child))
                if isinstance(child, ast.ClassDef):
                    visit(child, qual)

    visit(tree, "")
    return spans


def attribute(lines, spans):
    """Map each line number to the innermost symbol containing it."""
    result = {}
    for ln in lines:
        best = None
        for qual, s, e, _ in spans:
            if s <= ln <= e and (best is None or (e - s) < (best[2] - best[1])):
                best = (qual, s, e)
        result.setdefault(best[0] if best else "<module>", set()).add(ln)
    return result


def _strip_docstring(body):
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
            and isinstance(body[0].value.value, str):
        return body[1:]
    return body


def normalized(node, kind):
    """AST dump of a symbol ignoring docstrings, comments, formatting and
    (for classes and modules) the bodies of member definitions."""
    n = copy.deepcopy(node)
    n.body = _strip_docstring(n.body)
    if kind in ("class", "module"):
        n.body = [s for s in n.body
                  if not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    return ast.dump(n, include_attributes=False)


def module_without_imports(node):
    n = copy.deepcopy(node)
    n.body = [s for s in _strip_docstring(n.body)
              if not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                                    ast.Import, ast.ImportFrom))]
    return ast.dump(n, include_attributes=False)


def find_node(tree, qual, spans):
    if qual == "<module>":
        return tree, "module"
    for q, _, _, node in spans:
        if q == qual:
            return node, ("class" if isinstance(node, ast.ClassDef) else "function")
    return None, None


# ----------------------------------------------------------- type normalize --

_BUILTIN_ALIASES = {"List": "list", "Dict": "dict", "Set": "set", "Tuple": "tuple",
                    "FrozenSet": "frozenset", "Type": "type", "Text": "str"}


def norm_type(expr):
    if expr is None:
        return None
    if isinstance(expr, str):
        try:
            expr = ast.parse(expr, mode="eval").body
        except SyntaxError:
            return expr.replace(" ", "")

    def walk(n):
        if isinstance(n, ast.Constant):
            if n.value is None:
                return {"None"}
            if isinstance(n.value, str):
                return walk(ast.parse(n.value, mode="eval").body)
            return {repr(n.value)}
        if isinstance(n, ast.Name):
            return {_BUILTIN_ALIASES.get(n.id, n.id)}
        if isinstance(n, ast.Attribute):
            return {_BUILTIN_ALIASES.get(n.attr, n.attr)}
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.BitOr):
            return walk(n.left) | walk(n.right)
        if isinstance(n, ast.Subscript):
            base = next(iter(walk(n.value)))
            elts = n.slice.elts if isinstance(n.slice, ast.Tuple) else [n.slice]
            if base == "Optional":
                return walk(elts[0]) | {"None"}
            if base == "Union":
                out = set()
                for e in elts:
                    out |= walk(e)
                return out
            inner = ",".join("|".join(sorted(walk(e))) for e in elts)
            return {f"{base}[{inner}]"}
        return {ast.unparse(n).replace(" ", "")}

    return "|".join(sorted(walk(expr)))


def code_params(fn):
    a = fn.args
    positional = a.posonlyargs + a.args
    defaults = [None] * (len(positional) - len(a.defaults)) + list(a.defaults)
    params = [(p, d) for p, d in zip(positional, defaults)]
    if a.vararg:
        params.append((a.vararg, None))
    params += list(zip(a.kwonlyargs, a.kw_defaults))
    if a.kwarg:
        params.append((a.kwarg, None))
    return params


def check_signature(cid, fn, iface, findings):
    spec_params = ((iface.get("inputs") or {}).get("params")) or []
    params = code_params(fn)
    if params and params[0][0].arg in ("self", "cls") and \
            (not spec_params or spec_params[0].get("name") not in ("self", "cls")):
        params = params[1:]
    code_names = [p.arg for p, _ in params]
    spec_names = [p.get("name") for p in spec_params]
    if code_names != spec_names:
        findings.append(("error", "signature", cid,
                         f"parameters {code_names} != spec {spec_names}"))
        return
    for (p, default), sp in zip(params, spec_params):
        if p.arg in ("self", "cls"):
            continue
        if p.annotation is None:
            findings.append(("error", "signature", cid, f"parameter '{p.arg}' is not annotated"))
        elif sp.get("type") and norm_type(p.annotation) != norm_type(sp["type"]):
            findings.append(("error", "signature", cid,
                             f"parameter '{p.arg}' type {ast.unparse(p.annotation)} != spec {sp['type']}"))
        spec_has_default = "default" in sp and sp["default"] is not None
        if default is not None and not spec_has_default:
            findings.append(("warning", "signature", cid,
                             f"parameter '{p.arg}' has a default but spec declares it required"))
        if default is None and spec_has_default:
            findings.append(("error", "signature", cid,
                             f"parameter '{p.arg}' has no default but spec declares {sp['default']!r}"))
    ret = ((iface.get("outputs") or {}).get("returns") or {}).get("type")
    if ret is not None:
        if fn.returns is None:
            findings.append(("error", "signature", cid, "return type is not annotated"))
        elif norm_type(fn.returns) != norm_type(str(ret)):
            findings.append(("error", "signature", cid,
                             f"return type {ast.unparse(fn.returns)} != spec {ret}"))


# ---------------------------------------------------------------- effects --

EFFECT_PATTERNS = {
    "write": [r"\.write(lines)?$", r"^(requests|httpx|aiohttp|urllib\.request)\.",
              r"^socket\.", r"^subprocess\.",
              r"^os\.(system|remove|unlink|rename|replace|makedirs|mkdir|rmdir|putenv|unsetenv)$",
              r"^shutil\.", r"\.(execute|executemany|commit|bulk_create|save|insert_one|update_one|"
                            r"delete_one|publish|send|put_object|set)$"],
    "log": [r"^(logging|logger|log|LOGGER|_log|_logger)\.\w+$", r"^print$"],
    "env": [r"^os\.(getenv|environ\.get)$"],
    "clock": [r"^time\.(time|monotonic|perf_counter|time_ns)$",
              r"(^|\.)datetime\.(now|utcnow|today)$", r"(^|\.)date\.today$"],
    "random": [r"^random\.\w+$", r"(^|\.)uuid[14]$", r"^secrets\.\w+$"],
}


def effects_of(node):
    found = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Call):
            name = ast.unparse(n.func)
            if name == "open":
                mode = None
                if len(n.args) > 1:
                    mode = ast.unparse(n.args[1])
                for kw in n.keywords:
                    if kw.arg == "mode":
                        mode = ast.unparse(kw.value)
                found.add(("write" if mode and re.search(r"[wax+]", mode) else "file-read", "open"))
                continue
            for cat, pats in EFFECT_PATTERNS.items():
                if any(re.search(p, name) for p in pats):
                    found.add((cat, name))
                    break
        elif isinstance(n, ast.Attribute) and ast.unparse(n) == "os.environ":
            found.add(("env", "os.environ"))
    return found


def safety_count(node):
    return sum(isinstance(n, (ast.Raise, ast.Assert)) for n in ast.walk(node))


# ----------------------------------------------------------------- config --

def flatten(obj, prefix=""):
    out = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.update(flatten(v, f"{prefix}.{k}" if prefix else str(k)))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out.update(flatten(v, f"{prefix}.{i}" if prefix else str(i)))
    else:
        out[prefix] = obj
    return out


def load_config(path, text):
    if text is None:
        return {}
    if path.endswith((".yaml", ".yml")):
        return yaml.safe_load(text) or {}
    if path.endswith(".json"):
        return json.loads(text)
    return tomllib.loads(text)


def key_matches(key, pattern):
    ks, ps = key.split("."), pattern.split(".")
    if len(ks) < len(ps):
        return False
    return all(p == "*" or p == k for p, k in zip(ps, ks))


# ------------------------------------------------------------------- main --

def symbol_declared(file, qual, declared):
    for f, s in declared:
        if f != file:
            continue
        if s == qual:
            return True
        if s.endswith(".*") and qual.startswith(s[:-1]):
            return True
    return False


def run(tdir, repo, head):
    findings = []
    add = lambda sev, grp, item, msg: findings.append((sev, grp, item, msg))

    spec_path = tdir / "spec.yaml"
    raw = spec_path.read_bytes()
    spec = yaml.safe_load(raw)
    base = spec["base_commit"]

    # hygiene: lock and status
    lock = tdir / "spec.lock"
    if spec.get("status") != "approved":
        add("error", "hygiene", "spec", f"spec status is '{spec.get('status')}', not approved")
    if not lock.exists():
        add("error", "hygiene", "spec", "spec.lock missing; spec was never locked")
    elif lock.read_text().strip() != hashlib.sha256(raw).hexdigest():
        add("error", "hygiene", "spec", "spec.yaml changed after locking")

    amend_path = tdir / "amendments.yaml"
    if amend_path.exists():
        for a in yaml.safe_load(amend_path.read_text()) or []:
            if a.get("status") != "approved":
                add("error", "hygiene", a.get("id", "?"),
                    f"amendment is {a.get('status')}: {a.get('what')}")
            else:
                add("warning", "hygiene", a.get("id", "?"),
                    "approved amendment; confirm it was folded into the locked spec")

    changes = spec.get("changes") or []
    configs = spec.get("config_changes") or []
    allow = spec.get("allowlist") or []
    declared = set()
    for c in changes:
        declared.add((c["file"], c["symbol"]))
        if c.get("kind") == "rename" and c.get("renamed_from"):
            declared.add((c["file"], c["renamed_from"]))
    declared_files = {c["file"] for c in changes}
    config_files = {k["file"] for k in configs}

    diff = parse_diff(git(repo, "diff", "-U0", "-M", "--no-color", base, head))
    for status, paths in renamed_or_binary_only(repo, base, head):
        key = paths[-1]
        if key not in diff:
            diff[key] = {"old": paths[0] if status[0] != "A" else None,
                         "new": paths[-1] if status[0] != "D" else None,
                         "old_lines": set(), "new_lines": set()}

    touched = {}           # (file, qual) -> changed line count
    py_trees = {}          # path -> (old_tree, old_spans, new_tree, new_spans)
    seen_config_keys = set()

    for key, f in sorted(diff.items()):
        path = f["new"] or f["old"]
        if any(fnmatch.fnmatch(path, pat) for pat in allow):
            continue
        if path.startswith(".change-specs/"):
            continue

        if path.endswith(".py"):
            old_src = git(repo, "show", f"{base}:{f['old']}", check=False) if f["old"] else None
            new_src = git(repo, "show", f"{head}:{f['new']}", check=False) if f["new"] else None
            try:
                old_tree = ast.parse(old_src) if old_src else ast.Module(body=[], type_ignores=[])
                new_tree = ast.parse(new_src) if new_src else ast.Module(body=[], type_ignores=[])
            except SyntaxError as e:
                add("error", "scope", path, f"cannot parse: {e}")
                continue
            old_spans, new_spans = symbol_spans(old_tree), symbol_spans(new_tree)
            py_trees[path] = (old_tree, old_spans, new_tree, new_spans)
            per_sym = {}
            for q, lines in attribute(f["old_lines"], old_spans).items():
                per_sym[q] = per_sym.get(q, 0) + len(lines)
            for q, lines in attribute(f["new_lines"], new_spans).items():
                per_sym[q] = per_sym.get(q, 0) + len(lines)
            if not f["old"] or not f["new"]:   # whole file added or deleted
                for q, *_ in (new_spans if f["new"] else old_spans):
                    per_sym.setdefault(q, 1)
            for q, n in per_sym.items():
                on, ok = find_node(old_tree, q, old_spans)
                nn, nk = find_node(new_tree, q, new_spans)
                if on is not None and nn is not None and normalized(on, ok) == normalized(nn, nk):
                    continue   # cosmetic only
                if q == "<module>" and on is not None and nn is not None and \
                        module_without_imports(on) == module_without_imports(nn) and \
                        not symbol_declared(path, q, declared):
                    add("warning", "scope", f"{path}::<module>", "undeclared import changes")
                    continue
                touched[(path, q)] = n
        elif path.endswith(CONFIG_EXT) and path in config_files:
            old = flatten(load_config(path, git(repo, "show", f"{base}:{f['old']}", check=False) if f["old"] else None))
            new = flatten(load_config(path, git(repo, "show", f"{head}:{f['new']}", check=False) if f["new"] else None))
            changed = {k for k in old.keys() | new.keys() if old.get(k, object()) != new.get(k, object())}
            pats = [k for k in configs if k["file"] == path]
            for k in sorted(changed):
                hit = [p for p in pats if key_matches(k, p["key"])]
                if hit:
                    seen_config_keys.update(p["id"] for p in hit)
                else:
                    add("error", "scope", f"{path}:{k}", "undeclared config key change")
        else:
            if path in declared_files:
                touched[(path, "<file>")] = len(f["old_lines"]) + len(f["new_lines"])
            else:
                add("error", "scope", path, "undeclared file change")

    # undeclared symbols
    for (path, q), n in sorted(touched.items()):
        if q == "<file>":
            continue
        if not symbol_declared(path, q, declared):
            add("error", "scope", f"{path}::{q}", f"undeclared change ({n} lines)")

    # declared changes that did or didn't happen, plus per-change checks
    for c in changes:
        cid, path, sym, kind = c["id"], c["file"], c["symbol"], c.get("kind")
        if not path.endswith(".py"):
            if (path, "<file>") not in touched:
                add("error", "scope", cid, f"declared change to {path} not found in diff")
            else:
                add("warning", "scope", cid,
                    f"{path}: non-Python file checked at file level only; review symbol scope manually")
            continue
        trees = py_trees.get(path)
        if trees is None:
            add("error", "scope", cid, f"declared change to {path}::{sym} not found in diff")
            continue
        old_tree, old_spans, new_tree, new_spans = trees
        old_node, _ = find_node(old_tree, c.get("renamed_from") or sym, old_spans)
        new_node, _ = find_node(new_tree, sym, new_spans)

        if kind == "add" and new_node is None:
            add("error", "scope", cid, f"{sym} was not added")
        elif kind == "delete":
            if new_node is not None:
                add("error", "scope", cid, f"{sym} still exists")
            continue
        elif kind == "rename":
            if new_node is None:
                add("error", "scope", cid, f"{sym} does not exist after rename")
            stale, _ = find_node(new_tree, c.get("renamed_from"), new_spans)
            if stale is not None:
                add("error", "scope", cid, f"{c.get('renamed_from')} still exists after rename")
        elif kind == "modify" and (path, sym) not in touched:
            add("error", "scope", cid, f"{sym} has no substantive change")
        if new_node is None:
            continue

        # size
        limit = SIZE_LIMIT.get(c.get("size"))
        n = touched.get((path, sym), 0)
        if limit and n > 2 * limit:
            add("warning", "hygiene", cid, f"{n} changed lines vs size '{c['size']}' (limit ~{limit})")

        # signature
        if isinstance(new_node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            check_signature(cid, new_node, c.get("interface") or {}, findings)

        # effects: only those newly introduced
        iface = c.get("interface") or {}
        writes = (iface.get("outputs") or {}).get("writes")
        reads = (iface.get("inputs") or {}).get("reads")
        added = effects_of(new_node) - (effects_of(old_node) if old_node is not None else set())
        for cat, name in sorted(added):
            if cat in ("write", "log"):
                if writes in NONE_VALUES:
                    add("error" if cat == "write" else "warning", "effects", cid,
                        f"new {cat} effect '{name}' but spec declares writes: none")
                else:
                    add("info", "effects", cid, f"new {cat} effect '{name}'; declared writes: {writes}")
            else:
                declared_text = " ".join(map(str, reads if isinstance(reads, list) else [reads])).lower()
                keywords = {"env": ("env", "environ"), "clock": ("clock", "time", "now", "date"),
                            "random": ("random", "uuid", "secrets")}.get(cat, ())
                if reads in NONE_VALUES:
                    add("error", "effects", cid,
                        f"new {cat} input '{name}' but spec declares reads: none")
                elif keywords and not any(k in declared_text for k in keywords):
                    add("error", "effects", cid,
                        f"new {cat} input '{name}' not declared in reads: {reads}")
                else:
                    add("info", "effects", cid, f"new {cat} input '{name}'; declared reads: {reads}")

        # removed safety checks
        if old_node is not None and safety_count(new_node) < safety_count(old_node):
            add("warning", "hygiene", cid,
                f"raise/assert count dropped {safety_count(old_node)} -> {safety_count(new_node)}")

    for k in configs:
        if k["id"] not in seen_config_keys:
            add("error", "scope", k["id"], f"declared config change {k['file']}:{k['key']} not found")

    return findings, base


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ticket_dir")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out", help="also write JSON results to this file")
    args = ap.parse_args()

    findings, base = run(Path(args.ticket_dir), Path(args.repo), args.head)
    errors = [f for f in findings if f[0] == "error"]
    result = {
        "base": base, "head": args.head,
        "verdict": "FAIL" if errors else "PASS",
        "counts": {s: sum(f[0] == s for f in findings) for s in ("error", "warning", "info")},
        "findings": [dict(zip(("severity", "group", "item", "message"), f)) for f in findings],
    }
    if args.out:
        Path(args.out).write_text(json.dumps(result, indent=2))
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        for sev, grp, item, msg in sorted(findings, key=lambda f: ("error", "warning", "info").index(f[0])):
            print(f"{sev.upper():8}{grp:10}{item}: {msg}")
        print(f"\nVerdict: {result['verdict']}  {result['counts']}")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
