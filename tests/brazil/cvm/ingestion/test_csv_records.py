"""Physical CVM record boundaries and limits over raw UTF-8 bytes."""

from __future__ import annotations

import io
import tracemalloc

import pytest

from globaldatafinance.brazil.cvm.ingestion.csv_pipeline import records
from globaldatafinance.macro_exceptions import ExtractionError

pytestmark = pytest.mark.unit

_MIXED_TERMINATORS = 'h1;h2\r\na;b\rc;d\n\r\n\r\rção;€\r\ne;f'.encode()


def _universal_newline_records(payload: bytes) -> list[bytes]:
    """Split with the standard library's untranslated universal newlines."""
    text = io.TextIOWrapper(io.BytesIO(payload), encoding='utf-8', newline='')
    return [
        line.removesuffix('\n').removesuffix('\r').encode()
        for line in text.readlines()
    ]


def _read(payload: bytes) -> list[bytes]:
    blocks = records.read_record_blocks(io.BytesIO(payload), 'source.zip')
    return [record for block in blocks for record in block]


@pytest.mark.parametrize('read_bytes', [1, 2, 3, 5, 7, 64])
def test_records_match_universal_newlines_at_every_read_boundary(
    monkeypatch: pytest.MonkeyPatch, read_bytes: int
) -> None:
    """CR, LF, and CRLF split identically wherever a read ends."""
    monkeypatch.setattr(records, 'READ_BYTES', read_bytes)

    observed = _read(_MIXED_TERMINATORS)

    assert observed == _universal_newline_records(_MIXED_TERMINATORS)
    assert observed == [
        b'h1;h2',
        b'a;b',
        b'c;d',
        b'',
        b'',
        b'',
        'ção;€'.encode(),
        b'e;f',
    ]


@pytest.mark.parametrize('read_bytes', [1, 4, 64])
def test_cr_only_input_larger_than_the_record_limit_is_accepted(
    monkeypatch: pytest.MonkeyPatch, read_bytes: int
) -> None:
    """The byte limit applies to each CR record, not to the whole input."""
    monkeypatch.setattr(records, 'MAX_RECORD_BYTES', 8)
    monkeypatch.setattr(records, 'READ_BYTES', read_bytes)
    payload = b'h\r' + b'1;2\r' * 100

    observed = _read(payload)

    assert len(payload) > 8
    assert observed == [b'h', *([b'1;2'] * 100)]


@pytest.mark.parametrize(
    ('payload', 'accepted'),
    [
        (b'1234567\n', True),
        (b'123456\r\n', True),
        (b'1234567\r', True),
        (b'12345678', True),
        (b'12345678\n', False),
        (b'1234567\r\n', False),
        (b'123456789', False),
    ],
)
@pytest.mark.parametrize('read_bytes', [1, 3, 64])
def test_record_byte_limit_includes_its_terminator(
    monkeypatch: pytest.MonkeyPatch,
    payload: bytes,
    accepted: bool,
    read_bytes: int,
) -> None:
    """A record is limited by its physical bytes, CRLF counting twice."""
    monkeypatch.setattr(records, 'MAX_RECORD_BYTES', 8)
    monkeypatch.setattr(records, 'READ_BYTES', read_bytes)
    source = b'h\n' + payload

    if accepted:
        assert _read(source) == [b'h', payload.rstrip(b'\r\n')]
    else:
        with pytest.raises(
            ExtractionError, match=r'exceeds 8 UTF-8 bytes; line=2$'
        ):
            _read(source)


@pytest.mark.parametrize('read_bytes', [1, 3, 64])
def test_column_limit_counts_separators_per_record(
    monkeypatch: pytest.MonkeyPatch, read_bytes: int
) -> None:
    """A record reaching the separator limit fails with its line number."""
    monkeypatch.setattr(records, 'MAX_COLUMNS', 2)
    monkeypatch.setattr(records, 'READ_BYTES', read_bytes)

    assert _read(b'a;b\n1;2\n') == [b'a;b', b'1;2']
    with pytest.raises(ExtractionError, match=r'exceeds 2 columns; line=3$'):
        _read(b'a;b\n1;2\n1;2;3\n')


