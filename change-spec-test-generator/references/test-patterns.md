# Test Patterns

Templates for each spec item type. Adapt names, imports and fixtures to the
project. Examples use the BILL-482 spec from `change-spec-schema.md`.

## Contents

- Python
  - Marker registration
  - Signature test
  - Rule test
  - Error test
  - Property test
  - Argument mutation test
  - Effects test (audit hook)
  - Differential test (base vs new)
  - Integration and functional tests
- Rust
  - Rule and error tests
  - Property test (proptest)
  - Effects
  - Differential test (golden outputs)

---

## Python

### Marker registration

```python
# tests/spec/conftest.py
def pytest_configure(config):
    config.addinivalue_line("markers", "spec(*ids): spec items this test verifies")
```

### Signature test

```python
import inspect
from decimal import Decimal
import pytest
from billing.invoice import InvoiceService

@pytest.mark.spec("C2.interface")
def test_c2_signature_matches_spec():
    sig = inspect.signature(InvoiceService.calculate_total)
    params = list(sig.parameters.values())
    assert [p.name for p in params] == ["self", "subtotal", "region"]
    hints = inspect.get_annotations(InvoiceService.calculate_total, eval_str=True)
    assert hints["subtotal"] is Decimal
    assert hints["region"] is str
    assert hints["return"] is Decimal
```

### Rule test

Compute the expected value from the spec's formula, never by calling the code.

```python
@pytest.mark.spec("C2.R1", "AC-1")
def test_c2_r1_applies_region_rate(tax_config):
    tax_config.set_rate("DE", Decimal("0.19"))
    total = InvoiceService().calculate_total(Decimal("100.00"), "DE")
    assert total == Decimal("119.00")

@pytest.mark.spec("C1.R2", "AC-2")
def test_c1_r2_unconfigured_region_uses_default(tax_config):
    tax_config.set_default(Decimal("0.08"))
    assert TaxConfig.get_rate("FR") == Decimal("0.08")
```

### Error test

```python
@pytest.mark.spec("C2.E1")
@pytest.mark.parametrize("bad", ["", "XX1", "germany", "de "])
def test_c2_e1_invalid_region_raises(bad):
    with pytest.raises(UnknownRegionError):
        InvoiceService().calculate_total(Decimal("10"), bad)
```

### Property test

Generators encode the declared input domain.

```python
from hypothesis import given, strategies as st

subtotals = st.decimals(min_value=0, max_value=10**9, places=2, allow_nan=False)
regions = st.sampled_from(["US", "DE", "FR", "JP", "BR"])

@pytest.mark.spec("C2.P1")
@given(subtotal=subtotals, region=regions)
def test_c2_p1_total_at_least_subtotal(subtotal, region):
    assert InvoiceService().calculate_total(subtotal, region) >= subtotal

@pytest.mark.spec("C2.P2")
@given(a=subtotals, b=subtotals, region=regions)
def test_c2_p2_monotonic(a, b, region):
    lo, hi = sorted([a, b])
    svc = InvoiceService()
    assert svc.calculate_total(lo, region) <= svc.calculate_total(hi, region)
```

### Argument mutation test

```python
import copy

@pytest.mark.spec("C5.mutates_args")
@given(items=st.lists(line_items(), max_size=20))
def test_c5_does_not_mutate_args(items):
    before = copy.deepcopy(items)
    summarize_lines(items)
    assert items == before
```

### Effects test (audit hook)

Audit hooks can't be removed once installed, so install one collector per
session and switch it on only around the call under test.

```python
# tests/spec/conftest.py
import sys, contextlib, pytest

_events, _active = [], [False]
WATCHED = ("open", "socket.", "subprocess.", "os.system", "os.exec",
           "os.putenv", "os.unsetenv", "shutil.", "sqlite3.", "urllib.")

def _hook(event, args):
    if _active[0] and event.startswith(WATCHED):
        _events.append((event, args[:1]))
sys.addaudithook(_hook)

@pytest.fixture
def effects():
    @contextlib.contextmanager
    def capture():
        _events.clear(); _active[0] = True
        try:
            yield _events
        finally:
            _active[0] = False
    return capture
```

```python
@pytest.mark.spec("C2.effects")
def test_c2_no_undeclared_effects(effects, loaded_tax_config):
    svc = InvoiceService()
    with effects() as seen:
        svc.calculate_total(Decimal("50"), "DE")
    # spec: writes none; reads TaxConfig (already loaded, so no file open)
    assert seen == []
```

When a function legitimately reads a declared file, assert that only that path
appears: `assert {a[0] for e, a in seen if e == "open"} <= {"config/tax.yaml"}`.

Audit hooks don't see environment *reads*, the clock or randomness. For those,
monkeypatch `os.environ` with a mapping that records keys, and patch
`time.time`, `datetime.now` and `random` to raise if the spec doesn't list them.

### Differential test (base vs new)

Runs the base_commit version in a subprocess from a git worktree, so the old and
new code never share an interpreter.

