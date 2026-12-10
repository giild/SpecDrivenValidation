#!/usr/bin/env python3
"""Check spec-to-test traceability and lint Python spec tests.

Usage:
    python check_tests.py <.change-specs/TICKET-ID> [--repo PATH] [--json]

Reads spec.yaml and test-map.yaml from the ticket directory.

Reports:
  - required spec items with no test
  - mapped tests that don't exist (Python: function lookup; Rust: name grep)
  - pytest 'spec' markers that disagree with the map
  - Python tests with no assertion, constant assertions, or mock.patch of a
    symbol under test

Exit code 0 when no errors, 1 otherwise.
"""
import argparse
import ast
import json
import re
import sys
from pathlib import Path

import yaml


def required_items(spec: dict) -> list:
    items = []
    for ac in spec["ticket"].get("acceptance_criteria", []) or []:
        items.append(ac["id"])
    for c in spec.get("changes") or []:
        cid = c["id"]
        logic = c.get("logic") or {}
        items += [r["id"] for r in logic.get("rules") or []]
        items += [p["id"] for p in logic.get("properties") or []]
        outs = (c.get("interface") or {}).get("outputs") or {}
        items += [e["id"] for e in outs.get("raises") or []]
        items.append(f"{cid}.effects")
        if outs.get("mutates_args") is False:
            items.append(f"{cid}.mutates_args")
        if c.get("kind") == "modify":
            items.append(f"{cid}.delta")
        if c.get("kind") != "delete":
            items.append(f"{cid}.interface")
    return items


def parse_test_ref(ref: str):
    """'path/to/test.py::Class::test_name' -> (path, ['Class', 'test_name'])"""
    ref = ref.split("#")[0].strip()
    parts = ref.split("::")
    return parts[0], parts[1:]


def find_py_test(tree, names):
    node = tree
    for name in names:
        found = None
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and child.name == name:
                found = child
                break
        if found is None:
            return None
        node = found
    return node


def marker_ids(func) -> set:
    ids = set()
    for dec in func.decorator_list:
        if isinstance(dec, ast.Call):
            target = ast.unparse(dec.func)
            if target.endswith("mark.spec"):
                for a in dec.args:
                    if isinstance(a, ast.Constant) and isinstance(a.value, str):
                        ids.add(a.value)
    return ids


def has_assertion(func) -> bool:
    for node in ast.walk(func):
        if isinstance(node, ast.Assert):
            return True
        if isinstance(node, ast.Call):
            name = ast.unparse(node.func)
            if name.endswith(("raises", "warns", "approx")) or ".assert" in name or name.startswith("assert"):
                return True
        if isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if "raises" in ast.unparse(item.context_expr):
                    return True
    return False


def constant_asserts(func) -> list:
    bad = []
    for node in ast.walk(func):
        if isinstance(node, ast.Assert):
            t = node.test
            if isinstance(t, ast.Constant):
                bad.append(ast.unparse(node))
            elif isinstance(t, ast.Compare) and isinstance(t.left, ast.Constant) and all(
                isinstance(c, ast.Constant) for c in t.comparators
            ):
                bad.append(ast.unparse(node))
    return bad


def patched_targets(func) -> list:
    targets = []
    for node in ast.walk(func):   # includes decorators
        if isinstance(node, ast.Call):
            name = ast.unparse(node.func)
            if name.endswith(("patch", "patch.object")) and node.args:
                targets.append(ast.unparse(node.args[0]).strip("'\""))
    return sorted(set(targets))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ticket_dir")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    tdir, repo = Path(args.ticket_dir), Path(args.repo)
    spec = yaml.safe_load((tdir / "spec.yaml").read_text())
    tmap_path = tdir / "test-map.yaml"
    tmap = yaml.safe_load(tmap_path.read_text()) if tmap_path.exists() else {}
    tmap = tmap or {}

    errors, warnings = [], []

    for item in required_items(spec):
        refs = tmap.get(item)
        if not refs:
            errors.append(f"{item}: no test mapped")
        elif isinstance(refs, str) and refs.startswith("untestable"):
            warnings.append(f"{item}: marked {refs}")

    symbols_under_test = {c["symbol"].split(".")[-1] for c in spec.get("changes") or []}
    ast_cache = {}

    for item, refs in tmap.items():
        if isinstance(refs, str):
            continue
        for ref in refs or []:
            path, names = parse_test_ref(ref)
            fpath = repo / path
            if not fpath.exists():
                errors.append(f"{item}: test file missing: {path}")
                continue
            if path.endswith(".rs"):
                text = fpath.read_text()
                if not names or not re.search(rf"fn\s+{re.escape(names[-1])}\s*\(", text):
                    errors.append(f"{item}: Rust test not found: {ref}")
                continue
            if path not in ast_cache:
                try:
                    ast_cache[path] = ast.parse(fpath.read_text())
                except SyntaxError as e:
                    errors.append(f"{path}: syntax error: {e}")
                    ast_cache[path] = None
            tree = ast_cache[path]
            if tree is None:
                continue
            func = find_py_test(tree, names)
            if func is None:
                errors.append(f"{item}: test not found: {ref}")
                continue
            if isinstance(func, ast.ClassDef):
                continue
            ids = marker_ids(func)
            if ids and item not in ids:
                errors.append(f"{ref}: mapped to {item} but marker lists {sorted(ids)}")
            if not ids:
                warnings.append(f"{ref}: no @pytest.mark.spec marker")
            if not has_assertion(func):
                errors.append(f"{ref}: contains no assertion")
            for a in constant_asserts(func):
                errors.append(f"{ref}: constant assertion '{a}'")
            for target in patched_targets(func):
                if target.split(".")[-1] in symbols_under_test:
                    errors.append(f"{ref}: patches symbol under test '{target}'")

    if args.json:
        print(json.dumps({"errors": errors, "warnings": warnings}, indent=2))
    else:
        for e in errors:
            print(f"ERROR   {e}")
        for w in warnings:
            print(f"WARNING {w}")
        print(f"\n{len(errors)} error(s), {len(warnings)} warning(s)")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