def test_first_failure_in_line_order_wins_after_earlier_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Earlier records reach the caller before the first limit failure."""
    monkeypatch.setattr(records, 'MAX_RECORD_BYTES', 6)
    monkeypatch.setattr(records, 'MAX_COLUMNS', 2)
    blocks = records.read_record_blocks(
        io.BytesIO(b'ok\na;b;c\nxxxxxxxxxx\n'), 'source.zip'
    )

    assert next(blocks) == [b'ok']
    with pytest.raises(ExtractionError, match=r'exceeds 2 columns; line=2$'):
        next(blocks)


def test_byte_failure_wins_over_column_failure_on_the_same_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The byte limit is checked before separators on one record."""
    monkeypatch.setattr(records, 'MAX_RECORD_BYTES', 6)
    monkeypatch.setattr(records, 'MAX_COLUMNS', 2)

    with pytest.raises(
        ExtractionError, match=r'exceeds 6 UTF-8 bytes; line=2$'
    ):
        _read(b'ok\na;b;c;d\n')


def test_unterminated_record_beyond_the_limit_fails_while_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An endless record fails after earlier records, without buffering it."""
    monkeypatch.setattr(records, 'MAX_RECORD_BYTES', 8)
    monkeypatch.setattr(records, 'READ_BYTES', 4)
    blocks = records.read_record_blocks(
        io.BytesIO(b'h\n' + b'x' * 64), 'source.zip'
    )

    assert next(blocks) == [b'h']
    with pytest.raises(
        ExtractionError, match=r'exceeds 8 UTF-8 bytes; line=2$'
    ):
        next(blocks)


def test_empty_input_has_no_records() -> None:
    """An empty member yields no record block."""
    assert _read(b'') == []


@pytest.mark.parametrize('read_bytes', [1, 3, 64])
@pytest.mark.parametrize(
    'invalid',
    [b'\xff', b'\xc3', b'\xe2\x82', b'\xed\xa0\x80', b'\xc0\xaf'],
    ids=['bad-start', 'cut-two', 'cut-three', 'surrogate', 'overlong'],
)
def test_invalid_utf8_fails_with_its_line_after_earlier_records(
    monkeypatch: pytest.MonkeyPatch, read_bytes: int, invalid: bytes
) -> None:
    """Bytes that are not UTF-8 text never reach the fingerprint."""
    monkeypatch.setattr(records, 'READ_BYTES', read_bytes)
    payload = 'h;ç\r\n1;€\r'.encode() + b'2;' + invalid + b'\n3;4\n'
    seen: list[bytes] = []

    def read_every_block() -> None:
        for block in records.read_record_blocks(
            io.BytesIO(payload), 'source.zip'
        ):
            seen.extend(block)

    with pytest.raises(
        ExtractionError, match=r'not valid UTF-8; line=3$'
    ) as raised:
        read_every_block()

    assert isinstance(raised.value.__cause__, UnicodeDecodeError)
    assert seen == ['h;ç'.encode(), '1;€'.encode()]


@pytest.mark.parametrize('read_bytes', [1, 2, 64])
@pytest.mark.parametrize(
    ('payload', 'message', 'has_decode_cause'),
    [
        (b'h\na;b;c\n\xff\n', r'exceeds 2 columns; line=2$', False),
        (b'h\n\xff\na;b;c\n', r'not valid UTF-8; line=2$', True),
        (b'h\n\xff;b;c\n', r'exceeds 2 columns; line=2$', False),
        (b'a;b;c\nok\n', r'exceeds 2 columns; line=1$', False),
        (b'\xff\nok\n', r'not valid UTF-8; line=1$', True),
    ],
    ids=[
        'limit-first',
        'encoding-first',
        'same-record',
        'first-line-limit',
        'first-line-encoding',
    ],
)
def test_encoding_and_limit_failures_keep_line_order(
    monkeypatch: pytest.MonkeyPatch,
    read_bytes: int,
    payload: bytes,
    message: str,
    has_decode_cause: bool,
) -> None:
    """The earliest failing line wins; limits win within one record."""
    monkeypatch.setattr(records, 'MAX_COLUMNS', 2)
    monkeypatch.setattr(records, 'READ_BYTES', read_bytes)

    with pytest.raises(ExtractionError, match=message) as raised:
        _read(payload)

    if has_decode_cause:
        assert isinstance(raised.value.__cause__, UnicodeDecodeError)
    else:
        assert raised.value.__cause__ is None


def test_large_multibyte_utf8_record_streams_with_bounded_allocations() -> (
    None
):
    """Near-limit multibyte records avoid quadratic copies and wide decodes."""
    body = b'a;' + ('€' * ((8 * 1024 * 1024 - 64) // 3)).encode('utf-8')
    payload = b'c1;c2\n' + body + b'\n'

    tracemalloc.start()
    try:
        observed = _read(payload)
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert observed == [b'c1;c2', body]
    assert peak_bytes < 20 * 1024 * 1024
