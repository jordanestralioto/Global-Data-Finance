"""Portable max-lines gate behind ``scripts/check-max-lines.py``.

One dependency-free evaluation of Git-tracked files with role-based limits
(production 400, test 1000, documentation 500), a strict version-1
``.max-lines.toml`` policy, a non-growing ``.max-lines-baseline.json`` and
deterministic text or JSON reports. The package lives in the ``harness``
base directory, which every projection carries, so the one-file tool runs
from a consumer projection with a bare interpreter.
"""
