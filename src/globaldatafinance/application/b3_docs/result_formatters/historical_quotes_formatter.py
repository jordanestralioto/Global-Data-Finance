"""Public ``success`` flag and ``message`` of a B3 historical quotes result."""

from typing import Any

from ..types import B3IntegrityReport, ExtractionResultB3


class HistoricalQuotesResultFormatter:
    """Complete a raw B3 extraction result with ``success`` and ``message``."""

    @staticmethod
    def determine_success(integrity: B3IntegrityReport) -> bool:
        """Return whether the extraction published every selected quote.

        Args:
            integrity: The integrity report of the extraction.

        Returns:
            ``True`` when the integrity check passed, every selected quote was
            written and verified, and no requested year is missing.
        """
        return (
            integrity['status'] == 'passed'
            and integrity['selection_complete']
            and not integrity['missing_years']
        )

    @staticmethod
    def generate_message(result: ExtractionResultB3) -> str:
        """Return the message that describes the outcome of ``result``.

        Args:
            result: The public result, with ``success`` already decided.

        Returns:
            The totals and the output file of a successful extraction, or
            the processed files, records, and error count of a failed one.
        """
        if result['success']:
            return (
                f'Successfully extracted {result["total_records"]:,} records '
                f'from {result["success_count"]} files. '
                f'Saved to: {result["output_file"]}'
            )
        return (
            f'Extraction completed with errors. '
            f'Processed {result["success_count"]}/'
            f'{result["total_files"]} files. '
            f'Extracted {result["total_records"]:,} records. '
            f'Errors: {result["error_count"]}'
        )

    @staticmethod
    def enrich_result(result: dict[str, Any]) -> ExtractionResultB3:
        """Return the public result of one extraction.

        Args:
            result: Every ``ExtractionResultB3`` field except ``success`` and
                ``message``, as the extraction service and the facade fill
                it.

        Returns:
            A new public result whose ``success`` follows the integrity
            report and whose ``message`` describes the outcome.
        """
        public: ExtractionResultB3 = {
            'total_files': result['total_files'],
            'success_count': result['success_count'],
            'error_count': result['error_count'],
            'total_records': result['total_records'],
            'errors': result['errors'],
            'output_file': result['output_file'],
            'schema_version': result['schema_version'],
            'integrity': result['integrity'],
            'assets': result['assets'],
            'processing_mode': result['processing_mode'],
            'elapsed_time': result['elapsed_time'],
            'success': HistoricalQuotesResultFormatter.determine_success(
                result['integrity']
            ),
            'message': '',
        }
        public['message'] = HistoricalQuotesResultFormatter.generate_message(
            public
        )
        return public
