# Cotações históricas B3

Use `HistoricalQuotesB3` para converter arquivos anuais COTAHIST locais em um
Parquet consolidado. A biblioteca retorna status e metadados da extração.

## Preparar os arquivos

O extrator aceita ZIP ou TXT locais com nomes `COTAHIST_A{YYYY}.ZIP` ou
`COTAHIST_A{YYYY}.TXT`. Obtenha os arquivos na
[página oficial da B3](https://www.b3.com.br/pt_br/market-data-e-indices/servicos-de-dados/market-data/historico/mercado-a-vista/cotacoes-historicas/)
e coloque-os em uma pasta existente. A biblioteca não faz esse download.

```text
cotahist/
├── COTAHIST_A2022.ZIP
└── COTAHIST_A2023.TXT
```

Forneça **todos os anos solicitados**. Se ZIP e TXT coexistirem para um ano,
ambos são validados integralmente; o ZIP é escolhido somente quando os
conteúdos descompactados são idênticos. Conteúdos diferentes causam falha.
Mantenha os arquivos inalterados durante a extração.

Dentro do ZIP, o membro COTAHIST deve ser único, estar na raiz e usar um dos
nomes `COTAHIST_A{YYYY}.TXT`, `COTAHIST.A{YYYY}` ou `COTAHIST_A{YYYY}`,
com o mesmo ano do arquivo externo. Membros ausentes, aninhados, ambíguos ou
com ano diferente são rejeitados. A fonte deve conter ao menos um registro
`01` válido, além dos controles.

### Codificação das cotações

A partir da versão 0.3.0, o leitor aceita cotações em UTF-8. Use o ZIP ou
TXT original em `path_of_docs`. Cada cotação `01` ocupa **245 bytes em Latin-1**,
sem o terminador. Quando um acento em UTF-8 aumenta a largura física, o leitor
converte a cotação em memória. Ele exige UTF-8 válido, representação exata em
Latin-1 e os 245 bytes do layout.
Por exemplo, o `Â` de um nome ocupa dois bytes na fonte UTF-8 e um no layout.

Registros de 245 bytes mantêm seus bytes. Uma fonte com cotações acentuadas
em codificações diferentes falha com `field=record_encoding`. Cabeçalho,
trailer, campos e mercados excluídos passam pela validação integral nos dois
modos. Um preço inválido em um leilão impede também uma extração de `ações`.

O aviso `UTF8_QUOTATIONS` em `integrity.sources[].warnings` e no manifesto
do Parquet conta as cotações convertidas antes do filtro. Os hashes e as
coordenadas identificam a fonte original. Para recuperar os bytes físicos
de qualquer cotação de uma fonte com esse aviso, use
`registro_original.decode("latin-1").encode("utf-8")`.

### Diagnosticar texto UTF-8 em registros com largura inválida

Na versão 0.2.0, o leitor exigia **245 bytes físicos**, sem o terminador da
linha. O erro `field=record_length` informava a linha física e o tamanho
observado. Quando a conversão estrita para Latin-1 produzia 245 bytes, o
diagnóstico indicava que a codificação UTF-8 podia explicar a diferença.

Depois de confirmar que a fonte é UTF-8, preserve o original e gere uma cópia
Latin-1 em uma pasta nova. Use este comando Bash para um ZIP com o membro
moderno.

```bash
(
  set -o pipefail
  mkdir ./cotahist_latin1 &&
    unzip -p ./cotahist/COTAHIST_A2026.ZIP COTAHIST_A2026.TXT \
    | iconv -f UTF-8 -t ISO-8859-1 \
    > ./cotahist_latin1/COTAHIST_A2026.TXT
)
```

Se a conversão falhar, descarte a cópia parcial e use uma pasta nova para
tentar novamente. Depois de uma conversão bem-sucedida, use
`path_of_docs="./cotahist_latin1"` para passar pela validação completa. A
conversão preserva texto, linhas, ordem e valores. Guarde os hashes do original
e da cópia. Na extração da cópia, os hashes e `registro_original` identificam
a fonte convertida.

## Extrair cotações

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

Esse exemplo gera `data_b3/quotes_2022_2023.parquet` após validar as fontes
e conferir o arquivo final. Os anos são inclusivos. Informe-os explicitamente;
os padrões abrangem 1986 até o ano atual.

## Escolher mercados

Os valores de `assets_list` são aliases de mercados COTAHIST. Eles não
selecionam empresas por ticker. `ações` e `etf` usam os mesmos códigos e
incluem o mercado à vista (010) e o fracionário (020).

| Valor da API | Seleção |
| --- | --- |
| `ações`, `etf` | À vista e fracionário: `010`, `020` |
| `opções` | Compra e venda: `070`, `080` |
| `termo` | Termo: `030` |
| `exercicio_opcoes` | Exercício: `012`, `013` |
| `forward` | Forward: `050`, `060` |
| `leilao` | Leilão: `017` |
| `lote_bloco` | Lote em bloco: `021` |
| `todos` | Todo TPMERC numérico válido, inclusive códigos desconhecidos |

O padrão `assets_list=None` equivale a `todos`; uma lista vazia é inválida.
`get_available_assets()` lista os aliases aceitos. Os valores da API permanecem
em português, inclusive quando o restante do programa usa outro idioma.

## Escolher modo e destino

| Opção | Quando usar |
| --- | --- |
| `processing_mode="fast"` | Padrão: processa arquivos com concorrência limitada por CPU, memória e número de fontes. |
| `processing_mode="slow"` | Usa um worker e reduz o consumo de memória. |
| `destination_path` | Pasta de saída; quando omitida, usa `path_of_docs`. |
| `output_filename` | Apenas nome base, sem pastas; `.parquet` é opcional e acrescentado quando ausente. |
| `verbose=False` | Oculta o resumo final; as barras de progresso continuam visíveis. |

Os dois modos aplicam as mesmas regras de dados e integridade. Para ajustar
workers e recursos, consulte [uso avançado](../dev-guide/advanced-usage.md).

Com `verbose=True`, o padrão, o resumo final sai na saída padrão, com o
resultado, os totais, o Parquet publicado, quando houver, e cada erro com a sua
mensagem. As cores ANSI aparecem só em terminal ou notebook Jupyter: a saída
redirecionada e um terminal com `TERM=dumb` ficam sem códigos de cor, e a
variável de ambiente `NO_COLOR` desliga as cores em qualquer saída.

### Espaço livre antes da extração

Após validar as fontes e antes de abrir o staging, a B3 exige no filesystem
de destino a soma, em bytes, de `2 * uncompressed_bytes + 256 * selected_quotes`
para cada fonte selecionada. O tamanho descompactado considera o arquivo
anual completo; a contagem de cotações respeita a seleção de mercados.
Essa é uma estimativa conservadora para arquivos privados por fonte e a saída
consolidada, não uma medição do pico de disco nem do Parquet comprimido final.
Ao substituir saídas existentes, o publicador também confere espaço para
seus backups completos, pois um hard link pode exigir fallback para cópia.
Espaço insuficiente produz `DiskFullError` e preserva a saída anterior.

## Conferir e consumir o resultado

O `ExtractionResultB3` contém os campos principais abaixo. A lista completa e
as exceções estão na [referência B3](../reference/b3-api.md).
Em um event loop já ativo, use `await b3.extract_async(...)`; os argumentos e
o resultado são os mesmos. Em scripts que processam várias fontes com
processos, proteja a chamada com `if __name__ == '__main__':`, conforme o
[exemplo de processamento paralelo](../dev-guide/advanced-usage.md).
O padrão elegível de `fast` usa processos. Uma chamada feita enquanto um
filho `spawn` importa o script levanta `RuntimeError` antes de ler as fontes;
o processo principal retorna a orientação em `errors` se o pool encerrar.
Defina `GDF_B3_EXECUTOR_BACKEND=thread` antes de construir `HistoricalQuotesB3`
para optar por threads. Downloads e outros efeitos no topo do script também
precisam ficar dentro da proteção `__main__`.

| Campo | Como usar |
| --- | --- |
| `success` | Confira antes de consumir a saída. |
| `errors` | Diagnósticos de falha por fonte ou etapa. |
| `output_file` | Caminho do novo Parquet publicado; vazio em caso de falha. |
| `total_records` | Quantidade de linhas publicadas. |
| `integrity` | Cobertura anual, validações, proveniência e avisos. |

Um ano ausente ou uma fonte inválida retorna falha e não publica uma nova
saída. Se todas as fontes forem válidas, mas o filtro não selecionar cotações,
o resultado é bem-sucedido com Parquet vazio. Zero linhas não significa, por
si só, erro.

O Parquet usa [schema B3 v2](../reference/b3-schema-v2.md): preços decimais
exatos, campos de proveniência e o registro original. Leia-o com PyArrow como
no [início rápido](quickstart.md). Para arquivos gerados por versões anteriores,
consulte a [migração](migration-pyarrow-integrity.md).
