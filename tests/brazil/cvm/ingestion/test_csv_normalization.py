"""Short CSV rows are rejected per member, never normalized into copies."""

import zipfile
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from globaldatafinance.brazil.cvm.ingestion.content_defects import (
    CvmContentError,
)
from globaldatafinance.brazil.cvm.ingestion.csv_pipeline import (
    CvmCsvParquetPipeline,
    source,
)

pytestmark = pytest.mark.integration


def _sources(
    tmp_path: Path, rows: tuple[bytes, bytes]
) -> list[source.ReopenableCsvSource]:
    archive_path = tmp_path / 'source.zip'
    with zipfile.ZipFile(archive_path, 'w') as archive:
        archive.writestr('first.csv', b'id;value\n' + rows[0])
        archive.writestr('second.csv', b'id;value\n' + rows[1])
    return [
        source.ReopenableCsvSource(archive_path, name)
        for name in ('first.csv', 'second.csv')
    ]


def _convert(
    csv_source: source.ReopenableCsvSource, staging: Path, index: int
) -> Path:
    output = staging / f'{index}.parquet'
    CvmCsvParquetPipeline(
        csv_source.source_path, csv_source.member_name
    ).convert(staged_path=output, staging_dir=staging)
    return output


def test_short_rows_are_located_in_their_own_member(tmp_path: Path) -> None:
    """Each member reports its own short record and writes no artifact."""
    staging = tmp_path / 'staging'
    staging.mkdir()
    first, second = _sources(tmp_path, (b'1\n', b'2;20\n3\n'))

    with pytest.raises(CvmContentError) as first_error:
        _convert(first, staging, 1)
    with pytest.raises(CvmContentError) as second_error:
        _convert(second, staging, 2)

    assert first_error.value.member == 'first.csv'
    assert second_error.value.member == 'second.csv'
    assert 'record=1; line=2; expected_fields=2; observed_fields=1' in (
        first_error.value.message
    )
    assert 'record=2; line=3; expected_fields=2; observed_fields=1' in (
        second_error.value.message
    )
    assert list(staging.iterdir()) == []


def test_rejected_short_row_leaves_no_temporary_csv(tmp_path: Path) -> None:
    """A rejected member keeps its source and leaves no CSV copy behind."""
    staging = tmp_path / 'staging'
    staging.mkdir()
    first, _ = _sources(tmp_path, (b'1\n', b'2;20\n'))
    source_bytes = first.source_path.read_bytes()

    with pytest.raises(CvmContentError, match='CSV structure error'):
        _convert(first, staging, 1)

    assert not list(staging.glob('*.csv'))
    assert not (staging / '1.parquet').exists()
    assert first.source_path.read_bytes() == source_bytes


def test_pipeline_converts_complete_members_without_temporary_csv(
    tmp_path: Path,
) -> None:
    """Explicit empty fields convert member by member without CSV copies."""
    staging = tmp_path / 'staging'
    staging.mkdir()
    for index, csv_source in enumerate(
        _sources(tmp_path, (b'1;\n', b'2;\n')), start=1
    ):
        output = _convert(csv_source, staging, index)
        assert pq.read_table(output).to_pylist() == [
            {'id': str(index), 'value': ''}
        ]
        assert not list(staging.glob('*.csv'))
