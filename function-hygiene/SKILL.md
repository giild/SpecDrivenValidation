---
name: function-hygiene
description: Scan code (especially LLM-generated code) for function-level hygiene problems — imports nested inside functions, functions or classes declared inside other functions, functions without clear inputs/outputs/error contracts (missing type hints, docstrings, undocumented raises, swallowed exceptions), and oversized functions that do too much. Use this skill whenever the user asks to review, audit, lint, clean up or check code quality, asks whether AI/LLM/Copilot/ChatGPT/Claude-generated code is any good, uploads Python files or a repo for review, mentions nested imports or nested functions, or asks to refactor long functions — even if they don't name this skill. Also run it on substantial Python code you generate yourself before handing it over.
---

# Function Hygiene

LLM-generated code tends to fail in the same few ways at the function level: imports
tucked inside functions "to be safe", helper functions declared inside the function
that uses them, loose signatures with no types or documented errors, and one giant
function that does everything. Each makes code harder to test, reuse, and read. This
skill finds them deterministically and turns the findings into concrete fixes.

## The four rules and why they matter

1. **No nested imports.** Imports inside a function hide dependencies, re-run on every
   call, and turn missing packages into runtime surprises far from startup. Move them to
   the top of the module.
2. **No nested function (or class) declarations.** Inner functions can't be unit-tested
   or reused, and they quietly capture outer state. Lift them to module level and pass
   what they need as arguments.
3. **Clear inputs, outputs and errors.** Every parameter and the return value has a type
   hint; the docstring says what the function does, what it returns, and which
   exceptions it raises. Errors are never silently swallowed (`except: pass`).
4. **Small, single-purpose functions.** A function that is hundreds of lines long, has
   many parameters, deep nesting or high branching is doing too much. Split it.

## Workflow

### 1. Get the code onto disk
- Uploaded files are in `/mnt/user-data/uploads/`. Pasted code: write it to a `.py`
  file in your working directory first (or pipe it to the script with `-`).
- For a repo or folder, scan the whole directory; common junk dirs (`.venv`,
  `node_modules`, `__pycache__`, `build`, …) are skipped automatically.

### 2. Run the scanner (Python)
```bash
python /path/to/function-hygiene/scripts/scan_functions.py <files-or-dirs> [--format json]
```
Default limits: soft 50 / hard 100 code lines, 5 parameters, complexity 10 / 20,
nesting depth 4. Override with `--warn-lines`, `--max-lines`, `--max-params`,
`--warn-complexity`, `--max-complexity`, `--max-depth` if the user states a preference
(e.g. "flag anything over 200 lines"). Use `--format json` when you need to post-process.

Exit code 0 means no errors, 1 means errors were found, 2 means a file failed to parse.
Report parse errors to the user — the file isn't valid Python, which is itself a finding.

### 3. Other languages
The script only parses Python. For JavaScript/TypeScript, Go, Java, Rust, etc., read
`references/other-languages.md` and review the code manually against the same four
rules, reporting in the same format.

### 4. Apply judgment before reporting
The scanner is deliberately strict. Before presenting a finding, decide whether it's a
real problem. These are legitimate and should be reported as "acceptable" (or not at
all), not as defects:
- **Decorators and factories**: a returned inner function (`wrapper`, `deco`) is already
  downgraded to a warning. Accept it when it's a real decorator using `functools.wraps`.
- **Deliberate lazy imports**: optional heavy dependencies (`torch`, `tensorflow`),
  breaking a genuine circular import, or CLI startup speed. Accept if there's a reason;
  suggest a `# fn-hygiene: ignore[NESTED_IMPORT]` comment explaining it.
- **Framework-mandated signatures**: callbacks, test fixtures, `__init__` and dunder
  methods may not need full docstrings.
- **Long-but-flat functions**: a 120-line function that is one big data table or a
  linear series of config assignments is less concerning than a 120-line function
  with branching logic. Say so.

Never claim a file is clean without having run the scanner (or, for other languages,
having actually read each function).

### 5. Report
Lead with a one-line verdict, then group findings by the four rules — not by file —
so the user sees patterns. Use this structure:

```
## Function hygiene report — <N> files, <M> functions

**Verdict:** <e.g. "3 blocking issues, mostly nested imports in data_loader.py">

### 1. Nested imports (<count>)
- `file.py:12` `process_data` — `import pandas` → move to module top
### 2. Nested declarations (<count>)
### 3. Unclear contracts (<count>)
### 4. Oversized / overloaded functions (<count>)

### Acceptable exceptions
- `retry` returns a closure — legitimate decorator, no change needed

### Suggested next step
<the single highest-value fix>
```
Omit empty sections. For more than ~30 findings, show the worst examples per rule and
summarize the rest with counts rather than listing everything.

### 6. Offer to fix
Offer to refactor. When fixing:
- Move imports to the top, grouped stdlib / third-party / local.
- Lift nested functions to module level with a leading underscore if they're private
  helpers; turn captured variables into explicit parameters.
- Add type hints and a docstring with Args / Returns / Raises sections. Replace
  `except: pass` with a specific exception type and either handling, logging or re-raise.
- Split long functions along their natural phases (load → validate → transform → save),
  each with its own contract.
- Re-run the scanner on the result and show the before/after error counts.

## Example

Input (typical LLM output):
```python
def process(data):
    import json
    def clean(x):
        return x.strip()
    try:
        return json.loads(clean(data))
    except:
        pass
```
Findings: NESTED_IMPORT (json), NESTED_FUNCTION (clean), MISSING_PARAM_TYPE,
MISSING_RETURN_TYPE, MISSING_DOCSTRING, SILENT_EXCEPT.

Fixed:
```python
import json
from typing import Any


def _clean(text: str) -> str:
    """Strip surrounding whitespace."""
    return text.strip()


def process(data: str) -> Any:
    """Parse a JSON string after trimming whitespace.

    Args:
        data: Raw JSON text.

    Returns:
        The decoded JSON value.

    Raises:
        json.JSONDecodeError: If ``data`` is not valid JSON.
    """
    return json.loads(_clean(data))
```
