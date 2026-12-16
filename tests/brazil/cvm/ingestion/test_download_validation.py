import errno
import importlib
import re
import struct
import sys
import zipfile
import zlib
from pathlib import Path
from unittest.mock import MagicMock

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from globaldatafinance.brazil.cvm.ingestion import download_validation
from globaldatafinance.brazil.cvm.ingestion.parquet_metadata import (
    SOURCE_ARCHIVE_SHA256_KEY,
    SOURCE_MEMBER_KEY,
)
from globaldatafinance.core.archive_safety import ArchiveSafetyLimits
from tests.support.builders import write_zip
from tests.support.zip_read_faults import FailingZipReads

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
    assert defect.member is None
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
    assert defect.member is None


def test_inspect_downloaded_archive_reports_a_zip_without_csv(
    tmp_path: Path,
) -> None:
    no_csv_zip = tmp_path / 'no_csv.zip'
    with zipfile.ZipFile(no_csv_zip, 'w') as zf:
        zf.writestr('doc.txt', 'hello')

    defect = download_validation.inspect_downloaded_archive(str(no_csv_zip))

    assert defect is not None
    assert defect.reason == 'ZIP archive has no CSV member'
    assert defect.member is None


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


_SOURCE_ARCHIVE_SHA256 = 'a' * 64
_SOURCE_MEMBER = 'dfp_cia_aberta_2024.csv'


def _write_sourced_parquet(path: Path) -> Path:
    """Write a Parquet whose footer names its CVM archive and member."""
    table = pa.table({'col': [1, 2]}).replace_schema_metadata(
        {
            SOURCE_ARCHIVE_SHA256_KEY: _SOURCE_ARCHIVE_SHA256.encode('ascii'),
            SOURCE_MEMBER_KEY: _SOURCE_MEMBER.encode('utf-8'),
        }
    )
    pq.write_table(table, path)
    return path


def _logged_source_mismatch(caplog: pytest.LogCaptureFixture) -> bool:
    return any(
        'ValueError: Parquet does not match its CVM source' in record.message
        for record in caplog.records
    )


def test_validate_parquet_files_accepts_a_parquet_from_its_cvm_source(
    tmp_path: Path,
) -> None:
    """Footer metadata naming the expected archive and member passes."""
    parquet_path = _write_sourced_parquet(tmp_path / 'dfp.parquet')

    assert (
        download_validation.validate_parquet_files(
            [parquet_path],
            'dfp',
            '2024',
            expected_archive_sha256=_SOURCE_ARCHIVE_SHA256,
            expected_members={parquet_path: _SOURCE_MEMBER},
        )
        is True
    )


