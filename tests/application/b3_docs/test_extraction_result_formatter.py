import io
import sys
from typing import cast

import pytest

from globaldatafinance.application.b3_docs.extraction_result_formatter import (
    ExtractionResultFormatter,
)
from globaldatafinance.application.b3_docs.types import ExtractionResultB3
from tests.support.console import TerminalStream, legacy_code_page_stdout

pytestmark = pytest.mark.unit

RULE = '━' * 78
FAILURE_ERRORS = {
    'COTAHIST_A2022.TXT': 'ExtractionError: truncated record',
    'COTAHIST_A2023.TXT': 'ExtractionError: unexpected trailer',
}


def _result(**changes: object) -> ExtractionResultB3:
    """Return a published extraction with ``changes`` applied."""
    published: dict[str, object] = {
        'success': True,
        'message': 'Successfully extracted 50,000 records from 2 files.',
        'total_files': 2,
        'success_count': 2,
        'error_count': 0,
        'total_records': 50000,
        'output_file': '/data/quotes.parquet',
        'errors': {},
        'assets': ['ações', 'etf'],
        'processing_mode': 'fast',
        'elapsed_time': 10.54,
        'schema_version': 2,
        'integrity': {'status': 'passed'},
    }
    return cast(ExtractionResultB3, published | changes)


def _failed_result(errors: dict[str, str] | None = None) -> ExtractionResultB3:
    """Return a failed extraction, which publishes no file."""
    errors = FAILURE_ERRORS if errors is None else errors
    return _result(
        success=False,
        message='Extraction completed with errors.',
        success_count=0,
        error_count=len(errors),
        total_records=0,
        output_file='',
        errors=errors,
        integrity={'status': 'failed'},
    )


