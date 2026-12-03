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
- (30/11) "Tudo vai girar em torno dessa base de colaboradores": o cadastro é a **fonte única**
  de pessoas. A Liga passa a ler dele (Fase 3 é obrigatória, não opcional) e todo módulo
  futuro que precise de motorista ou ajudante lê do cadastro.
- (30/11) Função na primeira carga: vale a da Liga (Promax); onde a planilha diverge, a tela
  mostra a lista "Função a confirmar" para o admin revisar uma vez.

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

## Fontes recebidas em 30/11 (Promax e Caju)

- **Promax, cadastro de ajudantes** (`ajudantes.csv`): `Codigo;Nome Ajudante;CPF;Supervisor Rota;Status`.
- **Promax, cadastro de motoristas** (`motoristas_patos.csv`): `Codigo;Nome;Habilitacao;Registro;
  Validade;CPF;Supervisor Rota;Reg. Conhecimento;Status;Nr. POS;Eq. Padronizada`.
  - Ambos: separador `;`, texto em Windows-1252, colunas com espaços, nome cortado em 30
    letras, às vezes com "(PT)"; Status Ativo, Inativo ou Bloqueado.
  - CPF sem zero à esquerda e com pontos fora do lugar ("79.930.884.61"): ler só os dígitos,
    completar com zero até 11 e conferir o dígito verificador. Todos os CPFs dos dois
    arquivos passam na conferência.
  - Linhas de preenchimento ("Ajudante Inativo", "Motorista Inativo", "DIARISTA", "PAU
    BRASIL") não entram.
  - A mesma pessoa pode estar nas duas listas (Adriano 7302: ajudante inativo, motorista
    ativo); vale a lista em que está ativa.
  - CPF repetido em pessoas diferentes (7008 e 7252, ambos inativos): não junta, vai para
    conferência.
  - Os ajudantes de Sumé (9037, 9070, 9076, 9083, 9088, 9093, 9094, 9097, 9098) não estão
    nesses arquivos.
- **Planilha da Caju** (`Alimentacao_Patos.xlsx`, `Alimentacao_Sumé.xlsx`):
  `Matrícula | CPF | Colaborador | Valor`, uma aba por operação. A matrícula é a **do ponto**
  (Gilmar 7483, Emanuel 7492). Esse é o formato da exportação.
  - O CPF liga o Promax à matrícula do ponto em todos os casos de Patos (Gilmar 7484↔7483,
    Antônio Márcio 7485↔7484, Emanuel 7480↔7492, Valdeci 9082↔9085), menos os admitidos em
    novembro (7502, 7503), que ainda não estão no Promax.
  - Quem não recebe (7145, 7248, 7358, 7450, 7482, 7490, 7499) não está na planilha: o cadastro
    precisa de um campo "recebe alimentação".
  - Comparando com o PAINEL.html, 24 de 69 valores batem; os outros têm +R$ 22 ou +R$ 44
    (ajustes manuais de +almoço/+janta) ou valor cheio de R$ 638 (primeiro mês/férias). Isso
    confirma que os ajustes precisam ficar salvos.

> (30/11) **Os arquivos entram pela aba Relatórios**, que já reconhece o relatório e a operação
> pelo nome do arquivo. O espelho de ponto **já é recebido lá** (`liga_espelho_ponto`,
> `Espelho_NOV_PATOS.csv`): a Alimentação lê desse mesmo envio, sem upload novo. Para o
> cadastro entram dois relatórios novos, `Motoristas_<OPERACAO>.csv` e `Ajudantes_<OPERACAO>.csv`
> (o modelo é a exportação do Promax). A operação sai do nome do arquivo, nunca do nome da pessoa.
>
> (30/11) O usuário vai corrigir no Promax, antes da carga, os códigos divergentes e os
> cadastros duplicados citados acima. **Nenhum tratamento especial** para esses casos: a carga
> só liga pelo CPF e lista o que não fechar, sem regra por pessoa.

> (30/11, 14:30) Escopo do cadastro: **só motoristas e ajudantes** (só entrega). Vendedor não
> entra. O cadastro é a base para tudo o que usa motorista/ajudante (Liga, Alimentação).
> Funções: Motorista e Ajudante. Quem bate ponto e não está no cadastro aparece como
> pendência (vinda do espelho de ponto) para o admin decidir; não entra sozinho.
> Já feito: importação do Promax (01.20.01.47/48) e da planilha da Caju pela aba Relatórios,
> importação automática pelo worker, tela Entrega > Colaboradores com edição e exportação.

## Ideia central

1. **Uma pessoa = um registro com identificador próprio.** Código do Promax e matrícula do ponto
   são atributos, não a identidade. Assim um código repetido ou trocado nunca junta duas pessoas.
   Para **ligar** registros de fontes diferentes, a ordem é: CPF válido → matrícula do ponto →
   nome normalizado na mesma operação (este último só sugere, o admin confirma).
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
  OUTRO), `codigo_promax`, `matricula_ponto`, `cpf` (11 dígitos), `status_promax`,
  `recebe_alimentacao`, `funcao_a_confirmar`, `admissao`, `desligamento`, `ativo`,
  `atualizado_por`, `atualizado_em`.
  - Índice único parcial em `cpf` só entre ativos (o Promax tem CPF repetido em inativos).
  - Índice único **parcial** em `(filial, matricula_ponto)` quando preenchida.
  - `codigo_promax` só com índice comum (o Promax já repetiu código; trava única quebraria a
    carga).
