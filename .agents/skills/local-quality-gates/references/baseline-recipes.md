# Finding Baselines for Legacy Projects

> Summary: Freeze the identity of existing findings so a fixed old error cannot
> hide a new one with the same total count.

## 1. The Baseline / Ratchet Principle

In legacy repositories, full validation may find historical lint or type
errors. Keep those findings reviewable without authorizing new ones.

The baseline strategy enforces two complementary rules:

1. **Historical debt is identified**: Record stable fingerprints, such as
   path, rule code and normalized message or a tool-provided finding ID.
   Preserve enough context to distinguish two findings in the same file.
2. **New findings fail**: Compare finding sets and fail when
   `current - baseline` is nonempty. A count cap alone is insufficient:
   `{A, B}` becoming `{B, C}` keeps the count at two but introduces `C`.
3. **Baseline edits are reviewed**: Reject added fingerprints during ordinary
   changes. Remove a fingerprint when its finding is fixed; add one only by
   an explicit debt-policy change with evidence.

## 2. Tool-Specific Baseline Recipes

### 2.1 Mypy / Python Typing Baseline

- Prefer a pinned baseline tool that records error signatures and compares
  them to the current mypy output. Verify that a new finding fails even when
  another finding was removed in the same run.
- If the project cannot compare findings by identity, mark the result as
  partial coverage. Checking changed files may help, but cross-file typing
  errors can appear outside those paths; it is not a zero-regression proof.

### 2.2 ESLint Baseline

- Use a pinned ESLint baseline mechanism or normalize machine-readable
  findings to stable per-finding IDs. Run read-only lint in the gate; do not
  use `--fix` or shell command substitution to approximate a baseline.

### 2.3 Gitleaks / Secret Scanning Baseline

- Use tool-supported finding fingerprints only for reviewed false positives.
  Keep scanner output redacted; do not print or copy detected secret values
  into a report or baseline.

### 2.4 File Size / Max Lines Baseline

- Use `check-max-lines.py --write-baseline` only during initial adoption, then
  review the generated `.max-lines-baseline.json`. Each entry records the
  existing file's exact line-count cap; any growth beyond it fails the gate.
  Remove entries when files return below their fixed role limit.

### 2.5 Ruff and Structural Lint Baseline

Ruff has no identity baseline, and its shortcuts defeat the gate:
`--add-noqa` writes suppression comments that `check_diff_sanity.py` rejects,
and a `per-file-ignores` entry hides every new finding of that rule in the
file. Compare identities from Ruff's JSON instead:

1. Run `ruff check --ignore-noqa --output-format json --exit-zero <scope>`
   read-only, without `--fix`.
2. Identify each finding by repository-relative path, rule code, qualified
   name of the innermost function or class that encloses the reported row
   (from Python's `ast`; `<module>` outside one), and the message with its
   numbers removed. Count repeated identities.
3. Fail when an identity occurs more often than the baseline records. A fixed
   finding leaves a stale entry that also fails until it is removed, so the
   baseline only shrinks.

Neither the message nor the row identifies a structural finding by itself.
`C901` names the routine, but `PLR0915` reports `Too many statements (55 > 50)`
and `PLR1702` `Too many nested blocks (6 > 4)`, with no routine name and with a
measured value that changes on every edit; `PLR1702` reports the row of the
block where the deep nesting starts, not of the `def`.

### 2.6 Clippy and golangci-lint

Neither keeps an identity baseline. golangci-lint `new-from-merge-base` limits
reports to changed lines, which is partial coverage, not identity. Normalize
their JSON output with the identity rule of section 2.5, or report partial
coverage.

## 3. Ratchet Workflow

1. When cleaning up a file, remove resolved finding IDs from the baseline.
2. Exercise a replacement test: one old finding disappears and a different
   finding appears; the gate must fail even though the total is unchanged.
3. Protect the baseline file from silent expansion by the same gate or a
   separate review policy.
