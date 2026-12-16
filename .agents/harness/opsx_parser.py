"""Command-line contract of ``opsx``: subcommands, options and help text.

``--json`` is accepted before or after the subcommand; the subcommand copy
uses ``argparse.SUPPRESS`` so its default never overrides the value parsed
by the main parser.
"""

from __future__ import annotations

import argparse


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='opsx', description='Workflow OPSX repo-native.'
    )
    parser.add_argument('--json', action='store_true')
    # `--json` tambem depois do subcomando: SUPPRESS evita que o default do
    # subparser sobrescreva o valor vindo do parser principal.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        '--json', action='store_true', default=argparse.SUPPRESS
    )
    sub = parser.add_subparsers(dest='command', required=True)

    sub.add_parser('list', help='changes ativas', parents=[common])
    status = sub.add_parser(
        'status', help='estado dos artefatos', parents=[common]
    )
    status.add_argument('--change', required=True)
    preflight = sub.add_parser(
        'preflight',
        help='validacao de provenance e ownership',
        parents=[common],
    )
    preflight.add_argument('--change', required=True)

    fingerprint = sub.add_parser(
        'fingerprint',
        help='fingerprint do estado atual para evidencia semantica',
        parents=[common],
    )
    fingerprint.add_argument('--change', required=True)

    instructions = sub.add_parser(
        'instructions', help='instrucao autoral', parents=[common]
    )
    instructions.add_argument('artifact')
    instructions.add_argument('--change', required=True)

    new = sub.add_parser('new', help='scaffold de change', parents=[common])
    new.add_argument('kind', choices=['change'])
    new.add_argument('name')
    new.add_argument('--decision-source-type')
    new.add_argument('--decision-source-path')
    new.add_argument('--decision-source-sha256')
    new.add_argument('--confirmed-on')
    new.add_argument('--decision-id', action='append', default=[])
    new.add_argument('--depends-on', action='append', default=[])

    validate = sub.add_parser(
        'validate', help='formato das specs', parents=[common]
    )
    validate.add_argument('--specs', action='store_true')
    validate.add_argument('--strict', action='store_true')
    return parser
