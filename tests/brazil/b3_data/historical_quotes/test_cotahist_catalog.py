"""COTAHIST catalog validation contracts."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from globaldatafinance.brazil.b3_data.historical_quotes.catalog import (
    index_cotahist_catalog,
    resolve_cotahist_sources,
    select_cotahist_file,
)
from globaldatafinance.brazil.b3_data.historical_quotes.errors import (
    CotahistCatalogError,
)
from tests.support.builders import (
    build_cotahist_header,
    build_cotahist_record,
    build_cotahist_trailer,
    build_long_cotahist_line,
    write_cotahist_txt,
    write_cotahist_zip,
    write_zip,
)
from tests.support.cotahist_catalog import validate_cotahist_catalog

pytestmark = pytest.mark.integration


def _write_source(path: Path) -> None:
    """Create a fully valid annual source under the requested test basename."""
    year = int(path.stem[-4:])
    writer = (
        write_cotahist_zip
        if path.suffix.casefold() == '.zip'
        else write_cotahist_txt
    )
    source = writer(
        path.parent, year=year, records=[build_cotahist_record(year=year)]
    )
    if source != path:
        source.rename(path)


def _resolved_files(directory: Path, years: range) -> set[str]:
    """Return validated annual source paths selected by the active catalog."""
    resolution = resolve_cotahist_sources(directory, expected_years=years)
    return {str(source.path) for source in resolution.sources}


def test_manifest_index_defers_quote_validation_to_full_preflight(
    tmp_path: Path,
) -> None:
    """Indexed containers still undergo full quotation preflight."""
    source = write_cotahist_zip(
        tmp_path, year=2024, records=[build_cotahist_record(ticker='')]
    )

    assert index_cotahist_catalog(tmp_path) == {2024: [source]}
    with pytest.raises(CotahistCatalogError, match='ticker'):
        validate_cotahist_catalog(tmp_path)
    assert sorted(tmp_path.iterdir()) == [source]


@pytest.mark.parametrize('same_contents', [True, False])
def test_manifest_index_preserves_zip_txt_content_equivalence(
    tmp_path: Path, same_contents: bool
) -> None:
    """ZIP precedence requires identical complete source contents."""
    record = build_cotahist_record(year=2024)
    source = write_cotahist_zip(tmp_path, year=2024, records=[record])
    other = record if same_contents else build_cotahist_record(ticker='OTHER')
    write_cotahist_txt(tmp_path, year=2024, records=[other])

    if same_contents:
        assert index_cotahist_catalog(tmp_path) == {2024: [source]}
    else:
        with pytest.raises(
            CotahistCatalogError, match='Conflicting ZIP and TXT'
        ):
            index_cotahist_catalog(tmp_path)


@pytest.mark.parametrize('payload', [b'', b'not a zip'])
def test_manifest_index_rejects_invalid_containers(
    tmp_path: Path, payload: bytes
) -> None:
    """A source manifest cannot index an empty or unreadable archive."""
    (tmp_path / 'COTAHIST_A2024.ZIP').write_bytes(payload)

    with pytest.raises(CotahistCatalogError):
        index_cotahist_catalog(tmp_path)


def test_manifest_index_rejects_duplicate_names_and_selected_gaps(
    tmp_path: Path,
) -> None:
    """Transport indexing retains strict catalog identity and coverage."""
    source = write_cotahist_zip(
        tmp_path, year=2024, records=[build_cotahist_record()]
    )
    with pytest.raises(CotahistCatalogError, match='missing years'):
        index_cotahist_catalog(tmp_path, expected_years=(2023, 2024))
    source.with_name('cotahist_a2024.zip').write_bytes(source.read_bytes())
    with pytest.raises(CotahistCatalogError, match='Conflicting'):
        index_cotahist_catalog(tmp_path)


def test_catalog_accepts_exact_years_and_zip_precedence(
    tmp_path: Path,
) -> None:
    """A complete expected catalog accepts ZIP/TXT precedence explicitly."""
    record_2023 = build_cotahist_record(year=2023, ticker='YEAR2023')
    record_2024 = build_cotahist_record(year=2024, ticker='YEAR2024')
    zip_path = write_cotahist_zip(tmp_path, year=2023, records=[record_2023])
    write_cotahist_txt(tmp_path, year=2023, records=[record_2023])
    write_cotahist_zip(tmp_path, year=2024, records=[record_2024])

    catalog = validate_cotahist_catalog(tmp_path, expected_years={2023, 2024})

    assert set(catalog) == {2023, 2024}
    assert select_cotahist_file(catalog, 2023) == zip_path


def test_catalog_rejects_missing_years_but_allows_unrequested_years(
    tmp_path: Path,
) -> None:
    """Requested gaps fail while unrelated annual inputs remain permitted."""
    record = build_cotahist_record(year=2024)
    write_cotahist_zip(tmp_path, year=2024, records=[record])

    with pytest.raises(CotahistCatalogError, match='missing years'):
        validate_cotahist_catalog(tmp_path, expected_years={2023, 2024})

    write_cotahist_zip(tmp_path, year=2023, records=[record])
    assert set(validate_cotahist_catalog(tmp_path, expected_years={2024})) == {
        2024
    }


def test_catalog_rejects_duplicate_same_extension(tmp_path: Path) -> None:
    """Two candidates without a precedence rule must fail closed."""
    record = build_cotahist_record(year=2024)
    payload = (record + '\n').encode('latin-1')
    write_zip(
        tmp_path / 'COTAHIST_A2024.ZIP',
        {
            'COTAHIST_A2024.TXT': payload,
        },
    )
    write_zip(
        tmp_path / 'cotahist_a2024.zip',
        {
            'COTAHIST_A2024.TXT': payload,
        },
    )

    with pytest.raises(CotahistCatalogError, match='Conflicting'):
        validate_cotahist_catalog(tmp_path)


def test_catalog_rejects_empty_and_invalid_inputs(tmp_path: Path) -> None:
    """Empty plain text and malformed ZIP files are not catalog entries."""
    (tmp_path / 'COTAHIST_A2023.TXT').touch()

    with pytest.raises(CotahistCatalogError, match='empty'):
        validate_cotahist_catalog(tmp_path)


@pytest.mark.parametrize(
    ('filename', 'writer'),
    [
        (
            'COTAHIST_A2024.TXT',
            lambda path: path.write_bytes(
                (
                    build_cotahist_header(2024)
                    + '\n'
                    + build_cotahist_trailer(2024, 0)
                    + '\n'
                ).encode('latin-1')
            ),
        ),
        (
            'COTAHIST_A2024.ZIP',
            lambda path: write_zip(
                path,
                {
                    'COTAHIST_A2024.TXT': (
                        build_cotahist_header(2024)
                        + '\n'
                        + build_cotahist_trailer(2024, 0)
                        + '\n'
                    ).encode('latin-1')
                },
            ),
        ),
    ],
)
def test_catalog_rejects_inputs_without_quote_data_records(
    tmp_path: Path,
    filename: str,
    writer,
) -> None:
    """Header/trailer-only candidates cannot enter a processable catalog."""
    writer(tmp_path / filename)

    with pytest.raises(CotahistCatalogError, match='has no quotes'):
        validate_cotahist_catalog(tmp_path)


@pytest.mark.parametrize('extension', ['TXT', 'ZIP'])
def test_catalog_rejects_overwide_physical_lines_before_decoding(
    tmp_path: Path, extension: str
) -> None:
    """Catalog validation reads at most one bounded COTAHIST line at once."""
    path = tmp_path / f'COTAHIST_A2024.{extension}'
    oversized_line = build_long_cotahist_line(1_000_002)
    payload = oversized_line + b'\n'
    if extension == 'TXT':
        path.write_bytes(payload)
    else:
        write_zip(path, {'COTAHIST_A2024.TXT': payload})

    with pytest.raises(
        CotahistCatalogError,
        match=r'physical line 1 exceeds the COTAHIST physical-line limit',
    ):
        validate_cotahist_catalog(tmp_path)


def test_catalog_rejects_invalid_zip(tmp_path: Path) -> None:
    """A named ZIP must be readable before it can enter the catalog."""
    (tmp_path / 'COTAHIST_A2024.ZIP').write_bytes(b'not a zip')

    with pytest.raises(CotahistCatalogError, match='Invalid COTAHIST ZIP'):
        validate_cotahist_catalog(tmp_path)


@pytest.mark.parametrize(
    ('member_name', 'reason'),
    [
        ('nested/COTAHIST_A2024.TXT', 'archive root'),
        ('COTAHIST_A2023.TXT', 'does not match its internal member'),
    ],
)
def test_catalog_rejects_unsafe_member_resolution(
    tmp_path: Path, member_name: str, reason: str
) -> None:
    """Nested and mismatched internal member names cannot be selected."""
    write_zip(
        tmp_path / 'COTAHIST_A2024.ZIP',
        {member_name: b'not a complete market record'},
    )

    with pytest.raises(CotahistCatalogError, match=reason):
        validate_cotahist_catalog(tmp_path)


def test_catalog_rejects_multiple_internal_candidates(tmp_path: Path) -> None:
    """An archive with two historical member layouts is ambiguous."""
    with zipfile.ZipFile(tmp_path / 'COTAHIST_A2024.ZIP', 'w') as archive:
        archive.writestr('COTAHIST_A2024.TXT', b'first')
        archive.writestr('COTAHIST.A2024', b'second')

    with pytest.raises(CotahistCatalogError, match='Ambiguous'):
        validate_cotahist_catalog(tmp_path)


def test_resolve_sources_selects_only_the_requested_year(
    tmp_path: Path,
) -> None:
    test_dir = tmp_path / 'data'
    test_dir.mkdir()

    _write_source(test_dir / 'COTAHIST_A2023.ZIP')
    _write_source(test_dir / 'COTAHIST_A2022.ZIP')

    years = range(2023, 2024)
    result = _resolved_files(test_dir, years)

    assert len(result) == 1
    assert any('COTAHIST_A2023.ZIP' in f for f in result)
    assert not any('2022' in f for f in result)


def test_resolve_sources_selects_every_year_in_the_requested_range(
    tmp_path: Path,
) -> None:
    test_dir = tmp_path / 'data'
    test_dir.mkdir()

    _write_source(test_dir / 'COTAHIST_A2020.ZIP')
    _write_source(test_dir / 'COTAHIST_A2021.ZIP')
    _write_source(test_dir / 'COTAHIST_A2022.ZIP')
    _write_source(test_dir / 'COTAHIST_A2023.ZIP')
    _write_source(test_dir / 'COTAHIST_A2024.ZIP')

    years = range(2021, 2024)
    result = _resolved_files(test_dir, years)

    assert len(result) == 3
    assert any('COTAHIST_A2021.ZIP' in f for f in result)
    assert any('COTAHIST_A2022.ZIP' in f for f in result)
    assert any('COTAHIST_A2023.ZIP' in f for f in result)
    assert not any('A2020' in f for f in result)
    assert not any('A2024' in f for f in result)


def test_resolve_sources_returns_no_source_for_unavailable_years(
    tmp_path: Path,
) -> None:
    test_dir = tmp_path / 'data'
    test_dir.mkdir()

    _write_source(test_dir / 'COTAHIST_A2020.ZIP')
    _write_source(test_dir / 'COTAHIST_A2021.ZIP')

    years = range(2025, 2027)
    result = _resolved_files(test_dir, years)

    assert len(result) == 0


def test_resolve_sources_returns_no_source_for_an_empty_directory(
    tmp_path: Path,
) -> None:
    test_dir = tmp_path / 'empty'
    test_dir.mkdir()

    years = range(2020, 2024)
    result = _resolved_files(test_dir, years)

    assert len(result) == 0


def test_resolve_sources_ignores_directories_named_like_sources(
    tmp_path: Path,
) -> None:
    test_dir = tmp_path / 'data'
    test_dir.mkdir()

    _write_source(test_dir / 'COTAHIST_A2023.ZIP')
    subdir = test_dir / 'COTAHIST_A2023'
    subdir.mkdir()

    years = range(2023, 2024)
    result = _resolved_files(test_dir, years)

    assert len(result) == 1
    assert 'COTAHIST_A2023.ZIP' in str(next(iter(result)))


def test_resolve_sources_prefers_zip_and_ignores_unofficial_extensions(
    tmp_path: Path,
) -> None:
    test_dir = tmp_path / 'data'
    test_dir.mkdir()

    _write_source(test_dir / 'COTAHIST_A2023.ZIP')
    _write_source(test_dir / 'COTAHIST_A2023.TXT')
    # Non-official extension must be ignored.
    (test_dir / 'COTAHIST_A2023.CSV').write_text('data')

    years = range(2023, 2024)
    result = _resolved_files(test_dir, years)

    assert result == {str(test_dir / 'COTAHIST_A2023.ZIP')}


def test_resolve_sources_uses_txt_when_zip_is_absent(tmp_path: Path) -> None:
    test_dir = tmp_path / 'data'
    test_dir.mkdir()
    txt_path = test_dir / 'COTAHIST_A2023.TXT'
    _write_source(txt_path)

    result = _resolved_files(test_dir, range(2023, 2024))

    assert result == {str(txt_path)}


def test_resolve_sources_reports_txt_ignored_in_favor_of_zip(
    tmp_path: Path,
) -> None:
    test_dir = tmp_path / 'data'
    test_dir.mkdir()
    zip_path = test_dir / 'COTAHIST_A2023.ZIP'
    txt_path = test_dir / 'COTAHIST_A2023.TXT'
    _write_source(zip_path)
    _write_source(txt_path)

    resolution = resolve_cotahist_sources(
        test_dir, expected_years=range(2023, 2024)
    )

    assert {str(source.path) for source in resolution.sources} == {
        str(zip_path)
    }
    assert resolution.missing_years == ()
    assert resolution.ignored_duplicate_sources == (str(txt_path),)
    assert resolution.sources[0].path == zip_path


def test_resolve_sources_matches_official_names_case_insensitively(
    tmp_path: Path,
) -> None:
    test_dir = tmp_path / 'data'
    test_dir.mkdir()

    lower_case_path = test_dir / 'cotahist_a2023.zip'
    upper_case_path = test_dir / 'CotaHist_A2024.Zip'
    _write_source(lower_case_path)
    _write_source(upper_case_path)

    years = range(2023, 2025)
    result = _resolved_files(test_dir, years)

    assert result == {str(lower_case_path), str(upper_case_path)}


def test_resolve_sources_rejects_conflicting_zip_and_txt_contents(
    tmp_path: Path,
) -> None:
    """The catalog entrypoint cannot bypass duplicate conflict checks."""
    _write_source(tmp_path / 'COTAHIST_A2023.ZIP')
    write_cotahist_txt(
        tmp_path,
        year=2023,
        records=[build_cotahist_record(year=2023, ticker='VALE3')],
    )

    with pytest.raises(CotahistCatalogError, match='Conflicting ZIP and TXT'):
        _resolved_files(tmp_path, range(2023, 2024))


def test_resolve_sources_validates_duplicate_txt_before_ignoring_it(
    tmp_path: Path,
) -> None:
    """A valid ZIP never hides a corrupt annual TXT representation."""
    _write_source(tmp_path / 'COTAHIST_A2023.ZIP')
    (tmp_path / 'COTAHIST_A2023.TXT').write_bytes(b'invalid')

    with pytest.raises(CotahistCatalogError, match=r'COTAHIST_A2023\.TXT'):
        _resolved_files(tmp_path, range(2023, 2024))


def test_resolve_sources_ignores_non_cotahist_files(tmp_path: Path) -> None:
    """Non-COTAHIST files in the directory must never match."""
    test_dir = tmp_path / 'data'
    test_dir.mkdir()

    (test_dir / 'OTHER_2023.ZIP').write_text('data')
    (test_dir / 'DATA_2023.TXT').write_text('data')
    (test_dir / '2023_DATA.ZIP').write_text('data')
    (test_dir / 'COTAHIST_A2023_FINAL.ZIP').write_text('data')
    (test_dir / 'README.md').write_text('data')

    years = range(2023, 2024)
    result = _resolved_files(test_dir, years)

    assert len(result) == 0


def test_resolve_sources_rejects_partial_year_name_matches(
    tmp_path: Path,
) -> None:
    """``data_12020.zip`` must not match the year ``2020`` (E3)."""
    test_dir = tmp_path / 'data'
    test_dir.mkdir()

    (test_dir / 'data_12020.zip').write_text('data')
    (test_dir / 'COTAHIST_A20201.ZIP').write_text('data')
    (test_dir / 'COTAHIST_A202.ZIP').write_text('data')
    (test_dir / 'VERSION_20231.ZIP').write_text('data')

    years = range(2020, 2024)
    result = _resolved_files(test_dir, years)

    assert len(result) == 0


def test_resolve_sources_returns_no_source_for_an_empty_range(
    tmp_path: Path,
) -> None:
    test_dir = tmp_path / 'data'
    test_dir.mkdir()

    _write_source(test_dir / 'COTAHIST_A2023.ZIP')

    years = range(2023, 2023)
    result = _resolved_files(test_dir, years)

    assert len(result) == 0


def test_resolve_sources_ignores_numeric_only_names(tmp_path: Path) -> None:
    """Numeric-only names are not official COTAHIST files (E3)."""
    data_dir = tmp_path / 'data'
    data_dir.mkdir()

    (data_dir / '2023').write_text('data')
    (data_dir / '20231231').write_text('data')

    years = range(2023, 2024)
    files = _resolved_files(data_dir, years)

    assert len(files) == 0


def test_resolve_sources_matches_only_official_annual_names(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / 'data'
    data_dir.mkdir()

    _write_source(data_dir / 'COTAHIST_A2023.zip')
    (data_dir / 'file_2023.zip').write_text('data')
    (data_dir / 'COTAHIST_AXXXX.zip').write_text('data')

    years = range(2023, 2024)
    files = _resolved_files(data_dir, years)

    assert len(files) == 1
    assert 'COTAHIST_A2023' in next(iter(files))