- Tabela `colaboradores_status`: `(colaborador_id, competencia)` → `status` (ativo, ferias,
  afastado, desligado). Substitui o status do JSON da Liga.
- Criação das tabelas no primeiro uso (mesmo padrão de `gerentes_vendas_service`).
- Importações (cada uma devolve criados / atualizados / conflitos, sem gravar conflito às cegas):
  - `importar_promax(arquivo, filial)`: reconhece pelo cabeçalho se é a lista de ajudantes ou
    de motoristas; liga por CPF, depois por código Promax;
  - `importar_caju(arquivo, filial)`: traz matrícula do ponto e CPF e marca
    `recebe_alimentacao`; liga por CPF;
  - `importar_planilha(arquivo, filial)` (formato Funcao/Cod/Nome/Operacao do PAINEL.html).
  - Nome normalizado só gera **sugestão** de ligação, nunca liga sozinho.
- `pendencias(filial, competencia)`: matrículas do ponto sem cadastro e cadastros ativos sem
  ponto no mês.
- Testes: nomes com e sem acento ligam; o mesmo código Promax em duas pessoas não junta;
  reimportar a mesma planilha não muda nada.
- Bloqueado por: nada.

#### Passo 1.2: carga inicial (Tamanho: S)
- Script único e idempotente `scripts/carga_colaboradores.py`, nesta ordem: Promax
  (ajudantes e motoristas) → planilha da Caju → `CANONICAL_*` e `exports/liga_entrega_status.json`
  → planilha do PAINEL.html; grava no banco. A planilha da Caju só entra nesta carga (traz
  matrícula do ponto, CPF e quem recebe); depois quem gera essa planilha é o bot.
- Testes com os arquivos de 30/11 como fixture: Gilmar sai com Promax 7484 e ponto 7483;
  Adriano sai motorista; 7008 e 7252 não se juntam; nenhuma linha de preenchimento entra.
- Função: a da Liga para quem está na Liga; a da planilha para o resto. Cada divergência
  (ex.: Adriano 7302 motorista na Liga, ajudante na planilha) fica marcada "a confirmar".
- Relatório no fim: quantos entraram, quais códigos divergem entre Promax e ponto (ex.: Gilmar,
  Antônio Márcio), funções a confirmar e quem ficou sem matrícula do ponto.
- Bloqueado por: 1.1.

