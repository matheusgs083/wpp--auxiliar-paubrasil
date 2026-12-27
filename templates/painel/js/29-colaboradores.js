    // Entrega > Colaboradores: cadastro único de motoristas e ajudantes (permissão Colaboradores).
    const colaboradoresUi = { lista: [], filiaisCarregadas: false, ligado: false };

    function colaboradoresFiltros() {
      const query = new URLSearchParams();
      const filial = document.getElementById("colaboradoresFilial")?.value || "";
      const situacao = document.getElementById("colaboradoresSituacao")?.value || "ativos";
      const busca = (document.getElementById("colaboradoresBusca")?.value || "").trim();
      if (filial) query.set("filial", filial);
      query.set("situacao", situacao);
      if (busca) query.set("busca", busca);
      return query;
    }

    function colaboradoresResumo(texto, tipo = "") {
      const alvo = document.getElementById("colaboradoresResumo");
      if (!alvo) return;
      alvo.textContent = texto || "";
      alvo.classList.toggle("text-danger", tipo === "err");
      alvo.classList.toggle("text-success", tipo === "ok");
    }

    function colaboradorLinha(item) {
      const id = escapeHtml(String(item.id));
      const avisos = [];
      if (item.funcao_a_confirmar) avisos.push('<span class="badge bg-warning-subtle text-warning-emphasis">Confirmar função</span>');
      if (item.ativo && item.recebe_alimentacao && !item.matricula_ponto) avisos.push('<span class="badge bg-warning-subtle text-warning-emphasis">Sem matrícula do ponto</span>');
      if (item.status_promax && item.status_promax !== "ATIVO") avisos.push(`<span class="badge bg-secondary-subtle text-secondary-emphasis">Promax: ${escapeHtml(item.status_promax.toLowerCase())}</span>`);
      const funcoes = ["MOTORISTA", "AJUDANTE"].map(f => `<option value="${f}"${item.funcao === f ? " selected" : ""}>${f.charAt(0) + f.slice(1).toLowerCase()}</option>`).join("");
      return `<tr data-colaborador="${id}">
        <td><strong>${escapeHtml(item.nome)}</strong><span class="d-block small text-secondary">${escapeHtml(item.filial_nome)}${item.cpf ? ` · CPF ${escapeHtml(item.cpf)}` : ""}</span>${avisos.length ? `<span class="d-flex flex-wrap gap-1 mt-1">${avisos.join("")}</span>` : ""}</td>
        <td><label class="visually-hidden" for="colabFuncao${id}">Função de ${escapeHtml(item.nome)}</label><select class="form-select form-select-sm" id="colabFuncao${id}" data-campo="funcao">${funcoes}</select></td>
        <td class="mono">${escapeHtml(item.codigo_promax || "-")}</td>
        <td><label class="visually-hidden" for="colabMatricula${id}">Matrícula do ponto de ${escapeHtml(item.nome)}</label><input class="form-control form-control-sm mono" id="colabMatricula${id}" data-campo="matricula_ponto" inputmode="numeric" pattern="\\d*" maxlength="16" value="${escapeHtml(item.matricula_ponto)}"></td>
        <td class="text-center"><input class="form-check-input" type="checkbox" data-campo="recebe_alimentacao" aria-label="${escapeHtml(item.nome)} recebe alimentação"${item.recebe_alimentacao ? " checked" : ""}></td>
        <td class="text-center"><input class="form-check-input" type="checkbox" data-campo="ativo" aria-label="${escapeHtml(item.nome)} ativo"${item.ativo ? " checked" : ""}></td>
        <td class="text-end"><button class="btn btn-sm btn-outline-primary" type="button" data-salvar-colaborador="${id}" disabled>Salvar</button></td>
      </tr>`;
    }

    function renderColaboradores(dados) {
      const lista = Array.isArray(dados.colaboradores) ? dados.colaboradores : [];
      colaboradoresUi.lista = lista;
      const filial = document.getElementById("colaboradoresFilial");
      if (filial && !colaboradoresUi.filiaisCarregadas && Array.isArray(dados.filiais)) {
        filial.innerHTML = '<option value="">Todas</option>' + dados.filiais.map(item => `<option value="${escapeHtml(item.codigo)}">${escapeHtml(item.nome)}</option>`).join("");
        colaboradoresUi.filiaisCarregadas = true;
      }
      const tabela = document.getElementById("colaboradoresTabela");
      if (tabela) {
        tabela.innerHTML = lista.length
          ? lista.map(colaboradorLinha).join("")
          : '<tr><td colspan="7" class="text-secondary text-center py-4">Ninguém neste filtro. Os cadastros chegam pelos relatórios de motoristas e ajudantes na aba Relatórios.</td></tr>';
      }
      const motoristas = lista.filter(item => item.funcao === "MOTORISTA").length;
      const ajudantes = lista.filter(item => item.funcao === "AJUDANTE").length;
      const conferir = lista.filter(item => item.funcao_a_confirmar || (item.ativo && item.recebe_alimentacao && !item.matricula_ponto)).length;
      colaboradoresResumo(`${lista.length} pessoa(s): ${motoristas} motorista(s), ${ajudantes} ajudante(s)${conferir ? ` · ${conferir} a conferir` : ""}.`);
    }

    async function syncColaboradores() {
      if (!(state.panel && state.panel.canColaboradores)) return false;
      colaboradoresResumo("Carregando…");
      try {
        renderColaboradores(await req(`/api/admin/colaboradores?${colaboradoresFiltros()}`, { timeoutMs: 30000 }));
        syncPendenciasDoPonto();
        return true;
      } catch (err) {
        colaboradoresResumo(`Não consegui carregar os colaboradores: ${err.message}`, "err");
        return false;
      }
    }

    // Matrículas do último espelho de ponto de cada operação que ainda não estão no cadastro.
    async function syncPendenciasDoPonto() {
      const alvo = document.getElementById("colaboradoresPendencias");
      if (!alvo) return;
      try {
        const dados = await req("/api/admin/colaboradores/pendencias", { timeoutMs: 60000 });
        const filial = document.getElementById("colaboradoresFilial")?.value || "";
        const lista = (dados.pendencias || []).filter(item => !filial || String(item.filial) === filial);
        alvo.innerHTML = pendenciasDoPontoHtml(lista, { comOperacao: true, podeCadastrar: true });
        alvo.classList.toggle("d-none", !lista.length);
      } catch (err) {
        alvo.textContent = `Não consegui conferir o espelho de ponto: ${err.message}`;
        alvo.classList.remove("d-none");
      }
    }

    function abrirCadastroPendencia(botao) {
      const item = botao.closest("li");
      if (!item) return;
      const matricula = botao.dataset.cadastrarPendencia;
      item.innerHTML = `<form class="row g-1 align-items-end my-1" data-nova-pessoa data-filial="${escapeHtml(botao.dataset.filial)}" data-matricula="${escapeHtml(matricula)}">
        <div class="col-12 col-md-5"><label class="form-label small mb-0" for="novaPessoaNome${escapeHtml(matricula)}">Nome (matrícula ${escapeHtml(matricula)})</label><input class="form-control form-control-sm" id="novaPessoaNome${escapeHtml(matricula)}" name="nome" minlength="3" maxlength="120" required value="${escapeHtml(botao.dataset.nome)}"></div>
        <div class="col-6 col-md-3"><label class="form-label small mb-0" for="novaPessoaFuncao${escapeHtml(matricula)}">Função</label><select class="form-select form-select-sm" id="novaPessoaFuncao${escapeHtml(matricula)}" name="funcao" required><option value="">Escolha</option><option value="MOTORISTA">Motorista</option><option value="AJUDANTE">Ajudante</option></select></div>
        <div class="col-6 col-md-2"><label class="form-check small mb-1"><input class="form-check-input" type="checkbox" name="recebe_alimentacao" checked> <span class="form-check-label">Recebe alimentação</span></label></div>
        <div class="col-12 col-md-2"><button class="btn btn-primary btn-sm w-100" type="submit">Cadastrar</button></div>
      </form>`;
      item.querySelector("select")?.focus();
    }

    async function ligarMatricula(id, matricula) {
      await req(`/api/admin/colaboradores/${encodeURIComponent(id)}`, {
        method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ matricula_ponto: String(matricula) }),
      });
    }

    async function ligarPendencias(botoes) {
      const lista = [...botoes];
      lista.forEach(botao => { botao.disabled = true; });
      const erros = [];
      for (const botao of lista) {
        try { await ligarMatricula(botao.dataset.ligarPendencia, botao.dataset.matricula); }
        catch (err) { erros.push(`${botao.dataset.matricula}: ${err.message}`); }
      }
      await syncColaboradores();
      const ok = lista.length - erros.length;
      colaboradoresResumo(erros.length ? `${ok} ligada(s); não ligou ${erros.join("; ")}` : `${ok} matrícula(s) do ponto ligada(s).`, erros.length ? "err" : "ok");
    }

    async function cadastrarPendencia(form) {
      if (!form.reportValidity()) return;
      const botao = form.querySelector("button[type=submit]");
      if (botao) botao.disabled = true;
      const corpo = {
        filial: form.dataset.filial,
        matricula_ponto: form.dataset.matricula,
        nome: form.elements.nome.value.trim(),
        funcao: form.elements.funcao.value,
        recebe_alimentacao: form.elements.recebe_alimentacao.checked,
      };
      try {
        const resposta = await req("/api/admin/colaboradores", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(corpo) });
        colaboradoresResumo(`${resposta.colaborador.nome} cadastrado.`, "ok");
        await syncColaboradores();
      } catch (err) {
        if (botao) botao.disabled = false;
        colaboradoresResumo(`Não cadastrou: ${err.message}`, "err");
      }
    }

    async function salvarColaborador(id) {
      const linha = document.querySelector(`tr[data-colaborador="${CSS.escape(String(id))}"]`);
      const original = colaboradoresUi.lista.find(item => String(item.id) === String(id));
      if (!linha || !original) return;
      const campos = {};
      linha.querySelectorAll("[data-campo]").forEach(el => {
        const valor = el.type === "checkbox" ? el.checked : el.value.trim();
        if (valor !== original[el.dataset.campo]) campos[el.dataset.campo] = valor;
      });
      if (original.funcao_a_confirmar && !("funcao" in campos)) campos.funcao = linha.querySelector('[data-campo="funcao"]').value;
      const botao = linha.querySelector("[data-salvar-colaborador]");
      if (botao) { botao.disabled = true; botao.textContent = "Salvando…"; }
      try {
        const resposta = await req(`/api/admin/colaboradores/${encodeURIComponent(id)}`, {
          method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(campos),
        });
        const indice = colaboradoresUi.lista.findIndex(item => String(item.id) === String(id));
        if (indice >= 0) colaboradoresUi.lista[indice] = resposta.colaborador;
        linha.outerHTML = colaboradorLinha(resposta.colaborador);
        colaboradoresResumo(`${resposta.colaborador.nome}: alterações salvas.`, "ok");
      } catch (err) {
        if (botao) { botao.disabled = false; botao.textContent = "Salvar"; }
        colaboradoresResumo(`Não salvou ${original.nome}: ${err.message}`, "err");
      }
    }

    async function exportarColaboradores() {
      const botao = document.getElementById("colaboradoresExportarBtn");
      const rotulo = botao?.innerHTML || "";
      if (botao) { botao.disabled = true; botao.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span>Gerando'; }
      try {
        updateTokens();
        const headers = {};
        if (state.tokens.api) headers["x-api-token"] = state.tokens.api;
        if (state.tokens.admin) headers["x-admin-token"] = state.tokens.admin;
        const response = await fetch(`${CONFIG.api}/api/admin/colaboradores/exportar?${colaboradoresFiltros()}`, { credentials: "same-origin", headers });
        if (!response.ok) {
          const payload = await response.json().catch(() => null);
          throw new Error(payload?.detail || `HTTP ${response.status}`);
        }
        const blob = await response.blob();
        const nome = (response.headers.get("content-disposition") || "").match(/filename="?([^";]+)"?/i)?.[1] || "colaboradores.csv";
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a"); link.href = url; link.download = nome; document.body.appendChild(link); link.click(); link.remove(); URL.revokeObjectURL(url);
        colaboradoresResumo("Planilha baixada.", "ok");
      } catch (err) {
        colaboradoresResumo(`Não consegui gerar a planilha: ${err.message}`, "err");
      } finally {
        if (botao) { botao.disabled = false; botao.innerHTML = rotulo; }
      }
    }

    function bindColaboradores() {
      if (colaboradoresUi.ligado) return;
      colaboradoresUi.ligado = true;
      document.getElementById("colaboradoresFiltros")?.addEventListener("submit", event => { event.preventDefault(); syncColaboradores(); });
      document.getElementById("colaboradoresFilial")?.addEventListener("change", () => syncColaboradores());
      document.getElementById("colaboradoresSituacao")?.addEventListener("change", () => syncColaboradores());
      document.getElementById("colaboradoresExportarBtn")?.addEventListener("click", exportarColaboradores);
      const pendencias = document.getElementById("colaboradoresPendencias");
      pendencias?.addEventListener("click", event => {
        const botao = event.target.closest("[data-cadastrar-pendencia]");
        if (botao) abrirCadastroPendencia(botao);
        const ligar = event.target.closest("[data-ligar-pendencia]");
        if (ligar) ligarPendencias([ligar]);
        if (event.target.closest("[data-ligar-todas]")) ligarPendencias(pendencias.querySelectorAll("[data-ligar-pendencia]"));
      });
      pendencias?.addEventListener("submit", event => {
        const form = event.target.closest("[data-nova-pessoa]");
        if (!form) return;
        event.preventDefault();
        cadastrarPendencia(form);
      });
      const tabela = document.getElementById("colaboradoresTabela");
      // Qualquer mudança na linha libera o "Salvar" daquela pessoa.
      tabela?.addEventListener("input", event => {
        const botao = event.target.closest("tr")?.querySelector("[data-salvar-colaborador]");
        if (botao) botao.disabled = false;
      });
      tabela?.addEventListener("change", event => {
        const botao = event.target.closest("tr")?.querySelector("[data-salvar-colaborador]");
        if (botao) botao.disabled = false;
      });
      tabela?.addEventListener("click", event => {
        const botao = event.target.closest("[data-salvar-colaborador]");
        if (botao) salvarColaborador(botao.dataset.salvarColaborador);
      });
    }
