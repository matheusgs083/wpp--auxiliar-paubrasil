    // Gerencial das exceções do BEES: indicadores, ranking e auditoria com o passo a passo de cada uma.
    const monGer = { abertas: new Set(), historicos: {}, busca: null, pessoas: new Set() };
    const MON_GER_PASSOS = {
      enviada: "Enviada pelo painel", lancando: "Robô começou a lançar", salva: "Confirmada no BEES", ja_existia: "Já estava no BEES", recusada: "Recusada", falhou: "Falhou",
      conferir: "Ficou para conferir no BEES", cancelada: "Cancelada", repetida: "Tentou de novo", devolvida: "Voltou para a fila"
    };

    function monGerPeriodo(dias) {
      monEl("monGerDe").value = monAvisosDia(dias - 1);
      monEl("monGerAte").value = monAvisosDia(0);
      monGerMarcar();
    }
    function monGerMarcar() { monMarcarPeriodo("[data-mon-ger-dias]", "monGerDias", "monGerDe", "monGerAte"); }

    function monGerConsulta() {
      const params = new URLSearchParams();
      Object.entries({ desde: monEl("monGerDe").value, ate: monEl("monGerAte").value, filial: monFiliaisEscolhidas("monGerFilial"), por: monEl("monGerPor").value, situacao: monEl("monGerSituacao").value, tipo: monEl("monGerTipo").value, busca: monEl("monGerBusca").value.trim() })
        .forEach(([chave, valor]) => { if (valor) params.set(chave, valor); });
      return params;
    }

    async function monCarregarGerencial() {
      const alvo = monEl("monGerDados");
      const vez = monVez("gerencial");
      if (!alvo.querySelector("section")) alvo.innerHTML = monCarregando("Buscando as exceções...");
      const consulta = monGerConsulta();
      try {
        const d = await req(`${monUrl("excecoes/gerencial")}?${consulta}`);
        if (vez !== monUi.seq.gerencial) return;
        monGer.dados = d;
        monGer.consulta = consulta;
        monGer.historicos = {};
        // Quem já apareceu continua na lista, mesmo com o filtro escondendo a pessoa.
        d.resumo.ranking.forEach(r => monGer.pessoas.add(r.por));
        monOpcoes(monEl("monGerPor"), '<option value="">Todos</option>' + Array.from(monGer.pessoas).sort((a, b) => a.localeCompare(b, "pt-BR")).map(p => `<option>${escapeHtml(p)}</option>`).join(""));
        renderMonGerencial();
        monGer.abertas.forEach(monGerHistorico);
      } catch (error) {
        if (vez === monUi.seq.gerencial) alvo.innerHTML = monErro(error.message || "Não foi possível buscar o gerencial.", "gerencial");
      }
    }

    function monGerMinutos(minutos) {
      if (minutos === null) return "Sem dados";
      if (minutos < 1) return "&lt; 1 min";
      return minutos < 90 ? `${Math.round(minutos)} min` : `${(minutos / 60).toLocaleString("pt-BR", { maximumFractionDigits: 1 })} h`;
    }

    function renderMonGerencial() {
      const { resumo: r, excecoes, total } = monGer.dados;
      const alvo = monEl("monGerDados");
      if (!r.total) { alvo.innerHTML = monVazio("Nenhuma exceção enviada com esses filtros."); return; }
      const situacao = monEl("monGerSituacao").value;
      const card = (id, rotulo, valor, detalhe) => `<button class="pedido-manager-kpi" type="button" data-mon-ger-situacao="${id}" aria-pressed="${situacao === id}"><span>${rotulo}</span><strong>${valor}</strong><small>${detalhe}</small></button>`;
      const inclusoes = r.inclusoes === r.total ? "todas de inclusão" : `${r.inclusoes} de inclusão, ${r.total - r.inclusoes} de retirada`;
      const excel = `${monUrl("excecoes/gerencial.xlsx")}?${monGer.consulta}`;
      alvo.innerHTML = `
        <section class="pedido-manager-grid mon-ger-kpis" aria-label="Indicadores">
          ${card("", "Enviadas", r.total, inclusoes)}
          ${card("confirmadas", "Confirmadas no BEES", r.confirmadas, r.taxa === null ? "Nenhuma concluída ainda" : `${r.taxa}% das concluídas`)}
          ${card("falharam", "Falharam", r.falharam, "Recusadas pelo BEES ou não lançadas")}
          ${card("conferir", "Confira no BEES", r.conferir, "O BEES não confirmou")}
          <div class="pedido-manager-kpi"><span>Tempo até confirmar</span><strong>${monGerMinutos(r.minutos)}</strong><small>Do envio à confirmação, no caso típico</small></div>
          <div class="pedido-manager-kpi"><span>Clientes</span><strong>${r.clientes}</strong><small>${r.andamento} em andamento, ${r.canceladas} ${r.canceladas === 1 ? "cancelada" : "canceladas"}</small></div>
        </section>
        <section class="pedido-manager-charts mon-ger-graficos" aria-label="Gráficos">
          <div class="pedido-manager-chart mon-ger-ranking"><h3>Ranking de quem enviou</h3><div class="mon-rolagem"><table class="table table-sm mb-0"><thead><tr><th>#</th><th>Pessoa</th><th class="mon-n">Enviadas</th><th class="mon-n">Confirmadas</th><th class="mon-n">Falharam</th></tr></thead><tbody>${r.ranking.map((p, i) => `<tr><td>${i + 1}</td><td><button type="button" class="mon-link" data-mon-ger-pessoa="${escapeHtml(p.por)}">${escapeHtml(p.por)}</button><small class="d-block text-secondary">${escapeHtml(p.operacoes.join(", "))}</small></td><td class="mon-n">${p.enviadas}</td><td class="mon-n mon-forte">${p.confirmadas}</td><td class="mon-n">${p.falharam}</td></tr>`).join("")}</tbody></table></div></div>
          <div class="pedido-manager-chart"><h3>Exceções por dia</h3><div id="monGerDiaChart"></div></div>
          <div class="pedido-manager-chart"><h3>Por operação</h3><div id="monGerOperacoes"></div></div>
          <div class="pedido-manager-chart"><h3>Por que falharam</h3><div id="monGerMotivos"></div></div>
          <div class="pedido-manager-chart"><h3>Clientes com mais exceções</h3><div id="monGerClientes"></div></div>
        </section>
        <section aria-labelledby="monGerAuditoria">
          <div class="mon-historico-topo"><h3 class="mon-exc-titulo m-0" id="monGerAuditoria">Auditoria</h3><a class="btn btn-outline-secondary" href="${escapeHtml(excel)}"><i class="bi bi-file-earmark-excel me-1" aria-hidden="true"></i>Baixar Excel</a></div>
          <div id="monGerTabela"></div>
          ${total > excecoes.length ? `<p class="form-text">Mostrando as ${excecoes.length} mais recentes. O Excel traz todas as ${total}.</p>` : ""}
        </section>`;
      renderPedidoManagerLine(r.dias, { alvo: "monGerDiaChart", nome: "exceção(ões)", titulo: "Exceções por dia" });
      renderPedidoManagerBars("monGerOperacoes", r.operacoes, "");
      renderPedidoManagerBars("monGerMotivos", r.motivos, "Nenhuma falha no período.");
      renderPedidoManagerBars("monGerClientes", r.repetidos.map(c => ({ label: `${c.nome || "Cliente"} (NB ${c.cliente}, ${c.operacao})`, value: c.total })), "Nenhum cliente teve mais de uma exceção.");
      renderMonGerTabela();
    }

    function renderMonGerTabela() {
      if (!monGer.dados.excecoes.length) { monEl("monGerTabela").innerHTML = monVazio("Nenhuma exceção nesta situação."); return; }
      monEl("monGerTabela").innerHTML = `<div class="mon-rolagem"><table class="table mon-tabela mon-dev mon-exc-tabela"><thead><tr><th>Enviada</th><th>Cliente</th><th>Exceção</th><th>Situação</th><th>Concluída</th><th>Quem enviou</th><th><span class="visually-hidden">Histórico</span></th></tr></thead><tbody>${monGer.dados.excecoes.map(e => {
        const [rotulo, tom] = MON_EXC_STATUS[e.status] || [e.status, "neutral"];
        const aberta = monGer.abertas.has(String(e.id));
        return `<tr>
          <td class="mon-quando" data-rotulo="Enviada"><b>${escapeHtml(monQuando(e.criado_em))}</b></td>
          <td><b>${escapeHtml(e.nome || "Nome não encontrado")}</b><small>NB ${escapeHtml(e.cliente)}, ${escapeHtml(e.operacao)}</small></td>
          <td data-rotulo="Exceção"><div>${e.tipo === "exclusao" ? "Tirar" : "Incluir"} ${escapeHtml(monExcDia(e.data_entrega))}${e.prazo ? `<small>Pedido até ${escapeHtml(monExcDia(e.prazo))} às ${escapeHtml(e.prazo.slice(11, 16))}</small>` : ""}</div></td>
          <td class="mon-bloco">${clientesTag(rotulo, tom)}${e.mensagem ? `<small>${escapeHtml(e.mensagem)}</small>` : ""}</td>
          <td data-rotulo="Concluída">${e.fim_em ? escapeHtml(monQuando(e.fim_em)) : '<span class="mon-sem">Ainda não</span>'}</td>
          <td data-rotulo="Quem enviou">${escapeHtml(e.por)}</td>
          <td class="mon-bloco"><button type="button" class="mon-ver-produtos" data-mon-ger-historico="${e.id}" aria-expanded="${aberta}" aria-label="${aberta ? "Fechar" : "Ver"} histórico de ${escapeHtml(e.nome || e.cliente)}"><i class="bi bi-chevron-${aberta ? "up" : "down"}" aria-hidden="true"></i>${aberta ? "Fechar" : "Histórico"}</button></td>
        </tr>${aberta ? `<tr class="mon-dev-aberta"><td colspan="7">${renderMonGerHistorico(e)}</td></tr>` : ""}`;
      }).join("")}</tbody></table></div>`;
    }

    function renderMonGerHistorico(e) {
      const h = monGer.historicos[e.id];
      if (h?.erro) return monErro(h.erro, `historico:${e.id}`);
      if (!h?.eventos) return monCarregando("Buscando o histórico...");
      // O horário vem com segundos: envio e confirmação costumam cair no mesmo minuto.
      return `<ol class="mon-ger-passos">${h.eventos.map(v => `<li><time>${escapeHtml(`${monExcDia(v.em)} ${v.em.slice(11)}`)}</time><span><b>${escapeHtml(MON_GER_PASSOS[v.acao] || v.acao)}</b>${v.por ? `, por ${escapeHtml(v.por)}` : ""}${v.detalhe ? `. ${escapeHtml(v.detalhe)}` : ""}</span></li>`).join("")}</ol>${e.protocolo ? `<p class="form-text mt-0">Protocolo no BEES One: ${escapeHtml(e.protocolo)}</p>` : ""}`;
    }

    async function monGerHistorico(id) {
      const pedido = monGer.historicos[id] = {};
      try {
        pedido.eventos = (await req(monUrl(`excecoes/${id}/historico`))).eventos;
      } catch (error) {
        pedido.erro = error.message || "Não foi possível buscar o histórico.";
      }
      if (monGer.historicos[id] === pedido && monGer.abertas.has(id)) renderMonGerTabela();
    }

    function setupMonGerencial() {
      const pane = monEl("monExcGerencial");
      if (!pane) return;
      monGerPeriodo(7);
      const filtrar = (id, valor) => { monEl(id).value = monEl(id).value === valor ? "" : valor; monCarregarGerencial(); };
      pane.addEventListener("click", event => {
        const achar = seletor => event.target.closest(seletor);
        let el;
        if ((el = achar("[data-mon-ger-dias]"))) { monGerPeriodo(Number(el.dataset.monGerDias)); monCarregarGerencial(); }
        else if ((el = achar("[data-mon-ger-situacao]"))) filtrar("monGerSituacao", el.dataset.monGerSituacao);
        else if ((el = achar("[data-mon-ger-pessoa]"))) filtrar("monGerPor", el.dataset.monGerPessoa);
        else if ((el = achar("[data-mon-ger-historico]"))) {
          const id = el.dataset.monGerHistorico;
          if (monGer.abertas.has(id)) monGer.abertas.delete(id);
          else { monGer.abertas.add(id); if (!monGer.historicos[id]?.eventos) monGerHistorico(id); }
          renderMonGerTabela();
          pane.querySelector(`[data-mon-ger-historico="${CSS.escape(id)}"]`)?.focus({ preventScroll: true });
        }
      });
      monEl("monGerFiltros").addEventListener("change", event => {
        if (event.target.matches("[data-mon-grupo], [type=search]")) return; // o grupo já recarrega; a busca, ao digitar
        monGerMarcar();
        monCarregarGerencial();
      });
      monEl("monGerBusca").addEventListener("input", () => { clearTimeout(monGer.busca); monGer.busca = setTimeout(monCarregarGerencial, 350); });
    }
