"""Validate caller-owned COTAHIST catalogs through the extraction preflight."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from globaldatafinance.brazil.b3_data.historical_quotes.catalog import (
    resolve_cotahist_sources,
)
from globaldatafinance.brazil.b3_data.historical_quotes.errors import (
    CotahistCatalogError,
)


def validate_cotahist_catalog(
    directory: str | Path,
    *,
    expected_years: Iterable[int] | None = None,
) -> dict[int, list[Path]]:
    """Validate a catalog using the same full preflight as extraction.

    Unrelated years are ignored when ``expected_years`` is supplied. Every
    discovered year is validated when no range is supplied.
    """
    result = resolve_cotahist_sources(
        directory, expected_years=expected_years, all_markets=True
    )
    if result.missing_years:
        raise CotahistCatalogError(
            f'COTAHIST catalog is missing years: {list(result.missing_years)}'
        )
    return {source.year: [source.path] for source in result.sources}
