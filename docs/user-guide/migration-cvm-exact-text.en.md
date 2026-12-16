# CVM exact text preservation migration

The `exact-text-v1` contract writes every CVM column as Arrow `string`.
This changes persisted schemas: consumers depending on inferred `int64`,
`uint64`, `float64`, booleans, or nulls must migrate explicitly.
The original ZIP remains available after successful extraction.

| CSV input | Previous Parquet | `exact-text-v1` Parquet |
| --- | --- | --- |
| `000012345` | Integer without leading zeroes | `"000012345"` |
| `1.234567890123456789` | Rounded `float64` decimal | `"1.234567890123456789"` |
| `1e-400` | `0.0` | `"1e-400"` |
| `N/A`, `NULL`, `None` | Inferred null | Original text |
| Empty field | Inferred null | `""` |
| `TrUe` | Boolean | `"TrUe"` |
| Header-only CSV | Arrow `null` columns | Arrow `string` columns, zero rows |

## Regeneration and consumer cutover

1. Keep original ZIPs and previous output during migration.
2. Regenerate Parquets in a new directory using `automatic_extractor=True`.
   The download-only default, `automatic_extractor=False`, remains available.
3. Check `has_errors()` and completed `{DOC}_{YEAR}` identities.
4. Check regenerated files for `cvm.contract=exact-text-v1` metadata.
5. Convert only required columns according to your data dictionary and test
   those consumers before switching the directory read by the application.

A previous Parquet that already rounded values or removed zeroes cannot
recover original text. Regeneration requires the corresponding ZIP or a new
official download. Combining previous and new schemas in one dataset can
cause incompatibility or coercion; migrate into a new destination.

```python
from decimal import Decimal
from pathlib import Path

import pyarrow.parquet as pq

path = Path("cvm-exact/DFP/2024/dfp_cia_aberta_DRE_con_2024.parquet")
table = pq.read_table(path)
assert table.schema.metadata[b"cvm.contract"] == b"exact-text-v1"

raw_value = table.column("VL_CONTA")[0].as_py()
amount = Decimal(raw_value) if raw_value else None
```

Financial conversion also requires interpreting currency, scale, reporting
period, version, and statement type according to the CVM dataset. The pipeline
preserves supplied fields; accounting consistency of the declared filing
remains a consumer business validation.

## Integrity and operation

Before publication, the pipeline compares a SHA-256 of all decoded records
with the reopened Parquet content. Metadata includes `cvm.contract`,
`cvm.content-sha256`, `cvm.source-archive`, `cvm.source-archive-sha256`,
`cvm.source-member`, and
`cvm.source-encoding`. Extraction confirmation requires every expected Parquet
and its association with the consumed ZIP. Page checksums, complete reads,
and `fsync` protect persisted publication.

Every pass reads the same opened ZIP; source changes abort extraction before
publication.

### Output inventory

Parquets expected by the ZIP are published under their corresponding names,
replacing within the transaction the regular file that occupies one of those
names. A symbolic link at an expected name is rejected as `ExtractionError`:
extraction of that ZIP fails, the facade records the failure in
`failed_downloads`, and neither the link nor its target changes. Regular files
outside this inventory block reprocessing when `cvm.source-archive` associates
them with a ZIP of the same filename.
Without this identity, they remain caller data without filename recognition and
can coexist with new outputs even after success. Symbolic links outside the
inventory are not inspected and are also preserved.

The result confirms expected outputs without certifying every Parquet in the
directory. To replace a dataset, retain previous files, regenerate into a new
destination, and verify the data before switching consumers.

### Text contract limits

Quotes remain literal under the `QUOTE_NONE` dialect. Every record must have
exactly the header's fields. Since version 0.3.0, a row with fewer fields,
including a blank line in the middle or at the end of the file, fails as a
content defect, like a row with excess fields: the message reports the member,
record, line, expected and observed fields, and a value preview, the ZIP stays
in the destination, and no Parquet from that ZIP is published. Previously a
short row silently received trailing empty fields. A single terminator at the
end of the file (LF, CRLF, or CR) is not a blank line, and a header-only CSV
still produces an empty Parquet. In a single-column CSV, an empty line lacks no
field: it is an empty value, published as `""`. Empty or duplicate headers,
more than 4,096 columns, and physical records exceeding 8 MiB in UTF-8 also
fail explicitly. Row groups contain up to 50,000 rows, reduced to respect an
estimated 16 MiB data and offset budget; this budget is not an absolute process
RSS limit.

UTF-8 and UTF-8 BOM are validated completely. For non-UTF-8 sources, the
documented policy distinguishes CP1252 and Latin-1 from observed bytes.
An input without an encoding declaration can be ambiguous; original ZIP
bytes remain available for independent inspection.

Concurrent calls to one destination fail before ZIP replacement.
`.cvm-write-lock/owner.json` identifies the owning process. After abrupt
termination, the library retains that lock and requires explicit inspection
before recovery: confirm no active writer exists, preserve evidence, and
recover derived transaction state. The library never automatically takes
an unverifiable lock. Failures remain in the result; a Parquet's existence
alone does not establish success.
Follow the [manual recovery procedure](../reference/transactional-publication.en.md#manual-recovery-and-containers),
which distinguishes CVM's outer lock from Parquet transaction recovery.

IPE includes 2003 onward. `get_available_years().ipe_min_year` exposes that
minimum as a property; the four tuple fields continue to describe general
documents, ITR, CGVN/VLMO, and the current year.

See the [CVM reference](../reference/cvm-api.en.md) and
[testing guide](../dev-guide/testing.en.md) for the official campaign with
independent comparison of every file and record.
