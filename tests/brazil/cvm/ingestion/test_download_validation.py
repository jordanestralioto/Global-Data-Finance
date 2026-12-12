import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from globaldatafinance.brazil.cvm.ingestion import download_validation
from globaldatafinance.core.archive_safety import ArchiveSafetyLimits
from tests.support.builders import write_zip

pytestmark = pytest.mark.integration


def test_validate_parquet_files_valid_files(tmp_path: Path) -> None:
    p1 = tmp_path / 'file1.parquet'
    p2 = tmp_path / 'file2.parquet'

    pq.write_table(pa.table({'col': [1, 2, 3]}), str(p1))
    pq.write_table(pa.table({'col': [4, 5]}), str(p2))

    assert (
        download_validation.validate_parquet_files([p1, p2], 'dfp', '2023')
        is True
    )


def test_validate_parquet_files_empty_zero_bytes(tmp_path: Path) -> None:
    empty_file = tmp_path / 'zero_bytes.parquet'
    empty_file.touch()

    assert (
        download_validation.validate_parquet_files([empty_file], 'dfp', '2023')
        is False
    )


def test_validate_parquet_files_zero_rows_with_columns_returns_true(
    tmp_path: Path,
) -> None:
    p = tmp_path / 'zero_rows.parquet'
    pq.write_table(pa.table({'col': pa.array([], type=pa.int64())}), str(p))

    assert (
        download_validation.validate_parquet_files([p], 'dfp', '2023') is True
    )


def test_validate_parquet_files_zero_columns_returns_false(
    tmp_path: Path,
) -> None:
    p = tmp_path / 'zero_cols.parquet'
    pq.write_table(pa.table({}), str(p))

    assert (
        download_validation.validate_parquet_files([p], 'dfp', '2023') is False
    )


def test_validate_parquet_files_corrupted_file(tmp_path: Path) -> None:
    corrupt = tmp_path / 'corrupt.parquet'
    corrupt.write_text('not a real parquet')

    assert (
        download_validation.validate_parquet_files([corrupt], 'dfp', '2023')
        is False
    )