class TestExtractionResultFormatter:
    def test_initialization_with_colors_enabled(self):
        formatter = ExtractionResultFormatter(use_colors=True)
        assert formatter.use_colors is True

    def test_initialization_with_colors_disabled(self):
        formatter = ExtractionResultFormatter(use_colors=False)
        assert formatter.use_colors is False

    def test_initialization_default_follows_the_console(self):
        formatter = ExtractionResultFormatter()
        assert formatter.use_colors is None

    @pytest.mark.parametrize(
        ('stream', 'no_color', 'colored'),
        [
            pytest.param(TerminalStream, None, True, id='terminal'),
            pytest.param(
                TerminalStream, '1', False, id='terminal-with-no-color'
            ),
            pytest.param(io.StringIO, None, False, id='redirected'),
        ],
    )
    def test_default_colors_follow_the_console(
        self,
        monkeypatch: pytest.MonkeyPatch,
        stream: type[io.StringIO],
        no_color: str | None,
        colored: bool,
    ) -> None:
        """Redirected output and NO_COLOR never receive ANSI codes."""
        output = stream()
        monkeypatch.setattr(sys, 'stdout', output)
        monkeypatch.delenv('TERM', raising=False)
        if no_color is None:
            monkeypatch.delenv('NO_COLOR', raising=False)
        else:
            monkeypatch.setenv('NO_COLOR', no_color)

        ExtractionResultFormatter().print_result(_result())

        assert 'B3 Historical Quotes Extraction' in output.getvalue()
        assert ('\033[' in output.getvalue()) is colored

    def test_colorize_applies_color_when_enabled(self):
        formatter = ExtractionResultFormatter(use_colors=True)
        result = formatter._colorize('test', formatter.GREEN)
        assert formatter.GREEN in result
        assert formatter.RESET in result
        assert 'test' in result

    def test_colorize_returns_plain_text_when_disabled(self):
        formatter = ExtractionResultFormatter(use_colors=False)
        result = formatter._colorize('test', formatter.GREEN)
        assert result == 'test'
        assert formatter.GREEN not in result
        assert formatter.RESET not in result

    def test_published_extraction_summary(self) -> None:
        """A published extraction shows its totals and its Parquet file."""
        formatter = ExtractionResultFormatter(use_colors=False)

        summary = formatter.format_result(_result())

        assert summary.split('\n') == [
            '',
            '📊 B3 Historical Quotes Extraction',
            RULE,
            '✓ Extraction completed successfully!',
            '',
            '📈 Summary:',
            '  • Processed files: 2',
            '  • Total records: 50,000',
            '  • Asset classes: ações, etf',
            '  • Processing mode: fast',
            '  • Elapsed time: 10.5s',
            '',
            '💾 Generated file:',
            '  /data/quotes.parquet',
        ]

    def test_failed_extraction_summary(self) -> None:
        """A failed extraction lists each error in the order received."""
        formatter = ExtractionResultFormatter(use_colors=False)

        summary = formatter.format_result(_failed_result())

        assert summary.split('\n') == [
            '',
            '📊 B3 Historical Quotes Extraction',
            RULE,
            '✗ Extraction failed.',
            '',
            '📈 Summary:',
            '  • Processed files: 0',
            '  • Total records: 0',
            '  • Asset classes: ações, etf',
            '  • Processing mode: fast',
            '  • Elapsed time: 10.5s',
            '',
            '⚠️ Error details:',
            '  • COTAHIST_A2022.TXT',
            '    Error: ExtractionError: truncated record',
            '  • COTAHIST_A2023.TXT',
            '    Error: ExtractionError: unexpected trailer',
        ]

    def test_failed_extraction_names_no_generated_file(self) -> None:
        """A failure publishes nothing, so no empty file section appears."""
        formatter = ExtractionResultFormatter(use_colors=False)

        summary = formatter.format_result(_failed_result())

        assert 'Generated file' not in summary

    @pytest.mark.parametrize(
        ('result', 'status', 'color'),
        [
            pytest.param(
                _result(),
                '✓ Extraction completed successfully!',
                'GREEN',
                id='published',
            ),
            pytest.param(
                _failed_result(), '✗ Extraction failed.', 'RED', id='failed'
            ),
        ],
    )
    def test_status_color_follows_the_outcome(
        self, result: ExtractionResultB3, status: str, color: str
    ) -> None:
        """Only a published extraction is green; every failure is red."""
        formatter = ExtractionResultFormatter(use_colors=True)
        bold, reset = formatter.BOLD, formatter.RESET

        lines = formatter.format_result(result).split('\n')

        assert lines[3] == f'{bold}{getattr(formatter, color)}{status}{reset}'

    def test_error_label_is_red(self) -> None:
        formatter = ExtractionResultFormatter(use_colors=True)
        label = f'{formatter.RED}Error:{formatter.RESET}'

        lines = formatter.format_result(_failed_result()).split('\n')

        assert f'    {label} ExtractionError: truncated record' in lines

    def test_print_result_writes_the_formatted_summary(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        formatter = ExtractionResultFormatter(use_colors=False)

        formatter.print_result(_failed_result())

        captured = capsys.readouterr()
        assert captured.out == formatter.format_result(_failed_result()) + '\n'
        assert captured.err == ''

    def test_print_result_with_successful_extraction(self, capsys):
        formatter = ExtractionResultFormatter(use_colors=False)
        result = _result(
            total_files=10,
            success_count=10,
            output_file='/path/to/output.parquet',
        )
        formatter.print_result(result)
        captured = capsys.readouterr()
        assert 'Extraction completed successfully!' in captured.out
        assert '/path/to/output.parquet' in captured.out

    def test_print_result_with_errors(self, capsys):
        formatter = ExtractionResultFormatter(use_colors=False)
        result = _failed_result(
            errors={
                'file1.zip': 'Corrupted file',
                'file2.zip': 'Network timeout',
            },
        )
        formatter.print_result(result)
        captured = capsys.readouterr()
        assert 'Extraction failed.' in captured.out
        assert 'file1.zip' in captured.out
        assert 'Corrupted file' in captured.out

    def test_print_result_displays_header(self, capsys):
        formatter = ExtractionResultFormatter(use_colors=False)
        formatter.print_result(_result())
        captured = capsys.readouterr()
        assert '📊 B3 Historical Quotes Extraction' in captured.out
        assert RULE in captured.out

    def test_print_result_displays_statistics_section(self, capsys):
        formatter = ExtractionResultFormatter(use_colors=False)
        formatter.print_result(_result(total_files=8, success_count=8))
        captured = capsys.readouterr()
        assert '📈 Summary:' in captured.out
        assert '  • Processed files: 8' in captured.out

    def test_print_result_shows_error_details_for_dict_errors(self, capsys):
        formatter = ExtractionResultFormatter(use_colors=False)
        result = _failed_result(
            errors={
                '/path/to/file1.zip': 'Connection timeout',
                '/path/to/file2.zip': 'Invalid data',
            },
        )
        formatter.print_result(result)
        captured = capsys.readouterr()
        assert captured.out.splitlines()[-4:] == [
            '  • /path/to/file1.zip',
            '    Error: Connection timeout',
            '  • /path/to/file2.zip',
            '    Error: Invalid data',
        ]

    def test_print_result_formats_large_record_count(self, capsys):
        formatter = ExtractionResultFormatter(use_colors=False)
        formatter.print_result(_result(total_records=1500000))
        captured = capsys.readouterr()
        assert '  • Total records: 1,500,000' in captured.out

    def test_print_result_handles_zero_records(self, capsys):
        formatter = ExtractionResultFormatter(use_colors=False)
        formatter.print_result(_result(total_records=0))
        captured = capsys.readouterr()
        assert '✓ Extraction completed successfully!' in captured.out
        assert '  • Total records: 0' in captured.out

    def test_print_result_with_colors_contains_ansi_codes(self, capsys):
        formatter = ExtractionResultFormatter(use_colors=True)
        formatter.print_result(_result())
        captured = capsys.readouterr()
        assert '\033[' in captured.out

    def test_print_result_without_colors_no_ansi_codes(self, capsys):
        formatter = ExtractionResultFormatter(use_colors=False)
        formatter.print_result(_result())
        captured = capsys.readouterr()
        assert '\033[' not in captured.out

    def test_print_result_survives_legacy_code_page(self) -> None:
        """Unsupported symbols degrade so the summary still prints."""
        result = _result(
            success_count=1,
            total_records=2,
            output_file='quotes.parquet',
            assets=['ações'],
            elapsed_time=1.0,
        )

        with legacy_code_page_stdout() as written:
            ExtractionResultFormatter(use_colors=False).print_result(result)

        output = written()
        assert '? B3 Historical Quotes Extraction' in output
        assert '? Extraction completed successfully!' in output
        assert 'Asset classes: ações' in output
        assert 'quotes.parquet' in output
