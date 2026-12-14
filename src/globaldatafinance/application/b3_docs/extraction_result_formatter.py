"""Console summary of a B3 historical quotes extraction.

``HistoricalQuotesB3`` prints this summary after an extraction when
``verbose`` is true: the outcome, the totals, the published Parquet file, if
any, and each error with its message.
"""

from ...core.utils.console import console_supports_color, print_console
from .types import ExtractionResultB3


class ExtractionResultFormatter:
    """Render an :class:`ExtractionResultB3` as a console summary."""

    GREEN = '\033[92m'
    RED = '\033[91m'
    BLUE = '\033[94m'
    CYAN = '\033[96m'
    BOLD = '\033[1m'
    RESET = '\033[0m'
    RULE = '━' * 78

    def __init__(self, use_colors: bool | None = None) -> None:
        """Initialize the formatter.

        Args:
            use_colors: ``True`` or ``False`` turns ANSI colors on or off.
                ``None`` colors only a Jupyter kernel or a terminal whose
                ``TERM`` is not ``dumb``, and never while ``NO_COLOR`` is
                set.
        """
        self.use_colors = use_colors

    def format_result(self, result: ExtractionResultB3) -> str:
        """Return the summary of one extraction.

        Args:
            result: The extraction to summarize.

        Returns:
            The summary, starting with a blank line, with its sections
            separated by one blank line.
        """
        sections = (
            self._header(result),
            self._summary(result),
            self._published_file(result),
            self._errors(result),
        )
        return '\n' + '\n\n'.join(
            '\n'.join(section) for section in sections if section
        )

    def print_result(self, result: ExtractionResultB3) -> None:
        """Print the summary of one extraction to standard output.

        Args:
            result: The extraction to summarize.
        """
        print_console(self.format_result(result))

    def _colorize(self, text: str, color: str) -> str:
        """Wrap ``text`` in an ANSI color when colors are enabled."""
        enabled = (
            console_supports_color()
            if self.use_colors is None
            else self.use_colors
        )
        return f'{color}{text}{self.RESET}' if enabled else text

    def _header(self, result: ExtractionResultB3) -> list[str]:
        """Return the title, the rule, and the outcome."""
        if result['success']:
            status = self._colorize(
                '✓ Extraction completed successfully!', self.BOLD + self.GREEN
            )
        else:
            status = self._colorize(
                '✗ Extraction failed.', self.BOLD + self.RED
            )
        return [
            self._colorize(
                '📊 B3 Historical Quotes Extraction', self.BOLD + self.CYAN
            ),
            self.RULE,
            status,
        ]

    def _summary(self, result: ExtractionResultB3) -> list[str]:
        """Return the totals and the options of the extraction."""
        return [
            self._colorize('📈 Summary:', self.BOLD + self.BLUE),
            f'  • Processed files: {result["success_count"]}',
            f'  • Total records: {result["total_records"]:,}',
            f'  • Asset classes: {", ".join(result["assets"])}',
            f'  • Processing mode: {result["processing_mode"]}',
            f'  • Elapsed time: {result["elapsed_time"]:.1f}s',
        ]

    def _published_file(self, result: ExtractionResultB3) -> list[str]:
        """Return the published Parquet file; nothing when none was written."""
        if not result['output_file']:
            return []
        return [
            self._colorize('💾 Generated file:', self.BOLD + self.BLUE),
            f'  {result["output_file"]}',
        ]

    def _errors(self, result: ExtractionResultB3) -> list[str]:
        """Return each error with its message; nothing without errors."""
        if not result['errors']:
            return []
        label = self._colorize('Error:', self.RED)
        lines = [self._colorize('⚠️ Error details:', self.BOLD + self.RED)]
        for source, message in result['errors'].items():
            lines.append(f'  • {source}')
            lines.append(f'    {label} {message}')
        return lines
