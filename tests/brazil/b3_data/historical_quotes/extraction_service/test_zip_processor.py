"""B3 source-worker tests for strict bounded Arrow artifacts."""

import hashlib
import logging
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from globaldatafinance.brazil.b3_data.historical_quotes import (
    CotahistParserB3,
    cotahist_parser,
    extraction_service,
)
from globaldatafinance.brazil.b3_data.historical_quotes.zip_reader import (
    ZipFileReaderB3,
)
from globaldatafinance.macro_exceptions import ExtractionError
from tests.support.builders import build_cotahist_record, write_cotahist_txt
from tests.support.cleanup_faults import BlockedUnlink

pytestmark = pytest.mark.integration


def test_processor_writes_one_validated_temp_artifact_per_source(
    tmp_path: Path,
) -> None:
    """The worker holds no more than the configured Python record buffer."""
    source = write_cotahist_txt(
        tmp_path,
        year=2024,
        records=[
            build_cotahist_record(ticker='PETR4'),
            build_cotahist_record(ticker='VALE3'),
        ],
    )
    output = tmp_path / 'staging' / 'source.parquet'
    processor = extraction_service.ZipProcessorB3(
        ZipFileReaderB3(), python_record_limit=1
    )

    result = processor.process(source, {'010'}, output)

    assert result.temp_path == output
    assert result.selected_records == 2
    assert result.parsed_records == result.written_records == 2
    assert pq.ParquetFile(output).read()['ticker'].to_pylist() == [
        'PETR4',
        'VALE3',
    ]


def test_processor_returns_no_temp_artifact_when_every_record_is_filtered(
    tmp_path: Path,
) -> None:
    """Valid but nonmatching records remain a successful zero-row source."""
    source = write_cotahist_txt(
        tmp_path,
        year=2024,
        records=[build_cotahist_record(market='070')],
    )
    output = tmp_path / 'staging' / 'filtered.parquet'

    result = extraction_service.ZipProcessorB3(ZipFileReaderB3()).process(
        source, {'010'}, output
    )

    assert result.temp_path is None
    assert result.metrics.filtered_records == 1
    assert result.written_records == 0
    assert output.exists() is False


def test_processor_removes_derived_temp_on_selected_record_failure(
    tmp_path: Path,
) -> None:
    """A malformed financial record cannot leave a publishable temp behind."""
    malformed = build_cotahist_record()[:244]
    source = write_cotahist_txt(tmp_path, year=2024, records=[malformed])
    output = tmp_path / 'staging' / 'broken.parquet'

    with pytest.raises(ExtractionError, match='Expected exactly 245'):
        extraction_service.ZipProcessorB3(ZipFileReaderB3()).process(
            source, {'010'}, output
        )

    assert output.exists() is False
    assert source.exists()


def test_parser_subclass_preserves_all_markets_and_source_evidence(
    tmp_path: Path,
) -> None:
    """A parser subclass cannot drop markets or bypass source provenance."""

    class SourceParser(CotahistParserB3):
        """Use the same canonical parser through a caller-owned factory."""

    records = [
        build_cotahist_record(market=market)
        for market in ('010', '021', '999')
    ]
    source = write_cotahist_txt(tmp_path, year=2024, records=records)
    output = tmp_path / 'staging' / 'all.parquet'
    result = extraction_service.ZipProcessorB3(
        ZipFileReaderB3(), parser_factory=SourceParser, python_record_limit=1
    ).process(source, set(), output, all_markets=True)

    table = pq.read_table(output)
    assert result.written_records == result.selected_records == 3
    assert result.parsed_rows_sha256 == result.expected_rows_sha256
    assert table['tipo_mercado'].to_pylist() == ['010', '021', '999']
    assert table['registro_original'].to_pylist() == [
        record.encode('latin-1') for record in records
    ]
    assert table['ano_origem'].to_pylist() == [2024] * 3
    assert table['linha_origem'].to_pylist() == [2, 3, 4]
    assert (
        table['id_fonte'].to_pylist()
        == [hashlib.sha256(source.read_bytes()).hexdigest()] * 3
    )


