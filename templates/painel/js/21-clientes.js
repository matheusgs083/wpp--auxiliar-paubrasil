    // Aba Clientes: pesquisa em todas as carteiras; a ficha abre em blocos (24-ficha-cliente.js).
    // O servidor aplica o escopo; aqui só se mostra o que ele devolveu.

    const CLIENTES_SITUACAO = {
      vencido: { rotulo: "Vencido", tom: "err", icone: "bi-exclamation-octagon" },
      hoje: { rotulo: "Vence hoje", tom: "warn", icone: "bi-alarm" },
      amanha: { rotulo: "Vence amanhã", tom: "warn", icone: "bi-clock-history" },
      dois_dias: { rotulo: "Vence em 2 dias", tom: "info", icone: "bi-clock" },
      em_dia: { rotulo: "Em dia", tom: "ok", icone: "bi-check2-circle" },
      sem_data: { rotulo: "Sem vencimento", tom: "neutral", icone: "bi-dash-circle" }
    };

    function clientesChave(valor) {
      return String(valor || "").replace("_", "-");
    }

    function clientesSetStatus(message, kind = "") {
      const element = document.getElementById("clientesStatus");
      if (!element) return;
      element.textContent = message;
      element.className = `form-text mt-2 ${kind === "err" ? "text-danger" : kind === "ok" ? "text-success" : ""}`;
    }

    function clientesTag(texto, tom, icone = "") {
      return `<span class="cliente-tag" data-tom="${escapeHtml(tom)}">${icone ? `<i class="bi ${escapeHtml(icone)}" aria-hidden="true"></i>` : ""}${escapeHtml(texto)}</span>`;
    }

    function clientesFiltrosAtivos() {
      return Array.from(clientesUi.filtros);
    }

    function atualizarEscopoClientes(texto = "") {
      const alvo = document.getElementById("clientesEscopo");
      if (!alvo) return;
      if (texto) { alvo.textContent = texto; return; }
      alvo.textContent = "Todas as operações";
    }

    async function buscarClientes({ automatico = false } = {}) {
      const busca = (document.getElementById("clientesBusca")?.value || "").trim();
      const filial = document.getElementById("clientesFilial")?.value || "";
      const botao = document.getElementById("clientesBuscarBtn");
      if (busca.length < 2) {
        if (!automatico) clientesSetStatus("Digite pelo menos 2 caracteres para pesquisar.", "err");
        return;
      }
      if (/^\d+$/.test(busca) && busca.length < 11 && !filial) {
        clientesSetStatus("Para buscar pelo NB, escolha a filial.", automatico ? "" : "err");
        return;
      }
      const sequencia = ++clientesUi.seq;
      if (botao) { botao.disabled = true; botao.innerHTML = '<span class="spinner-border spinner-border-sm me-1" aria-hidden="true"></span>Buscando...'; }
      clientesSetStatus("Pesquisando clientes...");
      const params = new URLSearchParams({ busca });
      if (filial) params.set("filial", filial);
      const filtros = clientesFiltrosAtivos();
      if (filtros.length) params.set("filtros", filtros.join(","));
      try {
        const response = await req(`${CONFIG.endpoints.clientes.busca}?${params.toString()}`);
        if (sequencia !== clientesUi.seq) return;
        clientesUi.rows = Array.isArray(response.clientes) ? response.clientes : [];
        if (response.escopo) atualizarEscopoClientes(response.escopo);
        renderClientesResultados(clientesUi.rows);
        const limite = Number(response.limite || 10);
        clientesSetStatus(clientesUi.rows.length
          ? `${clientesUi.rows.length} cliente(s) encontrado(s)${clientesUi.rows.length >= limite ? ` · mostrando os ${limite} primeiros, refine a busca` : ""}.`
          : "Nenhum cliente encontrado com esses critérios.");
      } catch (error) {
        if (sequencia !== clientesUi.seq) return;
        clientesUi.rows = [];
        renderClientesResultados([]);
        clientesSetStatus(error.message || "Não foi possível pesquisar agora.", "err");
      } finally {
        if (sequencia === clientesUi.seq && botao) { botao.disabled = false; botao.innerHTML = '<i class="bi bi-search me-1" aria-hidden="true"></i>Buscar'; }
      }
    }

    function clientesBadgesResultado(item) {
      const tags = [];
      if (item.tem_pendencia) tags.push(clientesTag(`Pendência ${formatMoneyText(item.total_pendente)}`, "warn", "bi-cash-coin"));
      const resumo = item.resumo || {};
      if (resumo.vencidos) tags.push(clientesTag(`${resumo.vencidos} vencido(s)`, "err", "bi-exclamation-octagon"));
      if (resumo.boletos) tags.push(clientesTag(`${resumo.boletos} boleto(s)`, "info", "bi-upc-scan"));
      if (item.tem_comodato) tags.push(clientesTag(`${item.comodatos_pendentes} comodato(s)`, "neutral", "bi-box-seam"));
      return tags.join("");
    }

    function renderClientesResultados(rows) {
      const alvo = document.getElementById("clientesResultados");
      if (!alvo) return;
      if (!rows.length) { alvo.innerHTML = ""; return; }
      alvo.innerHTML = rows.map((item, index) => `<div class="pedido-client-result cliente-resultado">
          <span class="nb mono" title="NB">${escapeHtml(item.cliente)}</span>
          <span class="cliente-resultado-main"><strong>${escapeHtml(item.nome || item.razao_social || "-")}</strong>
            <span class="meta">${escapeHtml(item.cidade || "Sem cidade")} · Filial ${escapeHtml(item.filial)} · Setor ${escapeHtml(clientesChave(item.setor) || "-")} · GV ${escapeHtml(clientesChave(item.gv) || "-")} · Visita ${escapeHtml(diasVisitaTexto(item.dia_visita) || "-")}</span>
            <span class="meta">${escapeHtml(item.telefone || "Sem telefone")} · ${escapeHtml(item.status || "-")} · Cond. ${escapeHtml(item.cond_pagto || "-")} · Limite ${escapeHtml(item.limite_credito ? formatMoneyText(item.limite_credito) : "-")}</span>
            <span class="cliente-tags">${clientesBadgesResultado(item)}</span></span>
          <button class="btn btn-outline-primary btn-sm cliente-ver-ficha" type="button" data-index="${index}" aria-label="Ver ficha do cliente ${escapeHtml(item.nome || item.cliente)}"><i class="bi bi-person-lines-fill me-1" aria-hidden="true"></i>Ver ficha</button>
        </div>`).join("");
    }

    function abrirFichaCliente(filial, cliente, mapa = "") {
      clientesUi.atual = { filial, cliente };
      abrirFichaBlocos(filial, cliente, mapa);
    }

    function clientesUrlPdf(cliente, boleto) {
      return `${CONFIG.endpoints.clientes.ficha}/${encodeURIComponent(cliente.filial)}/${encodeURIComponent(cliente.cliente)}/boletos/${encodeURIComponent(boleto.nosso_numero)}/pdf`;
    }

    // Cobrança da PayIp (API oficial): linha digitável, Pix copia e cola e QR code.
    // O PDF (Documento de Cobrança) é montado pelo servidor com esses dados.
    let clientesPayipSeq = 0;

    // Cobrança da PayIp: um botão para o Pix e outro para o boleto. Cada um abre,
    // logo abaixo, o QR code ou o código de barras com o código para copiar.
    function clientesAcoesPayip(cobranca, cliente) {
      if (!cobranca) return "";
      const nf = escapeHtml(cobranca.nota_fiscal || cobranca.payment_id || "");
      const base = `payip-${++clientesPayipSeq}`;
      const temCliente = cliente && cliente.filial && cliente.cliente && cobranca.payment_id;
      const urlBase = temCliente ? `${CONFIG.endpoints.clientes.ficha}/${encodeURIComponent(cliente.filial)}/${encodeURIComponent(cliente.cliente)}/payip/${encodeURIComponent(cobranca.payment_id)}` : "";
      const botoes = [];
      const paineis = [];
      // Linha digitável, Pix e QR code só são buscados no clique: a ficha abre com uma consulta só à PayIp.
      const carregado = Boolean(cobranca.linha_digitavel || cobranca.pix_copia_cola);
      const soPix = cobranca.so_pix || (carregado && !cobranca.linha_digitavel);
      botoes.push(`<button class="btn btn-outline-success btn-sm" type="button" data-payip-abrir="${base}-pix" aria-expanded="false" aria-controls="${base}-pix" aria-label="Ver Pix da NF ${nf}"><i class="bi bi-qr-code me-1" aria-hidden="true"></i>Pix</button>`);
      paineis.push(`<div class="payip-painel mt-2 p-2 border rounded" id="${base}-pix" data-payip-tipo="pix" hidden>${carregado ? clientesPayipPainelPix(cobranca) : ""}</div>`);
      if (!soPix) {
        botoes.push(`<button class="btn btn-outline-primary btn-sm" type="button" data-payip-abrir="${base}-boleto" aria-expanded="false" aria-controls="${base}-boleto" aria-label="Ver boleto da NF ${nf}"><i class="bi bi-upc me-1" aria-hidden="true"></i>Boleto</button>`);
        paineis.push(`<div class="payip-painel mt-2 p-2 border rounded" id="${base}-boleto" data-payip-tipo="boleto" hidden>${carregado ? clientesPayipPainelBoleto(cobranca) : ""}</div>`);
      }
      if (urlBase) botoes.push(`<a class="btn btn-outline-primary btn-sm" href="${escapeHtml(urlBase)}/pdf" target="_blank" rel="noopener" aria-label="Abrir documento de cobrança em PDF da NF ${nf} em nova aba"><i class="bi bi-file-earmark-pdf me-1" aria-hidden="true"></i>PDF</a>`);
      const tipo = soPix ? "Pix PayIp" : "Boleto PayIp";
      const extra = [cobranca.vencimento ? `vence ${cobranca.vencimento}` : "", cobranca.valor ? `R$ ${cobranca.valor}` : ""].filter(Boolean).join(" · ");
      return `<div class="cliente-payip w-100" data-payip-url="${escapeHtml(urlBase)}" data-payip-carregado="${carregado ? "1" : ""}"><div class="cliente-acoes"><span class="cliente-tag" data-tom="info" title="${escapeHtml(extra)}"><i class="bi bi-lightning-charge" aria-hidden="true"></i>${tipo}</span>${botoes.join("")}</div>${paineis.join("")}</div>`;
    }

    function clientesPayipResumo(cobranca) {
      return `${cobranca.valor ? ` · R$ ${escapeHtml(cobranca.valor)}` : ""}${cobranca.vencimento ? ` · vence ${escapeHtml(cobranca.vencimento)}` : ""}`;
    }

    function clientesPayipPainelPix(cobranca) {
      const nf = escapeHtml(cobranca.nota_fiscal || "");
      if (!cobranca.pix_copia_cola) return '<div class="small text-secondary">Esta cobrança não tem Pix na PayIp.</div>';
      const imagem = cobranca.pix_qr_imagem
        ? `<img class="payip-qr" src="${escapeHtml(cobranca.pix_qr_imagem)}" alt="QR code Pix da NF ${nf}" width="200" height="200" style="background:#fff;padding:6px;border-radius:8px">`
        : (cobranca.qr_code_url ? `<a class="btn btn-outline-primary btn-sm" href="${escapeHtml(cobranca.qr_code_url)}" target="_blank" rel="noopener noreferrer"><i class="bi bi-box-arrow-up-right me-1" aria-hidden="true"></i>Abrir QR code</a>` : "");
      return `<div class="d-flex flex-wrap gap-3 align-items-start">${imagem}
          <div class="flex-grow-1" style="min-width:220px">
            <div class="small text-secondary mb-1">Pix copia e cola${clientesPayipResumo(cobranca)}</div>
            <code class="d-block small mb-2" style="word-break:break-all;user-select:all">${escapeHtml(cobranca.pix_copia_cola)}</code>
            <button class="btn btn-outline-secondary btn-sm cliente-copiar" type="button" data-linha="${escapeHtml(cobranca.pix_copia_cola)}" data-rotulo="Pix copia e cola" aria-label="Copiar Pix copia e cola da NF ${nf}"><i class="bi bi-clipboard me-1" aria-hidden="true"></i>Copiar Pix</button>
          </div>
        </div>`;
    }

    function clientesPayipPainelBoleto(cobranca) {
      const nf = escapeHtml(cobranca.nota_fiscal || "");
      if (!cobranca.linha_digitavel) return '<div class="small text-secondary">Esta cobrança está sem boleto na PayIp agora. Use o Pix.</div>';
      return `${clientesCodigoBarrasSvg(cobranca.codigo_barras, `Código de barras do boleto da NF ${nf}`)}
        <div class="small text-secondary mt-2 mb-1">Linha digitável${clientesPayipResumo(cobranca)}</div>
        <code class="d-block mb-2" style="word-break:break-all;user-select:all">${escapeHtml(clientesLinhaFormatada(cobranca.linha_digitavel))}</code>
        <button class="btn btn-outline-secondary btn-sm cliente-copiar" type="button" data-linha="${escapeHtml(cobranca.linha_digitavel)}" data-rotulo="Linha digitável" aria-label="Copiar linha digitável do boleto PayIp da NF ${nf}"><i class="bi bi-clipboard me-1" aria-hidden="true"></i>Copiar linha digitável</button>`;
    }

    // Abre um painel (Pix ou boleto) e fecha o outro da mesma cobrança. No primeiro clique busca o detalhe na PayIp.
    async function alternarPayipPainel(botao) {
      const grupo = botao.closest(".cliente-payip");
      const alvo = document.getElementById(botao.dataset.payipAbrir);
      if (!grupo || !alvo) return;
      const abrir = alvo.hidden;
      grupo.querySelectorAll("[data-payip-abrir]").forEach(outro => {
        const painel = document.getElementById(outro.dataset.payipAbrir);
        const este = outro === botao && abrir;
        if (painel) painel.hidden = !este;
        outro.setAttribute("aria-expanded", String(este));
      });
      if (!abrir || grupo.dataset.payipCarregado === "1" || grupo.dataset.payipCarregando === "1") return;
      const url = grupo.dataset.payipUrl;
      const paineis = grupo.querySelectorAll("[data-payip-tipo]");
      if (!url) { paineis.forEach(p => { p.innerHTML = '<div class="small text-secondary">Abra pela ficha do cliente para ver o detalhe.</div>'; }); return; }
      grupo.dataset.payipCarregando = "1";
      paineis.forEach(p => { p.innerHTML = '<div class="small text-secondary"><span class="spinner-border spinner-border-sm me-1" aria-hidden="true"></span>Buscando na PayIp...</div>'; });
      try {
        const resposta = await req(url, { timeoutMs: 20000 });
        const cobranca = resposta.cobranca || {};
        paineis.forEach(p => { p.innerHTML = p.dataset.payipTipo === "pix" ? clientesPayipPainelPix(cobranca) : clientesPayipPainelBoleto(cobranca); });
        grupo.dataset.payipCarregado = "1";
      } catch (err) {
        paineis.forEach(p => { p.innerHTML = `<div class="small text-warning-emphasis">Não consegui buscar na PayIp: ${escapeHtml(err.message)}. Clique de novo para tentar.</div>`; });
      } finally {
        grupo.dataset.payipCarregando = "";
      }
    }

    function clientesLinhaFormatada(linha) {
      const d = String(linha || "").replace(/\D/g, "");
      if (d.length !== 47) return linha || "";
      return `${d.slice(0, 5)}.${d.slice(5, 10)} ${d.slice(10, 15)}.${d.slice(15, 21)} ${d.slice(21, 26)}.${d.slice(26, 32)} ${d[32]} ${d.slice(33)}`;
    }

    // Código de barras do boleto (Intercalado 2 de 5, 44 dígitos, padrão Febraban).
    function clientesCodigoBarrasSvg(codigo, rotulo) {
      const d = String(codigo || "").replace(/\D/g, "");
      if (!d || d.length % 2) return "";
      const padroes = ["00110", "10001", "01001", "11000", "00101", "10100", "01100", "00011", "10010", "01010"];
      const fino = 1, grosso = 3;
      const larguras = [fino, fino, fino, fino]; // início: barra, espaço, barra, espaço
      for (let i = 0; i < d.length; i += 2) {
        const barras = padroes[Number(d[i])], espacos = padroes[Number(d[i + 1])];
        for (let k = 0; k < 5; k++) larguras.push(barras[k] === "1" ? grosso : fino, espacos[k] === "1" ? grosso : fino);
      }
      larguras.push(grosso, fino, fino); // fim: barra larga, espaço, barra
      let x = 10, rects = "";
      larguras.forEach((w, idx) => { if (idx % 2 === 0) rects += `<rect x="${x}" y="0" width="${w}" height="50"></rect>`; x += w; });
      const total = x + 10;
      return `<svg class="payip-barras" viewBox="0 0 ${total} 50" preserveAspectRatio="none" role="img" aria-label="${escapeHtml(rotulo)}" style="display:block;width:100%;max-width:520px;height:60px;background:#fff;border-radius:4px"><g fill="#000">${rects}</g></svg>`;
    }

    function clientesAcoesBoleto(cliente, boleto) {
      if (!boleto) return '<span class="cliente-tag" data-tom="neutral"><i class="bi bi-file-earmark-x" aria-hidden="true"></i>Sem boleto</span>';
      if (boleto.origem === "payip") return clientesAcoesPayip(boleto, cliente);
      const copiar = boleto.linha_digitavel
        ? `<button class="btn btn-outline-secondary btn-sm cliente-copiar" type="button" data-linha="${escapeHtml(boleto.linha_digitavel)}" aria-label="Copiar linha digitável do boleto ${escapeHtml(boleto.nosso_numero)}"><i class="bi bi-clipboard me-1" aria-hidden="true"></i>Copiar linha digitável</button>`
        : "";
      return `<div class="cliente-acoes">${copiar}<a class="btn btn-outline-primary btn-sm" href="${escapeHtml(clientesUrlPdf(cliente, boleto))}" target="_blank" rel="noopener" aria-label="Abrir PDF do boleto ${escapeHtml(boleto.nosso_numero)} em nova aba"><i class="bi bi-file-earmark-pdf me-1" aria-hidden="true"></i>Abrir boleto PDF</a></div>`;
    }

    function clientesFonteAviso(fonte) {
      if (!fonte || fonte.disponivel) return "";
      return `<div class="alert alert-warning py-2 mb-2" role="status"><i class="bi bi-database-exclamation me-1" aria-hidden="true"></i>${escapeHtml(fonte.mensagem || "Fonte indisponível.")}</div>`;
    }

    function clientesVazio(texto) {
      return `<div class="pedido-queue-empty"><i class="bi bi-inbox me-1" aria-hidden="true"></i>${escapeHtml(texto)}</div>`;
    }

    async function copiarLinhaDigitavel(botao) {
      const linha = botao.dataset.linha || "";
      const original = botao.innerHTML;
      try {
        if (navigator.clipboard && window.isSecureContext) {
          await navigator.clipboard.writeText(linha);
        } else {
          const area = document.createElement("textarea");
          area.value = linha;
          area.setAttribute("readonly", "");
          area.style.position = "fixed";
          area.style.opacity = "0";
          document.body.appendChild(area);
          area.select();
          const ok = document.execCommand("copy");
          area.remove();
          if (!ok) throw new Error("copy");
        }
        botao.innerHTML = '<i class="bi bi-clipboard-check me-1" aria-hidden="true"></i>Copiado!';
        clientesSetStatus(`${botao.dataset.rotulo || "Linha digitável"} copiado.`, "ok");
      } catch (_) {
        botao.innerHTML = '<i class="bi bi-x-circle me-1" aria-hidden="true"></i>Não copiou';
        clientesSetStatus(`Não consegui copiar automaticamente. ${botao.dataset.rotulo || "Linha digitável"}: ${linha}`, "err");
      }
      setTimeout(() => { botao.innerHTML = original; }, 2500);
    }

    function setupClientesPanel() {
      const form = document.getElementById("clientesBuscaForm");
      if (!form) return;
      const buscarComAtraso = debounce(() => buscarClientes({ automatico: true }), 450);
      form.addEventListener("submit", event => { event.preventDefault(); buscarClientes(); });
      document.getElementById("clientesBusca")?.addEventListener("input", buscarComAtraso);
      document.getElementById("clientesFilial")?.addEventListener("change", () => buscarClientes({ automatico: true }));
      document.getElementById("clientesAtualizarBtn")?.addEventListener("click", () => buscarClientes({ automatico: true }));
      document.querySelectorAll(".clientes-filtro").forEach(botao => botao.addEventListener("click", () => {
        const filtro = botao.dataset.filtro;
        if (clientesUi.filtros.has(filtro)) clientesUi.filtros.delete(filtro); else clientesUi.filtros.add(filtro);
        botao.setAttribute("aria-pressed", String(clientesUi.filtros.has(filtro)));
        buscarClientes({ automatico: true });
      }));
      document.getElementById("clientesResultados")?.addEventListener("click", event => {
        const botao = event.target.closest(".cliente-ver-ficha");
        if (!botao) return;
        const item = clientesUi.rows[Number(botao.dataset.index)];
        if (item) abrirFichaCliente(item.filial, item.cliente);
      });
    }
