"""Console summary of a CVM download run.

``FundamentalStocksDataCVM`` prints this summary after each download: the run
status, the totals, each downloaded document, and each failed document with
its failure kind and message.
"""

from ...brazil.cvm.ingestion.models import DownloadResultCVM
from ...core.utils.console import console_supports_color, print_console


def _display_name(item: str) -> str:
    """Show a ``DOC_YEAR`` download key as ``DOC - YEAR``."""
    document, _, year = item.rpartition('_')
    return f'{document} - {year}' if document else item


class DownloadResultFormatter:
    """Render a :class:`DownloadResultCVM` as a console summary."""

    GREEN = '\033[92m'
    RED = '\033[91m'
    YELLOW = '\033[93m'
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

    def format_result(self, result: DownloadResultCVM) -> str:
        """Return the summary of one download run.

        Args:
            result: The download run to summarize.

        Returns:
            The summary, starting with a blank line, with its sections
            separated by one blank line.
        """
        sections = (
            self._header(result),
            self._summary(result),
            self._downloaded(result),
            self._failed(result),
        )
        return '\n' + '\n\n'.join(
            '\n'.join(section) for section in sections if section
        )

    def print_result(self, result: DownloadResultCVM) -> None:
        """Print the summary of one download run to standard output.

        Args:
            result: The download run to summarize.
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

    def _count(self, value: int, color: str) -> str:
        """Color a nonzero count; a zero count stays plain."""
        return self._colorize(str(value), color) if value else str(value)

    def _header(self, result: DownloadResultCVM) -> list[str]:
        """Return the title, the rule, and the run status."""
        return [
            self._colorize('📥 CVM Documents Download', self.BOLD),
            self._colorize(self.RULE, self.BOLD),
            self._status(result),
        ]

    def _status(self, result: DownloadResultCVM) -> str:
        """Classify the whole run in one line."""
        succeeded = result.success_count_downloads
        failed = result.error_count_downloads
        if failed and succeeded:
            return self._colorize(
                '⚠ Download completed with some errors.', self.YELLOW
            )
        if failed:
            return self._colorize('✗ Document download failed.', self.RED)
        if succeeded:
            return self._colorize(
                '✓ Documents downloaded successfully!', self.GREEN
            )
        return self._colorize(
            '⚠ No files matched the requested documents and years.',
            self.YELLOW,
        )

    def _summary(self, result: DownloadResultCVM) -> list[str]:
        """Return the totals of the run."""
        succeeded = result.success_count_downloads
        failed = result.error_count_downloads
        return [
            self._colorize('📊 Summary:', self.BOLD),
            f'  • Total files: {succeeded + failed}',
            f'  • Success: {self._count(succeeded, self.GREEN)}',
            f'  • Errors: {self._count(failed, self.RED)}',
            f'  • Elapsed time: {result.elapsed_time:.1f}s',
        ]

    def _downloaded(self, result: DownloadResultCVM) -> list[str]:
        """Return each downloaded document; nothing when none succeeded."""
        if not result.successful_downloads:
            return []
        mark = self._colorize('✓', self.GREEN)
        return [
            self._colorize('📁 Downloaded files:', self.BOLD),
            *(
                f'  {mark} {_display_name(item)}'
                for item in result.successful_downloads
            ),
        ]

    def _failed(self, result: DownloadResultCVM) -> list[str]:
        """Return each failed document with its failure kind and message."""
        if not result.failed_downloads:
            return []
        mark = self._colorize('✗', self.RED)
        lines = [self._colorize('❌ Errors:', self.BOLD)]
        for item, message in result.failed_downloads.items():
            kind = result.failures[item].kind.value
            lines.append(f'  {mark} {_display_name(item)}')
            lines.append(f'    └─ Error ({kind}): {message}')
        return lines
