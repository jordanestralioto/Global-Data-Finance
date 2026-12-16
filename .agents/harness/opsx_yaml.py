"""Reader of the YAML subset that ``openspec/config.yaml`` uses.

The harness takes no third-party runtime dependency, so the OPSX command
reads its authoring overlay with this reader instead of PyYAML. It covers
plain scalars, top-level ``|``, ``>`` and ``>-`` blocks and the ``rules`` map
of block lists; any other construction is ignored rather than silently
turned into wrong data.
"""

from __future__ import annotations

from typing import Any


def _dedent(lines: list[str]) -> list[str]:
    indents = [len(x) - len(x.lstrip()) for x in lines if x.strip()]
    width = min(indents) if indents else 0
    return [line[width:] if line.strip() else '' for line in lines]


def _fold(lines: list[str]) -> str:
    out: list[str] = []
    for line in _dedent(lines):
        if not line:
            out.append('\n')
        elif out and not out[-1].endswith('\n'):
            out[-1] = f'{out[-1]} {line}'
        else:
            out.append(line)
    return ''.join(out)


def _literal(lines: list[str]) -> str:
    body = '\n'.join(_dedent(lines)).rstrip('\n')
    return f'{body}\n' if body else ''


def _block(lines: list[str], style: str) -> str:
    if style.startswith('|'):
        return _literal(lines)
    folded = _fold(lines)
    return folded if style.endswith('-') else f'{folded}\n'


def _collect_block(
    lines: list[str], start: int, indent: int
) -> tuple[list[str], int]:
    body: list[str] = []
    index = start
    while index < len(lines):
        line = lines[index]
        if line.strip() and (len(line) - len(line.lstrip())) <= indent:
            break
        body.append(line)
        index += 1
    while body and not body[-1].strip():
        body.pop()
    return body, index


def _parse_rules(lines: list[str], start: int) -> tuple[dict[str, Any], int]:
    rules: dict[str, list[str]] = {}
    index = start
    current: str | None = None
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        indent = len(line) - len(line.lstrip())
        if stripped and indent == 0:
            break
        if not stripped or stripped.startswith('#'):
            index += 1
            continue
        if indent == 2 and stripped.endswith(':'):
            current = stripped[:-1]
            rules[current] = []
            index += 1
            continue
        if indent == 4 and stripped.startswith('-') and current is not None:
            style = stripped[1:].strip() or '>'
            body, index = _collect_block(lines, index + 1, 4)
            rules[current].append(_block(body, style))
            continue
        index += 1
    return {'rules': rules}, index


def parse_config_yaml(text: str) -> dict[str, Any]:
    """Le o subconjunto YAML que `openspec/config.yaml` usa.

    Cobre escalar simples, bloco `|`/`>`/`>-` no topo e o mapa `rules` com
    listas de blocos. Qualquer outra construcao e ignorada em vez de virar
    dado silenciosamente errado; o teste compara esta saida com PyYAML.
    """
    lines = text.splitlines()
    data: dict[str, Any] = {}
    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if not stripped or stripped.startswith('#') or line[:1].isspace():
            index += 1
            continue
        key, _, raw = stripped.partition(':')
        value = raw.strip()
        index += 1
        if key == 'rules' and not value:
            nested, index = _parse_rules(lines, index)
            data.update(nested)
        elif value.startswith(('|', '>')):
            body, index = _collect_block(lines, index, 0)
            data[key] = _block(body, value)
        elif value:
            data[key] = value
    return data
