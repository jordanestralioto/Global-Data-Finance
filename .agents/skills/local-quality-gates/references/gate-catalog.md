# Conceptual Gate Catalog and Tool Mapping

> Summary: Map candidate quality gates to project-native tools. Select slots
> from the project's contract, then record their stage, snapshot and coverage.
> The [standard profile](standard-profile.md) selects every slot at once.

## Contents

- [1. Quality Gate Slot Matrix](#1-quality-gate-slot-matrix)
- [2. Structural `[LINTER]` Profile](#2-structural-linter-profile)
- [3. Configuration & Structured Data Validations](#3-configuration--structured-data-validations)
- [4. Test and Dependency Audit Placement](#4-test-and-dependency-audit-placement)
- [5. Tool Selection Rules](#5-tool-selection-rules)
- [6. Hook Runner Pins and Snapshots](#6-hook-runner-pins-and-snapshots)
- [7. Security, Commit and Push Gates](#7-security-commit-and-push-gates)

## 1. Quality Gate Slot Matrix

| Slot                          | Purpose                                                                                       | Python                                                               | JS / TS                                                                       | Go / Rust                                                                                              |
| :---------------------------- | :-------------------------------------------------------------------------------------------- | :------------------------------------------------------------------- | :---------------------------------------------------------------------------- | :----------------------------------------------------------------------------------------------------- |
| **`[HYGIENE]`**               | Whitespace, EOF, merge markers, large files, and structured-data syntax (section 3)           | `pre-commit-hooks`                                                   | `pre-commit-hooks` / `lint-staged`                                            | `git diff --check`                                                                                     |
| **`[FILE_LINES]`**            | Line caps for eligible tracked production, test, and documentation files                      | `tools/check-max-lines` when selected                                | `tools/check-max-lines` when selected                                         | `tools/check-max-lines` when selected                                                                  |
| **`[SYNTAX]`**                | Fast parse/compilation check                                                                  | `python -m py_compile`                                               | `tsc --noEmit`                                                                | `go vet` / `cargo check`                                                                               |
| **`[FORMATTER]`**             | Deterministic code formatting (auto-fix)                                                      | `ruff format`                                                        | `prettier --write` / `biome format`                                           | `gofmt -w` / `cargo fmt`                                                                               |
| **`[LINTER]`**                | Code quality plus structural complexity, nesting, flow, error handling, and routine scope     | `ruff check` or configured equivalent                                | `eslint` / `biome lint` or configured equivalent                              | `golangci-lint` / `cargo clippy` or configured equivalent                                              |
| **`[DEAD_CODE]`**             | Assess unused code and obsolete compatibility per capability                                  | Native local lint; Vulture candidates                                | Knip with explicit entries/workspaces and analysis modes                      | Configured Staticcheck/U1000; compiler unused-code diagnostics                                         |
| **`[TYPE_CHECK]`**            | Static typing validation                                                                      | `mypy` / `pyright`                                                   | `tsc --noEmit`                                                                | Built-in                                                                                               |
| **`[CIRCULAR_DEPENDENCIES]`** | Detect import cycles when the project requires an acyclic graph; identify historical findings | `import-linter` / `pycycle`                                          | `madge --circular` / `dependency-cruiser`                                     | Go compiler / configured architecture check                                                            |
| **`[SECRETS]`**               | Prevent committing credentials/keys                                                           | Official Gitleaks hook / `gitleaks git --pre-commit --staged`        | Official Gitleaks hook / `gitleaks git --pre-commit --staged`                 | Official Gitleaks hook / `gitleaks git --pre-commit --staged`                                          |
| **`[SECRETS_HISTORY]`**       | Scan the pushed history, including commits that skipped the staged scan                       | Gitleaks history scan in pre-push (section 7)                        | Gitleaks history scan in pre-push (section 7)                                 | Gitleaks history scan in pre-push (section 7)                                                          |
| **`[SAST]`**                  | Fast static security analysis of first-party code with pinned rules                           | `bandit` / Ruff `S` rules / `semgrep` with local rules               | `eslint-plugin-security` / `semgrep` with local rules                         | Go: `gosec`; Rust: `semgrep` with local rules or `MANUAL`                                              |
| **`[CI_SECURITY]`**           | Lint and audit GitHub Actions workflows when `.github/workflows/` exists                      | `actionlint` and `zizmor --offline`                                  | `actionlint` and `zizmor --offline`                                           | `actionlint` and `zizmor --offline`                                                                    |
| **`[DIFF_SANITY]`**           | Detect debuggers, stubs, unverified bypasses                                                  | `check_diff_sanity.py`                                               | `check_diff_sanity.py`                                                        | Native debug and stub lints; `check_diff_sanity.py` for Rust lint attributes and operational bypasses  |
| **`[LOCKFILE]`**              | Deterministic manifest/lockfile validation; never automatic dependency updates                | `uv lock --check` / `poetry check --lock` / `check_lockfile_sync.py` | `check_lockfile_sync.py` plus a project-native immutable check when available | `cargo check --locked` / `check_lockfile_sync.py`; Go may configure `go mod tidy -diff` when supported |
| **`[TEST_INTEGRITY]`**        | Prevent test deletions, focused tests, skips, assertion loss, and hollow verification         | `check_test_integrity.py` plus native test lint                      | `check_test_integrity.py` plus native test lint                               | Native test lint or review; `check_test_integrity.py` lacks Go and Rust patterns                       |
| **`[TESTS_FAST]`**            | Run a bounded fast suite with declared coverage                                               | Project's fast pytest tier                                           | Project's fast test script                                                    | Project's fast package tests                                                                           |
| **`[TESTS_FULL]`**            | Run the complete practical local suite for the push snapshot                                  | Project's full pytest tier                                           | Project's full test script                                                    | Project's full package tests                                                                           |
| **`[COVERAGE]`**              | Enforce a coverage floor on the full suite; never lower it to pass                            | `coverage report --fail-under` / `pytest --cov-fail-under`           | Vitest `coverage.thresholds` / Jest `coverageThreshold`                       | Go: `-coverprofile` total against a floor; Rust: `cargo llvm-cov --fail-under-lines`                   |
| **`[DEPENDENCY_AUDIT]`**      | Scan resolved dependencies for known advisories without updating them                         | Project's pinned read-only scanner                                   | Project's pinned read-only scanner                                            | Project's pinned read-only scanner                                                                     |
| **`[DOCS]`**                  | Markdown structure and spelling, excluding generated projections                              | `mdformat --check` / `markdownlint-cli2`; `codespell`                | `markdownlint-cli2` / `prettier --check`; `codespell` / `cspell`              | `markdownlint-cli2` / `mdformat --check`; `codespell`                                                  |
| **`[COMMIT_MSG]`**            | Validate the message in the `commit-msg` stage against the project convention                 | `gitlint` / `commitizen` / `tools/validate-commit-msg` when selected | `commitlint --edit` / `tools/validate-commit-msg` when selected               | `commitlint` / `gitlint` / `tools/validate-commit-msg` when selected                                   |
| **`[HARNESS_SYNC]`**          | Fail on harness projection drift in a consumer with `.agents/harness.json`                    | `harness-sync --check`; `harness-validate` when a request exists     | `harness-sync --check`; `harness-validate` when a request exists              | `harness-sync --check`; `harness-validate` when a request exists                                       |
| **`[PUSH_SNAPSHOT]`**         | Fail a push whose working tree differs from the pushed commit                                 | Runner-specific snapshot check in pre-push (section 7)               | Runner-specific snapshot check in pre-push (section 7)                        | Runner-specific snapshot check in pre-push (section 7)                                                 |

The Python helpers block only the patterns that
[agent-anti-patterns.md](agent-anti-patterns.md) says they block. Other traps,
such as `as any` or `pdb.set_trace()`, need native lint.

## 2. Structural `[LINTER]` Profile

When the project selects a strict structural profile, classify each dimension.
The numbers below are candidate limits, not universal defaults: the
[standard profile](standard-profile.md#lint-estrutural-estrito) adopts them
where the project sets no limit, and any other setup adopts them only with the
project's agreement. Apply agreed limits to new or changed routines;
historical findings need an identity-based baseline that cannot authorize a
new finding.

| Dimension             | Candidate blocking limit                                            | Review signal                              | Interpretation                                                                                              |
| :-------------------- | :------------------------------------------------------------------ | :----------------------------------------- | :---------------------------------------------------------------------------------------------------------- |
| Cyclomatic complexity | Maximum `15`                                                        | Greater than `10`                          | Record as cyclomatic complexity, not as a literal count of runtime paths.                                   |
| Cognitive complexity  | Maximum `15` when supported                                         | Greater than `10`                          | Keep separate from cyclomatic complexity; do not silently substitute one metric for the other.              |
| Nesting depth         | Maximum `4`                                                         | Greater than `3`                           | Use the analyzer's syntactic nesting semantics for conditions, loops, and handlers.                         |
| Flow simplification   | Reject redundant branches after terminal statements when supported  | Review avoidable nesting                   | Prefer guard clauses when they clarify the main path; never enforce a blanket single-exit rule.             |
| Error handling        | Reject empty or silent handlers and broad catches in ordinary logic | Review handler scope and preserved context | A boundary catch is valid only when narrow, actionable, and cause-preserving.                               |
| Routine scope         | Maximum `50` executable statements                                  | Greater than `30`                          | Lines are not statements. More than five positional parameters is a review signal, not a universal failure. |

Classify every dimension in the gap analysis:

- `ENABLED`: a native deterministic rule is configured with metric, threshold,
  and scope.
- `DELEGATED`: another existing gate proves the same property deterministically.
- `MANUAL`: no adequate automatic rule exists and an explicit review control
  remains.
- `UNSUPPORTED`: the stack cannot provide the requested deterministic check.

Only `ENABLED` and `DELEGATED` satisfy a complete blocking profile. When the
user requested blocking enforcement, `UNSUPPORTED` leaves that gate incomplete;
do not add an unrequested dependency or claim a false `PASS`. `MANUAL` must be
reported as partial coverage with residual risk.

Structural checks require parser-aware analysis. `check_diff_sanity.py` remains
a staged-text gate and must not be extended with regexes that pretend to count
nesting, statements, or complexity.

Assertion vacuum and tautological assertions belong to `[TEST_INTEGRITY]`.
Use native test lint when available and otherwise require review through the
`testing-patterns` skill when it is installed. Without it, the review checks
that each assertion proves an observable result, not a tautology or the mock
setup, and the report names what was left unreviewed. `check_test_integrity.py`
does not prove assertion meaning across every framework.

### Lint policy snapshot

A structural limit is only as strong as the configuration that sets it.
Raising a threshold, disabling or deselecting a rule, adding a per-file ignore
or excluding a path lets every lint gate pass without touching the code, and
no diff scanner sees it. Freeze the effective policy instead:

1. Print the effective policy with the linter itself, for example
   `ruff check --show-settings <anchor file>` or
   `eslint --print-config <anchor file>`, and commit that output as the
   snapshot during adoption.
2. A read-only `[LINTER]` hook prints the policy again and fails when it
   differs from the snapshot. `check_lint_policy.py` does this and replaces
   the repository's absolute path with `<root>`. Without Python, compare the
   output with `diff -u` and map a failure of the print command to `ERROR`.
3. A deliberate policy change updates the snapshot in the same commit, so the
   diff shows each changed rule and threshold. Loosening needs the user's
   explicit approval and appears in the closure report. Never refresh the
   snapshot to make a gate pass.
4. A linter upgrade that changes the printed policy also fails the gate;
   refresh the snapshot in the reviewed upgrade commit.
5. A local gate cannot stop an author who edits both the configuration and
   the snapshot. Report whether a protected remote review covers both.

Confirm through the same output that every selected rule is active: Ruff
accepts a preview rule selected without preview, warns that the selection has
no effect, and passes.

## 3. Configuration & Structured Data Validations

- **YAML**: `check-yaml` or `yamllint`
- **JSON**: `check-json` or `jq . <file>`
- **TOML**: `check-toml` or `taplo check`
- **Docker**: `hadolint`
- **Shell**: `shellcheck`, `bash -n`

## 4. Test and Dependency Audit Placement

1. Select `[TESTS_FAST]` for pre-commit only after measuring its cost. Name the
   fast tier or affected package selection and its coverage boundary. A changed
   file selector must account for shared modules and configuration changes;
   otherwise broaden the fast tier or report partial coverage. Test-integrity
   scanning does not execute tests.
2. Select `[TESTS_FULL]` for pre-push when the local suite is practical. Run
   the full selected tier, including slower tests the project assigns locally,
   even when no test file changed. If cost or infrastructure requires CI,
   mark that coverage `DELEGATED`; a fast or affected subset is not full-suite
   evidence. Identify the pushed commit/ref snapshot or label a working-tree
   run honestly when those contents differ.
3. Keep `[DEPENDENCY_AUDIT]` separate from lockfile coherence and update jobs.
   Use a pinned, read-only scanner against the resolved graph: prefer the
   authoritative lockfile when supported, or verify that an audited installed
   environment matches it. Record transitive and development dependency scope,
   advisory source, severity policy and justified, reviewed exceptions.
4. Place the audit in pre-push when its measured cost and network needs fit;
   otherwise delegate it to a protected remote gate. Record a vulnerability as
   a failure under the project policy. A missing scanner, stale data or service
   outage is not a clean audit; an advisory outcome requires an explicit
   repository contract and visible evidence. Never invoke `fix`, `update`,
   `upgrade` or an installer from the audit hook. Rerun the audit after a
   deliberate dependency update. If requested blocking coverage has no suitable
   scanner, report `UNSUPPORTED`; do not import this repository's audit wrapper
   or require another language runtime in a consumer.
5. Select `[COVERAGE]` with the full suite in pre-push. Derive the floor from
   a measured run and the project's policy. Never lower a floor to make a
   change pass; lowering it is a reviewed change of its own. Instrumentation
   can double the suite's run time, so measure before moving it earlier. A
   floor does not prove that tests assert behavior.

## 5. Tool Selection Rules

Assess `[DEAD_CODE]` in full setups, audits, or requests concerning unused code.
Targeted maintenance of another hook may leave it outside scope while preserving
existing gates. Apply the per-capability statuses, snapshot contract, selection
procedure, findings policy, and report in [dead-code-policy.md](dead-code-policy.md).
A generic linter is not full coverage.

01. **Prefer project-native tools**: If the repository configures a tool via `pyproject.toml` or `package.json`, execute it via the project's package manager (`uv run`, `pnpm exec`).
02. **Use the published line gate when its policy fits**: In a consumer of the
    installed harness, add
    `"check-max-lines"` to `components.tools` in `.agents/harness.json`, then
    run `harness-sync`. The catalog component is `tools/check-max-lines`.
    Invoke `python .agents/scripts/check-max-lines.py` with Python 3.13+.
    It checks eligible Git-tracked working-tree files with fixed caps of 400
    production, 1000 test, and 500 documentation lines. Confirm that its file
    classification and hard-coded exclusions fit the project: those exclusions
    take precedence over `.max-lines.toml` rules. That policy classifies extra
    paths; `.max-lines-baseline.json` caps existing debt without allowing growth.
    A normal run is read-only and returns 0 for pass, 1 for violations, or 2 for
    discovery/policy errors. The CLI checks the whole repository even when the
    hook passes no filenames. A pre-commit runner may isolate unstaged changes;
    verify this before calling its result staged coverage. Do not substitute
    `check-added-large-files` or routine-statement rules for this gate.
03. **Circular dependency requirement**: When the project requires an acyclic
    graph, configure `[CIRCULAR_DEPENDENCIES]` with its compiler or graph checker.
    If no deterministic command exists, report `UNSUPPORTED` and do not claim
    that requested blocking coverage is installed.
04. **Measure, do not impose a universal speed budget**: Choose each hook's scope
    and stage from the repository's actual cost and workflow. Keep a check in
    pre-commit when its safety value justifies the observed latency; move it to
    pre-push or CI when it harms the workflow or encourages contributors to
    bypass the hooks.
05. **Separate dependency lifecycle operations**: `[LOCKFILE]` may validate
    existing state only. Environment synchronization and dependency updates
    belong to explicit setup or reviewed maintenance changes, not to a default
    pre-commit hook. Commands such as `uv sync --locked`, `npm ci`, `pnpm install`, `cargo update`, and `poetry update` must not be inferred as hooks.
06. **Fallback without invention**: If a stack has no deterministic native
    lockfile check, require staged manifest/lockfile parity through
    `check_lockfile_sync.py` and document the limitation. Do not replace the
    missing check with a mutating install, resolver, updater, or sync command.
    Treat `go mod verify` as module-cache integrity auditing, not as a
    substitute for manifest/lockfile coherence.
07. **Structural coverage must be explicit**: For a selected structural profile,
    inspect each dimension and record its metric, threshold, scope, and status.
    Tool names and limits here are examples, not mandatory dependencies.
08. **Bound structural fixes**: Prefer read-only diagnostics. If the project's
    explicit contract permits a tool's safe fixes for flow or return rules,
    require review before staging. Never enable unsafe fixes or automatic
    business-logic rewrites in a commit hook.
09. **Re-check the whole scope on configuration changes**: A lint or format
    hook that receives only staged files misses the files that a configuration
    or tool-version change invalidates. Add a read-only run of the same tool
    over its whole scope, triggered by its configuration files and lockfile.
10. **Make inline suppressions inert when the tool allows it**:
    `ruff check --ignore-noqa` evaluates every selected rule despite inline
    and file-level exemptions, and `eslint --no-inline-config` ignores inline
    disables. Ruff `PGH004` and `RUF100` reject only blanket and unused
    suppressions; a rule-specific file-level exemption passes both.

## 6. Hook Runner Pins and Snapshots

### Remote hook pins

`rev` names the commit of the selected release. For an annotated tag,
`git rev-parse <tag>` and `pre-commit autoupdate --freeze` return the SHA of
the tag object, not of its commit. Peel the tag with
`git rev-parse '<tag>^{commit}'` in a clone, or ask the remote:

```bash
git ls-remote <repo> 'refs/tags/<tag>' 'refs/tags/<tag>^{}'
```

The `^{}` line holds the commit of an annotated tag. A lightweight tag has no
such line; its own ref already names the commit. Compare every pin with the
upstream commit before declaring the configuration ready.

### What the pre-commit runner inspects

Verified with pre-commit 4.6; confirm each point for the pinned runner.

- **Commit:** the runner stashes unstaged changes to tracked files, so hooks
  read the index for those files. Untracked files stay on disk. A
  whole-repository gate that reads the disk, such as a documentation contract,
  an import graph or test discovery, can pass because of an untracked file the
  commit lacks. Classify that coverage as partial (working tree) and close it
  with a pre-push run on a clean checkout of the pushed commit, or with CI.
- **Push without the root commit:** the runner stashes unstaged changes to
  tracked files and passes the files changed in the pushed range. Hooks read
  those files from the working tree and drop paths that are absent from it,
  so a ref other than the checked-out one is not inspected.
- **Push with the root commit:** the runner passes all files and does not
  stash; hooks inspect unstaged edits instead of the committed content.
- **New commits:** for a new remote branch, or when the old remote tip is
  missing locally, commits reachable from the local remote-tracking refs
  (`--remotes=<remote>`) count as already published. Stale refs can make a
  push run no hook at all; run `git fetch --prune` before pushing.
- **Several refs:** a push of several refs runs the hooks only for the first
  ref with new commits. Push one ref at a time, or add a gate that fails
  unless the working tree equals the pushed commit.
- **Installed hook:** `pre-commit install` moves an existing hook to
  `<hook>.legacy` and keeps running it. Verify the installed content and its
  version, including any `.legacy` script, not only that a hook exists.

## 7. Security, Commit and Push Gates

Each slot below still needs a pinned tool, a declared snapshot and a proven
`FAIL`. The templates carry a scaffold for each one.

- **`[SAST]`**: Run the stack's static security analyzer on first-party code
  with a pinned version and rules stored in the repository. A rule pack
  downloaded at run time changes without a commit, so keep it out of the
  hook. Ruff `S` rules port only part of Bandit; record which one runs.
- **`[CI_SECURITY]`**: When `.github/workflows/` exists, run `actionlint` and
  `zizmor --offline`. A GitHub token in the environment switches zizmor to
  online audits; `--offline` keeps the hook deterministic. Run online audits
  in CI when the project wants them. Another CI system needs its own linter
  or a `MANUAL` review.
- **`[SECRETS_HISTORY]`**: The staged scan never sees a commit created while
  the hooks were missing or skipped. At push, scan the history reachable from
  the pushed commit with the same pinned Gitleaks and its reviewed ignore
  file. A full-history scan also covers a new branch; measure it before
  narrowing the range.
- **`[PUSH_SNAPSHOT]`**: Fail the push when the working tree, untracked files
  included, differs from the pushed commit, and report `SKIP` outside a push.
  pre-commit runs hooks in file order and exposes the pushed commit in
  `PRE_COMMIT_TO_REF`: make this the first hook of the file, with
  `fail_fast: true`. Lefthook passes the pushed refs on standard input to only
  one command per hook, so only this gate reads it; `piped: true` with
  `priority: 1` runs it first and stops the remaining commands on failure.
- **`[COMMIT_MSG]`**: Validate the message file in the `commit-msg` stage and
  install that hook type. In a harness consumer, `tools/validate-commit-msg`
  projects `.agents/scripts/validate-commit-msg.sh`, which accepts a fixed
  list of Conventional Commits types; confirm that the list fits.
- **`[HARNESS_SYNC]`**: In a consumer with `.agents/harness.json`, run
  `harness-sync --check` without filenames and, when
  `.agents/validation/request.json` exists,
  `harness-validate --request .agents/validation/request.json --check-result`.
  A clean checkout runs `harness-sync` before these read-only checks.
- **`[DOCS]`**: Check Markdown structure with the project's formatter or
  `markdownlint-cli2`, and spelling with `codespell` or `cspell`; the slot
  needs both. Exclude every generated projection and mirror from both, and
  keep them read-only in hooks.
