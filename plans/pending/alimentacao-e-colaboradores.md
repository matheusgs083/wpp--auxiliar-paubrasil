# Alimentação (Caju) na aba Entrega e cadastro de colaboradores no banco

Pedido (30/11/2026): levar o painel de alimentação (hoje um HTML solto, `PAINEL.html`) para o
bot, dentro da aba Entrega. Só a parte de alimentação por enquanto. A base de colaboradores
atual é fraca e em breve o sistema roda nas 8 operações, então o cadastro precisa ser robusto.

Respostas já dadas:
- Fica na aba **Entrega**, como mais um módulo ("Alimentação"), com permissão própria.
- Valores e regras **por operação**.
- Quem vê: admin e quem tiver a permissão, filtrado pelas filiais do usuário.
- Código repetido no Promax (7480 Carlos Alberto × Emanuel) será corrigido na origem.
  **Nenhuma regra especial** para isso no código.
- (30/11) CPF guardado no cadastro, visível só para o admin.
- (30/11) Valores e horários numa **aba de Configuração**, como no PAINEL.html, por operação.
- (30/11) Competência fechada **fica travada**: guarda os valores usados e não recalcula.
- (30/11) Cadastro de colaboradores: **só admin** mexe.

## O que existe hoje (lido no código em 30/11)

- Liga Entrega: a lista de motoristas e ajudantes está **escrita no código**
  (`CANONICAL_MOTORISTAS`, `CANONICAL_AJUDANTES`, `CANONICAL_STATUS` em
  `services/liga_entrega_dashboard_service.py`), só Patos e Sumé. Inclusões e status por
  competência ficam em `exports/liga_entrega_status.json`.
- `PAINEL.html` (alimentação): lê a planilha de colaboradores (Funcao, Cod, Nome, Operacao), os
  espelhos de ponto (CSV) e uma planilha de CPF. Calcula almoço, janta, puxadas, adiantamento,
  valor do mês seguinte e o acerto. Os ajustes por pessoa (primeiro mês, férias, sai de férias,
  +almoço, +janta) ficam só na memória do navegador e se perdem.
- Nos espelhos de novembro:
  - o bloco de cada pessoa tem cabeçalho próprio: Patos tem 4 pares de batidas, Sumé 2; alguns
    blocos não têm Crédito/Débito e trazem "H. faltantes";
  - o arquivo termina com uma linha solta com um número;
  - quem foi admitido no mês começa no dia da admissão (ex.: 7502, 7503 a partir de 12/11);
  - os dados vão até 29/11, embora o cabeçalho diga 30/11.
- **Matrícula do ponto ≠ código do Promax** para algumas pessoas: Gilmar é 7483 no ponto e
  7484 na Liga; Antônio Márcio é 7484 no ponto e 7485 na Liga. Por isso o cadastro guarda os
  dois códigos separados.
- 12 pessoas aparecem no ponto e não estão na Liga (7482, 7502, 7450, 7499, 7248, 7358, 7494,
  9098, 7503, 7490, 7145; 7358 está como "Everton" na Liga e "Evertom" no ponto).
- A planilha de colaboradores marca como AJUDANTE quase todos os que a Liga trata como
  MOTORISTA (ex.: Adriano 7302, Cícero 7392). Ver pergunta 6.

## Ideia central

1. **Uma pessoa = um registro com identificador próprio.** Código do Promax e matrícula do ponto
   são atributos, não a identidade. Assim um código repetido ou trocado nunca junta duas pessoas.
2. **Tudo no banco** (Postgres, schema do bot), como os nomes de GV. Nada de JSON novo.
3. A alimentação lê o ponto **pela matrícula do ponto** e o cadastro diz quem é, de que
   operação e qual o status. O cálculo é o mesmo do `PAINEL.html` e precisa bater os números de
   novembro antes de ir para a tela.

## Fases

### Fase 1: cadastro de colaboradores (banco + tela)
Verificado quando: a planilha atual e a lista da Liga entram no banco sem duplicar ninguém; a
tela lista, filtra por operação, edita e mostra as pendências do ponto.
Arquivos: `services/colaboradores_service.py` (novo), `routes/admin_colaboradores.py` (novo),
`routes/admin_registry.py`, `services/app_runtime.py`, `templates/painel/abas/entrega.html`,
`templates/painel/js/29-colaboradores.js` (novo), `templates/painel/js/00-estado.js`,
`tests/test_colaboradores_service.py` (novo), `tests/test_admin_colaboradores_routes.py` (novo).

