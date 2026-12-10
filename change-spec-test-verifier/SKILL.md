---
name: change-spec-test-verifier
description: Verify that the tests generated from a ticket's change spec are accurate and strong, then run them against the code changes and report results per spec item. Checks that every rule, property, error, side effect, behavior delta and acceptance criterion has a test, that each test actually asserts what its spec item says, catches weak or tautological tests, runs the suite against both base_commit and the new code, and uses mutation testing to prove the tests can detect wrong code. Use this whenever someone asks to check, validate, review, audit or run spec tests, asks "are these tests any good", or wants a test report for a ticket implemented with change-spec-implementer.
---

# Change Spec Test Verifier

Passing tests only mean something if the tests are right. This skill checks the
tests against the spec first, then runs them, then proves they can catch broken
code. The output is `.change-specs/<TICKET-ID>/test-report.md`.

Read `references/change-spec-schema.md` for the spec format.

## Ground rules

- **Never modify production code** in this skill. Its job is to judge, not fix.
- **Never weaken a test to make it pass.** Loosening an assertion, adding a skip,
  widening a tolerance or deleting a case to turn red into green hides exactly
  the defects this pipeline exists to catch.
- A test that contradicts the spec is fixed to match the spec, and the fix is
  recorded in the report. A test that matches the spec but fails means the code
  is wrong; report it. If the spec itself is ambiguous, record that as a finding
  for an amendment rather than picking an interpretation.

## Workflow

### 1. Check traceability and lint the tests

```bash
python scripts/check_tests.py .change-specs/<TICKET-ID> --repo .
```

The script reports:

- spec items with no test (every rule, property, error, `effects`,
  `mutates_args`, `delta` for modify changes, and acceptance criterion)
- tests in `test-map.yaml` that don't exist
- tests whose `spec` marker disagrees with the map
- Python tests with no assertion, assertions on constants, or `mock.patch`
  targeting a symbol the spec says is under test

Fix missing tests and mismatches by writing or correcting tests from the spec,
following the change-spec-test-generator patterns. Every fix goes in the report.

### 2. Review each test against its spec item

For each entry in `test-map.yaml`, read the spec item and the test, and nothing
else. Don't read the implementation; you're judging whether the test encodes the
spec, and the code would bias that judgment. Check:

- **Right condition.** The inputs actually satisfy the rule's `when`.
- **Right outcome.** The expected value is computed from the spec's `then`,
  independently of the function under test.
- **Boundaries.** Rules with thresholds or ranges have a case at the edge.
- **Domain.** Property generators produce only values inside the declared
  constraints, and there's a test for values outside them.
- **No implementation coupling.** No assertions on helper calls, log text, call
  counts or internals the spec doesn't mention.
- **Errors.** The exact declared error type, under the declared condition.
- **Effects.** The effects test asserts the full allowed set, not just one item.
- **Delta.** Differential tests cover both `unchanged_for` and `changed_for`,
  and use enough examples (a few hundred) to be meaningful.

Record each test as `accurate`, `fixed` (with what changed) or `spec-ambiguous`.

### 3. Run against base_commit

Check out `base_commit` in a worktree, copy the spec tests in, and run them. The
expected pattern:

| Test type | Expected on base |
|---|---|
| Rules, properties, errors for `add` changes | fail or error |
| Rules for new behavior in `modify` changes | fail |
| `unchanged_for` differential, untouched callers | pass |
| Signature tests for changed signatures | fail |

A new-behavior test that passes on base either duplicates existing behavior or
isn't testing the rule. Investigate and record it.

### 4. Run against the new code

Run the spec tests, then the project's full existing suite and type checker
(`mypy`/`pyright`, `cargo check`/`clippy`). Record every failure with its spec
ids. Failures in existing tests matter as much as spec tests, since they're
often the unintended side effects on other code.

For Python, run with runtime type checking when the project allows it
(`pytest --typeguard-packages=<pkg>` or beartype's import hook) so the declared
types are checked on real values, not just annotations.

### 5. Mutation test the changed symbols

Mutation testing changes the code in small ways (flip a comparison, change a
constant, drop a line) and checks the tests fail. Surviving mutants show where
the tests wouldn't notice wrong code.

- Python: `mutmut` with paths limited to the changed files; ignore mutants
  outside the declared symbols' line ranges.
- Rust: `cargo mutants --file <path>` for each changed file.

Target a kill rate of 80% or more on declared symbols. For each surviving
mutant, decide whether it's equivalent (no behavior change, ignore it) or a
missing test. Write the missing tests from the spec, then rerun steps 2 and 4
for the new tests only.

### 6. Write the report

Use this structure for `test-report.md`:

```markdown
# Test report: <TICKET-ID>
Spec lock: <sha256 prefix>   Base: <commit>   Head: <commit>

## Verdict
PASS | FAIL | NEEDS-HUMAN — one sentence why

## Coverage
<n>/<n> spec items have tests. Missing: <ids or "none">

## Results by spec item
| Spec id | Tests | Base | Head | Notes |
|---|---|---|---|---|

## Existing suite and type checker
<pass/fail counts, failures with likely related change ids>

## Mutation testing
Kill rate <n>% on declared symbols. Surviving non-equivalent mutants: <list>

## Test fixes made
<test, what was wrong, how it now matches the spec>

## Spec ambiguities
<items that need an amendment>
```

The verdict is PASS only when coverage is complete, every spec test and existing
test passes on head, the base run matches the expected pattern (or deviations are
explained), and the kill rate meets the target. Anything else is FAIL, except
spec ambiguities, which make it NEEDS-HUMAN.
