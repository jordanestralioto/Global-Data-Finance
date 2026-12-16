---
name: testing-patterns
description: >-
  Use para planejar ou escrever testes unitários e de integração que comprovem
  regras, limites, transições de estado, falhas externas, concorrência e
  isolamento de segurança. Ative com "que teste cobre essa regressão?",
  "escreva testes para esta regra", "como testo casos de limite?", "mocko esse
  provider como?", "como testo auth expirada?" ou "essa assertion prova o bug?".
  Oriente nível de teste, fixtures, mocks e asserções observáveis. Não use
  apenas para executar checagens (`lint-and-validate`), coordenar E2E no
  navegador (`webapp-testing`) ou conduzir TDD explícito com teste falhando
  antes da correção.
---

# Testing Patterns

## Procedimento

1. Nomeie a regra que o teste protege. Defina as entradas e os resultados
   esperados pelo contrato, incluindo o estado persistido quando houver escrita.

2. Use o menor nível que exercite a regra real. Use unitário para cálculo,
   parsing ou estado puro. Use integração para wiring e autorização. Use o
   banco real de teste quando a garantia depender de transação, constraint ou
   concorrência no banco. Use navegador quando depender da jornada renderizada.

3. Derive apenas os casos relevantes para a mudança.

   - Em limites, use o valor imediatamente antes, o limiar e o valor imediatamente
     depois. Inclua vazio, zero ou máximo quando mudarem a regra.
   - Em transições, valide o novo estado e o estado preservado quando a ação
     for rejeitada.
   - Em falhas externas, simule o erro pelo cliente externo, confira o limite
     de retries e verifique efeitos persistidos, rollback e eventos emitidos.
   - Em concorrência, exercite a mesma invariante em dois workers coordenados.
     Em isolamento, exercite o acesso permitido pelo dono e a rejeição com
     outra identidade. Leia [os exemplos](references/examples.md) para preparar
     esses cenários.

4. Monte fixtures mínimas. Mantenha reais a regra, a policy, o validador e o
   repositório ou a transação cuja garantia o teste deve provar. Substitua
   dependências externas como rede, gateway ou relógio se precisar controlar
   a entrada. Verifique resultados exatos e efeitos observáveis, como valor,
   erro tipado, linhas gravadas ou evento. Uma asserção genérica de presença
   pode passar com a regra ausente.

5. Execute o comando de testes declarado pelo projeto. Restrinja-o ao caso
   quando o runner permitir. Confira a contagem e o resultado real das
   asserções. Zero testes executados ou todos pulados deixam a regra sem
   validação.

6. Comprove que o teste detecta a regressão. Para registrar RED/GREEN, execute o
   mesmo teste com a versão defeituosa ou com a regra temporariamente removida
   em uma cópia descartável. Confirme que a falha vem da asserção esperada e
   execute novamente com a regra correta. Preserve a implementação autorizada
   na entrega. Quando faltar uma execução, relate a etapa pendente e a evidência
   que conseguiu coletar.

## Entrega

Para um teste pontual, entregue o teste, a regra protegida e o comando com o
resultado observado. Para uma estratégia maior, explique o nível, as fixtures,
as dependências externas substituídas e os casos que justificam cada escolha.
Informe separadamente RED e GREEN quando avaliar a força da asserção.

## Exemplos

### Caso positivo

"Escreva um teste para a regra de frete grátis a partir de R$ 200."

Exercite o cálculo real com R$ 199,99, R$ 200,00 e R$ 200,01. Compare com os
valores definidos pelo contrato. Confirme que o teste de fronteira falha com
uma comparação exclusiva e passa com o limiar inclusivo.

### Caso negativo

"Execute `npm test` e me diga se passou."

Execute o comando nativo ou use `lint-and-validate` quando precisar escolher
os checks de fechamento.
