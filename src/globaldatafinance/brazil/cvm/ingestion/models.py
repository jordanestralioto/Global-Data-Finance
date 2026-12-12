"""Results shared by CVM archive ingestion operations."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path


class FailureKind(StrEnum):
    """Where one failed CVM download item went wrong.

    ``NETWORK`` means the complete archive was not received. ``CONTENT``
    means the archive arrived whole and its own bytes are defective, so the
    same bytes fail the same way again. ``LOCAL`` covers the filesystem, the
    destination, post-write verification, and every unexpected failure.
    """

    NETWORK = 'network'
    CONTENT = 'content'
    LOCAL = 'local'


@dataclass(frozen=True)
class DownloadFailureCVM:
    """Structured failure of one ``{DOC}_{YEAR}`` download item.

    Attributes:
        kind: Failure classification.
        message: The same text recorded in ``failed_downloads``. Content
            messages are deterministic: they contain only facts from the
            archive bytes and its final basename.
        member: CSV member that holds a content defect, as recorded in
            ``cvm.source-member``; ``None`` for archive-wide defects.
        retry_after_seconds: Wait requested by the server through
            ``Retry-After``; network failures only.
        http_status: HTTP status of a rejected response; network failures
            only.
    """

    kind: FailureKind
    message: str
    member: str | None = None
    retry_after_seconds: float | None = None
    http_status: int | None = None

    def __post_init__(self) -> None:
        """Reject values that contradict the failure contract."""
        object.__setattr__(self, 'kind', FailureKind(self.kind))
        if not isinstance(self.message, str):
            raise TypeError('message must be a string')
        if self.member is not None:
            if not isinstance(self.member, str) or not self.member:
                raise ValueError('member must be a non-empty string or None')
            if self.kind is not FailureKind.CONTENT:
                raise ValueError('member is only valid for content failures')
        if self.retry_after_seconds is not None:
            object.__setattr__(
                self,
                'retry_after_seconds',
                _validated_wait(self.retry_after_seconds),
            )
        if self.http_status is not None and (
            isinstance(self.http_status, bool)
            or not isinstance(self.http_status, int)
            or not 100 <= self.http_status <= 599
        ):
            raise ValueError('http_status must be an HTTP status code')
        if self.kind is not FailureKind.NETWORK and (
            self.retry_after_seconds is not None
            or self.http_status is not None
        ):
            raise ValueError(
                'retry_after_seconds and http_status are only valid for '
                'network failures'
            )


def _validated_wait(value: object) -> float:
    """Return a finite non-negative wait in seconds."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError('retry_after_seconds must be a number')
    seconds = float(value)
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError('retry_after_seconds must be finite and >= 0')
    return seconds


@dataclass
class DownloadResultCVM:
    """Aggregated result of a CVM download run.

    ``failures`` and ``failed_downloads`` always have the same keys, and each
    failure message equals its ``failed_downloads`` text. A key present only
    in ``failed_downloads`` receives a ``LOCAL`` failure, because an
    unclassified failure is never reported as content.
    """

    successful_downloads: list[str] = field(default_factory=list)
    failed_downloads: dict[str, str] = field(default_factory=dict)
    elapsed_time: float = 0.0
    failures: dict[str, DownloadFailureCVM] = field(default_factory=dict)
    _success_set: set[str] = field(default_factory=set, init=False, repr=False)

    def __post_init__(self) -> None:
        """Deduplicate successes and reconcile both failure views.

        Caller dictionaries are never mutated; a reconciled view is a copy.
        """
        self._success_set = set(self.successful_downloads)
        missing_texts: dict[str, str] = {}
        for item, failure in self.failures.items():
            if not isinstance(failure, DownloadFailureCVM):
                raise TypeError(
                    'failures values must be DownloadFailureCVM instances'
                )
            text = self.failed_downloads.get(item)
            if text is None:
                missing_texts[item] = failure.message
            elif text != failure.message:
                raise ValueError(
                    f'failed_downloads[{item!r}] differs from its failure '
                    'message'
                )
        if missing_texts:
            self.failed_downloads = {**self.failed_downloads, **missing_texts}
        missing_failures = {
            item: DownloadFailureCVM(kind=FailureKind.LOCAL, message=text)
            for item, text in self.failed_downloads.items()
            if item not in self.failures
        }
        if missing_failures:
            self.failures = {**self.failures, **missing_failures}

    @property
    def success_count_downloads(self) -> int:
        """Return the number of successful downloads."""
        return len(self.successful_downloads)

    @property
    def error_count_downloads(self) -> int:
        """Return the number of failed downloads."""
        return len(self.failed_downloads)

    def has_errors(self) -> bool:
        """Return ``True`` when at least one download failed."""
        return self.error_count_downloads > 0

    def add_success_downloads(self, item: str) -> None:
        """Record a successful download once."""
        if item not in self._success_set:
            self.successful_downloads.append(item)
            self._success_set.add(item)

    def add_failure(self, item: str, failure: DownloadFailureCVM) -> None:
        """Record one classified failure in both failure views."""
        if not isinstance(failure, DownloadFailureCVM):
            raise TypeError('failure must be a DownloadFailureCVM instance')
        self.failed_downloads[item] = failure.message
        self.failures[item] = failure

    def add_error_downloads(self, item: str, error: str) -> None:
        """Record an unclassified failure as ``LOCAL``."""
        self.add_failure(
            item, DownloadFailureCVM(kind=FailureKind.LOCAL, message=error)
        )

    def __str__(self) -> str:
        """Return a concise summary of the download result."""
        return (
            f'DownloadResultCVM(success={self.success_count_downloads}, '
            f'errors={self.error_count_downloads})'
        )


@dataclass(frozen=True)
class StagedDownloadCVM:
    """One completed transfer awaiting archive validation.

    ``transfer_complete`` is ``True`` only for an HTTP 200 response whose
    valid ``Content-Length`` matched the received bytes. Without that proof,
    an archive-level defect is reported as a network failure.
    """

    path: Path | None
    transfer_complete: bool
