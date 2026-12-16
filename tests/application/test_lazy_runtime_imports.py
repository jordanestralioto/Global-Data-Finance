"""Fresh-process guarantees for the package's lazy runtime import graph."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

import pytest

from scripts.process_runner import run_process

pytestmark = pytest.mark.integration

_ROOT = Path(__file__).resolve().parents[2]
_ENGINES = ('pandas', 'numpy', 'pyarrow', 'polars')


def _run_probe(program: str) -> dict[str, bool]:
    """Run one exact import scenario in a clean Python interpreter."""
    result = run_process(['python', '-c', program], cwd=_ROOT)
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    return cast(dict[str, bool], json.loads(lines[-1]))


def _engine_state() -> str:
    """Return child-process code that serializes loaded engine module roots."""
    return (
        'import json, sys\n'
        "roots = ('pandas', 'numpy', 'pyarrow', 'polars')\n"
        'sys.stdout.write(json.dumps({root: any((name == root or '
        "name.startswith(root + '.')) and sys.modules[name] is not None "
        'for name in sys.modules) for root in roots}) + "\\n")\n'
    )


def _program(*lines: str) -> str:
    """Build a readable child-process program with a final newline."""
    return '\n'.join(lines) + '\n'


def test_root_and_facade_imports_are_engine_free() -> None:
    """Discovery stays cheap until an extraction operation is chosen."""
    state = _run_probe(
        _program(
            'import globaldatafinance',
            'from globaldatafinance import (',
            '    FundamentalStocksDataCVM,',
            '    HistoricalQuotesB3,',
            ')',
            'FundamentalStocksDataCVM()',
            'HistoricalQuotesB3()',
        )
        + _engine_state()
    )

    assert state == dict.fromkeys(_ENGINES, False)


def test_cvm_csv_pipeline_instantiation_is_engine_free() -> None:
    """Importing and constructing the CVM pipeline remains engine-free."""
    state = _run_probe(
        _program(
            'from globaldatafinance.brazil.cvm.ingestion.'
            'csv_pipeline import CvmCsvParquetPipeline',
            "pipeline = CvmCsvParquetPipeline('dummy.zip', 'dummy.csv')",
        )
        + _engine_state()
    )

    assert state == dict.fromkeys(_ENGINES, False)


def test_lookup_and_non_extracting_download_are_engine_free() -> None:
    """Read-only lookup and download orchestration stay light."""
    state = _run_probe(
        _program(
            'from globaldatafinance import (',
            '    FundamentalStocksDataCVM,',
            '    HistoricalQuotesB3,',
            ')',
            'from unittest.mock import patch',
            'from globaldatafinance.brazil.cvm import fundamental_stocks_data',
            'from globaldatafinance.brazil.cvm.ingestion.models '
            'import DownloadResultCVM',
            'b3 = HistoricalQuotesB3()',
            'b3.get_available_assets()',
            'b3.get_available_years()',
            'cvm = FundamentalStocksDataCVM()',
            'with patch.object(',
            '    fundamental_stocks_data.DownloadDocumentsUseCaseCVM,',
            "    'execute',",
            '    return_value=DownloadResultCVM(),',
            '):',
            "    cvm.download('/tmp', list_docs=['DFP'],",
            '        initial_year=2024,',
            '        last_year=2024,',
            '        automatic_extractor=False,',
            '    )',
        )
        + _engine_state()
    )

    assert state == dict.fromkeys(_ENGINES, False)


def test_foundation_logging_is_engine_free() -> None:
    """Foundations use managed handlers without depending on their setup."""
    state = _run_probe(
        _program(
            'import logging, tempfile',
            'from pathlib import Path',
            'from globaldatafinance.core.logging_config import (',
            '    LoggingSettings, setup_logging,',
            ')',
            'from globaldatafinance.core.utils.files import remove_file',
            'from globaldatafinance.core.utils.resource_monitor import (',
            '    ResourceMonitor,',
            ')',
            'with tempfile.TemporaryDirectory() as directory:',
            '    root = Path(directory)',
            "    log_file = root / 'library.log'",
            '    setup_logging(',
            "        LoggingSettings(level='DEBUG', log_file=log_file)",
            '    )',
            "    target = root / 'source.csv'",
            "    target.write_text('value\\n1\\n')",
            '    remove_file(target)',
            '    ResourceMonitor.create_isolated()',
            '    content = log_file.read_text()',
            '    assert not target.exists()',
            "    assert 'globaldatafinance.core.utils.files' in content",
            "    assert 'Removed file:' in content",
            "    assert 'ResourceMonitor initialized' in content",
            '    logging.shutdown()',
        )
        + _engine_state()
    )

    assert state == dict.fromkeys(_ENGINES, False)


def test_cvm_and_b3_extractions_load_arrow_but_not_pandas_or_polars() -> None:
    """Both productive paths activate their single Arrow engine on demand."""
    cvm_state = _run_probe(
        _program(
            'import tempfile, zipfile',
            'from pathlib import Path',
            'from globaldatafinance.brazil.cvm.ingestion.extract '
            'import CvmParquetExtractor',
            'with tempfile.TemporaryDirectory() as directory:',
            '    root = Path(directory)',
            "    with zipfile.ZipFile(root / 'source.zip', 'w') as archive:",
            "        archive.writestr('source.csv', b'value\\n1\\n')",
            '    extractor = CvmParquetExtractor()',
            "    extractor.extract(str(root / 'source.zip'), str(root))",
            "    assert (root / 'source.parquet').is_file()",
        )
        + _engine_state()
    )
    b3_state = _run_probe(
        _program(
            'import tempfile',
            'from pathlib import Path',
            'from globaldatafinance import HistoricalQuotesB3',
            'from tests.support.builders import (',
            '    build_cotahist_record,',
            '    write_cotahist_zip,',
            ')',
            'with tempfile.TemporaryDirectory() as directory:',
            '    root = Path(directory)',
            '    write_cotahist_zip(',
            '        root, year=2024, records=[build_cotahist_record()]',
            '    )',
            '    outcome = HistoricalQuotesB3().extract(',
            '        str(root),',
            "        ['ações'],",
            '        2024, 2024, str(root),',
            "        'result', 'slow', False,",
            '    )',
            "    assert outcome['success'] is True",
            "    assert outcome['total_records'] == 1",
            "    assert Path(outcome['output_file']).is_file()",
        )
        + _engine_state()
    )

    assert cvm_state['pandas'] is False
    assert cvm_state['numpy'] is False
    assert cvm_state['pyarrow'] is True
    assert cvm_state['polars'] is False
    assert b3_state['pandas'] is False
    assert b3_state['pyarrow'] is True
    assert b3_state['polars'] is False


def _conversion_recorder() -> str:
    """Return child-process code recording PyArrow's pandas-probing calls."""
    return _program(
        'import json, sys, traceback',
        'import pyarrow, pyarrow.lib',
        'calls = []',
        'def recording(name, original):',
        '    def wrapper(obj, *args, **kwargs):',
        "        probing = name == 'scalar' or not hasattr(",
        "            obj, '__arrow_c_array__'",
        '        )',
        '        frames = [',
        '            f"{frame.filename}:{frame.lineno}"',
        '            for frame in traceback.extract_stack()[:-1]',
        "            if 'globaldatafinance' in frame.filename",
        '        ]',
        '        if probing and frames:',
        '            label = f"{name}({type(obj).__name__})"',
        "            calls.append(f'{label} {frames[-1]}')",
        '        return original(obj, *args, **kwargs)',
        '    return wrapper',
        'for module in (pyarrow, pyarrow.lib):',
        "    module.array = recording('array', pyarrow.lib.array)",
        "    module.scalar = recording('scalar', pyarrow.lib.scalar)",
    )


