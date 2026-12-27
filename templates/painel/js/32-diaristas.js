    // Entrega > Diaristas: cadastro com contato, lançamentos, recibos, refeições e limites do mês, por operação.
    const diaristasUi = { dados: null, ligado: false, chamada: 0, aba: "lancar", filial: "", dia: "", mes: "", diaDoMes: "", setor: "201", conta: "4110704", pessoas: [], repetidos: "", config: null, meta: null, busca: "", pessoa: { id: 0, nome: "", telefone: "", funcao_id: "", observacao: "" } };
    const DIARISTAS_ABAS = { lancar: "Lançar", recibos: "Recibos", refeicoes: "Refeições", mes: "Visão mensal", cadastro: "Cadastro", config: "Configurações" };

    function diaristasReais(valor) {
      return Number(valor || 0).toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
    }

    function diaristasIso(somarDias = 0) {
      const dia = new Date();
      dia.setDate(dia.getDate() + somarDias);
      return `${dia.getFullYear()}-${String(dia.getMonth() + 1).padStart(2, "0")}-${String(dia.getDate()).padStart(2, "0")}`;
    }

    function diaristasDataBr(iso) {
      return String(iso || "").split("-").reverse().join("/");
    }

    function diaristasAviso(texto, tipo = "") {
      const alvo = document.getElementById("diaristasStatus");
      if (!alvo) return;
      alvo.textContent = texto || "";
      alvo.className = `small mb-2 ${tipo === "err" ? "diaristas-erro" : tipo === "ok" ? "diaristas-ok" : "text-secondary"}`;
    }

    function diaristasSoma(lista) {
      const soma = campo => lista.reduce((total, item) => total + Number(item[campo] || 0), 0);
      const diarias = soma("valor"); const refeicoes = soma("valor_almoco") + soma("valor_jantar");
      return { diarias, refeicoes, total: diarias + refeicoes, almocos: lista.filter(item => item.almoco).length, jantares: lista.filter(item => item.jantar).length };
    }

    function diaristasDoDia(dia) {
      return (diaristasUi.dados?.lancamentos || []).filter(item => item.data === dia);
    }

    function diaristasPlural(total, um, varios) {
      return `${total} ${total === 1 ? um : varios}`;
    }

    function diaristasPessoaVazia() {
      return { nome: "", funcao_id: diaristasUi.dados?.config.funcoes.find(item => item.id === "ajudante")?.id || diaristasUi.dados?.config.funcoes[0]?.id || "" };
    }

    async function carregarDiaristas() {
      const chamada = ++diaristasUi.chamada;
      diaristasAviso("Carregando...");
      try {
        const query = new URLSearchParams({ competencia: diaristasUi.mes });
        if (diaristasUi.filial) query.set("filial", diaristasUi.filial);
        const dados = await req(`/api/admin/diaristas?${query}`);
        // Trocaram a operação ou o mês enquanto esta resposta vinha.
        if (chamada !== diaristasUi.chamada) return;
        const outraOperacao = diaristasUi.dados?.filial !== dados.filial;
        diaristasUi.dados = dados;
        if (outraOperacao) { diaristasUi.pessoa = diaristasCadastroVazio(); diaristasUi.meta = null; }
        diaristasUi.filial = dados.filial;
        try { localStorage.setItem("diaristas-filial", dados.filial); } catch (_) {}
        if (outraOperacao || !diaristasUi.config) diaristasUi.config = JSON.parse(JSON.stringify(dados.config));
        // Função que não existe nesta operação volta para a padrão.
        const validas = new Set(dados.config.funcoes.map(item => item.id));
        if (!diaristasUi.pessoas.length) diaristasUi.pessoas = [diaristasPessoaVazia()];
        diaristasUi.pessoas.forEach(pessoa => { if (!validas.has(pessoa.funcao_id)) pessoa.funcao_id = diaristasPessoaVazia().funcao_id; });
        diaristasAviso("");
        renderDiaristas();
      } catch (error) {
        if (chamada === diaristasUi.chamada) diaristasAviso(error.message || "Não foi possível carregar os diaristas.", "err");
      }
    }

    function syncDiaristas() {
      if (!diaristasUi.dia) diaristasUi.dia = diaristasIso(1);
      if (!diaristasUi.filial) {
        // Volta na última operação usada, se este usuário ainda tiver acesso a ela.
        let ultima = "";
        try { ultima = localStorage.getItem("diaristas-filial") || ""; } catch (_) {}
        if (ultima && ((state.panel.operacoes || []).some(item => item === "*" || item === ultima))) diaristasUi.filial = ultima;
      }
      if (!diaristasUi.mes) diaristasUi.mes = diaristasUi.dia.slice(0, 7);
      return carregarDiaristas();
    }

    // As telas de um dia precisam do mês dele carregado.
    function mostrarDiaristasDoDia() {
      const mes = diaristasUi.dia.slice(0, 7);
      if (diaristasUi.mes === mes && diaristasUi.dados?.competencia === mes) { renderDiaristas(); return Promise.resolve(); }
      diaristasUi.mes = mes; diaristasUi.diaDoMes = "";
      return carregarDiaristas();
    }

    function setDiaristasAba(aba) {
      diaristasUi.aba = aba;
      diaristasAviso("");
      if (["mes", "cadastro", "config"].includes(aba)) { renderDiaristas(); return Promise.resolve(); }
      return mostrarDiaristasDoDia();
    }

    function diaristasLimiteHtml(titulo, gasto, limite) {
      const pct = limite > 0 ? gasto / limite * 100 : 0;
      const tom = pct >= 95 ? "perigo" : pct >= 80 ? "atencao" : "";
      return `<div class="diaristas-limite ${tom}"><div><span>${titulo}</span><strong>${diaristasReais(gasto)}</strong></div><div class="diaristas-trilho" role="img" aria-label="${pct.toFixed(0)}% da meta"><i style="width:${Math.min(pct, 100)}%"></i></div><small>${limite > 0 ? `${pct.toFixed(0)}% de ${diaristasReais(limite)}${pct > 100 ? ` · passou ${diaristasReais(gasto - limite)}` : ""}` : "Sem meta definida"}</small></div>`;
    }

    // Vale a meta do próprio mês ou, se não houver, a do último mês definido antes dele.
    function diaristasMetaDoMes(mes) {
      const { config, metas } = diaristasUi.dados;
      const { competencia = "", limite_diarias, limite_alimentacao } = metas.filter(meta => meta.competencia <= mes).pop() || config;
      return { definida: competencia, limite_diarias, limite_alimentacao };
    }

    function diaristasMesBr(mes) {
      return String(mes || "").split("-").reverse().join("/");
    }

    function renderDiaristasLimites() {
      const { lancamentos, competencia } = diaristasUi.dados;
      const meta = diaristasMetaDoMes(competencia);
      const soma = diaristasSoma(lancamentos);
      document.getElementById("diaristasLimites").innerHTML = diaristasLimiteHtml("Diárias no mês", soma.diarias, meta.limite_diarias) + diaristasLimiteHtml("Alimentação no mês", soma.refeicoes, meta.limite_alimentacao)
        + `<div class="diaristas-limite"><div><span>Total de ${competencia.split("-").reverse().join("/")}</span><strong>${diaristasReais(soma.total)}</strong></div><small>${diaristasPlural(lancamentos.length, "diária", "diárias")} · ${diaristasPlural(soma.almocos + soma.jantares, "refeição", "refeições")}</small></div>`;
    }

    function renderDiaristas() {
      const dados = diaristasUi.dados;
      if (!dados) return;
      if (!dados.pode_configurar && diaristasUi.aba === "config") diaristasUi.aba = "lancar";
      const operacao = document.getElementById("diaristasFilial");
      operacao.innerHTML = dados.filiais.map(item => `<option value="${escapeHtml(item.codigo)}"${item.codigo === dados.filial ? " selected" : ""}>${escapeHtml(item.nome)}</option>`).join("");
      operacao.disabled = dados.filiais.length < 2;
      document.getElementById("diaristasAbas").innerHTML = Object.entries(DIARISTAS_ABAS).filter(([aba]) => aba !== "config" || dados.pode_configurar)
        .map(([aba, nome]) => `<button type="button" class="${aba === diaristasUi.aba ? "is-active" : ""}" data-diaristas-aba="${aba}" aria-pressed="${aba === diaristasUi.aba}">${nome}</button>`).join("");
      renderDiaristasLimites();
      document.getElementById("diaristasConteudo").innerHTML = { lancar: diaristasLancarHtml, recibos: diaristasRecibosHtml, refeicoes: diaristasRefeicoesHtml, mes: diaristasMesHtml, cadastro: diaristasCadastroHtml, config: diaristasConfigHtml }[diaristasUi.aba]();
      if (diaristasUi.aba === "lancar") renderDiaristasTotalDoLancamento();
    }

    function diaristasEscolherDiaHtml(extra = "") {
      return `<div class="row g-2 align-items-end mb-3"><div class="col-12 col-sm-5 col-lg-3"><label class="form-label small mb-1" for="diaristasDia">Dia</label><input class="form-control" type="date" id="diaristasDia" value="${escapeHtml(diaristasUi.dia)}"></div>${extra}</div>`;
    }

    function diaristasVazioHtml(texto) {
      return `<div class="diaristas-vazio"><i class="bi bi-person-badge" aria-hidden="true"></i><strong>${texto}</strong><button class="btn btn-outline-primary btn-sm" type="button" data-diaristas-aba="lancar">Lançar diaristas</button></div>`;
    }

    // ------------------------------------------------------------------ lançar
    function diaristasLancarHtml() {
      const { config, contas, setores, pessoas } = diaristasUi.dados;
      const jaLancados = diaristasDoDia(diaristasUi.dia);
      const opcoes = (lista, atual) => lista.map(item => `<option value="${escapeHtml(item.codigo)}"${item.codigo === atual ? " selected" : ""}>${escapeHtml(item.rotulo)}</option>`).join("");
      return `<form id="diaristasForm" autocomplete="off"><div class="row g-2 mb-3">
          <div class="col-12 col-md-4 col-lg-3"><label class="form-label small mb-1" for="diaristasDia">Dia da diária</label><input class="form-control" type="date" id="diaristasDia" required value="${escapeHtml(diaristasUi.dia)}"></div>
          <div class="col-4 col-md-2"><label class="form-label small mb-1" for="diaristasSetor">Setor</label><select class="form-select" id="diaristasSetor">${opcoes(setores.map(item => ({ codigo: item, rotulo: item })), diaristasUi.setor)}</select></div>
          <div class="col-8 col-md-6 col-lg-7"><label class="form-label small mb-1" for="diaristasConta">Conta</label><select class="form-select" id="diaristasConta">${opcoes(contas.map(item => ({ codigo: item.codigo, rotulo: `${item.codigo} – ${item.nome}` })), diaristasUi.conta)}</select></div></div>
        ${jaLancados.length ? `<p class="small text-secondary mb-2">Já há ${diaristasPlural(jaLancados.length, "diarista lançado", "diaristas lançados")} em ${diaristasDataBr(diaristasUi.dia)}: ${jaLancados.map(item => escapeHtml(item.nome)).join(", ")}.</p>` : ""}
        <datalist id="diaristasNomes">${pessoas.map(pessoa => `<option value="${escapeHtml(pessoa.nome)}">${escapeHtml(diaristasTelefone(pessoa.telefone))}</option>`).join("")}</datalist>
        <div id="diaristasPessoas">${diaristasUi.pessoas.map((pessoa, indice) => `<div class="diaristas-pessoa" data-indice="${indice}">
          <div><label class="form-label small mb-1" for="diaristasNome${indice}">Nome completo</label><input class="form-control" id="diaristasNome${indice}" data-campo="nome" list="diaristasNomes" maxlength="120" value="${escapeHtml(pessoa.nome)}"></div>
          <div><label class="form-label small mb-1" for="diaristasFuncao${indice}">Função</label><select class="form-select" id="diaristasFuncao${indice}" data-campo="funcao_id">${opcoes(config.funcoes.map(item => ({ codigo: item.id, rotulo: `${item.nome} · ${diaristasReais(item.valor)}` })), pessoa.funcao_id)}</select></div>
          <button class="btn btn-outline-secondary" type="button" data-diaristas-remover="${indice}" aria-label="Remover linha ${indice + 1}"${diaristasUi.pessoas.length === 1 ? " disabled" : ""}><i class="bi bi-x-lg" aria-hidden="true"></i></button><p class="diaristas-obs" role="status">${escapeHtml(diaristasNoCadastro(pessoa.nome)?.observacao || "")}</p></div>`).join("")}</div>
        <button class="btn btn-outline-primary btn-sm" type="button" id="diaristasAdicionar"><i class="bi bi-plus-lg me-1" aria-hidden="true"></i>Adicionar diarista</button>
        <p class="form-text mt-2 mb-0">Escolha um nome do cadastro ou digite um novo: ele entra no cadastro sozinho.</p>
        ${diaristasUi.repetidos ? `<div class="diaristas-repetido mt-3" role="alert"><span>${escapeHtml(diaristasUi.repetidos)} Lançar mesmo assim?</span><button class="btn btn-outline-primary btn-sm" type="button" id="diaristasConfirmar">Lançar mesmo assim</button></div>` : ""}
        <div class="diaristas-rodape"><div><span class="small text-secondary">Total deste lançamento</span><strong id="diaristasTotal"></strong></div><button class="btn btn-primary" type="submit" id="diaristasSalvar">Salvar lançamento</button></div></form>`;
    }

    function renderDiaristasTotalDoLancamento() {
      const alvo = document.getElementById("diaristasTotal"); if (!alvo) return;
      const valores = Object.fromEntries(diaristasUi.dados.config.funcoes.map(item => [item.id, item.valor]));
      const comNome = diaristasUi.pessoas.filter(pessoa => pessoa.nome.trim());
      alvo.textContent = `${diaristasReais(comNome.reduce((total, pessoa) => total + Number(valores[pessoa.funcao_id] || 0), 0))} · ${diaristasPlural(comNome.length, "diarista", "diaristas")}`;
    }

    async function salvarDiaristas(confirmar = false) {
      const pessoas = diaristasUi.pessoas.filter(pessoa => pessoa.nome.trim());
      if (!pessoas.length) { diaristasAviso("Preencha pelo menos um nome.", "err"); document.querySelector("#diaristasPessoas input")?.focus(); return; }
      const botao = document.getElementById("diaristasSalvar"); botao.disabled = true;
      const dia = diaristasUi.dia;
      try {
        const resposta = await req("/api/admin/diaristas/lancamentos", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ filial: diaristasUi.filial, data: dia, setor: diaristasUi.setor, conta: diaristasUi.conta, pessoas, confirmar_repetidos: confirmar }) });
        diaristasUi.pessoas = []; diaristasUi.repetidos = "";
        await carregarDiaristas();
        diaristasAviso(`${diaristasPlural(resposta.lancados, "diarista lançado", "diaristas lançados")} em ${diaristasDataBr(dia)}.${resposta.novos_no_cadastro ? ` ${diaristasPlural(resposta.novos_no_cadastro, "nome novo entrou", "nomes novos entraram")} no cadastro, ainda sem contato.` : ""}`, "ok");
      } catch (error) {
        botao.disabled = false;
        if (String(error.message).includes("diária nesta data")) { diaristasUi.repetidos = error.message; diaristasAviso(""); renderDiaristas(); document.getElementById("diaristasConfirmar")?.focus(); }
        else diaristasAviso(error.message || "Não foi possível salvar.", "err");
      }
    }

    // ----------------------------------------------------------------- recibos
    function diaristasPessoaHtml(item) {
      return `<div class="diaristas-quem"><strong>${escapeHtml(item.nome)}</strong><small>${escapeHtml(item.funcao)} · setor ${escapeHtml(item.setor)} · conta ${escapeHtml(item.conta)}</small></div>`;
    }

    function diaristasRecibosHtml() {
      const lista = diaristasDoDia(diaristasUi.dia);
      const botao = `<div class="col-12 col-sm-auto"><button class="btn btn-primary" type="button" id="diaristasPdfDia"${lista.length ? "" : " disabled"}><i class="bi bi-file-earmark-pdf me-1" aria-hidden="true"></i>Baixar recibos do dia</button></div>`;
      return diaristasEscolherDiaHtml(botao) + (lista.length
        ? `<div class="diaristas-lista">${lista.map(item => `<div class="diaristas-linha">${diaristasPessoaHtml(item)}<strong class="mono">${diaristasReais(item.valor)}</strong><div class="diaristas-acoes"><button class="btn btn-outline-primary btn-sm" type="button" data-diaristas-pdf="${item.id}" aria-label="Baixar recibo de ${escapeHtml(item.nome)}">Recibo</button><button class="btn btn-outline-secondary btn-sm" type="button" data-diaristas-excluir="${item.id}" aria-label="Excluir a diária de ${escapeHtml(item.nome)}"><i class="bi bi-trash" aria-hidden="true"></i></button></div></div>`).join("")}</div><p class="small text-secondary mt-2 mb-0">${diaristasPlural(lista.length, "diarista", "diaristas")} · ${diaristasReais(diaristasSoma(lista).diarias)}</p>`
        : diaristasVazioHtml(`Nenhum diarista em ${diaristasDataBr(diaristasUi.dia)}.`));
    }

    async function baixarRecibosDiaristas(botao, lancamentoId = "") {
      const query = new URLSearchParams({ filial: diaristasUi.filial, data: diaristasUi.dia });
      if (lancamentoId) query.set("lancamento_id", lancamentoId);
      const headers = {};
      if (state.tokens.api) headers["x-api-token"] = state.tokens.api;
      if (state.tokens.admin) headers["x-admin-token"] = state.tokens.admin;
      botao.disabled = true;
      try {
        const response = await fetch(`${CONFIG.api}/api/admin/diaristas/recibos?${query}`, { credentials: "same-origin", headers });
        if (!response.ok) throw new Error((await response.json().catch(() => null))?.detail || `HTTP ${response.status}`);
        const nome = (response.headers.get("content-disposition") || "").match(/filename="?([^";]+)"?/i)?.[1] || "recibos.pdf";
        const url = URL.createObjectURL(await response.blob());
        const link = document.createElement("a"); link.href = url; link.download = nome; document.body.appendChild(link); link.click(); link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1500);
        diaristasAviso("Recibo baixado.", "ok");
      } catch (error) { diaristasAviso(`Não foi possível gerar o recibo: ${error.message}`, "err"); }
      finally { botao.disabled = false; }
    }

    async function excluirDiarista(id) {
      const item = diaristasUi.dados.lancamentos.find(lancamento => String(lancamento.id) === String(id));
      if (!item || !await askConfirmation(`Excluir a diária de ${item.nome} em ${diaristasDataBr(item.data)}? As refeições marcadas também saem da conta.`)) return;
      try {
        await req(`/api/admin/diaristas/lancamentos/${id}`, { method: "DELETE" });
        await carregarDiaristas();
        diaristasAviso(`Diária de ${item.nome} excluída.`, "ok");
      } catch (error) { diaristasAviso(error.message || "Não foi possível excluir.", "err"); }
    }

    // --------------------------------------------------------------- refeições
    function diaristasResumoRefeicoes(lista) {
      const soma = diaristasSoma(lista);
      return `${diaristasPlural(soma.almocos, "almoço", "almoços")} · ${diaristasPlural(soma.jantares, "jantar", "jantares")} · ${diaristasReais(soma.refeicoes)}`;
    }

    function diaristasRefeicoesHtml() {
      const lista = diaristasDoDia(diaristasUi.dia); const { config } = diaristasUi.dados;
      const caixa = (item, campo, nome, preco) => `<label class="diaristas-refeicao"><input class="form-check-input" type="checkbox" data-refeicao="${campo}"${item[campo] ? " checked" : ""} aria-label="${nome} de ${escapeHtml(item.nome)}"><span>${nome}</span><small>${diaristasReais(item[campo] ? item[`valor_${campo}`] : preco)}</small></label>`;
      return diaristasEscolherDiaHtml() + (lista.length
        ? `<div class="diaristas-lista">${lista.map(item => `<div class="diaristas-linha" data-lancamento="${item.id}">${diaristasPessoaHtml(item)}${caixa(item, "almoco", "Almoço", config.valor_almoco)}${caixa(item, "jantar", "Jantar", config.valor_jantar)}</div>`).join("")}</div><p class="small text-secondary mt-2 mb-0"><span id="diaristasResumoRefeicoes">${diaristasResumoRefeicoes(lista)}</span> · cada marcação é salva na hora.</p>`
        : diaristasVazioHtml(`Nenhum diarista em ${diaristasDataBr(diaristasUi.dia)}.`));
    }

    async function marcarRefeicaoDiarista(linha) {
      const caixas = [...linha.querySelectorAll("[data-refeicao]")];
      const id = linha.dataset.lancamento;
      const indice = diaristasUi.dados.lancamentos.findIndex(item => String(item.id) === id);
      const antes = diaristasUi.dados.lancamentos[indice];
      caixas.forEach(caixa => { caixa.disabled = true; });
      try {
        const { lancamento } = await req(`/api/admin/diaristas/lancamentos/${id}/refeicoes`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(Object.fromEntries(caixas.map(caixa => [caixa.dataset.refeicao, caixa.checked]))) });
        const atual = diaristasUi.dados.lancamentos.findIndex(item => String(item.id) === id);
        if (atual >= 0) diaristasUi.dados.lancamentos[atual] = lancamento;
        renderDiaristasLimites();
        const resumo = document.getElementById("diaristasResumoRefeicoes");
        if (resumo) resumo.textContent = diaristasResumoRefeicoes(diaristasDoDia(diaristasUi.dia));
        diaristasAviso("");
      } catch (error) {
        caixas.forEach(caixa => { caixa.checked = Boolean(antes?.[caixa.dataset.refeicao]); });
        diaristasAviso(`A refeição não foi salva: ${error.message}`, "err");
      } finally { caixas.forEach(caixa => { caixa.disabled = false; }); }
    }

    // ------------------------------------------------------------ visão mensal
    function diaristasMesHtml() {
      const { lancamentos } = diaristasUi.dados;
      const dias = [...new Set(lancamentos.map(item => item.data))].sort().map(dia => ({ dia, total: diaristasSoma(diaristasDoDia(dia)).total }));
      const maior = Math.max(...dias.map(item => item.total), 1);
      if (!dias.some(item => item.dia === diaristasUi.diaDoMes)) diaristasUi.diaDoMes = "";
      const lista = diaristasUi.diaDoMes ? diaristasDoDia(diaristasUi.diaDoMes) : []; const soma = diaristasSoma(lista);
      const filtro = `<div class="row g-2 align-items-end mb-3"><div class="col-12 col-sm-5 col-lg-3"><label class="form-label small mb-1" for="diaristasMes">Mês</label><input class="form-control" type="month" id="diaristasMes" value="${escapeHtml(diaristasUi.mes)}"></div></div>`;
      if (!dias.length) return filtro + diaristasVazioHtml("Nenhum diarista neste mês.");
      return `${filtro}<h3 class="h6 fw-bold mb-2">Gasto por dia</h3><div class="diaristas-barras">${dias.map(item => `<button type="button" class="${item.dia === diaristasUi.diaDoMes ? "is-active" : ""}" data-diaristas-dia="${item.dia}" aria-pressed="${item.dia === diaristasUi.diaDoMes}" aria-label="${diaristasDataBr(item.dia)}: ${diaristasReais(item.total)}"><em>${Math.round(item.total).toLocaleString("pt-BR")}</em><span><i style="height:${Math.max(item.total / maior * 100, 4)}%"></i></span><b>${Number(item.dia.slice(8))}</b></button>`).join("")}</div>
        ${diaristasUi.diaDoMes ? `<div class="d-flex flex-wrap justify-content-between gap-2 mt-3 mb-2"><h3 class="h6 fw-bold m-0">${diaristasDataBr(diaristasUi.diaDoMes)}</h3><span class="small text-secondary">Diárias ${diaristasReais(soma.diarias)} · Alimentação ${diaristasReais(soma.refeicoes)}</span></div><div class="diaristas-lista">${lista.map(item => `<div class="diaristas-linha">${diaristasPessoaHtml(item)}<strong class="mono">${diaristasReais(item.valor)}</strong><small class="text-secondary">${[item.almoco && "Almoço", item.jantar && "Jantar"].filter(Boolean).join(" e ") || "Sem refeição"}</small></div>`).join("")}</div>` : '<p class="small text-secondary mt-3 mb-0">Em reais, diárias e alimentação somadas. Clique num dia para ver quem trabalhou.</p>'}`;
    }

    // ---------------------------------------------------------------- cadastro
    function diaristasSemAcento(texto) {
      return String(texto || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().trim().replace(/\s+/g, " ");
    }

    function diaristasTelefone(numeros) {
      const n = String(numeros || "");
      return n ? `(${n.slice(0, 2)}) ${n.slice(2, -4)}-${n.slice(-4)}` : "";
    }

    function diaristasCadastroVazio() {
      return { id: 0, nome: "", telefone: "", funcao_id: "", observacao: "" };
    }

    function diaristasCadastroHtml() {
      const { config, pessoas } = diaristasUi.dados; const atual = diaristasUi.pessoa; const semContato = pessoas.filter(pessoa => !pessoa.telefone).length;
      return `<form id="diaristasCadastroForm" autocomplete="off" class="diaristas-cadastro"><h3 class="h6 fw-bold mb-2">${atual.id ? "Alterar diarista" : "Novo diarista"}</h3><div class="row g-2 align-items-end">
          <div class="col-12 col-lg-5"><label class="form-label small mb-1" for="diaristasCadNome">Nome completo</label><input class="form-control" id="diaristasCadNome" data-cadastro="nome" maxlength="120" required value="${escapeHtml(atual.nome)}"></div>
          <div class="col-12 col-sm-6 col-lg-4"><label class="form-label small mb-1" for="diaristasCadTelefone">WhatsApp ou telefone</label><input class="form-control" id="diaristasCadTelefone" data-cadastro="telefone" type="tel" inputmode="tel" maxlength="30" placeholder="(83) 99999-9999" value="${escapeHtml(atual.telefone)}"></div>
          <div class="col-12 col-sm-6 col-lg-3"><label class="form-label small mb-1" for="diaristasCadFuncao">Função habitual</label><select class="form-select" id="diaristasCadFuncao" data-cadastro="funcao_id"><option value="">Sem função</option>${config.funcoes.map(item => `<option value="${escapeHtml(item.id)}"${item.id === atual.funcao_id ? " selected" : ""}>${escapeHtml(item.nome)}</option>`).join("")}</select></div>
          <div class="col-12 col-lg-10"><label class="form-label small mb-1" for="diaristasCadObservacao">Observação</label><textarea class="form-control" id="diaristasCadObservacao" data-cadastro="observacao" rows="2" maxlength="500" placeholder="Ex.: só pode de manhã, tem CNH D">${escapeHtml(atual.observacao)}</textarea></div>
          <div class="col-12 col-lg-2 d-flex gap-2"><button class="btn btn-primary flex-fill" type="submit" id="diaristasCadSalvar">${atual.id ? "Salvar" : "Cadastrar"}</button>${atual.id ? '<button class="btn btn-outline-secondary" type="button" id="diaristasCadCancelar">Cancelar</button>' : ""}</div></div></form>
        ${pessoas.length ? `<div class="d-flex flex-wrap justify-content-between align-items-end gap-2 mb-2"><div class="diaristas-busca"><label class="form-label small mb-1" for="diaristasBusca">Buscar</label><input class="form-control" type="search" id="diaristasBusca" placeholder="Nome, telefone ou observação" value="${escapeHtml(diaristasUi.busca)}"></div><span class="small text-secondary">${diaristasPlural(pessoas.length, "diarista", "diaristas")}${semContato ? ` · ${semContato} sem contato` : ""}</span></div><div class="diaristas-lista" id="diaristasCadLista">${diaristasCadastroLinhas()}</div>`
        : '<div class="diaristas-vazio"><i class="bi bi-person-badge" aria-hidden="true"></i><strong>Nenhum diarista no cadastro desta operação.</strong><span class="small text-secondary">Cadastre acima ou lance uma diária: o nome entra sozinho.</span></div>'}`;
    }

    function diaristasCadastroLinhas() {
      const { config, pessoas } = diaristasUi.dados; const texto = diaristasSemAcento(diaristasUi.busca); const numeros = texto.replace(/\D/g, "");
      const funcoes = Object.fromEntries(config.funcoes.map(item => [item.id, item.nome]));
      const achadas = pessoas.filter(pessoa => !texto || diaristasSemAcento(pessoa.nome).includes(texto) || diaristasSemAcento(pessoa.observacao).includes(texto) || (numeros && pessoa.telefone.includes(numeros)));
      if (!achadas.length) return '<div class="diaristas-linha text-secondary">Ninguém encontrado com essa busca.</div>';
      return achadas.map(pessoa => {
        const nome = escapeHtml(pessoa.nome); const fone = diaristasTelefone(pessoa.telefone);
        const historico = pessoa.diarias ? `${diaristasPlural(pessoa.diarias, "diária", "diárias")}, última em ${diaristasDataBr(pessoa.ultima)}` : "nenhuma diária ainda";
        return `<div class="diaristas-linha"><div class="diaristas-quem"><strong>${nome}</strong><small>${funcoes[pessoa.funcao_id] ? `${escapeHtml(funcoes[pessoa.funcao_id])} · ` : ""}${historico}</small>${pessoa.observacao ? `<p class="diaristas-obs">${escapeHtml(pessoa.observacao)}</p>` : ""}</div>
          ${fone ? `<a class="diaristas-fone" href="tel:+55${pessoa.telefone}" aria-label="Ligar para ${nome}: ${fone}">${fone}</a>` : `<button class="btn btn-link btn-sm diaristas-fone" type="button" data-diaristas-editar="${pessoa.id}" data-campo-foco="Telefone" aria-label="Adicionar contato de ${nome}">Adicionar contato</button>`}
          <div class="diaristas-acoes">${pessoa.telefone.length === 11 ? `<a class="btn btn-outline-primary btn-sm" href="https://wa.me/55${pessoa.telefone}" target="_blank" rel="noopener noreferrer" aria-label="Abrir o WhatsApp de ${nome}"><i class="bi bi-whatsapp" aria-hidden="true"></i></a>` : ""}<button class="btn btn-outline-secondary btn-sm" type="button" data-diaristas-editar="${pessoa.id}" aria-label="Alterar ${nome}"><i class="bi bi-pencil" aria-hidden="true"></i></button><button class="btn btn-outline-secondary btn-sm" type="button" data-diaristas-tirar="${pessoa.id}" aria-label="Remover ${nome} do cadastro"><i class="bi bi-trash" aria-hidden="true"></i></button></div></div>`;
      }).join("");
    }

    function editarCadastroDiarista(id, foco = "Nome") {
      const pessoa = diaristasUi.dados.pessoas.find(item => String(item.id) === String(id));
      diaristasUi.pessoa = pessoa ? { id: pessoa.id, nome: pessoa.nome, telefone: diaristasTelefone(pessoa.telefone), funcao_id: pessoa.funcao_id, observacao: pessoa.observacao } : diaristasCadastroVazio();
      diaristasAviso(""); renderDiaristas();
      document.getElementById(`diaristasCad${foco}`)?.focus();
    }

    async function salvarCadastroDiarista() {
      const { id, ...dados } = diaristasUi.pessoa; const botao = document.getElementById("diaristasCadSalvar"); botao.disabled = true;
      try {
        const { pessoa } = await req(`/api/admin/diaristas/pessoas${id ? `/${id}` : ""}`, { method: id ? "PUT" : "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(id ? dados : { filial: diaristasUi.filial, ...dados }) });
        diaristasUi.pessoa = diaristasCadastroVazio();
        await carregarDiaristas();
        diaristasAviso(`${pessoa.nome} ${id ? "atualizado" : "entrou"} no cadastro.`, "ok");
        document.getElementById("diaristasCadNome")?.focus();
      } catch (error) { diaristasAviso(error.message || "Não foi possível salvar.", "err"); botao.disabled = false; }
    }

    async function removerCadastroDiarista(id) {
      const pessoa = diaristasUi.dados.pessoas.find(item => String(item.id) === String(id));
      if (!pessoa || !await askConfirmation(`Remover ${pessoa.nome} e o contato do cadastro? As diárias e os recibos já lançados continuam.`)) return;
      try {
        await req(`/api/admin/diaristas/pessoas/${id}`, { method: "DELETE" });
        if (diaristasUi.pessoa.id === pessoa.id) diaristasUi.pessoa = diaristasCadastroVazio();
        await carregarDiaristas();
        diaristasAviso(`${pessoa.nome} saiu do cadastro.`, "ok");
      } catch (error) { diaristasAviso(error.message || "Não foi possível remover.", "err"); }
    }

    function diaristasNoCadastro(nome) {
      return diaristasUi.dados.pessoas.find(item => diaristasSemAcento(item.nome) === diaristasSemAcento(nome));
    }

    // Nome do cadastro no lançamento já traz a função habitual e a observação da pessoa.
    function usarCadastroNoLancamento(linha, pessoa) {
      const cadastro = diaristasNoCadastro(pessoa.nome);
      linha.querySelector(".diaristas-obs").textContent = cadastro?.observacao || "";
      const funcao = linha.querySelector('[data-campo="funcao_id"]');
      if (!cadastro?.funcao_id || ![...funcao.options].some(opcao => opcao.value === cadastro.funcao_id)) return;
      funcao.value = cadastro.funcao_id; pessoa.funcao_id = cadastro.funcao_id;
    }

    // ----------------------------------------------------------- configurações
    function diaristasConfigHtml() {
      const config = diaristasUi.config; const nome = diaristasUi.dados.filiais.find(item => item.codigo === diaristasUi.filial)?.nome || "";
      const campo = (id, rotulo, valor, max) => `<div class="col-6 col-lg-3"><label class="form-label small mb-1" for="diaristasCfg_${id}">${rotulo}</label><input class="form-control" type="number" min="0" max="${max}" step="0.01" inputmode="decimal" id="diaristasCfg_${id}" data-config="${id}" value="${escapeHtml(String(valor))}"></div>`;
      return `${diaristasMetasHtml(nome)}<form id="diaristasConfigForm"><h3 class="h6 fw-bold mb-1">Valores e recibo</h3><p class="small text-secondary">Vale só para ${escapeHtml(nome)}. Mudar um valor não altera o que já foi lançado.${diaristasUi.dados.config.salva ? "" : " Ainda com os valores padrão: confira e salve."}</p>
        <h3 class="h6 fw-bold">Funções e diárias</h3><div id="diaristasFuncoes">${config.funcoes.map((item, indice) => `<div class="diaristas-pessoa" data-funcao="${indice}"><div><label class="form-label small mb-1" for="diaristasFn${indice}">Função</label><input class="form-control" id="diaristasFn${indice}" data-campo="nome" maxlength="60" required value="${escapeHtml(item.nome)}"></div><div><label class="form-label small mb-1" for="diaristasFv${indice}">Diária (R$)</label><input class="form-control" id="diaristasFv${indice}" data-campo="valor" type="number" min="0" max="10000" step="0.01" inputmode="decimal" required value="${escapeHtml(String(item.valor))}"></div><button class="btn btn-outline-secondary" type="button" data-diaristas-tirar-funcao="${indice}" aria-label="Remover a função ${escapeHtml(item.nome)}"${config.funcoes.length === 1 ? " disabled" : ""}><i class="bi bi-x-lg" aria-hidden="true"></i></button></div>`).join("")}</div>
        <button class="btn btn-outline-primary btn-sm mb-3" type="button" id="diaristasNovaFuncao"><i class="bi bi-plus-lg me-1" aria-hidden="true"></i>Adicionar função</button>
        <h3 class="h6 fw-bold">Refeições</h3><div class="row g-2 mb-3">${campo("valor_almoco", "Almoço (R$)", config.valor_almoco, 500)}${campo("valor_jantar", "Jantar (R$)", config.valor_jantar, 500)}</div>
        <h3 class="h6 fw-bold">Local que sai no recibo</h3><div class="row g-2"><div class="col-8 col-lg-4"><label class="form-label small mb-1" for="diaristasCidade">Cidade</label><input class="form-control" id="diaristasCidade" data-config="cidade" maxlength="80" value="${escapeHtml(config.cidade)}"></div><div class="col-4 col-lg-2"><label class="form-label small mb-1" for="diaristasUf">UF</label><input class="form-control" id="diaristasUf" data-config="uf" maxlength="2" value="${escapeHtml(config.uf)}"></div></div>
        <div class="diaristas-rodape"><span></span><button class="btn btn-primary" type="submit" id="diaristasSalvarConfig">Salvar valores</button></div></form>
        <section class="diaristas-importar"><h3 class="h6 fw-bold mb-1">Trazer os dados do controle antigo</h3><p class="small text-secondary mb-2">No HTML antigo, abra Configurações e clique em "Exportar backup dos dados". Os lançamentos entram em ${escapeHtml(nome)}. Se repetir o arquivo, nada duplica.</p><input class="form-control" type="file" id="diaristasBackup" accept=".json,.html,application/json,text/html" aria-label="Arquivo de backup"></section>`;
    }

    function diaristasMetasHtml(operacao) {
      if (!diaristasUi.meta) diaristasUi.meta = { mes: diaristasUi.mes, ...diaristasMetaDoMes(diaristasUi.mes) };
      const { mes, definida, limite_diarias, limite_alimentacao } = diaristasUi.meta; const { metas } = diaristasUi.dados;
      const origem = definida === mes ? "Este mês tem meta própria." : definida ? `Este mês repete a meta de ${diaristasMesBr(definida)}.` : "Este mês ainda usa a meta inicial.";
      const valor = (id, rotulo, atual) => `<div class="col-6 col-lg-3"><label class="form-label small mb-1" for="diaristasMeta_${id}">${rotulo}</label><input class="form-control" type="number" min="0" max="1000000" step="0.01" inputmode="decimal" required id="diaristasMeta_${id}" data-meta="${id}" value="${escapeHtml(String(atual))}"></div>`;
      return `<form id="diaristasMetaForm" class="diaristas-cadastro"><h3 class="h6 fw-bold mb-1">Metas de gasto por mês</h3><p class="small text-secondary mb-2">${escapeHtml(operacao)}. A meta vale do mês escolhido em diante, até o próximo mês com meta própria. Os meses anteriores não mudam.</p>
        <div class="row g-2 align-items-end"><div class="col-12 col-lg-3"><label class="form-label small mb-1" for="diaristasMetaMes">Mês</label><input class="form-control" type="month" required id="diaristasMetaMes" value="${escapeHtml(mes)}"></div>${valor("limite_diarias", "Diárias (R$)", limite_diarias)}${valor("limite_alimentacao", "Alimentação (R$)", limite_alimentacao)}
        <div class="col-12 col-lg-3"><button class="btn btn-primary w-100" type="submit" id="diaristasSalvarMeta">Salvar meta de ${diaristasMesBr(mes)}</button></div></div><p class="form-text mt-2 mb-0">${origem}</p>
        ${metas.length ? `<div class="diaristas-lista mt-3">${[...metas].reverse().map(meta => `<div class="diaristas-linha"><div class="diaristas-quem"><strong>${diaristasMesBr(meta.competencia)}</strong><small>Diárias ${diaristasReais(meta.limite_diarias)} · Alimentação ${diaristasReais(meta.limite_alimentacao)}</small></div><div class="diaristas-acoes"><button class="btn btn-outline-secondary btn-sm" type="button" data-diaristas-meta="${meta.competencia}" aria-label="Alterar a meta de ${diaristasMesBr(meta.competencia)}"><i class="bi bi-pencil" aria-hidden="true"></i></button><button class="btn btn-outline-secondary btn-sm" type="button" data-diaristas-meta-tirar="${meta.competencia}" aria-label="Remover a meta de ${diaristasMesBr(meta.competencia)}"><i class="bi bi-trash" aria-hidden="true"></i></button></div></div>`).join("")}</div>` : ""}</form>`;
    }

    function escolherMesDaMeta(mes, foco) {
      diaristasUi.meta = { mes, ...diaristasMetaDoMes(mes) };
      diaristasAviso(""); renderDiaristas(); document.getElementById(foco)?.focus();
    }

    async function salvarMetaDiaristas() {
      const { mes, limite_diarias, limite_alimentacao } = diaristasUi.meta; const botao = document.getElementById("diaristasSalvarMeta"); botao.disabled = true;
      try {
        await req("/api/admin/diaristas/metas", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ filial: diaristasUi.filial, competencia: mes, limite_diarias, limite_alimentacao }) });
        await carregarDiaristas();
        escolherMesDaMeta(mes, "diaristasSalvarMeta");
        diaristasAviso(`Meta de ${diaristasMesBr(mes)} salva.`, "ok");
      } catch (error) { diaristasAviso(error.message || "Não foi possível salvar a meta.", "err"); botao.disabled = false; }
    }

    async function removerMetaDiaristas(mes) {
      if (!await askConfirmation(`Remover a meta de ${diaristasMesBr(mes)}? O mês volta a usar a última meta definida antes dele.`)) return;
      try {
        await req(`/api/admin/diaristas/metas?${new URLSearchParams({ filial: diaristasUi.filial, competencia: mes })}`, { method: "DELETE" });
        await carregarDiaristas();
        escolherMesDaMeta(diaristasUi.meta?.mes || mes, "diaristasMetaMes");
        diaristasAviso(`Meta de ${diaristasMesBr(mes)} removida.`, "ok");
      } catch (error) { diaristasAviso(error.message || "Não foi possível remover a meta.", "err"); }
    }

    async function salvarConfigDiaristas() {
      const botao = document.getElementById("diaristasSalvarConfig"); botao.disabled = true;
      const { salva, ...config } = diaristasUi.config;
      try {
        await req("/api/admin/diaristas/config", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ filial: diaristasUi.filial, ...config }) });
        diaristasUi.config = null;
        await carregarDiaristas();
        diaristasAviso("Valores salvos.", "ok");
      } catch (error) { diaristasAviso(error.message || "Não foi possível salvar.", "err"); botao.disabled = false; }
    }

    // Aceita o backup .json e também o "HTML portátil", que leva os dados dentro dele.
    function lerBackupDiaristas(texto) {
      if (texto.trimStart().startsWith("{")) return JSON.parse(texto);
      const dentro = new DOMParser().parseFromString(texto, "text/html").getElementById("pb-embedded-data")?.textContent || "";
      if (!dentro) throw new Error("Este HTML não tem os dados dentro dele. Exporte o backup em Configurações.");
      return JSON.parse(dentro.slice(dentro.indexOf("{"), dentro.lastIndexOf("}") + 1));
    }

    async function importarBackupDiaristas(campo) {
      const arquivo = campo.files?.[0]; if (!arquivo) return;
      campo.disabled = true; diaristasAviso("Importando...");
      try {
        let backup;
        try { backup = lerBackupDiaristas(await arquivo.text()); } catch (error) { throw error instanceof SyntaxError ? new Error("Arquivo de backup inválido.") : error; }
        const resposta = await req("/api/admin/diaristas/importar", { method: "POST", timeoutMs: 120000, headers: { "Content-Type": "application/json" }, body: JSON.stringify({ filial: diaristasUi.filial, dados: backup }) });
        if (resposta.ultimo_dia) { diaristasUi.mes = resposta.ultimo_dia.slice(0, 7); diaristasUi.aba = "mes"; }
        diaristasUi.config = null; diaristasUi.meta = null;
        await carregarDiaristas();
        diaristasAviso(`${diaristasPlural(resposta.novos, "diária importada", "diárias importadas")}${resposta.repetidos ? `, ${resposta.repetidos} já estavam aqui` : ""}${resposta.invalidos ? `, ${resposta.invalidos} com dado inválido` : ""}.${resposta.no_cadastro ? ` ${diaristasPlural(resposta.no_cadastro, "nome entrou", "nomes entraram")} no cadastro.` : ""}${resposta.configuracao ? " Valores e a meta inicial também vieram do backup." : ""}`, "ok");
      } catch (error) { diaristasAviso(error.message || "Não foi possível importar.", "err"); campo.disabled = false; campo.value = ""; }
    }

    // ----------------------------------------------------------------- eventos
    function bindDiaristas() {
      const modulo = document.getElementById("entregaDiaristasModule");
      if (!modulo || diaristasUi.ligado) return;
      diaristasUi.ligado = true;
      modulo.addEventListener("click", event => {
        const botao = event.target.closest("button"); if (!botao) return;
        const dados = botao.dataset;
        if (dados.diaristasAba) setDiaristasAba(dados.diaristasAba);
        else if (dados.diaristasRemover) { diaristasUi.pessoas.splice(Number(dados.diaristasRemover), 1); renderDiaristas(); }
        else if (dados.diaristasTirarFuncao) { diaristasUi.config.funcoes.splice(Number(dados.diaristasTirarFuncao), 1); renderDiaristas(); }
        else if (dados.diaristasDia) { diaristasUi.diaDoMes = diaristasUi.diaDoMes === dados.diaristasDia ? "" : dados.diaristasDia; renderDiaristas(); modulo.querySelector(`[data-diaristas-dia="${dados.diaristasDia}"]`)?.focus(); }
        else if (dados.diaristasEditar) editarCadastroDiarista(dados.diaristasEditar, dados.campoFoco);
        else if (dados.diaristasTirar) removerCadastroDiarista(dados.diaristasTirar);
        else if (botao.id === "diaristasCadCancelar") editarCadastroDiarista(0);
        else if (dados.diaristasMeta) escolherMesDaMeta(dados.diaristasMeta, "diaristasMeta_limite_diarias");
        else if (dados.diaristasMetaTirar) removerMetaDiaristas(dados.diaristasMetaTirar);
        else if (dados.diaristasPdf) baixarRecibosDiaristas(botao, dados.diaristasPdf);
        else if (dados.diaristasExcluir) excluirDiarista(dados.diaristasExcluir);
        else if (botao.id === "diaristasPdfDia") baixarRecibosDiaristas(botao);
        else if (botao.id === "diaristasConfirmar") salvarDiaristas(true);
        else if (botao.id === "diaristasAdicionar") { diaristasUi.pessoas.push(diaristasPessoaVazia()); renderDiaristas(); document.getElementById(`diaristasNome${diaristasUi.pessoas.length - 1}`)?.focus(); }
        else if (botao.id === "diaristasNovaFuncao") { diaristasUi.config.funcoes.push({ id: "", nome: "", valor: 0 }); renderDiaristas(); document.getElementById(`diaristasFn${diaristasUi.config.funcoes.length - 1}`)?.focus(); }
      });
      modulo.addEventListener("submit", event => {
        event.preventDefault();
        if (event.target.id === "diaristasForm") salvarDiaristas();
        if (event.target.id === "diaristasCadastroForm") salvarCadastroDiarista();
        if (event.target.id === "diaristasMetaForm") salvarMetaDiaristas();
        if (event.target.id === "diaristasConfigForm") salvarConfigDiaristas();
      });
      modulo.addEventListener("input", event => {
        const campo = event.target; const pessoa = campo.closest("[data-indice]"); const funcao = campo.closest("[data-funcao]");
        if (pessoa) {
          diaristasUi.pessoas[Number(pessoa.dataset.indice)][campo.dataset.campo] = campo.value;
          if (campo.dataset.campo === "nome") usarCadastroNoLancamento(pessoa, diaristasUi.pessoas[Number(pessoa.dataset.indice)]);
          // Mudou a lista: o aviso de nome repetido já não vale.
          if (diaristasUi.repetidos) { diaristasUi.repetidos = ""; modulo.querySelector(".diaristas-repetido")?.remove(); }
          renderDiaristasTotalDoLancamento();
        } else if (funcao) diaristasUi.config.funcoes[Number(funcao.dataset.funcao)][campo.dataset.campo] = campo.dataset.campo === "valor" ? Number(campo.value) : campo.value;
        else if (campo.dataset.cadastro) diaristasUi.pessoa[campo.dataset.cadastro] = campo.value;
        else if (campo.id === "diaristasBusca") { diaristasUi.busca = campo.value; document.getElementById("diaristasCadLista").innerHTML = diaristasCadastroLinhas(); }
        else if (campo.dataset.meta) diaristasUi.meta[campo.dataset.meta] = Number(campo.value);
        else if (campo.dataset.config) diaristasUi.config[campo.dataset.config] = campo.type === "number" ? Number(campo.value) : campo.value;
      });
      modulo.addEventListener("change", event => {
        const campo = event.target;
        if (campo.dataset.refeicao) marcarRefeicaoDiarista(campo.closest("[data-lancamento]"));
        else if (campo.id === "diaristasFilial") { diaristasUi.filial = campo.value; diaristasUi.repetidos = ""; diaristasUi.diaDoMes = ""; carregarDiaristas(); }
        else if (campo.id === "diaristasDia" && campo.value) { diaristasUi.dia = campo.value; diaristasUi.repetidos = ""; mostrarDiaristasDoDia(); }
        else if (campo.id === "diaristasMes" && campo.value) { diaristasUi.mes = campo.value; diaristasUi.diaDoMes = ""; carregarDiaristas(); }
        else if (campo.id === "diaristasMetaMes" && campo.value) escolherMesDaMeta(campo.value, "diaristasMetaMes");
        else if (campo.id === "diaristasSetor") diaristasUi.setor = campo.value;
        else if (campo.id === "diaristasConta") diaristasUi.conta = campo.value;
        else if (campo.id === "diaristasBackup") importarBackupDiaristas(campo);
      });
    }
