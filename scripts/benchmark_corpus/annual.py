"""Annual COTAHIST corpus discovery and typed expectations."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from scripts.benchmark_support.digests import directory_digest, logical_digest
from scripts.benchmark_support.models import ScenarioInput

ANNUAL_B3_YEARS = tuple(range(2000, 2027))


def annual_b3_assets() -> list[str]:
    """Return every supported asset class for the annual B3 benchmark."""
    from globaldatafinance.brazil.b3_data.historical_quotes.assets import (
        AvailableAssetsServiceB3,
    )

    return AvailableAssetsServiceB3.get_available_assets()


def b3_extraction_selection(
    source: ScenarioInput,
) -> tuple[int, int, list[str]]:
    """Return the year range and asset scope for a B3 benchmark scenario."""
    if source.scenario == 'b3_annual':
        return 2000, 2026, annual_b3_assets()
    if source.scenario == 'b3_multi_4x25k':
        return 2021, 2020 + source.source_count, ['ações']
    return 2024, 2024, ['ações']


def annual_corpus_available(path: Path | None) -> bool:
    """Require the complete 27-ZIP annual corpus before timing it."""
    if path is None or not path.is_dir():
        return False
    return len(_annual_b3_source_paths(path)) == len(ANNUAL_B3_YEARS)


def prepare_b3_annual_input(
    annual_path: Path | None,
    *,
    backend: str,
    processing_mode: str,
    source_count: int | None,
    worker_limit: int | None,
) -> ScenarioInput:
    """Locate the complete annual corpus under bounded worker settings."""
    if source_count is not None:
        raise ValueError(
            'source_count is not supported for b3_annual; it always '
            f'uses all {len(ANNUAL_B3_YEARS)} source files'
        )
    if worker_limit is not None and worker_limit < 1:
        raise ValueError(
            f'worker_limit must be at least 1, got {worker_limit}'
        )
    effective_sources = len(ANNUAL_B3_YEARS)
    effective_limit = (
        worker_limit
        if worker_limit is not None
        else min(effective_sources, os.cpu_count() or 1)
    )
    if annual_path is None or not annual_corpus_available(annual_path):
        return ScenarioInput(
            'b3_annual',
            None,
            0,
            '',
            executor_backend=backend,
            processing_mode=processing_mode,
            source_count=effective_sources,
            worker_limit=effective_limit,
        )
    return ScenarioInput(
        'b3_annual',
        annual_path,
        0,
        directory_digest(annual_path),
        expected_digest=expected_b3_annual_digest(annual_path),
        executor_backend=backend,
        processing_mode=processing_mode,
        source_count=effective_sources,
        worker_limit=effective_limit,
    )


def expected_b3_annual_digest(path: Path) -> str:
    """Build the full typed expectation from the annual source corpus."""
    sources = _annual_b3_source_paths(path)
    if len(sources) != len(ANNUAL_B3_YEARS):
        raise ValueError(
            f'B3 annual benchmark requires all {len(ANNUAL_B3_YEARS)} '
            'official ZIP files'
        )
    return logical_digest(annual_b3_rows(sources))


def _annual_b3_source_paths(path: Path) -> tuple[Path, ...]:
    """Return canonical annual ZIP paths in the same order as extraction."""
    paths_by_name = {
        item.name.casefold(): item for item in path.iterdir() if item.is_file()
    }
    return tuple(
        paths_by_name[f'cotahist_a{year}.zip']
        for year in ANNUAL_B3_YEARS
        if f'cotahist_a{year}.zip' in paths_by_name
    )


def annual_b3_rows(paths: tuple[Path, ...]) -> Iterator[dict[str, Any]]:
    """Independently decode every quotation with its exact source identity."""
    from scripts.cotahist_oracle.row_decoder import decode_quote
    from scripts.cotahist_oracle.source_reader import (
        inspect_source,
        iter_bounded_lines,
        split_line_terminator,
    )

    for path in paths:
        source = inspect_source(path)
        for line_number, raw_line in iter_bounded_lines(path, source.member):
            content, _terminator = split_line_terminator(raw_line)
            if content[:2] == b'01':
                yield decode_quote(
                    source.layout_record(content, line_number),
                    source_name=path.name,
                    member=source.member,
                    year=source.year,
                    line_number=line_number,
                    content_sha256=source.content_sha256,
                )