def test_validate_parquet_files_propagates_unexpected_validation_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Internal validator defects are not reported as corrupt Parquet files."""
    file = tmp_path / 'unexpected.parquet'
    file.write_bytes(b'not empty')

    def fail_parquet_open(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError('unexpected validator failure')

    monkeypatch.setattr(pq, 'ParquetFile', fail_parquet_open)

    with pytest.raises(RuntimeError, match='unexpected validator failure'):
        download_validation.validate_parquet_files([file], 'dfp', '2023')


def test_validate_parquet_files_rejects_validation_engine_read_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_parquet_open(*_args: object, **_kwargs: object) -> object:
        raise OSError('validation engine unavailable')

    monkeypatch.setattr(pq, 'ParquetFile', fail_parquet_open)
    file = tmp_path / 'dummy.parquet'
    file.touch()

    # A local lazy import must not turn an Arrow read failure into success.
    assert (
        download_validation.validate_parquet_files([file], 'dfp', '2023')
        is False
    )


def test_validate_parquet_files_unexpected_outer_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ = monkeypatch
    # Pass an object where iterating over parquet_files raises an exception
    bad_list = MagicMock()
    bad_list.__iter__.side_effect = RuntimeError(
        'Unexpected error in validation loop'
    )

    assert (
        download_validation.validate_parquet_files(bad_list, 'dfp', '2023')
        is False
    )


def test_inspect_downloaded_archive_reports_an_unopenable_zip(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    corrupt_zip = tmp_path / 'bad.zip'
    corrupt_zip.write_text('not a zip')

    with caplog.at_level('ERROR'):
        defect = download_validation.inspect_downloaded_archive(
            str(corrupt_zip)
        )

    assert defect is not None
    assert defect.reason == (
        'ZIP archive cannot be opened: File is not a zip file'
    )
    assert defect.integrity_proven is False
    assert any(
        'Downloaded ZIP cannot be opened' in record.message
        for record in caplog.records
    )


def test_inspect_downloaded_archive_reports_an_empty_zip(
    tmp_path: Path,
) -> None:
    empty_zip = tmp_path / 'empty.zip'
    with zipfile.ZipFile(empty_zip, 'w'):
        pass

    defect = download_validation.inspect_downloaded_archive(str(empty_zip))

    assert defect is not None
    assert defect.reason == 'ZIP archive has no members'
    assert defect.integrity_proven is False


def test_inspect_downloaded_archive_reports_a_zip_without_csv(
    tmp_path: Path,
) -> None:
    no_csv_zip = tmp_path / 'no_csv.zip'
    with zipfile.ZipFile(no_csv_zip, 'w') as zf:
        zf.writestr('doc.txt', 'hello')

    defect = download_validation.inspect_downloaded_archive(str(no_csv_zip))

    assert defect is not None
    assert defect.reason == 'ZIP archive has no CSV member'
    assert defect.integrity_proven is True


def test_inspect_downloaded_archive_rejects_unsafe_member_before_crc(
    tmp_path: Path,
) -> None:
    """Download validation shares ZIP policy rather than accepting Zip Slip."""
    unsafe_zip = write_zip(
        tmp_path / 'unsafe.zip', {'../outside.csv': 'a;b\n1;2\n'}
    )

    defect = download_validation.inspect_downloaded_archive(str(unsafe_zip))

    assert defect is not None
    assert defect.reason == "unsafe ZIP member path: '../outside.csv'"
    assert defect.member is None


def test_validate_parquet_files_empty_list_returns_false() -> None:
    """No generated artifacts cannot count as a successful extraction."""
    assert (
        download_validation.validate_parquet_files([], 'dfp', '2023') is False
    )


def test_validate_parquet_files_uses_footer_metadata_not_full_table_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Validation reads Parquet metadata, keeping large artifacts bounded."""
    parquet_path = tmp_path / 'metadata.parquet'
    pq.write_table(pa.table({'col': [1]}), str(parquet_path))

    def fail_table_read(*_args: object, **_kwargs: object) -> object:
        raise AssertionError('full table reads are not part of validation')

    monkeypatch.setattr(pq, 'read_table', fail_table_read)

    assert (
        download_validation.validate_parquet_files(
            [parquet_path], 'dfp', '2023'
        )
        is True
    )


def test_inspect_downloaded_archive_raises_for_a_missing_file() -> None:
    """A missing staged file is a local failure, never an archive defect."""
    with pytest.raises(FileNotFoundError):
        download_validation.inspect_downloaded_archive(
            '/path/that/does/not/exist.zip'
        )


