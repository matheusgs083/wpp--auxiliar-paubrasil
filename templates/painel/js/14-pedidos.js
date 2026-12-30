    function pedidosSetStatus(message, kind = "") {
      const element = document.getElementById("pedidoStatus");
      if (!element) return;
      element.textContent = message;
      element.className = `form-text ${kind === "err" ? "text-danger" : kind === "ok" ? "text-success" : ""}`;
    }

    function setPedidoTitle(client = null) {
      const title = document.getElementById("pedidoTitle");
      if (!title) return;
      const nb = String(client?.cliente || "").trim();
      title.textContent = nb ? `Pedido do NB ${nb}` : "Novo pedido";
    }

    function pedidoQueueStatus(status) {
      const normalized = String(status || "pending").toLowerCase();
      const labels = { pending: "Na fila", queued: "Na fila", running: "Em digitação", success: "Concluído", partial_success: "Parcial", failed: "Falhou", cancelled: "Cancelado" };
      return { key: normalized, label: labels[normalized] || normalized };
    }

    function renderPedidoQueue(rows = []) {
      const target = document.getElementById("pedidoFila");
      if (!target) return;
      if (!rows.length) {
        target.innerHTML = '<div class="pedido-queue-empty"><i class="bi bi-inbox me-1"></i>Nenhum pedido enviado por você nesta fila.</div>';
        return;
      }
      target.innerHTML = rows.map(job => {
        const status = pedidoQueueStatus(job.status);
        const time = job.finished_at || job.started_at || job.created_at;
        const isFailure = ["failed", "partial_success", "cancelled"].includes(status.key);
        const detail = String(job.detail || "").trim();
        const message = detail || String(job.message || "Aguardando execução.");
        const caption = isFailure ? (detail ? (["conexao", "login"].includes(job.erro_tipo) ? "Por que falhou" : job.erro_tipo === "conferir" ? "Confira no Promax" : "Motivo da recusa") : "Resultado da digitação") : "Resultado da digitação";
        return `<article class="pedido-queue-row"><span class="pedido-queue-status" data-status="${escapeHtml(status.key)}">${escapeHtml(status.label)}</span><div class="pedido-queue-main"><strong>Pedido do NB ${escapeHtml(job.cliente || "-")}</strong><span>${job.motivo_digitacao ? `Motivo: ${escapeHtml(job.motivo_digitacao)}` : "Motivo não informado"}</span></div><span class="pedido-queue-message${isFailure ? " is-error" : ""}"><small>${escapeHtml(caption)}</small>${escapeHtml(message)}${job.orientacao ? `<span class="d-block mt-1 fw-normal" style="color:var(--ink-800)">${escapeHtml(job.orientacao)}</span>` : ""}</span><time class="pedido-queue-time" datetime="${escapeHtml(String(time || ""))}">${time ? escapeHtml(formatDateTime(time)) : "—"}</time>${job.pode_refazer ? `<button class="btn btn-outline-primary btn-sm pedido-refazer" type="button" data-job="${escapeHtml(job.id)}"><i class="bi bi-pencil-square me-1" aria-hidden="true"></i>Refazer e editar</button>${job.itens_sem_estoque ? `<button class="btn btn-primary btn-sm pedido-refazer" type="button" data-job="${escapeHtml(job.id)}" data-sem-estoque="1"><i class="bi bi-box-seam me-1" aria-hidden="true"></i>Refazer com o disponível</button>` : ""}` : ""}</article>`;
      }).join("");
      target.querySelectorAll(".pedido-refazer").forEach(button => button.addEventListener("click", () => refazerPedido(button.dataset.job, button)));
    }

    async function refazerPedido(jobId, button) {
      if (pedidosUi.items.some(item => item.produto) && !await askConfirmation("Carregar o pedido com erro? Os itens que estão sendo digitados agora serão substituídos.")) return;
      if (button) button.disabled = true;
      try {
        const resposta = await req(`/api/admin/pedidos/jobs/${encodeURIComponent(jobId)}/refazer${button?.dataset.semEstoque ? "?sem_estoque=true" : ""}`);
        const pedido = resposta.pedido;
        const filial = document.getElementById("pedidoFilial");
        if (!filial || ![...filial.options].some(option => option.value === pedido.filial)) throw new Error("A filial deste pedido não está disponível na sua carteira.");
        filial.value = pedido.filial;
        clearTimeoutsPedidoStock();
        pedidosUi.items = [{ produto: "", quantidade: 1 }];
        await selectPedidoClient({ filial: pedido.filial, cliente: pedido.cliente });
        if (!pedidosUi.client) return;
        pedidosUi.items = (pedido.itens || []).map(item => ({ produto: item.produto, busca: `${item.produto}${item.descricao ? ` · ${item.descricao}` : ""}`, descricao: item.descricao, unidade: item.unidade, quantidade: item.quantidade, preco: item.preco, precos_referencia: item.precos_referencia || null, tabela_preco: "livre" }));
        const motivo = document.getElementById("pedidoMotivo");
        if (motivo) motivo.value = pedido.motivo_digitacao || "";
        const condicao = document.getElementById("pedidoCondicao");
        if (condicao) condicao.value = pedido.cond_pagto || "";
        const condicaoAusente = Boolean(pedido.cond_pagto && condicao && condicao.value !== pedido.cond_pagto);
        const operacao = document.getElementById("pedidoOperacao");
        if (operacao && (pedido.operacao !== "2" || pedidosUi.config?.pode_bonificar)) { operacao.value = pedido.operacao; aplicarPedidoOperacao(); }
        pedidosUi.refazendo = true;
        renderPedidoItens();
        const avisoPrecos = resposta.precos_indisponiveis ? " As sugestões de preço estão indisponíveis; o valor anterior foi mantido." : "";
        pedidosSetStatus((condicaoAusente ? "Confira a condição de pagamento: a opção anterior não está disponível." : "Pedido carregado para edição. Confira se o Promax já o gerou antes de enviar novamente.") + avisoPrecos, condicaoAusente ? "err" : "");
        document.getElementById("pedidoItensCard")?.scrollIntoView({ behavior: "smooth", block: "start" });
      } catch (error) { pedidosSetStatus(error.message || "Não foi possível carregar o pedido.", "err"); }
      finally { if (button) button.disabled = false; }
    }

    async function syncPedidoQueue({ silent = false } = {}) {
      const button = document.getElementById("pedidoFilaAtualizarBtn");
      const status = document.getElementById("pedidoFilaStatus");
      if (button) button.disabled = true;
      if (!silent && status) status.textContent = "Atualizando sua fila...";
      try {
        const response = await req("/api/admin/pedidos/jobs?limit=50");
        pedidosUi.queue = Array.isArray(response.jobs) ? response.jobs : [];
        renderPedidoQueue(pedidosUi.queue);
        if (status) status.textContent = pedidosUi.queue.length ? `${pedidosUi.queue.length} pedido(s) seu(s) encontrado(s).` : "Nenhum pedido seu na fila.";
        return true;
      } catch (error) {
        if (status) status.textContent = error.message || "Não foi possível carregar sua fila agora.";
        return false;
      } finally {
        if (button) button.disabled = false;
      }
    }

    function renderPedidoMotivos(config) {
      const select = document.getElementById("pedidoMotivo");
      if (!select) return;
      const selected = select.value;
      const bonificacao = pedidoBonificacao();
      const motivos = bonificacao
        ? (Array.isArray(config?.motivos_bonificacao) ? config.motivos_bonificacao : [])
        : (Array.isArray(config?.motivos) ? config.motivos : []);
      select.innerHTML = `<option value="">Selecione o motivo</option>${motivos.map(motivo => `<option value="${escapeHtml(motivo)}">${escapeHtml(motivo)}</option>`).join("")}`;
      if (motivos.includes(selected)) select.value = selected;
      const label = document.getElementById("pedidoMotivoLabel");
      const help = document.getElementById("pedidoMotivoHelp");
      if (label) label.textContent = bonificacao ? "Motivo da bonificação" : "Motivo da venda";
      if (help) help.textContent = bonificacao ? "Registro obrigatório para justificar a bonificação." : "Registro obrigatório para justificar a venda digitada manualmente.";
    }

    function renderPedidoBloqueio(config) {
      const aviso = document.getElementById("pedidoBloqueioAviso");
      const texto = document.getElementById("pedidoBloqueioTexto");
      const horario = String(config?.horario_bloqueio || "");
      const abertura = String(config?.horario_abertura || "");
      const encerrada = Boolean(config?.bloqueado);
      const podeIgnorar = Boolean(config?.pode_ignorar_bloqueio);
      pedidosUi.bloqueadoPorHorario = encerrada && !podeIgnorar;
      clearTimeout(pedidosUi.bloqueioTimer);
      const segundos = Number(config?.segundos_ate_alteracao ?? config?.segundos_ate_bloqueio);
      // Ao chegar o horário, pergunta de novo ao servidor (o relógio dele é o que vale).
      if ((horario || abertura) && Number.isFinite(segundos) && segundos > 0) pedidosUi.bloqueioTimer = setTimeout(syncPedidoConfig, (segundos + 2) * 1000);
      if (aviso && texto) {
        aviso.hidden = !horario && !abertura;
        aviso.classList.toggle("alert-warning", pedidosUi.bloqueadoPorHorario);
        aviso.classList.toggle("alert-info", !pedidosUi.bloqueadoPorHorario);
        texto.textContent = encerrada && podeIgnorar
          ? `${String(config?.mensagem || "A digitação está fora do horário para vendedores.")} Você tem permissão para enviar mesmo assim.`
          : String(config?.mensagem || "");
      }
      syncPedidoControls();
    }

    // Bonificação (operação 2 da 03.01.04) só aparece para quem tem a permissão; venda não muda.
    function configurePedidoOperacao(config) {
      const wrap = document.getElementById("pedidoOperacaoWrap");
      const select = document.getElementById("pedidoOperacao");
      if (!wrap || !select) return;
      wrap.hidden = !config?.pode_bonificar;
      if (wrap.hidden) select.value = "1";
      aplicarPedidoOperacao();
    }

    function pedidoBonificacao() {
      const wrap = document.getElementById("pedidoOperacaoWrap");
      return Boolean(wrap && !wrap.hidden && document.getElementById("pedidoOperacao")?.value === "2");
    }

    function aplicarPedidoOperacao() {
      document.querySelector(".pedido-items-table")?.classList.toggle("pedido-sem-preco", pedidoBonificacao());
      renderPedidoMotivos(pedidosUi.config);
    }

    async function syncPedidoConfig() {
      try {
        const response = await req("/api/admin/pedidos/config");
        pedidosUi.config = response;
        configurePedidoFiliais();
        configurePedidoOperacao(response);
        renderPedidoMotivos(response);
        renderPedidoBloqueio(response);
        return true;
      } catch (error) {
        pedidosSetStatus(error.message || "Não foi possível carregar as regras de digitação.", "err");
        return false;
      }
    }

    function formatPedidoMoney(value) {
      return new Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL" }).format(Number(value || 0));
    }

    // Com "ver", cada barra vira botão e abre a auditoria filtrada por aquele motivo.
    function renderPedidoManagerBars(targetId, items, emptyText, ver = false) {
      const target = document.getElementById(targetId);
      if (!target) return;
      const total = Math.max(...items.map(item => Number(item.value || 0)), 1);
      const barra = item => `<span>${escapeHtml(item.label)}</span><span class="pedido-manager-bar-track"><i style="width:${Math.max(3, Number(item.value || 0) / total * 100)}%"></i></span><strong>${escapeHtml(formatStockNumber(item.value))}</strong>`;
      target.innerHTML = items.length ? items.map(item => ver ? `<button class="pedido-manager-bar" type="button" data-gerencial-erro="${escapeHtml(item.label)}" title="Ver pedidos">${barra(item)}<i class="bi bi-arrow-right" aria-hidden="true"></i></button>` : `<div class="pedido-manager-bar">${barra(item)}</div>`).join("") : `<div class="text-secondary small">${escapeHtml(emptyText)}</div>`;
    }

    function renderPedidoManagerLine(items = [], { alvo = "pedidoGerencialDiaChart", nome = "pedido(s)", titulo = "Pedidos por dia", vazio = "Não há pedidos no período." } = {}) {
      const target = document.getElementById(alvo);
      if (!target) return;
      if (!items.length) { target.innerHTML = '<div class="text-secondary small py-4"></div>'; target.firstChild.textContent = vazio; return; }
      const width = 540; const height = 172; const pad = { left: 30, right: 12, top: 15, bottom: 28 }; const max = Math.max(...items.map(item => Number(item.value || 0)), 1); const innerW = width - pad.left - pad.right; const innerH = height - pad.top - pad.bottom;
      const point = (item, index) => `${(pad.left + (items.length === 1 ? innerW / 2 : index * innerW / (items.length - 1))).toFixed(1)},${(pad.top + innerH - Number(item.value || 0) / max * innerH).toFixed(1)}`;
      const points = items.map(point).join(" "); const area = `${pad.left},${pad.top + innerH} ${points} ${pad.left + innerW},${pad.top + innerH}`;
      const labels = items.filter((_, index) => index === 0 || index === items.length - 1 || index === Math.floor((items.length - 1) / 2)).map((item, index, selected) => `<text x="${point(item, items.indexOf(item)).split(",")[0]}" y="${height - 7}" text-anchor="middle">${escapeHtml(formatDate(item.date).slice(0, 5))}</text>`).join("");
      const dots = items.map((item, index) => { const [x, y] = point(item, index).split(","); return `<circle class="trend-dot" cx="${x}" cy="${y}" r="3.5"><title>${escapeHtml(formatDate(item.date))}: ${escapeHtml(String(item.value))} ${nome}</title></circle>`; }).join("");
      target.innerHTML = `<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="${titulo}"><defs><linearGradient id="${alvo}Fill" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="#7c5cff"/><stop offset="1" stop-color="#7c5cff" stop-opacity="0"/></linearGradient></defs><line class="trend-grid" x1="${pad.left}" x2="${pad.left + innerW}" y1="${pad.top + innerH}" y2="${pad.top + innerH}"/><polygon class="trend-area" fill="url(#${alvo}Fill)" points="${area}"/><polyline class="trend-line" points="${points}"/>${dots}${labels}</svg>`;
    }

    // Um dia só não forma tendência: mostra as horas em barras.
    function renderPedidoManagerPeriodo(porDia, rows) {
      const titulo = document.getElementById("pedidoGerencialDiaTitulo"); const target = document.getElementById("pedidoGerencialDiaChart");
      if (!titulo || !target) return;
      titulo.textContent = "Pedidos por dia";
      if (porDia.length !== 1) { renderPedidoManagerLine(porDia); return; }
      const horas = rows.map(row => new Date(row.criado_em).getHours()).filter(Number.isInteger);
      if (!horas.length) { renderPedidoManagerLine([]); return; }
      titulo.textContent = `Pedidos por hora · ${formatDate(porDia[0].date)}`;
      const inicio = Math.min(...horas); const total = Math.max(...horas) - inicio + 1;
      const valores = Array.from({ length: total }, (_, indice) => horas.filter(hora => hora === inicio + indice).length);
      const largura = 360; const base = 150; const passo = largura / total; const max = Math.max(...valores);
      const barras = valores.map((valor, indice) => { const altura = valor / max * 118; const x = indice * passo; const meio = (x + passo / 2).toFixed(1); return `<rect class="trend-bar" x="${(x + passo * .16).toFixed(1)}" y="${(base - altura).toFixed(1)}" width="${(passo * .68).toFixed(1)}" height="${altura.toFixed(1)}" rx="3"/><text x="${meio}" y="${(base - altura - 6).toFixed(1)}" text-anchor="middle">${valor}</text><text x="${meio}" y="168" text-anchor="middle">${inicio + indice}h</text>`; }).join("");
      target.innerHTML = `<svg viewBox="0 0 ${largura} 172" role="img" aria-label="Pedidos por hora: ${valores.map((valor, indice) => `${inicio + indice}h, ${valor}`).join("; ")}"><line class="trend-grid" x1="0" x2="${largura}" y1="${base}" y2="${base}"/>${barras}</svg>`;
    }

    function fillPedidoManagerFilter(id, values, placeholder) {
      const select = document.getElementById(id); if (!select) return;
      const current = select.value;
      const existing = [...select.options].map(option => option.value).filter(Boolean);
      const choices = [...new Set([...(values || []), ...existing, current].filter(Boolean))].sort((a, b) => String(a).localeCompare(String(b), "pt-BR"));
      select.innerHTML = `<option value="">${escapeHtml(placeholder)}</option>${choices.map(value => `<option value="${escapeHtml(value)}">${escapeHtml(value)}</option>`).join("")}`;
      if (current) select.value = current;
    }

    function formatPedidoHl(value) {
      return `${Number(value || 0).toLocaleString("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} HL`;
    }

    // Medida escolhida no gerencial: "valor" (R$) ou "hl" (hectolitros).
    function pedidoMedida() {
      if (!pedidosUi.medida) {
        try { pedidosUi.medida = localStorage.getItem("pedidoGerencialMedida") === "hl" ? "hl" : "valor"; } catch (error) { pedidosUi.medida = "valor"; }
      }
      return pedidosUi.medida;
    }

    function formatPedidoMedida(valor, hl) {
      return pedidoMedida() === "hl" ? formatPedidoHl(hl) : formatPedidoMoney(valor);
    }

    function setPedidoMedida(medida) {
      pedidosUi.medida = medida === "hl" ? "hl" : "valor";
      try { localStorage.setItem("pedidoGerencialMedida", pedidosUi.medida); } catch (error) { /* sem armazenamento: vale só nesta visita */ }
      if (pedidosUi.auditPayload) renderPedidoManagerAudit(pedidosUi.auditPayload);
    }

    function renderPedidoMedida() {
      const hl = pedidoMedida() === "hl";
      document.querySelectorAll("[data-gerencial-medida]").forEach(botao => {
        const ativo = botao.dataset.gerencialMedida === pedidoMedida();
        botao.classList.toggle("btn-primary", ativo); botao.classList.toggle("btn-outline-primary", !ativo);
        botao.setAttribute("aria-pressed", String(ativo));
      });
      document.querySelectorAll("[data-medida-titulo]").forEach(titulo => { titulo.textContent = `${hl ? "HL" : "Valor"} ${titulo.dataset.medidaTitulo}`.trim(); });
    }

    function pedidoSituacaoBadge(row) {
      return `<span class="pedido-queue-status" data-status="${escapeHtml(row.situacao || "")}">${escapeHtml(row.situacao_label || "-")}</span>`;
    }

    function renderPedidoManagerRanking(gerentes) {
      const body = document.getElementById("pedidoGerencialRanking");
      if (!body) return;
      const medida = pedidoMedida();
      // Só o que passou: quem não teve pedido aceito não entra.
      const ordenados = gerentes.filter(item => Number(item.passaram) > 0).sort((a, b) => Number(b[medida] || 0) - Number(a[medida] || 0));
      body.innerHTML = ordenados.length ? ordenados.map((item, indice) => `<tr><td class="mono">${indice + 1}</td><td class="cartao-titulo"><strong>${escapeHtml(item.gerente)}</strong><div class="small text-secondary">${escapeHtml((item.operacoes || []).join(", "))}</div></td><td class="mono text-end" data-rotulo="Pedidos">${escapeHtml(formatStockNumber(item.passaram))}</td><td class="mono text-end" data-rotulo="Caixas">${escapeHtml(formatStockNumber(item.caixas))}</td><td class="mono text-end ${medida === "hl" ? "fw-bold" : ""}" data-rotulo="Hectolitros">${escapeHtml(formatPedidoHl(item.hl))}</td><td class="mono text-end ${medida === "valor" ? "fw-bold" : ""}" data-rotulo="Valor">${escapeHtml(formatPedidoMoney(item.valor))}</td></tr>`).join("") : '<tr><td colspan="6" class="text-secondary text-center py-3">Nenhum pedido passou neste filtro.</td></tr>';
    }

    function renderPedidoManagerComparacao(atual, anterior) {
      const alvo = document.getElementById("pedidoGerencialComparado");
      if (!alvo) return;
      if (!anterior) { alvo.textContent = "Escolha um período para comparar com o anterior."; return; }
      const dia = iso => String(iso || "").split("-").reverse().slice(0, 2).join("/");
      const quando = anterior.de === anterior.ate ? dia(anterior.de) : `${dia(anterior.de)} a ${dia(anterior.ate)}`;
      if (!Number(anterior.pedidos)) { alvo.textContent = `Sem pedidos em ${quando}${anterior.mesma_hora ? " até esta mesma hora" : ""} para comparar.`; return; }
      const variacao = (novo, antes) => !Number(antes) ? "" : ` (${Number(novo) >= Number(antes) ? "+" : ""}${Math.round((Number(novo) - Number(antes)) / Number(antes) * 100)}%)`;
      alvo.textContent = `Comparado com ${quando}${anterior.mesma_hora ? ", até esta mesma hora" : ""}: passaram ${formatStockNumber(anterior.passaram)}${variacao(atual.passaram, anterior.passaram)} · falharam ${formatStockNumber(anterior.falhos)}${variacao(atual.falhos, anterior.falhos)} · valor ${formatPedidoMoney(anterior.valor)}${variacao(atual.valor, anterior.valor)} · volume ${formatPedidoHl(anterior.hl)}${variacao(atual.hl, anterior.hl)}`;
    }

    function renderPedidoManagerFaltas(produtos) {
      const body = document.getElementById("pedidoGerencialFaltas"); const botao = document.getElementById("pedidoGerencialFaltasBtn");
      if (!body) return;
      const visiveis = pedidosUi.faltasTodas ? produtos : produtos.slice(0, 10);
      if (botao) { botao.hidden = produtos.length <= 10; botao.textContent = pedidosUi.faltasTodas ? "Mostrar só os 10 primeiros" : `Mostrar todos (${produtos.length})`; }
      body.innerHTML = visiveis.length ? visiveis.map(item => `<tr><td class="cartao-titulo"><span class="mono">${escapeHtml(item.produto)}</span>${item.descricao ? `<div class="small text-secondary">${escapeHtml(item.descricao)}</div>` : ""}</td><td data-rotulo="Operação">${escapeHtml(item.operacao || "-")}</td><td class="mono text-end" data-rotulo="Clientes">${escapeHtml(formatStockNumber(item.clientes))}</td><td class="mono text-end" data-rotulo="Recusas">${escapeHtml(formatStockNumber(item.recusas))}</td><td class="mono text-end" data-rotulo="Qtd. pedida">${escapeHtml(formatStockNumber(item.pedida))}</td><td class="mono text-end" data-rotulo="Disponível">${item.disponivel === null || item.disponivel === undefined ? "—" : escapeHtml(String(item.disponivel))}</td></tr>`).join("") : '<tr><td colspan="6" class="text-secondary text-center py-3">Nenhum produto recusado por estoque neste filtro.</td></tr>';
    }

    function renderPedidoManagerBonificacoes(dados) {
      const alvo = document.getElementById("pedidoGerencialBonificacoes");
      if (!alvo) return;
      if (!dados.pedidos) { alvo.innerHTML = '<div class="text-secondary small">Nenhuma bonificação neste filtro.</div>'; return; }
      const tabela = (titulo, linhas) => `<div class="col-12 col-lg-6"><div class="table-scroll"><table class="table table-sm align-middle mb-0"><thead><tr><th>${titulo}</th><th class="text-end">Pedidos</th><th class="text-end">Caixas</th><th class="text-end">${pedidoMedida() === "hl" ? "HL" : "Valor de tabela"}</th></tr></thead><tbody>${(linhas || []).map(item => `<tr><td>${escapeHtml(item.nome)}</td><td class="mono text-end">${escapeHtml(formatStockNumber(item.pedidos))}</td><td class="mono text-end">${escapeHtml(formatStockNumber(item.caixas))}</td><td class="mono text-end">${escapeHtml(formatPedidoMedida(item.valor, item.hl))}</td></tr>`).join("") || '<tr><td colspan="4" class="text-secondary text-center py-3">Nenhuma passou no Promax.</td></tr>'}</tbody></table></div></div>`;
      alvo.innerHTML = `<div class="mb-3"><strong>${escapeHtml(formatStockNumber(dados.passaram))}</strong> passaram e <strong>${escapeHtml(formatStockNumber(dados.falharam))}</strong> falharam · <strong>${escapeHtml(formatStockNumber(dados.caixas))}</strong> caixa(s) · <strong>${escapeHtml(formatPedidoMoney(dados.valor))}</strong> · <strong>${escapeHtml(formatPedidoHl(dados.hl))}</strong></div><div class="row g-3">${tabela("Gerente", dados.gerentes)}${tabela("Motivo", dados.motivos)}</div>`;
    }

    // O gerencial reúne permissões diferentes: cada um vê só as partes que pode usar.
    function pedidoAbasGerenciais() {
      const painel = state.panel || {};
      return [...(painel.canPedidosGerencial ? ["geral", "pedidos"] : []), ...(painel.canPedidosLiberar || painel.canPedidosRegras ? ["config"] : [])];
    }

    function pedidoFilialLiberada(filial) {
      const operacoes = state.panel?.operacoes || [];
      return Boolean(filial) && (operacoes.includes("*") || operacoes.includes(filial));
    }

    function aplicarPermissoesGerencial() {
      const painel = state.panel || {};
      const abas = pedidoAbasGerenciais();
      const mostrar = (id, visivel) => { const alvo = document.getElementById(id); if (alvo) alvo.hidden = !visivel; };
      document.querySelectorAll("[data-gerencial-aba]").forEach(botao => { botao.hidden = !abas.includes(botao.dataset.gerencialAba); });
      mostrar("pedidoRegrasCard", painel.canPedidosRegras);
      mostrar("pedidoBloqueadosCard", painel.canPedidosLiberar);
      const filiais = [...document.querySelectorAll("#pedidoGerencialFilial option")].map(opcao => opcao.value).filter(pedidoFilialLiberada);
      document.querySelectorAll("#pedidoGerencialGrupo option").forEach(opcao => { if (opcao.value) opcao.hidden = opcao.disabled = !filiais.some(filial => entregaOperacaoNoGrupo(filial, opcao.value)); });
      aplicarPedidoGrupo();
      const ativa = document.querySelector("[data-gerencial-aba].is-active")?.dataset.gerencialAba;
      if (abas.length && !abas.includes(ativa)) setPedidoGerencialAba(abas[0]);
    }

    function setPedidoGerencialAba(aba) {
      document.querySelectorAll("[data-gerencial-parte]").forEach(parte => { parte.hidden = !parte.dataset.gerencialParte.split(" ").includes(aba); });
      document.querySelectorAll("[data-gerencial-aba]").forEach(botao => {
        const ativo = botao.dataset.gerencialAba === aba;
        botao.classList.toggle("is-active", ativo);
        botao.setAttribute("aria-pressed", String(ativo));
      });
    }

    const PEDIDO_FILTROS = [["grupo", "pedidoGerencialGrupo", "Grupo"], ["filial", "pedidoGerencialFilial", "Revenda"], ["status", "pedidoGerencialStatus", "Resultado"], ["gerente", "pedidoGerencialGerente", "Gerente"], ["rn", "pedidoGerencialRn", "RN"], ["condicao", "pedidoGerencialCondicao", "Condição"], ["motivo", "pedidoGerencialMotivo", "Motivo da digitação"], ["erro", "pedidoGerencialErro", "Motivo da falha"]];

    function setPedidoFiltro(id, valor) {
      const select = document.getElementById(id); if (!select) return;
      if (valor && ![...select.options].some(option => option.value === valor)) select.add(new Option(valor, valor));
      select.value = valor;
    }

    // Mesmos grupos da Liga: a revenda mostra só as do grupo e perde a escolha que ficou fora.
    function aplicarPedidoGrupo() {
      const grupo = document.getElementById("pedidoGerencialGrupo")?.value || ""; const revenda = document.getElementById("pedidoGerencialFilial");
      if (!revenda) return "";
      const opcoes = [...revenda.options].filter(option => option.value);
      opcoes.forEach(option => { option.hidden = option.disabled = !pedidoFilialLiberada(option.value) || !entregaOperacaoNoGrupo(option.value, grupo); });
      if (revenda.selectedOptions[0]?.disabled) revenda.value = "";
      return revenda.value || (grupo ? opcoes.filter(option => !option.disabled).map(option => option.value).join(",") : "");
    }

    // O que está filtrando fica sempre à vista, inclusive o que está em "Mais filtros".
    function renderPedidoFiltrosAtivos() {
      const alvo = document.getElementById("pedidoGerencialFiltrosAtivos"); if (!alvo) return;
      const ativos = PEDIDO_FILTROS.map(([, id, nome]) => ({ id, nome, select: document.getElementById(id) })).filter(item => item.select?.value);
      const escondidos = ativos.filter(item => item.select.closest("#pedidoGerencialMaisFiltros")).length;
      document.getElementById("pedidoGerencialMaisTexto").textContent = `Mais filtros${escondidos ? ` (${escondidos})` : ""}`;
      alvo.hidden = !ativos.length;
      alvo.innerHTML = ativos.map(item => { const valor = item.select.selectedOptions[0]?.textContent || item.select.value; return `<button class="btn btn-outline-secondary btn-sm" type="button" data-limpar-filtro="${item.id}" aria-label="Remover filtro ${escapeHtml(item.nome)}: ${escapeHtml(valor)}">${escapeHtml(item.nome)}: ${escapeHtml(valor)} <i class="bi bi-x-lg" aria-hidden="true"></i></button>`; }).join("") + (ativos.length ? '<button class="btn btn-link btn-sm" type="button" data-limpar-filtro="todos">Limpar filtros</button>' : "");
    }

    function limparPedidoFiltro(id) {
      PEDIDO_FILTROS.filter(([, filtro]) => id === "todos" || filtro === id).forEach(([, filtro]) => setPedidoFiltro(filtro, ""));
      document.getElementById("pedidoGerencialStatus")?.focus();
      return atualizarPedidoAuditoria();
    }

    // Do número para a lista: abre a auditoria já filtrada.
    function verPedidosNaAuditoria({ status = "", erro = "" }) {
      setPedidoFiltro("pedidoGerencialStatus", status);
      setPedidoFiltro("pedidoGerencialErro", erro);
      const busca = document.getElementById("pedidoGerencialBusca"); if (busca) busca.value = "";
      setPedidoGerencialAba("pedidos");
      document.querySelector('[data-gerencial-aba="pedidos"]')?.focus();
      return atualizarPedidoAuditoria();
    }

    function setPedidoGerencialPeriodo(periodo) {
      const iso = data => `${data.getFullYear()}-${String(data.getMonth() + 1).padStart(2, "0")}-${String(data.getDate()).padStart(2, "0")}`;
      const hoje = new Date(); const antes = dias => new Date(hoje.getFullYear(), hoje.getMonth(), hoje.getDate() - dias);
      const [de, ate] = { hoje: [iso(hoje), iso(hoje)], ontem: [iso(antes(1)), iso(antes(1))], "7dias": [iso(antes(6)), iso(hoje)], mes: [iso(new Date(hoje.getFullYear(), hoje.getMonth(), 1)), iso(hoje)], tudo: ["", ""] }[periodo];
      document.getElementById("pedidoGerencialDataDe").value = de;
      document.getElementById("pedidoGerencialDataAte").value = ate;
      marcarPedidoGerencialPeriodo(periodo);
    }

    // Sem argumento desmarca todos: a pessoa escolheu as datas na mão.
    function marcarPedidoGerencialPeriodo(periodo = "") {
      document.querySelectorAll("[data-gerencial-periodo]").forEach(botao => { const ativo = botao.dataset.gerencialPeriodo === periodo; botao.classList.toggle("active", ativo); botao.setAttribute("aria-pressed", String(ativo)); });
    }

    function pedidoItensModal() {
      let modal = document.getElementById("pedidoItensModal");
      if (modal) return modal;
      modal = document.createElement("div");
      modal.className = "modal fade"; modal.id = "pedidoItensModal"; modal.tabIndex = -1;
      modal.setAttribute("aria-labelledby", "pedidoItensTitulo"); modal.setAttribute("aria-hidden", "true");
      modal.innerHTML = '<div class="modal-dialog modal-lg modal-dialog-scrollable modal-fullscreen-md-down"><div class="modal-content"><div class="modal-header"><h2 class="modal-title h6 fw-bold" id="pedidoItensTitulo">Pedido</h2><button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Fechar"></button></div><div class="modal-body" id="pedidoItensCorpo"></div></div></div>';
      document.body.appendChild(modal);
      return modal;
    }

    async function abrirPedidoItens(row) {
      const modal = pedidoItensModal();
      const titulo = document.getElementById("pedidoItensTitulo"); const corpo = document.getElementById("pedidoItensCorpo");
      titulo.textContent = `Pedido do cliente ${row.cliente || "-"}`;
      corpo.innerHTML = '<div class="text-secondary py-4 text-center" role="status">Carregando itens...</div>';
      window.bootstrap.Modal.getOrCreateInstance(modal).show();
      const chamada = pedidosUi.itensChamada = (pedidosUi.itensChamada || 0) + 1;
      try {
        const resposta = await req(`/api/admin/pedidos/gerencial/auditoria/${encodeURIComponent(row.job_id)}?ref=${encodeURIComponent(row.ref || "")}`);
        // Clicaram em outro pedido enquanto este carregava.
        if (chamada !== pedidosUi.itensChamada) return;
        const p = resposta.pedido || {};
        const dado = (rotulo, valor) => `<div class="col-6 col-md-3"><div class="small text-secondary">${escapeHtml(rotulo)}</div><div class="fw-semibold">${escapeHtml(valor || "—")}</div></div>`;
        const itens = (p.itens || []).map(item => `<tr${item.erro ? ' class="table-danger"' : ""}><td class="mono" data-rotulo="Produto">${escapeHtml(item.produto)}</td><td class="cartao-titulo">${escapeHtml(item.descricao || "—")}${item.erro ? `<div class="small fw-semibold text-danger">Recusado: ${escapeHtml(item.erro)}</div>` : ""}</td><td class="mono text-end" data-rotulo="Qtd.">${escapeHtml(formatStockNumber(item.quantidade))}</td><td class="mono text-end" data-rotulo="HL">${escapeHtml(formatPedidoHl(item.hl).replace(" HL", ""))}</td><td class="mono text-end" data-rotulo="Preço">${escapeHtml(item.preco ? `R$ ${item.preco}` : "Tabela")}</td><td class="mono text-end" data-rotulo="Total">${escapeHtml(item.preco ? formatPedidoMoney(item.total) : "—")}</td></tr>`).join("");
        const alerta = p.erro ? `<div class="alert ${p.situacao === "falhou" ? "alert-danger" : "alert-warning"} py-2 mb-3"><strong>${p.situacao === "conferir" ? "Confira no Promax antes de refazer: " : "Motivo: "}</strong>${escapeHtml(p.erro)}${p.orientacao ? `<div class="mt-1">${escapeHtml(p.orientacao)}</div>` : ""}${p.erro_promax && p.erro_promax !== p.erro ? `<details class="small mt-1"><summary>${["conexao", "login"].includes(p.erro_tipo) ? "Detalhe técnico (para o TI)" : "Mensagem do Promax"}</summary>${escapeHtml(p.erro_promax)}</details>` : ""}</div>` : "";
        corpo.innerHTML = `<div class="mb-3">${pedidoSituacaoBadge(p)}${p.bonificacao ? ' <span class="pill">Bonificação</span>' : ""}</div>${alerta}<div class="row g-2 mb-3">${dado("Pedido no Promax", p.pedido_promax)}${dado("Mapa", p.mapa)}${dado("Operação", p.operacao_nome)}${dado("Cliente", p.cliente)}${dado("Gerente", p.gerente)}${dado("RN", p.criado_por)}${dado("Condição", p.condicao)}${dado("Motivo", p.motivo)}${dado("Enviado", p.criado_em ? formatDateTime(p.criado_em) : "")}${dado("Finalizado", p.finalizado_em ? formatDateTime(p.finalizado_em) : "")}</div><div class="table-responsive"><table class="table table-sm align-middle pedido-cartoes pedido-itens-tabela mb-0"><thead><tr><th>Produto</th><th>Descrição</th><th class="text-end">Qtd.</th><th class="text-end">HL</th><th class="text-end">Preço</th><th class="text-end">Total</th></tr></thead><tbody>${itens || '<tr><td colspan="6" class="text-secondary text-center py-3">Pedido sem itens registrados.</td></tr>'}</tbody><tfoot><tr class="fw-bold"><td colspan="2">Total do pedido</td><td class="mono text-end" data-rotulo="Qtd.">${escapeHtml(formatStockNumber(p.caixas))}</td><td class="mono text-end" data-rotulo="HL">${escapeHtml(formatPedidoHl(p.hl).replace(" HL", ""))}</td><td class="cartao-vazio"></td><td class="mono text-end" data-rotulo="Total">${escapeHtml(formatPedidoMoney(p.valor))}</td></tr></tfoot></table></div>`;
      } catch (error) {
        if (chamada === pedidosUi.itensChamada) corpo.innerHTML = `<div class="alert alert-danger mb-0">${escapeHtml(error.message || "Não foi possível carregar os itens.")}</div>`;
      }
    }

    // O título já diz o motivo; embaixo vai só o que falta saber.
    function pedidoErroHtml(row) {
      if (!row.erro) return '<span class="text-secondary">—</span>';
      const mesmoTexto = String(row.erro_label || "").toLowerCase() === String(row.erro).toLowerCase();
      const detalhe = ["verba", "preco"].includes(row.erro_tipo) && (row.recusados || []).length ? row.recusados.map(item => ["Produto", item.produto, item.nome].filter(Boolean).join(" ")).join(", ") : mesmoTexto ? "" : row.erro;
      return `${row.erro_label ? `<strong class="d-block">${escapeHtml(row.erro_label)}</strong>` : ""}${escapeHtml(detalhe)}`;
    }

    const PEDIDOS_POR_PAGINA = 50;

    function renderPedidoAuditoriaTabela() {
      const table = document.getElementById("pedidoGerencialTabela"); if (!table) return;
      const payload = pedidosUi.auditPayload || {};
      const termo = (document.getElementById("pedidoGerencialBusca")?.value || "").trim().toLowerCase();
      const linhas = (pedidosUi.audit || []).map((row, indice) => ({ row, indice })).filter(({ row }) => !termo || [row.cliente, row.pedido_promax, row.criado_por, row.gerente, row.produtos].some(valor => String(valor || "").toLowerCase().includes(termo)));
      const paginas = Math.max(1, Math.ceil(linhas.length / PEDIDOS_POR_PAGINA));
      pedidosUi.auditPagina = Math.min(Math.max(1, pedidosUi.auditPagina || 1), paginas);
      const inicio = (pedidosUi.auditPagina - 1) * PEDIDOS_POR_PAGINA;
      const visiveis = linhas.slice(inicio, inicio + PEDIDOS_POR_PAGINA);
      document.getElementById("pedidoGerencialAnterior").disabled = pedidosUi.auditPagina <= 1;
      document.getElementById("pedidoGerencialProxima").disabled = pedidosUi.auditPagina >= paginas;
      document.getElementById("pedidoGerencialAuditoriaMeta").textContent = linhas.length ? `${formatStockNumber(inicio + 1)} a ${formatStockNumber(inicio + visiveis.length)} de ${formatStockNumber(linhas.length)} pedido(s)${payload.limitado ? ` · só os últimos ${formatStockNumber(payload.limite_jobs)}; filtre por data` : ""}` : "Nenhum pedido";
      table.innerHTML = visiveis.length ? visiveis.map(({ row, indice }) => `<tr data-pedido-indice="${indice}"><td>${escapeHtml(row.criado_em ? formatDateTime(row.criado_em) : "-")}</td><td>${pedidoSituacaoBadge(row)}</td><td class="pedido-erro small${row.erro ? "" : " sem-erro"}">${pedidoErroHtml(row)}</td><td class="mono" data-rotulo="Cliente">${escapeHtml(row.cliente || "-")}</td><td class="mono" data-rotulo="Pedido">${escapeHtml(row.pedido_promax || "—")}</td><td data-rotulo="Gerente">${escapeHtml(row.gerente || "-")}<div class="small text-secondary">${escapeHtml(row.operacao || row.filial || "-")}</div></td><td data-rotulo="RN">${escapeHtml(row.criado_por || "-")}</td><td data-rotulo="Motivo da digitação">${escapeHtml(row.motivo || "-")}<div class="small text-secondary">Condição ${escapeHtml(row.condicao || "Padrão")}</div></td><td class="mono text-end" data-rotulo="Caixas e total">${escapeHtml(formatStockNumber(row.caixas))}<span class="d-md-none"> cx · ${escapeHtml(formatPedidoMedida(row.valor, row.hl))}</span></td><td class="mono text-end d-none d-md-table-cell">${escapeHtml(formatPedidoMedida(row.valor, row.hl))}</td><td class="text-end"><button class="btn btn-outline-primary btn-sm" type="button" aria-label="Ver itens do pedido do cliente ${escapeHtml(row.cliente || "-")}">Ver itens</button></td></tr>`).join("") : `<tr><td colspan="11" class="text-secondary text-center py-4">Nenhum pedido encontrado ${termo ? "nesta busca" : "neste filtro"}.</td></tr>`;
    }

    function renderPedidoManagerAudit(payload) {
      pedidosUi.auditPayload = payload;
      renderPedidoMedida();
      const summary = payload.summary || {};
      const total = Number(summary.pedidos || 0);
      const decididos = Number(summary.passaram || 0) + Number(summary.falhos || 0);
      document.getElementById("pedidoGerencialPassaram").textContent = formatStockNumber(summary.passaram);
      document.getElementById("pedidoGerencialPassaramDetalhe").textContent = `${decididos ? `${Math.round(Number(summary.passaram || 0) / decididos * 100)}% dos processados · ` : ""}${formatStockNumber(total)} enviado(s)`;
      document.getElementById("pedidoGerencialFalharam").textContent = formatStockNumber(summary.falhos);
      document.getElementById("pedidoGerencialFalharamDetalhe").textContent = `${formatPedidoMoney(summary.valor_falhos)} · ${formatPedidoHl(summary.hl_falhos)}`;
      document.getElementById("pedidoGerencialCaixas").textContent = `${formatStockNumber(summary.caixas)} caixa(s)`;
      document.getElementById("pedidoGerencialValor").textContent = formatPedidoMoney(summary.valor);
      document.getElementById("pedidoGerencialHl").textContent = formatPedidoHl(summary.hl);
      const semHecto = payload.produtos_sem_hecto || [];
      document.getElementById("pedidoGerencialHlDetalhe").textContent = semHecto.length ? `${semHecto.length} produto(s) sem fator ficam fora: ${semHecto.slice(0, 5).join(", ")}${semHecto.length > 5 ? "…" : ""}` : "Quantidade × fator hecto da 01.11";
      document.getElementById("pedidoGerencialExcecoes").textContent = formatStockNumber(Number(summary.pendentes || 0) + Number(summary.conferir || 0));
      document.getElementById("pedidoGerencialExcecoesDetalhe").textContent = `${formatStockNumber(summary.pendentes || 0)} em andamento · ${formatStockNumber(summary.conferir || 0)} a conferir · ${formatStockNumber(summary.cancelados || 0)} cancelado(s)`;
      renderPedidoManagerRanking(payload.gerentes || []);
      renderPedidoManagerComparacao(summary, payload.comparacao);
      renderPedidoManagerFaltas(payload.produtos_em_falta || []);
      renderPedidoManagerBonificacoes(payload.bonificacoes || {});
      renderPedidoManagerBars("pedidoGerencialMotivosChart", payload.motivos || [], "Não há pedidos no filtro.");
      renderPedidoManagerBars("pedidoGerencialErrosChart", payload.erros || [], "Nenhuma falha no filtro.", true);
      renderPedidoManagerBars("pedidoGerencialUsuariosChart", (payload.usuarios || []).slice(0, 8), "Não há usuários no filtro.");
      renderPedidoManagerPeriodo(payload.por_dia || [], payload.rows || []);
      const filters = payload.filters || {};
      fillPedidoManagerFilter("pedidoGerencialGerente", filters.gerentes, "Todos");
      fillPedidoManagerFilter("pedidoGerencialErro", filters.erros, "Todos");
      fillPedidoManagerFilter("pedidoGerencialRn", filters.rns, "Todos");
      fillPedidoManagerFilter("pedidoGerencialCondicao", filters.condicoes, "Todas");
      pedidosUi.audit = Array.isArray(payload.rows) ? payload.rows : [];
      renderPedidoAuditoriaTabela();
      renderPedidoFiltrosAtivos();
    }

    function renderPedidoManagerConfig(config) {
      const motivos = document.getElementById("pedidoGerencialMotivosTexto");
      const motivosBonificacao = document.getElementById("pedidoGerencialMotivosBonificacaoTexto");
      const maxCaixas = document.getElementById("pedidoGerencialMaxCaixas");
      const meta = document.getElementById("pedidoGerencialConfigMeta");
      if (motivos) motivos.value = (config.motivos || []).join("\n");
      if (motivosBonificacao) motivosBonificacao.value = (config.motivos_bonificacao || []).join("\n");
      if (maxCaixas) maxCaixas.value = config.max_caixas_por_produto || "";
      const liberarTodos = document.getElementById("pedidoLiberarTodosInadimplentes");
      if (liberarTodos) liberarTodos.checked = Boolean(config.liberar_todos_inadimplentes);
      if (pedidoBloqueadosUi.dados) renderPedidoBloqueados(pedidoBloqueadosUi.dados);
      const horarioBloqueio = document.getElementById("pedidoGerencialHorarioBloqueio");
      if (horarioBloqueio && !document.getElementById("pedidoGerencialHorarioAbertura")) {
        const campo = document.createElement("div");
        campo.className = "col-12 col-lg-4";
        campo.innerHTML = '<label class="form-label small mb-1" for="pedidoGerencialHorarioAbertura">Liberar novos pedidos a partir de</label><input class="form-control mono" id="pedidoGerencialHorarioAbertura" type="time" step="60" aria-describedby="pedidoGerencialHorarioAjuda">';
        horarioBloqueio.parentElement.before(campo);
        const ajuda = document.getElementById("pedidoGerencialHorarioAjuda");
        if (ajuda) ajuda.textContent = "Vendedores podem enviar pedidos a partir da abertura e antes do bloqueio. Deixe a abertura vazia para liberar desde 00:00; deixe o bloqueio vazio para não encerrar. Quem tem a permissão de fora do horário continua podendo enviar.";
      }
      if (horarioBloqueio) horarioBloqueio.value = config.horario_bloqueio || "";
      const horarioAbertura = document.getElementById("pedidoGerencialHorarioAbertura");
      if (horarioAbertura) horarioAbertura.value = config.horario_abertura || "";
      if (meta) meta.textContent = config.updated_at ? `Atualizado por ${config.updated_by || "admin"} em ${formatDateTime(config.updated_at)}` : "Regra padrão";
      renderPedidoMotivoFiltro(config);
      pedidosUi.productLimits = Array.isArray(config.limites_por_produto) ? config.limites_por_produto.map(item => ({ ...item })) : [];
      renderPedidoProductLimits();
    }

    function renderPedidoMotivoFiltro(config) {
      const motivoFilter = document.getElementById("pedidoGerencialMotivo");
      if (motivoFilter && config) {
        const current = motivoFilter.value;
        motivoFilter.innerHTML = `<option value="">Todos</option>${[...new Set([...(config.motivos || []), ...(config.motivos_bonificacao || [])])].map(motivo => `<option value="${escapeHtml(motivo)}">${escapeHtml(motivo)}</option>`).join("")}`;
        if ([...motivoFilter.options].some(option => option.value === current)) motivoFilter.value = current;
      }
    }

    function renderPedidoProductLimits() {
      const table = document.getElementById("pedidoGerencialLimitesTabela");
      if (!table) return;
      table.innerHTML = pedidosUi.productLimits.length ? pedidosUi.productLimits.map((item, index) => `<tr><td class="mono" data-rotulo="Produto">${escapeHtml(item.produto)}</td><td class="cartao-titulo">${escapeHtml(item.descricao || "-")}</td><td class="text-end mono" data-rotulo="Máx. caixas">${escapeHtml(formatStockNumber(item.limite))}</td><td class="text-end"><button class="btn btn-outline-danger btn-sm pedido-gerencial-limit-remove" data-index="${index}" type="button"><i class="bi bi-trash"></i><span class="visually-hidden">Remover</span></button></td></tr>`).join("") : '<tr><td colspan="4" class="text-secondary text-center py-3">Nenhum limite específico configurado.</td></tr>';
      table.querySelectorAll(".pedido-gerencial-limit-remove").forEach(button => button.addEventListener("click", () => { pedidosUi.productLimits.splice(Number(button.dataset.index), 1); renderPedidoProductLimits(); }));
    }

    function renderPedidoProductSearch(rows) {
      const wrap = document.getElementById("pedidoGerencialProdutoResultadosWrap"); const body = document.getElementById("pedidoGerencialProdutoResultados");
      if (!wrap || !body) return;
      wrap.hidden = false;
      body.innerHTML = rows.length ? rows.map((item, index) => `<button class="pedido-client-result pedido-gerencial-product-select" data-index="${index}" type="button"><span class="nb mono">${escapeHtml(item.produto)}</span><span><strong>${escapeHtml(item.descricao || "-")}</strong><span class="meta">Selecionar para aplicar um limite específico</span></span><i class="bi bi-plus-circle go"></i></button>`).join("") : '<div class="text-secondary small py-2">Nenhum produto encontrado na grade desta revenda.</div>';
      body.querySelectorAll(".pedido-gerencial-product-select").forEach(button => button.addEventListener("click", () => { const product = rows[Number(button.dataset.index)]; pedidosUi.selectedLimitProduct = product; const input = document.getElementById("pedidoGerencialProdutoBusca"); if (input) input.value = `${product.produto} · ${product.descricao}`; wrap.hidden = true; document.getElementById("pedidoGerencialProdutoAdicionarBtn").disabled = false; document.getElementById("pedidoGerencialProdutoLimite")?.focus(); }));
    }

    async function searchPedidoLimitProduct() {
      const filial = document.getElementById("pedidoGerencialProdutoFilial")?.value || ""; const busca = document.getElementById("pedidoGerencialProdutoBusca")?.value.trim() || "";
      pedidosUi.selectedLimitProduct = null; document.getElementById("pedidoGerencialProdutoAdicionarBtn").disabled = true;
      if (!filial || busca.length < 2) { document.getElementById("pedidoGerencialProdutoResultadosWrap").hidden = true; return; }
      try { const response = await req(`/api/admin/pedidos/gerencial/produtos?filial=${encodeURIComponent(filial)}&busca=${encodeURIComponent(busca)}`); renderPedidoProductSearch(response.items || []); } catch (error) { document.getElementById("pedidoGerencialConfigStatus").textContent = error.message || "Não foi possível consultar produtos."; }
    }

    function addPedidoProductLimit() {
      const product = pedidosUi.selectedLimitProduct; const limit = Number(document.getElementById("pedidoGerencialProdutoLimite")?.value || 0);
      if (!product || !Number.isInteger(limit) || limit < 1) { document.getElementById("pedidoGerencialConfigStatus").textContent = "Selecione um produto e informe um limite válido."; return; }
      const existing = pedidosUi.productLimits.findIndex(item => String(item.produto) === String(product.produto));
      const row = { produto: String(product.produto), descricao: String(product.descricao || ""), limite: limit };
      if (existing >= 0) pedidosUi.productLimits[existing] = row; else pedidosUi.productLimits.push(row);
      pedidosUi.productLimits.sort((a, b) => String(a.descricao || a.produto).localeCompare(String(b.descricao || b.produto), "pt-BR"));
      pedidosUi.selectedLimitProduct = null; document.getElementById("pedidoGerencialProdutoBusca").value = ""; document.getElementById("pedidoGerencialProdutoLimite").value = ""; document.getElementById("pedidoGerencialProdutoAdicionarBtn").disabled = true; renderPedidoProductLimits();
    }

    async function syncPedidoManagerConfig() {
      const response = await req("/api/admin/pedidos/gerencial/config");
      pedidosUi.config = response;
      renderPedidoMotivos(response);
      renderPedidoBloqueio(response);
      renderPedidoManagerConfig(response);
      return response;
    }

    async function syncPedidoManagerAudit() {
      const query = new URLSearchParams();
      const controls = [["data_de", "pedidoGerencialDataDe"], ["data_ate", "pedidoGerencialDataAte"], ...PEDIDO_FILTROS];
      const filiais = aplicarPedidoGrupo();
      controls.filter(([key]) => key !== "grupo" && key !== "filial").forEach(([key, id]) => { const value = document.getElementById(id)?.value || ""; if (value) query.set(key, value); });
      if (filiais) query.set("filial", filiais);
      const aviso = document.getElementById("pedidoGerencialAtualizado");
      const chamada = pedidosUi.auditChamada = (pedidosUi.auditChamada || 0) + 1;
      if (aviso) aviso.textContent = "Atualizando...";
      try {
        const response = await req(`/api/admin/pedidos/gerencial/auditoria?${query.toString()}`);
        // Trocaram o filtro enquanto esta resposta vinha.
        if (chamada !== pedidosUi.auditChamada) return response;
        pedidosUi.auditPagina = 1;
        renderPedidoManagerAudit(response);
        if (aviso) aviso.textContent = `${formatStockNumber(response.summary?.pedidos)} pedido(s) · atualizado às ${new Date().toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" })}`;
        return response;
      } catch (error) {
        if (chamada === pedidosUi.auditChamada && aviso) aviso.textContent = `Não foi possível atualizar: ${error.message || "tente de novo"}`;
        throw error;
      }
    }

    // Para os filtros: o erro já aparece no aviso ao lado de Atualizar.
    async function atualizarPedidoAuditoria() {
      try { await syncPedidoManagerAudit(); } catch (error) { /* mostrado no aviso */ }
    }

    async function syncPedidoManager({ silent = false } = {}) {
      const status = document.getElementById("pedidoGerencialConfigStatus");
      if (!silent && status) status.textContent = "Atualizando regras e auditoria...";
      try {
        // Os bloqueados têm o próprio aviso de erro; uma falha lá não derruba o resto do gerencial.
        const painel = state.panel || {};
        if (!painel.canPedidosRegras) renderPedidoMotivoFiltro(pedidosUi.config);
        await Promise.all([painel.canPedidosRegras && syncPedidoManagerConfig(), painel.canPedidosGerencial && syncPedidoManagerAudit(), painel.canPedidosLiberar && syncPedidoBloqueados({ silent: true })]);
        if (status) status.textContent = "Dados atualizados.";
        return true;
      } catch (error) {
        if (status) status.textContent = error.message || "Não foi possível carregar o gerencial.";
        return false;
      }
    }

    function exportPedidoManagerAudit() {
      const rows = (pedidosUi.audit || []).map(row => ({ ...row, tipo: row.bonificacao ? "Bonificação" : "Venda" }));
      if (!rows.length) { document.getElementById("pedidoGerencialAtualizado").textContent = "Não há pedidos no filtro para exportar."; return; }
      const columns = [["criado_em", "Criado em"], ["situacao_label", "Resultado"], ["erro_label", "Tipo do erro"], ["erro", "Motivo do erro"], ["erro_promax", "Mensagem do Promax"], ["filial", "Filial"], ["operacao", "Operação"], ["cliente", "NB"], ["pedido_promax", "Pedido Promax"], ["vendedor", "GV"], ["gerente", "Gerente"], ["criado_por", "RN"], ["condicao", "Condição"], ["motivo", "Motivo"], ["tipo", "Tipo"], ["caixas", "Caixas"], ["valor", "Valor informado"], ["hl", "Hectolitros"], ["produtos", "Produtos"]];
      const escapeCsv = value => `"${String(value ?? "").replaceAll('"', '""')}"`;
      const csv = "\uFEFF" + [columns.map(([, label]) => escapeCsv(label)).join(";"), ...rows.map(row => columns.map(([key]) => escapeCsv(row[key])).join(";"))].join("\r\n");
      const link = document.createElement("a"); link.href = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" })); link.download = `auditoria-pedidos-${new Date().toISOString().slice(0, 10)}.csv`; link.click(); URL.revokeObjectURL(link.href);
    }

    async function salvarPedidoManagerConfig() {
      const status = document.getElementById("pedidoGerencialConfigStatus");
      const motivos = (document.getElementById("pedidoGerencialMotivosTexto")?.value || "").split(/\r?\n/).map(value => value.trim()).filter(Boolean);
      const motivos_bonificacao = (document.getElementById("pedidoGerencialMotivosBonificacaoTexto")?.value || "").split(/\r?\n/).map(value => value.trim()).filter(Boolean);
      const max_caixas_por_produto = Number(document.getElementById("pedidoGerencialMaxCaixas")?.value || 0);
      const horario_bloqueio = (document.getElementById("pedidoGerencialHorarioBloqueio")?.value || "").slice(0, 5);
      const liberar_todos_inadimplentes = Boolean(document.getElementById("pedidoLiberarTodosInadimplentes")?.checked);
      const horario_abertura = (document.getElementById("pedidoGerencialHorarioAbertura")?.value || "").slice(0, 5);
      if (horario_abertura && horario_bloqueio && horario_abertura >= horario_bloqueio) { if (status) status.textContent = "A abertura deve ser anterior ao bloqueio."; return; }
      if (horario_bloqueio === "00:00") { if (status) status.textContent = "Use um horário depois de 00:00, ou deixe vazio para não bloquear."; return; }
      if (!motivos.length || !motivos_bonificacao.length || !Number.isInteger(max_caixas_por_produto) || max_caixas_por_produto < 1) { if (status) status.textContent = "Informe ao menos um motivo de venda, um de bonificação e um limite válido."; return; }
      if (!await askConfirmation("Salvar as regras da digitação? Elas passarão a valer para os próximos pedidos.")) return;
      if (status) status.textContent = "Salvando regras...";
      try {
        const response = await req("/api/admin/pedidos/gerencial/config", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ motivos, motivos_bonificacao, max_caixas_por_produto, limites_por_produto: pedidosUi.productLimits, horario_abertura, horario_bloqueio, liberar_todos_inadimplentes }) });
        pedidosUi.config = response; renderPedidoMotivos(response); renderPedidoBloqueio(response); renderPedidoManagerConfig(response);
        if (status) status.textContent = "Regras salvas e aplicadas aos próximos pedidos.";
      } catch (error) { if (status) status.textContent = error.message || "Não foi possível salvar as regras."; }
    }

    function setPedidoSubtab(tab) {
      const isManager = tab === "gerencial" && pedidoAbasGerenciais().length > 0;
      document.getElementById("pedidoDigitacaoWorkspace").hidden = isManager;
      document.getElementById("pedidoGerencialPane").hidden = !isManager;
      document.querySelectorAll(".pedido-subtab").forEach(button => { const active = button.dataset.pedidoSubtab === (isManager ? "gerencial" : "digitacao"); button.classList.toggle("is-active", active); if (active) button.setAttribute("aria-current", "page"); else button.removeAttribute("aria-current"); });
      if (isManager) aplicarPermissoesGerencial();
      if (isManager && !pedidosUi.gerencialAberto) {
        // Abre no dia de hoje; depois respeita o período que a pessoa escolheu.
        pedidosUi.gerencialAberto = true;
        setPedidoGerencialPeriodo("hoje");
      }
      if (isManager) syncPedidoManager();
    }

    function pedidoPodeDigitar() {
      return Boolean(pedidosUi.client && pedidosUi.client.pedido_liberado && !pedidosUi.loadingClient && !pedidosUi.bloqueadoPorHorario);
    }

    function syncPedidoControls() {
      const liberado = pedidoPodeDigitar();
      document.getElementById("pedidoEnviarBtn")?.toggleAttribute("disabled", !liberado);
      document.getElementById("pedidoAdicionarItemBtn")?.toggleAttribute("disabled", !liberado);
      document.querySelectorAll(".pedido-item-produto, .pedido-item-qtd, .pedido-item-preco, .pedido-item-tabela, .pedido-item-remove, #pedidoCondicao, #pedidoMotivo").forEach(element => {
        element.toggleAttribute("disabled", !liberado || (element.classList.contains("pedido-item-remove") && pedidosUi.items.length === 1));
      });
    }

    // 600 retornável: digitado em dúzias, só sai em caixa fechada (2 dúzias). Mesma regra do servidor
    // (services/pedido_caixa_fechada.py); o servidor confere de novo no envio.
    const PEDIDO_DUZIAS_POR_CAIXA = 2;
    function pedidoTextoBusca(valor) {
      return String(valor || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toUpperCase().replace(/\s+/g, " ").trim();
    }
    // Só pela descrição: o litrão também vem em DZ na grade, mas a caixa dele é de 1 dúzia.
    function pedidoCaixaFechada(item) {
      const texto = pedidoTextoBusca(item.descricao);
      return /\b600\s*(ML|M\b|\b)/.test(texto) && !/ONE\s*WAY|\bPET\b|\bLATA\b|\bLT\b|C\/\s*\d+|\bCAIXA\b|\bCX\b/.test(texto);
    }

    function pedidoDivisorPreco(item) {
      return pedidoCaixaFechada(item) ? PEDIDO_DUZIAS_POR_CAIXA : 1;
    }

    function pedidoTabelasPreco(item, index, disabled) {
      if (!item.produto) return "";
      const precos = item.precos_referencia || {};
      const unidade = pedidoTextoBusca(item.unidade);
      // A DPrecos traz preço por caixa; o 600 retornável é digitado em dúzias.
      const divisor = pedidoDivisorPreco(item);
      const porUnidade = divisor === 1 && /^(UN|UND|UNID|UNIDADE)$/.test(unidade);
      const options = [["asr", "ASR"], ["sub", "SUB"], ["frio", "Frio"]].map(([key, label]) => {
        const value = Number(precos[key]);
        if (!Number.isFinite(value) || value <= 0) return `<option disabled>${label} · indisponível</option>`;
        const amount = porUnidade ? value : value / divisor;
        const formatted = amount.toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
        return `<option value="${key}" ${item.tabela_preco === key ? "selected" : ""} ${porUnidade ? "disabled" : ""}>${label} · ${escapeHtml(formatted)}${porUnidade ? " / caixa" : ""}</option>`;
      }).join("");
      const aviso = porUnidade ? '<div class="form-text pedido-tabela-aviso">Referências por caixa; informe o preço unitário.</div>' : '';
      return `<label class="visually-hidden" for="pedidoTabela${index}">Tabela de preço do item ${index + 1}</label><select id="pedidoTabela${index}" class="form-select form-select-sm pedido-item-tabela mb-1" data-index="${index}" ${disabled}><option value="livre">Preço livre</option>${options}</select>${aviso}`;
    }

    function atualizarTotalPedido() {
      const alvo = document.getElementById("pedidoTotalProdutos");
      if (!alvo) return;
      if (pedidoBonificacao()) { alvo.textContent = "Conforme tabela do Promax"; return; }
      let centavos = 0;
      let incompleto = false;
      for (const item of pedidosUi.items) {
        if (!item.produto) continue;
        let preco = String(item.preco || "").trim().replace(/\s|R\$/g, "");
        if (preco.includes(",") && preco.includes(".")) preco = preco.lastIndexOf(",") > preco.lastIndexOf(".") ? preco.replace(/\./g, "").replace(",", ".") : preco.replace(/,/g, "");
        else preco = preco.replace(",", ".");
        const valor = Number(preco), quantidade = Number(item.quantidade);
        if (!preco || !Number.isFinite(valor) || valor <= 0 || !Number.isInteger(quantidade) || quantidade < 1) { incompleto = true; continue; }
        centavos += Math.round(valor * 100) * quantidade;
      }
      alvo.textContent = `${formatPedidoMoney(centavos / 100)}${incompleto ? " · parcial" : ""}`;
    }

    function renderPedidoItens(focusProductIndex = null) {
      const body = document.getElementById("pedidoItensBody");
      if (!body) return;
      if (!pedidosUi.items.length) pedidosUi.items.push({ produto: "", quantidade: 1 });
      const disabled = pedidoPodeDigitar() ? "" : "disabled";
      body.innerHTML = pedidosUi.items.map((item, index) => {
        const stock = item.saldo_disponivel === undefined || item.saldo_disponivel === null ? "" : `<span class="${Number(item.saldo_disponivel) > 0 ? "pedido-stock-available" : "pedido-stock-empty"}">Disponível: ${escapeHtml(formatStockNumber(item.saldo_disponivel))}</span>`;
        const caixa = Boolean(item.produto) && pedidoCaixaFechada(item);
        const aviso = caixa ? `<div class="pedido-caixa-aviso" id="pedidoCaixaAviso${index}"><i class="bi bi-box-seam me-1" aria-hidden="true"></i>Só caixa fechada: digite dúzias em número par (1 caixa = ${PEDIDO_DUZIAS_POR_CAIXA} dz).</div>` : "";
        const selected = item.produto ? `<div class="pedido-product-selected"><strong class="mono">${escapeHtml(item.produto)}</strong>${item.descricao ? ` · ${escapeHtml(item.descricao)}` : ""}${stock ? ` · ${stock}` : ""}</div>${aviso}` : "";
        const suggestions = Array.isArray(item.suggestions) && item.suggestions.length ? `<div class="pedido-product-suggestions" role="listbox" aria-label="Produtos encontrados">${item.suggestions.map((product, productIndex) => `<button class="pedido-product-option" data-index="${index}" data-product-index="${productIndex}" type="button" role="option"><span class="code mono">${escapeHtml(product.codigo_produto)}</span><span class="name">${escapeHtml(product.descricao_produto)}</span><span class="stock">${escapeHtml(formatStockNumber(product.saldo_disponivel))}</span></button>`).join("")}</div>` : "";
        const max = item.saldo_disponivel !== undefined && Number(item.saldo_disponivel) >= 0 ? `max="${Math.floor(Number(item.saldo_disponivel))}"` : "max=\"99999\"";
        return `<tr><td class="pedido-product-cell"><label class="d-md-none small text-secondary">Produto na grade</label><input class="form-control form-control-sm pedido-item-produto" aria-label="Produto do item ${index + 1}" data-index="${index}" value="${escapeHtml(item.busca || item.produto || "")}" autocomplete="off" placeholder="Nome (3 letras) ou código" ${disabled}>${selected}${suggestions}</td><td><label class="d-md-none small text-secondary">Quantidade</label><input class="form-control form-control-sm mono pedido-item-qtd" aria-label="Quantidade do item ${index + 1}" data-index="${index}" value="${escapeHtml(String(item.quantidade || 1))}" inputmode="numeric" type="number" ${caixa ? `min="${PEDIDO_DUZIAS_POR_CAIXA}" step="${PEDIDO_DUZIAS_POR_CAIXA}" aria-describedby="pedidoCaixaAviso${index}"` : 'min="1"'} ${max} ${disabled}></td><td class="pedido-col-preco"><label class="d-md-none small text-secondary">Preço unitário</label>${pedidoTabelasPreco(item, index, disabled)}<div class="input-group input-group-sm"><span class="input-group-text">R$</span><input class="form-control mono pedido-item-preco" aria-label="Preço unitário do item ${index + 1}" data-index="${index}" value="${escapeHtml(String(item.preco || ""))}" inputmode="decimal" placeholder="0,00" ${disabled}></div></td><td class="text-end"><button class="btn btn-outline-danger btn-sm pedido-item-remove" data-index="${index}" type="button" ${disabled || pedidosUi.items.length === 1 ? "disabled" : ""} aria-label="Remover item ${index + 1}"><i class="bi bi-trash"></i></button></td></tr>`;
      }).join("");
      body.querySelectorAll(".pedido-item-produto").forEach(input => input.addEventListener("input", event => pesquisarProdutoPedido(Number(event.target.dataset.index), event.target.value, event.target)));
      body.querySelectorAll(".pedido-item-qtd").forEach(input => input.addEventListener("input", event => { pedidosUi.items[Number(event.target.dataset.index)].quantidade = Number(event.target.value || 0); atualizarTotalPedido(); }));
      body.querySelectorAll(".pedido-item-preco").forEach(input => input.addEventListener("input", event => {
        const index = Number(event.target.dataset.index);
        pedidosUi.items[index].preco = event.target.value;
        pedidosUi.items[index].tabela_preco = "livre";
        const select = body.querySelector(`.pedido-item-tabela[data-index="${index}"]`);
        if (select) select.value = "livre";
        atualizarTotalPedido();
      }));
      body.querySelectorAll(".pedido-item-tabela").forEach(select => select.addEventListener("change", event => {
        const index = Number(event.target.dataset.index);
        const item = pedidosUi.items[index];
        const key = event.target.value;
        item.tabela_preco = key;
        if (key === "livre") return;
        const divisor = pedidoDivisorPreco(item);
        const value = Number(item.precos_referencia?.[key]) / divisor;
        if (!Number.isFinite(value) || value <= 0) return;
        item.preco = value.toFixed(2).replace(".", ",");
        const input = body.querySelector(`.pedido-item-preco[data-index="${index}"]`);
        if (input) input.value = item.preco;
        atualizarTotalPedido();
      }));
      body.querySelectorAll(".pedido-item-remove").forEach(button => button.addEventListener("click", () => { pedidosUi.items.splice(Number(button.dataset.index), 1); renderPedidoItens(); }));
      body.querySelectorAll(".pedido-product-option").forEach(button => button.addEventListener("click", () => {
        const item = pedidosUi.items[Number(button.dataset.index)];
        const product = (item.suggestions || [])[Number(button.dataset.productIndex)];
        if (!product) return;
        item.produto = String(product.codigo_produto || "");
        item.descricao = String(product.descricao_produto || "");
        item.unidade = String(product.unidade_medida || "");
        item.saldo_disponivel = Number(product.saldo_disponivel || 0);
        item.precos_referencia = product.precos_referencia || null;
        item.tabela_preco = "livre";
        item.preco = "";
        item.busca = `${item.produto} · ${item.descricao}`;
        item.suggestions = [];
        if (Number(item.quantidade || 1) > item.saldo_disponivel) item.quantidade = Math.max(1, Math.floor(item.saldo_disponivel));
        // Caixa fechada: arredonda para cima até a caixa inteira (2 dúzias).
        if (pedidoCaixaFechada(item) && Number(item.quantidade || 0) % PEDIDO_DUZIAS_POR_CAIXA) item.quantidade = Number(item.quantidade || 0) + 1;
        renderPedidoItens();
      }));
      syncPedidoControls();
      atualizarTotalPedido();
      if (Number.isInteger(focusProductIndex)) {
        const input = body.querySelector(`.pedido-item-produto[data-index="${focusProductIndex}"]`);
        if (input && !input.disabled) {
          input.focus();
          input.setSelectionRange(input.value.length, input.value.length);
        }
      }
    }

    async function pesquisarProdutoPedido(index, value, inputElement = null) {
      const item = pedidosUi.items[index];
      if (!item) return;
      item.busca = String(value || "");
      item.produto = "";
      item.descricao = "";
      item.unidade = "";
      item.saldo_disponivel = undefined;
      item.precos_referencia = null;
      item.tabela_preco = "livre";
      item.preco = "";
      const priceCell = inputElement?.closest("tr")?.querySelector(".pedido-col-preco");
      priceCell?.querySelector(".pedido-item-tabela")?.remove();
      priceCell?.querySelector(".pedido-tabela-aviso")?.remove();
      const priceInput = priceCell?.querySelector(".pedido-item-preco");
      if (priceInput) priceInput.value = "";
      atualizarTotalPedido();
      item.suggestions = [];
      const rowCell = inputElement?.closest(".pedido-product-cell");
      rowCell?.querySelector(".pedido-product-suggestions")?.remove();
      rowCell?.querySelector(".pedido-product-selected")?.remove();
      const filial = document.getElementById("pedidoFilial")?.value || "";
      const busca = item.busca.trim();
      clearTimeout(pedidosUi.stockTimers[index]);
      const minChars = /^\d+$/.test(busca) ? 2 : 3;
      if (!filial || busca.length < minChars) return;
      pedidosUi.stockTimers[index] = setTimeout(async () => {
        try {
          const result = await req(`/api/admin/pedidos/estoque?filial=${encodeURIComponent(filial)}&busca=${encodeURIComponent(busca)}`);
          if (!result.ready) throw new Error("A grade desta filial ainda não foi atualizada.");
          if (pedidosUi.items[index] !== item || item.busca.trim() !== busca || (document.getElementById("pedidoFilial")?.value || "") !== filial) return;
          item.suggestions = result.items || [];
          renderPedidoItens(index);
        } catch (error) {
          pedidosSetStatus(error.message || "Não foi possível consultar a grade.", "err");
        }
      }, 650);
    }

    function renderPedidoClientResults(rows) {
      const wrap = document.getElementById("pedidoClienteResultadosWrap");
      const body = document.getElementById("pedidoClienteResultados");
      if (!wrap || !body) return;
      wrap.hidden = false;
      if (!rows.length) { body.innerHTML = '<div class="text-center text-secondary py-3">Nenhum cliente encontrado na sua carteira.</div>'; return; }
      body.innerHTML = rows.map((item, index) => `<button class="pedido-client-result pedido-client-select" data-index="${index}" type="button"><span class="nb mono">${escapeHtml(item.cliente)}</span><span><strong>${escapeHtml(item.nome || item.razao_social || "-")}</strong><span class="meta">${escapeHtml(item.cidade || "Sem cidade")} · Setor ${escapeHtml(item.vendedor || "-")}</span></span><i class="bi bi-chevron-right go" aria-hidden="true"></i></button>`).join("");
      body.querySelectorAll(".pedido-client-select").forEach(button => button.addEventListener("click", () => selectPedidoClient(rows[Number(button.dataset.index)])));
    }

    function dataBrPedidoLiberacao(valor) {
      const partes = String(valor || "").split("-");
      return partes.length === 3 ? `${partes[2]}/${partes[1]}/${partes[0]}` : "-";
    }

    function renderPedidoClientDetails(client) {
      const selected = document.getElementById("pedidoClienteSelecionado");
      if (!selected) return;
      const inad = client.inadimplencia || {};
      // Cliente com título em aberto pode ter sido liberado pelo administrador (gerencial).
      const liberacao = inad.bloqueado && inad.liberacao ? inad.liberacao : null;
      const liberacaoGeral = Boolean(inad.bloqueado && inad.liberacao_geral);
      const blocked = Boolean(inad.bloqueado) && !liberacao && !liberacaoGeral;
      const facts = [
        ["NB", client.cliente], ["Filial", client.filial], ["Cidade", client.cidade || "-"], ["Setor", client.vendedor || "-"],
        ["Telefone", client.telefone || "-"], ["Visita", diasVisitaTexto(client.dia_visita) || "-"], ["Condição", client.cond_pagto || "Não informada"], ["Status", client.status || "-"],
        ["Limite crédito", client.limite_credito || "-"], ["Valor em aberto", client.total_pendente || "-"], ["Comodatos", client.comodatos_pendentes || "0"], ["Atualizado em", client.atualizado_em || "-"]
      ];
      const titles = Array.isArray(inad.titulos) ? inad.titulos.slice(0, 5) : [];
      selected.className = "pedido-client-card";
      selected.dataset.state = blocked ? "blocked" : "ready";
      selected.innerHTML = `<div class="pedido-client-head"><div class="pedido-client-title"><h3>${escapeHtml(client.nome || client.razao_social || "Cliente")}</h3><p>${escapeHtml(client.razao_social || "")}</p></div><span class="pedido-eligibility ${blocked ? "blocked" : "ready"}"><i class="bi ${blocked ? "bi-slash-circle" : "bi-check2-circle"}"></i>${blocked ? "Bloqueado · títulos em aberto" : liberacaoGeral ? "Liberado pela regra geral" : liberacao ? "Liberado pelo administrador" : "Liberado para digitação"}</span></div><div class="pedido-client-facts">${facts.map(([label, value]) => `<div class="pedido-client-fact"><span class="label">${escapeHtml(label)}</span><span class="value">${escapeHtml(String(value))}</span></div>`).join("")}</div>${blocked ? `<div class="pedido-block-reason"><i class="bi bi-shield-exclamation me-1"></i>Este cliente tem ${escapeHtml(String(inad.quantidade_titulos || titles.length))} título(s) em aberto. A digitação está bloqueada.<ul>${titles.map(title => `<li>NF ${escapeHtml(title.nota_fiscal || "-")} · vence ${escapeHtml(title.vencimento || "-")} · ${escapeHtml(title.valor_pendente || "-")}${title.dias ? ` · ${escapeHtml(title.dias)}` : ""}</li>`).join("")}</ul></div>` : ""}${liberacaoGeral ? `<div class="pedido-liberacao-aviso"><i class="bi bi-unlock me-1" aria-hidden="true"></i>Cliente com títulos em aberto liberado pela regra geral de pedidos.</div>` : ""}${liberacao && !liberacaoGeral ? `<div class="pedido-liberacao-aviso"><i class="bi bi-unlock me-1" aria-hidden="true"></i>Tem ${escapeHtml(String(inad.quantidade_titulos || titles.length))} título(s) em aberto, mas foi liberado por ${escapeHtml(liberacao.liberado_por || "administrador")} até ${escapeHtml(dataBrPedidoLiberacao(liberacao.valida_ate))}. Motivo: ${escapeHtml(liberacao.motivo || "-")}</div>` : ""}`;
    }

    function clearPedidoClient(message = "Selecione um cliente para ver o cadastro e os títulos em aberto.") {
      pedidosUi.client = null;
      pedidosUi.loadingClient = false;
      pedidosUi.conditions = [];
      setPedidoTitle();
      renderPedidoConditions();
      const selected = document.getElementById("pedidoClienteSelecionado");
      if (selected) { selected.className = "alert alert-info mb-0"; selected.dataset.state = ""; selected.innerHTML = `<i class="bi bi-person-vcard me-2"></i>${escapeHtml(message)}`; }
      renderPedidoItens();
      pedidosSetStatus("Escolha um cliente elegível para liberar a digitação.");
    }

    function renderPedidoConditions({ message = "Condições liberadas para este cliente." } = {}) {
      const select = document.getElementById("pedidoCondicao");
      const hint = document.getElementById("pedidoCondicaoHint");
      if (!select) return;
      const previous = select.value;
      const defaultLabel = pedidosUi.client?.cond_pagto ? `Padrão atual do cliente (${pedidosUi.client.cond_pagto})` : "Padrão atual do cliente";
      const options = [`<option value="">${escapeHtml(defaultLabel)}</option>`];
      const clientCondition = String(pedidosUi.client?.cond_pagto || "").trim();
      const listedConditions = pedidosUi.conditions.some(item => String(item?.codigo || "").trim() === "2")
        ? pedidosUi.conditions
        : [{ codigo: "2", descricao: "Dinheiro" }, ...pedidosUi.conditions];
      listedConditions.forEach(item => {
        const code = String(item.codigo || "").trim();
        if (!code) return;
        const label = code === clientCondition ? `${code} · Condição atual` : `${code}${item.descricao ? ` · ${item.descricao}` : ""}`;
        options.push(`<option value="${escapeHtml(code)}">${escapeHtml(label)}</option>`);
      });
      select.innerHTML = options.join("");
      if (pedidosUi.conditions.some(item => String(item.codigo) === previous)) select.value = previous;
      if (hint) hint.textContent = message;
    }

    async function loadPedidoConditions(filial, cliente) {
      // Dinheiro é uma condição liberada operacionalmente e fica visível
      // desde o carregamento, inclusive se o catálogo Promax falhar.
      pedidosUi.conditions = [{ codigo: "2", descricao: "Dinheiro" }];
      renderPedidoConditions({ message: "Carregando as demais condições liberadas..." });
      try {
        const response = await req(`/api/admin/pedidos/condicoes?filial=${encodeURIComponent(filial)}&cliente=${encodeURIComponent(cliente)}`);
        const conditions = Array.isArray(response.condicoes) ? response.condicoes : [];
        pedidosUi.conditions = conditions.some(item => String(item?.codigo || "").trim() === "2")
          ? conditions
          : [{ codigo: "2", descricao: "Dinheiro" }, ...conditions];
        const when = response.atualizado_em ? ` Atualizada em ${formatDateTime(response.atualizado_em)}.` : "";
        renderPedidoConditions({ message: `${response.mensagem || "Mantenha a condição padrão do cliente."}${when}` });
      } catch (error) {
        renderPedidoConditions({ message: "Não foi possível carregar as condições permitidas agora. Mantenha a condição padrão do cliente." });
      }
    }

    // Filiais da carteira do usuário (setores, GVs ou operações), vindas de /pedidos/config.
    function configurePedidoFiliais() {
      const select = document.getElementById("pedidoFilial");
      const filiais = pedidosUi.config?.filiais;
      if (!select || !Array.isArray(filiais)) return;
      const atual = select.value;
      const opcoes = filiais.map(item => `<option value="${escapeHtml(item.codigo)}">${escapeHtml(item.nome)}</option>`).join("");
      select.innerHTML = filiais.length === 1 ? opcoes : `<option value="">${filiais.length ? "Selecione" : "Nenhuma filial na sua carteira"}</option>${opcoes}`;
      const codigos = filiais.map(item => item.codigo);
      if (codigos.includes(atual)) {
        select.value = atual;
      } else if (codigos.length === 1) {
        select.value = codigos[0];
        clearPedidoClient("Filial definida pela sua carteira. Pesquise o cliente.");
      } else if (atual) {
        clearPedidoClient("Selecione uma filial da sua carteira.");
      }
    }

    async function selectPedidoClient(client) {
      const wrap = document.getElementById("pedidoClienteResultadosWrap"); if (wrap) wrap.hidden = true;
      pedidosUi.client = null;
      pedidosUi.loadingClient = true;
      renderPedidoItens();
      pedidosSetStatus("Consultando o cliente...");
      const selected = document.getElementById("pedidoClienteSelecionado");
      if (selected) { selected.className = "alert alert-info mb-0"; selected.innerHTML = '<span class="spinner-border spinner-border-sm me-2" aria-hidden="true"></span>Consultando o cliente...'; }
      try {
        const response = await req(`/api/admin/pedidos/clientes/${encodeURIComponent(client.filial)}/${encodeURIComponent(client.cliente)}`);
        pedidosUi.client = response.cliente || null;
        pedidosUi.loadingClient = false;
        if (!pedidosUi.client) throw new Error("Cliente não encontrado.");
        setPedidoTitle(pedidosUi.client);
        renderPedidoClientDetails(pedidosUi.client);
        await loadPedidoConditions(pedidosUi.client.filial, pedidosUi.client.cliente);
        renderPedidoItens();
        pedidosSetStatus(pedidosUi.client.pedido_liberado ? "Cliente liberado. Informe os itens e envie o pedido." : "Cliente bloqueado pelo relatório de inadimplência 12.06.01. A digitação não é permitida.", pedidosUi.client.pedido_liberado ? "ok" : "err");
      } catch (error) {
        clearPedidoClient(error.message || "Não foi possível consultar o cliente.");
        pedidosSetStatus(error.message || "Não foi possível consultar o cliente.", "err");
      }
    }

    async function buscarPedidoCliente() {
      const filial = document.getElementById("pedidoFilial")?.value || "";
      const busca = document.getElementById("pedidoClienteBusca")?.value.trim() || "";
      if (busca.length < 2) { pedidosSetStatus("Informe ao menos 2 caracteres para buscar o cliente.", "err"); return; }
      if (/^\d+$/.test(busca) && !filial) { pedidosSetStatus("Selecione a filial ao buscar pelo NB.", "err"); return; }
      pedidosSetStatus("Buscando clientes autorizados...");
      try {
        const response = await req(`/api/admin/pedidos/clientes?busca=${encodeURIComponent(busca)}${filial ? `&filial=${encodeURIComponent(filial)}` : ""}`);
        const scope = document.getElementById("pedidosScopeLabel");
        if (scope) scope.textContent = response.seller_scopes && response.seller_scopes.length ? `Carteira: ${response.seller_scopes.join(", ")}` : "Acesso administrativo";
        renderPedidoClientResults(response.clientes || []);
        pedidosSetStatus(`${Number(response.total || 0)} cliente(s) encontrado(s).`, "ok");
      } catch (error) { pedidosSetStatus(error.message, "err"); }
    }

    async function enviarPedido() {
      const filial = document.getElementById("pedidoFilial")?.value || "";
      const condPagto = document.getElementById("pedidoCondicao")?.value.trim() || "";
      const motivo = document.getElementById("pedidoMotivo")?.value.trim() || "";
      const bonificacao = pedidoBonificacao();
      const operacao = bonificacao ? "2" : "1";
      const foraDaCaixa = pedidosUi.items.find(item => item.produto && Number(item.quantidade) > 0 && pedidoCaixaFechada(item) && Number(item.quantidade) % PEDIDO_DUZIAS_POR_CAIXA);
      const itens = pedidosUi.items.filter(item => item.produto && Number(item.quantidade) > 0).map(item => ({ produto: item.produto, quantidade: Number(item.quantidade), preco: bonificacao ? "" : String(item.preco || "").trim() }));
      if (pedidosUi.bloqueadoPorHorario) { pedidosSetStatus(pedidosUi.config?.mensagem || "A digitação de novos pedidos está encerrada.", "err"); return; }
      if (!pedidosUi.client || !filial) { pedidosSetStatus("Selecione a filial e um cliente autorizado.", "err"); return; }
      if (!pedidosUi.client.pedido_liberado) { pedidosSetStatus("Cliente com títulos em aberto. Não é possível digitar pedido.", "err"); return; }
      if (String(pedidosUi.client.filial) !== String(filial)) { pedidosSetStatus("A filial escolhida é diferente da filial do cliente.", "err"); return; }
      if (!itens.length) { pedidosSetStatus("Inclua ao menos um item válido.", "err"); return; }
      if (foraDaCaixa) { pedidosSetStatus(`${foraDaCaixa.descricao || foraDaCaixa.produto}: o 600 só sai em caixa fechada. Digite um número par de dúzias (1 caixa = ${PEDIDO_DUZIAS_POR_CAIXA} dz).`, "err"); return; }
      if (!motivo) { pedidosSetStatus("Selecione o motivo da digitação.", "err"); return; }
      if (!bonificacao && itens.some(item => !item.preco)) { pedidosSetStatus("Informe o preço unitário de cada item.", "err"); return; }
      const avisoReenvio = pedidosUi.refazendo ? " Confira se o Promax já gerou o pedido anterior para evitar duplicidade." : "";
      if (!await askConfirmation(`Enviar ${bonificacao ? "bonificação" : "pedido"} para ${pedidosUi.client.nome || pedidosUi.client.razao_social}?${avisoReenvio}`)) return;
      pedidosSetStatus("Validando e enviando para a fila...");
      try {
        const result = await req("/api/admin/pedidos/jobs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ filial, cliente: pedidosUi.client.cliente, itens, cond_pagto: condPagto, motivo_digitacao: motivo, operacao }) });
        const cliente = pedidosUi.client.cliente;
        clearTimeoutsPedidoStock();
        pedidosUi.items = [{ produto: "", quantidade: 1 }];
        pedidosUi.refazendo = false;
        const busca = document.getElementById("pedidoClienteBusca"); if (busca) busca.value = "";
        const resultados = document.getElementById("pedidoClienteResultadosWrap"); if (resultados) resultados.hidden = true;
        const resultadoBody = document.getElementById("pedidoClienteResultados"); if (resultadoBody) resultadoBody.innerHTML = "";
        const motivoInput = document.getElementById("pedidoMotivo"); if (motivoInput) motivoInput.value = "";
        const operacaoInput = document.getElementById("pedidoOperacao"); if (operacaoInput) { operacaoInput.value = "1"; aplicarPedidoOperacao(); }
        clearPedidoClient(`Pedido do NB ${cliente} enviado para a fila. Você já pode iniciar um novo pedido.`);
        pedidosSetStatus(`Pedido do NB ${cliente} enviado para a fila.`, "ok");
        addLog(`Pedido enviado: cliente ${cliente}.`, "ok");
        await syncPedidoQueue({ silent: true });
      } catch (error) {
        pedidosSetStatus(error.message, "err");
        // Se o horário de bloqueio chegou com a tela aberta, o aviso aparece já.
        syncPedidoConfig();
      }
    }

    function clearTimeoutsPedidoStock() {
      Object.values(pedidosUi.stockTimers).forEach(timer => clearTimeout(timer));
      pedidosUi.stockTimers = {};
    }

    function setupPedidosPanel() {
      setPedidoTitle();
      renderPedidoItens();
      document.getElementById("pedidoAdicionarItemBtn")?.addEventListener("click", () => { if (pedidoPodeDigitar()) { pedidosUi.items.push({ produto: "", quantidade: 1 }); renderPedidoItens(); } });
      document.getElementById("pedidoClienteBuscarBtn")?.addEventListener("click", buscarPedidoCliente);
      document.getElementById("pedidoClienteBusca")?.addEventListener("keydown", event => { if (event.key === "Enter") { event.preventDefault(); buscarPedidoCliente(); } });
      document.getElementById("pedidoEnviarBtn")?.addEventListener("click", enviarPedido);
      document.getElementById("pedidoOperacao")?.addEventListener("change", () => { aplicarPedidoOperacao(); atualizarTotalPedido(); });
      document.getElementById("pedidoFilaAtualizarBtn")?.addEventListener("click", () => syncPedidoQueue());
      document.getElementById("pedidoFilial")?.addEventListener("change", () => {
        clearTimeoutsPedidoStock();
        pedidosUi.items = [{ produto: "", quantidade: 1 }];
        pedidosUi.refazendo = false;
        clearPedidoClient("A filial foi alterada. Pesquise novamente o cliente.");
      });
      document.querySelectorAll(".pedido-subtab").forEach(button => button.addEventListener("click", () => setPedidoSubtab(button.dataset.pedidoSubtab || "digitacao")));
      document.getElementById("pedidoGerencialAtualizarBtn")?.addEventListener("click", () => syncPedidoManager());
      document.querySelectorAll("[data-gerencial-aba]").forEach(botao => botao.addEventListener("click", () => setPedidoGerencialAba(botao.dataset.gerencialAba)));
      document.querySelectorAll("[data-gerencial-medida]").forEach(botao => botao.addEventListener("click", () => setPedidoMedida(botao.dataset.gerencialMedida)));
      document.querySelectorAll("[data-gerencial-periodo]").forEach(botao => botao.addEventListener("click", () => { setPedidoGerencialPeriodo(botao.dataset.gerencialPeriodo); syncPedidoManager(); }));
      ["pedidoGerencialDataDe", "pedidoGerencialDataAte"].forEach(id => document.getElementById(id)?.addEventListener("change", () => marcarPedidoGerencialPeriodo()));
      document.getElementById("pedidoGerencialSalvarBtn")?.addEventListener("click", salvarPedidoManagerConfig);
      document.getElementById("pedidoGerencialExportarBtn")?.addEventListener("click", exportPedidoManagerAudit);
      document.getElementById("pedidoGerencialTabela")?.addEventListener("click", event => {
        const linha = event.target.closest("[data-pedido-indice]");
        const pedido = linha && (pedidosUi.audit || [])[Number(linha.dataset.pedidoIndice)];
        if (pedido) abrirPedidoItens(pedido);
      });
      ["pedidoGerencialDataDe", "pedidoGerencialDataAte", ...PEDIDO_FILTROS.map(([, id]) => id)].forEach(id => document.getElementById(id)?.addEventListener("change", () => atualizarPedidoAuditoria()));
      document.getElementById("pedidoGerencialPane")?.addEventListener("click", event => {
        const card = event.target.closest("[data-gerencial-ver]"); const barra = event.target.closest("[data-gerencial-erro]"); const limpar = event.target.closest("[data-limpar-filtro]");
        if (card) verPedidosNaAuditoria({ status: card.dataset.gerencialVer });
        if (barra) verPedidosNaAuditoria({ status: "falhou", erro: barra.dataset.gerencialErro });
        if (limpar) limparPedidoFiltro(limpar.dataset.limparFiltro);
      });
      document.getElementById("pedidoGerencialMaisBtn")?.addEventListener("click", event => { const painel = document.getElementById("pedidoGerencialMaisFiltros"); painel.hidden = !painel.hidden; event.currentTarget.setAttribute("aria-expanded", String(!painel.hidden)); });
      document.getElementById("pedidoGerencialFaltasBtn")?.addEventListener("click", () => { pedidosUi.faltasTodas = !pedidosUi.faltasTodas; renderPedidoManagerFaltas(pedidosUi.auditPayload?.produtos_em_falta || []); });
      document.getElementById("pedidoGerencialBusca")?.addEventListener("input", () => { pedidosUi.auditPagina = 1; renderPedidoAuditoriaTabela(); });
      [["pedidoGerencialAnterior", -1], ["pedidoGerencialProxima", 1]].forEach(([id, passo]) => document.getElementById(id)?.addEventListener("click", () => { pedidosUi.auditPagina = (pedidosUi.auditPagina || 1) + passo; renderPedidoAuditoriaTabela(); document.getElementById("pedidoAuditoriaTitulo")?.scrollIntoView({ block: "start" }); }));
      document.getElementById("pedidoGerencialProdutoBusca")?.addEventListener("input", () => { clearTimeout(pedidosUi.managerProductTimer); pedidosUi.managerProductTimer = setTimeout(searchPedidoLimitProduct, 450); });
      document.getElementById("pedidoGerencialProdutoFilial")?.addEventListener("change", () => { pedidosUi.selectedLimitProduct = null; document.getElementById("pedidoGerencialProdutoBusca").value = ""; document.getElementById("pedidoGerencialProdutoResultadosWrap").hidden = true; document.getElementById("pedidoGerencialProdutoAdicionarBtn").disabled = true; });
      document.getElementById("pedidoGerencialProdutoAdicionarBtn")?.addEventListener("click", addPedidoProductLimit);
    }
