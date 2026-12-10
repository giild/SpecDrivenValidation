---
name: change-spec-conformance
description: Validate that a ticket's code changes did not deviate from its approved change spec (.change-specs/TICKET-ID/spec.yaml). Runs a deterministic diff-vs-spec check (undeclared files, functions and config keys, missing declared changes, signature mismatches, undeclared side effects, oversized changes, removed safety checks, spec tampering), then a blind logic comparison and a review of the findings, producing a conformance report with a PASS, FAIL or NEEDS-HUMAN verdict. Use this whenever someone asks to validate, verify, check or review a pull request, branch or diff against its plan or spec, asks "did the agent stay in scope", or before merging work done with change-spec-implementer.
---

# Change Spec Conformance

Answer one question with as much certainty as possible: did the change do what
the spec said, and nothing else? Test results say whether the code behaves
correctly on tested inputs; conformance says whether the change stayed inside
its declared footprint, which is what protects other tickets touching nearby code.

Read `references/change-spec-schema.md` for the spec format.

**Don't modify code, tests or the spec in this skill.** Report findings; fixes
go back to the implementer.

## Layer 1: Deterministic check

```bash
python scripts/check_conformance.py .change-specs/<TICKET-ID> --repo . --head HEAD \
    --out .change-specs/<TICKET-ID>/conformance.json
```

This diffs `base_commit` to `HEAD` and reports:

| Group | Checks |
|---|---|
| scope | Each changed Python function, method, class body or module-level statement is declared; each declared change happened (added, modified, deleted or renamed as stated); config files are compared key by key; other code files are checked at file level. Changes that only touch comments, docstrings or formatting are ignored. |
| signature | Parameter names, order, defaults, annotations and return type match the spec. Types are normalized, so `Optional[X]` equals `X \| None` and `decimal.Decimal` equals `Decimal`. |
| effects | Calls *newly introduced* into a changed symbol that write files, network, database, subprocess or logs, or read environment, clock, randomness or files, compared with declared `writes` and `reads`. |
| hygiene | Spec still matches its lock, all amendments approved, changed lines within ~2x the size estimate, no drop in `raise`/`assert` count. |

Errors fail the check. Treat warnings as items to confirm in Layer 3, and `info`
effects as things to verify against the declared reads and writes by reading the
code. Undeclared import changes are a warning because imports usually follow from
declared changes; confirm each new import is needed by a declared change.

Limits to keep in mind: Python is checked at symbol level, other languages at
file level (for Rust, review symbol scope manually in Layer 3 or extend the
script with tree-sitter or `syn`). Effects are detected by call names, so calls
hidden behind helpers or dependency injection are not seen statically; the
effects tests from change-spec-test-generator cover those at runtime.

## Layer 2: Blind logic comparison

The script proves the change stayed in scope; it can't tell whether the logic
inside a declared symbol matches the rules. Do this for each changed symbol:

1. **Summarize without the spec.** Read only the new code of the symbol (and
   what it calls, if needed) and write its behavior as rules in the same
   `when`/`then` form the spec uses, plus its inputs, outputs, errors and
   effects. Do this *before* rereading the spec's logic for that change. Knowing
   the expected answer pulls a summary toward it, and the point is an
   independent reading.
2. **Compare.** Match your rules to the spec's rules and note:
   - spec rules with no matching behavior (missing logic)
   - behavior with no matching spec rule (extra logic, the most common sign of
     scope creep inside a declared function)
   - rules that match in shape but differ in a detail (a boundary, rounding,
     error type, default)
3. **Check the delta.** For `modify` changes, confirm the behavior change is
   limited to `changed_for` and nothing in the new logic affects
   `unchanged_for` inputs.

Judge behavior, not style. Different loops, helpers or structure are fine if
the rules hold.

## Layer 3: Review findings and combine results

Read `test-report.md` from change-spec-test-verifier if it exists, and resolve
each warning from Layer 1:

- **Undeclared imports**: needed by a declared change, or a sign of new coupling?
- **Size over estimate**: necessary, or did the change grow past its intent?
- **Removed raise/assert**: did a validation disappear, and does the spec allow
  it? Agents sometimes delete a failing check rather than fix the cause.
- **Effects marked info**: does each new read or write correspond to a declared
  one?
- **Non-Python files**: read the diff and confirm each changed function in the
  file is declared.

Cross-check the test report: failing existing tests, or differential tests that
found changes in `unchanged_for` inputs, are conformance failures as well as test
failures, since they show behavior changed outside the plan.

## Report

Write `.change-specs/<TICKET-ID>/conformance-report.md`:

```markdown
# Conformance report: <TICKET-ID>
Spec lock: <sha256 prefix>   Base: <commit>   Head: <commit>

## Verdict
PASS | FAIL | NEEDS-HUMAN — one sentence why

## Deterministic check
<error/warning/info counts; every error listed with its item>

## Logic comparison
| Change | Missing logic | Extra logic | Detail mismatches | Delta OK |
|---|---|---|---|---|

## Warnings resolved
<each warning and how it was resolved: accepted with reason, or escalated>

## Test report cross-check
<test verdict, and any behavior changes outside changed_for>

## For the human reviewer
<the 3–5 places most worth reading, with file::symbol and why>
```

Verdict rules:

- **FAIL** if the script reports any error, the logic comparison finds missing
  or extra logic, or tests show behavior changed outside `changed_for`.
- **NEEDS-HUMAN** if there are no failures but some warning couldn't be resolved
  with confidence, or a detail mismatch might be an acceptable interpretation.
- **PASS** only when all three layers are clean.

The "For the human reviewer" section matters even on PASS. It turns a large diff
into a short list of places worth a person's attention, which is the point of
this whole pipeline.