def test_extractions_never_route_python_values_through_pandas_detection() -> (
    None
):
    """Arrow values are built from buffers, so PyArrow never probes pandas.

    ``pyarrow.array`` and ``pyarrow.scalar`` import pandas whenever NumPy is
    installed, including for Python scalars passed to compute kernels. Both
    extraction paths must avoid them even when NumPy and pandas are absent;
    the Latin-1 and control-character quotes exercise columnar transcoding and
    the B3 scalar fallback.
    """
    result = _run_probe(
        _conversion_recorder()
        + _program(
            'import tempfile, zipfile',
            'from pathlib import Path',
            'import pyarrow.parquet as pq',
            'from globaldatafinance import HistoricalQuotesB3',
            'from globaldatafinance.brazil.b3_data.historical_quotes.'
            'cotahist_parser import columnar_fields',
            'from globaldatafinance.brazil.b3_data.historical_quotes.'
            'parquet_writer import session as b3_session',
            'from globaldatafinance.brazil.cvm.ingestion.extract '
            'import CvmParquetExtractor',
            'from tests.support.builders import (',
            '    build_cotahist_record,',
            '    write_cotahist_zip,',
            ')',
            'paths_hit = {"latin1_columnar": 0, "scalar_fallback": 0}',
            'orig_latin1 = columnar_fields.arrow_binary_array',
            'def track_latin1(*args, **kwargs):',
            '    paths_hit["latin1_columnar"] += 1',
            '    return orig_latin1(*args, **kwargs)',
            'orig_scalar = (',
            '    b3_session.B3ParquetWriterSession._csv_rows_to_batches',
            ')',
            'def track_scalar(rows, schema):',
            '    paths_hit["scalar_fallback"] += len(rows)',
            '    return orig_scalar(rows, schema)',
            'columnar_fields.arrow_binary_array = track_latin1',
            'b3_session.B3ParquetWriterSession._csv_rows_to_batches = (',
            '    staticmethod(track_scalar)',
            ')',
            'with tempfile.TemporaryDirectory() as directory:',
            '    root = Path(directory)',
            '    ascii_quote = build_cotahist_record()',
            "    name = 'CONSTRUÇÃO'.ljust(12)",
            '    latin1_quote = ascii_quote[:27] + name + ascii_quote[39:]',
            "    tab = 'A\\tB'.ljust(12)",
            '    scalar_quote = ascii_quote[:27] + tab + ascii_quote[39:]',
            '    records = [ascii_quote] * 63 + [latin1_quote, scalar_quote]',
            '    write_cotahist_zip(root, year=2024, records=records)',
            '    b3_result = HistoricalQuotesB3().extract(',
            "        str(root), ['ações'], 2024, 2024, str(root),",
            "        'result', 'slow', False,",
            '    )',
            "    b3_output = Path(b3_result['output_file'])",
            '    b3_rows = (',
            '        pq.ParquetFile(b3_output).metadata.num_rows',
            '        if b3_output.is_file() else 0',
            '    )',
            "    with zipfile.ZipFile(root / 'source.zip', 'w') as archive:",
            "        payload = b'a;b\\r\\n1;\\r\\n2;3\\r\\n'",
            "        archive.writestr('source.csv', payload)",
            '    CvmParquetExtractor().extract(',
            "        str(root / 'source.zip'), str(root)",
            '    )',
            "    cvm_output = root / 'source.parquet'",
            '    cvm_rows = (',
            '        pq.ParquetFile(cvm_output).metadata.num_rows',
            '        if cvm_output.is_file() else 0',
            '    )',
            'payload = {',
            "    'calls': calls,",
            "    'b3_success': b3_result['success'],",
            "    'b3_records': b3_result['total_records'],",
            "    'b3_rows': b3_rows,",
            "    'latin1_columnar': paths_hit['latin1_columnar'] > 0,",
            "    'scalar_fallback': paths_hit['scalar_fallback'] > 0,",
            "    'cvm_rows': cvm_rows,",
            '}',
            "sys.stdout.write(json.dumps(payload) + '\\n')",
        )
    )

    assert result == {
        'calls': [],
        'b3_success': True,
        'b3_records': 65,
        'b3_rows': 65,
        'latin1_columnar': True,
        'scalar_fallback': True,
        'cvm_rows': 2,
    }