#### Passo 1.1: tabelas e serviço (Tamanho: M)
- Tabela `colaboradores`: `id` (serial), `filial`, `nome`, `funcao` (MOTORISTA, AJUDANTE,
  OUTRO), `codigo_promax`, `matricula_ponto`, `cpf` (ver pergunta 2), `admissao`,
  `desligamento`, `ativo`, `atualizado_por`, `atualizado_em`.
  - Índice único **parcial** em `(filial, matricula_ponto)` quando preenchida.
  - `codigo_promax` só com índice comum (o Promax já repetiu código; trava única quebraria a
    carga).
- Tabela `colaboradores_status`: `(colaborador_id, competencia)` → `status` (ativo, ferias,
  afastado, desligado). Substitui o status do JSON da Liga.
- Criação das tabelas no primeiro uso (mesmo padrão de `gerentes_vendas_service`).
- `importar_planilha(linhas, filial_padrao)`: liga por matrícula do ponto; se não achar, por nome
  normalizado (sem acento, maiúsculo) na mesma filial; se não achar, cria. Devolve
  criados / atualizados / conflitos, sem gravar conflito às cegas.
- `pendencias(filial, competencia)`: matrículas do ponto sem cadastro e cadastros ativos sem
  ponto no mês.
- Testes: nomes com e sem acento ligam; o mesmo código Promax em duas pessoas não junta;
  reimportar a mesma planilha não muda nada.
- Bloqueado por: nada.

#### Passo 1.2: carga inicial (Tamanho: S)
- Script único e idempotente `scripts/carga_colaboradores.py`: lê `CANONICAL_*`,
  `exports/liga_entrega_status.json` e a planilha de colaboradores; grava no banco.
- Relatório no fim: quantos entraram, quais códigos divergem entre Promax e ponto (ex.: Gilmar,
  Antônio Márcio) e quem ficou sem matrícula do ponto.
- Bloqueado por: 1.1.

#### Passo 1.3: rotas (Tamanho: S)
- `GET /api/admin/colaboradores?filial=&busca=&status=`
- `PUT /api/admin/colaboradores/{id}`, `POST /api/admin/colaboradores`
- `POST /api/admin/colaboradores/importar` (xlsx/csv)
- `GET /api/admin/colaboradores/pendencias?filial=&competencia=`
- Só admin (leitura e escrita). CPF só aparece para o admin. Toda alteração entra em ações do painel.
- Testes: não admin recebe 403; CPF nunca sai em log nem em outra rota.
- Bloqueado por: 1.1.

#### Passo 1.4: tela "Colaboradores" na Entrega (Tamanho: M)
- Botão novo no grupo de módulos da Entrega.
- Lista com filtro de operação, busca e status; edição em painel lateral; botão de importar
  planilha; bloco "Pendências do ponto" com ação "Cadastrar".
- Bloqueado por: 1.3.

### Fase 2: Alimentação
Verificado quando: com os espelhos de novembro de Patos e Sumé, o bot dá **R$ 34.540, 981
almoços e 589 jantas**, e cada pessoa bate com o `PAINEL.html`; os ajustes por pessoa continuam
salvos depois de recarregar a página.
Arquivos: `services/ponto_espelho_parser.py` (novo), `services/alimentacao_service.py` (novo),
`services/alimentacao_calculo.py` (novo), `routes/admin_alimentacao.py` (novo),
`templates/painel/js/30-alimentacao.js` (novo), `templates/painel/abas/entrega.html`,
testes novos para cada um.

#### Passo 2.1: leitor do espelho (Tamanho: S)
- Lê bloco a bloco pelo cabeçalho de cada bloco (2 ou 4 pares, com ou sem Crédito/Débito).
- Ignora TOTAIS, linhas vazias e a linha solta do fim. Período lido do cabeçalho do arquivo.
- Testes com os dois espelhos de novembro como fixture: número de pessoas e de linhas, Ronaldo
  com 8 batidas no dia 09/11, Alison começando em 12/11.
- Bloqueado por: nada (pode correr junto com a Fase 1).

#### Passo 2.2: cálculo (Tamanho: M)
- Porta fiel das funções do `PAINEL.html`: separar jornadas (intervalo ≥ 8h), puxadores com
  período, almoço por jornada de dia, janta por corte (18:45) ou jornada ≥ 12h, puxada = 1 janta.