```python
# tests/spec/conftest.py
import pickle, subprocess, sys, textwrap
from pathlib import Path

BASE_COMMIT = "3f9c2e1"   # from spec.yaml

@pytest.fixture(scope="session")
def base_worktree(tmp_path_factory):
    path = tmp_path_factory.mktemp("base") / "repo"
    subprocess.run(["git", "worktree", "add", "--detach", str(path), BASE_COMMIT], check=True)
    yield path
    subprocess.run(["git", "worktree", "remove", "--force", str(path)], check=True)

def run_on_base(worktree: Path, call: str, inputs: list) -> list:
    """call: expression using `args`, e.g. 'InvoiceService().calculate_total(*args)'"""
    script = textwrap.dedent(f"""
        import pickle, sys
        sys.path.insert(0, {str(worktree)!r})
        from billing.invoice import InvoiceService
        out = []
        for args in pickle.load(sys.stdin.buffer):
            try:
                out.append(("ok", {call}))
            except Exception as e:
                out.append(("err", type(e).__name__))
        pickle.dump(out, sys.stdout.buffer)
    """)
    r = subprocess.run([sys.executable, "-c", script], input=pickle.dumps(inputs),
                       capture_output=True, check=True)
    return pickle.loads(r.stdout)
```

```python
@pytest.mark.spec("C2.delta")
def test_c2_delta_unchanged_regions(base_worktree, tax_config):
    # unchanged_for: regions with no configured rate when default is 0.08
    tax_config.set_default(Decimal("0.08"))
    inputs = []

    @settings(max_examples=300)
    @given(subtotal=subtotals, region=st.sampled_from(["FR", "JP", "BR"]))
    def collect(subtotal, region):
        inputs.append((subtotal, region))
    collect()

    old = run_on_base(base_worktree, "InvoiceService().calculate_total(*args)", inputs)
    new = []
    for args in inputs:
        try:
            new.append(("ok", InvoiceService().calculate_total(*args)))
        except Exception as e:
            new.append(("err", type(e).__name__))
    diffs = [(i, o, n) for i, o, n in zip(inputs, old, new) if o != n]
    assert not diffs, f"{len(diffs)} unchanged_for inputs changed, e.g. {diffs[:3]}"
```

For `changed_for`, write the mirror test: assert outputs differ only for inputs in
that set, and that every differing input belongs to it.

If the base version needs configuration the new version doesn't, set it up in the
subprocess script rather than skipping the test.

### Integration and functional tests

Integration tests exercise each entry in `callers_affected` through its own
public interface, with real collaborators where the project's test setup allows.
Functional tests demonstrate each acceptance criterion through the outermost
entry point (HTTP client fixture, CLI runner, service method).

```python
@pytest.mark.spec("AC-1", "C2", "C1")
def test_ac1_invoice_uses_region_rate(api_client, tax_config):
    tax_config.set_rate("DE", Decimal("0.19"))
    resp = api_client.post("/invoices", json={"subtotal": "200.00", "region": "DE"})
    assert resp.status_code == 201
    assert resp.json()["total"] == "238.00"
```

---

## Rust

### Rule and error tests

```rust
/// spec: C2.R1, AC-1
#[test]
fn c2_r1_applies_region_rate() {
    let cfg = TaxConfig::from_pairs(&[("DE", dec!(0.19))]);
    let svc = InvoiceService::new(&cfg);
    assert_eq!(svc.calculate_total(dec!(100.00), "DE").unwrap(), dec!(119.00));
}

/// spec: C2.E1
#[test]
fn c2_e1_invalid_region_errors() {
    let svc = InvoiceService::new(&TaxConfig::default());
    assert!(matches!(svc.calculate_total(dec!(10), "XX1"), Err(BillingError::UnknownRegion(_))));
}
```

### Property test (proptest)

```rust
use proptest::prelude::*;

fn subtotal() -> impl Strategy<Value = Decimal> {
    (0i64..1_000_000_000).prop_map(|c| Decimal::new(c, 2))
}

proptest! {
    /// spec: C2.P1
    #[test]
    fn c2_p1_total_at_least_subtotal(s in subtotal(), r in prop::sample::select(vec!["US","DE","FR"])) {
        let svc = InvoiceService::new(&test_config());
        prop_assert!(svc.calculate_total(s, r).unwrap() >= s);
    }
}
```

### Effects

Rust has no audit hooks. Check effects by construction: the spec's `reads` and
`writes` should correspond to trait-based dependencies (a `Clock`, a `Store`, an
`HttpClient`). Pass recording fakes and assert the recorded calls. For pure
functions, a signature without `&mut`, without trait objects for I/O, and a
conformance scan for `std::fs`, `std::net`, `std::env`, `std::process` usage
covers it.

### Differential test (golden outputs)

Loading two versions of a crate in one test is awkward, so generate golden
outputs from the base commit and compare against them.

1. In a worktree at `base_commit`, add a temporary test that runs the function
   over a seeded input set (proptest with a fixed `Config::with_source_file`
   seed, or a deterministic generator) and writes `(input, output)` pairs to
   `tests/spec/golden/c2_base.json`.
2. Commit the golden file with the generated tests, not the temporary test.
3. In the new code, a test reads the golden file and asserts outputs match for
   every `unchanged_for` input and differ only for `changed_for` inputs.

This pattern also works in Python when running the base code in a subprocess is
impractical.
