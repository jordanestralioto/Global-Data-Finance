# Setup completo e auditoria de gates

> Siga os passos em ordem quando o projeto não tem runner, ganha um estágio
> novo, revisa todos os gates ou avalia código morto, limites ou perfil
> estrito. Um ajuste pontual segue só as regras do `SKILL.md`. O perfil padrão
> completo segue estes passos com os acréscimos de
> [standard-profile.md](standard-profile.md).

## Sumário

- [Passo 1: Inspecionar o Workspace e Identificar a Stack](#passo-1-inspecionar-o-workspace-e-identificar-a-stack)
- [Passo 2: Análise de Lacunas e Mapeamento de Slots](#passo-2-an%C3%A1lise-de-lacunas-e-mapeamento-de-slots)
- [Passo 3: Scaffolding e Composição dos Hooks](#passo-3-scaffolding-e-composi%C3%A7%C3%A3o-dos-hooks)
- [Passo 4: Instalar Scripts Auxiliares de Sanidade de IA](#passo-4-instalar-scripts-auxiliares-de-sanidade-de-ia)
- [Passo 5: Verificação, Tratamento de Legado e Baseline](#passo-5-verifica%C3%A7%C3%A3o-tratamento-de-legado-e-baseline)

## Passo 1: Inspecionar o Workspace e Identificar a Stack

1. Inspecione a raiz e subpastas do workspace em busca de manifestos
   (`pyproject.toml`, `package.json`, `Cargo.toml`, `go.mod`, `composer.json`).
2. Identifique gerenciador e prefixo de execução (`uv run`, `pnpm exec`,
   `cargo`). Classifique os comandos pela política transversal de dependências
   do `SKILL.md`; não deduza atualização ou sincronização a partir da presença
   de manifesto e lockfile.
3. Consulte [stack-detection.md](stack-detection.md) para mapear linters,
   formatters, typecheckers e runners já configurados.
4. Inspecione se já existe runner configurado (`.pre-commit-config.yaml`,
   `.husky/`, `lefthook.yml` ou scripts em `.git/hooks/`), se os hooks estão
   instalados e se `core.hooksPath` altera o local efetivo. Identifique o
   runtime disponível para qualquer helper local.
5. Determine a entrada de cada estágio: index no pre-commit, mensagem no
   commit-msg e commits/refspecs no pre-push. Um check de projeto que lê o
   working tree deve tratar alterações não staged como outro snapshot. O stash
   do runner não esconde arquivos não rastreados: um gate de repositório inteiro
   que lê o disco pode aprovar o commit graças a um arquivo que ficou fora dele.
   Classifique essa cobertura como parcial (working tree) e feche-a com pre-push
   em checkout limpo do commit enviado ou com CI.

## Passo 2: Análise de Lacunas e Mapeamento de Slots

Compare o estado atual com a matriz e os perfis em
[gate-catalog.md](gate-catalog.md). Selecione os slots pertinentes ao pedido;
uma manutenção pontual não exige preencher todo o catálogo.

- `[DEAD_CODE]`: No escopo definido no contrato do `SKILL.md`, avalie as sete
  capacidades e seus status em
  [dead-code-policy.md](dead-code-policy.md#1-capability-report). Lint aprovado
  não comprova cobertura completa nem aprova APIs de compatibilidade.

No setup completo, registre a decisão na matriz canônica abaixo, a mesma em
qualquer setup completo, auditoria ou perfil padrão completo. Inclua slots
omitidos quando a ausência poderia ser confundida com cobertura. No perfil
padrão completo, a matriz lista todos os slots de
[standard-profile.md](standard-profile.md).

```markdown
| slot | stack | estágio | ferramenta e versão | regra e limite | escopo | snapshot | efeitos | duração | status | evidência |
| :--- | :---- | :------ | :------------------ | :------------- | :----- | :------- | :------ | :------ | :----- | :-------- |
```

- Uma linha por slot e stack. O `[LINTER]` ganha uma linha por dimensão
  estrutural e convenção, como `[LINTER] ciclomática`, e o `[DEAD_CODE]`, uma
  por capacidade de
  [dead-code-policy.md](dead-code-policy.md#1-capability-report).
- `ferramenta e versão`: comando do hook e versão fixada, ou o controle de
  revisão de um `MANUAL`.
- `regra e limite`: regra nativa, métrica e limite.
- `escopo`: arquivos, pacotes ou entradas analisados e as exclusões.
- `snapshot`: índice, mensagem, commit enviado ou working tree (parcial).
- `efeitos`: o que o hook altera no workspace.
- `status`: `ENABLED`, `DELEGATED`, `N/A`, `MANUAL` ou `UNSUPPORTED`.
- `evidência`: códigos de saída da prova, fato do `N/A`, gate do
  `DELEGATED`, dispensa do usuário com o risco residual, cobertura que falta
  ou a duração medida que justificou mudar o estágio.

Para cada slot selecionado, preencha essas colunas com a regra nativa, a
métrica, o limite, o escopo, o estágio e o status.
Complexidade ciclomática e cognitiva são métricas distintas. O perfil
estrito usa tetos de `15` para cada métrica suportada, `4` níveis de
aninhamento e `50` statements por rotina. O perfil padrão completo os adota
onde o projeto não define limite; fora dele, adote-os somente se o projeto
concordar.
Um perfil bloqueante completo aceita apenas `ENABLED` ou `DELEGATED`;
cobertura pedida mas indisponível é `UNSUPPORTED`, não `PASS`. Leia a
política em [gate-catalog.md](gate-catalog.md) e os limites de análise em
[agent-anti-patterns.md](agent-anti-patterns.md).

## Passo 3: Scaffolding e Composição dos Hooks

01. Se o projeto já utiliza um runner, adapte a configuração existente sem
    remover regras de negócio válidas.
02. Sem runner, escolha um que a equipe possa instalar e manter com as
    ferramentas já adotadas. Use
    [.pre-commit-config.yaml](../assets/templates/pre-commit-config.yaml.template)
    ou [lefthook.yml](../assets/templates/lefthook.yml.template) como
    scaffold, não como configuração pronta: preencha comandos, congele versões
    e remova exemplos não selecionados. A escolha não depende só da linguagem.
03. Isole o escopo em monorepos ou projetos multi-stack usando regex de
    caminhos, conforme [multi-stack-patterns.md](multi-stack-patterns.md).
04. Configure `[LINTER]` com as regras existentes baseadas em parser. Prefira
    diagnósticos somente leitura. Correções seguras de fluxo ou retorno exigem
    contrato explícito e revisão antes de staging. Não habilite correções
    inseguras nem reescritas automáticas de negócio. Não imponha uma regra de
    retorno único; guard clauses devem esclarecer precondições e fluxo
    principal. Torne inertes os comentários de supressão quando a ferramenta
    permite (`ruff check --ignore-noqa`, `eslint --no-inline-config`) e
    confirme na configuração efetiva que cada regra selecionada está ativa:
    o Ruff só avisa, e aprova, quando uma regra preview é selecionada sem
    preview.
05. Configure `[CIRCULAR_DEPENDENCIES]` quando requerido. Um ciclo novo falha.
    Se a ferramenta aceitar escopo, execute o grafo afetado; não substitua uma
    exigência do projeto por `SKIP`. Registre ciclos históricos por identidade.
06. Configure `[LOCKFILE]` em projetos com lockfile autoritativo como gate de
    validação, conforme a política transversal de dependências do `SKILL.md`:
    exija o lockfile correspondente no diff staged ou um comando nativo que
    comprove coerência sem persistir resolução, reescrever manifestos ou
    instalar dependências (`uv lock --check`, `poetry check --lock`,
    `cargo check --locked`, `go mod tidy -diff` quando suportado). Sem esse
    comando, mantenha a paridade e registre a limitação; nunca substitua o gate
    por `install`, `sync`, `update`, `upgrade`, `lock` ou `tidy`.
    `go mod verify` audita o cache de módulos, não a coerência entre `go.mod` e
    `go.sum`.
07. Para cada repositório remoto de hooks, resolva uma release e fixe `rev` em
    um SHA de commit de 40 caracteres antes de declarar a configuração pronta.
    Preserve a release em comentário; não deixe tags mutáveis na configuração.
    Numa tag anotada, `git rev-parse <tag>` e `pre-commit autoupdate --freeze`
    devolvem o SHA do objeto da tag. Resolva o commit com
    `git rev-parse '<tag>^{commit}'` ou consulte o upstream com
    `git ls-remote <repo> 'refs/tags/<tag>' 'refs/tags/<tag>^{}'`; sem linha
    `^{}`, a tag é leve e a própria ref aponta para o commit. Confira cada pin
    contra o upstream.
08. Quando houver `additional_dependencies`, resolva e fixe o grupo compatível
    em conjunto. Atualize pacote base e plugins juntos, valide a resolução e só
    então registre versões exatas.
09. Classifique projeções geradas (`.agents/`, `.claude/`, `.codex/`, mirrors e
    artefatos equivalentes) antes de atribuir hooks. Hooks auto-fixáveis e
    corretores lexicais (`end-of-file-fixer`, `ruff --fix`, formatadores e
    `codespell`) devem declarar `exclude` local para esses caminhos quando eles
    puderem estar rastreados. Mantenha scanners de segurança e validações
    semânticas no escopo apropriado e, quando a projeção precisar ser validada,
    use um gate dedicado somente leitura. Num consumidor do harness, com
    `.agents/harness.json`, esse gate é `harness-sync --check` sem filenames:
    ele não grava arquivos e sai 1 com drift ou falha de resolução. Se a
    projeção não for rastreada, um checkout limpo, como em CI, roda
    `harness-sync` antes. Se o consumidor mantém
    `.agents/validation/request.json`, acrescente
    `harness-validate --request .agents/validation/request.json --check-result`.
    Adaptadores de diff do consumidor,
    como a varredura operacional e a checagem de sintaxe shell, não excluem a
    projeção rastreada, sobretudo quando hooks executam scripts dela; só o
    classificador de debug e stubs pode excluí-la. Corrija sempre a fonte
    canônica e regenere a projeção; não corrija o espelho diretamente.
10. Quando pre-push fizer parte do pedido ou contrato do projeto, substitua o
    placeholder pelo gate escolhido, declare `stages: [pre-push]` ou `pre-push:`
    e instale esse estágio. Fora desse escopo, remova o placeholder e o estágio
    do scaffold. Se o working tree estiver sujo, teste os commits em checkout
    isolado quando a garantia for sobre o push; caso contrário, reporte que o
    resultado cobre o working tree, não o snapshot enviado.
11. Para `[FILE_LINES]` em um consumidor do harness, selecione
    `"check-max-lines"` em `components.tools` de `.agents/harness.json`, rode
    `harness-sync` e configure o hook sem filenames com
    `python .agents/scripts/check-max-lines.py`, o script projetado;
    `tools/check-max-lines` é só o ID do componente no catálogo. Confirme
    Python 3.13+, limites e escopo compatíveis; o gate lê o working tree. Só
    declare cobertura staged se o runner isolar alterações não staged. Veja
    [gate-catalog.md](gate-catalog.md).
12. Quando `[DEAD_CODE]` fizer parte do escopo, siga
    [dead-code-policy.md](dead-code-policy.md). Use um analisador nativo
    fixado, somente leitura, no escopo completo declarado, incluindo deleções e
    mudanças de configuração. Cobertura staged exige isolamento ou rejeição de
    entradas divergentes, inclusive consumidores não rastreados. Cobertura
    apenas do working tree é parcial. Meça e prove o bloqueio.
13. Quando `[COMMIT_MSG]` fizer parte do escopo, acrescente `commit-msg` a
    `default_install_hook_types` ou declare `commit-msg:` no Lefthook e
    instale esse estágio. O hook recebe o caminho do arquivo da mensagem.
14. Configure no `[LINTER]` o snapshot da política do lint, conforme
    [gate-catalog.md](gate-catalog.md#lint-policy-snapshot): o comando de
    configuração efetiva do linter gera o snapshot na adoção, e um gate
    somente leitura falha quando a política muda sem ele.
15. Quando um hook de lint ou formatter recebe só os arquivos staged,
    acrescente uma execução somente leitura do escopo inteiro, disparada por
    mudança na configuração da ferramenta ou na versão travada dela: trocar
    uma regra pode quebrar arquivos que o commit não toca.

## Passo 4: Instalar Scripts Auxiliares de Sanidade de IA

Quando o projeto seleciona estes helpers e dispõe de Python 3.10+, copie ou
referencie apenas os helpers necessários na pasta `scripts/` do projeto. Eles
usam a biblioteca padrão, mas exigem o runtime Python; não os instale por
inferência em qualquer stack:

- `check_diff_sanity.py`: Bloqueia os padrões recém-adicionados de debug,
  stubs, supressões e operações perigosas que
  [agent-anti-patterns.md](agent-anti-patterns.md) marca como bloqueados;
  `as any`, `pdb.set_trace()` e o debug idiomático de Go e Rust exigem regra
  nativa. Para saída
  legítima de CLI, autorize cada arquivo com `--allow-print-file <path>`;
  diretórios de scripts não recebem liberação automática. Complexidade e
  aninhamento exigem analisador com parser.
- `check_test_integrity.py`: Bloqueia `.only`/`fit`, skips e perda de asserções
  sem razão; exige policy staged em `.test-deletions.json` para deleções e
  renames que removam a classificação de teste ou a coleta padrão do pytest,
  Jest ou Vitest em alguma plataforma: a caixa do nome conta, e diretórios
  ignorados por padrão, como `build/`, `dist/`, ocultos e `node_modules/`, tiram
  o teste da coleta. Autorize o caminho antigo exato em `allowed_deletions`; a
  policy só no working tree não vale. O helper verifica todas as deleções e
  renames staged, mesmo com filtro de arquivos no CLI. Adapte as
  raízes e os padrões de coleta à configuração do projeto, como
  `testDir`/`testMatch` do Playwright e
  `testpaths`/`python_files`/`norecursedirs` do pytest. Justificativas de
  redução vêm do índice, inclusive fora do hunk alterado; uma justificativa só
  no working tree não autoriza o snapshot staged. O helper só reconhece
  convenções de Python e JS/TS; em Go e Rust, use lint nativo de testes ou
  revisão. Semântica de assertions e tautologias exigem lint nativo ou revisão
  com `testing-patterns`, quando instalada; sem ela, a revisão confere se cada
  asserção prova um resultado observável, e o relatório diz o que ficou sem
  revisão.
- `check_lockfile_sync.py`, `lockfile_checks.py`, `staged_changes.py` e
  `workspace_members.py`: copie os quatro juntos para `scripts/`, porque o CLI
  `check_lockfile_sync.py` importa os outros três. O conjunto exige lockfile
  staged ou confirmação nativa de coerência, comprova pertencimento ao workspace
  e não executa atualizadores nem sincronizadores. Paridade staged sozinha não
  prova que o conteúdo do lockfile está correto; registre essa limitação.
- `check_lint_policy.py`: compara a saída do comando de configuração efetiva
  do linter, como `ruff check --show-settings <arquivo>`, com o snapshot
  versionado, depois de trocar o caminho absoluto do repositório por
  `<root>`. Sai 0 quando coincidem, 1 com o diff quando a política muda e 2
  quando o comando ou o snapshot falham. `--write` grava o snapshot só na
  adoção ou numa mudança de política revisada.

## Passo 5: Verificação, Tratamento de Legado e Baseline

1. Confirme que todos os placeholders foram substituídos, que o comando de cada
   gate existe e que as ferramentas estão fixadas no contrato do projeto.
2. Instale e execute cada estágio configurado. Nos exemplos abaixo, execute
   pre-push somente quando ele fizer parte do contrato selecionado:
   ```bash
   pre-commit install
   pre-commit run --all-files
   pre-commit run --hook-stage pre-push --all-files
   # ou, se o runner escolhido for Lefthook:
   lefthook install
   lefthook run pre-commit
   lefthook run pre-push
   ```
   Use o prefixo fixado pelo projeto (`uv run --locked`, `pnpm exec` etc.)
   quando necessário. Evite invocação que baixe um runner não fixado. Com o
   pre-commit, `pre-commit run --hook-stage commit-msg --commit-msg-filename <arquivo>`
   executa o estágio `commit-msg`; um `git commit` real no checkout de teste
   prova o hook instalado.
3. No setup completo, prove pelo menos um `PASS` e um `FAIL` real em cada
   estágio configurado, num clone local isolado montado como descreve a
   seção 5 de [standard-profile.md](standard-profile.md#5-prova-de-cada-controle).
   Não use `git worktree`, que compartilha hooks, configuração e refs com o
   repositório do usuário. Inclua um arquivo parcialmente staged, uma
   ferramenta ausente e um formatter que altera arquivos quando aplicáveis.
   No perfil padrão completo, a prova é por controle, conforme essa seção.
4. Para dívida pré-existente, em qualquer gate, use
   [baseline-recipes.md](baseline-recipes.md) e congele achados por
   identidade em vez de corrigi-los em massa.
   Contagem total isolada não garante zero regressões: um achado novo pode
   substituir um antigo sem mudar o total.
5. Registre a evidência e compare-a com o roster oficial conforme a seção
   "Evidência e relatório" do `SKILL.md`.
