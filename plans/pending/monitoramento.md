# Aba Monitoramento (rotas abertas)

Origem: pedido de 29/12/2026. Situação: **etapa 1 e leitura do BEES construídas em 29/12/2026**; falta publicar e testar com o portal de verdade.
Prévia clicável: `previa-monitoramento.html` (enviada na conversa).

## Para que serve
A equipe acompanha os mapas ainda não fechados e resolve problemas com o carro na rua: manda ao motorista a relação de um produto para ele conferir na descida, manda Pix ou boleto ao cliente e percebe quem vem devolvendo seguido.

## Regras gerais
- **Mapa aberto** = sem `PC_FINANCEIRA` na última 03.11.20. Ordem: na rua; voltou e falta fechar; ainda não saiu (só `GERADO`/`EMITIDO`/`CARREGADO`, em grupo separado).
- Mapa aberto que atravessa a virada do mês continua aparecendo: a busca olha a competência atual e a anterior.
- Quantidade é a **carregada** (03.02.37, status `A` ou `E`; `C` e `D` ficam fora).
- Permissão nova `monitoramento`, no grupo Operação. Cada pessoa vê só as operações dela (`panel_escopo.filiais_liberadas`), conferido no servidor em toda consulta. A Rota Financeira e a aba Clientes atuais não mudam de acesso.
- A tela sempre mostra a hora da última importação. Sem dado ou com fonte fora do ar, diz o que houve; nunca mostra lista vazia como se não houvesse rota.

## Sub-abas
### 1. Rotas
Lista de mapas que abre no lugar, cliente a cliente: nome, NB, nota, vencimento, valor e cobrança. Busca por mapa, motorista, cliente ou nota.
Ordem da cobrança por nota:
1. Numus (PayIp): **Copiar Pix** e **Boleto Numus**, o que existir.
2. Sem boleto na Numus: **Boleto Promax** (03.02.06, que já traz mapa e nota). Se a Numus só tiver Pix, aparecem o Pix e o boleto do Promax.
3. Sem nenhum: "Sem Pix ou boleto".
- Nota já paga na PayIp aparece como paga, sem botão de cobrança.
- PayIp aceita 30 consultas por minuto. A lista usa consulta de lista com cache; o Pix copia e cola só é buscado no clique.
- Numus fora do ar é diferente de "não tem na Numus": a tela avisa e oferece o boleto do Promax.
- "Boletos do mapa em PDF" reaproveita o lote que já existe na aba PayIp (até 60 notas por lote) e mostra o andamento.
- O nome do cliente abre a ficha. Cliente com devoluções seguidas recebe um aviso.

### 2. Relação de produtos
Escolhe o mapa; à esquerda os produtos do carro com o total, à direita a tabela pronta para o motorista (NB, cliente, quantidade), da maior para a menor. Também dá para inverter: por cliente, com os produtos dele.
- **Copiar imagem** (principal), **Copiar texto** e **PDF** para listas longas.
- Cliente repetido vira uma linha, com aviso de quantos lançamentos.
- Unidades diferentes não se somam: "15 cx + 5 un". No arquivo de Sumé de novembro, 147 produtos em mapas tinham mais de uma unidade.

### 3. Devoluções seguidas
Período de 15 ou 30 dias. Entra quem teve devolução em **2 ou mais dias diferentes** (contar notas engana: várias notas podem voltar no mesmo dia).
- Uma faixa mostra dia a dia: devolveu, recebeu normal, sem entrega. Dia com entrega e devolução conta como devolução.
- Aviso "As últimas N entregas voltaram" quando não houve entrega boa no meio.
- Colunas: dias com devolução, valor, motivo mais comum e se o cliente está em rota hoje. Quem está em rota vem primeiro.
- A devolução só entra depois do fechamento do mapa.

### 4. Clientes
Mesma busca e **ficha completa** da aba Clientes, sem duplicar código, limitada às operações da pessoa. No alto ficam telefones, histórico e o mapa em que o cliente está hoje; abaixo, todos os blocos que já existem: títulos em aberto (com Pix e boleto), análise de crédito, compras, notas fiscais, vasilhames, equipamentos, comodatos, devoluções, cadastro e documentos.
- O histórico mostra as notas dos últimos 3 meses como em rota, entregue ou devolvida; abrir a nota mostra os produtos.
- **Telefones:** todos os números do cadastro, cada um com Ligar, e WhatsApp nos celulares. Hoje os botões usam só um número. O ajuste vale também para Clientes e Rota Financeira.

## Caminhos considerados
1. **Usar os relatórios que o robô já importa** (escolhido na proposta): abre rápido e não ocupa a fila. Depende da frequência das importações da 03.11.20 e da 03.02.37.
2. **Robô consultar o Promax a cada clique:** dado mais novo, mas lento e disputa a fila com os outros relatórios.
3. **Ler tudo do BEES Deliver:** traz o andamento ao vivo, mas ainda não temos integração e ele não traz boleto da Numus nem do Promax.

