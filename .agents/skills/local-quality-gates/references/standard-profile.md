# Perfil padrão completo

> Resumo: o usuário seleciona de uma vez todos os controles do catálogo. Cada
> controle fecha como `ENABLED`, `DELEGATED`, `N/A` ou dispensado pelo
> usuário; qualquer outro resultado deixa o perfil `INCOMPLETE`.

## Sumário

- [1. Quando usar](#1-quando-usar)
- [2. Controles por estágio](#2-controles-por-est%C3%A1gio)
- [3. Status e fechamento](#3-status-e-fechamento)
- [4. Ferramentas ausentes e dispensas](#4-ferramentas-ausentes-e-dispensas)
- [5. Prova de cada controle](#5-prova-de-cada-controle)
- [6. Fora dos hooks](#6-fora-dos-hooks)
- [7. Relatório de fechamento](#7-relat%C3%B3rio-de-fechamento)
- [8. Dívida pré-existente](#8-d%C3%ADvida-pr%C3%A9-existente)
- [9. Progresso e retomada](#9-progresso-e-retomada)

## 1. Quando usar

Aplique este perfil quando o usuário executar `/setup-quality-gates` ou pedir
o perfil padrão completo. Os dois pedidos são o mesmo modo e produzem o mesmo
resultado: este arquivo guarda as regras, e o workflow só o aciona. O pedido é
a seleção explícita que o contrato do `SKILL.md` exige para ativar todos os
slots e o perfil estrutural estrito do `[LINTER]`; não pergunte quais gates o
usuário quer. Sem ele, o catálogo continua opcional, e um ajuste pontual
continua restrito ao gate pedido.

Siga os Passos 1 a 5 de [full-setup.md](full-setup.md) com estes acréscimos:

1. Antes do Passo 1, retome o arquivo de progresso da seção 9, se existir.
2. A matriz do Passo 2 lista todos os slots da seção 2, inclusive os `N/A`,
   no formato da seção 7.
3. Os achados anteriores ao setup seguem a seção 8.
4. O Passo 5 prova cada controle `ENABLED` conforme a seção 5.
5. O relatório termina com o fechamento da seção 7.

As ferramentas e regras por stack estão em
[stack-detection.md](stack-detection.md#6-per-stack-tool-and-rule-map), e o
contrato de cada slot, em [gate-catalog.md](gate-catalog.md).

## 2. Controles por estágio

O estágio da tabela é o ponto de partida. Mova um controle para um estágio
posterior quando a duração medida atrapalhar o fluxo: do pre-commit para o
pre-push, ou do pre-push para um gate remoto protegido, que o torna
`DELEGATED`. Registre a duração que justificou a mudança. Em repositório com
várias stacks, registre uma linha por slot e stack.

| Estágio    | Slot                      | Controle                                                                                          | `N/A` só quando                                                          |
| :--------- | :------------------------ | :------------------------------------------------------------------------------------------------ | :----------------------------------------------------------------------- |
| pre-commit | `[HYGIENE]`               | Espaços, fim de arquivo, marcadores de conflito, arquivos grandes e sintaxe de dados estruturados | nunca; cada validador de formato fica `N/A` sem arquivos daquele formato |
| pre-commit | `[HARNESS_SYNC]`          | Drift da projeção do harness e snapshot de validação do consumidor                                | não existe `.agents/harness.json`                                        |
| pre-commit | `[LOCKFILE]`              | Coerência entre manifesto e lockfile, somente leitura                                             | o projeto não declara dependências                                       |
| pre-commit | `[FORMATTER]`             | Formatter e organização de imports, os únicos auto-fixes                                          | não há código daquela stack                                              |
| pre-commit | `[LINTER]`                | Perfil estrutural, nomes, docstrings, código comentado, debug, stubs, supressões e política       | não há código daquela stack                                              |
| pre-commit | `[SYNTAX]`                | Parse ou compilação rápida                                                                        | não há código daquela stack                                              |
| pre-commit | `[TYPE_CHECK]`            | Tipagem estática                                                                                  | não há código daquela stack                                              |
| pre-commit | `[SECRETS]`               | Segredos no índice                                                                                | nunca                                                                    |
| pre-commit | `[SAST]`                  | Análise estática de segurança                                                                     | não há código próprio                                                    |
| pre-commit | `[CI_SECURITY]`           | Workflows do GitHub Actions                                                                       | não existe `.github/workflows/`                                          |
| pre-commit | `[DIFF_SANITY]`           | Debug, stubs, supressões e bypasses operacionais no diff staged                                   | nunca                                                                    |
| pre-commit | `[TEST_INTEGRITY]`        | Testes focados, pulados ou apagados e asserções perdidas                                          | nunca                                                                    |
| pre-commit | `[FILE_LINES]`            | Limite de linhas por arquivo                                                                      | nunca                                                                    |
| pre-commit | `[CIRCULAR_DEPENDENCIES]` | Ciclos de import                                                                                  | o código tem um único módulo                                             |
| pre-commit | `[DOCS]`                  | Estrutura e ortografia da documentação, fora das projeções                                        | não há documentação                                                      |
| pre-commit | `[TESTS_FAST]`            | Suíte rápida medida                                                                               | nunca                                                                    |
| commit-msg | `[COMMIT_MSG]`            | Mensagem de commit no padrão do projeto                                                           | nunca                                                                    |
| pre-push   | `[PUSH_SNAPSHOT]`         | Working tree igual ao commit enviado                                                              | nunca                                                                    |
| pre-push   | `[SECRETS_HISTORY]`       | Segredos no histórico enviado                                                                     | nunca                                                                    |
| pre-push   | `[DEAD_CODE]`             | As sete capacidades de [dead-code-policy.md](dead-code-policy.md)                                 | nunca                                                                    |
| pre-push   | `[TESTS_FULL]`            | Suíte local completa, com os testes de segurança que o projeto mantém                             | nunca                                                                    |
| pre-push   | `[COVERAGE]`              | Piso de cobertura da suíte completa                                                               | nunca                                                                    |
| pre-push   | `[DEPENDENCY_AUDIT]`      | Advisories das dependências resolvidas, somente leitura                                           | não há dependências de terceiros                                         |

Regras que a tabela não expressa:

- `N/A` vale para um slot cujo objeto não existe no repositório. Uma dimensão
  do `[LINTER]` sem regra nativa é `UNSUPPORTED`, não `N/A`.
- Projeto sem testes deixa `[TESTS_FAST]`, `[TESTS_FULL]`, `[COVERAGE]` e
  `[TEST_INTEGRITY]` abertos: ausência de testes não é `N/A`.
- Quando a suíte rápida não cabe no commit, `[TESTS_FAST]` fica `DELEGATED` a
  `[TESTS_FULL]` no pre-push, com a duração medida.
- Sem convenção própria do projeto, `[COMMIT_MSG]` usa Conventional Commits.
- `[SYNTAX]` fica `DELEGATED` ao `[LINTER]` ou ao `[TYPE_CHECK]` quando um
  deles analisa todos os arquivos da stack; cite o hook que faz isso.
- Os helpers de `[DIFF_SANITY]` e `[TEST_INTEGRITY]` exigem Python 3.10+. Sem
  Python, as regras nativas do `[LINTER]` cobrem debug, stubs e supressões,
  mas a varredura de bypasses operacionais fica `UNSUPPORTED`.
- Em Go e Rust, `[TEST_INTEGRITY]` depende de lint nativo de testes ou de
  revisão `MANUAL`: os helpers não reconhecem essas convenções.

### Lint estrutural estrito

O `[LINTER]` mede, com regras baseadas em parser, complexidade ciclomática e
cognitiva, aninhamento de laços e condicionais e statements executáveis por
rotina, além das regras de fluxo e de tratamento de erro de
[gate-catalog.md](gate-catalog.md#2-structural-linter-profile). Valem os
limites do projeto. Onde ele não define limite, o perfil adota `15` para cada
métrica de complexidade, `4` níveis de aninhamento e `50` statements por
rotina, quando o analisador mede a métrica: invocar o perfil é a concordância
que esses números exigem. Cada dimensão exigida sem regra determinística é
`UNSUPPORTED`. Os limites valem para rotinas novas ou alteradas; os achados
anteriores seguem a seção 8.

O mesmo slot inclui as regras diagnósticas de nomes, docstrings e código
comentado e o snapshot da política do lint
([gate-catalog.md](gate-catalog.md#lint-policy-snapshot)): um gate falha
quando regras, limites, exclusões ou ignores por arquivo efetivos mudam sem o
snapshot. Nunca afrouxe o linter para passar, seja subindo um limite,
desligando ou desselecionando uma regra, seja acrescentando um ignore por
arquivo ou uma exclusão. Afrouxar é uma mudança própria, aprovada pelo
usuário e registrada no relatório.

### Nomes, docstrings e comentários

Nos hooks, nomes, docstrings e comentários só são validados: renomear
símbolos, reescrever comentários ou gerar docstrings não é auto-fix. O agente
revisa descrições, docstrings e comentários apenas nos arquivos que o próprio
setup cria ou altera e corrige ali o texto impreciso ou obsoleto, em edições
revisáveis que preservam o comportamento. Os achados desse tipo nos demais
arquivos seguem a seção 8. Nunca renomeie símbolos, reescreva comentários ou
enfraqueça asserções para passar num gate.

## 3. Status e fechamento

| Status        | Fecha o controle? | Evidência exigida                                                                     |
| :------------ | :---------------- | :------------------------------------------------------------------------------------ |
| `ENABLED`     | Sim               | Ferramenta fixada, hook instalado no estágio e a prova da seção 5                     |
| `DELEGATED`   | Sim               | Arquivo e hook ou job existentes que comprovam a mesma propriedade                    |
| `N/A`         | Sim               | O fato que cumpre a coluna "`N/A` só quando", como a ausência de `.github/workflows/` |
| `MANUAL`      | Só com dispensa   | A revisão que substitui o gate e o risco residual                                     |
| `UNSUPPORTED` | Só com dispensa   | A cobertura que falta e o motivo                                                      |

Um gate que não bloqueia a violação semeada não é `ENABLED`. Uma promessa de
CI futura não é `DELEGATED`. O perfil fecha como `COMPLETE` quando todo
controle fecha; qualquer controle aberto deixa o perfil `INCOMPLETE`. Nesse
caso, não declare o setup concluído: liste o que falta e peça a decisão da
seção 4. `PASS`, `FAIL`, `ERROR` e `SKIP` descrevem execuções e não substituem
o status de fechamento.

## 4. Ferramentas ausentes e dispensas

1. Para cada controle sem ferramenta, proponha uma versão fixada, preferindo a
   que o projeto já usa. Ferramentas autônomas, como Gitleaks, actionlint,
   zizmor, shellcheck e codespell, rodam em ambientes de hook fixados pelo
   runner. Ferramentas que importam o código ou a configuração do projeto,
   como type checkers e plugins de lint ou de cobertura, entram nas
   dependências de desenvolvimento.
2. Apresente de uma vez o plano de instalação: ferramenta, versão, arquivo
   alterado e motivo. Mudanças em manifesto, lockfile ou arquivos de CI
   esperam a aprovação explícita do usuário; a configuração dos hooks faz
   parte do setup pedido. Enquanto a aprovação não chega, siga com os
   controles que não dependem dela. Se o cliente só consegue perguntar
   encerrando o turno, termine com o relatório `INCOMPLETE` e o plano; a
   próxima invocação retoma pela seção 9.
3. Instale pelo gerenciador do projeto, fora dos hooks, conforme a política
   de dependências do `SKILL.md`. Nenhum hook instala ou atualiza pacotes.
4. Um controle que continua sem ferramenta fica `UNSUPPORTED`. Pergunte ao
   usuário se instala a alternativa proposta ou dispensa o controle. Só o
   usuário dispensa: registre a decisão e o risco residual na linha do
   controle. Não dispense nem rebaixe um controle por conta própria, nem para
   terminar o setup.
5. Commit ou push das mudanças do setup no checkout do usuário exigem a
   autorização explícita dele. As provas acontecem no clone da seção 5, que
   nunca envia nada ao repositório do usuário.

## 5. Prova de cada controle

Prove cada controle `ENABLED` pelo hook instalado no estágio dele, não pelo
comando direto, num clone local isolado:

1. Monte o clone num diretório temporário fora do repositório do usuário:
   - Rode `git clone --no-hardlinks <repositório> <tmp>/prova`; num
     repositório ainda sem commit, use `git init <tmp>/prova`.
   - Remova o `origin` do clone, crie o remoto da prova com
     `git init --bare <tmp>/remoto.git` e registre-o no clone com
     `git remote add prova <tmp>/remoto.git`; ele é o único remoto do clone.
   - Reproduza no clone só o que o setup criou, alterou ou apagou, segundo
     `git status --porcelain --untracked-files=all`, que respeita o
     `.gitignore`. Nunca copie a árvore inteira, `.venv` ou `node_modules`,
     nem alterações do usuário anteriores ao setup (seção 9). Faça o commit
     delas e instale os hooks no clone.
   - Não use `git worktree`: o worktree compartilha com o repositório do
     usuário o diretório de hooks, a configuração, inclusive os remotos, e as
     refs. A instalação, o remoto da prova e os commits semeados vazariam
     para ele.
   - Não semeie violações no working tree do usuário nem envie nada a um
     remoto real. Apague o diretório temporário ao terminar.
2. Registre um `PASS` no estado limpo. O `PASS` limpo e o `PASS` final de um
   estágio servem a todos os controles dele.
3. Semeie a menor violação que o controle deve bloquear, execute o estágio
   pelo comando Git real, `git commit` ou `git push` para o remoto da prova, e
   registre o `FAIL`, com o código de saída e a regra acusada. Num estágio
   caro, isole o controle com a variável de pulo do próprio runner (`SKIP` no
   pre-commit, `LEFTHOOK_EXCLUDE` no Lefthook), definida só na linha de
   comando dentro do clone e nunca gravada num arquivo do repositório.
4. Remova a violação e confirme o `PASS` de novo.

| Slot                      | Violação semeada                                                                                                                   |
| :------------------------ | :--------------------------------------------------------------------------------------------------------------------------------- |
| `[HYGIENE]`               | Marcador de conflito ou YAML inválido                                                                                              |
| `[HARNESS_SYNC]`          | Arquivo projetado editado à mão                                                                                                    |
| `[LOCKFILE]`              | Dependência nova no manifesto sem o lockfile                                                                                       |
| `[FORMATTER]`             | Arquivo fora do formato, que o hook reescreve e reprova                                                                            |
| `[LINTER]`                | Uma rotina acima de cada limite estrutural, cada uma numa prova própria; uma chamada de debug; um limite afrouxado na configuração |
| `[SYNTAX]`                | Arquivo com erro de sintaxe                                                                                                        |
| `[TYPE_CHECK]`            | Erro de tipo                                                                                                                       |
| `[SECRETS]`               | Credencial sintética que as regras fixadas detectam, nunca real                                                                    |
| `[SAST]`                  | Chamada insegura conhecida, como shell com entrada externa                                                                         |
| `[CI_SECURITY]`           | `${{ github.event.issue.title }}` interpolado em `run:`                                                                            |
| `[DIFF_SANITY]`           | `breakpoint()` ou `console.log(` adicionado                                                                                        |
| `[TEST_INTEGRITY]`        | Teste focado ou asserção removida                                                                                                  |
| `[FILE_LINES]`            | Arquivo acima do limite                                                                                                            |
| `[CIRCULAR_DEPENDENCIES]` | Ciclo entre dois módulos                                                                                                           |
| `[DOCS]`                  | Markdown que viola a regra configurada e palavra com erro de grafia                                                                |
| `[TESTS_FAST]`            | Teste rápido que falha                                                                                                             |
| `[COMMIT_MSG]`            | `git commit` com mensagem fora do padrão                                                                                           |
| `[PUSH_SNAPSHOT]`         | `git push` com uma alteração não commitada                                                                                         |
| `[SECRETS_HISTORY]`       | Credencial sintética num commit criado antes de instalar os hooks                                                                  |
| `[DEAD_CODE]`             | Função nova sem uso                                                                                                                |
| `[TESTS_FULL]`            | Teste da suíte completa que falha                                                                                                  |
| `[COVERAGE]`              | Piso acima da cobertura medida                                                                                                     |
| `[DEPENDENCY_AUDIT]`      | Lockfile de fixture com uma versão que tem advisory conhecido                                                                      |

Registre a prova na coluna `evidência` da matriz da seção 7: comando do hook,
versão, códigos de saída do `PASS` e do `FAIL`, violação usada e duração. Uma
prova que dependeu de rede declara isso.

## 6. Fora dos hooks

Estes itens não bloqueiam commit nem push e não entram no fechamento, mas o
relatório informa o status de cada um:

- **Dependências desatualizadas**: dependem de releases externas e de rede,
  então um hook com elas falharia sem mudança no repositório. Registre se o
  projeto já tem Renovate, Dependabot ou um job agendado; sem nenhum,
  recomende um. Crie a automação só quando o usuário pedir.
- **E2E pesada, DAST e auditoria profunda**: pertencem ao CI ou a uma revisão
  dedicada, com as skills `webapp-testing` e `vulnerability-scanner` quando
  instaladas. Sem elas, informe a verificação pendente e onde ela deve rodar,
  sem declarar essa cobertura.
- **Proteção remota**: hooks locais podem ser ignorados. Informe quais
  controles essenciais também rodam num gate remoto protegido. Leia a
  configuração de CI e, quando a API do provedor estiver acessível, as regras
  de proteção da branch; sem ela, registre a proteção como não verificada. Só
  um `DELEGATED` depende de um job remoto existente (seção 3).

## 7. Relatório de fechamento

Termine com a matriz canônica do Passo 2 de
[full-setup.md](full-setup.md#passo-2-an%C3%A1lise-de-lacunas-e-mapeamento-de-slots),
com uma linha por slot e stack; o `[LINTER]` ganha uma linha por dimensão e
convenção, e o `[DEAD_CODE]`, uma por capacidade. A coluna `evidência` traz
os códigos de saída da prova, o fato do `N/A`, o gate do `DELEGATED` ou a
dispensa do usuário com o risco residual. Depois da matriz, informe:

1. O resultado: `COMPLETE` ou `INCOMPLETE`.
2. Os controles abertos e a decisão ou instalação que cada um espera.
3. As dispensas, com o risco residual.
4. A dívida pré-existente por gate e a baseline que a registra (seção 8).
5. O status dos itens da seção 6.
6. As verificações que não rodaram.
7. O caminho do arquivo de progresso (seção 9).

## 8. Dívida pré-existente

Achados que já existiam antes do setup, em qualquer gate, não são corrigidos
em massa:

1. Registre-os numa baseline por identidade do achado, conforme
   [baseline-recipes.md](baseline-recipes.md), e informe a contagem por gate.
   Um achado novo falha mesmo quando outro some.
2. Corrija só as violações que o próprio setup introduziu e as que o usuário
   escolher corrigir.
3. Supressões, ignores por arquivo e exclusões não substituem a baseline:
   escondem também os achados novos daquele escopo.
4. Sem ferramenta que compare identidades, o controle não fecha como
   `ENABLED`: registre a cobertura parcial e peça a decisão do usuário
   (seção 4).

## 9. Progresso e retomada

O perfil roda por muito tempo e pausa para aprovações. Guarde o estado num
arquivo de progresso fora do working tree, para que ele não apareça como
alteração nem quebre o `[PUSH_SNAPSHOT]`: use o caminho que
`git rev-parse --git-path setup-quality-gates/progress.md` devolve, dentro do
diretório Git do repositório.

1. No início, registre a saída de
   `git status --porcelain --untracked-files=all`, que separa as alterações
   do usuário das do setup.
2. Atualize a matriz da seção 7 depois de cada prova e de cada decisão do
   usuário.
3. Numa nova invocação, leia o arquivo antes de inspecionar o projeto,
   informe o estado e continue pelos controles abertos. Refaça uma prova só
   quando a configuração do controle mudou depois dela.
4. Depois do fechamento, informe o caminho do arquivo e apague-o só se o
   usuário pedir.