def test_inspect_downloaded_archive_propagates_unexpected_validation_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unexpected validation defects must remain visible to the caller."""
    archive = write_zip(tmp_path / 'unexpected.zip', {'data.csv': 'a\n1\n'})

    def fail_zip_validation(*_args: object, **_kwargs: object) -> list[str]:
        raise RuntimeError('unexpected validator failure')

    monkeypatch.setattr(
        download_validation, 'validate_zip_archive', fail_zip_validation
    )

    with pytest.raises(RuntimeError, match='unexpected validator failure'):
        download_validation.inspect_downloaded_archive(str(archive))


def _flip_member_bytes(path: Path, member: str) -> None:
    """Invert compressed bytes of one member, keeping its directory intact."""
    raw = bytearray(path.read_bytes())
    with zipfile.ZipFile(path) as archive:
        info = archive.getinfo(member)
    start = (
        info.header_offset
        + 30
        + len(info.filename.encode())
        + len(info.extra)
        + 2
    )
    for index in range(start, start + 8):
        raw[index] ^= 0xFF
    path.write_bytes(bytes(raw))


def test_inspect_downloaded_archive_attributes_damaged_deflate_data(
    tmp_path: Path,
) -> None:
    """A decompression failure is a member defect instead of an escape."""
    archive_path = tmp_path / 'damaged.zip'
    payload = 'id;value\n' + ''.join(
        f'{index};text{index}\n' for index in range(5_000)
    )
    with zipfile.ZipFile(archive_path, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('first.csv', 'id\n1\n')
        archive.writestr('second.csv', payload)
    _flip_member_bytes(archive_path, 'second.csv')

    defect = download_validation.inspect_downloaded_archive(str(archive_path))

    assert defect is not None
    assert defect.member == 'second.csv'
    assert defect.reason.startswith('CRC validation failed: ')
    assert defect.integrity_proven is False


def test_inspect_downloaded_archive_attributes_damaged_lzma_data(
    tmp_path: Path,
) -> None:
    """Corrupt LZMA data is a member defect, not an unexpected error."""
    archive_path = tmp_path / 'damaged-lzma.zip'
    payload = 'id;value\n' + ''.join(
        f'{index};text{index}\n' for index in range(5_000)
    )
    with zipfile.ZipFile(archive_path, 'w', zipfile.ZIP_LZMA) as archive:
        archive.writestr('data.csv', payload)
    raw = bytearray(archive_path.read_bytes())
    with zipfile.ZipFile(archive_path) as archive:
        info = archive.getinfo('data.csv')
    start = (
        info.header_offset
        + 30
        + len(info.filename.encode())
        + len(info.extra)
        + info.compress_size // 2
    )
    for index in range(start, start + 8):
        raw[index] ^= 0xFF
    archive_path.write_bytes(bytes(raw))

    defect = download_validation.inspect_downloaded_archive(str(archive_path))

    assert defect is not None
    assert defect.member == 'data.csv'
    assert defect.reason == 'CRC validation failed: Corrupt input data'
    assert defect.integrity_proven is False


def test_inspect_downloaded_archive_attributes_a_crc_mismatch(
    tmp_path: Path,
) -> None:
    """A stored member whose bytes changed fails its own CRC."""
    archive_path = tmp_path / 'crc.zip'
    with zipfile.ZipFile(archive_path, 'w', zipfile.ZIP_STORED) as archive:
        archive.writestr('data.csv', 'id;value\n1;original\n')
    raw = archive_path.read_bytes()
    archive_path.write_bytes(raw.replace(b'original', b'replaced'))

    defect = download_validation.inspect_downloaded_archive(str(archive_path))

    assert defect is not None
    assert defect.reason == (
        "CRC validation failed: Bad CRC-32 for file 'data.csv'"
    )
    assert defect.member == 'data.csv'


def test_inspect_downloaded_archive_attributes_member_limits(
    tmp_path: Path,
) -> None:
    """A member above the compression ratio limit names that member."""
    archive_path = tmp_path / 'ratio.zip'
    with zipfile.ZipFile(archive_path, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('dense.csv', 'a;b\n' + '0;0\n' * 50_000)
    limits = ArchiveSafetyLimits(
        max_archive_bytes=1024 * 1024,
        max_members=10,
        max_member_uncompressed_bytes=1024 * 1024,
        max_total_uncompressed_bytes=1024 * 1024,
        max_compression_ratio=5.0,
    )

    defect = download_validation.inspect_downloaded_archive(
        str(archive_path), limits=limits
    )

    assert defect is not None
    assert defect.member == 'dense.csv'
    assert 'compression ratio exceeds configured limit' in defect.reason


def test_inspect_downloaded_archive_accepts_a_complete_cvm_zip(
    tmp_path: Path,
) -> None:
    archive_path = write_zip(
        tmp_path / 'valid.zip', {'data.csv': 'id;value\n1;10\n'}
    )

    assert (
        download_validation.inspect_downloaded_archive(str(archive_path))
        is None
    )
