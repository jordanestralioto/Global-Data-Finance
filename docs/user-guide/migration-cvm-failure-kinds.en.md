# Migration 0.3.0: classified CVM failures

Version `0.3.0` classifies every CVM download failure, honors `Retry-After`,
and rejects CSV rows with fewer fields. The signature and return value of
`download()` are unchanged, and `failed_downloads` remains a `dict[str, str]`
with the same keys.

```python
from globaldatafinance import (
    DownloadFailureCVM,
    DownloadResultCVM,
    FailureKind,
    FundamentalStocksDataCVM,
)
```

## Changes for consumers

| Change | Required action |
| --- | --- |
| `DownloadResultCVM.failures` | Use `failures[key].kind` to decide between retrying (`network`), retaining (`content`), or investigating (`local`); do not parse the text. |
| Item failures in the result | A `SecurityError` from the destination or extraction, or an unexpected error after the call starts, becomes a `local` failure and no longer stops the other items; a rejected redirect is `network`. Exceptions remain for invalid arguments and destinations before the start. |
| ZIP kept after a content failure | The defective ZIP stays at `<destination>/<CATEGORY>/<YEAR>/<zip name>` without Parquet. In reused directories it replaces the previous ZIP of the same name, and old Parquets still point to the previous ZIP through `cvm.source-archive-sha256`. A ZIP rejected by the safety policy also stays under its final name, unextracted; do not unpack it on your own without checking `failures`. |
| Content failure text | `content` messages are now deterministic and carry the final ZIP name instead of an absolute path. ZIP defects no longer use the generic `Downloaded file corrupted, incomplete, or invalid ZIP` text. |
| HTTP 200 body without a ZIP | Now a `network` failure; with retries configured it enters the retry policy. |
| `Retry-After` | With `DATAFINANCE_NETWORK_MAX_RETRIES=0`, read `retry_after_seconds` and reschedule; with retries, the library waits the larger of the request and the backoff. Only seconds and the three RFC 9110 HTTP-date forms, in GMT, are read; any other form is ignored. |
| Short or blank row | No longer padded with empty fields; it fails as `content`. In a single-column CSV, an empty line is an empty value, published as `""`. |
| Removals without aliases | Review the [removals table](migration-pyarrow-integrity.en.md#breaking-removals-in-030): internal B3 names, `EmptyDirectoryError`, and the `DATAFIN_LOG_LOG_FILE` variable no longer exist. |

## Using the classified result

```python
result = FundamentalStocksDataCVM().download(
    destination_path="/data/cvm/DFP-2024",
    list_docs=["DFP"],
    initial_year=2024,
    last_year=2024,
    automatic_extractor=True,
)
for key, failure in result.failures.items():
    if failure.kind is FailureKind.NETWORK:
        wait = failure.retry_after_seconds
    elif failure.kind is FailureKind.CONTENT:
        evidence = (failure.member, failure.message)
```

`DownloadFailureCVM` is immutable and rejects invalid combinations: `member` is
only valid for `content`, and `retry_after_seconds` and `http_status` are only
valid for `network`. A `DownloadResultCVM` built only from `failed_downloads`
receives `local` failures, and every result keeps copies of the given
collections without changing the caller's. The complete rule is in the
[failure classification](../reference/cvm-api.en.md#failure-classification)
and the [technical decision](../decisions/cvm-download-failure-classification.en.md).

## Release notes for 0.3.0

**Changes in this version:**

- **Classified failures:** `DownloadResultCVM.failures` follows
  `failed_downloads` with `DownloadFailureCVM` (`kind`, `message`, `member`,
  `retry_after_seconds`, `http_status`). Every item failure stays in the result,
  including the extraction `SecurityError` and the `zlib.error` from a damaged
  member, which previously escaped `download()`. Every ZIP defect, including a
  missing CSV, is `content` only with HTTP 200 and a decimal `Content-Length`
  equal to the received bytes; a disk failure to read or seek the file is
  `local`, even when the ZIP reader reports it as an invalid ZIP or discards
  it.
- **Retry-After:** the status and `Retry-After` are kept in `NetworkError` and
  in the result, even when the error page arrives compressed. Seconds, even
  with leading zeros, and HTTP-dates in the IMF-fixdate, RFC 850, or asctime
  form, in GMT, are accepted. Without retries there is no wait; with retries the
  wait honors the server, up to 300 seconds.
- **Short rows rejected:** a row with fewer fields, including a blank line,
  fails as `content` with the member, record, line, expected and observed
  fields, and a value preview. The padding path was removed.

**New public classes** in `globaldatafinance`: `DownloadResultCVM`,
`DownloadFailureCVM`, and `FailureKind`.

**Data compatibility:** for files without short rows, Parquets equal the 0.2.0
outputs: the same `cvm.content-sha256`, rows, text schema, and six `cvm.*` keys,
with `cvm.contract` equal to `exact-text-v1`.

**Categories, years, and dependencies:** document types, the first years from
`get_available_years()`, including `ipe_min_year`, and runtime dependencies are
unchanged since 0.2.0. The library supports Python 3.12 through 3.14 and pyarrow
`>=26.0.0,<27.0.0`.

**Other changes since 0.2.0:**

- `EmptyDirectoryError` was removed from `globaldatafinance.macro_exceptions`.
- `RequestsAdapter.async_head` and `RequestsAdapter.async_download_file` were
  removed from `globaldatafinance.macro_infra`;
  `async_download_to_staging_file` gained the optional `response_observer`
  argument.
- `CorruptedZipError` gained the optional `member` attribute, and
  `NetworkError` gained `status_code` and `retry_after_seconds`.
- ZIP member names with control characters, format characters (such as the
  bidirectional controls), or line separators are now refused as unsafe, for
  CVM and B3. No name in the reference CVM archive set is affected.
- B3: the COTAHIST reader now uses columnar conversion and accepts UTF-8 quotes
  when strict conversion yields the Latin-1 layout, as described in the
  [B3 guide](b3-docs.en.md#quotation-encoding).
- Internal B3 names exported in 0.2.0, such as `ParquetWriterB3`,
  `CreateSetToDownloadUseCaseB3`, `ValidateCotahistInputUseCaseB3`, and
  `ExtractHistoricalQuotesUseCaseB3.execute_sync()`, were removed without
  aliases, and `ProcessingCancelled` was renamed `ProcessingCancelledError`.
  The [removals table](migration-pyarrow-integrity.en.md#breaking-removals-in-030)
  lists each name and its replacement.
- The `DATAFIN_LOG_LOG_FILE` variable was renamed `DATAFIN_LOG_FILE`: the old
  name raises `ValidationError` when `LoggingSettings()` is created, and
  unprefixed `LOG_FILE` is no longer read.
- `AvailableYearsCVM.get_minimal_ipe_year()` was removed; use
  `get_available_years().ipe_min_year`. With `initial_year=None`,
  `AvailableYearsCVM.return_range_years()` and `generate_range_years()` now
  start in 2003, the first catalog year, instead of 2010. In `download()`, each
  type still starts at its own first year.
- HTTP redirects: a request that starts on HTTPS never continues on another
  scheme, and a rejected hop raises `SecurityError`. `RequestsAdapter` gained
  `allow_cross_origin_redirects`, which defaults to `True`. CVM follows
  redirects only within `https://dados.cvm.gov.br`; a rejected redirect is a
  `network` failure without retries. See
  [HTTP Limits and Redirects](../dev-guide/retry-strategy.en.md#http-limits-and-redirects).
- Console summaries: ANSI colors appear only in a terminal or a Jupyter
  notebook, and `NO_COLOR` or `TERM=dumb` turns them off. The CVM summary shows
  each failure kind, and a failed B3 extraction prints `✗ Extraction failed.`
  without the generated file section.
- `HistoricalQuotesResultFormatter.determine_success()` now takes the
  `integrity` report instead of the whole result; the facade's `success` is
  unchanged.
- `PublicationPhase` is now exported by
  `globaldatafinance.macro_infra.transactional_publication`.
