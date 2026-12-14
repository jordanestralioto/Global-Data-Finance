# API CVM - Referência Técnica

Contratos de entrada, resultados e persistência de `FundamentalStocksDataCVM`.
Para uma primeira execução, consulte o [guia CVM](../user-guide/cvm-docs.md).

______________________________________________________________________

## FundamentalStocksDataCVM

### Importação

```python
from globaldatafinance import FundamentalStocksDataCVM
```

### Construção e configuração

```python
def __init__(self, *, settings: Settings | None = None) -> None:
    ...
```

Importe `Settings` de `globaldatafinance.core.config`. O argumento opcional
injeta um snapshot imutável; com `None`, o cliente cria um snapshot do ambiente
atual. A propriedade `settings` retorna a configuração usada. Consulte
[configuração](../dev-guide/advanced-usage.md#configuracao-global).

### `download()`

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

**Descrição**: Baixa documentos CVM para o diretório especificado.

**Parâmetros**:

| Nome                  | Tipo                | Obrigatório | Padrão  | Descrição                              |
| --------------------- | ------------------- | ----------- | ------- | -------------------------------------- |
| `destination_path`    | `str`               | Sim         | -       | Diretório de destino                   |
| `list_docs`           | `list[str] \| None` | Não         | `None`  | Tipos de documentos (None = todos)     |
| `initial_year`        | `int \| None`       | Não         | `None`  | Ano inicial (None = mínimo disponível) |
| `last_year`           | `int \| None`       | Não         | `None`  | Ano final (None = ano atual)           |
| `automatic_extractor` | `bool`              | Não         | `False` | Extrair para Parquet com PyArrow       |

A API aceita `initial_year` entre o primeiro ano do catálogo (2003) e o ano
corrente. Com `initial_year=None`, o início depende dos tipos selecionados.
Cada tipo gera URLs e pastas anuais a partir do seu próprio primeiro ZIP.
Por exemplo, `list_docs=["IPE", "DFP"]` de 2009 a 2010 seleciona `IPE_2009`,
`IPE_2010` e `DFP_2010`. Consulte os [primeiros anos por tipo](#tipos-de-documentos).

Com `automatic_extractor=True`, todas as colunas CVM são Arrow `string`
no contrato `exact-text-v1`. Cada campo mantém o texto original: decimais,
zeros iniciais, sinais, caixa e tokens como `N/A`, `NULL` ou `None`; campos
vazios são `""`. CSV só com cabeçalho gera zero linhas com colunas `string`.
O dialeto permanece `QUOTE_NONE`, com aspas literais. Cada registro precisa
ter exatamente os campos do cabeçalho: linhas curtas, inclusive linhas em
branco, e campos excedentes falham como defeito de conteúdo, sem completar nem
cortar campos. Cabeçalhos vazios ou duplicados, mais de 4.096 colunas e
registros físicos acima de 8 MiB UTF-8 também falham. Um único terminador no
fim do arquivo, LF, CRLF ou CR, não é linha em branco. Num CSV de uma única
coluna, uma linha vazia não perde campo: é um valor vazio, publicado como `""`.

A extração automática resolve seu extrator por operação, sem alterar a
configuração do adaptador. O staging transacional mantém sua limpeza normal.

Todos os registros decodificados são comparados por SHA-256 com o Parquet
reaberto antes da publicação. Os arquivos incluem checksums de página,
identidade do ZIP e do membro CSV nos metadados e sincronização com `fsync`.
A confirmação exige todos os Parquets esperados e sua associação ao ZIP.
Row groups respeitam um orçamento estimado de 16 MiB, até 50.000 linhas.
As leituras permanecem no mesmo ZIP aberto e a origem é conferida novamente
antes da publicação. CSVs removidos ou renomeados exigem regeneração em um
destino limpo quando restarem Parquets obsoletos associados a um ZIP de mesmo nome
pelo metadado `cvm.source-archive`.

O resultado confirma os arquivos esperados do ZIP. A substituição de saídas e
a preservação de arquivos não identificados seguem o
[contrato de inventário](../user-guide/migration-cvm-exact-text.md#inventario-das-saidas).

O ZIP original é retido após sucesso e falha, incluindo membros não CSV.
Numa falha de conteúdo, o ZIP fica no destino com seu nome final e nenhum
Parquet desse ZIP é publicado. Isso inclui um ZIP recusado pela política de
segurança, como um membro com caminho fora do destino; não o descompacte por
conta própria sem consultar `failures`.
Chamadas concorrentes para o mesmo destino são rejeitadas antes da promoção
do ZIP. Após terminação abrupta, `.cvm-write-lock` requer inspeção explícita
antes da recuperação. A publicação de vários Parquets é recuperável por
lote; sua visibilidade para leitores concorrentes não é instantaneamente
atômica. Encoding sem declaração pode ser ambíguo, e consistência contábil
não é inferida pelo pipeline.

A alteração de schema exige [migração do consumidor](../user-guide/migration-cvm-exact-text.md).

O nome do arquivo local é o último componente do caminho da URL, após uma
decodificação percent-encoded. A biblioteca rejeita separadores, caracteres
inválidos do Win32, controles, pontos ou espaços no final e dispositivos DOS
reservados, como `CON`, `AUX`, `COM1` e `LPT1`, antes de iniciar o download ou
criar staging. Essa `SecurityError` é registrada como falha `local` do item.

**Retorno**:

Retorna um objeto `DownloadResultCVM` contendo os resultados consolidados:

- `success_count_downloads: int` — Quantidade de downloads bem-sucedidos.
- `error_count_downloads: int` — Quantidade de downloads que falharam.
- `successful_downloads: list[str]` — Lista de identificadores concluídos no formato `{DOC}_{YEAR}` (ex.: `"DFP_2023"`).
- `failed_downloads: dict[str, str]` — Dicionário mapeando arquivos com falha para mensagens de erro.
- `failures: dict[str, DownloadFailureCVM]` — As mesmas chaves de `failed_downloads`, com a falha classificada; `message` é o mesmo texto.
- `elapsed_time: float` — Tempo decorrido em segundos.
- `has_errors() -> bool` — Indica se houve pelo menos uma falha.
- `add_failure(item, failure)` — Registra uma falha classificada nas duas visões; `add_error_downloads(item, texto)` registra uma falha sem classificação como `local`.

`DownloadResultCVM`, `DownloadFailureCVM` e `FailureKind` são importados de
`globaldatafinance` e podem ser criados sem rede, por exemplo em testes de um
consumidor. Um resultado criado só com `failed_downloads` recebe falhas `local`;
textos divergentes entre as duas visões são rejeitados com `ValueError`. O
resultado guarda cópias da lista e dos dicionários recebidos: nunca altera as
coleções do chamador nem as compartilha com outro resultado.

#### Classificação das falhas

| `kind` | Quando | Campos adicionais |
| --- | --- | --- |
| `network` | O ZIP completo não chegou: erro de status HTTP, inclusive 404; timeout; falha de conexão, TLS ou DNS; corpo truncado ou diferente do `Content-Length`; redirecionamento recusado; limite de bytes; ou HTTP 200 com corpo sem a assinatura ZIP. | `http_status` em erro HTTP; `retry_after_seconds` quando a resposta de erro traz um `Retry-After` válido. |
| `content` | O ZIP chegou inteiro e o defeito está nos bytes dele: ZIP corrompido, CRC inválido ou membro que não descompacta; membro cifrado ou com nome inseguro; limites de membros, tamanho ou taxa de compressão; ZIP sem CSV; nomes de saída em colisão; encoding inválido; cabeçalho vazio ou duplicado; linha com campos a menos, inclusive linha em branco, ou a mais; registro acima de 8 MiB ou com mais de 4.096 colunas. | `member` com o CSV defeituoso, ou `None` para um defeito do ZIP inteiro ou de nome inseguro. |
| `local` | Disco cheio, permissão ou erro de leitura, posicionamento ou gravação, mesmo quando o leitor de ZIP o relata como ZIP inválido ou o descarta; destino inválido ou alterado (`SecurityError`); trava ocupada; verificação que falha depois de gravar; ZIP alterado durante a extração; e qualquer erro inesperado. | — |

Todo defeito do ZIP em si, inclusive ZIP sem membros ou sem CSV, só é
`content` quando HTTP 200 e um `Content-Length` igual aos bytes recebidos provam
que o arquivo chegou inteiro; sem essa prova, a falha é `network` e nenhum ZIP
novo é gravado. O `Content-Length` só conta quando é escrito apenas com dígitos
decimais ASCII. Defeitos de CSV são sempre
`content`, porque só aparecem depois que o ZIP abriu e o CRC de todos os
membros conferiu. Na dúvida, a falha nunca é `content`.

Mensagens de `content` são determinísticas: repetem exatamente para o mesmo
defeito e trazem só motivo, membro, registro, linha, campos esperados e
observados, prévia do valor e o nome final do ZIP. Não trazem caminho absoluto,
nome temporário, SHA-256, deslocamento, horário nem número da tentativa. Numa
falha `content`, o ZIP fica em `<destino>/<CATEGORIA>/<ANO>/<nome do zip>`.

**Exceções Síncronas**:

- `InvalidDocumentName`: Tipo de documento inválido.
- `InvalidDocumentType`: Um item de `list_docs` não é uma string.
- `InvalidFirstYear`: Ano inicial inválido.
- `InvalidLastYear`: Ano final inválido.
- `TypeError`: Tipo inválido para `list_docs`, `automatic_extractor` ou caminho.
- `InvalidDestinationPathError`: Caminho vazio ou composto apenas por espaços.
- `PathIsNotDirectoryError`: Uma pasta de documento ou ano já existe como arquivo.
- `PathPermissionError`: Sem permissão para criar ou gravar no destino.
- `PathCreationError`: Falha de criação do destino, inclusive quando um pai é arquivo.
- `SecurityError`: Destino local protegido, antes de criar qualquer diretório.

Falhas de rede ou indisponibilidade transitória de arquivos específicos durante
o download assíncrono são tratadas pelo mecanismo interno de retry. Quando as
tentativas se esgotam, cada falha é consolidada em `failed_downloads` e
`failures` do `DownloadResultCVM`, sem interromper os demais downloads. Toda
falha de um item depois do início da chamada, inclusive uma `SecurityError` ou
um erro inesperado, vai para o resultado; só o cancelamento interrompe a
chamada.

Com `DATAFINANCE_NETWORK_MAX_RETRIES=0`, a primeira falha retorna sem nenhuma
espera, com `retry_after_seconds` igual ao valor pedido pelo servidor, sem
teto. Com novas tentativas, a biblioteca espera o maior entre o `Retry-After` e
o backoff; se o servidor pedir mais de 300 segundos, ela não tenta antes da
hora e devolve a falha com o valor pedido. Consulte a
[estratégia de retry](../dev-guide/retry-strategy.md#retry-after-nos-downloads-cvm).

Se o diretório de saída desaparecer, virar um arquivo ou apresentar uma falha
de I/O ao criar o lock após o download, a finalização registra a falha em
`failed_downloads` e continua os outros destinos. A substituição por outro
diretório ou por um link simbólico é rejeitada com `SecurityError`, registrada
como falha `local` do item.

Em sistemas com operações relativas a descritores de diretório e suporte ao
acesso a arquivos filhos por caminhos vinculados ao descritor, o lock, a
promoção do ZIP e a limpeza permanecem vinculados ao diretório aberto. A
extração automática reutiliza essa ownership para ler o ZIP, escrever o staging
e publicar os Parquet. Os leitores e escritores usam caminhos vinculados ao
descritor por `/proc/self/fd` ou `/dev/fd`; se ambos estiverem indisponíveis,
a extração falha com `SecurityError`, antes de escrever os dados por um caminho
mutável, e o item é registrado como falha `local`. Os manifestos persistem os nomes relativos originais. A limpeza
preserva o staging e registra um diagnóstico quando não consegue confirmar a
identidade do diretório originalmente validado.

Nos sistemas sem esse suporte completo, a biblioteca confere a identidade antes
das operações por caminho. A capacidade de resolver filhos pelo descritor é
verificada antes de comparar a identidade do caminho virtual e criar o lock;
sistemas como o macOS, cujo `/dev/fd` não permite esse acesso, usam esse fallback.
Nesses sistemas, alterações simultâneas por processos que não seguem o protocolo
de ownership não têm a mesma garantia atômica.

**Exemplo**:

```python
from globaldatafinance import FailureKind, FundamentalStocksDataCVM

cvm = FundamentalStocksDataCVM()
result = cvm.download(
    destination_path="/data/cvm",
    list_docs=["DFP", "ITR"],
    initial_year=2022,
    last_year=2023,
    automatic_extractor=True
)
if result.has_errors():
    retry_later = {
        key: failure.retry_after_seconds
        for key, failure in result.failures.items()
        if failure.kind is FailureKind.NETWORK
    }
```

### `async_download()`

Variante assíncrona de `download()`, com os mesmos argumentos, padrões e
resultado. Em notebooks ou aplicações com event loop ativo, use
`await client.async_download(...)` em vez do wrapper síncrono. A assinatura
completa também está na [visão geral da API](../dev-guide/api-reference.md).

### `get_available_docs()`

```python
def get_available_docs(self) -> dict[str, str]:
    ...
```

**Descrição**: Retorna mapeamento de códigos para descrições de documentos.

**Retorno**: Dicionário `{código: descrição}`. As descrições são os textos em
inglês retornados pela biblioteca; a tabela abaixo apresenta os nomes em português.

**Exemplo**:

```python
docs = cvm.get_available_docs()
# {'DFP': '(Standardized Financial Statements) ...', ...}
```

### `get_available_years()`

```python
def get_available_years(self) -> AvailableYearsInfoCVM:
    ...
```

**Descrição**: Retorna informações estruturadas sobre anos mínimos suportados e ano corrente da CVM.

**Retorno (`AvailableYearsInfoCVM`)**: `NamedTuple` com os atributos:

- `general_min_year` (`int`): Ano mínimo para documentos gerais (`DFP`, `FRE`, `FCA`) — `2010`.
- `itr_min_year` (`int`): Ano mínimo para `ITR` — `2011`.
- `cgvn_vlmo_min_year` (`int`): Ano mínimo para `CGVN` e `VLMO` — `2018`.
- `current_year` (`int`): Ano corrente do sistema.
- `ipe_min_year` (`int`, propriedade): Ano mínimo de IPE — `2003`; acessível como propriedade da tupla.

**Exemplo**:

```python
years = cvm.get_available_years()
print(f"IPE desde {years.ipe_min_year}")
print(f"DFP, FCA e FRE desde {years.general_min_year}")
print(f"ITR a partir de: {years.itr_min_year}")
print(f"Ano atual: {years.current_year}")
```

______________________________________________________________________

## Tipos de Documentos

| Código | Nome Completo                       | Desde |
| ------ | ----------------------------------- | ----- |
| DFP    | Demonstração Financeira Padronizada | 2010  |
| ITR    | Informação Trimestral               | 2011  |
| FRE    | Formulário de Referência            | 2010  |
| FCA    | Formulário Cadastral                | 2010  |
| CGVN   | Código de Governança                | 2018  |
| VLMO   | Valores Mobiliários                 | 2018  |
| IPE    | Informações Periódicas e Eventuais  | 2003  |

______________________________________________________________________

## Documentação Relacionada

- [Guia de Uso CVM](../user-guide/cvm-docs.md)
- [Exceções](exceptions.md)
