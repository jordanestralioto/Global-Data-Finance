# B3 historical quotes

Use `HistoricalQuotesB3` to convert local annual COTAHIST files into one
consolidated Parquet. The library returns extraction status and metadata.

## Prepare the files

The extractor accepts local ZIP or TXT files named `COTAHIST_A{YYYY}.ZIP` or
`COTAHIST_A{YYYY}.TXT`. Obtain them from the
[official B3 page](https://www.b3.com.br/pt_br/market-data-e-indices/servicos-de-dados/market-data/historico/mercado-a-vista/cotacoes-historicas/)
and place them in an existing directory. The library does not download them.

```text
cotahist/
├── COTAHIST_A2022.ZIP
└── COTAHIST_A2023.TXT
```

Supply **every requested year**. If ZIP and TXT coexist for a year, both are
fully validated; ZIP is chosen only when their decompressed contents are
identical. Different contents cause failure. Keep the files unchanged during
extraction.

Inside a ZIP, exactly one COTAHIST member must be at the root, named
`COTAHIST_A{YYYY}.TXT`, `COTAHIST.A{YYYY}`, or `COTAHIST_A{YYYY}` with the
same year as the outer file. Missing, nested, ambiguous, or wrong-year members
are rejected. Sources must contain at least one valid `01` record in addition
to their controls.

### Quotation encoding

Release 0.3.0 added support for UTF-8 quotations. Pass the original ZIP or
TXT to `path_of_docs`. Each `01` quotation occupies **245 bytes in Latin-1**,
excluding the terminator. When a UTF-8 accent increases the physical width,
the reader converts the quotation in memory. It requires valid UTF-8, an exact
Latin-1 representation, and the full 245-byte layout. For example, `Â` in a
name occupies two bytes in the UTF-8 source and one in the layout.

Records that occupy 245 bytes retain their bytes. A source with accented
quotations in different encodings fails with `field=record_encoding`. Both
modes fully validate the header, trailer, fields, and excluded markets. An
invalid price in an auction also stops an `ações` extraction.

The `UTF8_QUOTATIONS` warning in `integrity.sources[].warnings` and in the
Parquet manifest counts converted quotations before filtering. Hashes and
coordinates identify the original source. To recover the physical bytes of
any quotation from a source with this warning, use
`registro_original.decode("latin-1").encode("utf-8")`.

### Diagnose UTF-8 text in records with an invalid width

In release 0.2.0, the reader required **245 physical bytes**, excluding the
line ending. The `field=record_length` error reported the physical line and
observed size. When strict conversion to Latin-1 produced 245 bytes, the
diagnostic indicated that UTF-8 encoding might explain the difference.

After confirming that the source is UTF-8, retain the original and create a
Latin-1 copy in a new directory. Use this Bash command for a ZIP with the
modern member.

```bash
(
  set -o pipefail
  mkdir ./cotahist_latin1 &&
    unzip -p ./cotahist/COTAHIST_A2026.ZIP COTAHIST_A2026.TXT \
    | iconv -f UTF-8 -t ISO-8859-1 \
    > ./cotahist_latin1/COTAHIST_A2026.TXT
)
```

If conversion fails, discard the partial copy and use a new directory to try
again. After a successful conversion, use `path_of_docs="./cotahist_latin1"`
for full validation. The conversion preserves text, lines, order, and values.
Retain the original and copy hashes. When you extract the copy, the hashes and
`registro_original` identify the converted source.

## Extract quotes

```python
from globaldatafinance import HistoricalQuotesB3


def main() -> None:
    b3 = HistoricalQuotesB3()
    result = b3.extract(
        path_of_docs="./cotahist",
        destination_path="./data_b3",
        assets_list=["ações", "opções"],
        initial_year=2022,
        last_year=2023,
        output_filename="quotes_2022_2023",
        processing_mode="fast",
    )
    if not result["success"]:
        raise RuntimeError(result["errors"])
    print(result["output_file"], result["total_records"])


if __name__ == "__main__":
    main()
```

This example creates `data_b3/quotes_2022_2023.parquet` after validating the
sources and verifying the final file. Years are inclusive. Set them explicitly;
the defaults span 1986 through the current year.

## Choose markets

Values in `assets_list` are aliases for COTAHIST markets. They do not select
companies by ticker. `ações` and `etf` use the same codes and include the spot
market (010) and fractional market (020).

| API value | Selection |
| --- | --- |
| `ações`, `etf` | Spot and fractional: `010`, `020` |
| `opções` | Call and put: `070`, `080` |
| `termo` | Term: `030` |
| `exercicio_opcoes` | Exercise: `012`, `013` |
| `forward` | Forward: `050`, `060` |
| `leilao` | Auction: `017` |
| `lote_bloco` | Block lot: `021` |
| `todos` | Every valid numeric TPMERC, including unknown codes |

The default `assets_list=None` means `todos`; an empty list is invalid.
`get_available_assets()` lists the accepted aliases. API values stay in
Portuguese, including when the rest of the program uses another language.

## Choose a mode and destination

| Option | When to use it |
| --- | --- |
| `processing_mode="fast"` | Default: processes files with concurrency bounded by CPU, memory, and source count. |
| `processing_mode="slow"` | Uses one worker and reduces memory use. |
| `destination_path` | Output directory; defaults to `path_of_docs`. |
| `output_filename` | Base name without directories; `.parquet` is optional and appended when absent. |
| `verbose=False` | Hides the final summary; progress bars remain visible. |

Both modes apply the same data and integrity rules. For worker and resource
settings, see [advanced usage](../dev-guide/advanced-usage.md).

With `verbose=True`, the default, the final summary goes to standard output,
with the outcome, the totals, the published Parquet file, if any, and each
error with its message. ANSI colors appear only in a terminal or a Jupyter
notebook: redirected output and a terminal with `TERM=dumb` get no color codes,
and the `NO_COLOR` environment variable turns colors off in any output.

### Free space before extraction

After validating sources and before opening staging, B3 requires the sum, in
bytes, of `2 * uncompressed_bytes + 256 * selected_quotes` for every selected
source on the destination filesystem. Uncompressed size covers the entire
annual file; quotation counts reflect market selection. This conservative
estimate allows for private per-source files and the consolidated output; it
does not measure peak disk use or the final compressed Parquet size. When
replacing existing outputs, the publisher also checks space for their full
backups because hard links may require a copy fallback. Insufficient space
produces `DiskFullError` and preserves the previous output.

## Check and consume the result

The main `ExtractionResultB3` fields are below. The complete list and exceptions
are in the [B3 reference](../reference/b3-api.md).
Inside an active event loop, use `await b3.extract_async(...)`; arguments and
results are identical. In scripts processing several sources with processes,
protect the call with `if __name__ == '__main__':`, as shown in the
[parallel processing example](../dev-guide/advanced-usage.md).
Eligible `fast` runs default to processes. A call made while a spawned child
imports the script raises `RuntimeError` before reading sources; the parent
includes the correction in `errors` if the pool terminates. Set
`GDF_B3_EXECUTOR_BACKEND=thread` before constructing `HistoricalQuotesB3` to
select threads. Downloads and other top-level script side effects must also
be inside the `__main__` guard.

| Field | How to use it |
| --- | --- |
| `success` | Check before consuming the output. |
| `errors` | Failure diagnostics by source or stage. |
| `output_file` | Path to the newly published Parquet; empty on failure. |
| `total_records` | Number of published rows. |
| `integrity` | Annual coverage, validation, provenance, and warnings. |

A missing year or invalid source returns failure and publishes no new output.
If all sources are valid but the filter selects no quotes, the result is
successful with an empty Parquet. Zero rows alone do not indicate an error.

Parquet uses [B3 schema v2](../reference/b3-schema-v2.md): exact decimal prices,
provenance fields, and the original record. Read it with PyArrow as shown in
the [quickstart](quickstart.md). For files produced by earlier versions, see
the [migration guide](migration-pyarrow-integrity.md).
