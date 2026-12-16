"""Console text degrades instead of failing on a legacy code page."""

import io
import sys
from collections.abc import Callable
from unittest.mock import patch

import pytest

from globaldatafinance.core.utils.console import (
    console_supports,
    console_supports_color,
    console_text,
    print_console,
)
from tests.support.console import TerminalStream, legacy_code_page_stdout

pytestmark = pytest.mark.unit


class _KernelStream(io.StringIO):
    """Stand-in for ``ipykernel.iostream.OutStream``, which is not a TTY."""

    __module__ = 'ipykernel.iostream'


def _closed_stream() -> io.StringIO:
    stream = io.StringIO()
    stream.close()
    return stream


@pytest.mark.parametrize(
    ('stream', 'environment', 'expected'),
    [
        pytest.param(TerminalStream, {}, True, id='terminal'),
        pytest.param(
            TerminalStream,
            {'TERM': 'xterm-256color'},
            True,
            id='capable-terminal',
        ),
        pytest.param(
            TerminalStream, {'TERM': 'dumb'}, False, id='dumb-terminal'
        ),
        pytest.param(
            TerminalStream,
            {'NO_COLOR': ''},
            True,
            id='empty-no-color-is-ignored',
        ),
        pytest.param(TerminalStream, {'NO_COLOR': '1'}, False, id='no-color'),
        pytest.param(io.StringIO, {}, False, id='redirected'),
        pytest.param(_KernelStream, {}, True, id='jupyter-kernel'),
        pytest.param(
            _KernelStream, {'TERM': 'dumb'}, True, id='jupyter-ignores-term'
        ),
        pytest.param(
            _KernelStream, {'NO_COLOR': '1'}, False, id='jupyter-with-no-color'
        ),
        pytest.param(_closed_stream, {}, False, id='closed-stream'),
        pytest.param(lambda: None, {}, False, id='no-stdout'),
    ],
)
def test_color_follows_the_output_and_environment(
    monkeypatch: pytest.MonkeyPatch,
    stream: Callable[[], object],
    environment: dict[str, str],
    expected: bool,
) -> None:
    """Only output that renders ANSI codes receives them."""
    monkeypatch.setattr(sys, 'stdout', stream())
    for variable in ('NO_COLOR', 'TERM'):
        monkeypatch.delenv(variable, raising=False)
    for variable, value in environment.items():
        monkeypatch.setenv(variable, value)

    assert console_supports_color() is expected


def test_legacy_code_page_replaces_only_unencodable_characters() -> None:
    """Accented text survives while unsupported symbols become markers."""
    with legacy_code_page_stdout():
        assert not console_supports('📊 ✓')
        assert console_text('📊 ✓ ação 100%') == '? ? ação 100%'


def test_utf8_output_keeps_presentation_text_unchanged() -> None:
    """Capable consoles keep the original glyphs."""
    stream = io.TextIOWrapper(io.BytesIO(), encoding='utf-8')
    with patch('sys.stdout', stream):
        assert console_supports('📊 █ ✓')
        assert console_text('📊 █ ✓') == '📊 █ ✓'


def test_stream_without_encoding_is_treated_as_unicode() -> None:
    """In-memory replacements such as StringIO accept any text."""
    with patch('sys.stdout', new_callable=io.StringIO) as stream:
        print_console('📊 B3')

    assert stream.getvalue() == '📊 B3\n'


def test_unknown_stream_encoding_falls_back_to_ascii() -> None:
    """An unusable encoding name cannot abort presentation output."""

    class UnknownEncodingStream(io.StringIO):
        encoding = 'not-a-real-codec'

    with patch('sys.stdout', new_callable=UnknownEncodingStream):
        assert not console_supports('a')
        assert console_text('ação ✓') == 'a??o ?'


def test_print_console_writes_encodable_line_to_legacy_stdout() -> None:
    """Printing through the helper never raises UnicodeEncodeError."""
    with legacy_code_page_stdout() as written:
        print_console('📥 download ✓')

    assert written() == '? download ?\n'
