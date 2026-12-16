# CVM download failure classification

**Status:** Accepted
**Date:** 2026-12-11
**Scope:** public result of `FundamentalStocksDataCVM.download()`,
`Retry-After`, and CVM CSV row validation

## Context

Consumers that schedule downloads through their own queue use the library with
`DATAFINANCE_NETWORK_MAX_RETRIES=0` and must decide, item by item, whether to
download again, retain the file, or alert. Through 0.2.0, `failed_downloads`
carried only text: one prefix could mean a network, content, or local failure,
and some item failures, such as a destination `SecurityError` or a `zlib.error`
from a damaged member, escaped `download()` and discarded the result of the
other items. A server could request a wait through `Retry-After`, but the status
and header were discarded. A short CSV row was silently padded with empty text
and would be published as valid data.

## Decision

`DownloadResultCVM.failures` follows `failed_downloads` with the same keys and
the same text in `DownloadFailureCVM.message`. `FailureKind` separates:

- `network`: the complete ZIP did not arrive. This covers HTTP status errors,
  timeouts, connection, TLS, and DNS failures, bodies truncated or different
  from `Content-Length`, refused redirects, the byte limit, and HTTP 200 without
  the ZIP signature (`PK\x03\x04`, or `PK\x05\x06` for an empty ZIP).
- `content`: the ZIP arrived whole and the defect is in its bytes.
- `local`: disk, permission, write, destination, lock, verification after
  writing, and every unexpected error.

Classification uses types, never text. `content` is a closed list of points
that inspect the ZIP bytes; everything else is `local`. When in doubt, a failure
is never `content`. A failure to read or seek the file itself is `local`, even
when Python's ZIP reader reports it as an invalid ZIP or discards it: the
failure is recorded on the open file instead of being inferred from the error
the reader returns. A ZIP offset that points before the start or past the end
of the file, a member that fails to decompress (DEFLATE, BZIP2, LZMA, or, on
Python 3.14, Zstandard), and a local header name that does not decode are
defects of the bytes.

Every defect of the ZIP itself, including a ZIP without members or without CSV,
is `content` only when HTTP 200 and a `Content-Length` equal to the received
bytes prove a complete transfer; without that proof the failure is `network`.
Opening the ZIP and matching its CRCs do not replace that proof, and
`Content-Length` only counts when it is written with ASCII decimal digits alone.
CSV defects are always `content`, because they only appear after the ZIP opened
and every member CRC matched.

After a `content` failure the ZIP is promoted to its final name through the same
protected path as a success and is never extracted; no Parquet from that ZIP is
published. `member` only receives names that passed the naming policy; an unsafe
name leaves `member` empty and appears escaped in the message.

`content` messages are deterministic: they contain the reason, member, record,
line, expected and observed fields, a value preview, and the final ZIP name, and
never an absolute path, temporary name, SHA-256, byte offset, time, or attempt
number. A consumer can compare them across regenerated revisions of the same
file.

Once the call starts, every item failure goes to the result; only cancellation
stops the call. Exceptions remain limited to invalid arguments and destinations
rejected before the start.

Every HTTP error response has its `Retry-After` read as seconds, written with
ASCII digits alone and allowing leading zeros, or as an HTTP-date in one of the
three RFC 9110 forms (IMF-fixdate, RFC 850, or asctime), always in GMT and with
the weekday matching the date. Any other form is ignored. With zero retries the
library never waits and returns the requested value without a cap. With retries
it waits the larger of `Retry-After` and the backoff; a request above 300
seconds ends the attempts without retrying early.

Every CSV row must have exactly the header's fields. A short row, including a
blank line, is rejected as `content`, like a row with excess fields. In a
single-column CSV, an empty line lacks no field: it is an empty value, published
as `""`. The padding path and the padded digest were removed.

## Consequences

- Files without short rows produce the same Parquets as 0.2.0: the same
  `cvm.content-sha256`, rows, text schema, and six `cvm.*` keys, with
  `cvm.contract` equal to `exact-text-v1`.
- A ZIP with a content defect replaces a previous ZIP of the same name when a
  directory is reused. Old Parquets in that directory still point, through
  `cvm.source-archive-sha256`, to the previous ZIP.
- A ZIP rejected by the safety policy (a member outside the destination, a
  symbolic link, a special file, an encrypted member, or one above the
  decompression limits) also stays under its final name, even with
  `automatic_extractor=False`. The library never extracts it; anyone who
  unpacks files from the directory on their own must check `failures` first.
- A `local` item failure with `SecurityError` no longer stops the other items;
  each item keeps its own destination identity checks and the error is still
  logged with its traceback.
- The library cannot tell apart a truncated file served by the origin itself
  with a consistent `Content-Length`; the consumer's size check remains the
  defense for that case.
- In B3, only the shared member-name validation changes: control and format
  characters and line separators are now rejected, as in CVM.
