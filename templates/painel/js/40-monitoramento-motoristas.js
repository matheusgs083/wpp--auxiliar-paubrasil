    // Motoristas na PayIp: confere quem vai em cada mapa aberto e envia. Nada sai sem o clique em Enviar.
    const monMot = { dados: null, erro: "", escolhas: {}, enviando: false };
    const MON_MOT_SITUACOES = [["nao_saiu", "Ainda não saíram"], ["na_rua", "Na rua"], ["falta_fechar", "Voltaram, falta fechar"]];

    async function monMotCarregar() {
      const vez = monVez("motoristas");
      monMot.erro = "";
      if (!monMot.dados) monMotDesenhar();
      try {
        const dados = await req(monUrl("motoristas"), { timeoutMs: 60000 });
        if (vez !== monUi.seq.motoristas) return;
        monMot.dados = dados;
      } catch (error) {
        if (vez !== monUi.seq.motoristas) return;
        monMot.erro = error.message || "Não foi possível buscar os mapas.";
      }
      monMotDesenhar();
    }

    function monMotFiltrados() {
      const filial = monEl("monMotFilial").value;
      return (monMot.dados?.mapas || []).filter(m => monNoGrupo(m.filial) && (!filial || m.filial === filial));
    }
    function monMotEscolha(m) { return monMot.escolhas[monChave(m)] || { codigo: m.codigo, marcado: m.marcar }; }
    function monMotMarcados() { return monMotFiltrados().map(m => ({ m, e: monMotEscolha(m) })).filter(x => x.e.marcado && x.e.codigo); }

    function monMotDesenhar() {
      const corpo = monEl("monMotCorpo");
      const filial = monEl("monMotFilial").value;
      monEl("monMotPe").hidden = true;
      if (monMot.erro && !monMot.dados) { corpo.innerHTML = monErro(monMot.erro, "motoristas"); return; }
      if (!monMot.dados) { corpo.innerHTML = monCarregando("Buscando os mapas abertos..."); return; }
      const d = monMot.dados;
      if (!d.operacoes.length) { corpo.innerHTML = monVazio("Nenhuma das suas operações está ligada à PayIp. O acesso fica no .env do servidor (PAYIP_API_CLIENT_ID, PAYIP_API_CLIENT_SECRET e PAYIP_API_COMPANY_IDS)."); return; }
      const mapas = monMotFiltrados();
      const fora = filial && !d.operacoes.includes(filial);
      if (!mapas.length) { corpo.innerHTML = monVazio(fora ? "Esta operação não tem empresa configurada na PayIp." : "Nenhum mapa aberto agora nesta operação."); return; }
      const varias = new Set(mapas.map(m => m.filial)).size > 1;
      const erro = monMot.erro ? monErro(`${monMot.erro} Mostrando a última lista carregada.`, "motoristas") : "";
      corpo.innerHTML = `${erro}<p class="mon-mot-ajuda">Todas as cobranças do mapa passam para o motorista enviado. A PayIp não informa quem está lá agora, só dá para ver o que foi enviado daqui.</p>
        ${MON_MOT_SITUACOES.map(([id, titulo]) => {
          const lista = mapas.filter(m => m.situacao === id);
          return lista.length ? `<section class="mon-mot-grupo"><h3>${titulo} <span>${lista.length}</span></h3><ul>${lista.map(m => monMotLinha(m, varias)).join("")}</ul></section>` : "";
        }).join("")}`;
      monEl("monMotPe").hidden = false;
      monMotRodape();
    }

    function monMotLinha(m, varias) {
      const chave = monChave(m);
      const e = monMotEscolha(m);
      const lista = monMot.dados.motoristas[m.filial] || [];
      // O código do mapa pode ser de quem já saiu da lista de motoristas.
      const extra = m.codigo && !lista.some(x => x.codigo === m.codigo) ? [{ codigo: m.codigo, nome: m.nome || "Sem cadastro" }] : [];
      const opcoes = [...extra, ...lista].map(x => `<option value="${escapeHtml(x.codigo)}" ${x.codigo === e.codigo ? "selected" : ""}>${escapeHtml(x.nome)} (${escapeHtml(x.codigo)})</option>`).join("");
      return `<li class="mon-mot-linha" data-mot-linha="${escapeHtml(chave)}">
          <label class="mon-mot-mapa"><input class="form-check-input" type="checkbox" data-mot-marcar="${escapeHtml(chave)}" ${e.marcado && e.codigo ? "checked" : ""} ${e.codigo ? "" : "disabled"}><span><b>Mapa ${escapeHtml(m.mapa)}</b><small>${escapeHtml(m.placa || "Sem placa")}${varias ? `, ${escapeHtml(m.operacao)}` : ""}</small></span></label>
          <div class="mon-mot-quem"><select class="form-select" data-mot-codigo="${escapeHtml(chave)}" aria-label="Motorista do mapa ${escapeHtml(m.mapa)}"><option value="">Escolha o motorista</option>${opcoes}</select>${m.origem && e.codigo === m.codigo ? `<small>Pelo ${escapeHtml(m.origem)}</small>`.replace("Pelo Escala", "Pela Escala") : ""}${m.duvida ? `<small class="mon-mot-duvida"><i class="bi bi-exclamation-triangle" aria-hidden="true"></i> ${escapeHtml(m.duvida)}</small>` : ""}</div>
          <div class="mon-mot-envio">${monMotEnvio(m.envio)}</div>
        </li>`;
    }

    function monMotEnvio(v) {
      if (!v) return '<small class="text-secondary">Ainda não enviado</small>';
      const quando = `${escapeHtml(monQuando(v.em))}${v.por ? `, ${escapeHtml(v.por)}` : ""}`;
      return v.ok
        ? `<span class="mon-mot-ok"><i class="bi bi-check-circle-fill" aria-hidden="true"></i> ${escapeHtml(v.nome || v.codigo)}</span><small>Enviado ${quando}</small>`
        : `<span class="mon-mot-erro"><i class="bi bi-x-circle-fill" aria-hidden="true"></i> Não foi</span><small>${escapeHtml(v.erro)} (${quando})</small>`;
    }

    function monMotRodape() {
      const n = monMotMarcados().length;
      const botao = monEl("monMotEnviar");
      botao.disabled = !n || monMot.enviando;
      botao.innerHTML = monMot.enviando ? '<span class="spinner-border spinner-border-sm me-1" aria-hidden="true"></span>Enviando...' : n ? `Enviar ${n} ${n === 1 ? "mapa" : "mapas"} para a PayIp` : "Marque os mapas para enviar";
    }

    async function monMotEnviar() {
      const marcados = monMotMarcados();
      if (!marcados.length || monMot.enviando) return;
      const aviso = monEl("monMotAviso");
      const corpo = monEl("monMotCorpo");
      monMot.enviando = true;
      corpo.inert = true; // o que está indo não muda no meio do envio
      aviso.className = "";
      aviso.textContent = "";
      monMotRodape();
      try {
        const r = await req(monUrl("motoristas"), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ itens: marcados.map(({ m, e }) => ({ filial: m.filial, mapa: m.mapa, codigo: e.codigo })) }), timeoutMs: 120000 });
        marcados.forEach(({ m }) => delete monMot.escolhas[monChave(m)]);
        // O resultado aparece mesmo se a lista não puder ser buscada de novo.
        r.itens.forEach(i => { const m = monMot.dados.mapas.find(x => monChave(x) === monChave(i)); if (m) Object.assign(m, { codigo: i.codigo, marcar: !i.ok, envio: { ok: i.ok, codigo: i.codigo, nome: i.nome, erro: i.erro, por: "", em: "" } }); });
        aviso.className = r.com_erro ? "mon-mot-erro" : "mon-mot-ok";
        aviso.textContent = [r.enviados ? `${r.enviados} ${r.enviados === 1 ? "mapa enviado" : "mapas enviados"}.` : "", r.com_erro ? `${r.com_erro} com erro: veja na lista.` : ""].filter(Boolean).join(" ");
        await monMotCarregar();
      } catch (error) {
        aviso.className = "mon-mot-erro";
        aviso.textContent = error.message || "Não foi possível enviar.";
      } finally {
        monMot.enviando = false;
        corpo.inert = false;
        monMotRodape();
      }
    }

    function setupMonMotoristas() {
      const corpo = monEl("monMotCorpo");
      monEl("monMotFilial").addEventListener("change", monMotDesenhar);
      monEl("monMotEnviar").addEventListener("click", monMotEnviar);
      corpo.addEventListener("change", event => {
        const { motMarcar, motCodigo } = event.target.dataset;
        const chave = motMarcar || motCodigo;
        const m = monMot.dados?.mapas.find(x => monChave(x) === chave);
        if (!m) return;
        const atual = monMotEscolha(m);
        // Escolher o motorista já marca o mapa: é o que a pessoa quer enviar.
        monMot.escolhas[chave] = motMarcar ? { ...atual, marcado: event.target.checked } : { codigo: event.target.value, marcado: Boolean(event.target.value) };
        if (motCodigo) {
          const caixa = corpo.querySelector(`[data-mot-marcar="${CSS.escape(chave)}"]`);
          caixa.disabled = !event.target.value;
          caixa.checked = Boolean(event.target.value);
        }
        monMotRodape();
      });
    }
