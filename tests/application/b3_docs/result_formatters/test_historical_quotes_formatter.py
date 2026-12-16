from typing import Any, Literal, cast

import pytest

from globaldatafinance.application.b3_docs.result_formatters import (
    HistoricalQuotesResultFormatter,
)
from globaldatafinance.application.b3_docs.types import (
    B3IntegrityReport,
    ExtractionResultB3,
)
from globaldatafinance.brazil.b3_data.historical_quotes import (
    integrity_report,
)

pytestmark = pytest.mark.unit

PUBLIC_FIELDS = [
    'total_files',
    'success_count',
    'error_count',
    'total_records',
    'errors',
    'output_file',
    'schema_version',
    'integrity',
    'assets',
    'processing_mode',
    'elapsed_time',
    'success',
    'message',
]
RAW_FIELDS = PUBLIC_FIELDS[:-2]


def _integrity(
    status: Literal['passed', 'failed', 'not_run'] = 'passed',
    **changes: object,
) -> B3IntegrityReport:
    """Return an integrity report built as the extraction service builds it."""
    report = integrity_report.build_integrity_report(
        status=status,
        requested_years=[2023],
        selected_sources=(),
        missing_years=(),
        complete_market_selection=True,
        market_codes=[],
        asset_classes=['ações'],
    )
    return cast(B3IntegrityReport, report | changes)


def _raw_result(**changes: object) -> dict[str, Any]:
    """Return a published result as the service and the facade fill it."""
    raw: dict[str, Any] = {
        'total_files': 5,
        'success_count': 5,
        'error_count': 0,
        'total_records': 10000,
        'errors': {},
        'output_file': '/output.parquet',
        'schema_version': 2,
        'integrity': _integrity(),
        'assets': ['ações'],
        'processing_mode': 'fast',
        'elapsed_time': 1.5,
    }
    return raw | changes


def _failed_raw_result(**changes: object) -> dict[str, Any]:
    """Return a result whose integrity check failed, so nothing published."""
    failed: dict[str, object] = {
        'output_file': '',
        'integrity': _integrity('failed'),
    }
    return _raw_result(**(failed | changes))


def _public_result(**changes: object) -> ExtractionResultB3:
    """Return a published public result whose message is not written yet."""
    return cast(
        ExtractionResultB3, _raw_result(success=True, message='') | changes
    )


