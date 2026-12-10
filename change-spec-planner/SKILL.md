---
name: change-spec-planner
description: Plan a ticket or change request before any code is written, producing a locked change spec (.change-specs/TICKET-ID/spec.yaml) that lists every file, function and config key to change, with the logic as rules and properties, exact inputs, outputs, errors and side effects, and tasks in dependency order with shared code split into foundation tasks. Use this whenever someone asks to plan, scope, break down, estimate or design the implementation of a ticket, story, issue, bug or feature request, or asks "what needs to change for X", even if they don't mention a spec. Always use it before change-spec-implementer, change-spec-test-generator, change-spec-test-verifier or change-spec-conformance, which all depend on its output.
---

# Change Spec Planner

Produce the change spec for one ticket. The spec is the contract that every later
step checks against: the implementer builds from it, tests are generated from it,
and the final diff is validated against it. A vague spec makes every later check
weak, so precision here is the whole point of this skill.

**Do not write or modify any production code or tests in this skill.** The only
outputs are files under `.change-specs/<TICKET-ID>/`.

Read `references/change-spec-schema.md` before starting. It defines the format,
the ids and a full worked example.

## Workflow

### 1. Understand the ticket

Extract the acceptance criteria and give each an id (`AC-1`, `AC-2`, ...). If the
ticket has none, write them from the ticket text and mark them for human
confirmation. Ambiguities go into `open_questions`; don't guess past them, since
a guessed requirement becomes a "correct" spec item that every later check will
enforce.

Record `base_commit` as the current `git rev-parse --short HEAD`.

### 2. Find the change sites

Locate where the behavior lives using search (`rg`, `git grep`), the language
server's find-references if available, and reading the code. For each candidate
site, record the file and the fully qualified symbol (`Class.method`, `function`,
`Class` for class-level changes, `<module>` for module-level code such as
constants and imports).

Prefer reusing existing functions and utilities. Before planning any new helper,
search for one that already does the job and note what you found in the change's
`description`.

### 3. Expand each site into its blast radius

For every `modify`, `delete` or `rename`, find all callers, subclasses,
implementers and consumers, and list them in `callers_affected`. Also look for
coupling a call graph won't show: shared database tables, config keys, cache
keys, event or message payloads, and HTTP contracts. If a change alters a
signature, every caller is either updated (and becomes its own change entry) or
the change is made additive instead.

Prefer additive changes to shared code (a new optional parameter, a new function
alongside the old one) because they leave existing callers' behavior untouched
and make independent testing possible.

### 4. Check for overlap with other in-flight work

If the repository has other `.change-specs/*/spec.yaml` files with
`status: approved`, intersect their symbols, config keys and data dependencies
with yours. Record each overlap under `overlaps` with a resolution: serialize the
tickets, or move the shared change into a foundation task that both tickets
depend on.

### 5. Split into tasks

Group changes into tasks in dependency order. Changes to code used by more than
one ticket, or by more than one task in this ticket, go into `foundation` tasks
that come first. Foundation tasks should be small, since everything downstream
waits on them.

### 6. Specify each change

For every change, fill in the interface, logic, and behavior delta.

**Interface.** Write parameter names, types and return types exactly as the code
will spell them, because they are compared mechanically later. Add value
constraints that types can't express. List every error the function can raise
and when. List implicit inputs (`reads`) and outputs (`writes`): config,
environment, clock, randomness, files, database, network, cache, globals, logs.
Writing `none` is a claim that will be verified, so only write it when true.

**Logic.** Describe behavior as rules (`when` condition, `then` outcome) and
properties (statements that hold for all valid inputs). Stay at the level of
observable behavior. "Total equals subtotal plus subtotal times the region rate"
is good. "Loop over line items and accumulate into a running total" is an
implementation detail that will wrongly fail correct code written in another
style.

Good properties are things a generator can check over many inputs: bounds
(`total >= subtotal`), monotonicity, idempotence, round-trips
(`decode(encode(x)) == x`), invariants preserved, or equivalence to the old
behavior on a subset of inputs.

**Behavior delta.** For a `modify`, state which inputs should now produce
different results (`changed_for`) and which must produce identical results
(`unchanged_for`). This drives the differential tests that catch unintended side
effects, so be specific.

**Size.** Estimate `small`, `medium` or `large`. Conformance checking flags
symbols whose real diff is far outside the estimate.

Every change must have `traces_to` pointing at one or more acceptance criteria.

### 7. Validate the spec

Run the checker:

```bash
python scripts/check_spec.py .change-specs/<TICKET-ID>/spec.yaml --repo .
```

It confirms required fields are present, ids are unique and well formed, every
change traces to a real criterion, task dependencies have no cycles, and every
`modify`/`delete`/`rename` symbol actually exists at `base_commit` (Python files
are checked by symbol; other languages by file). Fix everything it reports. A
symbol that doesn't exist usually means a misread of the code.

### 8. Present for approval

Show the human a short summary, not the whole YAML: the tasks in order, each
change in one line (file, symbol, what changes), the overlaps and how they were
resolved, any signature changes to shared code, and open questions. The plan is
the cheapest point to catch a bad design, so make it easy to review.

Leave `status: draft` until the human approves. On approval, with
`open_questions` empty, set `status: approved` and lock it:

```bash
python scripts/check_spec.py .change-specs/<TICKET-ID>/spec.yaml --repo . --lock
```

This writes `spec.lock` containing the spec's sha256. Commit both files. After
locking, the spec is only changed through `amendments.yaml` (see the implementer
skill), so the other skills can trust it hasn't drifted.

## Quality bar

Before presenting, check the spec against these questions:

- Could a different engineer implement each change from the spec alone, in their
  own style, and pass every rule and property?
- Is every implicit input and output listed, especially for shared code?
- Does every `modify` have a behavior delta specific enough to generate a
  differential test from?
- Is there any change that doesn't trace to a criterion, or any criterion with
  no change?
- Would a reviewer reading only the summary understand the risk?
