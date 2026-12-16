# Referência da API

Assinaturas e resultados da API pública do Global-Data-Finance. Os detalhes de
validação e persistência estão nas referências [CVM](../reference/cvm-api.md)
e [B3](../reference/b3-api.md).

______________________________________________________________________

## Módulo `globaldatafinance` (Exportações da Raiz)

As classes e contratos principais são exportados diretamente no nível raiz do pacote:

```python
from globaldatafinance import (
    FundamentalStocksDataCVM,
    HistoricalQuotesB3,
    ExtractionResultB3,
    DownloadResultCVM,
    DownloadFailureCVM,
    FailureKind,
)
```

______________________________________________________________________

### `FundamentalStocksDataCVM`

Interface de alto nível para download e extração de demonstrativos financeiros regulatórios da CVM.

#### Métodos

**`__init__()`**

```python
def __init__(self, *, settings: Settings | None = None) -> None:
    ...
```

Inicializa o cliente CVM com adaptadores assíncronos e pipelines de validação padrão.

`settings` recebe um snapshot imutável `Settings`, importado de
`globaldatafinance.core.config`. Com `None`, cada cliente lê um novo snapshot
do ambiente atual; a propriedade `settings` expõe o snapshot utilizado.

**`download()`**

```python
def download(
    self,
    destination_path: str,
    list_docs: list[str] | None = None,
    initial_year: int | None = None,
    last_year: int | None = None,
    automatic_extractor: bool = False,
) -> DownloadResultCVM:
    ...
```

Baixa demonstrativos financeiros regulatórios da CVM para um diretório local.

**Parâmetros**:

- `destination_path` (`str`): Caminho do diretório de destino onde os arquivos serão salvos.
- `list_docs` (`list[str]`, opcional): Lista de códigos de documentos (ex.: `["DFP", "ITR"]`). Se `None`, baixa todos os tipos disponíveis.
- `initial_year` (`int`, opcional): Ano inicial da consulta (inclusivo). Se `None`, usa o ano mínimo suportado pelo documento.
- `last_year` (`int`, opcional): Ano final da consulta (inclusivo). Se `None`, usa o ano corrente do sistema.
- `automatic_extractor` (`bool`): Se `True`, extrai automaticamente os arquivos ZIP baixados para o formato Apache Parquet. Padrão: `False`.

Quando ativado, o extrator CVM usa PyArrow e `QUOTE_NONE`, com colunas
Arrow `string` e preservação textual exata, inclusive campos vazios como `""`.
O ZIP original é retido e todos os registros são conferidos antes da publicação.
CSV só com cabeçalho mantém colunas `string` e zero linhas. Consulte a
[migração CVM exata](../user-guide/migration-cvm-exact-text.md) para o contrato
persistido e a adaptação do consumidor.

**Retorno**:

