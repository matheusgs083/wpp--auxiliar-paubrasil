ockd

# API externa · Nota Fiscal Diversas

Solicita a emissão de uma Nota Fiscal Diversas (rotina 03.02.02 / PW02072C)
no Promax. A emissão é **assíncrona**: o POST só registra o pedido na fila
Promax; o worker executa e a consulta mostra o resultado. Uma nota só conta
como emitida quando o Promax devolve **NF, série e mapa**.

## Configuração

No `.env` do `bot_api`:

```
PROMAX_NOTAS_API_KEYS=erp=<token com 32+ caracteres>
```

- Um par `consumidor=token` por sistema que vai chamar a API, separados por
  vírgula. Cada consumidor só consulta as próprias solicitações.
- Sem a variável (ou com token curto) a API responde `503` e não cria jobs.
- Gerar token: `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
- O `docker-compose.yml` já repassa a variável; depois de editar o `.env`,
  rode `docker compose up -d --build bot_api`.

Travas (opcionais, valores padrão entre parênteses):

| Variável                                      | Efeito                                                                                                                          |
| ---------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------- |
| `PROMAX_NOTAS_POR_HORA` (30)                 | Pedidos novos por sistema na última hora; acima disso `429`                                                                  |
| `PROMAX_NOTAS_POR_DIA` (200, máx. 499)      | Pedidos novos por sistema nas últimas 24 h; acima disso `429`                                                                |
| `PROMAX_NOTAS_JANELA_DUPLICADO_MINUTOS` (10) | Mesmo conteúdo com outra chave nesse intervalo recebe `409`; `placa` e `referencia` contam como conteúdo. `0` desliga |
| `PROMAX_NOTAS_VALIDADE_MINUTOS` (120)        | Pedido que ficar mais que isso na fila é recusado pelo robô sem abrir o Promax                                                |

No PC do worker, o `promax-web-driver` precisa ter o comando
`nota-fiscal-diversas` (já incluído) e o worker residente precisa ser
reiniciado depois da atualização. Nota com vários itens exige o driver
atualizado: um driver antigo recusa o pedido (falha sem nota), nunca emite só
o primeiro item.

## Solicitar emissão

```
POST /api/external/promax/notas-diversas
Authorization: Bearer <token>
Idempotency-Key: <chave única do pedido no sistema de origem>
Content-Type: application/json

