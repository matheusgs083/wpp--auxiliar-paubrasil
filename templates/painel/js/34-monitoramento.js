    // Aba Monitoramento: rotas abertas (Promax + BEES), relação de produtos, devoluções seguidas e clientes.
    // O servidor aplica as operações do usuário em cada chamada; aqui só se mostra o que ele devolveu.
    const MON_ABAS = ["rotas", "relacao", "devolucoes", "clientes"];
    const MON_ATUALIZA_MS = 120000;
    const monUi = { aba: "rotas", rotas: null, erro: "", aberta: "", detalhes: {}, relacao: null, por: "produto", item: "", dias: 30, seq: {}, timer: null, recado: null, filtros: {}, achados: [], buscado: "", buscaTimer: null };

    function monUrl(caminho) { return `${CONFIG.endpoints.monitoramento}/${caminho}`; }
    function monEl(id) { return document.getElementById(id); }
    function monVez(nome) { monUi.seq[nome] = (monUi.seq[nome] || 0) + 1; return monUi.seq[nome]; }
    function monHora(iso) { const m = String(iso || "").match(/^\d{4}-(\d{2})-(\d{2})T(\d{2}:\d{2})/); return m ? { dia: `${m[2]}/${m[1]}`, hora: m[3] } : null; }
    function monQuando(iso) {
      const h = monHora(iso);
      if (!h) return "";
      const agora = new Date();
      const hoje = `${String(agora.getDate()).padStart(2, "0")}/${String(agora.getMonth() + 1).padStart(2, "0")}`;
      return h.dia === hoje ? h.hora : `${h.dia} ${h.hora}`;
    }
    function monDinheiro(valor) { return Number(valor || 0).toLocaleString("pt-BR", { style: "currency", currency: "BRL" }); }
    function monQtde(valor) { return Number(valor || 0).toLocaleString("pt-BR", { maximumFractionDigits: 3 }); }
    function monCarregando(texto) { return `<p class="text-secondary py-3 mb-0" role="status"><span class="spinner-border spinner-border-sm me-2" aria-hidden="true"></span>${escapeHtml(texto)}</p>`; }
    function monErro(texto, repetir) { return `<div class="alert alert-danger" role="alert">${escapeHtml(texto)} <button class="btn btn-outline-danger btn-sm ms-2" type="button" data-mon-repetir="${escapeHtml(repetir)}">Tentar de novo</button></div>`; }
    function monVazio(texto) { return `<p class="mon-vazio">${escapeHtml(texto)}</p>`; }

    function monRecado(texto) {
      const alvo = monEl("monRecado");
      if (!alvo) return;
      alvo.textContent = texto;
      alvo.classList.add("is-on");
      clearTimeout(monUi.recado);
      monUi.recado = setTimeout(() => alvo.classList.remove("is-on"), 3500);
    }

    async function monCopiar(texto, aviso) {
      try { await navigator.clipboard.writeText(texto); monRecado(aviso); return true; }
      catch (_) { window.prompt("Copie o texto abaixo:", texto); return false; }
    }

    // ---------------------------------------------------------------- carga e abas
    async function syncMonitoramento({ silent = false } = {}) {
      const vez = monVez("rotas");
      if (!silent && !monUi.rotas) monEl("monRotasLista").innerHTML = monCarregando("Buscando as rotas abertas...");
      try {
        const dados = await req(monUrl("rotas"));
        if (vez !== monUi.seq.rotas) return true;
        monUi.rotas = dados;
        monUi.erro = "";
        monPreencherFiliais(dados.operacoes || []);
      } catch (error) {
        if (vez !== monUi.seq.rotas) return true;
        monUi.erro = error.message || "Não foi possível buscar as rotas.";
      }
      renderMonAtualizado();
      renderMonRotas();
      if (monUi.aberta) monCarregarMapa(monUi.aberta, { silent: true });
      if (monUi.aba === "devolucoes") monCarregarDevolucoes();
      if (monUi.aba === "relacao") monPrepararRelacao();
      return !monUi.erro;
    }

    function monPreencherFiliais(operacoes) {
      document.querySelectorAll("[data-mon-filial]").forEach(select => {
        const atual = select.value;
        const todas = select.dataset.monFilial === "todas" && operacoes.length > 1 ? '<option value="">Todas</option>' : "";
        select.innerHTML = todas + operacoes.map(o => `<option value="${escapeHtml(o.filial)}">${escapeHtml(o.nome)}</option>`).join("");
        if (Array.from(select.options).some(o => o.value === atual)) select.value = atual;
      });
    }

    function renderMonAtualizado() {
      const alvo = monEl("monAtualizado");
      const d = monUi.rotas;
      if (!alvo || !d) return;
      const leituras = Object.entries(d.bees?.leituras || {});
      const velha = leituras.map(([, l]) => l).sort((a, b) => a.lido_em < b.lido_em ? -1 : 1)[0];
      const bees = !velha ? '<span class="pill"><i class="bi bi-broadcast" aria-hidden="true"></i>BEES ainda não lido</span>'
        : `<span class="pill ${velha.atrasada ? "warn" : "ok"}"><i class="bi bi-broadcast" aria-hidden="true"></i>BEES ${velha.atrasada ? "atrasado " : ""}${escapeHtml(monQuando(velha.lido_em))}</span>`;
      alvo.innerHTML = `<span class="pill"><i class="bi bi-clock-history" aria-hidden="true"></i>${d.atualizado_em ? `Promax ${escapeHtml(monQuando(d.atualizado_em))}` : "Promax sem importação"}</span>${bees}${monRobo(d.bees)}`;
      const erro = monEl("monBeesErro");
      const robo = d.bees?.robo;
      const parado = Boolean(robo && (robo.erro || robo.situacao === "sem_robo"));
      // Quem pode resolver vê o motivo técnico; os outros, só o que muda no trabalho deles.
      const tecnico = robo?.erro ? `${robo.erro}${robo.situacao === "bloqueado" ? " Depois de conferir, salve a agenda do BEES para liberar." : ""}` : "Nenhum computador está lendo: confira se o worker está aberto e com BEES_USER e BEES_PASS no .env.";
      const html = !parado ? "" : `<div class="alert alert-warning py-2 mb-2" role="status"><b>BEES sem leitura.</b> As rotas mostram só o Promax. ${d.bees.pode_agendar ? escapeHtml(tecnico) : "Avise o TI."}</div>`;
      if (erro.dataset.html !== html) { erro.dataset.html = html; erro.innerHTML = html; } // não repete a leitura em voz alta a cada atualização
    }

    function monRobo(bees) {
      const robo = bees?.robo;
      if (!robo) return "";
      const ocupado = robo.situacao === "lendo" || robo.situacao === "pedido";
      const parado = robo.situacao === "bloqueado" || robo.situacao === "sem_robo";
      return `<span class="mon-robo"><button class="btn btn-outline-primary btn-sm" type="button" data-mon-bees="atualizar" ${ocupado || parado ? "disabled" : ""}>${ocupado ? '<span class="spinner-border spinner-border-sm me-1" aria-hidden="true"></span>Lendo o BEES' : '<i class="bi bi-arrow-repeat me-1" aria-hidden="true"></i>Ler BEES<span class="mon-longo">&nbsp;agora</span>'}</button>${bees.pode_agendar ? '<button class="btn btn-outline-secondary btn-sm" type="button" data-mon-bees="agenda" aria-label="Agenda da leitura do BEES"><i class="bi bi-gear" aria-hidden="true"></i></button>' : ""}</span>`;
    }

    async function monPedirBees() {
      try {
        const guardar = robo => { monUi.rotas.bees.robo = robo; renderMonAtualizado(); };
        guardar((await req(monUrl("bees/atualizar"), { method: "POST" })).robo);
        // A leitura leva de segundos a poucos minutos; a tela acompanha e para sozinha.
        for (let i = 0; i < 30; i += 1) {
          await new Promise(ok => setTimeout(ok, 6000));
          await syncMonitoramento({ silent: true });
          const robo = monUi.rotas?.bees?.robo;
          if (!robo) return;
          if (["lendo", "pedido"].includes(robo.situacao)) continue;
          if (!robo.erro) monRecado("BEES atualizado."); // com erro, a faixa no topo já explica
          return;
        }
        monRecado("O BEES está demorando. A tela atualiza sozinha quando a leitura terminar.");
      } catch (error) {
        monRecado(`Não consegui pedir a leitura: ${error.message}`);
      }
    }

    function monAbrirAgenda() {
      const robo = monUi.rotas?.bees?.robo;
      if (!robo) return;
      monEl("monAgendaLigado").checked = robo.ligado;
      monEl("monAgendaMinutos").value = robo.intervalo_minutos;
      monEl("monAgendaInicio").value = robo.hora_inicio;
      monEl("monAgendaFim").value = robo.hora_fim;
      monEl("monAgendaErro").textContent = "";
      monEl("monAgenda").showModal();
    }

    async function monSalvarAgenda(event) {
      event.preventDefault();
      try {
        const r = await req(monUrl("bees/agenda"), {
          method: "PUT", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ligado: monEl("monAgendaLigado").checked, intervalo_minutos: Number(monEl("monAgendaMinutos").value), hora_inicio: monEl("monAgendaInicio").value, hora_fim: monEl("monAgendaFim").value })
        });
        monUi.rotas.bees.robo = r.robo;
        renderMonAtualizado();
        monEl("monAgenda").close();
        monRecado("Agenda do BEES salva.");
      } catch (error) {
        monEl("monAgendaErro").textContent = error.message || "Não foi possível salvar.";
      }
    }

    function monAbrirAba(aba) {
      if (!MON_ABAS.includes(aba)) return;
      monUi.aba = aba;
      document.querySelectorAll("[data-mon-aba]").forEach(botao => {
        const ativa = botao.dataset.monAba === aba;
        botao.classList.toggle("is-active", ativa);
        botao.setAttribute("aria-selected", String(ativa));
        botao.tabIndex = ativa ? 0 : -1;
        monEl(botao.getAttribute("aria-controls")).hidden = !ativa;
        if (ativa) botao.scrollIntoView({ block: "nearest", inline: "nearest" });
      });
      if (aba === "relacao") monPrepararRelacao();
      if (aba === "devolucoes") monCarregarDevolucoes();
    }

    // ---------------------------------------------------------------- rotas
    function monChave(m) { return `${m.filial}/${m.mapa}`; }
    function monMotorista(m) { return m.motorista || (m.motorista_codigo ? `Código ${m.motorista_codigo}, sem cadastro` : "Sem motorista"); }

    function renderMonRotas() {
      const alvo = monEl("monRotasLista");
      const aviso = monEl("monRotasAviso");
      if (!alvo) return;
      aviso.innerHTML = monUi.erro ? monErro(monUi.rotas ? `${monUi.erro} Mostrando a última lista carregada.` : monUi.erro, "rotas") : "";
      if (!monUi.rotas) { alvo.innerHTML = ""; return; }
      const devolverFoco = monGuardarFoco(alvo);
      monDesenharRotas(alvo);
      devolverFoco();
    }

    // A lista é redesenhada a cada atualização; sem isto, quem usa teclado voltaria ao início da página.
    function monGuardarFoco(alvo) {
      const el = document.activeElement;
      if (!el || !alvo.contains(el)) return () => {};
      const grupo = el.closest("details[data-grupo-mon]")?.dataset.grupoMon;
      const nome = el.tagName === "SUMMARY" ? null : ["href", ...el.getAttributeNames().filter(n => n.startsWith("data-mon-"))].find(n => el.hasAttribute(n));
      if (!nome && el.tagName !== "SUMMARY") return () => {};
      const seletor = nome ? `[${nome}="${CSS.escape(el.getAttribute(nome))}"]` : `details[data-grupo-mon="${grupo}"] > summary`;
      return () => alvo.querySelector(seletor)?.focus({ preventScroll: true });
    }

    function monDesenharRotas(alvo) {
      const filial = monEl("monRotasFilial").value;
      const busca = monEl("monRotasBusca").value.trim().toLowerCase();
      const comCliente = new Set(monAchados().map(monChave));
      const mapas = monUi.rotas.mapas.filter(m => (!filial || m.filial === filial) && (!busca || comCliente.has(monChave(m)) || `${m.mapa} ${monMotorista(m)} ${m.placa}`.toLowerCase().includes(busca)));
      if (!mapas.length) {
        alvo.innerHTML = monVazio(monUi.rotas.sem_importacao ? "A portaria (03.11.20) ainda não foi importada neste mês." : busca ? monUi.buscado !== busca && busca.length >= 3 ? "Procurando nos clientes das rotas..." : "Nenhum cliente, mapa, motorista ou placa com essa busca nas rotas abertas." : "Nenhuma rota aberta agora.");
        return;
      }
      const grupos = [["na_rua", "Na rua"], ["falta_fechar", "Voltaram, falta fechar"], ["nao_saiu", "Ainda não saíram"], ["parado", "Sem movimento há mais de 7 dias"]];
      const abertos = new Set(Array.from(alvo.querySelectorAll("details[data-grupo-mon][open]")).map(d => d.dataset.grupoMon));
      alvo.innerHTML = grupos.map(([id, titulo]) => {
        const lista = mapas.filter(m => m.situacao === id);
        if (!lista.length) return "";
        // Os dois últimos grupos não têm carro na rua: ficam recolhidos para não esconder o que importa.
        // Recolhido, o grupo nem é desenhado: os mapas parados passam de 300 e pesavam a página.
        if (id === "nao_saiu" || id === "parado") {
          const aberto = abertos.has(id) || Boolean(busca);
          return `<details class="mon-grupo" data-grupo-mon="${id}" ${aberto ? "open" : ""}><summary>${titulo} <span>${lista.length}</span></summary>${aberto ? lista.map(renderMonRota).join("") : ""}</details>`;
        }
        return `<section class="mon-grupo"><h3>${titulo} <span>${lista.length}</span></h3>${lista.map(renderMonRota).join("")}</section>`;
      }).join("");
    }

    function monAchados() {
      const busca = monEl("monRotasBusca").value.trim().toLowerCase();
      return busca && monUi.buscado === busca ? monUi.achados : [];
    }

    function monBuscarRota() {
      const busca = monEl("monRotasBusca").value.trim();
      clearTimeout(monUi.buscaTimer);
      const vez = monVez("busca");
      renderMonRotas();
      if (busca.length < 3) return;
      monUi.buscaTimer = setTimeout(async () => {
        try {
          const { clientes } = await req(`${monUrl("localizar")}?${new URLSearchParams({ busca })}`);
          if (vez !== monUi.seq.busca) return;
          monUi.achados = clientes;
        } catch (error) {
          if (vez !== monUi.seq.busca) return;
          monUi.achados = [];
          monRecado(`Não consegui procurar nos clientes: ${error.message}`);
        }
        monUi.buscado = busca.toLowerCase();
        const filial = monEl("monRotasFilial").value;
        const visiveis = monUi.achados.filter(a => !filial || a.filial === filial);
        // Um cliente só: abre a rota já no cliente.
        if (visiveis.length === 1) monIrAoCliente(visiveis[0]); else renderMonRotas();
      }, 350);
    }

    async function monIrAoCliente(a) {
      const chave = monChave(a);
      const nova = monUi.aberta !== chave;
      monUi.aberta = chave;
      renderMonRotas();
      if (nova || !monUi.detalhes[chave]?.detalhe) await monCarregarMapa(chave);
      if (monUi.aberta === chave) monEl("monRotasLista").querySelector(".mon-cliente.is-achado")?.scrollIntoView({ block: "center" });
    }

    // ---- filtro dentro da rota
    const MON_FILTROS = [["pendentes", "Pendentes"], ["problema", "Com problema"], ["concluidos", "Concluídos"], ["todos", "Todos"]];

    function monGrupoCliente(c) {
      const v = c.bees;
      if (c.aviso || (v && ["err", "warn"].includes(v.tom)) || c.notas.some(n => n.bees?.motivo)) return "problema";
      return v?.encerrada ? "concluidos" : "pendentes";
    }

    function monFiltro(chave, clientes) {
      const conta = { pendentes: 0, problema: 0, concluidos: 0, todos: clientes.length };
      clientes.forEach(c => { conta[monGrupoCliente(c)] += 1; });
      // Sem visita do BEES não dá para saber quem já recebeu: só separa os avisados.
      const temBees = clientes.some(c => c.bees);
      const opcoes = MON_FILTROS.filter(([id]) => temBees || id === "problema" || id === "todos");
      const padrao = !temBees ? "todos" : conta.pendentes ? "pendentes" : conta.problema ? "problema" : "todos";
      const escolhido = monUi.filtros[chave];
      return { conta, opcoes, atual: opcoes.some(([id]) => id === escolhido) ? escolhido : padrao };
    }

    function renderMonRota(m) {
      const chave = monChave(m);
      const aberta = monUi.aberta === chave;
      const b = m.bees;
      const total = b ? b.visitas_total : 0;
      const feitas = b ? b.visitas_concluidas + b.visitas_nao_entregues : 0;
      const pct = total ? Math.round(feitas * 100 / total) : 0;
      const visitas = b && total ? `<b>${feitas} de ${total}</b><span class="mon-barra" aria-hidden="true"><i style="width:${pct}%"></i></span>` : '<b class="mon-sem">Sem BEES</b>';
      const raio = b && b.raio_percentual !== null ? `<b>${monQtde(b.raio_percentual)}%</b>` : '<b class="mon-sem">-</b>';
      const pendente = b && b.pendente_valor !== null ? `<b>${monDinheiro(b.pendente_valor)}</b>` : '<b class="mon-sem">-</b>';
      const saida = monQuando(m.saida || (b && b.inicio));
      return `<div class="mon-rota ${aberta ? "is-open" : ""}">
          <button class="mon-rota-cab" type="button" data-mon-rota="${escapeHtml(chave)}" aria-expanded="${aberta}">
            <i class="bi bi-chevron-${aberta ? "down" : "right"}" aria-hidden="true"></i>
            <span class="mon-rota-quem"><b>${escapeHtml(monMotorista(m))}</b><small>${escapeHtml(m.placa || "Sem placa")}, ${escapeHtml(m.operacao)}</small></span>
            <span><small>Mapa</small><b>${escapeHtml(m.mapa)}</b></span>
            <span><small>Saída</small><b>${escapeHtml(saida || "-")}</b></span>
            <span class="mon-rota-visitas"><small>Visitas feitas</small>${visitas}</span>
            <span><small>No raio</small>${raio}</span>
            <span><small>A entregar</small>${pendente}</span>
          </button>
          ${aberta ? `<div class="mon-rota-corpo">${renderMonMapa(m)}</div>` : ""}
        </div>`;
    }

    async function monCarregarMapa(chave, { silent = false } = {}) {
      const vez = monVez(`mapa-${chave}`);
      const anterior = monUi.detalhes[chave] || {};
      if (!silent) { monUi.detalhes[chave] = { ...anterior, erro: "" }; renderMonRotas(); }
      const atual = () => vez === monUi.seq[`mapa-${chave}`];
      const detalhe = req(monUrl(`mapas/${chave}`)).then(d => ({ detalhe: d, erro: "" }), e => ({ erro: e.message || "Não foi possível abrir o mapa." }));
      const cobrancas = req(monUrl(`mapas/${chave}/cobrancas`), { timeoutMs: 60000 }).then(c => ({ cobrancas: c, erroCobrancas: "" }), e => ({ erroCobrancas: e.message || "Não foi possível buscar as cobranças." }));
      for (const parte of [detalhe, cobrancas]) {
        const resultado = await parte;
        if (!atual()) return;
        monUi.detalhes[chave] = { ...monUi.detalhes[chave], ...resultado };
        if (monUi.aberta === chave) renderMonRotas();
      }
    }

    function renderMonMapa(m) {
      const chave = monChave(m);
      const d = monUi.detalhes[chave] || {};
      if (d.erro) return monErro(d.erro, `mapa:${chave}`);
      if (!d.detalhe) return monCarregando("Buscando os clientes...");
      const clientes = d.detalhe.clientes || [];
      const lote = d.lote;
      const temLote = d.cobrancas?.lote_numus;
      const botaoLote = !temLote ? "" : lote?.situacao === "andamento"
        ? `<button class="btn btn-outline-secondary btn-sm" type="button" disabled><span class="spinner-border spinner-border-sm me-1" aria-hidden="true"></span>Montando PDF ${lote.total ? `${lote.feitos} de ${lote.total}` : ""}</button>`
        : lote?.tem_pdf ? `<a class="btn btn-success btn-sm" href="${escapeHtml(monUrl(`documentos/${lote.id}/pdf`))}" target="_blank" rel="noopener"><i class="bi bi-file-earmark-pdf me-1" aria-hidden="true"></i>Abrir PDF do mapa (${lote.gerados})</a>`
        : `<button class="btn btn-outline-secondary btn-sm" type="button" data-mon-lote="${escapeHtml(chave)}"><i class="bi bi-download me-1" aria-hidden="true"></i>Cobranças Numus do mapa em PDF</button>`;
      const avisos = [d.erroCobrancas, d.cobrancas?.aviso, d.cobrancas?.promax_falhou ? "Boletos do Promax indisponíveis agora." : "", lote?.erro].filter(Boolean);
      const b = m.bees;
      const aparelho = b ? [b.ultimo_evento ? `Último sinal ${monQuando(b.ultimo_evento)}` : "", b.bateria !== null ? `bateria ${monQtde(b.bateria)}%` : "", b.gps === false ? "GPS desligado" : ""].filter(Boolean).join(", ") : "";
      return `<div class="mon-acoes"><button class="btn btn-outline-primary btn-sm" type="button" data-mon-ver-relacao="${escapeHtml(chave)}"><i class="bi bi-list-check me-1" aria-hidden="true"></i>Relação de produtos</button>${botaoLote}${aparelho ? `<span class="mon-aparelho">${escapeHtml(aparelho)}</span>` : ""}</div>
        ${avisos.map(a => `<div class="alert alert-warning py-2 mb-2" role="status">${escapeHtml(a)}</div>`).join("")}
        ${clientes.length ? renderMonClientes(m, clientes, d) : monVazio("As notas deste mapa ainda não chegaram do BEES nem do Promax.")}`;
    }

    function renderMonClientes(m, clientes, d) {
      const chave = monChave(m);
      const { conta, opcoes, atual } = monFiltro(chave, clientes);
      const achados = new Set(monAchados().filter(a => monChave(a) === chave).map(a => a.cliente));
      // O cliente buscado aparece sempre, mesmo fora do filtro, e em primeiro.
      const lista = [...clientes.filter(c => achados.has(c.cliente)), ...clientes.filter(c => !achados.has(c.cliente) && (atual === "todos" || monGrupoCliente(c) === atual))];
      return `<div class="mon-filtro-rota" role="group" aria-label="Mostrar clientes">${opcoes.map(([id, nome]) => `<button type="button" data-mon-filtro="${id}" aria-pressed="${atual === id}">${nome} <b>${conta[id]}</b></button>`).join("")}</div>
        ${lista.length ? lista.map(c => renderMonCliente(m, c, d, achados.has(c.cliente))).join("") : monVazio("Nenhum cliente neste filtro.")}`;
    }

    function renderMonVisita(v, extra = "") {
      if (!v) return `<div class="mon-visita">${extra}</div>`;
      const partes = [];
      if (v.chegada) partes.push(`Chegou ${monQuando(v.chegada)}`);
      else if (v.previsao) partes.push(`Previsto ${monQuando(v.previsao)}`);
      if (v.minutos !== null && v.chegada) partes.push(`${monQtde(v.minutos)} min no cliente`);
      const raio = v.dentro_do_raio === null ? "" : v.dentro_do_raio ? clientesTag("Dentro do raio", "ok", "bi-geo-alt") : clientesTag("Fora do raio", "err", "bi-geo-alt");
      return `<div class="mon-visita">${clientesTag(v.status_texto, v.tom)}${raio}${partes.length ? `<small>${escapeHtml(partes.join(", "))}</small>` : ""}${extra}</div>`;
    }

    function renderMonCliente(m, c, d, achado = false) {
      const notas = c.notas.length ? c.notas.map(n => {
        const cobranca = d.cobrancas?.notas?.[`${c.cliente}-${n.nota}`];
        return `<div class="mon-nota"><span><small>Nota</small>${escapeHtml(n.nota)}</span><span class="mon-n"><small>Valor</small><b>${monDinheiro(n.total)}</b></span><div class="mon-cobranca">${monNotaBees(n.bees)}${renderMonCobranca(m, c, n, cobranca, d)}</div></div>`;
      }).join("") : `<div class="mon-nota"><span class="mon-sem">Nota ainda não importada do Promax</span></div>`;
      const avisar = `<button class="btn btn-outline-primary btn-sm" type="button" data-mon-avisar="${escapeHtml(`${monChave(m)}/${c.cliente}`)}" aria-label="Avisar o grupo sobre ${escapeHtml(c.nome || c.cliente)}"><i class="bi bi-megaphone me-1" aria-hidden="true"></i>Avisar</button>${monAvisoEtiqueta(c.aviso)}`;
      return `<article class="mon-cliente ${achado ? "is-achado" : ""}"><div class="mon-cliente-quem"><button type="button" class="mon-link" data-mon-ficha="${escapeHtml(`${m.filial}/${c.cliente}`)}">${escapeHtml(c.nome || `NB ${c.cliente}`)}</button><small>NB ${escapeHtml(c.cliente)}</small>${renderMonVisita(c.bees, avisar)}</div><div class="mon-notas">${notas}</div></article>`;
    }

    function monNotaBees(b) {
      if (!b) return "";
      const partes = [];
      if (b.tipo === "TROCA") partes.push(clientesTag("Troca", "neutral"));
      if (b.recebido && b.forma === "CASH") partes.push(clientesTag("Pago na entrega (BEES)", "ok", "bi-check2-circle"));
      else if (b.forma === "BANK_SLIP") partes.push(clientesTag("Vai no boleto (BEES)", "info"));
      if (b.motivo) partes.push(clientesTag(b.motivo, "err"));
      return partes.length ? `<div class="mon-visita mb-1">${partes.join("")}</div>` : "";
    }

    function renderMonCobranca(m, c, n, cobranca, d) {
      if (!cobranca) return d.erroCobrancas ? "" : d.cobrancas ? '<span class="mon-sem">Sem Pix ou boleto</span>' : '<span class="mon-sem">Buscando Pix e boleto...</span>';
      if (cobranca.paga) return clientesTag(cobranca.pago_em ? `Paga em ${cobranca.pago_em}` : "Paga", "ok", "bi-check2-circle");
      const base = `${CONFIG.endpoints.clientes.ficha}/${encodeURIComponent(m.filial)}/${encodeURIComponent(c.cliente)}`;
      const varias = cobranca.numus.length + cobranca.promax.length > 1;
      const partes = cobranca.numus.map(p => {
        const url = `${base}/payip/${encodeURIComponent(p.payment_id)}`;
        const vence = p.vencimento ? `<small>Vence ${escapeHtml(p.vencimento)}${varias ? `, R$ ${escapeHtml(p.valor)}` : ""}</small>` : "";
        return `<div class="mon-cobranca-linha">${vence}<button class="btn btn-outline-primary btn-sm" type="button" data-mon-pix="${escapeHtml(url)}" aria-label="Copiar Pix da nota ${escapeHtml(n.nota)}"><i class="bi bi-qr-code me-1" aria-hidden="true"></i>Copiar Pix</button><a class="btn btn-outline-primary btn-sm" href="${escapeHtml(url)}/pdf" target="_blank" rel="noopener" aria-label="${p.so_pix ? "PDF do Pix" : "Boleto Numus"} da nota ${escapeHtml(n.nota)}"><i class="bi bi-${p.so_pix ? "file-earmark-pdf" : "upc-scan"} me-1" aria-hidden="true"></i>${p.so_pix ? "PDF do Pix" : "Boleto Numus"}</a></div>`;
      });
      cobranca.promax.forEach(p => partes.push(`<div class="mon-cobranca-linha">${p.vencimento ? `<small>Vence ${escapeHtml(p.vencimento)}</small>` : ""}<a class="btn btn-outline-primary btn-sm" href="${escapeHtml(`${base}/boletos/${encodeURIComponent(p.nosso_numero)}/pdf`)}" target="_blank" rel="noopener" aria-label="Boleto Promax da nota ${escapeHtml(n.nota)}"><i class="bi bi-upc-scan me-1" aria-hidden="true"></i>Boleto Promax</a></div>`));
      return partes.join("") || '<span class="mon-sem">Sem Pix ou boleto</span>';
    }

    async function monCopiarPix(botao) {
      const original = botao.innerHTML;
      botao.disabled = true;
      botao.innerHTML = '<span class="spinner-border spinner-border-sm me-1" aria-hidden="true"></span>Buscando';
      try {
        const resposta = await req(botao.dataset.monPix, { timeoutMs: 20000 });
        const pix = resposta.cobranca?.pix_copia_cola || "";
        if (pix) await monCopiar(pix, "Pix copiado. Cole no WhatsApp do cliente.");
        else monRecado("Esta cobrança não tem Pix na Numus. Use o boleto.");
      } catch (error) {
        monRecado(`Não consegui buscar o Pix: ${error.message}`);
      } finally {
        botao.disabled = false;
        botao.innerHTML = original;
      }
    }

    async function monMontarLote(chave) {
      const guardar = lote => { monUi.detalhes[chave] = { ...monUi.detalhes[chave], lote }; renderMonRotas(); };
      try {
        let { lote } = await req(monUrl(`mapas/${chave}/documentos`), { method: "POST" });
        guardar(lote);
        while (lote.situacao === "andamento") {
          await new Promise(ok => setTimeout(ok, 3000));
          lote = (await req(monUrl(`documentos/${lote.id}`))).lote;
          guardar(lote);
        }
      } catch (error) {
        guardar({ situacao: "erro", erro: error.message || "Não foi possível montar o PDF." });
      }
    }

    // ---------------------------------------------------------------- relação de produtos
    function monPrepararRelacao() {
      const select = monEl("monMapa");
      if (!select || !monUi.rotas) return;
      const mapas = monUi.rotas.mapas.filter(m => m.situacao !== "parado");
      const atual = select.value;
      select.innerHTML = mapas.length ? mapas.map(m => `<option value="${escapeHtml(monChave(m))}">${escapeHtml(`${m.mapa}, ${monMotorista(m)} (${m.operacao})`)}</option>`).join("") : '<option value="">Nenhum mapa aberto</option>';
      if (mapas.some(m => monChave(m) === atual)) select.value = atual;
      if (select.value && monUi.relacao?.chave !== select.value) monCarregarRelacao(select.value);
      if (!select.value) { monEl("monItens").innerHTML = ""; monEl("monFolha").innerHTML = monVazio("Nenhum mapa aberto agora."); }
    }

    async function monCarregarRelacao(chave) {
      const vez = monVez("relacao");
      monUi.relacao = { chave, itens: null };
      monUi.item = "";
      monEl("monDupla").classList.remove("is-aberta");
      monEl("monItens").innerHTML = monCarregando("Buscando os produtos...");
      monEl("monFolha").innerHTML = "";
      try {
        const dados = await req(monUrl(`mapas/${chave}/relacao`));
        if (vez !== monUi.seq.relacao) return;
        monUi.relacao = { chave, ...dados };
        renderMonRelacao();
      } catch (error) {
        if (vez !== monUi.seq.relacao) return;
        monUi.relacao = null;
        monEl("monItens").innerHTML = monErro(error.message || "Não foi possível buscar os produtos.", "relacao");
      }
    }

    function monSoma(itens) {
      const totais = {};
      itens.forEach(i => { totais[i.unidade] = (totais[i.unidade] || 0) + i.qtde; });
      return Object.entries(totais).sort((a, b) => b[1] - a[1]).map(([u, q]) => `${monQtde(q)} ${u}`.trim()).join(" + ");
    }

    function monAgrupar(itens, campo) {
      const grupos = new Map();
      itens.forEach(i => { if (!grupos.has(i[campo])) grupos.set(i[campo], []); grupos.get(i[campo]).push(i); });
      const total = g => g.reduce((s, i) => s + i.qtde, 0);
      return Array.from(grupos.values()).sort((a, b) => total(b) - total(a));
    }

    function monRecorte() {
      const porProduto = monUi.por === "produto";
      const itens = (monUi.relacao?.itens || []).filter(i => i[monUi.por] === monUi.item);
      if (!itens.length) return null;
      const mapa = monUi.rotas?.mapas.find(m => monChave(m) === monUi.relacao.chave);
      return {
        porProduto, itens, nome: porProduto ? itens[0].descricao : itens[0].nome, codigo: monUi.item,
        mapa: monUi.relacao.mapa, motorista: mapa ? monMotorista(mapa) : "", total: monSoma(itens),
        linhas: monAgrupar(itens, porProduto ? "cliente" : "produto").map(g => ({ codigo: porProduto ? g[0].cliente : g[0].produto, nome: porProduto ? g[0].nome : g[0].descricao, qtde: monSoma(g), lancamentos: g.reduce((s, i) => s + i.lancamentos, 0), notas: Array.from(new Set(g.flatMap(i => i.notas))) }))
      };
    }

    function renderMonRelacao() {
      const alvo = monEl("monItens");
      const itens = monUi.relacao?.itens;
      if (!alvo || !itens) return;
      const porProduto = monUi.por === "produto";
      const busca = monEl("monItemBusca").value.trim().toLowerCase();
      monEl("monItemBusca").placeholder = porProduto ? "Código ou nome do produto" : "NB ou nome do cliente";
      if (!itens.length) {
        alvo.innerHTML = "";
        monEl("monFolha").innerHTML = monVazio(monUi.relacao.sem_produto ? "A última 03.02.37 deste mapa veio sem os itens. A relação aparece quando ela for importada com itens." : "As notas deste mapa ainda não chegaram na importação do Promax.");
        return;
      }
      const grupos = monAgrupar(itens, monUi.por);
      if (!grupos.some(g => g[0][monUi.por] === monUi.item)) monUi.item = grupos[0][0][monUi.por];
      const nome = g => porProduto ? g[0].descricao : g[0].nome;
      const visiveis = grupos.filter(g => !busca || `${g[0][monUi.por]} ${nome(g)}`.toLowerCase().includes(busca));
      alvo.innerHTML = visiveis.length ? `<table class="table mon-tabela"><thead><tr><th>${porProduto ? "Produto" : "Cliente"}</th><th class="mon-n">${porProduto ? "No carro" : "Total"}</th><th class="mon-n">${porProduto ? "Clientes" : "Produtos"}</th></tr></thead><tbody>${visiveis.map(g => {
        const id = g[0][monUi.por];
        const ativo = id === monUi.item;
        return `<tr class="${ativo ? "is-on" : ""}" data-mon-item="${escapeHtml(id)}"><td><button type="button" ${ativo ? 'aria-current="true"' : ""}><b>${escapeHtml(nome(g))}</b><small>${escapeHtml(id)}</small></button></td><td class="mon-n">${escapeHtml(monSoma(g))}</td><td class="mon-n">${new Set(g.map(i => porProduto ? i.cliente : i.produto)).size}</td></tr>`;
      }).join("")}</tbody></table>` : monVazio("Nada encontrado neste mapa.");
      renderMonFolha();
    }

    function renderMonFolha() {
      const alvo = monEl("monFolha");
      const r = monRecorte();
      if (!alvo) return;
      if (!r) { alvo.innerHTML = ""; return; }
      const quantos = `${r.linhas.length} ${r.porProduto ? (r.linhas.length === 1 ? "cliente" : "clientes") : (r.linhas.length === 1 ? "produto" : "produtos")}`;
      const pdf = `${monUrl(`mapas/${monUi.relacao.chave}/relacao.pdf`)}?${new URLSearchParams({ por: monUi.por, codigo: r.codigo, motorista: r.motorista })}`;
      alvo.innerHTML = `<div class="mon-folha-cab"><div><h3>${escapeHtml(r.nome)}</h3><div>${r.porProduto ? "Código" : "NB"} ${escapeHtml(r.codigo)}, mapa ${escapeHtml(r.mapa)}</div></div><div class="mon-folha-total"><b>${escapeHtml(r.total)}</b><span>${quantos}</span></div></div>
        <div class="mon-acoes"><button class="btn btn-primary" type="button" data-mon-copiar="imagem"><i class="bi bi-image me-1" aria-hidden="true"></i>Copiar imagem</button><button class="btn btn-outline-primary" type="button" data-mon-copiar="texto"><i class="bi bi-clipboard me-1" aria-hidden="true"></i>Copiar texto</button><a class="btn btn-outline-secondary" href="${escapeHtml(pdf)}" target="_blank" rel="noopener"><i class="bi bi-file-earmark-pdf me-1" aria-hidden="true"></i>PDF</a></div>
        <table class="table mon-tabela"><thead><tr><th>${r.porProduto ? "NB" : "Código"}</th><th>${r.porProduto ? "Cliente" : "Produto"}</th><th class="mon-n">Qtde</th></tr></thead><tbody>${r.linhas.map(l => `<tr><td>${escapeHtml(l.codigo)}</td><td>${escapeHtml(l.nome)}${l.lancamentos > 1 ? `<small>${l.lancamentos} lançamentos, ${l.notas.length === 1 ? "nota" : "notas"} ${escapeHtml(l.notas.join(", "))}</small>` : ""}</td><td class="mon-n mon-forte">${escapeHtml(l.qtde)}</td></tr>`).join("")}</tbody></table>`;
    }

    function monTextoRelacao(r) {
      return `*${r.codigo} ${r.nome}*\nMapa ${r.mapa}, ${r.motorista}\nTotal: ${r.total}\n\n${r.linhas.map(l => `${l.qtde} | ${l.codigo} ${l.nome}`).join("\n")}`;
    }

    // Imagem da relação sempre em fundo claro: vai para o WhatsApp do motorista, não depende do tema do painel.
    function monImagemRelacao(r) {
      const largura = 820, linha = 46, fonte = "Montserrat, Arial, sans-serif";
      const tela = document.createElement("canvas");
      tela.width = largura;
      tela.height = 184 + linha * r.linhas.length;
      const c = tela.getContext("2d");
      const escrever = (texto, x, y, estilo, cor, max, direita) => {
        c.font = `${estilo} ${fonte}`; c.fillStyle = cor; c.textAlign = direita ? "right" : "left";
        let t = String(texto);
        while (max && t.length > 1 && c.measureText(t).width > max) t = `${t.replace(/…$/, "").slice(0, -1)}…`;
        c.fillText(t, x, y);
      };
      c.fillStyle = "#ffffff"; c.fillRect(0, 0, largura, tela.height);
      c.fillStyle = "#22316b"; c.fillRect(0, 0, largura, 124);
      c.fillStyle = "#e8a317"; c.fillRect(0, 124, largura, 6);
      escrever(`${r.codigo} ${r.nome}`, 28, 52, "800 32px", "#ffffff", largura - 56);
      escrever(r.total, largura - 28, 98, "800 32px", "#ffffff", 0, true);
      const larguraTotal = c.measureText(r.total).width;
      escrever(`Mapa ${r.mapa}, ${r.motorista}`, 28, 96, "500 22px", "#ffffff", largura - 90 - larguraTotal);
      escrever(r.porProduto ? "NB" : "Código", 28, 162, "700 20px", "#22316b");
      escrever(r.porProduto ? "Cliente" : "Produto", 150, 162, "700 20px", "#22316b");
      escrever("Qtde", largura - 28, 162, "700 20px", "#22316b", 0, true);
      r.linhas.forEach((l, i) => {
        const y = 176 + i * linha;
        c.fillStyle = i % 2 ? "#ffffff" : "#eef1f8"; c.fillRect(0, y, largura, linha);
        escrever(l.qtde, largura - 28, y + 31, "800 24px", "#1a1a1a", 0, true);
        const ocupado = c.measureText(l.qtde).width;
        escrever(l.codigo, 28, y + 31, "500 22px", "#1a1a1a", 112);
        escrever(l.nome, 150, y + 31, "500 22px", "#1a1a1a", largura - 200 - ocupado);
      });
      return new Promise((ok, erro) => tela.toBlob(blob => blob ? ok(blob) : erro(new Error("imagem")), "image/png"));
    }

    async function monCopiarRelacao(tipo) {
      const r = monRecorte();
      if (!r) return;
      if (tipo === "texto") { monCopiar(monTextoRelacao(r), "Texto copiado. Cole no WhatsApp do motorista."); return; }
      const imagem = monImagemRelacao(r);
      try {
        // A imagem entra como promessa: o Safari só aceita copiar dentro do clique.
        await navigator.clipboard.write([new ClipboardItem({ "image/png": imagem })]);
        monRecado("Imagem copiada. Cole no WhatsApp do motorista.");
      } catch (_) {
        const link = document.createElement("a");
        link.href = URL.createObjectURL(await imagem);
        link.download = `relacao-mapa-${r.mapa}-${r.codigo}.png`;
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 10000);
        monRecado("Este navegador não copia imagem. Baixei o arquivo para você anexar.");
      }
    }

    // ---------------------------------------------------------------- devoluções seguidas
    async function monCarregarDevolucoes() {
      const alvo = monEl("monDevLista");
      if (!alvo) return;
      const vez = monVez("devolucoes");
      if (!alvo.querySelector("table")) alvo.innerHTML = monCarregando("Buscando as devoluções...");
      const params = new URLSearchParams({ dias: String(monUi.dias) });
      const filial = monEl("monDevFilial").value;
      if (filial) params.set("filial", filial);
      try {
        const d = await req(`${monUrl("devolucoes")}?${params}`);
        if (vez === monUi.seq.devolucoes) alvo.innerHTML = renderMonDevolucoes(d);
      } catch (error) {
        if (vez === monUi.seq.devolucoes) alvo.innerHTML = monErro(error.message || "Não foi possível buscar as devoluções.", "devolucoes");
      }
    }

    function renderMonDevolucoes(d) {
      if (!d.clientes.length) return monVazio(`Nenhum cliente devolveu em 2 dias ou mais nos últimos ${d.dias} dias.`);
      const n = d.clientes.length;
      const linhas = d.clientes.map(c => `<tr>
          <td><button type="button" class="mon-link" data-mon-ficha="${escapeHtml(`${c.filial}/${c.cliente}`)}">${escapeHtml(c.nome || "Nome não encontrado")}</button><small>NB ${escapeHtml(c.cliente)}, ${escapeHtml(c.operacao)}${c.setor ? `, setor ${escapeHtml(c.setor)}` : ""}</small></td>
          <td><div class="mon-fita" role="img" aria-label="${c.dias_com_devolucao} dias com devolução em ${d.dias} dias">${Array.from(c.faixa).map(s => `<i class="${s === "x" ? "dev" : s === "o" ? "ok" : ""}">${s === "x" ? "×" : ""}</i>`).join("")}</div>${c.seguidas > 1 ? `<small class="mon-alerta">As últimas ${c.seguidas} entregas voltaram</small>` : ""}</td>
          <td class="mon-n mon-forte" data-rotulo="Dias com devolução">${c.dias_com_devolucao}</td>
          <td class="mon-n" data-rotulo="Valor devolvido">${monDinheiro(c.valor)}</td>
          <td data-rotulo="Motivo mais comum">${escapeHtml(c.motivo)}</td>
          <td data-rotulo="Rota aberta">${c.mapa_hoje ? `<span class="pill warn"><i class="bi bi-truck" aria-hidden="true"></i>Mapa ${escapeHtml(c.mapa_hoje)}</span>` : '<span class="mon-sem">Sem rota</span>'}</td>
        </tr>`).join("");
      return `<p class="mon-frase"><b>${n} ${n === 1 ? "cliente devolveu" : "clientes devolveram"}</b> em 2 dias ou mais. ${d.em_rota ? `<b>${d.em_rota}</b> ${d.em_rota === 1 ? "está" : "estão"} em rota agora.` : "Nenhum está em rota agora."}</p>
        <div class="mon-legenda mon-fita"><span><i class="dev">×</i>devolveu</span><span><i class="ok"></i>recebeu normal</span><span><i></i>sem entrega</span></div>
        <div class="mon-rolagem"><table class="table mon-tabela mon-dev"><thead><tr><th>Cliente</th><th>Últimos ${d.dias} dias</th><th class="mon-n">Dias com devolução</th><th class="mon-n">Valor</th><th>Motivo mais comum</th><th>Rota aberta</th></tr></thead><tbody>${linhas}</tbody></table></div>
        <p class="form-text">A devolução aparece aqui depois do fechamento do mapa no Promax.</p>`;
    }

    // ---------------------------------------------------------------- clientes
    async function monBuscarClientes() {
      const alvo = monEl("monClientesLista");
      const busca = monEl("monClientesBusca").value.trim();
      const filial = monEl("monClientesFilial").value;
      if (busca.length < 2) { alvo.innerHTML = monVazio("Digite pelo menos 2 caracteres."); return; }
      const vez = monVez("clientes");
      alvo.innerHTML = monCarregando("Buscando...");
      const params = new URLSearchParams({ busca });
      if (filial) params.set("filial", filial);
      try {
        const [dados, rota] = await Promise.all([
          req(`${CONFIG.endpoints.clientes.busca}?${params}`),
          filial ? req(`${monUrl("clientes-em-rota")}?${new URLSearchParams({ filial })}`).catch(() => ({ clientes: {} })) : { clientes: {} }
        ]);
        if (vez !== monUi.seq.clientes) return;
        const lista = dados.clientes || [];
        alvo.innerHTML = lista.length ? lista.map(c => renderMonResultado(c, rota.clientes[c.cliente])).join("") + (lista.length >= Number(dados.limite || 10) ? `<p class="form-text">Mostrando os ${lista.length} primeiros. Refine a busca para ver outros.</p>` : "") : monVazio("Nenhum cliente encontrado nesta operação.");
      } catch (error) {
        if (vez === monUi.seq.clientes) alvo.innerHTML = monErro(error.message || "Não foi possível buscar agora.", "clientes");
      }
    }

    function renderMonResultado(c, mapa) {
      return `<article class="mon-resultado"><div><b>${escapeHtml(c.nome || c.razao_social || `NB ${c.cliente}`)}</b><small>NB ${escapeHtml(c.cliente)}, ${escapeHtml(c.cidade || "sem cidade")}, setor ${escapeHtml(clientesChave(c.setor) || "-")}</small><div class="mon-visita">${mapa ? `<span class="pill warn"><i class="bi bi-truck" aria-hidden="true"></i>No mapa ${escapeHtml(mapa)}</span>` : ""}${clientesBadgesResultado(c)}</div></div>
        ${fichaTelefones(c)}
        <button class="btn btn-outline-primary" type="button" data-mon-ficha="${escapeHtml(`${c.filial}/${c.cliente}`)}"><i class="bi bi-person-lines-fill me-1" aria-hidden="true"></i>Ver ficha completa</button></article>`;
    }

    // ---------------------------------------------------------------- eventos
    function monRepetir(alvo) {
      if (alvo === "rotas") syncMonitoramento();
      else if (alvo === "devolucoes") monCarregarDevolucoes();
      else if (alvo === "clientes") monBuscarClientes();
      else if (alvo === "relacao") monPrepararRelacao();
      else if (alvo.startsWith("mapa:")) monCarregarMapa(alvo.slice(5));
    }

    function setupMonitoramento() {
      const pane = monEl("monitoramentoPane");
      if (!pane) return;
      pane.addEventListener("click", event => {
        const achar = seletor => event.target.closest(seletor);
        let el;
        if ((el = achar("[data-mon-aba]"))) monAbrirAba(el.dataset.monAba);
        else if ((el = achar("[data-mon-repetir]"))) monRepetir(el.dataset.monRepetir);
        else if ((el = achar("[data-mon-ficha]"))) { const [filial, cliente] = el.dataset.monFicha.split("/"); abrirFichaCliente(filial, cliente); }
        else if ((el = achar("[data-mon-bees]"))) { if (el.dataset.monBees === "agenda") monAbrirAgenda(); else monPedirBees(); }
        else if (achar("[data-mon-agenda-fechar]")) monEl("monAgenda").close();
        else if ((el = achar("[data-mon-avisar]"))) monAbrirAviso(el.dataset.monAvisar);
        else if ((el = achar("[data-mon-pix]"))) monCopiarPix(el);
        else if ((el = achar("[data-mon-lote]"))) monMontarLote(el.dataset.monLote);
        else if ((el = achar("[data-mon-ver-relacao]"))) { monPrepararRelacao(); monEl("monMapa").value = el.dataset.monVerRelacao; monAbrirAba("relacao"); }
        else if ((el = achar("[data-mon-filtro]"))) { monUi.filtros[monUi.aberta] = el.dataset.monFiltro; renderMonRotas(); }
        else if ((el = achar("[data-mon-rota]"))) {
          const chave = el.dataset.monRota;
          monUi.aberta = monUi.aberta === chave ? "" : chave;
          renderMonRotas();
          monEl("monRotasLista").querySelector(`[data-mon-rota="${CSS.escape(chave)}"]`)?.focus({ preventScroll: true });
          if (monUi.aberta) monCarregarMapa(chave);
        }
        else if ((el = achar("[data-mon-item]"))) { monUi.item = el.dataset.monItem; renderMonRelacao(); monEl("monDupla").classList.add("is-aberta"); }
        else if ((el = achar("[data-mon-copiar]"))) monCopiarRelacao(el.dataset.monCopiar);
        else if ((el = achar("[data-mon-por]"))) {
          monUi.por = el.dataset.monPor; monUi.item = ""; monEl("monItemBusca").value = ""; monEl("monDupla").classList.remove("is-aberta");
          pane.querySelectorAll("[data-mon-por]").forEach(b => b.setAttribute("aria-pressed", String(b === el)));
          renderMonRelacao();
        }
        else if ((el = achar("[data-mon-dias]"))) {
          monUi.dias = Number(el.dataset.monDias);
          pane.querySelectorAll("[data-mon-dias]").forEach(b => b.setAttribute("aria-pressed", String(b === el)));
          monCarregarDevolucoes();
        }
        else if (achar("#monVoltar")) monEl("monDupla").classList.remove("is-aberta");
      });
      setupMonitoramentoAvisos();
      monEl("monAgendaForm").addEventListener("submit", monSalvarAgenda);
      monEl("monRotasLista").addEventListener("toggle", event => {
        const grupo = event.target;
        if (grupo.open && grupo.dataset.grupoMon && !grupo.querySelector(".mon-rota")) renderMonRotas();
      }, true);
      monEl("monRotasFilial").addEventListener("change", renderMonRotas);
      monEl("monRotasBusca").addEventListener("input", monBuscarRota);
      pane.querySelector(".mon-subabas").addEventListener("keydown", event => {
        const passo = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
        const destino = passo ? MON_ABAS[(MON_ABAS.indexOf(monUi.aba) + passo + MON_ABAS.length) % MON_ABAS.length] : { Home: MON_ABAS[0], End: MON_ABAS[MON_ABAS.length - 1] }[event.key];
        if (!destino) return;
        event.preventDefault();
        monAbrirAba(destino);
        pane.querySelector(`[data-mon-aba="${destino}"]`).focus();
      });
      monEl("monMapa").addEventListener("change", event => { if (event.target.value) monCarregarRelacao(event.target.value); });
      monEl("monItemBusca").addEventListener("input", renderMonRelacao);
      monEl("monDevFilial").addEventListener("change", monCarregarDevolucoes);
      monEl("monClientesForm").addEventListener("submit", event => { event.preventDefault(); monBuscarClientes(); });
      // Com a aba aberta, as rotas se atualizam sozinhas.
      monUi.timer = setInterval(() => {
        if (!document.hidden && pane.classList.contains("active") && monUi.aba === "rotas" && monUi.rotas) syncMonitoramento({ silent: true });
      }, MON_ATUALIZA_MS);
    }