## BEES Deliver (visto em 29/12, só leitura)
Mostra por rota: motorista, placa, visitas feitas, pendências e início. Por cliente: Concluída ou Pendente, chegada, telefone. Por nota: status da entrega, situação e forma de pagamento, produtos.
- O "ID" do cliente parece ser o NB, e a "Rota" parece ser o mapa. **Conferir** com a 03.02.37 do mesmo dia antes de cruzar.
- Não havia botão de PDF da nota fiscal na visita aberta.
- Serviria para mostrar entregue/pendente ao vivo nas Rotas. Não existe API oficial para a empresa (informado em 29/12).

### Como ligar ao BEES
1. **Robô lendo o portal com um usuário próprio** (proposta): o mesmo modelo que já usamos no Cora. Só leitura, de tempos em tempos, gravando a hora da leitura.
2. **Baixar o CSV da tela de rotas:** mais simples e estável, mas ainda não sabemos se o arquivo traz o cliente ou só o total da rota.
3. **Pedir à Ambev/BEES** um acesso ou envio de dados: o mais seguro a longo prazo, depende deles.

Informado em 29/12: a Ambev não se opõe à leitura; existe API, mas ela não é liberada com facilidade às revendas; o login é só e-mail e senha. Pesquisa na web no mesmo dia não achou documentação pública da API nem os termos de uso do portal. A senha fica guardada como a do Cora, digitada pelo responsável, nunca no código nem nos logs.

Conferido no portal em 29/12 (Patos): Rota = mapa, ID = NB, centro 0747530 = Patos, horários em UTC. A lista vem de `tours-summaries` e as visitas de `tours-details`. O robô está em `promax-web-driver/bees-web-driver` e manda para `/api/internal/bees/rotas`. Cada nota no BEES também traz a chave de acesso e o pagamento (`v2/tours`), ainda não usados. As Rotas funcionam sem o BEES e avisam quando a leitura passa de 20 minutos.

## Etapas
1. Rotas, Relação de produtos, Devoluções seguidas, Clientes e telefones. Passar a guardar `Chave de Acesso NF-e` e `Nr. Pedido` da 03.02.37 (hoje descartados na importação).
2. PDF da nota fiscal. A chave sozinha não gera o PDF: falta definir de onde vem (exportação dos mapas no Promax ou o sistema emissor).
3. Pagamento por nota do BEES, depois do primeiro teste do robô.

## Onde mexe (etapa 1)
- Novos: `services/monitoramento_service.py`, `routes/admin_monitoramento.py`, `templates/painel/abas/monitoramento.html`, `templates/painel/js/34-monitoramento.js`, testes de serviço e de rota.
- Alterados: `liga_entrega_raw_sql_import_service.py` (colunas), `clientes_escopo.py` e `admin_clientes.py` (telefones), `24-ficha-cliente.js`, `admin_panel.py` (`/monitoramento`), `admin_panel_user_service.py`, `00-estado.js`, esqueleto do painel, registro de rotas, `03-componentes.css`.
- Sem Docker, sem publicação e sem reinício: isso fica com você.

## Pronto quando
- Os mapas abertos batem com a 03.11.20; nos arquivos de 07/10 são 24 em Patos e 7 em Sumé.
- O total de cada produto bate com a soma da 03.02.37 filtrada pelo mapa.
- Usuário de uma operação recebe recusa ao pedir mapa, cliente ou boleto de outra.
- Nota sem boleto na Numus mostra o do Promax; Numus fora do ar aparece como aviso.
- Conferido no celular e no computador, nos temas claro e escuro.


## Atualização de 29/12 (noite): BEES como fonte do dia

- A rota inteira vem do BEES em uma consulta (`v2/tours`): notas, chave de acesso, produtos, pagamento e motivo. O Promax fica na carga normal; não precisa rodar o dia todo.
- Não baixar a 03.11.20/03.02.37 só do dia no mesmo grupo: o arquivo novo substitui o do mês, que a Liga e as devoluções usam.
- A leitura é comandada pela aba (botão e agenda, tabela `bees_controle`). O `mainWorker.py` liga o leitor ao lado da fila; com mais de um PC, a central chama um por vez.
- Mapa que o Promax ainda não trouxe aparece pelo BEES por 2 dias. Mapa fechado no Promax nunca é reaberto pelo BEES.
- Avisos do grupo são copiar e colar (texto completo ou imagem), sem envio automático.
- Falta: testar o login real, conferir a relação de produtos do BEES com um mapa do Promax e o PDF da nota (a chave de acesso já está gravada).
