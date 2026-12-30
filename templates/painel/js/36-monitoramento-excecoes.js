    // Datas de entrega no BEES One: exceção (um dia) ou fixo (toda semana). A fila guarda e o robô lança.
    const monExc = { parte: "", modo: "excecao", tipo: "inclusao", dias: new Set(), clientes: [], maximo: 30, aguarda: null, busca: null, enviando: false };
    const MON_EXC_STATUS = {
      fila: ["Na fila", "neutral"], enviando: ["Lançando", "info"], salva: ["No BEES", "ok"], ja_existia: ["Já estava no BEES", "ok"],
      recusada: ["Recusada", "err"], falhou: ["Falhou", "err"], conferir: ["Confira no BEES", "warn"], cancelada: ["Cancelada", "neutral"]
    };

    function monExcDia(iso) { return String(iso || "").slice(0, 10).split("-").reverse().slice(0, 2).join("/"); }
    function monExcQuando(iso) { const q = monQuando(iso); return q.includes(" ") ? `em ${q.replace(" ", " às ")}` : `às ${q}`; }
    // Quem só envia ou só acompanha não vê o seletor; quem faz os dois escolhe.
    function monExcMostrarParte(parte = monExc.parte) {
      const pode = { enviar: state.panel?.canMonitoramentoExcecoes, gerencial: state.panel?.canMonitoramentoExcecoesGerencial };
      monExc.parte = pode[parte] ? parte : pode.enviar ? "enviar" : "gerencial";
      monEl("monExcPartes").hidden = !(pode.enviar && pode.gerencial);
      document.querySelectorAll("[data-mon-exc-parte]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.monExcParte === monExc.parte)));
      monEl("monExcEnvio").hidden = monExc.parte !== "enviar";
      monEl("monExcGerencial").hidden = monExc.parte !== "gerencial";
      return monExc.parte;
    }
    function monExcTexto(e) { return e.tipo === "fixo" ? `Fixo: ${e.dias_fixos.join(", ")}` : `${e.tipo === "exclusao" ? "Tirar" : "Incluir"} entrega em ${monExcDia(e.data_entrega)}`; }
    function monExcModo(modo) {
      monExc.modo = modo;
      document.querySelectorAll("[data-mon-exc-modo]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.monExcModo === modo)));
      document.querySelectorAll("[data-mon-exc-campos]").forEach(c => { c.hidden = c.dataset.monExcCampos !== modo; });
      monEl("monExcLegenda").textContent = modo === "fixo" ? "Dias fixos" : "Data";
      monExcAviso("");
      monExcControles();
    }
    function monExcDiasEscolhidos() { return Array.from(document.querySelectorAll("[data-mon-exc-dia]")).filter(b => monExc.dias.has(b.dataset.monExcDia)); }
    function monExcMarcarDias() { document.querySelectorAll("[data-mon-exc-dia]").forEach(b => b.setAttribute("aria-pressed", String(monExc.dias.has(b.dataset.monExcDia)))); monExcControles(); }
    function monExcAviso(texto, erro = false) {
      const alvo = monEl("monExcStatus");
      alvo.textContent = texto;
      alvo.className = `m-0${erro ? " text-danger" : ""}`;
    }

    async function monCarregarExcecoes() {
      if (monExcMostrarParte() === "gerencial") return monCarregarGerencial();
      const alvo = monEl("monExcFila");
      const vez = monVez("excecoes");
      if (!alvo.innerHTML) alvo.innerHTML = monCarregando("Buscando os envios...");
      clearTimeout(monExc.aguarda);
      try {
        const d = await req(monUrl("excecoes"));
        if (vez !== monUi.seq.excecoes) return;
        monExc.maximo = d.max_clientes;
        monEl("monExcRobo").innerHTML = monExcRobo(d.robo);
        alvo.innerHTML = renderMonExcFila(d.excecoes);
        // Enquanto houver algo na fila, a lista se atualiza sozinha.
        if (d.excecoes.some(e => ["fila", "enviando"].includes(e.status))) monExc.aguarda = setTimeout(() => { if (monUi.aba === "excecoes" && monExc.parte === "enviar" && !document.hidden && monEl("monExcecoes").offsetParent) monCarregarExcecoes(); }, 6000);
      } catch (error) {
        if (vez === monUi.seq.excecoes) alvo.innerHTML = monErro(error.message || "Não foi possível buscar os envios.", "excecoes");
      }
    }

    function monExcChave(c) { return `${c.filial}/${c.cliente}`; }

    function monExcRobo(robo) {
      const fila = "O que você enviar fica na fila até lá.";
      const texto = robo.situacao === "com_erro" ? `O robô não conseguiu entrar no BEES One: ${robo.erro}`
        : robo.situacao === "desligado" ? "O robô das datas está desligado. O que você enviar fica na fila até ele voltar."
        : robo.nota ? `O robô ainda não conseguiu entrar no BEES One: ${robo.nota} ${fila}`
        : !robo.operacoes.length ? `O robô está entrando no BEES One. ${fila}` : "";
      return texto ? `<div class="alert alert-warning">${escapeHtml(texto)}</div>` : "";
    }

    function renderMonExcFila(lista) {
      if (!lista.length) return monVazio("Nenhuma data enviada nos últimos 30 dias.");
      return `<h3 class="mon-exc-titulo">Enviadas</h3><div class="mon-rolagem"><table class="table mon-tabela mon-dev mon-exc-tabela"><thead><tr><th>Situação</th><th>Cliente</th><th>Data</th><th>Prazo do pedido</th><th>Enviada</th><th><span class="visually-hidden">Ações</span></th></tr></thead><tbody>${lista.map(e => {
        const [rotulo, tom] = MON_EXC_STATUS[e.status] || [e.status, "neutral"];
        const quem = `${e.nome || "cliente"} (NB ${e.cliente})`;
        return `<tr>
          <td>${clientesTag(rotulo, tom)}${[e.status === "salva" ? `Confirmada no BEES ${monExcQuando(e.fim_em)}` : "", e.mensagem].filter(Boolean).map(t => `<small>${escapeHtml(t)}</small>`).join("")}</td>
          <td><b>${escapeHtml(e.nome || "Nome não encontrado")}</b><small>NB ${escapeHtml(e.cliente)}, ${escapeHtml(e.operacao)}</small></td>
          <td data-rotulo="Data">${escapeHtml(monExcTexto(e))}</td>
          <td data-rotulo="Prazo do pedido">${e.prazo ? `${escapeHtml(monExcDia(e.prazo))} às ${escapeHtml(e.prazo.slice(11))}` : `<span class="mon-sem">${e.tipo === "fixo" ? "Não se aplica" : "Sem prazo"}</span>`}</td>
          <td data-rotulo="Enviada">${escapeHtml(monQuando(e.criado_em))}, ${escapeHtml(e.por)}</td>
          <td class="mon-bloco"><div class="mon-exc-fila-acoes">${e.pode_cancelar ? `<button type="button" class="btn btn-outline-secondary btn-sm" data-mon-exc-acao="cancelar" data-id="${e.id}" aria-label="Cancelar o envio de ${escapeHtml(quem)}">Cancelar</button>` : ""}${e.pode_repetir ? `<button type="button" class="btn btn-outline-primary btn-sm" data-mon-exc-acao="repetir" data-id="${e.id}" aria-label="Tentar de novo o envio de ${escapeHtml(quem)}">Tentar de novo</button>` : ""}</div></td>
        </tr>`;
      }).join("")}</tbody></table></div>`;
    }

    // -------------------------------------------------------------- formulário
    function monExcMostrarClientes() {
      monEl("monExcClientes").innerHTML = monExc.clientes.map(c => `<li><span><b>${escapeHtml(c.cliente)}</b> ${escapeHtml(c.nome)} <small>${escapeHtml(c.operacao)}</small></span><button type="button" data-mon-exc-tirar="${escapeHtml(monExcChave(c))}" aria-label="Tirar ${escapeHtml(c.nome || c.cliente)}"><i class="bi bi-x-lg" aria-hidden="true"></i></button></li>`).join("");
      monExcControles();
    }

    function monExcControles() {
      const n = monExc.clientes.length;
      const botao = monEl("monExcEnviar");
      botao.disabled = !n || monExc.enviando || (monExc.modo === "fixo" && !monExc.dias.size);
      botao.lastChild.textContent = n > 1 ? `Enviar ${n} para o BEES` : "Enviar para o BEES";
    }

    async function monExcBuscar() {
      const alvo = monEl("monExcAchados");
      const busca = monEl("monExcBusca").value.trim();
      const vez = monVez("excBusca");
      const filial = monFiliaisEscolhidas("monExcFilial");
      if (busca.length < 2) { alvo.innerHTML = ""; return; }
      if (!alvo.querySelector("ul")) alvo.innerHTML = monCarregando("Buscando...");
      try {
        const d = await req(`${monUrl("excecoes/clientes")}?${new URLSearchParams(filial ? { busca, filial } : { busca })}`);
        if (vez !== monUi.seq.excBusca) return;
        monExc.achados = (d.clientes || []).filter(c => !monExc.clientes.some(x => monExcChave(x) === monExcChave(c)));
        alvo.innerHTML = monExc.achados.length
          ? `<ul class="mon-exc-achados">${monExc.achados.map((c, i) => `<li><button type="button" data-mon-exc-por="${i}"><b>${escapeHtml(c.nome || "Nome não encontrado")}</b><small>NB ${escapeHtml(c.cliente)}, ${escapeHtml(c.operacao)}${c.cidade ? ` (${escapeHtml(c.cidade)})` : ""}</small></button></li>`).join("")}</ul>`
          : `<p class="form-text">Nenhum outro cliente encontrado${filial ? " nesta operação" : ""}.</p>`;
      } catch (error) {
        if (vez === monUi.seq.excBusca) alvo.innerHTML = `<p class="text-danger">${escapeHtml(error.message || "Não foi possível buscar agora.")}</p>`;
      }
    }

    function monExcEscolher(cliente) {
      if (!cliente) return;
      if (!cliente.alcanca) { monExcAviso(`A conta do BEES One usada pelo robô não tem acesso a ${cliente.operacao}.`, true); return; }
      if (monExc.clientes.length >= monExc.maximo) { monExcAviso(`O limite é de ${monExc.maximo} clientes por envio.`, true); return; }
      monExc.clientes.push(cliente);
      monEl("monExcBusca").value = "";
      monEl("monExcAchados").innerHTML = "";
      monExcAviso("");
      monExcMostrarClientes();
      monEl("monExcBusca").focus();
    }

    // O caso de todo dia: entrega amanhã (segunda, no sábado) e pedido até as 17:00 de hoje.
    function monExcDatasPadrao() {
      const agora = new Date();
      monEl("monExcEntrega").min = monAvisosDia(0);
      monEl("monExcEntrega").value = monAvisosDia(agora.getDay() === 6 ? -2 : -1);
      const cedo = agora.getHours() < 17;
      monEl("monExcPrazoData").value = cedo ? monAvisosDia(0) : "";
      monEl("monExcPrazoHora").value = cedo ? "17:00" : "";
    }

    async function monExcEnviar(event) {
      event.preventDefault();
      if (monExc.enviando || !monExc.clientes.length) return;
      const fixo = monExc.modo === "fixo";
      const inclusao = !fixo && monExc.tipo === "inclusao";
      const [entrega, prazoData, prazoHora] = ["monExcEntrega", "monExcPrazoData", "monExcPrazoHora"].map(id => monEl(id).value);
      if (!fixo && !entrega) { monExcAviso("Informe a data da entrega.", true); return; }
      if (inclusao && Boolean(prazoData) !== Boolean(prazoHora)) { monExcAviso("Informe o dia e a hora do prazo, ou deixe os dois em branco.", true); return; }
      const n = monExc.clientes.length;
      const quem = n === 1 ? `${monExc.clientes[0].nome} (NB ${monExc.clientes[0].cliente}, ${monExc.clientes[0].operacao})` : `${n} clientes`;
      const prazo = inclusao ? (prazoData ? ` Pedidos até ${monExcDia(prazoData)} às ${prazoHora}.` : " Sem prazo para o pedido.") : "";
      const dias = monExcDiasEscolhidos();
      const nomes = dias.map(b => b.dataset.nome).join(", ").replace(/, ([^,]*)$/, " e $1");
      const pergunta = fixo
        ? `Deixar ${nomes} como ${dias.length === 1 ? "dia fixo" : "dias fixos"} de entrega de ${quem} no BEES? Isso vale toda semana e substitui os dias fixos de hoje.`
        : `${inclusao ? "Incluir" : "Tirar"} a entrega de ${monExcDia(entrega)} para ${quem} no BEES?${prazo}`;
      if (!await askConfirmation(pergunta)) return;
      monExc.enviando = true;
      monExcControles();
      monExcAviso("Enviando...");
      try {
        const clientes = monExc.clientes.map(c => ({ filial: c.filial, cliente: c.cliente }));
        await req(monUrl("excecoes"), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(fixo
          ? { clientes, tipo: "fixo", dias_fixos: dias.map(b => b.dataset.monExcDia) }
          : { clientes, tipo: monExc.tipo, data_entrega: entrega, prazo_data: inclusao && prazoData ? prazoData : null, prazo_hora: inclusao && prazoHora ? prazoHora : null }) });
        monExc.dias.clear();
        monExcMarcarDias();
        monExc.clientes = [];
        monExcMostrarClientes();
        monExcAviso(n === 1 ? "Enviado para a fila. O resultado aparece abaixo." : `${n} clientes enviados para a fila. O resultado aparece abaixo.`);
        monCarregarExcecoes();
      } catch (error) {
        monExcAviso(error.message || "Não foi possível enviar.", true);
      } finally {
        monExc.enviando = false;
        monExcControles();
      }
    }

    async function monExcAcao(botao) {
      botao.disabled = true;
      try {
        await req(`${monUrl("excecoes")}/${botao.dataset.id}/${botao.dataset.monExcAcao}`, { method: "POST" });
      } catch (error) {
        monRecado(error.message || "Não foi possível agora.");
      }
      monCarregarExcecoes();
    }

    function setupMonExcecoes() {
      const form = monEl("monExcForm");
      if (!form) return;
      monExcDatasPadrao();
      form.addEventListener("submit", monExcEnviar);
      monEl("monExcFilial").addEventListener("change", monExcBuscar);
      monEl("monExcBusca").addEventListener("input", () => { clearTimeout(monExc.busca); monExc.busca = setTimeout(monExcBuscar, 250); });
      // Enter escolhe quando só há um resultado; nunca envia o formulário sem querer.
      monEl("monExcBusca").addEventListener("keydown", event => {
        if (event.key !== "Enter") return;
        event.preventDefault();
        if (monExc.achados?.length === 1 && monEl("monExcAchados").querySelector("button")) monExcEscolher(monExc.achados[0]);
      });
      monEl("monExcecoes").addEventListener("click", event => {
        const achar = seletor => event.target.closest(seletor);
        let el;
        if ((el = achar("[data-mon-exc-modo]"))) monExcModo(el.dataset.monExcModo);
        else if ((el = achar("[data-mon-exc-dia]"))) { const dia = el.dataset.monExcDia; if (!monExc.dias.delete(dia)) monExc.dias.add(dia); monExcMarcarDias(); }
        else if ((el = achar("[data-mon-exc-parte]"))) { monExcMostrarParte(el.dataset.monExcParte); monCarregarExcecoes(); }
        else if ((el = achar("[data-mon-exc-por]"))) monExcEscolher(monExc.achados[Number(el.dataset.monExcPor)]);
        else if ((el = achar("[data-mon-exc-tirar]"))) { monExc.clientes = monExc.clientes.filter(c => monExcChave(c) !== el.dataset.monExcTirar); monExcMostrarClientes(); }
        else if ((el = achar("[data-mon-exc-acao]"))) monExcAcao(el);
        else if ((el = achar("[data-mon-exc-tipo]"))) {
          monExc.tipo = el.dataset.monExcTipo;
          form.querySelectorAll("[data-mon-exc-tipo]").forEach(b => b.setAttribute("aria-pressed", String(b === el)));
          form.querySelectorAll("[data-mon-exc-prazo]").forEach(c => { c.hidden = monExc.tipo === "exclusao"; });
        }
      });
    }
