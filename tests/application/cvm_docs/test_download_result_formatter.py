import io
import sys

import pytest

from globaldatafinance.application.cvm_docs.download_result_formatter import (
    DownloadResultFormatter,
)
from globaldatafinance.brazil.cvm.ingestion.models import (
    DownloadFailureCVM,
    DownloadResultCVM,
    FailureKind,
)
from tests.support.console import TerminalStream, legacy_code_page_stdout

pytestmark = pytest.mark.unit


class TestDownloadResultFormatter:
    def test_initialization_with_colors_enabled(self):
        formatter = DownloadResultFormatter(use_colors=True)
        assert formatter.use_colors is True

    def test_initialization_with_colors_disabled(self):
        formatter = DownloadResultFormatter(use_colors=False)
        assert formatter.use_colors is False

    def test_initialization_default_follows_the_console(self):
        formatter = DownloadResultFormatter()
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
        monkeypatch.setattr(sys, 'stdout', stream())
        monkeypatch.delenv('TERM', raising=False)
        if no_color is None:
            monkeypatch.delenv('NO_COLOR', raising=False)
        else:
            monkeypatch.setenv('NO_COLOR', no_color)
        result = DownloadResultCVM()
        result.add_success_downloads('DFP_2023')

        output = DownloadResultFormatter().format_result(result)

        assert ('\033[' in output) is colored

    def test_colorize_applies_color_when_enabled(self):
        formatter = DownloadResultFormatter(use_colors=True)
        result = formatter._colorize('test', formatter.GREEN)
        assert formatter.GREEN in result
        assert formatter.RESET in result
        assert 'test' in result

    def test_colorize_returns_plain_text_when_disabled(self):
        formatter = DownloadResultFormatter(use_colors=False)
        result = formatter._colorize('test', formatter.GREEN)
        assert result == 'test'
        assert formatter.GREEN not in result

    def test_format_result_all_successful(self):
        formatter = DownloadResultFormatter(use_colors=False)
        result = DownloadResultCVM()
        result.add_success_downloads('DFP_2023.zip')
        result.add_success_downloads('ITR_2023.zip')
        output = formatter.format_result(result)
        assert 'Documents downloaded successfully!' in output
        assert 'Summary:' in output
        assert 'Total files: 2' in output
        assert 'Success: 2' in output
        assert 'CVM Documents Download' in output

    def test_format_result_with_failures(self):
        formatter = DownloadResultFormatter(use_colors=False)
        result = DownloadResultCVM()
        result.add_success_downloads('DFP_2023.zip')
        result.add_error_downloads('ITR_2023.zip', 'Connection timeout')
        output = formatter.format_result(result)
        assert 'Download completed with some errors.' in output
        assert 'Errors:' in output
        assert 'ITR - 2023.zip' in output
        assert 'Connection timeout' in output
        assert 'Summary:' in output
        assert 'Success: 1' in output
        assert 'Errors: 1' in output

    def test_format_result_only_failures(self):
        formatter = DownloadResultFormatter(use_colors=False)
        result = DownloadResultCVM()
        result.add_error_downloads('DFP_2023.zip', 'Network error')
        result.add_error_downloads('ITR_2023.zip', 'File not found')
        output = formatter.format_result(result)
        assert 'Document download failed.' in output
        assert 'Errors:' in output
        assert 'DFP - 2023.zip' in output
        assert 'ITR - 2023.zip' in output
        assert 'Network error' in output
        assert 'File not found' in output
        assert 'Summary:' in output
        assert 'Success: 0' in output
        assert 'Errors: 2' in output

    def test_format_result_displays_header(self):
        formatter = DownloadResultFormatter(use_colors=False)
        result = DownloadResultCVM()
        result.add_success_downloads('DFP_2023.zip')
        output = formatter.format_result(result)
        assert 'CVM Documents Download' in output
        assert (
            '━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━'
            in output
        )

    def test_format_result_empty_result(self):
        """Planning no file, as VLMO before 2018 does, is not a failure."""
        formatter = DownloadResultFormatter(use_colors=False)
        result = DownloadResultCVM()
        output = formatter.format_result(result)
        assert 'CVM Documents Download' in output
        assert 'No files matched the requested documents and years.' in output
        assert 'Document download failed.' not in output

    def test_format_result_multiple_failures(self):
        formatter = DownloadResultFormatter(use_colors=False)
        result = DownloadResultCVM()
        result.add_success_downloads('DFP_2022.zip')
        result.add_error_downloads('ITR_2022.zip', 'Network error')
        result.add_error_downloads('FCA_2022.zip', 'File corrupted')
        result.add_error_downloads('FRE_2022.zip', 'Timeout')
        output = formatter.format_result(result)
        assert 'Download completed with some errors.' in output
        assert 'Errors:' in output
        assert 'ITR - 2022.zip' in output
        assert 'Network error' in output
        assert 'FCA - 2022.zip' in output
        assert 'File corrupted' in output
        assert 'FRE - 2022.zip' in output
        assert 'Timeout' in output

    def test_format_result_with_colors_contains_ansi_codes(self):
        formatter = DownloadResultFormatter(use_colors=True)
        result = DownloadResultCVM()
        result.add_success_downloads('DFP_2023.zip')
        output = formatter.format_result(result)
        assert '\033[' in output

    def test_format_result_without_colors_no_ansi_codes(self):
        formatter = DownloadResultFormatter(use_colors=False)
        result = DownloadResultCVM()
        result.add_success_downloads('DFP_2023.zip')
        output = formatter.format_result(result)
        assert '\033[' not in output

    def test_print_result_calls_format_and_prints(self, capsys):
        formatter = DownloadResultFormatter(use_colors=False)
        result = DownloadResultCVM()
        result.add_success_downloads('DFP_2023.zip')
        formatter.print_result(result)
        captured = capsys.readouterr()
        assert 'CVM Documents Download' in captured.out
        assert 'Documents downloaded successfully!' in captured.out

    def test_print_result_with_errors(self, capsys):
        formatter = DownloadResultFormatter(use_colors=False)
        result = DownloadResultCVM()
        result.add_success_downloads('DFP_2023.zip')
        result.add_error_downloads('ITR_2023.zip', 'Error')
        formatter.print_result(result)
        captured = capsys.readouterr()
        assert 'CVM Documents Download' in captured.out
        assert 'Download completed with some errors.' in captured.out

    def test_color_constants_are_defined(self):
        formatter = DownloadResultFormatter()
        assert hasattr(formatter, 'GREEN')
        assert hasattr(formatter, 'RED')
        assert hasattr(formatter, 'YELLOW')
        assert hasattr(formatter, 'BOLD')
        assert hasattr(formatter, 'RESET')

    def test_format_result_preserves_newlines(self):
        formatter = DownloadResultFormatter(use_colors=False)
        result = DownloadResultCVM()
        result.add_success_downloads('file.zip')
        output = formatter.format_result(result)
        assert '\n' in output
        assert output.count('\n') > 3

    def test_format_result_summary_calculation_accuracy(self):
        formatter = DownloadResultFormatter(use_colors=False)
        result = DownloadResultCVM()
        for i in range(7):
            result.add_success_downloads(f'success_{i}.zip')
        for i in range(3):
            result.add_error_downloads(f'error_{i}.zip', f'Error {i}')
        output = formatter.format_result(result)
        assert 'Total files: 10' in output
        assert 'Success: 7' in output
        assert 'Errors: 3' in output

    def test_format_result_displays_error_indicators(self):
        formatter = DownloadResultFormatter(use_colors=False)
        result = DownloadResultCVM()
        result.add_error_downloads('file.zip', 'Test error')
        output = formatter.format_result(result)
        assert '•' in output

    def test_print_result_survives_legacy_code_page(self) -> None:
        """A finished download summary cannot fail after the work is done."""
        result = DownloadResultCVM()
        result.add_success_downloads('DFP_2023.zip')
        result.add_error_downloads('ITR_2023.zip', 'Connection timeout')

        with legacy_code_page_stdout() as written:
            DownloadResultFormatter(use_colors=False).print_result(result)

        output = written()
        assert 'Download completed with some errors.' in output
        assert 'ITR - 2023.zip' in output
        assert 'Connection timeout' in output
        assert 'Success: 1' in output

    def test_format_result_renders_the_complete_summary(self) -> None:
        """The whole layout is pinned, not only fragments of it."""
        result = DownloadResultCVM(elapsed_time=2.5)
        result.add_success_downloads('DFP_2023')
        result.add_failure(
            'ITR_2023',
            DownloadFailureCVM(kind=FailureKind.NETWORK, message='HTTP 503'),
        )

        output = DownloadResultFormatter(use_colors=False).format_result(
            result
        )

        assert output == '\n'.join(
            [
                '',
                '📥 CVM Documents Download',
                '━' * 78,
                '⚠ Download completed with some errors.',
                '',
                '📊 Summary:',
                '  • Total files: 2',
                '  • Success: 1',
                '  • Errors: 1',
                '  • Elapsed time: 2.5s',
                '',
                '📁 Downloaded files:',
                '  ✓ DFP - 2023',
                '',
                '❌ Errors:',
                '  ✗ ITR - 2023',
                '    └─ Error (network): HTTP 503',
            ]
        )

    def test_format_result_shows_each_failure_kind(self) -> None:
        """A failure tells whether downloading it again can help."""
        result = DownloadResultCVM()
        result.add_failure(
            'ITR_2023',
            DownloadFailureCVM(kind=FailureKind.NETWORK, message='timeout'),
        )
        result.add_failure(
            'FRE_2023',
            DownloadFailureCVM(
                kind=FailureKind.CONTENT,
                message='CRC mismatch',
                member='fre_cia_aberta_2023.csv',
            ),
        )

        output = DownloadResultFormatter(use_colors=False).format_result(
            result
        )

        assert '    └─ Error (network): timeout' in output
        assert '    └─ Error (content): CRC mismatch' in output

    def test_format_result_separates_sections_with_one_blank_line(
        self,
    ) -> None:
        """A run without downloads goes straight from summary to errors."""
        result = DownloadResultCVM()
        result.add_error_downloads('ITR_2023', 'Disk full')

        output = DownloadResultFormatter(use_colors=False).format_result(
            result
        )

        assert '\n\n\n' not in output
        assert 'Elapsed time: 0.0s\n\n❌ Errors:' in output

    def test_format_result_leaves_zero_counts_uncolored(self) -> None:
        """Only a nonzero count carries a color code."""
        result = DownloadResultCVM()
        result.add_success_downloads('DFP_2023')

        output = DownloadResultFormatter(use_colors=True).format_result(result)

        assert '  • Errors: 0\n' in output
        assert f'  • Success: {DownloadResultFormatter.GREEN}1' in output