def test_parser_subclass_cannot_publish_a_modified_financial_value(
    tmp_path: Path,
) -> None:
    """An extension's changed price fails the actual source replay digest."""

    class AdjustedParser(CotahistParserB3):
        """Change one valid price after canonical conversion."""

        def _select_quote(
            self,
            values: cotahist_parser.CsvRow,
            market: str,
            target_tpmerc_codes: set[str],
            all_markets: bool,
        ) -> cotahist_parser.CsvRow | None:
            row = super()._select_quote(
                values, market, target_tpmerc_codes, all_markets
            )
            return None if row is None else (*row[:6], '0.01', *row[7:])

    source = write_cotahist_txt(
        tmp_path, year=2024, records=[build_cotahist_record()]
    )
    output = tmp_path / 'staging' / 'modified.parquet'
    processor = extraction_service.ZipProcessorB3(
        ZipFileReaderB3(), parser_factory=AdjustedParser
    )

    with pytest.raises(ExtractionError, match='selected-row digest changed'):
        processor.process(source, {'010'}, output)

    assert not output.exists()
    assert source.exists()


def test_replay_failure_before_the_first_chunk_leaves_no_artifact(
    tmp_path: Path,
) -> None:
    """A worker error before any written row propagates without a temp."""

    class FailingParser(CotahistParserB3):
        """Reject every quotation during the worker replay only."""

        def _select_quote(
            self, *_args: object, **_kwargs: object
        ) -> cotahist_parser.CsvRow | None:
            raise ExtractionError('COTAHIST_A2024.TXT', 'injected replay')

    source = write_cotahist_txt(
        tmp_path, year=2024, records=[build_cotahist_record()]
    )
    output = tmp_path / 'staging' / 'failed.parquet'
    processor = extraction_service.ZipProcessorB3(
        ZipFileReaderB3(), parser_factory=FailingParser
    )

    with pytest.raises(ExtractionError, match='injected replay'):
        processor.process(source, {'010'}, output)

    assert not output.exists()
    assert source.exists()


@pytest.mark.parametrize('interruption', ['failure', 'cancellation'])
def test_worker_cleanup_failure_is_logged_without_replacing_the_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    interruption: str,
) -> None:
    """A blocked temp removal is logged while the worker's error propagates."""
    source = write_cotahist_txt(
        tmp_path,
        year=2024,
        records=[
            build_cotahist_record(ticker='PETR4'),
            build_cotahist_record(ticker='VALE3'),
        ],
    )
    output = tmp_path / 'staging' / 'partial.parquet'
    blocked = BlockedUnlink(monkeypatch, output)

    class SecondQuoteFails(CotahistParserB3):
        """Fail once the first quotation reached the private artifact."""

        def _select_quote(
            self,
            values: cotahist_parser.CsvRow,
            market: str,
            target_tpmerc_codes: set[str],
            all_markets: bool,
        ) -> cotahist_parser.CsvRow | None:
            if output.exists():
                raise ExtractionError(source.name, 'injected replay')
            return super()._select_quote(
                values, market, target_tpmerc_codes, all_markets
            )

    class CancelOnceArtifactExists:
        """Request cancellation after the worker created its artifact."""

        def is_set(self) -> bool:
            return output.exists()

    expected: type[ExtractionError]
    if interruption == 'failure':
        processor = extraction_service.ZipProcessorB3(
            ZipFileReaderB3(),
            parser_factory=SecondQuoteFails,
            python_record_limit=1,
        )
        expected, message = ExtractionError, 'injected replay'
    else:
        processor = extraction_service.ZipProcessorB3(
            ZipFileReaderB3(),
            python_record_limit=1,
            cancel_event=CancelOnceArtifactExists(),
        )
        expected = extraction_service.zip_processor.ProcessingCancelledError
        message = 'cancelled by parent'

    with (
        caplog.at_level(logging.WARNING, logger='globaldatafinance'),
        pytest.raises(expected, match=message) as raised,
    ):
        processor.process(source, {'010'}, output)

    assert type(raised.value) is expected
    assert blocked.attempts == [output]
    assert blocked.cleanup_warnings(caplog.records, output) == [
        (logging.WARNING, blocked.failure)
    ]
    assert [path.name for path in output.parent.iterdir()] == [output.name]
