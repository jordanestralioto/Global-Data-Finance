# Documentos CVM

Use `FundamentalStocksDataCVM` para baixar documentos da CVM por tipo e ano.
O download requer internet; a conversão para Parquet é opcional.

## Escolher documentos e anos

| Código | Conteúdo | Primeiro ano |
| --- | --- | --- |
| `DFP` | Demonstrações financeiras anuais | 2010 |
| `ITR` | Informações trimestrais | 2011 |
| `FRE` | Formulário de referência | 2010 |
| `FCA` | Formulário cadastral | 2010 |
| `CGVN` | Informe de governança | 2018 |
| `VLMO` | Valores mobiliários negociados e detidos | 2018 |
| `IPE` | Documentos periódicos e eventuais | 2003 |

Os anos da tabela correspondem aos primeiros ZIPs anuais nos
[diretórios oficiais da CVM](https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/).
`get_available_docs()` lista os tipos. Em `get_available_years()`,
`ipe_min_year` informa o início do IPE (2003) e `general_min_year` informa
o início de DFP, FCA e FRE (2010).

## Baixar e converter

Para converter todo o histórico, omita `list_docs`, `initial_year` e
`last_year`. A biblioteca seleciona cada tipo desde seu primeiro ano até o
ano corrente, com os dois limites inclusivos. Essa é a maior carga possível:
em 2026, são 109 ZIPs. Na
[medição de referência](../dev-guide/benchmarks.md#31-linha-de-base-historica-v2-17-anos-20102026-revisao-703d9ab),
só os 102 ZIPs de 2010 a 2026 levaram cerca de 15 minutos e geraram
70,8 milhões de linhas. Na primeira execução, prefira um recorte pequeno, como
`list_docs=["DFP"]` com `initial_year=2023` e `last_year=2023`.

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

Para completar apenas o período anterior a 2010, passe `list_docs=["IPE"]`,
`initial_year=2003` e `last_year=2009` à mesma chamada. Esse recorte seleciona
os sete ZIPs de `IPE_2003` a `IPE_2009`. A pasta de destino pode ser relativa
ou absoluta e precisa permitir escrita.

| Opção | Comportamento |
| --- | --- |
| `list_docs` | Lista de códigos. `None` ou `[]` seleciona todos os tipos. |
| `initial_year` / `last_year` | Limites inclusivos. Sem limites explícitos, a seleção usa os mínimos disponíveis e o ano atual. |
| `automatic_extractor=False` | Padrão: salva os ZIPs. |
| `automatic_extractor=True` | Salva os ZIPs e converte seus CSVs para Parquet. |

A [referência CVM](../reference/cvm-api.md) contém a assinatura completa,
os limites de anos e as exceções.
Para comparar o catálogo incluído na biblioteca com os ZIPs publicados, use
`--verify-cvm-catalog` na [validação com dados externos](../dev-guide/real-data-validation.md).

## Entender os arquivos gerados

Os ZIPs originais são preservados, inclusive anexos que não são CSV. A extração
gera um Parquet por CSV, com o mesmo nome base. ZIPs e Parquets ficam em
`{destination_path}/{DOC}/{YEAR}/`, por exemplo:

```text
data_cvm/DFP/2023/
├── dfp_cia_aberta_2023.zip
└── dfp_cia_aberta_BPA_con_2023.parquet
```

O nome de cada Parquet depende dos CSVs presentes no ZIP.

No contrato `exact-text-v1`, **todas as colunas CVM são texto**. Zeros iniciais,
separadores decimais e tokens literais são preservados; campos vazios são
`""`. Converta datas e valores numéricos explicitamente na análise. Um CSV
com apenas cabeçalho produz um Parquet vazio com as colunas definidas.

O conteúdo é conferido antes da publicação. O lote de Parquets é recuperável
em caso de falha; leitores concorrentes não recebem uma troca instantânea de
todo o diretório. Os detalhes ficam na [referência CVM](../reference/cvm-api.md)
e no [protocolo de publicação](../reference/transactional-publication.md).

## Conferir sucesso e tratar falhas

O retorno é um `DownloadResultCVM`, não uma tabela de dados:

- `successful_downloads` lista os identificadores concluídos, como `DFP_2023`.
- `failed_downloads` associa falhas aos respectivos diagnósticos.
- `failures` classifica cada falha como `network`, `content` ou `local`,
  com `member` e `retry_after_seconds` quando aplicáveis; consulte a
  [classificação das falhas](../reference/cvm-api.md#classificacao-das-falhas).
- `success_count_downloads` e `error_count_downloads` resumem o lote.

Falhas de arquivos individuais são registradas no resultado e podem coexistir
com downloads concluídos. Verifique esses campos antes de continuar a análise.
Erros de parâmetros ou caminhos podem levantar exceções imediatamente; consulte
as [exceções documentadas](../reference/cvm-api.md).

Ao terminar, `download()` e `async_download()` também imprimem um resumo na
saída padrão, com cada falha e o seu tipo. As cores ANSI aparecem só em terminal
ou notebook Jupyter: a saída redirecionada e um terminal com `TERM=dumb` ficam
sem códigos de cor, e a variável de ambiente `NO_COLOR` desliga as cores em
qualquer saída.

Em notebooks ou aplicações com event loop ativo, use
`await cvm.async_download(...)` com os mesmos argumentos e resultado, conforme
a [API assíncrona](../reference/cvm-api.md#async_download).

Para ajustar logs e tentativas, veja [logging](../dev-guide/logging-system.md)
e [retry](../dev-guide/retry-strategy.md). Se já consumia os Parquets com tipos
inferidos, siga a [migração para texto exato](migration-cvm-exact-text.md).

## Retomar downloads com checkpoint

Ajuste `base_path` para uma pasta onde a aplicação tenha permissão de escrita.

Registre `successful_downloads` em um checkpoint da aplicação. A pasta do ano pode existir após uma falha. Solicite cada ano pendente separadamente para respeitar lacunas no histórico:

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

O exemplo usa um checkpoint de um único processo e atualiza o ano corrente a cada execução. A CVM também pode revisar anos anteriores: inclua-os em `refresh_years` conforme a política da aplicação. O checkpoint registra sucessos anteriores; revalide os artefatos locais antes de reutilizá-los e remova os identificadores cujos arquivos estejam ausentes ou corrompidos.
