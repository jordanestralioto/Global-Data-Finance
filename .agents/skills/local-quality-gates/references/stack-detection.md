# Workspace Stack and Toolchain Detection Guide

> Summary: Heuristics and indicator files for identifying languages, package managers, formatters, linters, typecheckers, and test runners in a workspace.

## Contents

- [1. Package Managers and Language Indicators](#1-package-managers-and-language-indicators)
- [1.1 Dependency Lifecycle Classification](#11-dependency-lifecycle-classification)
- [2. Toolchain Discovery Heuristics](#2-toolchain-discovery-heuristics)
- [3. Structural Lint Capability Discovery](#3-structural-lint-capability-discovery)
- [4. Existing Hook Runner Detection](#4-existing-hook-runner-detection)
- [5. Reuse-First Decision Matrix](#5-reuse-first-decision-matrix)
- [6. Per-Stack Tool and Rule Map](#6-per-stack-tool-and-rule-map)

## 1. Package Managers and Language Indicators

| Ecosystem           | Manifest File                         | Lockfile                        | Execution Prefix     |
| :------------------ | :------------------------------------ | :------------------------------ | :------------------- |
| **Python (uv)**     | `pyproject.toml`                      | `uv.lock`                       | `uv run`             |
| **Python (poetry)** | `pyproject.toml`                      | `poetry.lock`                   | `poetry run`         |
| **Python (pip)**    | `requirements.txt`, `requirements.in` | `requirements.txt`              | `python -m`          |
| **Node (pnpm)**     | `package.json`                        | `pnpm-lock.yaml`                | `pnpm exec` / `pnpm` |
| **Node (npm)**      | `package.json`                        | `package-lock.json`             | `npx` / `npm run`    |
| **Node (yarn)**     | `package.json`                        | `yarn.lock`                     | `yarn`               |
| **Node (bun)**      | `package.json`                        | `bun.lock` (`bun.lockb` legacy) | `bun x` / `bun`      |
| **Rust**            | `Cargo.toml`                          | `Cargo.lock`                    | `cargo`              |
| **Go**              | `go.mod`                              | `go.sum`                        | `go`                 |
| **PHP**             | `composer.json`                       | `composer.lock`                 | `composer exec`      |

## 1.1 Dependency Lifecycle Classification

The manifest and lockfile table identifies the files to protect; it does not
tell the agent to update dependencies in a hook. Classify the package-manager
commands into three separate roles before composing a gate:

| Role                       | Allowed in pre-commit?                                                                  | Examples                                                                                                                                                      |
| :------------------------- | :-------------------------------------------------------------------------------------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Lockfile validation        | Yes, when deterministic and it does not rewrite dependency declarations or the lockfile | `uv lock --check`, `poetry check --lock`, `cargo check --locked`, a project-configured `go mod tidy -diff` when supported, or staged manifest/lockfile parity |
| Environment sync/bootstrap | No by default; run explicitly during setup                                              | `uv sync --locked`, `poetry install`, `npm ci`, `pnpm install --frozen-lockfile`, `yarn install --immutable`, `go mod download`                               |
| Dependency update/resolve  | No; perform as a reviewed change                                                        | `uv lock --upgrade`, `poetry update`, `npm update`, `pnpm update`, `yarn up`, `bun update`, `cargo update`, `go get -u`, `composer update`                    |

The execution prefix (`uv run`, `pnpm exec`, `cargo`, and so on) is not a
lockfile policy by itself. If it implicitly synchronizes an environment, use
it only as an existing project contract or add the manager's no-sync option
after explicit setup. Never infer an updater from the presence of a manifest
and lockfile. When the manager has no safe native check, use the shared
lockfile-parity gate and document the limitation instead of inventing a
mutating command.

uv nuance: with `--no-sync`, `uv run --locked` no longer checks the lockfile
and runs even when `uv.lock` is stale, so keep `uv lock --check` as its own
gate. `uv sync --check --locked` verifies, without changing files, that the
lockfile is current and that the environment matches it; drop `--locked` and
a stale lockfile passes. The check also fails while the project itself awaits
a reinstall, for example after a `pyproject.toml` edit. When uv must
build metadata to validate the lockfile, as with `dynamic` dependencies,
`uv lock --check` needs the build backend from the cache or the network; a
dynamic version alone did not need it in uv 0.13. Commands that sync, such as
`uv run` without `--no-sync`, rebuild the editable project after a manifest
change and need that backend as well. Declare and measure these costs.

Go nuance: `go.sum` records module checksums, not a fully resolved lockfile.
`go mod verify` audits downloaded module-cache contents and may add missing
checksum entries, so it is not a read-only `go.mod`/`go.sum` coherence check.
Prefer `go mod tidy -diff` when the project's Go version supports it and the
observed cost is acceptable; otherwise use staged parity and keep cache
integrity auditing in a separate gate.

## 2. Toolchain Discovery Heuristics

Before selecting a tool, inspect the workspace configuration files:

### Python

- **Ruff**: Search for `[tool.ruff]` in `pyproject.toml` or `ruff.toml`.
- **Mypy**: Search for `[tool.mypy]` in `pyproject.toml` or `mypy.ini` / `setup.cfg`.
- **Pyright**: Search for `pyrightconfig.json` or `[tool.pyright]` in `pyproject.toml`.
- **Pytest**: Search for `[tool.pytest.ini_options]` in `pyproject.toml` or `pytest.ini` / `conftest.py`.
- **Circular imports**: If an acyclic graph is project policy, reuse `import-linter`, `pycycle` or an existing architecture command. Report missing deterministic coverage instead of a false pass.

### JavaScript / TypeScript

- **Biome**: Search for `biome.json` or `biome.jsonc`.
- **ESLint**: Search for `eslint.config.js`, `.eslintrc.*`, or `"eslintConfig"` in `package.json`.
- **Prettier**: Search for `.prettierrc*`, `prettier.config.js`, or `"prettier"` in `package.json`.
- **TypeScript (tsc)**: Search for `tsconfig.json`.
- **Test Runners**: Inspect `package.json` for `vitest`, `jest`, `playwright`, `mocha`.
- **Circular dependencies**: If required, reuse `madge --circular`, `dependency-cruiser` or an existing package script. Report missing deterministic coverage.

### Go

- Standard: `gofmt`, `go vet`, `golangci-lint` (`.golangci.yml`).
- **Circular imports**: The Go compiler rejects import cycles; when that policy is selected, run the narrowest affected `go test`/`go list` package check and report compiler errors as `FAIL`.

### Rust

- Standard: `cargo fmt`, `cargo clippy` (`clippy.toml`), `cargo check`.
- **Circular dependencies**: Inspect the existing Cargo/module architecture command. When selected, `cargo check` covers compiler-level cycles; use a configured graph checker for module-level rules.

### Other or polyglot repositories

- When the project requires acyclic dependencies, locate its graph or architecture validator. A missing tool means requested coverage is `UNSUPPORTED`.

## 3. Structural Lint Capability Discovery

For a selected structural profile, inspect the linter before declaring
`[LINTER]` complete. Record the rule, metric, threshold, file scope, and one of
`ENABLED`, `DELEGATED`, `MANUAL`, or `UNSUPPORTED` for each capability:

1. Cyclomatic complexity and cognitive complexity as separate metrics.
2. Maximum nesting depth for control flow and handlers.
3. Redundant branches after terminal statements and avoidable nesting.
4. Empty handlers, broad catches, and preserved error context.
5. Routine size by executable statements or the closest explicitly named
   native metric.

Also inspect whether the tool can limit work to changed or affected code and
whether the project already owns a non-growing baseline. Do not infer support
from a generic lint command, equate lines with statements, add a new dependency
without authorization, or replace parser-aware analysis with a diff regex.

More than five positional parameters is a review signal when the configured
linter exposes that metric. It is not required as a universal blocking rule.

## 4. Existing Hook Runner Detection

When `[DEAD_CODE]` is in scope, inspect actual enabled rules before choosing tools. Follow
[dead-code-policy.md](dead-code-policy.md#2-tool-selection) for the reuse-first
procedure, candidate mapping, production/test scopes, and explicit setup of
missing analyzers. Assess all seven capabilities; do not infer graph support
from a local unused-import rule or require another language runtime.

Check for prior git hook configurations:

1. `.pre-commit-config.yaml` -> Python-based pre-commit framework.
2. `.husky/` -> Node Husky hook runner.
3. `lefthook.yml` / `.lefthook/` -> Lefthook binary runner.
4. `.git/hooks/` -> Plain shell scripts.

Confirm the effective `core.hooksPath`, installed hook files and runtime
availability. A configuration file alone does not activate a Git hook.

## 5. Reuse-First Decision Matrix

1. If the repository already uses `biome`, do not introduce `eslint` or `prettier`.
2. If the repository uses `ruff`, do not introduce `black`, `flake8`, or `isort`.
3. If the repository already has an active runner (e.g. Husky or pre-commit), extend the existing runner instead of replacing it.
4. With no runner, choose one the project can pin, install and maintain. Do
   not select pre-commit or Lefthook solely from the language name.

## 6. Per-Stack Tool and Rule Map

Candidate tools and rule IDs for each slot of the
[standard profile](standard-profile.md). Prefer what the project already
configures, confirm each ID and option in the pinned version, and record the
exact rule and threshold you enable. A capability the pinned tool lacks is
`UNSUPPORTED`; do not substitute another metric. Circular dependencies are
in section 2 and dead code in [dead-code-policy.md](dead-code-policy.md).

### 6.1 Python

- `[FORMATTER]`: `ruff format`; imports with `ruff check --select I --fix`.
- `[LINTER]` structure: cyclomatic `C901` (`lint.mccabe.max-complexity`). Ruff
  has no cognitive-complexity rule: use `complexipy` or
  flake8-cognitive-complexity `CCR001`, or report `UNSUPPORTED`. Nesting
  `PLR1702` (preview; `lint.pylint.max-nested-blocks`); statements `PLR0915`
  (`lint.pylint.max-statements`); flow `RET505` to `RET508`, `SIM102`,
  `PLR5501`; handlers `BLE001`, `E722`, `S110`, `B904`.
- `PLR1702` activation: set `preview = true` and
  `explicit-preview-rules = true` under `[tool.ruff.lint]` and select
  `PLR1702` by its full code. A top-level `preview = true` also switches the
  formatter to preview style. Without preview, Ruff warns that the selection
  has no effect and passes, so confirm that each structural rule is listed
  under `linter.rules.enabled` in `ruff check --show-settings`.
- `[LINTER]` conventions: naming `N`; docstrings `D` when adopted and the
  `check-docstring-first` hook; commented-out code `ERA001`; debug `T100` and
  `T20`; stubs `FIX` and `TD`; suppressions `PGH003`, `PGH004` and `RUF100`;
  `Any` `ANN401`.
- `[LINTER]` suppressions and policy: run the lint hook with
  `--ignore-noqa`. `PGH004` and `RUF100` reject only blanket and unused
  suppressions; a rule-specific file-level exemption at the top of a file
  silences that rule for the whole file and passes both. Snapshot the policy
  with `ruff check --show-settings <anchor file>`.
- `[SYNTAX]` and `[TYPE_CHECK]`: `mypy` or `pyright`. Ruff and the type
  checker parse every selected file.
- `[SAST]`: `bandit` with repository configuration.
- `[TEST_INTEGRITY]`: `check_test_integrity.py`, Ruff `PT` and `B011`.
- `[DEPENDENCY_AUDIT]`: `pip-audit` on requirements exported from the
  lockfile, such as `uv export --frozen --format requirements-txt`.
- `[COVERAGE]`: `coverage report --fail-under` or `pytest --cov-fail-under`.

### 6.2 JavaScript and TypeScript

- `[FORMATTER]`: Prettier or Biome, with the import order they configure.
- `[LINTER]` structure: cyclomatic `complexity`; cognitive
  `sonarjs/cognitive-complexity` or Biome `noExcessiveCognitiveComplexity`;
  nesting `max-depth`; statements `max-statements`; flow `no-else-return` and
  `no-lonely-if`; handlers `no-empty`, `@typescript-eslint/only-throw-error`
  and, from ESLint 9.35, `preserve-caught-error`.
- `[LINTER]` conventions: naming `@typescript-eslint/naming-convention` or
  Biome `useNamingConvention`; JSDoc through `eslint-plugin-jsdoc` when
  adopted; commented-out code `sonarjs/no-commented-code`; debug `no-console`
  and `no-debugger`; stubs `no-warning-comments`; suppressions
  `@typescript-eslint/ban-ts-comment`,
  `@eslint-community/eslint-comments/require-description` and
  `reportUnusedDisableDirectives`; `any` `@typescript-eslint/no-explicit-any`.
- `[LINTER]` suppressions and policy: `eslint --no-inline-config` or
  `linterOptions.noInlineConfig` makes inline disables inert, and
  `check_diff_sanity.py` rejects added ESLint disables and Biome
  `biome-ignore` comments. Snapshot the policy with
  `eslint --print-config <anchor file>`.
- `[SYNTAX]` and `[TYPE_CHECK]`: `tsc --noEmit` for each `tsconfig`.
- `[SAST]`: `eslint-plugin-security`, or `semgrep` with local rules.
- `[TEST_INTEGRITY]`: `check_test_integrity.py` with `jest/no-focused-tests`,
  `jest/no-disabled-tests` and `jest/expect-expect`, or the Vitest and
  Playwright plugin equivalents.
- `[DEPENDENCY_AUDIT]`: `npm audit --audit-level=<level>`,
  `pnpm audit --audit-level <level>` or `osv-scanner` on the lockfile.
- `[COVERAGE]`: Vitest `coverage.thresholds`, Jest `coverageThreshold` or
  `c8 --check-coverage`.

### 6.3 Go

- `[FORMATTER]`: `gofmt` and `goimports`.
- `[LINTER]` structure (golangci-lint): cyclomatic `gocyclo` or `cyclop`;
  cognitive `gocognit`. No linter measures nesting depth: `nestif` scores
  nested `if` statements, so record it under its own metric. Statements
  `funlen` with `statements`; a negative `lines` turns off its separate line
  check. Flow `revive` `early-return`, `indent-error-flow` and
  `superfluous-else`; handlers `errcheck`, `errorlint`, `wrapcheck`, `nilerr`
  and `revive` `empty-block`.
- `[LINTER]` conventions: naming `revive` `var-naming` and staticcheck
  `ST1003`; doc comments `revive` `exported`; debug `forbidigo`, whose default
  patterns forbid `fmt.Print*`, `print` and `println`; stubs `godox`;
  suppressions `nolintlint` with `require-explanation` and
  `require-specific`, while `check_diff_sanity.py` rejects added `//nolint`
  directives: an explained directive still silences the linter.
- `[SYNTAX]` and `[TYPE_CHECK]`: `go build ./...` and `go vet ./...`.
- `[SAST]`: `gosec`.
- `[TEST_INTEGRITY]`: `thelper`, `tparallel` and `testifylint`; skips and
  assertion loss need review.
- `[DEPENDENCY_AUDIT]`: `govulncheck ./...`.
- `[COVERAGE]`: `go test -coverprofile=<file>` and a pinned check that
  compares the `go tool cover -func` total with the floor.

### 6.4 Rust

- `[FORMATTER]`: `cargo fmt`.
- `[LINTER]`: run `cargo clippy --all-targets --locked -- -D warnings` so
  warnings block.
- `[LINTER]` structure: Clippy has no cyclomatic lint, so that dimension is
  `UNSUPPORTED` without an external analyzer. Cognitive
  `clippy::cognitive_complexity`, an opt-in heuristic whose group changed
  across versions (`cognitive-complexity-threshold`, default 25); nesting
  `clippy::excessive_nesting`, inactive until `excessive-nesting-threshold`
  is set; `clippy::too_many_lines` counts lines, not statements. Flow
  `clippy::needless_return`, `clippy::collapsible_if`,
  `clippy::collapsible_else_if` and `clippy::redundant_else`; handlers
  `unused_must_use`, `clippy::let_underscore_must_use`,
  `clippy::map_err_ignore`, `clippy::unwrap_used` and `clippy::expect_used`.
- `[LINTER]` conventions: naming `non_snake_case`, `non_camel_case_types` and
  `non_upper_case_globals`; docs `missing_docs`, `clippy::missing_errors_doc`
  and `clippy::missing_panics_doc`; debug `clippy::dbg_macro`,
  `clippy::print_stdout` and `clippy::print_stderr`; stubs `clippy::todo` and
  `clippy::unimplemented`; suppressions
  `clippy::allow_attributes_without_reason`.
- `[SYNTAX]` and `[TYPE_CHECK]`: `cargo check --all-targets --locked`.
- `[SAST]`: no common native analyzer. Use `semgrep` with local rules and an
  `unsafe` policy such as `#![forbid(unsafe_code)]` or
  `clippy::undocumented_unsafe_blocks`; otherwise `MANUAL`.
- `[TEST_INTEGRITY]`: native test lint or review.
- `[DEPENDENCY_AUDIT]`: `cargo audit` or `cargo deny check advisories`.
- `[COVERAGE]`: `cargo llvm-cov --fail-under-lines` or
  `cargo tarpaulin --fail-under`.

### 6.5 Any stack

- `[HYGIENE]`: `pre-commit-hooks` for whitespace, end of file, merge
  conflicts, large files, YAML, JSON, TOML and private keys; `yamllint`,
  `shellcheck` and `hadolint` when those files exist.
- `[SECRETS]` and `[SECRETS_HISTORY]`: Gitleaks.
- `[CI_SECURITY]`: `actionlint` and `zizmor --offline`.
- `[DOCS]`: `mdformat --check` or `markdownlint-cli2`; `codespell` or
  `cspell`.
- `[COMMIT_MSG]`: `commitlint --edit`, `gitlint`,
  `cz check --commit-msg-file` or `tools/validate-commit-msg`.
- `[FILE_LINES]`: `tools/check-max-lines`, which needs Python 3.13+. Without
  it, ESLint `max-lines` covers JavaScript and TypeScript and Pylint `C0302`
  (`too-many-lines`) covers Python; Go and Rust have no common native per-file
  rule, so the slot stays `UNSUPPORTED` there.
- `[LINTER]` policy: `check_lint_policy.py` with the linter's own
  print-config command, or `diff -u` against the snapshot without Python; see
  [gate-catalog.md](gate-catalog.md#lint-policy-snapshot).
- `[DIFF_SANITY]`, `[HARNESS_SYNC]` and `[PUSH_SNAPSHOT]`: see
  [gate-catalog.md](gate-catalog.md).