- `DownloadResultCVM`: Objeto estruturado com as seguintes propriedades:
  - `success_count_downloads` (`int`): Quantidade de arquivos baixados com sucesso.
  - `error_count_downloads` (`int`): Quantidade de arquivos que falharam.
  - `successful_downloads` (`list[str]`): Lista de identificadores de documentos concluídos no formato `{DOC}_{YEAR}` (por exemplo, `DFP_2023`). Esses valores são identificadores lógicos, não caminhos completos ou nomes de arquivos.
  - `failed_downloads` (`dict[str, str]`): Mapeamento de identificadores de documentos para suas respectivas mensagens de erro.
  - `failures` (`dict[str, DownloadFailureCVM]`): As mesmas chaves de `failed_downloads`, com `kind` (`FailureKind.NETWORK`, `CONTENT` ou `LOCAL`), `message` igual ao texto de `failed_downloads`, `member`, `retry_after_seconds` e `http_status`. Consulte a [classificação das falhas](../reference/cvm-api.md#classificacao-das-falhas).
  - `elapsed_time` (`float`): Tempo total de execução em segundos.
  - `has_errors()` (`bool`): Método auxiliar que indica se houve alguma falha.

**`async_download()`**

```python
async def async_download(
    self,
    destination_path: str,
    list_docs: list[str] | None = None,
    initial_year: int | None = None,
    last_year: int | None = None,
    automatic_extractor: bool = False,
) -> DownloadResultCVM:
    ...
```

Variante assíncrona do método `download()`. Utilize quando executar dentro de um event loop `asyncio` existente para evitar conflitos de execução.

**`get_available_docs()`**

```python
def get_available_docs(self) -> dict[str, str]:
    ...
```

Retorna um dicionário mapeando os códigos de documentos disponíveis (ex.: `"DFP"`, `"ITR"`, `"FCA"`, `"FRE"`, `"CGVN"`, `"VLMO"`, `"IPE"`) para suas descrições.

**`get_available_years()`**

```python
def get_available_years(self) -> AvailableYearsInfoCVM:
    ...
```

Retorna uma `namedtuple` `AvailableYearsInfoCVM` contendo os limites de anos disponíveis para cada categoria de documento:

- `general_min_year` (`int`) indica o primeiro ano de DFP, FCA e FRE (2010).
- `itr_min_year` (`int`): Ano mínimo para ITR (ex.: 2011).
- `cgvn_vlmo_min_year` (`int`): Ano mínimo para relatórios CGVN e VLMO (ex.: 2018).
- `current_year` (`int`): Ano corrente do sistema.
- `ipe_min_year` (`int`, propriedade): Ano mínimo de IPE, 2003.

`years._asdict()` contém os quatro campos da tupla; `ipe_min_year` é uma
propriedade adicional e deve ser acessada pelo atributo.

______________________________________________________________________

### `HistoricalQuotesB3`

Interface de alto nível para extração e consolidação de cotações históricas da B3 a partir de arquivos COTAHIST.

#### Métodos

**`__init__()`**

```python
def __init__(self, *, settings: Settings | None = None) -> None:
    ...
```

Inicializa o cliente B3 com pipelines de parser posicional e formatadores padrão.

`settings` recebe um snapshot imutável `Settings`, importado de
`globaldatafinance.core.config`. Com `None`, cada cliente lê um novo snapshot
do ambiente atual; a propriedade `settings` expõe o snapshot utilizado.

**`extract()`**

```python
def extract(
    self,
    path_of_docs: str,
    assets_list: list[str] | None = None,
    initial_year: int | None = None,
    last_year: int | None = None,
    destination_path: str | None = None,
    output_filename: str = "cotahist_extracted",
    processing_mode: str = "fast",
    verbose: bool = True,
) -> ExtractionResultB3:
    ...
```

Analisa arquivos COTAHIST (`COTAHIST_A{YYYY}.ZIP` ou `.TXT`), filtra os registros conforme as classes de ativos selecionadas e gera um arquivo consolidado em formato Apache Parquet. O método público retorna um mapeamento `ExtractionResultB3` com status da operação, contagens, erros e o caminho do artefato; ele não retorna um DataFrame como contrato principal.

**Parâmetros**:

- `path_of_docs` (`str`): Diretório onde estão localizados os arquivos COTAHIST (`COTAHIST_A{YYYY}.ZIP` ou `.TXT`).
- `assets_list` (`list[str] | None`): Classes desejadas; `None` usa `todos`, a seleção de todo TPMERC numérico válido.
- `initial_year` (`int`, opcional): Ano inicial da extração (inclusivo, mínimo 1986).
- `last_year` (`int`, opcional): Ano final da extração (inclusivo, padrão: ano atual).
- `destination_path` (`str`, opcional): Diretório onde o arquivo Parquet será salvo. Se `None`, usa `path_of_docs`.
- `output_filename` (`str`): Nome base do arquivo de saída. Deve ser apenas um nome simples (basename), sem caminhos ou barras; o sufixo `.parquet` é opcional e é acrescentado quando omitido. Padrão: `"cotahist_extracted"`.
- `processing_mode` (`str`): Ambos os modos usam lotes limitados e o mesmo schema Parquet. `"fast"` permite fontes concorrentes conforme os limites de recursos; `"slow"` usa um trabalhador de fonte e lotes menores. Padrão: `"fast"`.
- `verbose` (`bool`): Se `True` (padrão), exibe resumo formatado no console.

**Retorno**:

- `ExtractionResultB3` (`TypedDict`): Dicionário estruturado com as seguintes chaves:
  - `success` (`bool`): `True` se a extração ocorreu sem erros.
  - `message` (`str`): Resumo textual do resultado.
  - `total_files` (`int`): Quantidade de entradas anuais resolvidas.
  - `success_count` (`int`): Quantidade de fontes incluídas na saída publicada.
  - `error_count` (`int`): Quantidade de entradas em `errors`.
  - `total_records` (`int`): Quantidade de linhas da saída publicada.
  - `output_file` (`str`): Caminho da nova saída; vazio em caso de falha.
  - `assets` (`list[str]`): Lista de classes de ativos filtradas.
  - `processing_mode` (`str`): Modo de processamento utilizado.
  - `elapsed_time` (`float`): Tempo total de extração em segundos.
  - `schema_version` (`int`): Versão do schema Parquet (`2`).
  - `integrity` (`B3IntegrityReport`): Cobertura solicitada, fontes, contagens,
    verificações, avisos e hash do artefato publicado. Veja o
    [contrato de todas as chaves](../reference/b3-api.md#relatorio-de-integridade).
- `errors` (`dict[str, str]`): Dicionário mapeando arquivos com falha para suas respectivas mensagens de erro. A chave está sempre presente e pode ser vazia.

O download oficial da B3 usa arquivos ZIP, mas a API aceita tanto
`COTAHIST_A{YYYY}.ZIP` quanto o TXT descompactado `COTAHIST_A{YYYY}.TXT`.
Quando ambos existem para o mesmo ano, ambos são validados integralmente. O
ZIP é selecionado somente quando os conteúdos descompactados são idênticos;
conteúdos diferentes causam falha.
`output_filename` deve ser um basename sem separadores de caminho; o sufixo
`.parquet` é opcional e é acrescentado apenas quando ausente.

A falta de qualquer ano solicitado retorna `success=False`, lista as lacunas
em `integrity.missing_years` e não publica uma nova saída. Um diretório vazio
informa zero arquivos resolvidos e todos os anos solicitados como ausentes.

Se todas as fontes solicitadas são válidas e o filtro exclui todas as suas
cotações, a extração publica um resultado vazio (`success=True`). Em caso de
falha no preflight, `integrity` preserva as fontes já validadas e os anos
ausentes; `success_count` e `total_records` permanecem zerados.

Todos os registros `01` são validados antes do filtro. TPMERC `021` pode ser
selecionado com `lote_bloco`; `todos` também inclui códigos numéricos desconhecidos.
Cada ano solicitado precisa estar presente e a saída inteira é lida de volta
antes da publicação. Consulte a [referência do schema B3 v2](../reference/b3-schema-v2.md)
e o [guia de migração](../user-guide/migration-pyarrow-integrity.md).

**`extract_async()`**

```python
async def extract_async(
    self,
    path_of_docs: str,
    assets_list: list[str] | None = None,
    initial_year: int | None = None,
    last_year: int | None = None,
    destination_path: str | None = None,
    output_filename: str = "cotahist_extracted",
    processing_mode: str = "fast",
    verbose: bool = True,
) -> ExtractionResultB3:
    ...
```

Variante assíncrona do método `extract()`. Utilize ao chamar dentro de um event loop assíncrono em execução.

**`get_available_assets()`**

```python
def get_available_assets(self) -> list[str]:
    ...
```

Retorna a lista de todas as classes de ativos suportadas para extração:

- `'ações'`: Mercado à vista e fracionário
- `'etf'`: Exchange Traded Funds
- `'opções'`: Opções de compra e venda
- `'termo'`: Mercado a termo
- `'exercicio_opcoes'`: Exercício de opções
- `'forward'`: Contratos forward (TPMERC 050 e 060)
- `'leilao'`: Mercado de leilão
- `'lote_bloco'`: Lote em bloco (TPMERC `021`)
- `'todos'`: Todos os TPMERCs numéricos válidos

As strings em português acima são valores canônicos de `assets_list`; a
validação converte a caixa para minúsculas. Os aliases `bdr` e `futuro` não fazem
parte desse catálogo; o filtro seleciona tipos de mercado, sem classificar
emissores ou instrumentos dentro de um mesmo TPMERC.

**`get_available_years()`**

```python
def get_available_years(self) -> dict[str, int]:
    ...
```

Retorna um dicionário com o intervalo de anos suportados pela B3:

- `'minimal_year'`: Ano mínimo disponível (`1986`)
- `'current_year'`: Ano corrente do sistema

______________________________________________________________________

## Veja Também

- [API CVM](../reference/cvm-api.md) - Detalhes técnicos e use cases da CVM
- [API B3](../reference/b3-api.md) - Detalhes técnicos e use cases da B3
- [Hierarquia de Exceções](../reference/exceptions.md) - Catálogo de exceções do projeto
