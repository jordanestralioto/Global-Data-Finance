# Classificação das falhas de download CVM

**Status:** Aceita
**Data:** 2026-12-11
**Escopo:** resultado público de `FundamentalStocksDataCVM.download()`,
`Retry-After` e validação de linhas CSV da CVM

## Contexto

Consumidores que agendam downloads pela própria fila usam a biblioteca com
`DATAFINANCE_NETWORK_MAX_RETRIES=0` e precisam decidir, item a item, se repetem
o download, retêm o arquivo ou alertam. Até a 0.2.0, `failed_downloads` só trazia
texto: o mesmo prefixo podia indicar rede, conteúdo ou falha local, e algumas
falhas de um item, como uma `SecurityError` do destino ou um `zlib.error` de um
membro danificado, escapavam de `download()` e descartavam o resultado dos
outros itens. O servidor podia pedir uma espera por `Retry-After`, mas o status e
o cabeçalho eram descartados. A linha CSV curta era completada com texto vazio,
sem aviso, e seria publicada como dado válido.

## Decisão

`DownloadResultCVM.failures` acompanha `failed_downloads` com as mesmas chaves e
o mesmo texto em `DownloadFailureCVM.message`. `FailureKind` separa:

- `network`: o ZIP completo não chegou. Inclui erro de status HTTP, timeout,
  conexão, TLS, DNS, corpo truncado ou diferente do `Content-Length`,
  redirecionamento recusado, limite de bytes e HTTP 200 sem a assinatura ZIP
  (`PK\x03\x04`, ou `PK\x05\x06` para um ZIP vazio).
- `content`: o ZIP chegou inteiro e o defeito está nos seus bytes.
- `local`: disco, permissão, gravação, destino, trava, verificação depois de
  gravar e qualquer erro inesperado.

A classificação usa tipos, nunca o texto. `content` é uma lista fechada de
pontos que inspecionam os bytes do ZIP; todo o resto cai em `local`. Na dúvida,
uma falha nunca é `content`. Uma falha ao ler ou posicionar o próprio arquivo é
`local`, mesmo quando o leitor de ZIP do Python a relata como ZIP inválido ou a
descarta: a falha fica registrada no arquivo aberto, em vez de ser deduzida do
erro devolvido pelo leitor. Um deslocamento do ZIP que aponta para antes do
início ou além do fim do arquivo, a falha de descompressão de um membro
(DEFLATE, BZIP2, LZMA ou, no Python 3.14, Zstandard) e o nome de um cabeçalho
local que não decodifica são defeitos dos bytes.

Todo defeito do ZIP em si, inclusive ZIP sem membros ou sem CSV, só é `content`
quando HTTP 200 e um `Content-Length` igual aos bytes recebidos provam a
transferência completa; sem essa prova, a falha é `network`. Abrir o ZIP e
conferir os CRCs não substitui essa prova, e o `Content-Length` só conta quando é
escrito apenas com dígitos decimais ASCII. Defeitos de CSV são sempre `content`,
porque só aparecem depois que o ZIP abriu e o CRC de todos os membros conferiu.

Numa falha `content`, o ZIP é promovido ao nome final pelo mesmo caminho
protegido de um sucesso e nunca é extraído; nenhum Parquet desse ZIP é
publicado. `member` só recebe nomes que passaram pela política de nomes; um
nome inseguro deixa `member` vazio e aparece escapado na mensagem.

As mensagens de `content` são determinísticas: contêm motivo, membro, registro,
linha, campos esperados e observados, prévia do valor e o nome final do ZIP, e
nunca caminho absoluto, nome temporário, SHA-256, deslocamento, horário ou número
da tentativa. Um consumidor pode compará-las entre revisões regeneradas do mesmo
arquivo.

Depois que a chamada começa, toda falha de um item vai para o resultado; apenas
cancelamento interrompe a chamada. Exceções continuam restritas a argumentos
inválidos e a destinos rejeitados antes do início.

Toda resposta de erro HTTP tem `Retry-After` lido em segundos, escritos só com
dígitos ASCII e com zeros à esquerda permitidos, ou em HTTP-date num dos três
formatos da RFC 9110 (IMF-fixdate, RFC 850 ou asctime), sempre em GMT e com o dia
da semana coerente com a data. Qualquer outra forma é ignorada. Com zero novas
tentativas, a biblioteca não espera e devolve o valor pedido, sem teto. Com novas
tentativas, espera o maior entre `Retry-After` e o backoff; um pedido acima de
300 segundos encerra as tentativas sem tentar antes da hora.

Toda linha CSV precisa ter exatamente os campos do cabeçalho. Linha curta,
inclusive linha em branco, é recusada como `content`, como a linha com campos
excedentes. Num CSV de uma única coluna, uma linha vazia não perde campo: é um
valor vazio, publicado como `""`. O caminho que completava linhas e o hash com
preenchimento foram removidos.

## Consequências

- Arquivos sem linha curta geram os mesmos Parquets da 0.2.0: mesmo
  `cvm.content-sha256`, mesmas linhas, mesmo schema textual e as mesmas seis
  chaves `cvm.*`, com `cvm.contract` igual a `exact-text-v1`.
- Um ZIP com defeito de conteúdo substitui um ZIP anterior de mesmo nome quando
  a pasta é reaproveitada. Parquets antigos dessa pasta continuam apontando,
  por `cvm.source-archive-sha256`, para o ZIP anterior.
- Um ZIP recusado pela política de segurança (membro fora do destino, link
  simbólico, arquivo especial, membro cifrado ou acima dos limites de
  descompressão) também fica no nome final, mesmo com
  `automatic_extractor=False`. A biblioteca nunca o extrai; quem descompacta
  arquivos da pasta por conta própria precisa consultar `failures` antes.
- A falha `local` de um item com `SecurityError` deixa de interromper os demais
  itens; cada item mantém suas próprias verificações de identidade do destino e
  o erro continua registrado em log com traceback.
- A biblioteca não distingue um arquivo truncado servido pela própria origem com
  `Content-Length` coerente; a conferência de tamanho do consumidor continua
  sendo a defesa para esse caso.
- Na B3, só muda a validação compartilhada de nomes de membros: caracteres de
  controle, de formatação e separadores de linha passam a ser recusados, como na
  CVM.
