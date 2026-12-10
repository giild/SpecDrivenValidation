# Change Spec Schema

The change spec is the contract shared by all five skills in the change pipeline:
`change-spec-planner` writes it, `change-spec-implementer` builds from it,
`change-spec-test-generator` derives tests from it, `change-spec-test-verifier`
checks those tests and runs them, and `change-spec-conformance` checks the code
against it.

## Location

All artifacts for one ticket live in the repository under:

```
.change-specs/<TICKET-ID>/
├── spec.yaml              # written by planner, locked after approval
├── spec.lock              # sha256 of spec.yaml at approval time
├── amendments.yaml        # deviations requested during implementation
├── implementation-log.yaml# change id -> commits, written by implementer
├── test-map.yaml          # spec item id -> test ids, written by test generator
├── test-report.md         # written by test verifier
└── conformance-report.md  # written by conformance checker (+ .json)
```

## Identifiers

Every item that can be checked has a stable id so tests, commits and reports can
point at it. Ids never change once the spec is approved.

| Item | Format | Example |
|---|---|---|
| Acceptance criterion | `AC-<n>` | `AC-2` |
| Task | `T<n>` | `T1` |
| Code change | `C<n>` | `C3` |
| Config change | `K<n>` | `K1` |
| Rule | `<change>.R<n>` | `C3.R2` |
| Property | `<change>.P<n>` | `C3.P1` |
| Error | `<change>.E<n>` | `C3.E1` |

## Full example

```yaml
spec_version: 1
ticket:
  id: BILL-482
  title: Regional tax rates on invoices
  acceptance_criteria:
    - id: AC-1
      text: Invoices use the tax rate configured for the customer's region
    - id: AC-2
      text: Regions without a configured rate use the default rate
base_commit: 3f9c2e1            # commit the plan was made against
status: draft                   # draft | approved | superseded

overlaps:                       # other in-flight tickets touching the same symbols
  - ticket: BILL-490
    symbols: [billing/config.py::TaxConfig]
    resolution: TaxConfig change pulled into foundation task T1

tasks:                          # in dependency order
  - id: T1
    title: Add per-region rates to TaxConfig
    kind: foundation            # foundation | ticket
    changes: [C1, K1]
    depends_on: []
  - id: T2
    title: Apply regional rate in invoice totals
    kind: ticket
    changes: [C2]
    depends_on: [T1]

changes:
  - id: C1
    task: T1
    file: billing/config.py
    symbol: TaxConfig.get_rate          # qualified: Class.method, func, Class
    language: python
    kind: add                           # add | modify | delete | rename
    renamed_from: null                  # required when kind is rename
    size: small                         # small (<20 lines) | medium (<80) | large
    traces_to: [AC-1, AC-2]
    description: Return the configured rate for a region, falling back to default
    interface:
      inputs:
        params:
          - name: region
            type: str
            default: null               # omit or null when required
            constraint: ISO 3166-1 alpha-2 code
        reads: [config/tax.yaml]        # implicit inputs: config, env, db, time, random, globals
      outputs:
        returns:
          type: Decimal
          constraint: 0 <= rate < 1
        raises:
          - id: C1.E1
            error: UnknownRegionError
            when: region is not a valid ISO 3166-1 alpha-2 code
        writes: none                    # implicit outputs: files, db, network, cache, events, logs
        mutates_args: false
    logic:
      rules:
        - id: C1.R1
          when: region has a configured rate
          then: return that rate
        - id: C1.R2
          when: region is valid but has no configured rate
          then: return the default rate
      properties:
        - id: C1.P1
          statement: result is always within 0 <= rate < 1
    behavior_delta:                     # for modify only; for add use "new"
      new: true
    callers_affected: []                # from impact analysis

  - id: C2
    task: T2
    file: billing/invoice.py
    symbol: InvoiceService.calculate_total
    language: python
    kind: modify
    size: small
    traces_to: [AC-1, AC-2]
    description: Use TaxConfig.get_rate(region) instead of the flat 0.08 rate
    interface:
      inputs:
        params:
          - {name: self, type: InvoiceService}
          - {name: subtotal, type: Decimal, constraint: ">= 0"}
          - {name: region, type: str, constraint: ISO 3166-1 alpha-2 code}
        reads: [TaxConfig]
      outputs:
        returns: {type: Decimal, constraint: ">= subtotal"}
        raises:
          - {id: C2.E1, error: UnknownRegionError, when: region is invalid}
        writes: none
        mutates_args: false
      signature_change: none            # none | additive | breaking
    logic:
      rules:
        - id: C2.R1
          when: always
          then: total = subtotal + subtotal * TaxConfig.get_rate(region), rounded half-up to 2 dp
      properties:
        - {id: C2.P1, statement: total >= subtotal}
        - {id: C2.P2, statement: total is monotonic non-decreasing in subtotal for a fixed region}
    behavior_delta:
      changed_for: regions whose configured rate differs from 0.08
      unchanged_for: regions with no configured rate when the default rate is 0.08
    callers_affected:
      - billing/api.py::create_invoice
      - billing/jobs.py::recalculate_open_invoices

config_changes:
  - id: K1
    task: T1
    file: config/tax.yaml
    key: regions.*.rate                 # dotted path, * matches any one segment
    kind: add                           # add | modify | delete
    description: Per-region rate; regions absent from the map use default_rate
    traces_to: [AC-1]

allowlist:                              # files that may change without a spec entry
  - poetry.lock
  - "**/__snapshots__/**"

open_questions: []                      # must be empty before approval
```

## Rules for writing spec items

Logic is described at the level of behavior: conditions and outcomes a person
could check against the running code, never variable names, loop shapes or
helper functions. A good test: two engineers with different styles could both
implement the rule and both be correct.

Interfaces are exact. Parameter names, types and return types are compared
mechanically against the code, so write them as the code will spell them.

`reads` and `writes` cover implicit inputs and outputs. If a function will touch
the environment, the clock, randomness, a file, a database, the network, a cache
or global state, it must be listed. `none` is a claim that will be checked.

Every change traces to at least one acceptance criterion. A change that serves
no criterion is either scope creep or a missing criterion; resolve which before
approval.
