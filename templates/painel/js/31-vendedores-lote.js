    // Usuários dos vendedores em lote (Operação > Usuários): um por setor do dSetores, só admin.
    const vendedoresLote = { setores: [], criados: [], carregado: false };

    function vendedoresLoteResumo(texto, tipo = "") {
      const alvo = document.getElementById("vendedoresLoteResumo");
      if (!alvo) return;
      alvo.textContent = texto || "";
      alvo.classList.toggle("text-danger", tipo === "err");
      alvo.classList.toggle("text-success", tipo === "ok");
    }

    function vendedoresLoteVisiveis() {
      const operacao = document.getElementById("vendedoresLoteOperacao")?.value || "";
      const existentes = document.getElementById("vendedoresLoteMostrarExistentes")?.checked;
      return vendedoresLote.setores.filter(s => (!operacao || s.filial === operacao) && (existentes || !s.ja_tem_usuario));
    }

    function vendedoresLoteMarcados() {
      return [...document.querySelectorAll("#vendedoresLoteTabela [data-carteira]:checked")].map(el => el.dataset.carteira);
    }

    function vendedoresLoteAtualizarBotao() {
      const total = vendedoresLoteMarcados().length;
      const botao = document.getElementById("vendedoresLoteCriarBtn");
      const resetar = Boolean(document.getElementById("vendedoresLoteResetarExistentes")?.checked);
      if (botao) {
        botao.disabled = !total;
        botao.innerHTML = `<i class="bi bi-person-plus me-1"></i>${total ? (resetar ? `Criar/resetar ${total} usuário(s)` : `Criar ${total} usuário(s)`) : "Criar usuários"}`;
      }
    }

    function renderVendedoresLote() {
      const tabela = document.getElementById("vendedoresLoteTabela");
      if (!tabela) return;
      const linhas = vendedoresLoteVisiveis();
      const senhaRevenda = Boolean(document.getElementById("vendedoresLoteSenhaRevenda")?.checked);
      const resetarExistentes = Boolean(document.getElementById("vendedoresLoteResetarExistentes")?.checked);
      tabela.innerHTML = linhas.length ? linhas.map(s => {
        const novo = !s.ja_tem_usuario;
        const situacao = novo
          ? '<span class="badge bg-success-subtle text-success-emphasis">Sem usuário</span>'
          : `<span class="badge bg-secondary-subtle text-secondary-emphasis">Já tem: ${escapeHtml(s.ja_tem_usuario)}</span>`;
        const marca = novo || resetarExistentes
          ? `<input class="form-check-input" type="checkbox" data-carteira="${escapeHtml(s.carteira)}" ${novo ? "checked" : ""} aria-label="${novo ? "Criar" : "Redefinir senha do"} usuário do setor ${escapeHtml(s.carteira)}">`
          : "";
        return `<tr><td class="ps-3">${marca}</td><td>${escapeHtml(s.operacao)}</td><td class="mono">${escapeHtml(s.setor)}</td><td class="mono">${escapeHtml(s.gv || "-")}</td><td class="mono">${escapeHtml(s.login)}</td><td>${escapeHtml(s.nome)}</td><td class="mono">${novo ? (senhaRevenda ? escapeHtml(s.senha_revenda) : '<span class="text-secondary">sorteada</span>') : ""}</td><td>${situacao}</td></tr>`;
      }).join("") : '<tr><td colspan="8" class="text-center py-3 text-secondary">Todos os setores desta operação já têm usuário.</td></tr>';
      const todos = document.getElementById("vendedoresLoteTodos");
      if (todos) todos.checked = linhas.some(s => !s.ja_tem_usuario);
      const semUsuario = vendedoresLote.setores.filter(s => !s.ja_tem_usuario).length;
      vendedoresLoteResumo(`${vendedoresLote.setores.length} setor(es) no dSetores; ${semUsuario} sem usuário.${resetarExistentes ? " Selecione também os existentes que devem ter a senha redefinida." : ""}`);
      vendedoresLoteAtualizarBotao();
    }

    async function carregarVendedoresLote() {
      vendedoresLoteResumo("Carregando setores…");
      try {
        const dados = await req("/api/admin/panel/users/vendedores-lote", { timeoutMs: 30000 });
        vendedoresLote.setores = dados.setores || [];
        vendedoresLote.carregado = true;
        const select = document.getElementById("vendedoresLoteOperacao");
        if (select) {
          const atual = select.value;
          const operacoes = [...new Map(vendedoresLote.setores.map(s => [s.filial, s.operacao])).entries()];
          select.innerHTML = '<option value="">Todas</option>' + operacoes.map(([filial, nome]) => `<option value="${escapeHtml(filial)}"${filial === atual ? " selected" : ""}>${escapeHtml(nome)}</option>`).join("");
        }
        renderVendedoresLote();
      } catch (err) {
        vendedoresLoteResumo(`Não consegui ler os setores: ${err.message}`, "err");
      }
    }

    function baixarSenhasVendedores() {
      if (!vendedoresLote.criados.length) return;
      const celula = valor => `"${String(valor ?? "").replace(/"/g, '""')}"`;
      const linhas = [["Login", "Nome", "Operação", "Carteira", "Senha"]]
        .concat(vendedoresLote.criados.map(c => [c.login, c.nome, c.operacao, c.carteira, c.senha_temporaria]));
      const texto = "﻿" + linhas.map(l => l.map(celula).join(";")).join("\r\n");
      const url = URL.createObjectURL(new Blob([texto], { type: "text/csv;charset=utf-8" }));
      const link = document.createElement("a");
      link.href = url;
      link.download = `usuarios_vendedores_${new Date().toISOString().slice(0, 10)}.csv`;
      document.body.appendChild(link); link.click(); link.remove();
      URL.revokeObjectURL(url);
    }

    async function criarVendedoresLote() {
      const carteiras = vendedoresLoteMarcados();
      if (!carteiras.length) return;
      const senhaRevenda = Boolean(document.getElementById("vendedoresLoteSenhaRevenda")?.checked);
      const resetarExistentes = Boolean(document.getElementById("vendedoresLoteResetarExistentes")?.checked);
      const acao = resetarExistentes ? "Criar ou redefinir" : "Criar";
      const aviso = resetarExistentes ? " Usuários existentes selecionados terão a senha substituída pelo padrão da revenda e setor." : "";
      if (!(await askConfirmation(`${acao} ${carteiras.length} usuário(s) de vendedor?${aviso} As senhas vêm numa planilha que só pode ser baixada agora, nesta tela.`))) return;
      const botao = document.getElementById("vendedoresLoteCriarBtn");
      if (botao) { botao.disabled = true; botao.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span>Criando'; }
      try {
        const resposta = await req("/api/admin/panel/users/vendedores-lote", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ carteiras, senha_revenda: senhaRevenda, resetar_existentes: resetarExistentes }), timeoutMs: 180000,
        });
        vendedoresLote.criados = [...(resposta.criados || []), ...(resposta.resetados || [])];
        document.getElementById("vendedoresLoteBaixarBtn")?.classList.toggle("d-none", !vendedoresLote.criados.length);
        baixarSenhasVendedores();
        await carregarVendedoresLote();
        if (typeof syncPanelUsers === "function") syncPanelUsers();
        const ignorados = resposta.ignorados || [];
        const extra = ignorados.length ? ` ${ignorados.length} ficaram de fora: ${ignorados.slice(0, 5).map(i => `${i.carteira} (${i.motivo})`).join("; ")}${ignorados.length > 5 ? "…" : ""}` : "";
        vendedoresLoteResumo(`${Number((resposta.criados || []).length)} criado(s) e ${Number((resposta.resetados || []).length)} redefinido(s); a planilha com as senhas foi baixada.${senhaRevenda ? " A senha da revenda é fixa." : " Quem recebeu senha sorteada troca no primeiro acesso."}${extra}`, ignorados.length ? "" : "ok");
      } catch (err) {
        vendedoresLoteResumo(`Não criou os usuários: ${err.message}`, "err");
        vendedoresLoteAtualizarBotao();
      }
    }

    document.addEventListener("click", event => {
      const abrir = event.target.closest("#vendedoresLoteAbrirBtn");
      if (abrir) {
        const corpo = document.getElementById("vendedoresLoteCorpo");
        const aberto = corpo && !corpo.classList.contains("d-none");
        corpo?.classList.toggle("d-none", aberto);
        abrir.setAttribute("aria-expanded", String(!aberto));
        abrir.innerHTML = aberto ? '<i class="bi bi-list-check me-1"></i>Ver setores' : '<i class="bi bi-chevron-up me-1"></i>Fechar';
        if (!aberto) carregarVendedoresLote();
        return;
      }
      if (event.target.closest("#vendedoresLoteCriarBtn")) criarVendedoresLote();
      if (event.target.closest("#vendedoresLoteBaixarBtn")) baixarSenhasVendedores();
    });

    document.addEventListener("change", event => {
      if (event.target.matches("#vendedoresLoteOperacao, #vendedoresLoteMostrarExistentes, #vendedoresLoteSenhaRevenda, #vendedoresLoteResetarExistentes")) {
        if (event.target.matches("#vendedoresLoteResetarExistentes") && event.target.checked) document.getElementById("vendedoresLoteMostrarExistentes").checked = true;
        const marcados = new Set(vendedoresLoteMarcados());
        renderVendedoresLote();
        if (event.target.matches("#vendedoresLoteSenhaRevenda, #vendedoresLoteResetarExistentes")) {
          document.querySelectorAll("#vendedoresLoteTabela [data-carteira]").forEach(el => { el.checked = marcados.has(el.dataset.carteira); });
          vendedoresLoteAtualizarBotao();
        }
      }
      if (event.target.matches("#vendedoresLoteTodos")) {
        document.querySelectorAll("#vendedoresLoteTabela [data-carteira]").forEach(el => { el.checked = event.target.checked; });
        vendedoresLoteAtualizarBotao();
      }
      if (event.target.matches("#vendedoresLoteTabela [data-carteira]")) vendedoresLoteAtualizarBotao();
    });

    // Mesma regra de visibilidade do quadro "Usuários do painel" (só admin), que o núcleo controla.
    (function acompanharQuadroDeUsuarios() {
      const usuarios = document.getElementById("panelUsersPanel");
      const lote = document.getElementById("vendedoresLotePanel");
      if (!usuarios || !lote) return;
      const copiar = () => { lote.style.display = usuarios.style.display; };
      copiar();
      new MutationObserver(copiar).observe(usuarios, { attributes: true, attributeFilter: ["style", "class", "hidden"] });
    })();
