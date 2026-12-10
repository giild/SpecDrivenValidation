---
name: change-spec-implementer
description: Implement a ticket from its approved change spec (.change-specs/TICKET-ID/spec.yaml), working task by task in dependency order, touching only the declared files, functions and config keys, honoring the declared interfaces, rules, errors and side effects exactly, and recording any needed deviation as an amendment instead of silently changing scope. Use this whenever an agent is asked to implement, build, code or work on a ticket, task or change that has a change spec, or when someone says "implement the plan", "start T2" or "build the foundation task". If no approved spec exists yet, use change-spec-planner first.
---

# Change Spec Implementer

Turn an approved change spec into code. The spec says *what* each change must do
and *where*; you decide *how*, in whatever style fits the codebase. Everything you
produce will be checked mechanically against the spec afterward, so the most
useful thing you can do is stay inside it and be explicit when you can't.

Read `references/change-spec-schema.md` if you are unfamiliar with the format.

## Before writing code

1. Confirm the spec is approved and unchanged:

   ```bash
   cd .change-specs/<TICKET-ID>
   grep -q '^status: approved' spec.yaml && sha256sum spec.yaml | cut -d' ' -f1 | diff - spec.lock
   ```

   If this fails, stop. Implementing against an unapproved or edited spec
   defeats every later check. Ask for the spec to be approved or re-locked.

2. Pick the next task whose `depends_on` tasks are all merged. Foundation tasks
   come first, and should normally be their own pull request so they can be
   reviewed closely and merged before ticket work builds on them.

3. Read every change in the task, plus the existing code at each declared symbol
   and its `callers_affected`. Read the codebase's conventions file
   (CLAUDE.md, CONTRIBUTING.md or similar) if one exists.

## While implementing

**Stay inside the declared footprint.** Only edit the files, symbols and config
keys listed for the current task, plus files in `allowlist`. Conformance checking
maps every changed line to a symbol and flags anything undeclared. A helpful
refactor of a neighboring function is still an undeclared change, and it's
exactly the kind of edit that causes unexpected side effects in other tickets.

**Match the interface exactly.** Parameter names, order, types, defaults and the
return type must match `interface` as written, because they are compared
mechanically. Raise exactly the declared errors under the declared conditions,
and no others escaping the function.

**Respect implicit inputs and outputs.** Only read what `reads` lists and only
write what `writes` lists. Don't add logging, caching, metrics, environment
lookups, clock or random calls, or I/O that the spec doesn't declare. If
`mutates_args: false`, copy before modifying any argument. These are checked by
tracing at test time.

**Implement the rules, not a particular shape.** Rules and properties describe
behavior. Any structure that satisfies them is fine. Reuse existing utilities
the spec mentions rather than writing new ones.

**Keep the diff clean.** Don't reformat whole files or reorder imports beyond
what you touch; formatting churn makes every function in the file look changed.
If the project requires a formatter, run it only on the lines you changed, or
put formatting in a separate commit marked `style:` so it can be excluded.

**Size is a signal.** If a change marked `small` is growing past roughly 20
lines, pause and ask whether you've misunderstood it or the spec underestimated
it. Either way, say so rather than pushing on.

## When the spec is wrong or incomplete

Plans are sometimes wrong. When you find you need to touch something undeclared,
change an interface, add a side effect, or the rules contradict the code's
reality, **do not edit spec.yaml**. Append an entry to
`.change-specs/<TICKET-ID>/amendments.yaml` and stop work on that change until a
human approves it:

```yaml
- id: A1
  change: C2                  # existing change id, or "new"
  status: proposed            # proposed | approved | rejected
  type: scope                 # scope | interface | logic | effects | new_change
  what: Need to modify billing/rounding.py::round_money to accept a mode argument
  why: Rule C2.R1 requires half-up rounding; round_money only does banker's rounding
  impact: round_money has 6 callers; new parameter is optional so they are unaffected
  proposed_spec_patch: |
    Add change C3 (modify billing/rounding.py::round_money), signature_change: additive
```

Approved amendments are folded into the spec by re-running the planner's checker
and re-locking. Conformance treats approved amendments as part of the spec and
flags proposed or rejected ones as deviations. This keeps every scope change
visible to the reviewer instead of buried in a diff.

## Committing

Reference change ids in commit messages, one logical change per commit where
practical:

```
BILL-482 C2: apply regional tax rate in calculate_total
```

After each task, update `.change-specs/<TICKET-ID>/implementation-log.yaml`:

```yaml
- task: T2
  changes:
    - id: C2
      commits: [a41c9e0]
      notes: Used existing Money.round_half_up helper
  amendments: []
```

## Before handing off

Run the project's existing test suite and type checker (for example `mypy` or
`pyright` for Python, `cargo check` and `cargo test` for Rust) across the whole
repository, not just changed files, so every caller of a changed signature is
verified. If generated spec tests already exist from change-spec-test-generator,
run them too, but never edit those tests to make them pass. If one fails and you
believe the test is wrong, record it in `amendments.yaml` with `type: logic` and
let the test verifier decide.

Then hand off to change-spec-test-verifier and change-spec-conformance.
