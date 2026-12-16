# AI Coding Agent Anti-Patterns and Diff Sanity Guide

> Summary: Candidate patterns for local checks during agent-assisted development.

## Contents

- [1. Catalog of AI Coding Agent Traps](#1-catalog-of-ai-coding-agent-traps):
  debug artifacts, stubs, type-safety erosion, test integrity, dependency
  drift, operational bypasses, structural complexity, exception masking,
  monolithic functions, hollow assertions and dead code.
- [2. Detection Strategy in Diff](#2-detection-strategy-in-diff): which
  staged lines diff gates inspect, when parser-aware analyzers are required,
  and how narrow an intentional exception must be.

The scanner rules below describe an optional strict profile. Select it only
when the project's policy accepts its bans and Python runtime requirement;
the portable workflow does not impose these rules on every stack.
A scanner blocks a listed trap only where its subsection says so; the other
traps need a native parser-aware rule or review.
These lexical checks detect selected patterns, not intent, semantic correctness,
or general resistance to reward hacking. They can miss equivalent constructs
and report legitimate code. Local hooks require installation and execution;
essential rules also need equivalent protected remote checks.

## 1. Catalog of AI Coding Agent Traps

### 1.1 Leftover Debug and Inspection Artifacts

Temporary inspection statements can remain in a change:

- **Python**: `breakpoint()`, `import pdb; pdb.set_trace()`, raw `print()` statements in library/core code.
- **JavaScript/TypeScript**: `debugger;`, `console.log(`, `console.dir(`.
- **Rust**: `dbg!(...)`, `println!(...)` in production crates.
- **Go**: `fmt.Println` in internal services without logger.

`check_diff_sanity.py` blocks `breakpoint()`, `debugger`, `console.log(`,
`console.debug(`, `console.trace(`, `console.dir(` and `print(` in code files.
It does not detect `pdb.set_trace()`, `dbg!`, `println!` or `fmt.Println`;
cover them under `[LINTER]` with a native rule such as the `debug-statements`
hook or Ruff `T100`, Clippy `dbg_macro` and `print_stdout`, or golangci-lint
`forbidigo`.

Python prints have no automatic script-directory exemption. For intentional CLI
output, configure each exact repository-relative path with `--allow-print-file`;
that exception does not authorize other files or other debug patterns.

### 1.2 Unfulfilled Stubs and Placeholders

When generating broad scaffolds or completing functions hurriedly, agents may leave placeholder implementations:

- `raise NotImplementedError("TODO")`
- `throw new Error("TODO: implement")`
- `pass  # TODO` as sole body of new public functions.
- `return null; // FIXME`

`check_diff_sanity.py` blocks the first three shapes only when the message or
comment starts with `TODO`. It does not detect `return null; // FIXME`, Rust
`todo!()` or Go `panic("TODO")`; enable a native rule such as Clippy `todo`,
or review them.

### 1.3 Erosion of Type Safety and Lint Disables

Compiler and linter suppressions can hide unresolved contract issues:

- `@ts-ignore`, `@ts-nocheck` or `@ts-expect-error` in executable TypeScript or configuration.
- `# type: ignore` or `# noqa` in executable Python or configuration. The diff
  gate rejects these markers, including rule-specific forms and lines with a
  reason. A `.md`, `.markdown`, `.rst` or `.txt` file may quote them as
  explanatory documentation, including inside a fenced code block; that
  exception does not apply to any executable or configuration format.
- File-level and checker-specific Python comments: the Ruff and flake8 file
  exemptions `# ruff: noqa` and `# flake8: noqa`, `# pyright: ignore`, the
  `# mypy: ignore-errors` and `# mypy: disable-error-code` module comments,
  and `# pylint: disable` or `# pylint: skip-file`.
- `eslint-disable` comments, including the `-line` and `-next-line` forms, and
  Biome `biome-ignore` comments.
- golangci-lint `//nolint` directives, with or without a reason.
- Rust `#[allow(...)]` or `#[expect(...)]` lint attributes and their inner
  `#![...]` forms.
- `as any` casting without explanation.

`check_diff_sanity.py` rejects the TypeScript, Python, ESLint, Biome, Go and
Rust markers above outside the documentation formats, even when the line
states a reason. It does not detect `as any`: the phrase also occurs in
ordinary prose ("such as any"), and `: any` or `<any>` erode types the same
way. Enable a parser-aware rule such as `@typescript-eslint/no-explicit-any`
under `[LINTER]`.

The scanner sees only comments. A linter loosened through its configuration,
with a raised threshold, a deselected rule, a per-file ignore or an excluded
path, changes no scanned line; the lint policy snapshot under `[LINTER]`
([gate-catalog.md](gate-catalog.md#lint-policy-snapshot)) catches it. Where
the linter allows it, also make inline suppressions inert with
`ruff check --ignore-noqa` or `eslint --no-inline-config`.

### 1.4 Test Integrity Violations

When a test fails following an implementation change, agents sometimes weaken or skip the test instead of fixing the implementation:

- Inserting `.only` (e.g. `it.only(`, `describe.only(`) to run only one test and bypass failures elsewhere.
- Adding `@pytest.mark.skip`, `@pytest.mark.xfail`, `it.skip()`, `xit()`.
- Removing assertions (`assert`, `expect(...)`) or replacing specific assertions with tautologies (`expect(true).toBe(true)`).

`check_test_integrity.py` matches these pytest and JavaScript/TypeScript
markers and counts Python and JavaScript/TypeScript assertion forms. It
classifies test files by pytest, Jest and Vitest names or by `tests/`, `test/`
and `__tests__/` paths, so it misses Go `*_test.go` files outside those paths
and Rust unit tests in `src/`. It neither detects Go `t.Skip` or Rust
`#[ignore]` nor counts Go or Rust assertions such as `t.Fatalf` or
`assert_eq!`; use native test lint or review for those stacks. Its JavaScript
`expect(` pattern also matches Rust `.expect(` calls, so removing one from a
Rust test under `tests/` can report assertion loss.

The assertion-reduction justification must exist in the staged file, including
when it is outside the changed hunk. Working-tree-only reasons do not authorize
the index. Git read failures are `ERROR`, not approval. The scanner counts
matching assertion lines; replacing an assertion with a tautology may preserve
the count and still requires native lint or semantic review.

### 1.5 Unsynchronized Dependency Changes

- Adding a dependency to `package.json` or `pyproject.toml` without running the package manager lock command.
- Committing phantom packages not reflected in lockfiles.

### 1.6 Operational bypasses in every textual diff

The operational scan is independent of the code classifier and applies to
every textual file, including documentation, OpenSpec Markdown, generated
projections, scripts and configuration. It blocks download-to-shell
pipelines, hook-disabling command flags, hook-skip environment assignments,
CI settings that continue after an error, and shell fallbacks that force a
successful exit. A documentation citation never authorizes one of these
operations. A consumer adapter may exclude a tracked generated projection
from the debug and stub classifier only; the operational scan keeps it in
scope, above all when hooks execute scripts from it.

### 1.7 Control-Flow and Structural Complexity

Structural erosion is visible when a routine becomes progressively harder to
reason about even though each branch is locally valid:

- Arrow-shaped code created by nested conditions, loops, and error handlers.
- Cyclomatic or cognitive complexity that exceeds the project's configured
  limit. Record these as separate metrics; neither is a substitute for the
  other.
- Redundant `else` branches after a terminal statement.
- Missing guard clauses when an invalid precondition or edge case can be
  rejected before the main path.

Do not impose a single-exit rule. Multiple returns are acceptable when they
make preconditions and the main path clearer. Treat scattered exits as a
problem only when they obscure cleanup, effects, or invariants.

These findings require a parser-aware linter or analyzer. Do not add regexes
for nesting or complexity to `check_diff_sanity.py`.

### 1.8 Error Handling and Exception Masking

Error handling becomes deceptive when it prevents a visible failure without
preserving enough information to diagnose or recover from it:

- A root or universal error type is caught inside ordinary business logic.
- An empty handler, neutral fallback, or generic return silently swallows the
  failure.
- One broad handler wraps unrelated operations, hiding which operation failed.
- A replacement error discards the original cause or stack information.

A broad catch can be valid at an explicit process, request, worker, CLI, or
integration boundary. Keep that scope narrow, perform a defined action, and
preserve the original cause using the language's native mechanism. An
intentional ignore must be explicit and narrowly justified; an empty handler
is not sufficient evidence.

### 1.9 Monolithic Functions and Scope Bloat

Flag routines that accumulate unrelated responsibilities, exceed the
configured statement limit, or mix orchestration, validation, persistence,
and presentation. Count executable statements when the analyzer supports
them; physical line count is a separate repository policy and must not be
reported as the same metric.

More than five positional parameters is a review signal for coupling or
control flags, not a universal failure. Prefer decomposition or a cohesive
input object only when it clarifies a real responsibility boundary.

### 1.10 Assertion Vacuum and Hollow Verification

Tests are hollow when they execute code without proving an observable result,
or when a specific assertion is replaced by a tautology, broad truthiness
check, or assertion that only repeats the mock setup.

`check_test_integrity.py` detects focused tests, unjustified skips, deleted
tests, and net assertion loss. It cannot prove test meaning across every test
framework. Keep assertion design under `[TEST_INTEGRITY]` and use the
`testing-patterns` skill for non-tautological behavior checks when it is
installed; without it, review each assertion against the definition above and
report what was left unreviewed. In either case, do not claim that `[LINTER]`
or a generic regex can detect every hollow test.

### 1.11 Dead Code and Obsolete Compatibility Paths

Unused imports, definitions, files, and exports require capability-specific
analysis. Review test-only references, aliases, wrappers, and compatibility
branches against their consumers and accepted contracts. A referenced alias
can still be obsolete. Follow [dead-code-policy.md](dead-code-policy.md) for
snapshots, ambiguous findings, specific exceptions, and read-only enforcement;
do not extend the diff-text scanner into a pretend reachability analyzer.

## 2. Detection Strategy in Diff

Diff-oriented gates must analyze lines starting with `+` in
`git diff --cached`. Structural gates must run the project's parser-aware
linter or analyzer against changed or affected code instead:

1. **New violations must trigger `FAIL`**: A newly introduced `console.log` on a staged line is a hard block.
2. **Intentional exceptions require the narrowest safe scope**:
   - If a third-party type boundary needs explanation, describe it in the
     surrounding documentation or fix the contract at the source; do not add a
     type-check suppression to executable code.
   - `# noqa`, `# noqa: <rule>`, file-level exemptions, type-ignore markers,
     checker-specific comments, TypeScript, ESLint and Biome suppression
     comments, Go `//nolint` directives and Rust lint attributes are
     violations in executable/configuration formats regardless of the reason
     attached. Documentation may quote them only as non-executable examples.
