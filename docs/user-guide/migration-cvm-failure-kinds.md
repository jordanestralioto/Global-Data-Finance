# Migração 0.3.0: falhas CVM classificadas

A versão `0.3.0` classifica cada falha de download CVM, respeita `Retry-After`
e recusa linhas CSV com campos a menos. A assinatura e o retorno de
`download()` continuam os mesmos, e `failed_downloads` continua um
`dict[str, str]` com as mesmas chaves.

```python
from globaldatafinance import (
    DownloadFailureCVM,
    DownloadResultCVM,
    FailureKind,
    FundamentalStocksDataCVM,
)
```

## Mudanças para consumidores

| Mudança | Ação necessária |
| --- | --- |
| `DownloadResultCVM.failures` | Use `failures[chave].kind` para decidir entre repetir (`network`), reter (`content`) ou investigar (`local`); não interprete o texto. |
| Falhas de item no resultado | Uma `SecurityError` do destino ou da extração, ou um erro inesperado depois do início da chamada, vira falha `local` e não interrompe os demais itens; um redirect recusado é `network`. Exceções ficam para argumentos e destinos inválidos antes do início. |
| ZIP mantido em falha de conteúdo | O ZIP com defeito fica em `<destino>/<CATEGORIA>/<ANO>/<nome do zip>`, sem Parquet. Em pastas reaproveitadas ele substitui o ZIP anterior de mesmo nome, e Parquets antigos continuam apontando para o ZIP anterior por `cvm.source-archive-sha256`. Um ZIP recusado pela política de segurança também fica no nome final, sem extração; não o descompacte por conta própria sem consultar `failures`. |
| Texto de falhas de conteúdo | As mensagens de `content` passam a ser determinísticas e trazem o nome final do ZIP em vez do caminho absoluto. Defeitos do ZIP deixam de usar o texto genérico `Downloaded file corrupted, incomplete, or invalid ZIP`. |
| Corpo HTTP 200 sem ZIP | Passa a ser falha `network`; com novas tentativas configuradas, entra no retry. |
| `Retry-After` | Com `DATAFINANCE_NETWORK_MAX_RETRIES=0`, leia `retry_after_seconds` e reagende; com novas tentativas, a biblioteca espera o maior entre o pedido e o backoff. Só segundos e os três formatos de HTTP-date da RFC 9110, em GMT, são lidos; outra forma é ignorada. |
| Linha curta ou em branco | Deixa de ser completada com campos vazios e falha como `content`. Num CSV de uma única coluna, a linha vazia é um valor vazio, publicado como `""`. |
| Remoções sem alias | Revise a [tabela de remoções](migration-pyarrow-integrity.md#remocoes-incompativeis-na-030): nomes internos da B3, `EmptyDirectoryError` e a variável `DATAFIN_LOG_LOG_FILE` deixaram de existir. |

## Uso do resultado classificado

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

`DownloadFailureCVM` é imutável e rejeita combinações inválidas: `member` só
vale para `content`, e `retry_after_seconds` e `http_status` só valem para
`network`. Um `DownloadResultCVM` criado só com `failed_downloads` recebe falhas
`local`, e todo resultado guarda cópias das coleções recebidas, sem alterar as do
chamador. A regra completa está na
[classificação das falhas](../reference/cvm-api.md#classificacao-das-falhas) e
na [decisão técnica](../decisions/cvm-download-failure-classification.md).

## Notas para a release 0.3.0

**Mudanças desta versão:**

- **Falhas classificadas:** `DownloadResultCVM.failures` acompanha
  `failed_downloads` com `DownloadFailureCVM` (`kind`, `message`, `member`,
  `retry_after_seconds`, `http_status`). Toda falha de um item fica no
  resultado, inclusive a `SecurityError` da extração e o `zlib.error` de um
  membro danificado, que antes escapavam de `download()`. Todo defeito do ZIP,
  inclusive a falta de CSV, só é `content` com HTTP 200 e um `Content-Length`
  decimal igual aos bytes recebidos; uma falha ao ler ou posicionar o arquivo
  no disco é `local`, mesmo quando o leitor de ZIP a relata como ZIP inválido ou
  a descarta.
- **Retry-After:** status e `Retry-After` são guardados em `NetworkError` e no
  resultado, inclusive quando a página de erro vem comprimida. Valem segundos,
  inclusive com zeros à esquerda, e HTTP-date nos formatos IMF-fixdate, RFC 850
  ou asctime, em GMT. Sem novas tentativas não há espera; com novas tentativas a
  espera respeita o servidor, até 300 segundos.
- **Linhas curtas recusadas:** linha com campos a menos, inclusive linha em
  branco, falha como `content` com membro, registro, linha, campos esperados e
  observados e prévia do valor. O caminho que completava linhas foi removido.

**Classes públicas novas** em `globaldatafinance`: `DownloadResultCVM`,
`DownloadFailureCVM` e `FailureKind`.

**Compatibilidade de dados:** para arquivos sem linha curta, os Parquets são
iguais aos da 0.2.0: mesmo `cvm.content-sha256`, mesmas linhas, schema textual e
as mesmas seis chaves `cvm.*`, com `cvm.contract` igual a `exact-text-v1`.

**Categorias, anos e dependências:** os tipos de documento, os primeiros anos de
`get_available_years()`, inclusive `ipe_min_year`, e as dependências de runtime
não mudaram desde a 0.2.0. A biblioteca suporta Python 3.12 a 3.14 e pyarrow
`>=26.0.0,<27.0.0`.

**Outras mudanças desde a 0.2.0:**

- `EmptyDirectoryError` foi removida de `globaldatafinance.macro_exceptions`.
- `RequestsAdapter.async_head` e `RequestsAdapter.async_download_file` foram
  removidos de `globaldatafinance.macro_infra`;
  `async_download_to_staging_file` ganhou o argumento opcional
  `response_observer`.
- `CorruptedZipError` ganhou o atributo opcional `member`, e `NetworkError`
  ganhou `status_code` e `retry_after_seconds`.
- Nomes de membros de ZIP com caracteres de controle, de formatação (como os
  controles bidirecionais) ou separadores de linha passam a ser recusados como
  inseguros, na CVM e na B3. Nenhum nome do acervo CVM de referência é afetado.
- B3: o leitor COTAHIST passou a usar conversão colunar e aceita cotações em
  UTF-8 quando a conversão estrita resulta no layout Latin-1, conforme o
  [guia B3](b3-docs.md#codificacao-das-cotacoes).
- Nomes internos da B3 exportados na 0.2.0, como `ParquetWriterB3`,
  `CreateSetToDownloadUseCaseB3`, `ValidateCotahistInputUseCaseB3` e
  `ExtractHistoricalQuotesUseCaseB3.execute_sync()`, foram removidos sem alias,
  e `ProcessingCancelled` passou a se chamar `ProcessingCancelledError`. A
  [tabela de remoções](migration-pyarrow-integrity.md#remocoes-incompativeis-na-030)
  traz cada nome e a sua substituição.
- A variável `DATAFIN_LOG_LOG_FILE` passou a se chamar `DATAFIN_LOG_FILE`: o
  nome antigo falha com `ValidationError` ao criar `LoggingSettings()`, e
  `LOG_FILE` sem prefixo deixou de ser lida.
- `AvailableYearsCVM.get_minimal_ipe_year()` foi removido; use
  `get_available_years().ipe_min_year`. Com `initial_year=None`,
  `AvailableYearsCVM.return_range_years()` e `generate_range_years()` passam a
  começar em 2003, o primeiro ano do catálogo, em vez de 2010. Em `download()`,
  cada tipo continua começando no seu primeiro ano.
- Redirects HTTP: uma requisição iniciada em HTTPS não continua em outro
  esquema, e o salto recusado lança `SecurityError`. `RequestsAdapter` ganhou
  `allow_cross_origin_redirects`, com padrão `True`. A CVM só segue redirects
  dentro de `https://dados.cvm.gov.br`; um redirect recusado é falha `network`,
  sem nova tentativa. Consulte
  [Limites e redirects HTTP](../dev-guide/retry-strategy.md#limites-e-redirects-http).
- Resumos no console: as cores ANSI só aparecem em terminal ou notebook
  Jupyter, e `NO_COLOR` ou `TERM=dumb` as desligam. O resumo CVM mostra o tipo
  de cada falha, e o de uma extração B3 malsucedida mostra
  `✗ Extraction failed.` sem a seção de arquivo gerado.
- `HistoricalQuotesResultFormatter.determine_success()` passa a receber o
  relatório `integrity`, e não o resultado inteiro; o `success` da fachada não
  muda.
- `PublicationPhase` passa a ser exportada por
  `globaldatafinance.macro_infra.transactional_publication`.
