#!/usr/bin/env python3
"""Validate a change spec and optionally lock it.

Usage:
    python check_spec.py <spec.yaml> [--repo PATH] [--lock] [--json]

Checks:
  - required fields and id formats
  - unique ids, traces_to points at real acceptance criteria
  - tasks reference real changes, no dependency cycles
  - modify/delete/rename symbols exist at base_commit
    (Python: symbol level via ast; other languages: file level)
  - with --lock: status is approved, open_questions empty, writes spec.lock

Exit code 0 when no errors, 1 otherwise.
"""
import argparse
import ast
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import yaml

ID_PATTERNS = {
    "ac": re.compile(r"^AC-\d+$"),
    "task": re.compile(r"^T\d+$"),
    "change": re.compile(r"^C\d+$"),
    "config": re.compile(r"^K\d+$"),
}
CHANGE_KINDS = {"add", "modify", "delete", "rename"}
SIZES = {"small", "medium", "large"}


def python_symbols(source: str) -> set:
    """Return qualified names of all functions and classes in a Python source."""
    tree = ast.parse(source)
    names = {"<module>"}

    def visit(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                qual = f"{prefix}.{child.name}" if prefix else child.name
                names.add(qual)
                visit(child, qual)

    visit(tree, "")
    return names


def git_show(repo: Path, commit: str, path: str):
    result = subprocess.run(
        ["git", "-C", str(repo), "show", f"{commit}:{path}"],
        capture_output=True, text=True,
    )
    return result.stdout if result.returncode == 0 else None


def has_cycle(tasks: dict) -> bool:
    state = {}

    def dfs(t):
        state[t] = 1
        for d in tasks.get(t, {}).get("depends_on", []) or []:
            if state.get(d) == 1 or (state.get(d) is None and d in tasks and dfs(d)):
                return True
        state[t] = 2
        return False

    return any(state.get(t) is None and dfs(t) for t in tasks)


def check(spec: dict, repo: Path, lock: bool) -> tuple:
    errors, warnings = [], []
    err = errors.append

    for field in ("spec_version", "ticket", "base_commit", "status", "tasks", "changes"):
        if field not in spec:
            err(f"missing top-level field '{field}'")
    if errors:
        return errors, warnings

    acs = {a.get("id") for a in spec["ticket"].get("acceptance_criteria", []) or []}
    for a in acs:
        if not ID_PATTERNS["ac"].match(str(a)):
            err(f"bad acceptance criterion id '{a}'")
    if not acs:
        err("ticket has no acceptance_criteria")

    changes = spec.get("changes") or []
    configs = spec.get("config_changes") or []
    tasks = {t.get("id"): t for t in spec.get("tasks") or []}
    all_ids = [c.get("id") for c in changes] + [k.get("id") for k in configs]
    for dup in {i for i in all_ids if all_ids.count(i) > 1}:
        err(f"duplicate id '{dup}'")

    change_ids = set(all_ids)
    for tid, t in tasks.items():
        if not ID_PATTERNS["task"].match(str(tid)):
            err(f"bad task id '{tid}'")
        if t.get("kind") not in ("foundation", "ticket"):
            err(f"{tid}: kind must be foundation or ticket")
        for c in t.get("changes", []) or []:
            if c not in change_ids:
                err(f"{tid}: references unknown change '{c}'")
        for d in t.get("depends_on", []) or []:
            if d not in tasks:
                err(f"{tid}: depends on unknown task '{d}'")
    if has_cycle(tasks):
        err("task dependencies contain a cycle")

    assigned = {c for t in tasks.values() for c in (t.get("changes") or [])}
    for cid in change_ids - assigned:
        err(f"{cid}: not assigned to any task")

    sub_ids = []
    symbol_cache = {}
    for c in changes:
        cid = c.get("id", "?")
        if not ID_PATTERNS["change"].match(str(cid)):
            err(f"bad change id '{cid}'")
        for field in ("file", "symbol", "kind", "description", "interface", "logic", "traces_to"):
            if not c.get(field):
                err(f"{cid}: missing '{field}'")
        if c.get("kind") not in CHANGE_KINDS:
            err(f"{cid}: kind must be one of {sorted(CHANGE_KINDS)}")
        if c.get("kind") == "rename" and not c.get("renamed_from"):
            err(f"{cid}: rename requires renamed_from")
        if c.get("size") and c["size"] not in SIZES:
            err(f"{cid}: size must be one of {sorted(SIZES)}")
        for ac in c.get("traces_to") or []:
            if ac not in acs:
                err(f"{cid}: traces_to unknown criterion '{ac}'")

        iface = c.get("interface") or {}
        outs = iface.get("outputs") or {}
        ins = iface.get("inputs") or {}
        if "returns" not in outs:
            err(f"{cid}: interface.outputs.returns missing (use type: None for no return)")
        for field in ("writes", "mutates_args"):
            if field not in outs:
                err(f"{cid}: interface.outputs.{field} missing (state 'none'/false explicitly)")
        if "reads" not in ins:
            warnings.append(f"{cid}: interface.inputs.reads missing; implicit inputs unverified")
        for e in outs.get("raises") or []:
            sub_ids.append(e.get("id"))
            if not str(e.get("id", "")).startswith(f"{cid}.E"):
                err(f"{cid}: error id '{e.get('id')}' should be {cid}.E<n>")

        logic = c.get("logic") or {}
        if not logic.get("rules"):
            err(f"{cid}: logic.rules is empty")
        for r in logic.get("rules") or []:
            sub_ids.append(r.get("id"))
            if not str(r.get("id", "")).startswith(f"{cid}.R"):
                err(f"{cid}: rule id '{r.get('id')}' should be {cid}.R<n>")
            if not r.get("when") or not r.get("then"):
                err(f"{r.get('id')}: rule needs both 'when' and 'then'")
        for p in logic.get("properties") or []:
            sub_ids.append(p.get("id"))
            if not str(p.get("id", "")).startswith(f"{cid}.P"):
                err(f"{cid}: property id '{p.get('id')}' should be {cid}.P<n>")
        if c.get("kind") == "modify":
            bd = c.get("behavior_delta") or {}
            if not (bd.get("changed_for") and bd.get("unchanged_for")):
                warnings.append(f"{cid}: modify without changed_for/unchanged_for; differential tests will be weak")

        # existence at base commit
        kind, path = c.get("kind"), c.get("file")
        if kind in ("modify", "delete", "rename") and path:
            src = symbol_cache.get(path)
            if src is None:
                src = git_show(repo, spec["base_commit"], path)
                symbol_cache[path] = src
            if src is None:
                err(f"{cid}: file '{path}' does not exist at {spec['base_commit']}")
            elif path.endswith(".py"):
                try:
                    syms = python_symbols(src)
                    target = c.get("renamed_from") if kind == "rename" else c.get("symbol")
                    if target not in syms:
                        err(f"{cid}: symbol '{target}' not found in {path} at {spec['base_commit']}")
                except SyntaxError:
                    warnings.append(f"{cid}: could not parse {path} at base commit")
        if kind == "add" and path and path.endswith(".py"):
            src = git_show(repo, spec["base_commit"], path)
            if src:
                try:
                    if c.get("symbol") in python_symbols(src):
                        err(f"{cid}: kind is add but '{c['symbol']}' already exists in {path}")
                except SyntaxError:
                    pass

    for dup in {i for i in sub_ids if i and sub_ids.count(i) > 1}:
        err(f"duplicate rule/property/error id '{dup}'")

    for k in configs:
        kid = k.get("id", "?")
        if not ID_PATTERNS["config"].match(str(kid)):
            err(f"bad config change id '{kid}'")
        for field in ("file", "key", "kind", "description", "traces_to"):
            if not k.get(field):
                err(f"{kid}: missing '{field}'")

    covered = {ac for c in changes + configs for ac in (c.get("traces_to") or [])}
    for ac in acs - covered:
        warnings.append(f"{ac}: no change traces to this criterion")

    if lock:
        if spec.get("status") != "approved":
            err("cannot lock: status is not 'approved'")
        if spec.get("open_questions"):
            err("cannot lock: open_questions is not empty")

    return errors, warnings


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("spec")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--lock", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    spec_path = Path(args.spec)
    raw = spec_path.read_bytes()
    spec = yaml.safe_load(raw)
    errors, warnings = check(spec, Path(args.repo), args.lock)

    locked = False
    if args.lock and not errors:
        digest = hashlib.sha256(raw).hexdigest()
        (spec_path.parent / "spec.lock").write_text(digest + "\n")
        locked = True

    if args.json:
        print(json.dumps({"errors": errors, "warnings": warnings, "locked": locked}, indent=2))
    else:
        for e in errors:
            print(f"ERROR   {e}")
        for w in warnings:
            print(f"WARNING {w}")
        print(f"\n{len(errors)} error(s), {len(warnings)} warning(s)")
        if locked:
            print(f"Locked: wrote {spec_path.parent / 'spec.lock'}")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
