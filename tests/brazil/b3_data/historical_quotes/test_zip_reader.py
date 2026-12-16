"""COTAHIST member resolution and streaming parity regressions."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from globaldatafinance.brazil.b3_data.historical_quotes.zip_reader import (
    ZipFileReaderB3,
)
from globaldatafinance.macro_exceptions import (
    CorruptedZipError,
    ExtractionError,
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

pytestmark = pytest.mark.integration


def _read_all(reader: ZipFileReaderB3, path: Path) -> list[str]:
    """Collect one small bounded stream for exact layout assertions."""
    return [
        raw.layout_bytes.decode('latin-1')
        for raw in reader.iter_raw_lines(str(path))
    ]


@pytest.mark.parametrize(
    ('year', 'member_name'),
    [
        (2000, 'COTAHIST.A2000'),
        (2001, 'COTAHIST_A2001'),
        (2024, 'COTAHIST_A2024.TXT'),
    ],
)
def test_reader_accepts_modern_and_historical_internal_member_layouts(
    tmp_path: Path, year: int, member_name: str
) -> None:
    """All supported modern and historical member names resolve explicitly."""
    record = build_cotahist_record(year=year, ticker=f'YEAR{year}')
    archive_path = write_cotahist_zip(
        tmp_path,
        year=year,
        records=[record],
        member_name=member_name,
    )

    lines = _read_all(ZipFileReaderB3(), archive_path)

    assert lines == [
        build_cotahist_header(year),
        record,
        build_cotahist_trailer(year, 1),
    ]


def test_reader_plain_txt_and_zip_preserve_identical_fixed_width_lines(
    tmp_path: Path,
) -> None:
    """Only CR/LF is removed; trailing spaces stay available to the parser."""
    record = build_cotahist_record(ticker='SPACES')
    txt_path = write_cotahist_txt(tmp_path, year=2024, records=[record])
    archive_path = write_cotahist_zip(tmp_path, year=2024, records=[record])
    reader = ZipFileReaderB3()

    txt_lines = _read_all(reader, txt_path)
    zip_lines = _read_all(reader, archive_path)

    assert txt_lines[1:-1] == [record]
    assert txt_lines[0].startswith('00COTAHIST.2024')
    assert txt_lines[-1].startswith('99COTAHIST.2024')
    assert zip_lines == txt_lines
    assert len(zip_lines[0]) == 245
    assert zip_lines[1].endswith('001')


@pytest.mark.parametrize(
    ('ticker', 'encoding'), [('AÇÕESÚ', 'utf-8'), ('Ã©', 'latin-1')]
)
def test_raw_reader_preserves_wire_bytes_and_latin1_layout(
    tmp_path: Path, ticker: str, encoding: str
) -> None:
    """A 245-byte Latin-1 row can contain a valid UTF-8 byte sequence."""
    quote = build_cotahist_record(ticker=ticker)
    payload = quote.encode(encoding) + b'\r\n'
    path = tmp_path / 'COTAHIST_A2024.ZIP'
    write_zip(path, {'COTAHIST_A2024.TXT': payload})
    reader = ZipFileReaderB3()

    (raw,) = reader.iter_raw_lines(str(path))

    assert raw.complete_bytes == payload
    assert raw.content == quote.encode(encoding)
    assert raw.terminator == b'\r\n'
    assert raw.layout_bytes.decode('latin-1') == quote
    assert raw.context.physical_line == 1


@pytest.mark.parametrize('extension', ['TXT', 'ZIP'])
def test_reader_accepts_official_header_and_trailer_widths(
    tmp_path: Path, extension: str
) -> None:
    """Physical line bounds include official metadata and CRLF bytes."""
    header = '00' + (' ' * 245)
    record = build_cotahist_record(ticker='BOUNDED')
    trailer = '99' + (' ' * 245)
    payload = (
        '\r\n'.join([header, record, trailer]).encode('latin-1') + b'\r\n'
    )
    if extension == 'TXT':
        path = tmp_path / 'COTAHIST_A2024.TXT'
        path.write_bytes(payload)
    else:
        path = tmp_path / 'COTAHIST_A2024.ZIP'
        write_zip(path, {'COTAHIST_A2024.TXT': payload})

    lines = _read_all(ZipFileReaderB3(), path)

    assert lines == [header, record, trailer]


@pytest.mark.parametrize(
    ('external_year', 'members', 'reason'),
    [
        (2024, {'unrelated.TXT': b'not cotahist'}, 'No valid COTAHIST member'),
        (
            2024,
            {'COTAHIST_A2023.TXT': b'wrong year'},
            'does not match its internal member',
        ),
        (
            2024,
            {
                'COTAHIST_A2024.TXT': b'one',
                'COTAHIST.A2024': b'two',
            },
            'Ambiguous COTAHIST members',
        ),
        (
            2024,
            {'nested/COTAHIST_A2024.TXT': b'nested'},
            'No valid COTAHIST member',
        ),
    ],
)
def test_reader_rejects_missing_ambiguous_nested_and_wrong_year_members(
    tmp_path: Path,
    external_year: int,
    members: dict[str, bytes],
    reason: str,
) -> None:
    """Only one root-level member whose year matches the archive is legal."""
    archive_path = tmp_path / f'COTAHIST_A{external_year}.ZIP'
    with zipfile.ZipFile(archive_path, 'w') as archive:
        for name, content in members.items():
            archive.writestr(name, content)

    with pytest.raises(ExtractionError, match=reason):
        _read_all(ZipFileReaderB3(), archive_path)


def test_reader_rejects_nonofficial_external_zip_filename(
    tmp_path: Path,
) -> None:
    """The B3 owner never guesses a COTAHIST year from arbitrary ZIP names."""
    archive_path = tmp_path / 'quotes.zip'
    with zipfile.ZipFile(archive_path, 'w') as archive:
        archive.writestr('COTAHIST_A2024.TXT', b'content')

    with pytest.raises(ExtractionError, match='filename contract'):
        _read_all(ZipFileReaderB3(), archive_path)


def test_reader_rejects_nonofficial_external_txt_filename(
    tmp_path: Path,
) -> None:
    """Plain text inputs keep the same official filename contract as ZIPs."""
    txt_path = tmp_path / 'quotes.txt'
    txt_path.write_text('01not-a-valid-record\n', encoding='latin-1')

    with pytest.raises(ExtractionError, match='filename contract'):
        _read_all(ZipFileReaderB3(), txt_path)


def test_reader_rejects_empty_txt_before_streaming(
    tmp_path: Path,
) -> None:
    """The byte reader rejects an empty source before yielding any line."""
    txt_path = tmp_path / 'COTAHIST_A2024.TXT'
    txt_path.write_bytes(b'')

    with pytest.raises(ExtractionError, match='empty'):
        _read_all(ZipFileReaderB3(), txt_path)


@pytest.mark.parametrize('extension', ['TXT', 'ZIP'])
@pytest.mark.parametrize('byte_length', [248, 1_000_002])
def test_reader_rejects_overwide_line_after_quote_record(
    tmp_path: Path, extension: str, byte_length: int
) -> None:
    """The parser never receives a complete oversized line from either IO."""
    record = build_cotahist_record(ticker='BOUNDED')
    oversized_line = build_long_cotahist_line(byte_length)
    payload = record.encode('latin-1') + b'\n' + oversized_line + b'\n'
    if extension == 'TXT':
        path = tmp_path / 'COTAHIST_A2024.TXT'
        path.write_bytes(payload)
    else:
        path = tmp_path / 'COTAHIST_A2024.ZIP'
        write_zip(path, {'COTAHIST_A2024.TXT': payload})

    with pytest.raises(
        ExtractionError,
        match=(
            'physical line 2 exceeds the COTAHIST physical-line limit '
            'of 247 content bytes'
        ),
    ):
        _read_all(ZipFileReaderB3(), path)


def test_reader_rejects_corrupted_zip_before_parsing(
    tmp_path: Path,
) -> None:
    """Invalid archives raise a public error before yielding lines."""
    archive_path = tmp_path / 'COTAHIST_A2024.ZIP'
    archive_path.write_bytes(b'not zip data')

    with pytest.raises(CorruptedZipError):
        _read_all(ZipFileReaderB3(), archive_path)


def test_reader_applies_shared_zip_policy_before_member_selection(
    tmp_path: Path,
) -> None:
    """B3 rejects unsafe archive metadata before it resolves COTAHIST names."""
    archive_path = tmp_path / 'COTAHIST_A2024.ZIP'
    with zipfile.ZipFile(archive_path, 'w') as archive:
        archive.writestr('../COTAHIST_A2024.TXT', b'unsafe')

    with pytest.raises(CorruptedZipError, match='unsafe ZIP member path'):
        _read_all(ZipFileReaderB3(), archive_path)


def test_reader_yields_every_line_of_a_large_stored_archive(
    tmp_path: Path,
) -> None:
    """A stored archive past 8,192 quotes yields every line in order."""
    records = [build_cotahist_record(ticker='BATCH')] * 8_193
    archive_path = write_cotahist_zip(
        tmp_path,
        year=2024,
        records=records,
        compression=zipfile.ZIP_STORED,
    )
    lines = _read_all(ZipFileReaderB3(), archive_path)

    assert len(lines) == 8_195
    assert lines[1:-1] == records