{
  "unidade": "2210003",
  "operacao": "9",
  "finalidade_emissao": "1",
  "cliente": "3007",
  "perfil_vendas": "05",
  "itens": [
    {"item": "104195", "quantidade": "20,00"},
    {"item": "9092", "quantidade": "5"}
  ],
  "impressora": "302",
  "confirmacao": "EMITIR"
}
```

Para uma mercadoria só, continua valendo o formato antigo, no lugar de
`itens`: `"item": "104195", "quantidade": "20,00"`. Os dois formatos
descrevem a mesma nota (mesma impressão digital para a idempotência).

| Campo                  | Regra                                                                                                                                                                         |
| ---------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `unidade`            | 7 dígitos, uma das unidades habilitadas (0640001, 0640002, 2210003, 2210004, 3480005, 3610006, 3610007, 3610008)                                                             |
| `operacao`           | 1 a 4 dígitos                                                                                                                                                                |
| `finalidade_emissao` | somente `"1"` (Normal)                                                                                                                                                      |
| `cliente`            | 1 a 9 dígitos                                                                                                                                                                |
| `perfil_vendas`      | 1 a 3 dígitos (ex.: `05` Segmentada); `5` vira `05`                                                                                                                    |
| `itens`              | lista de 1 a 30 mercadorias, cada uma com só `item` e `quantidade`; o mesmo `item` não pode repetir (some as quantidades). Não use junto com `item`/`quantidade` |
| `item`               | 1 a 7 dígitos (em cada linha de `itens`, ou sozinho no formato de uma mercadoria)                                                                                          |
| `placa`              | opcional; `ABC1234` ou Mercosul `ABC1D23` (hífen/espaço ignorados). Só identifica a carga: ainda não é digitada no Promax                                            |
| `referencia`         | opcional; até 80 caracteres (ex.: `Patos nº 84 · remessa 12 v1`). Aparece na aba Emitir Notas; ainda não vai para a nota                                                |
| `quantidade`         | maior que zero, até 2 casas (`20`, `20,5`, `"20.50"`), sem separador de milhar                                                                                         |
| `impressora`         | 1 a 4 dígitos                                                                                                                                                                |
| `confirmacao`        | literal `"EMITIR"`                                                                                                                                                          |

Campos extras são recusados. Corpo máximo: 4 KB.

`Idempotency-Key`: 8 a 128 caracteres (`A-Z a-z 0-9 _ . : -`). Use uma chave
por nota (ex.: o id do pedido no sistema de origem).

Respostas:

| Código | Quando                                                                                                                                                            |
| ------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `202` | Pedido criado. Corpo traz `job_id`, `status: "aguardando"` e `consulta` (URL do GET).                                                                       |
| `200` | Reenvio idêntico com a mesma `Idempotency-Key`: devolve o mesmo `job_id` com `reenvio: true`. Nenhuma nota nova.                                           |
| `400` | Falta `Idempotency-Key`, chave inválida ou JSON inválido.                                                                                                     |
| `401` | Bearer ausente ou inválido.                                                                                                                                      |
| `409` | Mesma `Idempotency-Key` com conteúdo diferente, ou mesmo conteúdo com outra chave dentro da janela de duplicidade (o `detail` traz o `job_id` existente). |
| `413` | Corpo acima de 4 KB.                                                                                                                                              |
| `422` | Campo inválido; `detail` lista `campo` e `erro` (o valor enviado não volta).                                                                              |
| `429` | Limite por hora ou por dia atingido; respeite o `Retry-After`.                                                                                                  |
| `503` | API sem chave configurada ou banco/fila indisponível; tente de novo (`Retry-After`).                                                                           |

## Consultar

```
GET /api/external/promax/notas-diversas/{job_id}
Authorization: Bearer <token>
```

```json
{
  "ok": true,
  "job_id": "…",
  "status": "emitida",
  "concluida": true,
  "revisao_humana": false,
  "solicitacao": {"unidade": "2210003", "operacao": "9", "cliente": "3007", "perfil_vendas": "05", "item": null, "quantidade": null, "itens": [{"item": "104195", "quantidade": "20,00"}, {"item": "9092", "quantidade": "5,00"}], "placa": "RLR0B95", "referencia": "Patos nº 84 · remessa 12 v1", "impressora": "302"},
  "nota_fiscal": {"nota_fiscal": "244601/003", "numero": "244601", "serie": "003", "mapa": "097760", "valor_total": "440,00"},
  "mensagem": "",
  "criado_em": "…", "iniciado_em": "…", "finalizado_em": "…"
}
```

`solicitacao.itens` sempre traz a lista de mercadorias; `item` e
`quantidade` só vêm preenchidos em nota de uma mercadoria.

`status`: `aguardando`, `emitindo`, `emitida`, `falha`, `cancelando`,
`cancelada`. `nota_fiscal` só vem preenchido em `emitida`. Job de outro
consumidor ou inexistente responde `404`. `expira_em` é o limite para o robô
começar a emissão.

`mensagem` para o solicitante é padronizada: traz avisos do Promax e motivos
de validação, nunca erro interno, caminho ou log. O texto bruto aparece só no
painel.

Sugestão de polling: a cada 10–15 s até `emitida`, `falha` ou `cancelada`.

## Falhas e revisão humana

- Antes de enviar a opção 50, o robô confere todas as etapas. Qualquer aviso
  do Promax fora do esperado (o único esperado é "Setor sem grade de
  estoque", respondido pelo próprio fluxo) ou valor total zerado bloqueia a
  emissão: o pedido termina em `falha` com o aviso em `mensagem`, sem nota e
  sem revisão.
- Não há retentativa automática. Nem a fila, nem o worker, nem o botão
  "Reenfileirar" do painel reenviam uma emissão fiscal.
- `revisao_humana: true` quando a opção 50 (emitir) foi enviada ao Promax sem
  voltar NF/série/mapa, ou quando o job parou sem retorno do driver (timeout,
  worker reiniciado). Nesses casos a nota **pode** ter sido emitida: confira
  no Promax antes de pedir de novo.
- Para emitir de novo depois da conferência, o sistema de origem envia uma
  nova solicitação com **outra** `Idempotency-Key`.

## Painel

Armazém › Emitir Notas lista as solicitações (`GET /api/admin/promax/notas-diversas`,
acesso `armazem` ou `promax`): status, operação, cliente, item, valor,
NF/série, mapa, horário e mensagem. Não há botão de emissão. Passe o mouse
sobre a mensagem para ver origem, job e rastro do worker.

## Auditoria

Cada solicitação, consulta e bloqueio gera evento de segurança no canal
`api_externa_notas` (consumidor, job e decisão; nunca o token). O job guarda
o log da fila e o worker guarda o rastro HTTP completo em
`promax-web-driver/logs/promax_http/<data>_mapa_pw02072c/`.
