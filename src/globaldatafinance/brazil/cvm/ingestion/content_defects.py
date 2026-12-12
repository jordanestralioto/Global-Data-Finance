"""Deterministic CVM content defects and their failure messages.

A content defect lives in the bytes of an archive that arrived whole, so
the same bytes fail the same way again. Its message repeats identically for
the same defect: it carries only facts from the archive and the archive
basename, never a local path, temporary name, digest, offset, time, or
attempt number.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ....macro_exceptions import ExtractionError


class CvmContentError(ExtractionError):
    """Report a deterministic defect in the CSV content of a CVM archive.

    ``message`` excludes local paths. ``member`` names the CSV member whose
    content is defective; it stays ``None`` until a caller that knows the
    member locates the defect.
    """

    def __init__(
        self, path: str, message: str, *, member: str | None = None
    ) -> None:
        """Create a content defect for one archive path."""
        self.member = member
        super().__init__(path, message)

    def __reduce__(self) -> tuple[Any, ...]:
        """Support pickle round-trip with the located member."""
        return (
            self.__class__,
            (self.path, self.message),
            {'member': self.member},
        )

    def located(self, archive_name: str, member: str) -> CvmContentError:
        """Return this defect located in one member of one archive."""
        if self.member is not None:
            return self
        return CvmContentError(
            self.path,
            f'{self.message}; source={archive_name}; member={member}',
            member=member,
        )


@dataclass(frozen=True)
class ArchiveDefectCVM:
    """Describe an archive-level defect found in a downloaded ZIP.

    Attributes:
        reason: Deterministic description of the defect, without paths.
        member: Validated name of the defective member, or ``None`` for an
            archive-wide or unsafe-name defect.
        integrity_proven: ``True`` when every member CRC matched before the
            defect was found, which proves that the bytes arrived whole.
    """

    reason: str
    member: str | None = None
    integrity_proven: bool = False

    def content_message(self, archive_name: str) -> str:
        """Return the deterministic failure text for a complete archive."""
        located = f'{self.reason}; source={archive_name}'
        if self.member is not None:
            located = f'{located}; member={self.member}'
        return f'CorruptedZIP: {located}'


def describe_error(error: BaseException) -> str:
    """Return the error text, or its type name when the text is empty."""
    return str(error) or type(error).__name__
