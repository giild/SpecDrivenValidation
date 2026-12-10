# Applying the four rules to other languages

The bundled scanner only parses Python. For other languages, read each function and
check the same four rules by hand. Report with the same rule IDs so output is uniform.

## JavaScript / TypeScript
- **NESTED_IMPORT**: `require(...)` or dynamic `await import(...)` inside a function.
  Dynamic `import()` for code-splitting (React.lazy, route chunks) is legitimate.
- **NESTED_FUNCTION**: `function` declarations or named arrow functions
  (`const helper = () => ...`) declared inside another function and not returned.
  Exceptions: React components defining event handlers and hooks (`useCallback`,
  inline handlers) are idiomatic; closures returned from factories/higher-order functions
  are fine. Do flag *components* defined inside other components — that remounts them on
  every render and is a real bug.
- **Contracts**: in TS, flag parameters typed `any` or untyped, missing return types on
  exported functions, and functions that `throw` without a JSDoc `@throws`. In plain JS,
  look for JSDoc `@param` / `@returns`. Flag empty `catch {}` blocks and `.catch(() => {})`.
- **Size**: same thresholds (~50 soft / 100 hard lines). Long `useEffect` bodies count.

## Go
- Imports can't be nested; skip rule 1.
- **NESTED_FUNCTION**: anonymous `func` literals assigned to variables and used as
  helpers. Goroutine bodies (`go func() {...}()`), `defer func()`, and handlers passed
  inline are idiomatic — accept them unless they're long (>15 lines).
- **Contracts**: exported functions need a doc comment starting with the function name.
  Flag ignored errors (`_ = f()`, `val, _ := f()` where the second value is an error)
  and `if err != nil { }` blocks that neither return nor wrap the error.

## Java / Kotlin / C#
- Imports can't be nested; skip rule 1.
- **NESTED_FUNCTION**: local classes, anonymous classes with non-trivial bodies, Kotlin
  local functions. Short lambdas are fine.
- **Contracts**: public methods without Javadoc/KDoc/XML docs; checked exceptions or
  thrown exceptions not in `@throws`; `catch (Exception e) {}` empty blocks.

## Rust
- **NESTED_IMPORT**: `use` inside a function body is idiomatic for enum variants
  (`use Enum::*`) in a match-heavy function — accept that; flag other cases mildly.
- **NESTED_FUNCTION**: inner `fn` items. Closures are idiomatic.
- **Contracts**: public functions without `///` docs; functions returning `Result`
  without an `# Errors` doc section; `.unwrap()` / `.expect()` in library code
  (panics are undocumented errors).

## Reporting
Since there is no tool output, cite `file:line` from your own reading and say the review
was manual. Be explicit about confidence for anything you were unsure of.