class TestHistoricalQuotesResultFormatter:
    def test_generate_message_with_no_errors(self):
        result = _public_result(
            total_records=50000,
            success_count=10,
            total_files=10,
            output_file='/path/to/output.parquet',
        )

        message = HistoricalQuotesResultFormatter.generate_message(result)

        assert 'Successfully extracted 50,000 records' in message
        assert 'from 10 files' in message
        assert 'Saved to: /path/to/output.parquet' in message

    def test_generate_message_with_errors(self):
        result = _public_result(
            success=False,
            error_count=3,
            total_records=35000,
            success_count=7,
            total_files=10,
            output_file='',
        )

        message = HistoricalQuotesResultFormatter.generate_message(result)

        assert 'Extraction completed with errors' in message
        assert 'Processed 7/10 files' in message
        assert 'Extracted 35,000 records' in message
        assert 'Errors: 3' in message

    @pytest.mark.parametrize(
        ('result', 'text'),
        [
            pytest.param(
                _public_result(
                    total_records=50000,
                    success_count=10,
                    total_files=10,
                    output_file='/path/to/output.parquet',
                ),
                'Successfully extracted 50,000 records from 10 files. '
                'Saved to: /path/to/output.parquet',
                id='published',
            ),
            pytest.param(
                _public_result(
                    success=False,
                    error_count=3,
                    total_records=35000,
                    success_count=7,
                    total_files=10,
                    output_file='',
                ),
                'Extraction completed with errors. Processed 7/10 files. '
                'Extracted 35,000 records. Errors: 3',
                id='failed',
            ),
        ],
    )
    def test_generate_message_keeps_the_public_text(
        self, result: ExtractionResultB3, text: str
    ) -> None:
        """The message is part of the public result, word for word."""
        assert HistoricalQuotesResultFormatter.generate_message(result) == text

    def test_generate_message_formats_large_numbers(self):
        result = _public_result(
            total_records=1500000, success_count=50, total_files=50
        )

        message = HistoricalQuotesResultFormatter.generate_message(result)

        assert '1,500,000' in message

    def test_generate_message_with_zero_records(self):
        result = _public_result(total_records=0)

        message = HistoricalQuotesResultFormatter.generate_message(result)

        assert 'Successfully extracted 0 records' in message

    def test_generate_message_with_single_file(self):
        result = _public_result(success_count=1, total_files=1)

        message = HistoricalQuotesResultFormatter.generate_message(result)

        assert message == (
            'Successfully extracted 10,000 records from 1 files. '
            'Saved to: /output.parquet'
        )

    def test_generate_message_with_all_files_failed(self):
        result = _public_result(
            success=False,
            error_count=5,
            total_records=0,
            success_count=0,
            total_files=5,
            output_file='',
        )

        message = HistoricalQuotesResultFormatter.generate_message(result)

        assert 'Extraction completed with errors' in message
        assert 'Processed 0/5 files' in message
        assert 'Errors: 5' in message

    @pytest.mark.parametrize(
        ('integrity', 'succeeded'),
        [
            pytest.param(_integrity(), True, id='passed'),
            pytest.param(
                _integrity('failed', selection_complete=True),
                False,
                id='failed',
            ),
            pytest.param(
                _integrity('not_run', selection_complete=True),
                False,
                id='not-run',
            ),
            pytest.param(
                _integrity(selection_complete=False),
                False,
                id='selection-incomplete',
            ),
            pytest.param(
                _integrity(missing_years=[2024]), False, id='missing-year'
            ),
        ],
    )
    def test_determine_success_follows_the_integrity_report(
        self, integrity: B3IntegrityReport, succeeded: bool
    ) -> None:
        """Each condition fails the extraction alone, even if the rest hold."""
        success = HistoricalQuotesResultFormatter.determine_success(integrity)

        assert success is succeeded

    def test_enrich_result_adds_success_flag(self):
        result = _raw_result()

        enriched = HistoricalQuotesResultFormatter.enrich_result(result)

        assert 'success' in enriched
        assert enriched['success'] is True

    def test_enrich_result_adds_message(self):
        result = _raw_result()

        enriched = HistoricalQuotesResultFormatter.enrich_result(result)

        assert 'message' in enriched
        assert isinstance(enriched['message'], str)
        assert enriched['message'] == (
            'Successfully extracted 10,000 records from 5 files. '
            'Saved to: /output.parquet'
        )

    def test_enrich_result_preserves_original_data(self):
        result = _raw_result(
            error_count=2,
            total_records=8000,
            success_count=3,
            total_files=5,
            output_file='/output.parquet',
        )

        enriched = HistoricalQuotesResultFormatter.enrich_result(result)

        assert enriched['error_count'] == 2
        assert enriched['total_records'] == 8000
        assert enriched['success_count'] == 3
        assert enriched['total_files'] == 5
        assert enriched['output_file'] == '/output.parquet'
        assert {field: enriched[field] for field in result} == result

    def test_enrich_result_returns_exactly_the_public_contract(self) -> None:
        """The public result has every declared field in a stable order."""
        enriched = HistoricalQuotesResultFormatter.enrich_result(_raw_result())

        assert list(enriched) == PUBLIC_FIELDS
        assert set(PUBLIC_FIELDS) == ExtractionResultB3.__required_keys__

    def test_enrich_result_with_errors(self):
        result = _failed_raw_result(
            error_count=3,
            total_records=7000,
            success_count=7,
            total_files=10,
        )

        enriched = HistoricalQuotesResultFormatter.enrich_result(result)

        assert enriched['success'] is False
        assert 'Extraction completed with errors' in enriched['message']

    def test_enrich_result_follows_integrity_over_error_count(self) -> None:
        """A failed integrity check fails the extraction with no errors."""
        result = _raw_result(integrity=_integrity('failed'))

        enriched = HistoricalQuotesResultFormatter.enrich_result(result)

        assert enriched['success'] is False
        assert enriched['message'].startswith('Extraction completed with')

    def test_enrich_result_marks_merge_failure_as_unsuccessful(self):
        result = _failed_raw_result(
            error_count=1,
            total_records=0,
            success_count=2,
            total_files=2,
            errors={'MERGE': 'merge broke'},
        )

        enriched = HistoricalQuotesResultFormatter.enrich_result(result)

        assert enriched['success'] is False
        assert 'Extraction completed with errors' in enriched['message']

    @pytest.mark.parametrize('field', RAW_FIELDS)
    def test_enrich_result_rejects_a_raw_result_without_a_field(
        self, field: str
    ) -> None:
        """A producer that drops a field fails instead of reporting success."""
        result = _raw_result()
        del result[field]

        with pytest.raises(KeyError, match=field):
            HistoricalQuotesResultFormatter.enrich_result(result)

    def test_enrich_result_builds_a_new_result(self) -> None:
        result = _raw_result()

        enriched = HistoricalQuotesResultFormatter.enrich_result(result)

        assert enriched is not result
        assert 'success' not in result

    def test_enrich_result_minimal_data(self):
        result = _failed_raw_result(
            total_files=0,
            success_count=0,
            error_count=1,
            total_records=0,
            errors={'catalog': 'No matching COTAHIST input files were found'},
        )

        enriched = HistoricalQuotesResultFormatter.enrich_result(result)

        assert enriched['success'] is False
        assert enriched['message'] == (
            'Extraction completed with errors. Processed 0/0 files. '
            'Extracted 0 records. Errors: 1'
        )

    def test_generate_message_includes_all_required_info(self):
        result = _public_result(
            success=False,
            error_count=1,
            total_records=25000,
            success_count=4,
            total_files=5,
            output_file='',
        )

        message = HistoricalQuotesResultFormatter.generate_message(result)

        assert 'Extracted 25,000 records.' in message
        assert 'Processed 4/' in message
        assert '/5 files.' in message
        assert message.endswith('Errors: 1')

    def test_generate_message_with_very_large_numbers(self):
        result = _public_result(
            total_records=999999999, success_count=100, total_files=100
        )

        message = HistoricalQuotesResultFormatter.generate_message(result)

        assert '999,999,999' in message

    def test_enrich_result_does_not_modify_errors_field(self):
        result = _failed_raw_result(
            error_count=2,
            total_records=8000,
            success_count=3,
            total_files=5,
            errors={'file1.zip': 'Error 1', 'file2.zip': 'Error 2'},
        )

        enriched = HistoricalQuotesResultFormatter.enrich_result(result)

        assert 'errors' in enriched
        assert enriched['errors'] == {
            'file1.zip': 'Error 1',
            'file2.zip': 'Error 2',
        }

    def test_generate_message_output_file_path_variations(self):
        result1 = _public_result(output_file='/absolute/path/file.parquet')

        result2 = _public_result(output_file='relative/path/file.parquet')

        message1 = HistoricalQuotesResultFormatter.generate_message(result1)
        message2 = HistoricalQuotesResultFormatter.generate_message(result2)

        assert '/absolute/path/file.parquet' in message1
        assert 'relative/path/file.parquet' in message2