#### Passo 1.2b: relatórios do Promax na aba Relatórios (Tamanho: S)
- Em `services/admin_import_config.py`, dois datasets novos no mesmo molde dos da Liga:
  - `colaboradores_motoristas`: `^Motoristas_(<OPERACAO>)\.csv$`;
  - `colaboradores_ajudantes`: `^Ajudantes_(<OPERACAO>)\.csv$`.
- Ao importar, o arquivo vai para `importar_promax(arquivo, operacao_do_nome)` e a tela de
  Relatórios mostra criados / atualizados / a conferir.
- As operações aceitas vêm de **uma lista só** (hoje PATOS e SUME), usada também pelos padrões
  da Liga e do espelho, para que a 3ª operação entre mudando um lugar.
- Testes: `Motoristas_PATOS.csv` cai em Patos; `motoristas.csv` sem operação é recusado com
  mensagem clara; operação fora da lista é recusada.
- Bloqueado por: 1.1.

#### Passo 1.3: rotas (Tamanho: S)
- `GET /api/admin/colaboradores?filial=&busca=&status=`
- `PUT /api/admin/colaboradores/{id}`, `POST /api/admin/colaboradores`
- `GET /api/admin/colaboradores/pendencias?filial=&competencia=`
- Só admin (leitura e escrita). CPF só aparece para o admin. Toda alteração entra em ações do painel.
- Testes: não admin recebe 403; CPF nunca sai em log nem em outra rota.
- Bloqueado por: 1.1.

#### Passo 1.4: tela "Colaboradores" na Entrega (Tamanho: M)
- Botão novo no grupo de módulos da Entrega.
- Lista com filtro de operação, busca e status; edição em painel lateral; botão de importar
  planilha (atalho para a aba Relatórios); blocos "Pendências do ponto" (ação "Cadastrar") e "Função a confirmar".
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
- Fonte: o envio que já existe em Relatórios (`liga_espelho_ponto`); mês e operação vêm do
  nome do arquivo (`Espelho_NOV_PATOS.csv`). Reenviar o espelho do mês substitui o anterior.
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
  - `alimentacao_parametros` (filial, valores e horários, puxadores), editados na aba
    Configuração; o fechamento copia os parâmetros usados para o registro do mês;
  - `alimentacao_ajustes` (filial, competencia, colaborador_id, primeiro_mes, ferias,
    sai_ferias, extra_almoco, extra_janta);
  - `alimentacao_fechamento` (filial, competencia, fechado_por, fechado_em, parametros,
    resultado por pessoa). Fechada, a competência não aceita espelho, ajuste nem recálculo.
- Rotas:
  - `GET /api/admin/alimentacao?filial=&competencia=`;
  - `PUT /api/admin/alimentacao/ajustes`;
  - `GET|PUT /api/admin/alimentacao/parametros`;
  - `POST /api/admin/alimentacao/fechar`;
  - `GET /api/admin/alimentacao/exportar`: planilha para a Caju no mesmo formato de hoje
    (`Matrícula | CPF | Colaborador | Valor`, CPF `000.000.000-00`, uma aba por operação),
    só com quem tem `recebe_alimentacao`.
- Permissão `alimentacao`; filtrado pelas filiais do usuário; competência fechada não recalcula.
- Bloqueado por: 1.1, 2.2.

#### Passo 2.4: tela "Alimentação" na Entrega (Tamanho: M)
- Topo: operação, competência, data do espelho usado (com atalho para Relatórios), situação
  (aberta/fechada).
- Resumo: almoços, jantas, puxadas, custo do mês, total a receber.
- Tabela por pessoa com os ajustes em caixas de marcar; detalhe do dia com as jornadas.
- Aba **Configuração** (por operação): valor almoço, valor janta, corte da janta, jornada
  mínima para janta, horário mínimo de entrada, puxadores com período, dias úteis do mês
  seguinte, adiantamento. Mesmos campos do PAINEL.html.
- Pendências do cadastro no topo, com link para Colaboradores.
- Bloqueado por: 2.3.

