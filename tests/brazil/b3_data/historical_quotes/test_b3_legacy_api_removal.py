"""Verify removed legacy B3 compatibility surfaces stay absent."""

from __future__ import annotations

import importlib

import pytest

from globaldatafinance.brazil.b3_data import historical_quotes
from globaldatafinance.brazil.b3_data.historical_quotes import (
    CotahistParserB3,
    ExtractHistoricalQuotesUseCaseB3,
    FileSystemServiceB3,
    ZipFileReaderB3,
    client,
    cotahist_parser,
    extraction_service,
    input_validation,
    parquet_writer,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    'module_name',
    [
        'globaldatafinance.brazil.b3_data.historical_quotes.parquet_writer'
        '.writer',
        'globaldatafinance.brazil.b3_data.historical_quotes.parquet_writer'
        '.disk',
    ],
)
def test_removed_b3_writer_modules_fail_to_import(module_name: str) -> None:
    """The B3 clean cut leaves no importable compatibility writer modules."""
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module(module_name)


def test_removed_b3_legacy_symbols_are_absent_from_owners() -> None:
    """Removed reader, parser, writer, and type shims are not re-exposed."""
    assert not hasattr(historical_quotes, 'ParquetWriterB3')
    assert not hasattr(parquet_writer, 'ParquetWriterB3')
    assert not hasattr(parquet_writer.B3ParquetWriterSession, 'write_records')
    assert not hasattr(parquet_writer.B3ParquetWriterSession, 'write_csv_rows')
    assert not hasattr(ZipFileReaderB3, 'iter_lines')
    assert not hasattr(ZipFileReaderB3, 'read_lines_from_zip')
    assert not hasattr(CotahistParserB3, 'parse_line')
    assert not hasattr(CotahistParserB3, 'EXPECTED_LINE_LENGTH')
    assert not hasattr(cotahist_parser.field_conversion, 'typed_record')
    assert not hasattr(extraction_service.types, 'ParsedRecord')
    assert not hasattr(extraction_service.types, 'ExtractionSummary')
    assert not hasattr(historical_quotes, 'CreateSetToDownloadUseCaseB3')
    assert not hasattr(historical_quotes, 'ValidateCotahistInputUseCaseB3')
    assert not hasattr(client, 'CreateSetToDownloadUseCaseB3')
    assert not hasattr(client, 'ValidateCotahistInputUseCaseB3')
    assert not hasattr(ExtractHistoricalQuotesUseCaseB3, 'execute_sync')
    assert not hasattr(FileSystemServiceB3, 'find_files_by_years')
    assert not hasattr(input_validation, 'validate_and_resolve_cotahist_input')