def test_validate_parquet_files_rejects_a_parquet_from_another_member(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A Parquet converted from another member of the archive is invalid."""
    parquet_path = _write_sourced_parquet(tmp_path / 'dfp.parquet')

    with caplog.at_level('ERROR'):
        valid = download_validation.validate_parquet_files(
            [parquet_path],
            'dfp',
            '2024',
            expected_archive_sha256=_SOURCE_ARCHIVE_SHA256,
            expected_members={parquet_path: 'itr_cia_aberta_2024.csv'},
        )

    assert valid is False
    assert _logged_source_mismatch(caplog)


def test_validate_parquet_files_rejects_a_foreign_archive_before_members(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A foreign archive digest fails without consulting the member map."""
    parquet_path = _write_sourced_parquet(tmp_path / 'dfp.parquet')

    with caplog.at_level('ERROR'):
        valid = download_validation.validate_parquet_files(
            [parquet_path], 'dfp', '2024', expected_archive_sha256='0' * 64
        )

    assert valid is False
    assert _logged_source_mismatch(caplog)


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
    assert defect.content_message('dfp.zip').endswith(
        '; source=dfp.zip; member=second.csv'
    )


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
    assert defect.content_message('dfp.zip') == (
        'CorruptedZIP: CRC validation failed: Corrupt input data; '
        'source=dfp.zip; member=data.csv'
    )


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


def _zstandard_available() -> bool:
    """Return whether this Python reads Zstandard ZIP members."""
    try:
        importlib.import_module('compression.zstd')
    except ImportError:
        return False
    return True


def _csv_payload() -> str:
    return 'id;value\n' + ''.join(
        f'{index};text{index}\n' for index in range(5_000)
    )


def test_disk_read_failure_behind_a_bad_zip_is_raised_as_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """zipfile reports a failed disk read as BadZipFile; it stays local."""
    archive_path = write_zip(tmp_path / 'valid.zip', {'data.csv': 'id\n1\n'})
    reads = FailingZipReads(
        monkeypatch,
        OSError(errno.EIO, 'injected read failure'),
        selects=lambda path: path == str(archive_path),
    )

    with pytest.raises(OSError, match='injected read failure') as raised:
        download_validation.inspect_downloaded_archive(str(archive_path))

    assert raised.value is reads.error
    assert isinstance(raised.value.__context__, zipfile.BadZipFile)
    assert reads.failed_offsets


def test_disk_seek_failure_dropped_by_zipfile_is_raised_as_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """zipfile discards a failed seek to its end record; it stays local."""
    archive_path = write_zip(tmp_path / 'valid.zip', {'data.csv': 'id\n1\n'})
    seeks = FailingZipReads(
        monkeypatch,
        OSError(errno.EIO, 'injected seek failure'),
        selects=lambda path: path == str(archive_path),
        below_offset=archive_path.stat().st_size,
        operation='seek',
    )

    with pytest.raises(OSError, match='injected seek failure') as raised:
        download_validation.inspect_downloaded_archive(str(archive_path))

    assert raised.value is seeks.error
    assert isinstance(raised.value.__context__, zipfile.BadZipFile)
    assert raised.value.__context__.__context__ is None
    assert seeks.failed_offsets


def test_transient_seek_failure_dropped_by_zipfile_is_still_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A seek failure stays local even when zipfile drops it and reads on."""
    archive_path = write_zip(tmp_path / 'valid.zip', {'data.csv': 'id\n1\n'})
    end_record = archive_path.stat().st_size - 22
    seeks = FailingZipReads(
        monkeypatch,
        OSError(errno.EIO, 'injected seek failure'),
        selects=lambda path: path == str(archive_path),
        below_offset=end_record,
        operation='seek',
        once=True,
    )

    with pytest.raises(OSError, match='injected seek failure') as raised:
        download_validation.inspect_downloaded_archive(str(archive_path))

    assert raised.value is seeks.error
    assert len(seeks.failed_offsets) == 1


def _truncated_zip64() -> bytes:
    """Return an end record whose ZIP64 record would start before byte 0."""
    local_header = b'PK\x03\x04' + bytes(26)
    locator = struct.pack('<4sLQL', b'PK\x06\x07', 0, 0, 1)
    end = struct.pack('<4s4H2LH', b'PK\x05\x06', 0, 0, 0, 0, 0, 0, 0)
    return local_header + locator + end


def test_truncated_zip64_end_record_is_an_archive_defect(
    tmp_path: Path,
) -> None:
    """A ZIP64 record before the file start is a defect on every Python."""
    archive_path = tmp_path / 'truncated-zip64.zip'
    archive_path.write_bytes(_truncated_zip64())

    defect = download_validation.inspect_downloaded_archive(str(archive_path))

    assert defect is not None
    assert defect.reason.startswith('ZIP archive cannot be opened: ')
    assert defect.member is None


def test_member_offset_before_the_file_start_is_a_member_defect(
    tmp_path: Path,
) -> None:
    """A directory offset that points before the file is no disk failure."""
    archive_path = write_zip(tmp_path / 'shifted.zip', {'data.csv': 'id\n1\n'})
    raw = bytearray(archive_path.read_bytes())
    offset_field = len(raw) - 22 + 16
    (directory_offset,) = struct.unpack_from('<L', raw, offset_field)
    struct.pack_into('<L', raw, offset_field, directory_offset + 10)
    archive_path.write_bytes(bytes(raw))

    defect = download_validation.inspect_downloaded_archive(str(archive_path))

    assert defect is not None
    assert defect.member == 'data.csv'
    assert defect.reason == (
        'CRC validation failed: ZIP offset before the start of the file'
    )


def _declare_zip64_member_offset(path: Path, header_offset: int) -> None:
    """Declare the only member's header offset in a ZIP64 extra field."""
    with zipfile.ZipFile(path) as archive:
        directory = archive.start_dir
    raw = bytearray(path.read_bytes())
    name_length, extra_length = struct.unpack_from('<HH', raw, directory + 28)
    extra_end = directory + 46 + name_length + extra_length
    raw[extra_end:extra_end] = struct.pack('<HHQ', 1, 8, header_offset)
    struct.pack_into('<H', raw, directory + 30, extra_length + 12)
    struct.pack_into('<L', raw, directory + 42, 0xFFFF_FFFF)
    end_record = len(raw) - 22
    (directory_size,) = struct.unpack_from('<L', raw, end_record + 12)
    struct.pack_into('<L', raw, end_record + 12, directory_size + 12)
    path.write_bytes(bytes(raw))


@pytest.mark.parametrize('header_offset', [4096, 2**63 - 1, 2**63, 2**64 - 1])
def test_zip64_member_offset_past_the_file_end_is_a_member_defect(
    tmp_path: Path, header_offset: int
) -> None:
    """A ZIP64 header offset past the file end is no disk failure."""
    archive_path = write_zip(tmp_path / 'zip64.zip', {'data.csv': 'id\n1\n'})
    _declare_zip64_member_offset(archive_path, header_offset)

    defect = download_validation.inspect_downloaded_archive(str(archive_path))

    assert defect is not None
    assert defect.member == 'data.csv'
    assert defect.reason == (
        'CRC validation failed: ZIP offset past the end of the file'
    )


def test_member_header_name_that_is_not_utf8_is_a_member_defect(
    tmp_path: Path,
) -> None:
    """A local header name that is not UTF-8 is a defect of that member."""
    archive_path = write_zip(tmp_path / 'names.zip', {'ação.csv': 'id\n1\n'})
    with zipfile.ZipFile(archive_path) as archive:
        name_offset = archive.getinfo('ação.csv').header_offset + 30
    raw = bytearray(archive_path.read_bytes())
    raw[name_offset] = 0xFF
    archive_path.write_bytes(bytes(raw))

    defect = download_validation.inspect_downloaded_archive(str(archive_path))

    assert defect is not None
    assert defect.member == 'ação.csv'
    assert defect.reason == (
        "CRC validation failed: 'utf-8' codec can't decode byte 0xff in "
        'position 0: invalid start byte'
    )


@pytest.mark.parametrize(
    ('compression', 'error'),
    [
        (zipfile.ZIP_DEFLATED, OSError(errno.EIO, 'injected read failure')),
        (zipfile.ZIP_BZIP2, OSError(errno.EIO, 'injected read failure')),
        (zipfile.ZIP_STORED, OSError('injected failure without errno')),
    ],
    ids=['deflate-disk-failure', 'bzip2-disk-failure', 'stored-no-errno'],
)
def test_member_read_failures_propagate_instead_of_becoming_defects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    compression: int,
    error: OSError,
) -> None:
    """A failure of the file itself is local, with or without an errno."""
    archive_path = write_zip(
        tmp_path / 'members.zip',
        {'data.csv': _csv_payload()},
        compression=compression,
    )
    with zipfile.ZipFile(archive_path) as archive:
        central_directory = archive.start_dir
    reads = FailingZipReads(
        monkeypatch,
        error,
        selects=lambda path: path == str(archive_path),
        below_offset=central_directory,
    )

    with pytest.raises(OSError, match=re.escape(str(error))) as raised:
        download_validation.inspect_downloaded_archive(str(archive_path))

    assert raised.value is error
    assert reads.failed_offsets
    assert max(reads.failed_offsets) < central_directory


