---
name: local-quality-gates
description: >-
  Use para criar, revisar ou reparar quality gates locais e hooks de
  pre-commit, commit-msg e pre-push em qualquer stack. Ative com pedidos como
  "configura os hooks Git", "cria um pre-push", "arruma meu pre-commit",
  "bloqueia debug no commit", "valida o lockfile", "limita complexidade no
  linter", "audita dependências no push", "divide testes entre commit e
  push", "bloqueia código morto antes do commit" ou "aplica o perfil padrão
  completo de quality gates". Cobre escolha de runner e estágio, segurança de
  auto-fix, baseline, validação do estado staged, instalação e teste dos
  hooks e o checklist de fechamento do perfil padrão. Não use para pipeline
  remota, E2E de navegador, auditoria manual de segurança, remoção de código
  obsoleto da aplicação sem configurar gates ou validação pesada de dados de
  produção.
---

# Quality gates locais

Configure gates determinísticos, meça seu custo e escolha o estágio conforme o
contrato do projeto. Hooks locais podem ser ignorados ou estar ausentes;
controles essenciais também precisam de proteção remota equivalente.

## Procedimento

Escolha o modo antes de começar.

### Ajuste pontual

Consertar, adicionar ou remover um hook ou gate específico ("arruma meu
pre-commit", "o push não roda nada", "adiciona o gitleaks"). Preserve o runner
e os gates existentes, aplique as regras abaixo, teste o hook alterado e relate
só o que mudou. Não monte a matriz completa, não percorra o catálogo de slots
nem abra uma auditoria de código morto.

1. Fixe o `rev` de cada repositório remoto de hooks no SHA de 40 caracteres do
   commit da release, com a release em comentário. Numa tag anotada,
   `git rev-parse <tag>` e `pre-commit autoupdate --freeze` devolvem o SHA do
   objeto da tag; resolva o commit com `git rev-parse '<tag>^{commit}'` ou
   `git ls-remote <repo> 'refs/tags/<tag>' 'refs/tags/<tag>^{}'`. Sem linha
   `^{}`, a tag é leve e a própria ref aponta para o commit.
2. Nenhum hook atualiza, sincroniza ou resolve dependências. Para lockfile, use
   só checks somente leitura (`uv lock --check`, `poetry check --lock`,
   `cargo check --locked`); `go mod verify` não prova a coerência entre `go.mod`
   e `go.sum`.
3. Auto-fixers e corretores lexicais excluem projeções geradas rastreadas;
   corrija a fonte canônica e regenere.
4. Auto-fix só para espaços, formatadores determinísticos e imports. Não
   enfraqueça asserções, não adicione supressões nem afrouxe a configuração
   do linter para passar.
5. Depois de um auto-fix, rode `git add --` apenas nos arquivos alterados.
6. Dívida pré-existente vira baseline por identidade do achado, não por
   contagem.
7. Confira se o hook está instalado, se `core.hooksPath` muda o local efetivo e
   se o conteúdo instalado é a versão esperada, inclusive um `<hook>.legacy` que
   o pre-commit preserva e continua executando.
8. Ferramenta ausente ou quebrada é `ERROR`, não sucesso; `SKIP` declara o
   motivo.
9. Rode o gate alterado pelo runner, no estágio dele, e mostre o código de
   saída. `pre-commit run --all-files` não cobre `commit-msg` nem `pre-push`.

### Setup completo ou auditoria

Projeto sem runner, novo estágio, revisão de todos os gates, código morto,
limites ou perfil estrito. Leia [full-setup.md](references/full-setup.md) e siga
os Passos 1 a 5 em ordem, incluindo a matriz do Passo 2 e a prova de `PASS` e
`FAIL` do Passo 5, junto com as seções abaixo. Ao chegar ao Passo 1, leia
[stack-detection.md](references/stack-detection.md); ao Passo 2,
[gate-catalog.md](references/gate-catalog.md). Se um ajuste pontual crescer para
um desses casos, troque de modo e diga isso ao usuário.

### Perfil padrão completo

O usuário executa `/setup-quality-gates` ou pede o perfil padrão completo; os
dois pedidos produzem o mesmo resultado. Leia
[standard-profile.md](references/standard-profile.md), a fonte das regras
desse modo, e [full-setup.md](references/full-setup.md), e siga o setup
completo acima com todos os slots do perfil. Não declare o setup concluído com
um controle aberto: o resultado é `INCOMPLETE`, com a decisão que cada
controle aberto espera.

## Contrato portátil e política do projeto

1. Leia as regras e os comandos oficiais do projeto antes de escolher gates.
   Preserve o runner, o gerenciador e as exceções já contratadas.
2. Para cada gate, registre as colunas da matriz canônica do Passo 2 de
   [full-setup.md](references/full-setup.md): estágio, ferramenta e versão,
   regra e limite, escopo, snapshot, efeitos, duração observada, status
   (`ENABLED`, `DELEGATED`, `N/A`, `MANUAL`, `UNSUPPORTED`) e evidência. No
   ajuste pontual, registre só as linhas dos gates alterados.
3. Aplique em toda stack os invariantes de execução: nenhuma falha declarada
   bloqueante vira sucesso silencioso; auto-fix é revisado antes de staging;
   validação de dependências não atualiza versões; o hook instalado é testado.
4. Os slots abaixo formam um catálogo, não uma lista universal obrigatória.
   Ative regras de estilo, limites numéricos e os scanners estritos de IA quando
   o contrato do projeto ou o usuário os pedir. O perfil padrão completo é o
   pedido que ativa todos de uma vez. Se uma cobertura bloqueante
   pedida não tiver ferramenta determinística, informe `UNSUPPORTED` e pare a
   configuração daquele gate; não declare `PASS` nem invente um substituto.
5. Escolha a ferramenta nativa ou já instalada antes de copiar helpers desta
   skill. Um hook local que chama `python` exige Python no `PATH`; declare e
   prove esse requisito mesmo em projetos Node, Go, Rust ou poliglotas.
6. Em setups completos, auditorias ou pedidos sobre código morto, avalie as
   sete capacidades de `[DEAD_CODE]`. Em manutenção pontual de outro hook,
   preserve os gates existentes e registre essa avaliação como fora do escopo;
   não abra uma auditoria adicional nem declare cobertura não avaliada.

### Política transversal de dependências (todas as stacks)

Separe três operações antes de compor o hook:

1. **Validar o lockfile**: confirmar coerência sem alterar arquivos rastreados,
   instalar pacotes no ambiente do projeto ou persistir uma nova resolução.
   Rede, caches e build exigem contrato declarado e custo medido. É a única
   operação de dependências permitida ao `[LOCKFILE]` no `pre-commit`.
2. **Sincronizar o ambiente**: instalar o que já está fixado no lockfile em
   `.venv`, `node_modules` ou equivalente. É uma ação de bootstrap/setup; não
   deve ser adicionada ao `pre-commit` por inferência. Por exemplo,
   `uv sync --locked` valida o lockfile e pode modificar `.venv`, mas não
   atualiza as versões resolvidas.
3. **Atualizar ou resolver dependências**: escolher versões ou reescrever o
   lockfile em uma alteração deliberada, revisada, testada e auditada fora do
   hook. Consulte os comandos por stack em
   [stack-detection.md](references/stack-detection.md#11-dependency-lifecycle-classification).

Um prefixo usado apenas para invocar uma ferramenta já fixada do gate, como
`uv run --locked`, não é um updater por si só. Mantenha-o somente quando fizer
parte do contrato existente do projeto; se a execução puder sincronizar o
ambiente implicitamente, considere `--no-sync` depois que o setup local já
estiver concluído. Com `--no-sync`, o `--locked` do `uv run` deixa de verificar
o lockfile, e o comando roda mesmo com `uv.lock` desatualizado: mantenha
`uv lock --check` como gate próprio. Veja as demais nuances do uv em
[stack-detection.md](references/stack-detection.md#11-dependency-lifecycle-classification).

Se a stack não fornecer uma verificação nativa somente leitura, exija a paridade
staged entre manifesto e lockfile usando o gate compartilhado; não invente um
comando de atualização para preencher a lacuna. Se o projeto declarar uma
verificação nativa, mas a ferramenta não puder ser iniciada, o resultado é
`ERROR`, código 2, conforme a política fail-closed.

### Fronteira entre documentação e supressão executável

Classifique citações de supressões pela extensão, não pelo diretório. `.md`,
`.markdown`, `.rst` e `.txt` permitem citações explicativas, inclusive blocos de
código documentais, OpenSpec e projeções. Outros formatos textuais rejeitam
esses marcadores em strings, docstrings, fixtures, configurações e manifestos,
inclusive isenções de arquivo e comentários de ferramentas específicas, como
`ruff: noqa`, `pyright: ignore`, `biome-ignore` e `//nolint`.
Debug e stubs são inspecionados no código; segurança operacional cobre texto
adicionado em todo formato textual, inclusive documentação. Consulte
[agent-anti-patterns.md](references/agent-anti-patterns.md).

### Pre-push e CI

- **Pre-push**: Escolha suítes, typechecks e auditorias pelo custo medido e pelo
  contrato. Identifique commits/refspecs enviados ou a cobertura residual do
  working tree. Helpers de diff staged não comprovam cobertura do push. Com o
  runner pre-commit, confira o que ele inspeciona em cada estágio (stash, commit
  raiz, refs remotas desatualizadas, push de vários refs) em
  [gate-catalog.md](references/gate-catalog.md#6-hook-runner-pins-and-snapshots).
- **Testes por estágio**: `[TESTS_FAST]` tem escopo e custo delimitados;
  `[TESTS_FULL]` executa toda a suíte local atribuída ao push.
- **Auditoria de dependências**: Fixe um scanner somente leitura e registre
  fonte, grafo, política de achados e indisponibilidade. Ausência de consulta
  não comprova uma auditoria limpa. Leia
  [gate-catalog.md](references/gate-catalog.md).
- **CI**: Atribua E2E, integrações e scans de infraestrutura ao contrato remoto.

## Status de Execução e Política Fail-Closed

Os hooks e scripts devem seguir códigos de saída explícitos:

| Status  | Código | Significado                                                           | Comportamento                                                             |
| :------ | :----: | :-------------------------------------------------------------------- | :------------------------------------------------------------------------ |
| `PASS`  |  `0`   | O gate executou e validou seu snapshot declarado.                     | Permite a operação daquele estágio.                                       |
| `FAIL`  |  `1`   | Violação determinística encontrada.                                   | Bloqueia a operação; exibe motivo e reprodução.                           |
| `ERROR` |  `2`   | Falha de infraestrutura (erro no Git, ausência de ferramenta, crash). | Bloqueia a operação; não converte erro em sucesso.                        |
| `SKIP`  |  `0`   | Nenhuma entrada relevante segundo a política do gate.                 | Declara o motivo; não conta como gate executado em evidência obrigatória. |

Estes resultados são normalizados. Preserve os códigos nativos e mapeie sua
semântica e severidade documentadas antes de classificar; consulte
[dead-code-policy.md](references/dead-code-policy.md#5-native-outcomes-and-evidence).

## Correção automática e staging seguro

- Auto-fix só para espaços e quebras de linha (`trailing-whitespace`,
  `end-of-file-fixer`), formatadores determinísticos da stack (`ruff format`,
  `prettier --write`, `gofmt`) e organização mecânica de imports (`isort`,
  `ruff check --select I --fix`).
- Fora do auto-fix: reescrita de lógica de negócio e correção de fluxo ou
  retorno sem permissão explícita no contrato e revisão antes de staging;
  alterar, enfraquecer ou apagar asserções; adicionar `any`, `@ts-ignore`,
  `# type: ignore` ou `# noqa` para forçar aprovação; migrations e comandos
  destrutivos de banco.
- Nunca afrouxe o linter para passar: subir um limite, desligar ou
  desselecionar uma regra, acrescentar um ignore por arquivo ou uma exclusão.
  Afrouxar é uma mudança própria, aprovada pelo usuário; o snapshot da
  política do lint
  ([gate-catalog.md](references/gate-catalog.md#lint-policy-snapshot)) torna
  essa mudança visível e bloqueia a que vier escondida num commit de código.
- Quando um formatador alterar arquivos, o hook falha mostrando quais. Revise a
  mudança, rode `git add -- <arquivo> ...` só nos arquivos alterados e execute o
  hook de novo. `git add .` e `git add -A` estagiam temporários e alterações
  alheias ao commit.

## Evidência e relatório

1. Registre gates executados, `SKIP`s, duração e cobertura residual. Não declare
   completo um estágio que só foi configurado ou executado manualmente sem
   comprovar que o hook efetivo está instalado.
2. Compare a evidência com o roster oficial: escopo, opções, cobertura mínima e
   estágios. Checks diretos são execução manual; um check focado não prova
   aprovação de todos os gates. `pre-commit run --all-files` não executa
   `commit-msg` nem `pre-push`. Liste gates falhos ou não executados. Ausência
   de achados em scanners não prova ausência de vulnerabilidades; lint e testes
   de contrato não demonstram eficácia comportamental da skill. Nomeie modos
   como `--strict` somente quando as opções executadas os comprovarem.
3. Quando um gate falhar, informe arquivo, linha quando aplicável, regra, motivo
   e comando local para reprodução. No perfil estrito de `diff-sanity`, corrija
   o código em vez de inserir uma supressão executável.

## Referências

Leia só a referência da decisão em curso:

- [full-setup.md](references/full-setup.md): os Passos 1 a 5 do setup completo
  ou da auditoria.
- [standard-profile.md](references/standard-profile.md): controles, estágios,
  condições de `N/A`, provas e o checklist de fechamento do perfil padrão
  completo.
- [gate-catalog.md](references/gate-catalog.md): matriz de slots, perfil
  estrito, posição de testes e auditoria de dependências, pins e snapshots do
  runner.
- [stack-detection.md](references/stack-detection.md): ferramentas por stack e
  comandos de validar, sincronizar ou atualizar dependências.
- [dead-code-policy.md](references/dead-code-policy.md): as sete capacidades de
  código morto, ferramentas nativas e evidência.
- [baseline-recipes.md](references/baseline-recipes.md): congelar dívida
  pré-existente por identidade do achado.
- [multi-stack-patterns.md](references/multi-stack-patterns.md): escopo por
  caminho em monorepos e projetos multi-stack.
- [agent-anti-patterns.md](references/agent-anti-patterns.md): o que
  `check_diff_sanity.py` bloqueia e os limites dessa análise.

## Exemplos

### Exemplo 1: Setup Inicial em Projeto Python com `uv`

**Entrada**: Usuário pede: "Configura um pre-commit rápido no meu projeto Python
que usa ruff e pytest." **Ação do Agente**:

1. Inspeciona `pyproject.toml`, identifica `uv`, `ruff`, `pytest` e as regras
   locais; verifica se já há runner e hooks instalados.
2. Configura higiene e Ruff em pre-commit. Coloca a suíte de testes no estágio
   que seu custo medido comporta; adiciona o detector de ciclos se o projeto
   requerer grafo acíclico e os helpers Python somente se a política os pedir.
3. Instala os estágios declarados, executa pre-commit e pre-push quando
   configurado e prova um bloqueio real em checkout de teste.

### Exemplo 1b: Política de dependências em qualquer stack

**Entrada**: Usuário pede: "Adiciona um atualizador de dependências ao
pre-commit." **Ação do Agente**:

1. Identifique gerenciador, manifesto, lockfile e checks somente leitura.
2. Configure `[LOCKFILE]` com paridade staged ou confirmação nativa sem
   mutações. Consulte [stack-detection.md](references/stack-detection.md).
3. Sem check nativo seguro, mantenha paridade e informe a limitação; instalação,
   sincronização e atualização não são validação.
4. Reserve sincronização do ambiente para setup explícito fora do hook.

### Automação de atualização fora do hook

Quando o usuário pedir atualização automática, crie um script, job ou PR
explícito com resolução revisada, testes e auditoria. Caso contrário, documente
o comando deliberado de manutenção; não deduza CI, bots ou agendamentos.

### Exemplo 2: Projeto Legado com Dívida de Tipagem

**Entrada**: Usuário pede: "Quero colocar typecheck no pre-commit, mas o
repositório já tem 80 erros antigos de mypy." **Ação do Agente**:

1. Consulta [baseline-recipes.md](references/baseline-recipes.md).
2. Registra os 80 achados históricos por identidade estável e compara o conjunto
   atual ao baseline; um novo achado falha mesmo se outro desaparecer.
3. Se não houver ferramenta para comparar identidades, declara cobertura parcial
   e não promete zero regressões com um teto de 80 erros.

### Exemplo 3: Perfil padrão completo sem scanner de SAST

**Entrada**: Usuário executa `/setup-quality-gates` num projeto Python com
`uv`, sem Bandit e sem `.github/workflows/`. **Ação do Agente**:

1. Lista todos os slots do perfil e marca `[CI_SECURITY]` como `N/A`, citando a
   ausência de `.github/workflows/`.
2. Inclui Bandit fixado no plano de instalação e espera a aprovação antes de
   alterar `pyproject.toml` e `uv.lock`.
3. Sem aprovação, mantém `[SAST]` como `UNSUPPORTED`, entrega `INCOMPLETE` e
   pergunta se instala o scanner ou dispensa o controle.

### Caso Negativo: Tentativa de Incluir Testes E2E Pesados no Pre-commit

**Entrada**: Usuário pede: "Coloca nossa suíte de testes Playwright E2E e o scan
completo de banco no pre-commit." **Ação do Agente**:

- **Por quê não**: Navegador e banco ativo acrescentam dependências de ambiente
  e latência desproporcionais ao commit local, incentivando contornar o hook.
- **Solução Correta**: O agente mede custo e dependências, mantém checks locais
  rápidos no pre-commit e escolhe pre-push ou CI para os testes pesados conforme
  o contrato do projeto.
