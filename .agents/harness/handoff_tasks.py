"""Task checks: the implementation checklist and its completion.

Each task is ``- [ ] X.Y [type] description`` under a numbered section and
cites concrete repository paths: tests under a configured test root that
name the scenarios they prove, the exact validation command, and real
capabilities for prerequisites. Once work is applied, every task must be
done and every path a completed task cites must exist, or no longer exist
when the task deletes it.
"""

from __future__ import annotations

import re
import subprocess

from harness import handoff_config
from harness.handoff_documents import (
    ChangeDocs,
    Finding,
    Requirement,
    Task,
    cited_paths,
    finding,
    parse_requirements,
    parse_tasks,
    validation_command,
)

BARE_FILENAME_RE = re.compile(
    r'^[\w-]+\.(?:py|md|toml|ya?ml|json|sh|cfg|ini|txt)$'
)
DELETION_ACTION_RE = re.compile(
    r'^(?:(?:in\s+[^,\n]+,\s*)?(?:first\s+)?)(?:delete|remove|drop|retire|excluir|remover|apagar)\b',
    re.I,
)


def _path_is_concrete(path: str) -> bool:
    return bool(
        path
        and not any(token in path for token in ('*', '...', '<', '>'))
        and not path.endswith('/')
    )


def _task_findings(
    docs: ChangeDocs,
    task: Task,
    groups: set[int],
    requirements: list[Requirement],
) -> list[Finding]:
    location = f'tasks.md:{task.line}'
    findings: list[Finding] = []
    paths = cited_paths(task.body)
    if task.group not in groups:
        findings.append(
            finding(
                docs,
                location,
                'task-orphan-group',
                f'Task {task.task_id} has no matching numbered section.',
            )
        )
    inline_targets = re.findall(r'`([^`]*)`', task.body)
    if any(
        BARE_FILENAME_RE.fullmatch(item.strip()) for item in inline_targets
    ):
        findings.append(
            finding(
                docs,
                location,
                'task-bare-filename',
                f'Task {task.task_id} cites a bare filename instead of a repository path.',
            )
        )
    if any(not _path_is_concrete(path) for path in paths):
        findings.append(
            finding(
                docs,
                location,
                'task-non-concrete-path',
                f'Task {task.task_id} contains a glob or non-concrete path.',
            )
        )
    if task.kind == 'implementation' and not paths:
        findings.append(
            finding(
                docs,
                location,
                'implementation-no-path',
                f'Task {task.task_id} needs a concrete repository path.',
            )
        )
    elif task.kind == 'test':
        if not any(
            any(path.startswith(root) for root in handoff_config.TEST_ROOTS)
            for path in paths
        ):
            findings.append(
                finding(
                    docs,
                    location,
                    'test-no-path',
                    f'Task {task.task_id} needs a concrete path under a configured test root.',
                )
            )
        scenario_names = [
            scenario.name for req in requirements for scenario in req.scenarios
        ]
        if not any(name in task.body for name in scenario_names):
            findings.append(
                finding(
                    docs,
                    location,
                    'test-no-scenario',
                    f'Task {task.task_id} must name the scenario(s) it proves.',
                )
            )
    elif task.kind == 'validation':
        command = validation_command(docs)
        expected = f'`{command}`'
        if not command or expected not in task.body:
            findings.append(
                finding(
                    docs,
                    location,
                    'validation-command',
                    f'Task {task.task_id} must contain exact command {expected}.',
                )
            )
    elif task.kind == 'prerequisite':
        capabilities = {
            path.parent.name for path in docs.root.glob('specs/*/spec.md')
        }
        capabilities |= {
            path.name
            for path in (handoff_config.REPO_ROOT / 'openspec' / 'specs').glob(
                '*'
            )
            if path.is_dir()
        }
        if not any(f'`{name}`' in task.body for name in capabilities):
            findings.append(
                finding(
                    docs,
                    location,
                    'prerequisite-unresolved',
                    f'Task {task.task_id} must cite a real capability.',
                )
            )
    return findings


def check_tasks(docs: ChangeDocs) -> list[Finding]:
    if not docs.tasks.strip():
        return [
            finding(
                docs,
                'tasks.md',
                'artifact-missing',
                'tasks.md is missing or empty.',
            )
        ]
    tasks, groups = parse_tasks(docs.tasks)
    if not tasks:
        return [
            finding(
                docs,
                'tasks.md',
                'tasks-empty',
                'Tasks must use "- [ ] X.Y [type] description".',
            )
        ]
    requirements = parse_requirements(docs)
    findings = [
        item
        for task in tasks
        for item in _task_findings(docs, task, set(groups), requirements)
    ]
    kinds = {task.kind for task in tasks}
    if 'implementation' not in kinds:
        findings.append(
            finding(
                docs,
                'tasks.md',
                'implementation-missing',
                'At least one [implementation] task is required.',
            )
        )
    if 'test' not in kinds:
        findings.append(
            finding(
                docs,
                'tasks.md',
                'tests-missing',
                'At least one [test] task is required.',
            )
        )
    if 'validation' not in kinds:
        findings.append(
            finding(
                docs,
                'tasks.md',
                'validation-missing',
                'A [validation] task is required.',
            )
        )
    return findings


def check_all_tasks_done(docs: ChangeDocs) -> list[Finding]:
    tasks, _ = parse_tasks(docs.tasks)
    return [
        finding(
            docs,
            f'tasks.md:{task.line}',
            'task-incomplete',
            f'Task {task.task_id} is still open.',
        )
        for task in tasks
        if not task.done
    ]


def _path_in_git(path: str) -> bool:
    """Check if a path ever existed in Git repository history."""
    result = subprocess.run(
        ['git', 'log', '-1', '--format=%H', '--', path],
        cwd=handoff_config.REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0 and bool(result.stdout.strip())


def _is_illustrative_path(body: str, path: str) -> bool:
    """Check if a path in task body is cited as a template/illustrative example."""
    if '/example-' in path or '/example/' in path:
        return True
    body_lower = body.lower()
    for prefix in ('such as', 'for example', 'e.g.'):
        if prefix in body_lower:
            idx = body_lower.find(prefix)
            if path in body[idx:]:
                return True
    return False


def check_completed_paths_exist(docs: ChangeDocs) -> list[Finding]:
    findings: list[Finding] = []
    tasks, _ = parse_tasks(docs.tasks)
    for task in tasks:
        if not task.done or task.kind not in {'implementation', 'test'}:
            continue
        paths = cited_paths(task.body)
        deleting = task.kind == 'implementation' and bool(
            DELETION_ACTION_RE.search(task.body.strip())
        )
        if deleting and len(paths) != 1:
            findings.append(
                finding(
                    docs,
                    f'tasks.md:{task.line}',
                    'ambiguous-deletion',
                    f'Deletion task {task.task_id} must cite exactly one concrete path.',
                )
            )
            continue
        for path in paths:
            exists = (
                handoff_config.REPO_ROOT / path
            ).exists() or _path_in_git(path)
            if deleting and (handoff_config.REPO_ROOT / path).exists():
                findings.append(
                    finding(
                        docs,
                        f'tasks.md:{task.line}',
                        'deletion-incomplete',
                        f'Task {task.task_id} says {path} was deleted, but it still exists.',
                    )
                )
            elif not deleting and not exists:
                if _is_illustrative_path(task.body, path):
                    continue
                findings.append(
                    finding(
                        docs,
                        f'tasks.md:{task.line}',
                        'phantom-completion',
                        f'Task {task.task_id} is complete but {path} does not exist.',
                    )
                )
    return findings