def test_inspect_downloaded_archive_attributes_damaged_bzip2_data(
    tmp_path: Path,
) -> None:
    """The BZIP2 decoder reports corrupt data as errno-less OSError."""
    archive_path = write_zip(
        tmp_path / 'damaged-bzip2.zip',
        {'data.csv': _csv_payload()},
        compression=zipfile.ZIP_BZIP2,
    )
    _flip_member_bytes(archive_path, 'data.csv')

    defect = download_validation.inspect_downloaded_archive(str(archive_path))

    assert defect is not None
    assert defect.member == 'data.csv'
    assert defect.reason == 'CRC validation failed: Invalid data stream'


@pytest.mark.skipif(  # skip-reason: Zstandard ZIP members need Python 3.14
    not _zstandard_available(), reason='compression.zstd is unavailable'
)
def test_inspect_downloaded_archive_attributes_damaged_zstandard_data(
    tmp_path: Path,
) -> None:
    """Corrupt Zstandard data is a member defect, not a local failure."""
    zstandard_method = 93
    archive_path = write_zip(
        tmp_path / 'damaged-zstd.zip',
        {'data.csv': _csv_payload()},
        compression=zstandard_method,
    )
    _flip_member_bytes(archive_path, 'data.csv')

    defect = download_validation.inspect_downloaded_archive(str(archive_path))

    assert defect is not None
    assert defect.member == 'data.csv'
    assert defect.reason.startswith('CRC validation failed: ')


def test_decompression_errors_tolerate_builds_without_optional_codecs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Python built without lzma or Zstandard still loads the validator."""
    monkeypatch.setitem(sys.modules, 'lzma', None)
    monkeypatch.setitem(sys.modules, 'compression.zstd', None)

    errors = download_validation._decompression_errors()

    assert errors == (
        zipfile.BadZipFile,
        zlib.error,
        EOFError,
        NotImplementedError,
    )