- Acerto: adiantamento, valor do mês seguinte (dias úteis × almoço + arredondar(dias × 35%) ×
  janta), diferença, a receber; ajustes primeiro mês, férias, sai de férias, +almoço, +janta.
- Funções puras, sem banco. Teste de paridade: fixture com a saída do `PAINEL.html` de novembro,
  comparação pessoa a pessoa.
- Bloqueado por: 2.1.

#### Passo 2.3: dados e rotas (Tamanho: M)
- Tabelas:
  - `ponto_espelho_dias` (filial, competencia, matricula, data, batidas, saldo), substituída
    por inteiro a cada novo envio da mesma filial e competência;
  - `alimentacao_parametros` (filial, valores e horários, puxadores), editados na aba
    Configuração; o fechamento copia os parâmetros usados para o registro do mês;
  - `alimentacao_ajustes` (filial, competencia, colaborador_id, primeiro_mes, ferias,
    sai_ferias, extra_almoco, extra_janta);
  - `alimentacao_fechamento` (filial, competencia, fechado_por, fechado_em, parametros,
    resultado por pessoa). Fechada, a competência não aceita espelho, ajuste nem recálculo.
- Rotas:
  - `POST /api/admin/alimentacao/espelho` (envio do CSV);
  - `GET /api/admin/alimentacao?filial=&competencia=`;
  - `PUT /api/admin/alimentacao/ajustes`;
  - `GET|PUT /api/admin/alimentacao/parametros`;
  - `POST /api/admin/alimentacao/fechar`;
  - `GET /api/admin/alimentacao/exportar` (planilha para a Caju).
- Permissão `alimentacao`; filtrado pelas filiais do usuário; competência fechada não recalcula.
- Bloqueado por: 1.1, 2.2.

#### Passo 2.4: tela "Alimentação" na Entrega (Tamanho: M)
- Topo: operação, competência, botão "Enviar espelho", situação (aberta/fechada).
- Resumo: almoços, jantas, puxadas, custo do mês, total a receber.
- Tabela por pessoa com os ajustes em caixas de marcar; detalhe do dia com as jornadas.
- Aba **Configuração** (por operação): valor almoço, valor janta, corte da janta, jornada
  mínima para janta, horário mínimo de entrada, puxadores com período, dias úteis do mês
  seguinte, adiantamento. Mesmos campos do PAINEL.html.
- Pendências do cadastro no topo, com link para Colaboradores.
- Bloqueado por: 2.3.

### Fase 3: Liga passa a usar o cadastro (depois, ver pergunta 5)
Verificado quando: o ranking de outubro e o de novembro saem iguais antes e depois.
- A Liga lê motoristas, ajudantes e status do banco, com a lista do código como reserva até a
  conferência; depois a lista do código e o JSON são removidos (passo separado).
- Bloqueado por: 1.2.

## Decisões

| Decisão | Escolha | Por quê |
| --- | --- | --- |
| Onde fica | Aba Entrega, módulos Colaboradores e Alimentação | Mesmas pessoas e mesmos gestores da Liga; menu de cima já cheio |
| Identidade | Id próprio; Promax e ponto como atributos | Códigos divergem e se repetem |
| Armazenamento | Banco (Postgres) | Pedido do usuário; 8 operações |
| Código repetido no Promax | Sem regra no código | Será corrigido na origem |
| Cálculo | Porta fiel do PAINEL.html, com teste de paridade | Os números já foram conferidos com o usuário |
| Rotas 03.08.05 | Fora da alimentação nesta etapa | Comida não depende da rota; os alertas de chegada ficam para depois |

## Fora do escopo agora

- Banco de horas, alertas de ponto, rotas do dia e folgas do `PAINEL.html`.
- Integração direta com o sistema de ponto ou com a Caju (só envio do CSV e planilha de saída).
- Mudar a Liga antes da Fase 3.

## Sempre / Nunca

- Sempre: filtrar pela filial do usuário; registrar quem alterou; testes rodando com o banco local.
- Nunca: juntar pessoas pelo código sozinho; regra fixa no código para um colaborador; CPF em log.

## Progresso

| Fase | Situação |
| --- | --- |
| 1. Cadastro | aguardando aprovação |
| 2. Alimentação | aguardando aprovação |
| 3. Liga no cadastro | aguardando aprovação |