### Fase 3: Liga passa a usar o cadastro (obrigatória, logo depois da Alimentação)
Verificado quando: o ranking de outubro e o de novembro saem iguais antes e depois.
- A Liga lê motoristas, ajudantes e status do banco, com a lista do código como reserva até a
  conferência; depois a lista do código e o JSON são removidos (passo separado).
- O botão "cadastrar colaborador" da Liga passa a gravar no cadastro único.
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

- Sempre: pessoas vêm do cadastro único; filtrar pela filial do usuário; registrar quem alterou; testes rodando com o banco local.
- Nunca: juntar pessoas pelo código sozinho; regra fixa no código para um colaborador; CPF em log.

## Progresso

| Fase | Situação |
| --- | --- |
| 1. Cadastro | feito; pendências do ponto e "cadastrar" na tela Colaboradores (30/11) |
| 2. Alimentação | feito (30/11): falta publicar e configurar os puxadores de Patos na aba Configuração |
| 3. Liga no cadastro | feito (30/11): todos os ativos do cadastro; falta publicar e conferir o ranking |

### Execução da Fase 2 (30/11/2026)

- Arquivos: `services/ponto_espelho.py`, `alimentacao_calculo.py`, `alimentacao_espelhos.py`,
  `alimentacao_store.py`, `alimentacao_service.py`, `alimentacao_exportar.py`,
  `routes/admin_alimentacao.py`, `templates/painel/js/30-alimentacao.js`; testes
  `test_alimentacao.py` e `test_admin_alimentacao_routes.py`.
- Paridade: com os espelhos de novembro, 69 de 70 pessoas batem exatamente com o `PAINEL.html`
  (almoços, jantas, puxadas, gasto e a receber). A 70ª (matrícula 7499) não existe no PAINEL; os
  R$ 396 dela são toda a diferença do total. No banco local, as 60 pessoas do cadastro com
  "recebe alimentação" e ponto bateram uma a uma.
- O mês e a operação do espelho vêm do cabeçalho e do nome do arquivo (dRevendas); o padrão do
  envio `liga_espelho_ponto` passou a aceitar qualquer operação.
- Permissão nova `alimentacao`; configuração e planilha da Caju são só do admin; CPF só para admin.
- Fora: alertas de chegada e horário mínimo de entrada (o PAINEL usa só para alertas).
- O "a receber" fica negativo para quem não teve ponto e não está marcado de férias (mesma
  conta do PAINEL); a planilha da Caju deixa de fora quem tem valor zero ou negativo.

### Fase 3: decisão e execução (30/11/2026)

O cadastro do Promax tem 105 pessoas ativas em Patos e Sumé; a Liga tem 68 (lista no código).
Ler a Liga direto do cadastro colocaria cerca de 50 pessoas a mais no ranking (diaristas,
terceiros, códigos antigos ainda ativos no Promax) e mudaria o ranking de outubro e novembro.
Decisão do usuário: **todos os ativos do cadastro** entram na Liga (o ranking muda, aceito).

- `services/liga_entrega_roster.py`: monta motoristas e ajudantes (código do Promax + função)
  com quem está ativo no cadastro; guarda por 60 s; com o banco fora ou o cadastro vazio, volta
  para as listas `CANONICAL_*` (ficam só como reserva; remover é um passo separado).
- `liga_entrega_dashboard_service.py`: `equipe_da_liga()` no lugar das listas; a equipe entra
  na assinatura do cache, então editar o cadastro refaz o painel; `refresh_snapshot_from_sql`
  põe na equipe quem entrou no cadastro depois do snapshot.
- Status (férias, desligado) continua na Liga (`CANONICAL_STATUS` + status salvos); quem está
  inativo no cadastro conta como desligado.
- O "cadastrar colaborador" da Liga continua gravando no cadastro mensal da Liga: o cadastro
  único só o admin edita, e a Liga é usada por quem tem a permissão Entrega.
- Pessoas sem código do Promax (vindas só da Caju) não entram na Liga.
