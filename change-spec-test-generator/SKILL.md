---
name: change-spec-test-generator
description: Generate unit, functional, property-based, differential and integration tests from a ticket's approved change spec (.change-specs/TICKET-ID/spec.yaml), deriving every test from the spec's rules, properties, interfaces, errors, side effects and behavior deltas rather than from the implementation, and producing a traceability map from spec ids to tests. Use this whenever someone asks to write, generate or create tests for a ticket or planned change that has a change spec, asks for tests "from the plan" or "from the spec", or wants tests written before implementation. Works for Python (pytest, Hypothesis) and Rust (cargo test, proptest).
---

# Change Spec Test Generator

Write tests that encode the spec, so any implementation that satisfies the spec
passes and any that doesn't fails, regardless of coding style.

**Work from the spec, not the implementation.** Ideally run this skill before
implementation starts. If the code already exists, do not read the bodies of the
changed symbols. Tests written by looking at the code tend to assert whatever the
code does, which turns them into a mirror instead of a check. You may read
signatures, existing test fixtures, factories and helpers so the tests fit the
project.

Read `references/change-spec-schema.md` for the format and
`references/test-patterns.md` for code templates in Python and Rust.

## Mapping spec items to tests

Every rule, property, error, side-effect claim and behavior delta gets at least
one test. Each test is tagged with the spec ids it verifies so coverage can be
checked mechanically.

| Spec item | Test type | What it asserts |
|---|---|---|
| `logic.rules` | Unit / functional (example-based) | For a concrete input meeting `when`, the result matches `then`. Include a boundary case at the edge of `when`. |
| `logic.properties` | Property-based | The statement holds across generated valid inputs. |
| `interface.inputs.params` constraints | Property-based generators | Generators produce only values inside the declared domain; a second test feeds values outside it. |
| `interface.outputs.returns` | Unit + property | Return type and constraint hold for all generated valid inputs. |
| `interface.outputs.raises` | Unit | Each error is raised under its `when` condition, and invalid inputs don't produce silent wrong values. |
| `reads` / `writes` | Effect test | Only declared files, network, env, subprocess and similar effects occur (Python: audit hook; Rust: injected fakes). |
| `mutates_args: false` | Property | Arguments are deeply equal before and after the call. |
| `behavior_delta` | Differential | Old (base_commit) and new code agree on `unchanged_for` inputs and differ only on `changed_for` inputs. |
| Signature (`interface`) | Static unit test | Parameter names, order, defaults and annotations match the spec. |
| `callers_affected` and multi-change tasks | Integration | The callers still work end to end, and changes in the same task work together. |
| `acceptance_criteria` | Functional | Each criterion is demonstrated through the public entry point (API, CLI, service method). |

## Workflow

1. Confirm the spec is approved and the lock matches (see the implementer skill
   for the one-line check). Tests generated from a draft spec will drift.

2. Find the project's test conventions: framework, directory layout, fixtures,
   factories, markers. Put generated tests alongside existing tests in a
   clearly named location, for example `tests/spec/<ticket_id_lowercase>/`.

3. For each change, write tests in this order: signature, rules, errors,
   properties, effects, mutation, behavior delta. Then write integration tests
   per task and functional tests per acceptance criterion.

4. Tag every test with spec ids. In Python use a marker,
   `@pytest.mark.spec("C2.R1", "AC-1")`, and register it in `conftest.py`. In
   Rust put ids in the test name and a doc comment:
   `/// spec: C2.R1, AC-1` above `fn c2_r1_applies_region_rate()`.

5. Write the traceability map to `.change-specs/<TICKET-ID>/test-map.yaml`:

   ```yaml
   C2.R1: [tests/spec/bill_482/test_c2_invoice.py::test_c2_r1_applies_region_rate]
   C2.P1: [tests/spec/bill_482/test_c2_invoice.py::test_c2_p1_total_at_least_subtotal]
   C2.E1: [tests/spec/bill_482/test_c2_invoice.py::test_c2_e1_unknown_region_raises]
   C2.effects: [tests/spec/bill_482/test_c2_invoice.py::test_c2_no_undeclared_effects]
   C2.delta: [tests/spec/bill_482/test_c2_invoice.py::test_c2_delta_unchanged_regions]
   AC-1: [tests/spec/bill_482/test_functional.py::test_ac1_invoice_uses_region_rate]
   ```

6. Run the tests once against `base_commit` to sanity-check them. Tests of new
   behavior should fail or error (the feature isn't there yet), while
   `unchanged_for` differential tests and tests of untouched callers should
   pass. A rule test that passes on the base commit is suspicious: either the
   behavior already existed or the test doesn't really check the rule. Note
   these in the map with `# passes on base: <reason>`.

## Writing good assertions

Assert the outcome the spec states, computed independently from the inputs,
never by calling the function under test or a copy of its logic. For
`total = subtotal + subtotal * rate`, compute the expected value in the test
from the generated `subtotal` and `rate`.

Prefer exact values where the spec gives them. Use tolerances only where the
spec involves floating point, and say why in a comment.

Don't mock the unit under test, and don't mock things the spec says it reads
unless you need to control their values; in that case, set them through the
project's normal configuration or dependency injection.

Don't assert on implementation details the spec doesn't mention: internal helper
calls, log text, intermediate variables, call counts. Those break correct code
written in another style.

If a rule is too vague to test, don't invent an interpretation. Record it in the
map as `C2.R3: untestable — <why>` and report it so the spec can be amended.
