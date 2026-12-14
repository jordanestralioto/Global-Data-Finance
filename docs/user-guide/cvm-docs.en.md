# CVM filings

Use `FundamentalStocksDataCVM` to download CVM filings by document type and year.
Downloads require internet access; Parquet conversion is optional.

## Choose documents and years

| Code | Content | First year |
| --- | --- | --- |
| `DFP` | Annual financial statements | 2010 |
| `ITR` | Quarterly information | 2011 |
| `FRE` | Reference form | 2010 |
| `FCA` | Registration form | 2010 |
| `CGVN` | Governance report | 2018 |
| `VLMO` | Traded and held securities | 2018 |
| `IPE` | Periodic and occasional documents | 2003 |

The table shows the first annual ZIP for each type in the
[official CVM directories](https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/).
`get_available_docs()` lists the types. In `get_available_years()`,
`ipe_min_year` gives the first IPE year (2003) and `general_min_year` gives
the first year for DFP, FCA, and FRE (2010).

## Download and convert

To convert the full history, omit `list_docs`, `initial_year`, and `last_year`.
The library selects each type from its first year through the current year,
including both bounds. This is the largest possible workload: in 2026, it
covers 109 ZIPs. In the
[reference measurement](../dev-guide/benchmarks.md#31-historical-baseline-v2-17-years-20102026-revision-703d9ab),
the 102 ZIPs from 2010 through 2026 alone took about 15 minutes and produced
70.8 million rows. For a first run, prefer a small range, such as
`list_docs=["DFP"]` with `initial_year=2023` and `last_year=2023`.

```python
from globaldatafinance import FundamentalStocksDataCVM

result = FundamentalStocksDataCVM().download(
    destination_path="./data_cvm",
    automatic_extractor=True,
)
if result.error_count_downloads > 0 or result.success_count_downloads == 0:
    raise RuntimeError(result.failed_downloads)
print(result.successful_downloads)
```

To backfill only the years before 2010, pass `list_docs=["IPE"]`,
`initial_year=2003`, and `last_year=2009` to the same call. This selects
the seven ZIPs from `IPE_2003` through `IPE_2009`. The destination can be
relative or absolute and must be writable.

| Option | Behavior |
| --- | --- |
| `list_docs` | List of codes. `None` or `[]` selects all types. |
| `initial_year` / `last_year` | Inclusive limits. Without explicit limits, selection uses the available minimums and the current year. |
| `automatic_extractor=False` | Default: saves ZIPs. |
| `automatic_extractor=True` | Saves ZIPs and converts their CSV files to Parquet. |

The [CVM reference](../reference/cvm-api.md) contains the full signature,
year limits, and exceptions.
To compare the library's catalog with the published ZIPs, use `--verify-cvm-catalog`
in the [external data validation run](../dev-guide/real-data-validation.md).

## Understand the generated files

Original ZIPs are retained, including attachments that are not CSV. Extraction
creates one Parquet per CSV with the same base name. ZIPs and Parquets go under
`{destination_path}/{DOC}/{YEAR}/`, for example:

```text
data_cvm/DFP/2023/
├── dfp_cia_aberta_2023.zip
└── dfp_cia_aberta_BPA_con_2023.parquet
```

Each Parquet name depends on the CSV files present in the ZIP.

Under the `exact-text-v1` contract, **all CVM columns contain text**. Leading
zeros, decimal separators, and literal tokens are preserved; empty fields are
`""`. Convert dates and numbers explicitly in your analysis. A header-only CSV
produces an empty Parquet with the defined columns.

Content is verified before publication. The Parquet batch can be recovered
after a failure; concurrent readers do not receive an instantaneous swap of
the whole directory. Details are in the [CVM reference](../reference/cvm-api.md)
and the [publication protocol](../reference/transactional-publication.md).

## Check success and handle failures

The return value is a `DownloadResultCVM`, not a data table:

- `successful_downloads` lists completed identifiers, such as `DFP_2023`.
- `failed_downloads` maps failures to their diagnostics.
- `failures` classifies each failure as `network`, `content`, or `local`,
  with `member` and `retry_after_seconds` when applicable; see the
  [failure classification](../reference/cvm-api.en.md#failure-classification).
- `success_count_downloads` and `error_count_downloads` summarize the batch.

Individual file failures are recorded in the result and may coexist with
completed downloads. Check these fields before continuing your analysis.
Parameter or path errors can raise exceptions immediately; see the
[documented exceptions](../reference/cvm-api.md).

When they finish, `download()` and `async_download()` also print a summary to
standard output, with each failure and its kind. ANSI colors appear only in a
terminal or a Jupyter notebook: redirected output and a terminal with
`TERM=dumb` get no color codes, and the `NO_COLOR` environment variable turns
colors off in any output.

In notebooks or applications with an active event loop, use
`await cvm.async_download(...)` with the same arguments and result, as described
in the [async API](../reference/cvm-api.md#async_download).

To adjust logs and attempts, see [logging](../dev-guide/logging-system.md)
and [retry](../dev-guide/retry-strategy.md). If you previously consumed Parquets
with inferred types, follow the [exact-text migration](migration-cvm-exact-text.md).

## Resume downloads with a checkpoint

Set `base_path` to a directory where the application has write access.

Record `successful_downloads` in an application-owned checkpoint. A year directory may remain after a failure. Request each pending year separately to respect gaps in history:

```python
import json
from pathlib import Path

from globaldatafinance import FundamentalStocksDataCVM

cvm = FundamentalStocksDataCVM()
base_path = Path("/data/cvm")
checkpoint = base_path / "completed-downloads.json"
completed_downloads = set()
if checkpoint.is_file():
    completed_downloads.update(json.loads(checkpoint.read_text(encoding="utf-8")))
current_year = cvm.get_available_years().current_year
refresh_years = {current_year}
for year in range(2020, current_year + 1):
    identifier = f"DFP_{year}"
    if identifier in completed_downloads and year not in refresh_years:
        continue
    result = cvm.download(
        destination_path=str(base_path), list_docs=["DFP"],
        initial_year=year, last_year=year, automatic_extractor=True,
    )
    if identifier in result.successful_downloads:
        completed_downloads.add(identifier)
        pending = checkpoint.with_suffix(".tmp")
        pending.write_text(json.dumps(sorted(completed_downloads)), encoding="utf-8")
        pending.replace(checkpoint)
    if result.has_errors():
        print(result.failed_downloads)
```

The example uses a checkpoint owned by a single process and refreshes the current year on each run. CVM may also revise earlier years: include them in `refresh_years` according to your application's policy. The checkpoint records previous successes; revalidate local artifacts before reusing them and remove identifiers whose files are missing or corrupted.
