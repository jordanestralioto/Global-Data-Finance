# B3 Parquet Schema v2

The default Parquet schema produced by `HistoricalQuotesB3` is version `2`.
The 20 historical fields retain their order and logical values; v2 adds
official COTAHIST fields, the record type, provenance, and the full quotation.
Every field is required except `data_vencimento`. The footer carries the
integrity manifest and logical schema fingerprint.

## Columns

| Column                   | Type                         | Description                                       |
| ------------------------ | ---------------------------- | ------------------------------------------------- |
| `data_pregao`            | `date32[day]`                | Trading session date                              |
| `codigo_bdi`             | `large_string`               | BDI market classification code                   |
| `ticker`                 | `large_string`               | Trading symbol (e.g., PETR4)                      |
| `tipo_mercado`           | `large_string`               | Market type                                       |
| `nome_resumido`          | `large_string`               | Issuer short name                                 |
| `especificacao_papel`    | `large_string`               | Security specification (e.g., ON, PN)             |
| `preco_abertura`         | `decimal128(38, 2)`          | Opening price                                     |
| `preco_maximo`           | `decimal128(38, 2)`          | Session high price                                |
| `preco_minimo`           | `decimal128(38, 2)`          | Session low price                                 |
| `preco_medio`            | `decimal128(38, 2)`          | Average price                                     |
| `preco_fechamento`       | `decimal128(38, 2)`          | Closing price                                     |
| `melhor_oferta_compra`   | `decimal128(38, 2)`          | Best bid                                          |
| `melhor_oferta_venda`    | `decimal128(38, 2)`          | Best ask                                          |
| `numero_negocios`        | `int64`                      | Number of trades                                  |
| `quantidade_total`       | `int64`                      | Total traded quantity                             |
| `volume_total`           | `decimal128(38, 2)`          | Total monetary turnover                           |
| `data_vencimento`        | `date32[day]`                | Options/term expiration date; nullable            |
| `fator_cotacao`          | `int64`                      | Quotation scaling factor                          |
| `codigo_isin`            | `large_string`               | ISIN code                                         |
| `numero_distribuicao`    | `int64`                      | Distribution number                               |
| `prazo_termo`            | `large_string`               | PRAZOT kept as text, including leading zeros      |
| `moeda_referencia`       | `large_string`               | MODREF reference currency code                    |
| `preco_exercicio`        | `decimal128(38, 2)`          | PREEXE exact decimal with scale 2                 |
| `indicador_correcao`     | `large_string`               | INDOPC code preserved, including `"0"`            |
| `preco_exercicio_pontos` | `decimal128(38, 6)`          | PTOEXE exact decimal with scale 6                 |
| `tipo_registro`          | `large_string`               | Record identifier (`"01"`)                        |
| `id_fonte`               | `large_string`               | SHA-256 of uncompressed COTAHIST contents          |
| `arquivo_origem`         | `large_string`               | COTAHIST input filename                           |
| `membro_origem`          | `large_string`               | Selected ZIP member; empty for TXT                |
| `ano_origem`             | `int64`                      | Year validated from the filename                  |
| `linha_origem`           | `int64`                      | One-based physical source line                    |
| `registro_original`      | `fixed_size_binary[245]`     | Complete `01` record in Latin-1 without a terminator |

For a Latin-1 source, `registro_original` contains the physical quotation
bytes. For a source with the `UTF8_QUOTATIONS` warning, use
`registro_original.decode("latin-1").encode("utf-8")` to recover the exact
physical bytes. In both cases, `id_fonte` identifies the physical uncompressed
contents, including line terminators.

`preco_exercicio` and `preco_exercicio_pontos` use exact decimals with scales
2 and 6; financial values never pass through floating point. Positions follow
the [official B3 layout](https://www.b3.com.br/data/files/33/67/B9/50/D84057102C784E47AC094EA8/SeriesHistoricas_Layout.pdf).

## Reading and migration

### Ordered row digest

Each source has a SHA-256 computed in schema and physical-line order. The
prefix is `GLOBALDATAFINANCE-B3-ROW-DIGEST` followed by a zero byte, version
`2` as a 4-byte unsigned integer, and the column count as a 2-byte unsigned
integer. All framing integers are big-endian. Each column name receives an
`N` tag, its UTF-8 byte length as an 8-byte integer, and its content.

Each row starts with `R`. Null uses only `Z`; text, ISO dates, decimal
integers, and financial values at their declared scale use `S`, an 8-byte
UTF-8 byte length, and content. `registro_original` uses `B`, an 8-byte
length, and the ASCII bytes of its standard padded Base64 representation.
This distinguishes null from empty text and preserves order and repeated
occurrences. The oracle implements this contract independently and compares
the digests and other manifest facts with reconciled raw source data.

Preflight, replay, and verification readback produce the same version 2
byte stream. Consecutive 245-byte printable Latin-1 quotations (including
lossless UTF-8 quotations narrowed to that layout) are processed in bounded
runs: preflight and replay share field validation; preflight derives canonical
strings with Arrow kernels, and replay builds the typed columns directly.
These derivations are independent, so any disagreement fails the digest
comparison before publication. Lines with control characters, mixed encodings,
short interrupted runs, and any run with an invalid record go through the
scalar parser, which keeps the same message, line, and field for the first
error.

Framing groups canonical columns with Arrow operations in segments of up to
5,000 rows. In verification readback, each segment ends at its source
boundary; sources with no selected quotations also have their digest
checked.

Common length headers use bounded constant tables. These tables contain
only tags and lengths, without retaining financial values or source content.

Before merging, each temporary Parquet is checked for schema, complete
footer, manifest, and row count. The merge repeats schema and metadata
validation when opening each temporary and compares consumed batches with
the footer row count independently of row-group flushes. On the scalar
path, CSV-to-Arrow conversion also requires one row per original record
before building the provenance buffer. The final artifact undergoes one
complete readback in bounded batches to verify values, provenance, order,
and per-source digests before transactional publication. Replay and source
identity checks remain mandatory.

Verification readback converts dates, integers, and decimals to canonical
strings by column with Arrow, preserving decimal scale without floating
point. Column framing also uses Arrow operations, with standard Base64
for original bytes. All 32 columns participate in the digest. Provenance,
date, null, order, and count checks continue to cover every row, including
batches that cross source boundaries.

### Reading

Source numeric fields must contain only ASCII digits across their full width;
leading and trailing spaces are rejected. `indicador_correcao` validates the
single INDOPC digit and preserves it as text. Alphanumeric BDI, PRAZOT, MODREF,
and ISIN retain their text contracts. `data_vencimento` accepts eight spaces or
`00000000` as absence and preserves valid dates, including `99991231`.

Use `pyarrow.parquet.read_table()` to load the complete table, or
`pyarrow.parquet.ParquetFile(...).iter_batches()` with `batch_size=200_000` for
memory-bounded work. PyArrow is the production engine and the recommended
reader. Pandas remains compatible as a downstream reader, but consumers must
install it separately.

Schema v1 files cannot be promoted or filled with missing data. Regenerate
them from the original COTAHIST files using the
[v2 migration guide](../user-guide/migration-pyarrow-integrity.en.md#b3-schema-v2-and-regeneration).
