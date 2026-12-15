---
name: Setup Quality Gates
description: Set up blocking pre-commit, commit-msg and pre-push hooks with the full local-quality-gates profile and verified evidence
category: Workflow
tags: [workflow, quality, pre-commit, pre-push, hooks]
---

# Setup Quality Gates Workflow (`/setup-quality-gates`)

Apply the complete standard profile of the `local-quality-gates` skill to the
target repository. Invoking this workflow selects every control of the profile
as a blocking requirement, including the strict structural lint profile, so do
not ask which gates the user wants. The profile holds every rule of this run;
this workflow only launches it, and a request for the full standard profile
without the command produces the same result.

## Read first

1. `.agents/skills/local-quality-gates/SKILL.md`
2. `.agents/skills/local-quality-gates/references/standard-profile.md`: the
   rules of this run, cited below by section number.
3. `.agents/skills/local-quality-gates/references/full-setup.md`: Passos
   (steps) 1 to 5 of the full setup.

Open the other files under `.agents/skills/local-quality-gates/references/`
when a step points to them.

## Instructions

1. Resume first. When the progress file of profile section 9 exists, read it,
   report the state and continue from the open controls; otherwise create it
   as that section describes.
2. Inspect the repository (Passo 1). Use its policies, toolchain and existing
   runner.
3. Build the canonical matrix of Passo 2 with every slot below per stack, one
   row per `[LINTER]` dimension and one per `[DEAD_CODE]` capability. Mark a
   slot `N/A` only under the condition of profile section 2 and cite the fact.
4. Present the installation plan once (profile section 4) and continue with
   the controls that do not depend on it.
5. Configure and install `pre-commit`, `commit-msg` and `pre-push` with the
   project's runner (Passos 3 and 4). Verify the effective hook paths, the
   installed contents and any legacy hooks.
6. Prove each `ENABLED` control in an isolated local clone (profile section
   5), never in a `git worktree`. Record pre-existing findings in an identity
   baseline (profile section 8).
7. End with the closure report of profile section 7: `COMPLETE` only when
   every control is `ENABLED`, `DELEGATED`, `N/A` or waived by the user;
   otherwise `INCOMPLETE`, with the decision each open control needs.

## Slots

The stage of each slot is its starting point (profile section 2).

- **pre-commit:** `[HYGIENE]`, `[HARNESS_SYNC]`, `[LOCKFILE]`, `[FORMATTER]`,
  `[LINTER]`, `[SYNTAX]`, `[TYPE_CHECK]`, `[SECRETS]`, `[SAST]`,
  `[CI_SECURITY]`, `[DIFF_SANITY]`, `[TEST_INTEGRITY]`, `[FILE_LINES]`,
  `[CIRCULAR_DEPENDENCIES]`, `[DOCS]`, `[TESTS_FAST]`
- **commit-msg:** `[COMMIT_MSG]`
- **pre-push:** `[PUSH_SNAPSHOT]`, `[SECRETS_HISTORY]`, `[DEAD_CODE]`,
  `[TESTS_FULL]`, `[COVERAGE]`, `[DEPENDENCY_AUDIT]`

## Guardrails

- Only the user waives a control. Never downgrade a control to `N/A`,
  `MANUAL` or `UNSUPPORTED` to finish.
- Never loosen a linter, a threshold or a floor to pass a gate; the lint
  policy snapshot makes such a change visible (profile section 2).
- Hooks use read-only dependency checks and never check for outdated packages.
- Automatic fixes in hooks stay limited to whitespace, formatting and import
  order. Never rename symbols, rewrite comments or weaken assertions to pass a
  gate; correct inaccurate text only in files the setup creates or changes.
- Fix only the violations the setup introduces or the user chooses; every
  pre-existing finding goes to the identity baseline.
- Make tool and infrastructure errors block, and state the reason of every
  `SKIP`.
- Never seed a violation in the user's working tree or push test commits to a
  real remote.
- Commit or push the setup changes in the user's checkout only with explicit
  authorization.
