    // Entrega > Alimentação: almoços e jantas do mês pelo espelho de ponto (admin ou permissão "alimentacao").
    const alimentacaoUi = { dados: null, ligado: false, carregando: false };
    const ALIMENTACAO_AJUSTES = [
      { campo: "almoco", rotulo: "+1 almoço" },
      { campo: "janta", rotulo: "+1 janta" },
      { campo: "primeiro_mes", rotulo: "1º mês" },
      { campo: "ferias", rotulo: "Férias" },
      { campo: "sai_ferias", rotulo: "Vai sair de férias" },
    ];

    function alimentacaoReais(valor) {
      return Number(valor || 0).toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
    }

    function alimentacaoResumo(texto, tipo = "") {
      const alvo = document.getElementById("alimentacaoResumo");
      if (!alvo) return;
      alvo.textContent = texto || "";
      alvo.classList.toggle("text-danger", tipo === "err");
      alvo.classList.toggle("text-success", tipo === "ok");
    }

    function alimentacaoDataBr(iso) {
      const [ano, mes, dia] = String(iso || "").slice(0, 10).split("-");
      return dia ? `${dia}/${mes}/${ano}` : "";
    }

    function alimentacaoMesNome(competencia) {
      const [ano, mes] = String(competencia || "").split("-").map(Number);
      if (!ano || !mes) return competencia || "";
      const nome = new Date(ano, mes - 1, 1).toLocaleDateString("pt-BR", { month: "long", year: "numeric" });
      return nome.charAt(0).toUpperCase() + nome.slice(1);
    }

    // Mesma lista de pendências na Alimentação e em Colaboradores.
    function pendenciasDoPontoHtml(lista, { comOperacao = false, podeCadastrar = false } = {}) {
      if (!lista.length) return "";
      const itens = lista.slice(0, 40).map(item => {
        const onde = comOperacao ? ` · ${escapeHtml(item.operacao || "")}` : "";
        const meta = `<span class="pendencias-ponto-meta">${Number(item.dias_com_batida || 0)} dia(s) com batida</span>`;
        const pessoa = item.ja_cadastrado;
        if (pessoa) {
          const codigo = pessoa.codigo_promax ? `, cód. Promax ${escapeHtml(pessoa.codigo_promax)}` : "";
          const acao = podeCadastrar
            ? ` <button class="btn btn-link btn-sm p-0 align-baseline" type="button" data-ligar-pendencia="${escapeHtml(String(pessoa.id))}" data-matricula="${escapeHtml(item.matricula)}">ligar a matrícula</button>`
            : "";
          return `<li><span class="mono">${escapeHtml(item.matricula)}</span> <strong>${escapeHtml(item.nome)}</strong>${onde} ${meta} · já está no cadastro${codigo}, falta só a matrícula do ponto.${acao}</li>`;
        }
        const acao = podeCadastrar
          ? ` <button class="btn btn-link btn-sm p-0 align-baseline" type="button" data-cadastrar-pendencia="${escapeHtml(item.matricula)}" data-filial="${escapeHtml(item.filial || "")}" data-nome="${escapeHtml(item.nome)}">cadastrar</button>`
          : "";
        return `<li><span class="mono">${escapeHtml(item.matricula)}</span> <strong>${escapeHtml(item.nome)}</strong>${onde} ${meta} · não está no cadastro.${acao}</li>`;
      }).join("");
      const resto = lista.length > 40 ? `<li>e mais ${lista.length - 40} pessoa(s).</li>` : "";
      const ligar = lista.filter(item => item.ja_cadastrado).length;
      const novos = lista.length - ligar;
      const partes = [];
      if (ligar) partes.push(`${ligar} já no cadastro, falta ligar a matrícula`);
      if (novos) partes.push(`${novos} fora do cadastro`);
      const botaoTodos = podeCadastrar && ligar > 1
        ? `<p><button class="btn btn-sm btn-primary" type="button" data-ligar-todas>Ligar as ${ligar} matrículas</button></p>`
        : "";
      return `<details class="pendencias-ponto"><summary>
        <span class="pendencias-ponto-title"><i class="bi bi-person-exclamation" aria-hidden="true"></i><span><strong>${lista.length} matrícula(s) do ponto sem ligação no cadastro</strong><small>${partes.join(" · ")}.</small></span></span>
        <span class="pendencias-ponto-action">Ver lista <i class="bi bi-chevron-down" aria-hidden="true"></i></span>
      </summary><div class="pendencias-ponto-body"><p>Ficam fora do cálculo da alimentação até a matrícula do ponto ser ligada a alguém do cadastro.</p>${botaoTodos}<ul>${itens}${resto}</ul></div></details>`;
    }

    function alimentacaoTotaisHtml(resultado) {
      const t = resultado.totais || {};
      const cartao = (rotulo, valor) => `<div class="col-6 col-md"><div class="border rounded-3 p-2 h-100"><div class="small text-secondary">${rotulo}</div><div class="fw-bold fs-5">${valor}</div></div></div>`;
      return [
        cartao("Pessoas", Number(t.pessoas || 0)),
        cartao("Almoços", Number(t.almocos || 0)),
        cartao("Jantas", Number(t.jantas || 0)),
        cartao("Gasto no mês", alimentacaoReais(t.custo)),
        cartao("A receber no mês seguinte", alimentacaoReais(t.a_receber)),
      ].join("");
    }

    function alimentacaoLinha(linha, fechado) {
      const id = escapeHtml(String(linha.colaborador_id));
      const avisos = [];
      if (linha.sem_ponto) avisos.push('<span class="badge bg-warning-subtle text-warning-emphasis">Sem ponto no mês</span>');
      if (!linha.matricula) avisos.push('<span class="badge bg-warning-subtle text-warning-emphasis">Sem matrícula do ponto</span>');
      if (linha.puxadas) avisos.push(`<span class="badge bg-secondary-subtle text-secondary-emphasis">${linha.puxadas} puxada(s)</span>`);
      const ajustes = ALIMENTACAO_AJUSTES.map(({ campo, rotulo }) => `<label class="form-check form-check-inline small mb-0 me-2">
          <input class="form-check-input" type="checkbox" data-ajuste="${campo}"${linha.ajustes && linha.ajustes[campo] ? " checked" : ""}${fechado ? " disabled" : ""}>
          <span class="form-check-label">${rotulo}</span></label>`).join("");
      const diferenca = Number(linha.diferenca || 0);
      const corDiferenca = diferenca > 0 ? "text-danger" : diferenca < 0 ? "text-success" : "text-secondary";
      return `<tr data-alimentacao="${id}">
        <td><strong>${escapeHtml(linha.nome)}</strong><span class="d-block small text-secondary">${escapeHtml(linha.funcao.charAt(0) + linha.funcao.slice(1).toLowerCase())}${linha.matricula ? ` · matrícula ${escapeHtml(linha.matricula)}` : ""}${linha.cpf ? ` · CPF ${escapeHtml(linha.cpf)}` : ""}</span>${avisos.length ? `<span class="d-flex flex-wrap gap-1 mt-1">${avisos.join("")}</span>` : ""}
          <button class="btn btn-link btn-sm p-0" type="button" data-alimentacao-dias="${id}" aria-haspopup="dialog"><i class="bi bi-calendar3 me-1" aria-hidden="true"></i>Ver calendário</button></td>
        <td class="text-end alimentacao-num">${Number(linha.almocos || 0)}</td>
        <td class="text-end alimentacao-num">${Number(linha.jantas || 0)}</td>
        <td class="text-end alimentacao-num">${alimentacaoReais(linha.custo)}<span class="d-block small text-nowrap ${corDiferenca}">${diferenca > 0 ? `sobrou ${alimentacaoReais(diferenca)}` : diferenca < 0 ? `faltou ${alimentacaoReais(-diferenca)}` : "sem diferença"}</span></td>
        <td class="text-end alimentacao-num fw-bold">${alimentacaoReais(linha.a_receber)}<span class="d-block small fw-normal text-secondary">${escapeHtml(linha.acao || "")}</span></td>
        <td>${ajustes}</td>
      </tr>`;
    }

    function alimentacaoDetalheDia(dia, rotas = []) {
      if (!dia) return '<div class="alimentacao-calendario-empty"><i class="bi bi-hand-index-thumb" aria-hidden="true"></i><strong>Selecione um dia</strong><span>Escolha uma data com batidas para ver os horários e o critério das refeições.</span></div>';
      const batidas = (dia.batidas || []).length ? escapeHtml((dia.batidas || []).join(" · ")) : "Sem batidas registradas";
      const rotasHtml = rotas.length
        ? `<div class="alimentacao-calendario-routes"><span>Rotas planejadas</span>${rotas.map(rota => `<div class="alimentacao-calendario-route"><b>Mapa ${escapeHtml(rota.mapa || "-")}</b><small>${escapeHtml(rota.cidade || "Sem cidade")}${rota.hr_sai ? ` · saída ${escapeHtml(rota.hr_sai)}` : ""}</small><em>${escapeHtml(rota.papel)}</em></div>`).join("")}</div>`
        : '<div class="alimentacao-calendario-no-route"><i class="bi bi-truck" aria-hidden="true"></i>Sem rota vinculada na Liga para esta data.</div>';
      return `<div class="alimentacao-calendario-detail-date">${escapeHtml(alimentacaoDataBr(dia.data))}</div>
        <div class="alimentacao-calendario-detail-count"><span><i class="bi bi-sun-fill" aria-hidden="true"></i>${Number(dia.almocos || 0)} almoço(s)</span><span><i class="bi bi-moon-stars-fill" aria-hidden="true"></i>${Number(dia.jantas || 0)} janta(s)</span></div>
        <div class="alimentacao-calendario-punches"><span>Batidas</span><code>${batidas}</code></div>
        <p>${escapeHtml(dia.motivo || "Sem observação para esta data.")}</p>${rotasHtml}`;
    }

    async function rotasDaPessoaNaCompetencia(matricula, competencia) {
      const codigo = String(matricula || "").replace(/\D/g, "").replace(/^0+(?=\d)/, "");
      if (!codigo || !competencia) return [];
      let dashboard = state.ligaEntregaDashboard;
      if (!dashboard || String(dashboard.competencia || "") !== competencia) {
        try {
          dashboard = await req(`${CONFIG.endpoints.ligaEntrega.dashboard}?competencia=${encodeURIComponent(competencia)}&period=atual`, { timeoutMs: 60000 });
        } catch (_err) {
          return [];
        }
      }
      return (Array.isArray(dashboard?.rotas) ? dashboard.rotas : [])
        .filter(rota => String(rota.data || "").slice(0, 7) === competencia)
        .flatMap(rota => {
          const motorista = String(rota.mot || "").replace(/\D/g, "").replace(/^0+(?=\d)/, "");
          const ajudantes = (rota.aju || []).map(item => String(item || "").replace(/\D/g, "").replace(/^0+(?=\d)/, ""));
          const papel = motorista === codigo ? "Motorista" : ajudantes.includes(codigo) ? "Ajudante" : "";
          return papel ? [{ ...rota, papel }] : [];
        });
    }

    async function abrirCalendarioAlimentacao(linha) {
      const modalEl = document.getElementById("alimentacaoDiasModal");
      const calendario = document.getElementById("alimentacaoDiasModalCalendar");
      const detalhe = document.getElementById("alimentacaoDiasModalDetail");
      const titulo = document.getElementById("alimentacaoDiasModalTitle");
      const subtitulo = document.getElementById("alimentacaoDiasModalSubtitle");
      const kpis = document.getElementById("alimentacaoDiasModalKpis");
      const competencia = String(alimentacaoUi.dados?.resultado?.competencia || "");
      if (!modalEl || !calendario || !detalhe || !titulo || !subtitulo || !kpis || !window.bootstrap || !/^\d{4}-\d{2}$/.test(competencia)) return;
      const dias = (linha.dias || []).filter(dia => dia && dia.data);
      const porData = new Map(dias.map(dia => [String(dia.data).slice(0, 10), dia]));
      let rotasPorData = new Map();
      const [ano, mes] = competencia.split("-").map(Number);
      const primeiro = new Date(ano, mes - 1, 1);
      const ultimoDia = new Date(ano, mes, 0).getDate();
      const inicio = (primeiro.getDay() + 6) % 7;
      const totalCelulas = Math.ceil((inicio + ultimoDia) / 7) * 7;
      titulo.textContent = linha.nome || "Calendário de refeições";
      subtitulo.textContent = `${linha.funcao ? linha.funcao.charAt(0) + linha.funcao.slice(1).toLowerCase() : "Colaborador"}${linha.matricula ? ` · matrícula ${linha.matricula}` : ""} · ${alimentacaoMesNome(competencia)} · planejamento de rotas`;
      kpis.innerHTML = `<div><span>Almoços</span><strong>${Number(linha.almocos || 0)}</strong></div><div><span>Jantas</span><strong>${Number(linha.jantas || 0)}</strong></div><div><span>Puxadas</span><strong>${Number(linha.puxadas || 0)}</strong></div>`;
      const primeiroComBatida = dias.find(dia => (dia.batidas || []).length) || null;
      let selecionado = primeiroComBatida;
      const dataIso = dia => `${competencia}-${String(dia).padStart(2, "0")}`;
      const render = () => {
        calendario.innerHTML = Array.from({ length: totalCelulas }, (_, indice) => {
          const diaNumero = indice - inicio + 1;
          if (diaNumero < 1 || diaNumero > ultimoDia) return '<span class="alimentacao-calendario-spacer" aria-hidden="true"></span>';
          const dia = porData.get(dataIso(diaNumero));
          const temBatida = Boolean(dia && (dia.batidas || []).length);
          const classes = ["alimentacao-calendario-day", temBatida ? "has-punch" : ""];
          if (dia && Number(dia.almocos || 0)) classes.push("has-lunch");
          if (dia && Number(dia.jantas || 0)) classes.push("has-dinner");
          if (dia && String(dia.motivo || "").toLowerCase().includes("puxada")) classes.push("has-pull");
          if (selecionado && dia && String(selecionado.data) === String(dia.data)) classes.push("is-selected");
          const resumo = temBatida ? `${Number(dia.almocos || 0)} almoço(s), ${Number(dia.jantas || 0)} janta(s)` : "Sem batidas";
          const rotas = rotasPorData.get(dataIso(diaNumero)) || [];
          return `<button class="${classes.join(" ")}" type="button" data-alimentacao-dia="${diaNumero}" ${temBatida ? "" : "disabled"} aria-label="${diaNumero} de ${escapeHtml(alimentacaoMesNome(competencia))}: ${resumo}${rotas.length ? `, ${rotas.length} rota(s)` : ""}"><span>${diaNumero}</span>${temBatida ? `<small>${Number(dia.almocos || 0)}A · ${Number(dia.jantas || 0)}J</small>` : ""}${rotas.length ? `<b class="alimentacao-calendario-route-count"><i class="bi bi-truck" aria-hidden="true"></i>${rotas.length}</b>` : ""}</button>`;
        }).join("");
        detalhe.innerHTML = alimentacaoDetalheDia(selecionado, rotasPorData.get(String(selecionado?.data || "").slice(0, 10)) || []);
      };
      render();
      calendario.onclick = event => {
        const botao = event.target.closest("[data-alimentacao-dia]");
        if (!botao) return;
        selecionado = porData.get(dataIso(Number(botao.dataset.alimentacaoDia))) || null;
        render();
      };
      bootstrap.Modal.getOrCreateInstance(modalEl).show();
      const rotas = await rotasDaPessoaNaCompetencia(linha.matricula, competencia);
      rotasPorData = new Map();
      rotas.forEach(rota => {
        const data = String(rota.data || "").slice(0, 10);
        if (data) rotasPorData.set(data, [...(rotasPorData.get(data) || []), rota]);
      });
      render();
    }

    function preencherSelect(select, opcoes, escolhido) {
      if (!select) return;
      select.innerHTML = opcoes.map(([valor, rotulo]) => `<option value="${escapeHtml(valor)}"${valor === escolhido ? " selected" : ""}>${escapeHtml(rotulo)}</option>`).join("");
    }

    function preencherConfig(parametros) {
      const form = document.getElementById("alimentacaoConfig");
      if (!form || !parametros) return;
      Object.entries(parametros).forEach(([campo, valor]) => {
        const campoForm = form.elements.namedItem(campo);
        if (campoForm) campoForm.value = valor;
      });
    }

    function renderAlimentacao(dados) {
      alimentacaoUi.dados = dados;
      const resultado = dados.resultado;
      const podeConfigurar = Boolean(dados.pode_configurar);
      preencherSelect(document.getElementById("alimentacaoFilial"), (dados.filiais || []).map(f => [f.codigo, f.tem_espelho === false ? `${f.nome} (sem espelho)` : f.nome]), dados.filial || (resultado ? resultado.filial : ""));
      const meses = (dados.competencias || []).map(c => [c, alimentacaoMesNome(c)]);
      preencherSelect(document.getElementById("alimentacaoMes"), meses.length ? meses : [["", "Nenhum espelho enviado"]], resultado ? resultado.competencia : "");
      preencherConfig(dados.parametros);
      document.getElementById("alimentacaoPdfBtn")?.classList.toggle("d-none", !resultado || !resultado.espelho);
      document.getElementById("alimentacaoExportarBtn")?.classList.toggle("d-none", !podeConfigurar || !resultado);
      document.getElementById("alimentacaoConfigItem")?.classList.toggle("d-none", !podeConfigurar);
      const espelho = document.getElementById("alimentacaoEspelho");
      const tabela = document.getElementById("alimentacaoTabela");
      const pendencias = document.getElementById("alimentacaoPendencias");
      const fechar = document.getElementById("alimentacaoFecharBtn");
      const semEspelho = !resultado || !resultado.espelho;
      if (semEspelho) {
        const ignorados = (dados.espelhos_ignorados || []).map(texto => `<li>${escapeHtml(texto)}</li>`).join("");
        const onde = resultado ? ` de ${escapeHtml(alimentacaoMesNome(resultado.competencia))} para ${escapeHtml(resultado.operacao)}` : "";
        if (espelho) espelho.textContent = "";
        if (pendencias) pendencias.classList.add("d-none");
        const totais = document.getElementById("alimentacaoTotais");
        if (totais) totais.innerHTML = "";
        if (tabela) tabela.innerHTML = `<tr><td colspan="6" class="text-secondary py-4 px-3">
          <strong class="d-block mb-1">Sem espelho de ponto${onde}.</strong>
          Envie na aba Relatórios, em "Liga Entrega - Espelho de ponto", um arquivo por operação com o mês e a operação no nome, por exemplo <span class="mono">Espelho_NOV_PATOS.csv</span>.
          ${ignorados ? `<span class="d-block mt-2">Arquivos enviados que não deu para usar:</span><ul class="mb-0">${ignorados}</ul>` : ""}</td></tr>`;
        if (fechar) fechar.disabled = true;
        document.getElementById("alimentacaoPdfBtn")?.classList.add("d-none");
        document.getElementById("alimentacaoExportarBtn")?.classList.add("d-none");
        alimentacaoResumo("");
        return;
      }
      if (espelho) {
        const situacao = resultado.fechado
          ? `<span class="badge bg-secondary-subtle text-secondary-emphasis"><i class="bi bi-lock me-1"></i>Fechado${resultado.fechado_por ? ` por ${escapeHtml(resultado.fechado_por)}` : ""}</span>`
          : '<span class="badge bg-success-subtle text-success-emphasis">Aberto</span>';
        const arquivo = resultado.espelho
          ? `Espelho: ${escapeHtml(resultado.espelho.arquivo)}, ponto até ${escapeHtml(alimentacaoDataBr(resultado.espelho.ultimo_dia))}, enviado em ${escapeHtml(alimentacaoDataBr(resultado.espelho.enviado_em))}.`
          : "Sem espelho de ponto desse mês para a operação.";
        espelho.innerHTML = `${situacao} <span class="ms-1">${arquivo}</span>`;
      }
      if (fechar) fechar.disabled = Boolean(resultado.fechado) || !resultado.espelho;
      if (pendencias) {
        const html = pendenciasDoPontoHtml(resultado.pendencias || []);
        pendencias.innerHTML = html + (html && state.panel?.canColaboradores ? ' <button class="btn btn-link btn-sm p-0 align-baseline" type="button" data-ir-colaboradores>Abrir Colaboradores</button>' : "");
        pendencias.classList.toggle("d-none", !html);
      }
      const totais = document.getElementById("alimentacaoTotais");
      if (totais) totais.innerHTML = alimentacaoTotaisHtml(resultado);
      if (tabela) {
        tabela.innerHTML = (resultado.linhas || []).length
          ? resultado.linhas.map(linha => alimentacaoLinha(linha, resultado.fechado)).join("")
          : '<tr><td colspan="6" class="text-secondary text-center py-4">Ninguém com "recebe alimentação" nesta operação. Marque em Colaboradores.</td></tr>';
      }
      alimentacaoResumo(`${alimentacaoMesNome(resultado.competencia)} · ${resultado.operacao}. Próximo mês: ${alimentacaoReais(resultado.valor_mes_seguinte)} por pessoa antes do acerto.`);
    }

    async function syncAlimentacao() {
      if (!(state.panel && (state.panel.isAdmin || state.panel.canAlimentacao))) return false;
      if (alimentacaoUi.carregando) return false;
      alimentacaoUi.carregando = true;
      const query = new URLSearchParams();
      const filial = alimentacaoUi.dados ? (document.getElementById("alimentacaoFilial")?.value || "") : "";
      const mes = alimentacaoUi.dados ? (document.getElementById("alimentacaoMes")?.value || "") : "";
      if (filial) query.set("filial", filial);
      if (mes) query.set("competencia", mes);
      alimentacaoResumo("Calculando…");
      try {
        renderAlimentacao(await req(`/api/admin/alimentacao?${query}`, { timeoutMs: 60000 }));
        return true;
      } catch (err) {
        alimentacaoResumo(`Não consegui calcular a alimentação: ${err.message}`, "err");
        return false;
      } finally {
        alimentacaoUi.carregando = false;
      }
    }

    async function salvarAjusteAlimentacao(linhaTabela) {
      const resultado = alimentacaoUi.dados && alimentacaoUi.dados.resultado;
      if (!resultado || !linhaTabela) return;
      const corpo = { competencia: resultado.competencia, filial: resultado.filial, colaborador_id: Number(linhaTabela.dataset.alimentacao) };
      linhaTabela.querySelectorAll("[data-ajuste]").forEach(el => { corpo[el.dataset.ajuste] = el.checked; el.disabled = true; });
      try {
        const resposta = await req("/api/admin/alimentacao/ajustes", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(corpo) });
        renderAlimentacao({ ...alimentacaoUi.dados, resultado: resposta.resultado });
        alimentacaoResumo("Ajuste salvo.", "ok");
      } catch (err) {
        linhaTabela.querySelectorAll("[data-ajuste]").forEach(el => { el.disabled = false; });
        alimentacaoResumo(`Não salvou o ajuste: ${err.message}`, "err");
      }
    }

    async function fecharMesAlimentacao() {
      const resultado = alimentacaoUi.dados && alimentacaoUi.dados.resultado;
      if (!resultado || resultado.fechado) return;
      const texto = `Fechar ${alimentacaoMesNome(resultado.competencia)} de ${resultado.operacao}? Depois de fechado, ajustes e um espelho novo não mudam mais esse mês.`;
      if (!(await askConfirmation(texto))) return;
      try {
        const resposta = await req("/api/admin/alimentacao/fechar", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ competencia: resultado.competencia, filial: resultado.filial }) });
        renderAlimentacao({ ...alimentacaoUi.dados, resultado: resposta.resultado });
        alimentacaoResumo("Mês fechado.", "ok");
      } catch (err) {
        alimentacaoResumo(`Não fechou o mês: ${err.message}`, "err");
      }
    }

    async function salvarConfigAlimentacao(event) {
      event.preventDefault();
      const resultado = alimentacaoUi.dados && alimentacaoUi.dados.resultado;
      const form = event.currentTarget;
      const filial = document.getElementById("alimentacaoFilial")?.value || (resultado ? resultado.filial : "");
      if (!filial || !form.reportValidity()) return;
      const dados = Object.fromEntries(new FormData(form).entries());
      ["valor_almoco", "valor_janta", "dias_uteis_mes_seguinte", "adiantamento"].forEach(campo => { dados[campo] = Number(dados[campo]); });
      try {
        await req("/api/admin/alimentacao/parametros", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ filial, ...dados }) });
        await syncAlimentacao();
        alimentacaoResumo("Configuração salva e conta refeita.", "ok");
      } catch (err) {
        alimentacaoResumo(`Não salvou a configuração: ${err.message}`, "err");
      }
    }

    async function exportarAlimentacao() {
      const resultado = alimentacaoUi.dados && alimentacaoUi.dados.resultado;
      if (!resultado) return;
      const botao = document.getElementById("alimentacaoExportarBtn");
      const rotulo = botao?.innerHTML || "";
      if (botao) { botao.disabled = true; botao.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span>Gerando'; }
      try {
        updateTokens();
        const headers = {};
        if (state.tokens.api) headers["x-api-token"] = state.tokens.api;
        if (state.tokens.admin) headers["x-admin-token"] = state.tokens.admin;
        const response = await fetch(`${CONFIG.api}/api/admin/alimentacao/exportar?competencia=${encodeURIComponent(resultado.competencia)}`, { credentials: "same-origin", headers });
        if (!response.ok) {
          const payload = await response.json().catch(() => null);
          throw new Error(payload?.detail || `HTTP ${response.status}`);
        }
        const url = URL.createObjectURL(await response.blob());
        const link = document.createElement("a"); link.href = url; link.download = `alimentacao_caju_${resultado.competencia}.xlsx`; document.body.appendChild(link); link.click(); link.remove(); URL.revokeObjectURL(url);
        alimentacaoResumo("Planilha da Caju baixada, uma aba por operação.", "ok");
      } catch (err) {
        alimentacaoResumo(`Não consegui gerar a planilha: ${err.message}`, "err");
      } finally {
        if (botao) { botao.disabled = false; botao.innerHTML = rotulo; }
      }
    }

    async function exportarAlimentacaoPdf() {
      const resultado = alimentacaoUi.dados && alimentacaoUi.dados.resultado;
      if (!resultado || !resultado.espelho) return;
      const botao = document.getElementById("alimentacaoPdfBtn");
      const rotulo = botao?.innerHTML || "";
      if (botao) { botao.disabled = true; botao.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span>Gerando'; }
      try {
        updateTokens();
        const headers = {};
        if (state.accessToken) headers.Authorization = `Bearer ${state.accessToken}`;
        const query = new URLSearchParams({ competencia: resultado.competencia, filial: resultado.filial });
        const response = await fetch(`${CONFIG.api}/api/admin/alimentacao/pdf?${query}`, { credentials: "same-origin", headers });
        if (!response.ok) {
          const payload = await response.json().catch(() => null);
          throw new Error(payload?.detail || `HTTP ${response.status}`);
        }
        const url = URL.createObjectURL(await response.blob());
        const link = document.createElement("a"); link.href = url; link.download = `alimentacao-${resultado.operacao}-${resultado.competencia}.pdf`; document.body.appendChild(link); link.click(); link.remove(); URL.revokeObjectURL(url);
        alimentacaoResumo("PDF da Alimentação baixado.", "ok");
      } catch (err) {
        alimentacaoResumo(`Não consegui gerar o PDF: ${err.message}`, "err");
      } finally {
        if (botao) { botao.disabled = false; botao.innerHTML = rotulo; }
      }
    }

    function mostrarAbaAlimentacao(config) {
      document.getElementById("alimentacaoPessoas")?.classList.toggle("d-none", config);
      document.getElementById("alimentacaoConfig")?.classList.toggle("d-none", !config);
      const pessoas = document.getElementById("alimentacaoPessoasTab");
      const cfg = document.getElementById("alimentacaoConfigTab");
      pessoas?.classList.toggle("active", !config); pessoas?.setAttribute("aria-selected", String(!config));
      cfg?.classList.toggle("active", config); cfg?.setAttribute("aria-selected", String(config));
    }

    function bindAlimentacao() {
      if (alimentacaoUi.ligado) return;
      alimentacaoUi.ligado = true;
      document.getElementById("alimentacaoFilial")?.addEventListener("change", () => syncAlimentacao());
      document.getElementById("alimentacaoMes")?.addEventListener("change", () => syncAlimentacao());
      document.getElementById("alimentacaoFecharBtn")?.addEventListener("click", fecharMesAlimentacao);
      document.getElementById("alimentacaoPdfBtn")?.addEventListener("click", exportarAlimentacaoPdf);
      document.getElementById("alimentacaoExportarBtn")?.addEventListener("click", exportarAlimentacao);
      document.getElementById("alimentacaoConfig")?.addEventListener("submit", salvarConfigAlimentacao);
      document.getElementById("alimentacaoPessoasTab")?.addEventListener("click", () => mostrarAbaAlimentacao(false));
      document.getElementById("alimentacaoConfigTab")?.addEventListener("click", () => mostrarAbaAlimentacao(true));
      document.getElementById("alimentacaoPendencias")?.addEventListener("click", event => {
        if (event.target.closest("[data-ir-colaboradores]")) setEntregaModule("colaboradores");
      });
      const tabela = document.getElementById("alimentacaoTabela");
      tabela?.addEventListener("change", event => {
        if (event.target.matches("[data-ajuste]")) salvarAjusteAlimentacao(event.target.closest("tr"));
      });
      tabela?.addEventListener("click", event => {
        const botao = event.target.closest("[data-alimentacao-dias]");
        if (!botao) return;
        const linha = (alimentacaoUi.dados?.resultado?.linhas || []).find(item => String(item.colaborador_id) === botao.dataset.alimentacaoDias);
        if (!linha) return;
        abrirCalendarioAlimentacao(linha);
      });
    }

    // Quem tem só a permissão de alimentação vê a aba Entrega com esse módulo e nada mais.
    function aplicarPermissaoAlimentacao() {
      const painel = state.panel || {};
      const pode = Boolean(painel.isAdmin || painel.canAlimentacao);
      if (E.entregaAlimentacaoModuleTab) E.entregaAlimentacaoModuleTab.hidden = !pode;
      const soAlimentacao = pode && !painel.isAdmin && !painel.canEntrega;
      document.querySelectorAll(".entrega-module-tab").forEach(botao => {
        if (botao !== E.entregaAlimentacaoModuleTab && soAlimentacao) botao.hidden = true;
      });
      if (soAlimentacao) setEntregaModule("alimentacao");
    }
