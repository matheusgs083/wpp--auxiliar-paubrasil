    // Prêmios da Liga: uma tabela por grupo e por mês, para motoristas e ajudantes.
    // O rascunho fica aqui até salvar, para a tela poder redesenhar sem perder o que foi digitado.
    const ligaPremiosUi = { chave: "", grupo: "", tabela: null, alterado: false };
    const LIGA_PREMIO_FUNCOES = [["motoristas", "Motoristas"], ["ajudantes", "Ajudantes"]];

    function ligaPremioTexto(valor) {
      if (valor === "BRINDE") return '<span class="liga-prize gift"><i class="bi bi-gift-fill me-1"></i>Brinde</span>';
      return Number(valor) > 0 ? `<span class="liga-prize">R$ ${Number(valor).toLocaleString("pt-BR", { maximumFractionDigits: 2 })}</span>` : '<span class="text-secondary">—</span>';
    }

    function ligaPremiosResumo(lista) {
      const total = lista.reduce((soma, valor) => soma + (valor === "BRINDE" ? 0 : Number(valor) || 0), 0);
      const brindes = lista.filter(valor => valor === "BRINDE").length;
      return `${lista.length} posições · ${total.toLocaleString("pt-BR", { style: "currency", currency: "BRL" })}${brindes ? ` + ${brindes} brinde(s)` : ""}`;
    }

    function renderLigaPremios(dashboard) {
      const premios = dashboard.premios || {};
      const grupos = ENTREGA_GRUPOS.filter(([codigo]) => premios[codigo]);
      if (!grupos.length) return '<div class="p-4 text-secondary">Tabela de prêmios indisponível para as suas operações.</div>';
      const filtro = (state.ligaEntregaFilters || {}).grupo;
      if (!premios[ligaPremiosUi.grupo]) ligaPremiosUi.grupo = premios[filtro] ? filtro : premios.PATOS_SUME ? "PATOS_SUME" : grupos[0][0];
      const [codigo, nome, membros] = grupos.find(([item]) => item === ligaPremiosUi.grupo);
      const chave = `${dashboard.competencia}|${codigo}`;
      if (ligaPremiosUi.chave !== chave || !ligaPremiosUi.alterado) {
        Object.assign(ligaPremiosUi, { chave, alterado: false, tabela: { motoristas: [...premios[codigo].motoristas], ajudantes: [...premios[codigo].ajudantes] } });
      }
      const podeEditar = membros.every(ligaOperacaoLiberada);
      const trava = podeEditar ? "" : "disabled";
      const origem = premios[codigo].origem;
      const aviso = !podeEditar ? "Só quem tem todas as operações do grupo pode alterar esta tabela."
        : origem === dashboard.competencia ? "Tabela própria deste mês."
        : origem ? `Usando a tabela de ${origem}. Ao salvar, este mês passa a ter a própria.`
        : "Usando a tabela padrão. Ao salvar, vale para este mês e os seguintes que não tiverem tabela própria.";
      const coluna = ([funcao, titulo]) => {
        const lista = ligaPremiosUi.tabela[funcao];
        const linhas = lista.map((valor, indice) => { const brinde = valor === "BRINDE"; return `<tr><th scope="row">${indice + 1}º</th><td><select class="form-select form-select-sm" style="min-width:6.5rem" data-premio-tipo="${funcao}" data-premio-indice="${indice}" aria-label="Tipo do prêmio, ${titulo}, ${indice + 1}º lugar" ${trava}><option value="dinheiro" ${brinde ? "" : "selected"}>R$</option><option value="brinde" ${brinde ? "selected" : ""}>Brinde</option></select></td><td>${brinde ? '<span class="text-secondary small">sem valor</span>' : `<input class="form-control form-control-sm text-end" type="number" min="0" max="100000" step="0.01" inputmode="decimal" value="${escapeHtml(String(valor))}" data-premio-valor="${funcao}" data-premio-indice="${indice}" aria-label="Valor, ${titulo}, ${indice + 1}º lugar" ${trava}>`}</td></tr>`; }).join("");
        return `<section class="col-lg-6"><div class="border rounded-3 p-3 h-100"><h4 class="h6 mb-1">${titulo}</h4><p class="small text-secondary mb-2" data-premio-resumo="${funcao}">${ligaPremiosResumo(lista)}</p><div class="table-scroll"><table class="table table-sm align-middle mb-2"><thead><tr><th>Lugar</th><th>Prêmio</th><th>Valor</th></tr></thead><tbody>${linhas || '<tr><td colspan="3" class="text-secondary text-center py-3">Nenhuma posição premiada.</td></tr>'}</tbody></table></div>${podeEditar ? `<div class="d-flex flex-wrap gap-2"><button type="button" class="btn btn-outline-primary btn-sm" data-premio-adicionar="${funcao}"><i class="bi bi-plus-lg me-1"></i>Adicionar posição</button><button type="button" class="btn btn-outline-secondary btn-sm" data-premio-remover="${funcao}" ${lista.length ? "" : "disabled"}>Remover a última</button></div>` : ""}</div></section>`;
      };
      return `<div class="p-3 p-md-4" id="ligaPremiosEditor">
        <div class="d-flex flex-wrap justify-content-between align-items-start gap-3 mb-3">
          <div><h3 class="h5 mb-1">Prêmios de ${escapeHtml(nome)}</h3><div class="text-secondary small">Competência <b>${escapeHtml(dashboard.competencia || "—")}</b>. ${aviso}</div></div>
          <div class="btn-group flex-wrap" role="group" aria-label="Grupo dos prêmios">${grupos.map(([item, rotulo]) => `<button type="button" class="btn btn-sm ${item === codigo ? "btn-primary" : "btn-outline-primary"}" data-premio-grupo="${item}" aria-pressed="${item === codigo}">${escapeHtml(rotulo)}</button>`).join("")}</div>
        </div>
        <div class="row g-3">${LIGA_PREMIO_FUNCOES.map(coluna).join("")}</div>
        ${podeEditar ? `<div class="d-flex flex-wrap justify-content-end align-items-center gap-2 mt-3"><span class="badge text-bg-warning" id="ligaPremiosAlterado" ${ligaPremiosUi.alterado ? "" : "hidden"}>Alterações não salvas</span><button type="button" class="btn btn-outline-secondary" data-premio-desfazer>Desfazer</button><button type="button" class="btn btn-primary" data-premio-salvar><i class="bi bi-floppy me-1"></i>Salvar prêmios de ${escapeHtml(nome)}</button></div>` : ""}
      </div>`;
    }

    function redesenharLigaPremios() {
      const editor = document.getElementById("ligaPremiosEditor");
      if (editor) editor.outerHTML = renderLigaPremios(state.ligaEntregaDashboard || {});
    }

    function marcarLigaPremios(funcao) {
      ligaPremiosUi.alterado = true;
      document.getElementById("ligaPremiosAlterado").hidden = false;
      document.querySelector(`[data-premio-resumo="${funcao}"]`).textContent = ligaPremiosResumo(ligaPremiosUi.tabela[funcao]);
    }

    async function salvarLigaPremios(botao) {
      const competencia = String((state.ligaEntregaDashboard || {}).competencia || "");
      const nome = (ENTREGA_GRUPOS.find(([codigo]) => codigo === ligaPremiosUi.grupo) || [])[1];
      if (!(await askConfirmation(`Salvar os prêmios de ${nome} para ${competencia}? O ranking e o PDF passam a usar esta tabela.`))) return;
      botao.disabled = true;
      try {
        await req(`${CONFIG.endpoints.ligaEntrega.premios}/${encodeURIComponent(ligaPremiosUi.grupo)}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ competencia, ...ligaPremiosUi.tabela }) });
        ligaPremiosUi.alterado = false;
        await syncLigaEntregaReports({ silent: true, force: true });
        addLog(`Prêmios de ${nome} salvos para ${competencia}.`, "ok");
      } catch (err) {
        botao.disabled = false;
        addLog(`Falha ao salvar os prêmios: ${err.message}`, "err");
      }
    }

    document.addEventListener("click", async event => {
      const botao = event.target.closest("#ligaPremiosEditor button");
      if (!botao) return;
      const { premioGrupo, premioAdicionar, premioRemover } = botao.dataset;
      if (premioGrupo) {
        if (premioGrupo === ligaPremiosUi.grupo) return;
        if (ligaPremiosUi.alterado && !(await askConfirmation("Há prêmios não salvos neste grupo. Trocar de grupo e descartar?"))) return;
        Object.assign(ligaPremiosUi, { grupo: premioGrupo, alterado: false });
      } else if (premioAdicionar) {
        const lista = ligaPremiosUi.tabela[premioAdicionar];
        lista.push(lista.length ? lista[lista.length - 1] : 0);
        ligaPremiosUi.alterado = true;
      } else if (premioRemover) {
        ligaPremiosUi.tabela[premioRemover].pop();
        ligaPremiosUi.alterado = true;
      } else if ("premioDesfazer" in botao.dataset) ligaPremiosUi.alterado = false;
      else if ("premioSalvar" in botao.dataset) return salvarLigaPremios(botao);
      redesenharLigaPremios();
    });
    document.addEventListener("input", event => {
      const { premioValor, premioIndice } = event.target.dataset || {};
      if (!premioValor) return;
      ligaPremiosUi.tabela[premioValor][Number(premioIndice)] = Number(event.target.value || 0);
      marcarLigaPremios(premioValor);
    });
    document.addEventListener("change", event => {
      const { premioTipo, premioIndice } = event.target.dataset || {};
      if (!premioTipo) return;
      ligaPremiosUi.tabela[premioTipo][Number(premioIndice)] = event.target.value === "brinde" ? "BRINDE" : 0;
      ligaPremiosUi.alterado = true;
      redesenharLigaPremios();
      document.querySelector(`#ligaPremiosEditor [data-premio-valor="${premioTipo}"][data-premio-indice="${premioIndice}"]`)?.select();
    });
