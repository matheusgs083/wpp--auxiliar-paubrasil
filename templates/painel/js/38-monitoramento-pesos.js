    // Peso e hectolitro por cidade e por cliente, somados da crítica já importada. Os filtros valem na hora, sem voltar ao servidor.
    // Tocar na linha soma. No computador, cidades e clientes ficam lado a lado; no celular são duas listas.
    const MON_PESOS_NA_TELA = 100;
    const MON_PESOS_CELULAR = window.matchMedia("(max-width: 767.98px)");
    const MON_PESOS_UN = { peso: { sigla: "kg", casas: 0, mudou: 0.5 }, hl: { sigla: "hl", casas: 2, mudou: 0.005 } };
    const monPesos = {
      por: "cidade", un: "peso", dados: null, marcados: { cidade: new Set(), cliente: new Set() }, ordem: { cidade: { campo: "medida", sobe: false }, cliente: { campo: "medida", sobe: false } },
      so: null, abertos: new Set(), produtos: {}, todos: false, robo: null, folha: null, nomes: false, volta: null, antes: {}, evolucao: false, medias: new Map(), semMedia: ""
    };

    function monMedida(valor, un = monPesos.un, casas = MON_PESOS_UN[un].casas) { return `${Number(valor || 0).toLocaleString("pt-BR", { minimumFractionDigits: casas, maximumFractionDigits: casas })} ${MON_PESOS_UN[un].sigla}`; }
    function monOutraUn() { return monPesos.un === "peso" ? "hl" : "peso"; }
    function monPlural(n, um, varios) { return `${Number(n).toLocaleString("pt-BR")} ${n === 1 ? um : varios}`; }

    async function monCarregarPesos() {
      const alvo = monEl("monPesosDados");
      const vez = monVez("pesos");
      if (!monPesos.dados) alvo.innerHTML = monCarregando("Somando os pesos da crítica...");
      try {
        const d = await req(monUrl("pesos"));
        if (vez !== monUi.seq.pesos) return;
        const versao = JSON.stringify(d.criticas);
        const nova = monPesos.versao !== versao;
        if (nova) { monPesos.versao = versao; monPesos.produtos = {}; }
        monPesos.dados = d;
        if (nova || monPesos.semMedia) monPesosBuscarMedias(versao);
        renderMonPesos();
        monPesosDetalhes().forEach(chave => { if (!monPesos.produtos[chave]) monPesoProdutos(chave); });
      } catch (error) {
        if (vez === monUi.seq.pesos) { monPesos.dados = null; ["monPesosAviso", "monPesosSoma", "monPesosTotal", "monPesosVolta", "monPesosEvolucao"].forEach(id => { monEl(id).innerHTML = ""; monEl(id).className = ""; }); alvo.innerHTML = monErro(error.message || "Não foi possível buscar os pesos.", "pesos"); }
      }
    }

    // A média chega depois da lista: na primeira vez o servidor ainda está resumindo a 03.02.37.
    async function monPesosBuscarMedias(versao) {
      monPesos.semMedia = "";
      try {
        for (let i = 0; i < 40; i += 1) {
          const d = await req(monUrl("pesos/medias"));
          if (monPesos.versao !== versao) return;
          if (!d.preparando) { monPesos.medias = new Map(d.medias.map(m => [`${m.filial}|${m.cidade}`, m])); break; }
          await new Promise(ok => setTimeout(ok, 6000));
        }
      } catch (_) {
        if (monPesos.versao !== versao) return;
        monPesos.medias = new Map();
        monPesos.semMedia = "Não consegui calcular a média das cidades agora.";
      }
      renderMonPesos();
    }

    // Quanto a cidade está acima ou abaixo do que costuma receber. Outro dia de entrega não serve para esta média.
    function monPesoMedia(grupos) {
      const entrega = monEl("monPesosEntrega").value;
      const medias = grupos.map(g => (!entrega || entrega === monPesosCritica(g.filial)?.data) && monPesos.medias.get(g.chave));
      if (!grupos.length || medias.some(m => !m || !m[monPesos.un])) return null;
      const media = medias.reduce((t, m) => t + m[monPesos.un], 0);
      const dif = grupos.reduce((t, g) => t + g[monPesos.un], 0) / media - 1;
      const pct = Math.round(Math.abs(dif) * 100);
      return { media, dif, geral: medias.some(m => !m.mesmo_dia), texto: pct < 5 ? "Na média" : `${pct.toLocaleString("pt-BR")}% ${dif > 0 ? "acima" : "abaixo"}` };
    }
    function monPesosNotaMedia(grupos) {
      if (monPesos.semMedia) return `<p class="mon-peso-nota">${escapeHtml(monPesos.semMedia)}</p>`;
      const medias = grupos.map(g => monPesoMedia([g])).filter(Boolean);
      if (!medias.length) return "";
      return `<p class="mon-peso-nota">Média: o que a cidade recebeu no mesmo dia da semana, nas últimas 8 semanas.${medias.some(m => m.geral) ? " Média geral: poucas entregas nesse dia da semana, então conta todos os dias." : ""}</p>`;
    }

    // Clientes com os produtos à mostra: abertos na tabela ou na gaveta do celular.
    function monPesosDetalhes() { return new Set([...monPesos.abertos, ...(monPesos.folha ? [monPesos.folha] : [])]); }

    // Linhas da operação e do dia, já sem as reposições quando a pessoa pede.
    function monPesosCritica(filial) { return monPesos.dados.criticas.find(c => c.filial === filial); }
    function monPesosLinhas(linhas = monPesos.dados.linhas) {
      const filial = monEl("monPesosFilial").value;
      const entrega = monEl("monPesosEntrega").value;
      const semRep = monEl("monPesosReposicao").checked;
      return linhas
        // Crítica de outro dia tem outra data de entrega: filtrar por ela esvaziaria a comparação.
        .filter(l => monNoGrupo(l.filial) && (!filial || l.filial === filial) && (!entrega || l.entrega === entrega || (l.data && l.data !== monPesosCritica(l.filial)?.data)))
        .map(l => semRep ? { ...l, peso: l.peso - l.peso_reposicao, hl: (l.hl || 0) - (l.hl_reposicao || 0), pedidos: l.pedidos - l.reposicoes } : l)
        .filter(l => l.pedidos > 0);
    }

    function monPesosSomar(linhas, por) {
      const grupos = new Map();
      linhas.forEach(l => {
        const chave = por === "cidade" ? `${l.filial}|${l.cidade}` : `${l.filial}/${l.cliente}`;
        if (!grupos.has(chave)) grupos.set(chave, { chave, filial: l.filial, operacao: l.operacao, nome: por === "cidade" ? l.cidade : l.nome, cliente: l.cliente, cidades: new Set(), clientes: new Set(), peso: 0, hl: 0, pedidos: 0 });
        const g = grupos.get(chave);
        g.peso += l.peso;
        g.hl += l.hl || 0;
        g.pedidos += l.pedidos;
        g.clientes.add(`${l.filial}/${l.cliente}`);
        g.cidades.add(l.cidade);
      });
      return Array.from(grupos.values()).sort((a, b) => b[monPesos.un] - a[monPesos.un]);
    }

    // ---- evolução: o resumo de cada crítica importada fica guardado e a tela compara com um deles
    function monPesosVisiveis() { return monPesos.dados.criticas.filter(c => !c.sem_peso && monNoGrupo(c.filial) && (!monEl("monPesosFilial").value || c.filial === monEl("monPesosFilial").value)); }
    function monPesosMinutos(a, b) { return Math.abs(new Date(a.importada_em) - new Date(b.importada_em)) / 60000; }

    // As operações entram uma depois da outra: o que chegou junto conta como uma atualização só.
    function monPesosAtualizacoes(historico) {
      const grupos = [];
      historico.slice().sort((a, b) => b.lote - a.lote).forEach(h => {
        const g = grupos.find(x => x.data === h.data && monPesosMinutos(x, h) <= 10 && !x.itens.some(i => i.filial === h.filial));
        if (g) g.itens.push(h); else grupos.push({ chave: String(h.lote), data: h.data, importada_em: h.importada_em, itens: [h] });
      });
      return grupos;
    }
    function monPesosNomeCritica(c) { return `atualização de ${monQuando(c.importada_em).replace(" ", " às ").replace(/^(\d\d:)/, "hoje às $1")}, entrega ${monExcDia(c.data)}`; }

    // Os lotes com que se compara: o anterior de cada operação ou a atualização escolhida.
    function monPesosBase() {
      const visiveis = monPesosVisiveis();
      const velhos = monPesos.dados.historico.filter(h => visiveis.some(c => c.filial === h.filial && h.lote < c.lote) && (monPesos.un === "peso" || h.hl !== null));
      const opcoes = monPesosAtualizacoes(velhos).slice(0, 25);
      monEl("monPesosCompararCaixa").hidden = !opcoes.length;
      monOpcoes(monEl("monPesosComparar"), '<option value="">Atualização anterior</option>' + opcoes.map(o => { const nome = monPesosNomeCritica(o); return `<option value="${o.chave}">${escapeHtml(nome[0].toUpperCase() + nome.slice(1))}</option>`; }).join("") + '<option value="nao">Não comparar</option>');
      const escolha = monEl("monPesosComparar").value;
      if (escolha === "nao" || !opcoes.length) return [];
      if (escolha) return opcoes.find(o => o.chave === escolha)?.itens || [];
      return visiveis.map(c => velhos.filter(h => h.filial === c.filial).sort((a, b) => b.lote - a.lote)[0]).filter(Boolean);
    }

    async function monPesosBuscarAntes(lotes) {
      lotes.forEach(l => { monPesos.antes[l] = { linhas: null }; });
      try {
        const { linhas } = await req(`${monUrl("pesos/anteriores")}?${new URLSearchParams({ lotes: lotes.join(",") })}`);
        lotes.forEach(l => { monPesos.antes[l] = { linhas: linhas.filter(x => x.lote === l) }; });
      } catch (error) {
        lotes.forEach(l => { monPesos.antes[l] = { erro: error.message || "Não foi possível comparar." }; });
      }
      renderMonPesos();
    }

    // Marca em cada grupo quanto mudou; devolve null enquanto não há com o que comparar.
    function monPesosComparar(base, todos, { por, cidades }) {
      const faltam = base.map(b => b.lote).filter(l => !monPesos.antes[l]);
      if (faltam.length) monPesosBuscarAntes(faltam);
      if (!base.length) return null;
      const erro = base.map(b => monPesos.antes[b.lote]?.erro).find(Boolean);
      if (erro) return { erro };
      if (base.some(b => !monPesos.antes[b.lote]?.linhas)) return { carregando: true };
      const linhas = monPesosLinhas(base.flatMap(b => monPesos.antes[b.lote].linhas)).filter(l => !cidades || cidades.has(`${l.filial}|${l.cidade}`));
      const { un } = monPesos;
      const minimo = MON_PESOS_UN[un].mudou;
      const velhos = new Map(monPesosSomar(linhas, por).map(g => [g.chave, g]));
      const filiais = new Set(base.map(b => b.filial));
      const r = { base, mais: 0, menos: 0, novos: 0, dif: 0, sairam: [], filiais };
      todos.filter(g => filiais.has(g.filial)).forEach(g => {
        const velho = velhos.get(g.chave);
        g.dif = g[un] - (velho?.[un] || 0);
        g.novo = !velho;
        velhos.delete(g.chave);
        r.dif += g.dif;
        if (g.novo) r.novos += 1; else if (g.dif >= minimo) r.mais += 1; else if (g.dif <= -minimo) r.menos += 1;
      });
      r.sairam = Array.from(velhos.values());
      r.dif -= r.sairam.reduce((t, g) => t + g[un], 0);
      return r;
    }
    function monPesoMudou(g) { return g.dif !== undefined && (g.novo || Math.abs(g.dif) >= MON_PESOS_UN[monPesos.un].mudou); }
    function monPesoSinal(dif) { return Math.abs(dif) < MON_PESOS_UN[monPesos.un].mudou ? "Igual" : `${dif > 0 ? "+" : "−"}${monMedida(Math.abs(dif))}`; }
    function monPesoDif(g, por) {
      if (g.dif === undefined) return "";
      if (g.novo) return clientesTag(por === "cidade" ? "Nova" : "Novo", "info");
      return !monPesoMudou(g) ? '<span class="mon-peso-igual">Igual</span>' : clientesTag(monPesoSinal(g.dif), g.dif > 0 ? "info" : "warn");
    }

    // Total de cada atualização da mesma crítica; operação que ainda não tinha chegado deixa o horário de fora.
    function monPesosDoDia() {
      const visiveis = monPesosVisiveis();
      const data = visiveis[0]?.data;
      if (!data || visiveis.some(c => c.data !== data)) return [];
      const semRep = monEl("monPesosReposicao").checked;
      const { un } = monPesos;
      const doDia = monPesos.dados.historico.filter(h => h.data === data && visiveis.some(c => c.filial === h.filial && h.lote <= c.lote));
      return monPesosAtualizacoes(doDia).reverse().map(a => {
        const ate = Math.max(...a.itens.map(i => i.lote));
        const itens = visiveis.map(c => doDia.filter(h => h.filial === c.filial && h.lote <= ate).pop());
        if (itens.some(i => !i || i[un] === null)) return null;
        return { em: a.importada_em, valor: itens.reduce((t, i) => t + i[un] - (semRep ? i[`${un}_reposicao`] : 0), 0), pedidos: itens.reduce((t, i) => t + i.pedidos - (semRep ? i.reposicoes : 0), 0) };
      }).filter(Boolean);
    }

    function renderMonPesosEvolucao(c, por, umaCidade) {
      if (!c) return "";
      if (c.erro) return `<p class="mon-peso-evolucao text-danger">${escapeHtml(c.erro)}</p>`;
      if (c.carregando) return '<p class="mon-peso-evolucao" role="status">Comparando com a crítica anterior...</p>';
      const nomes = Array.from(new Set(c.base.map(monPesosNomeCritica)));
      const contra = nomes.length === 1 || !monEl("monPesosComparar").value ? (nomes.length === 1 ? `a ${nomes[0]}` : "a atualização anterior") : `a ${nomes[0]}`;
      const plural = por === "cidade" ? ["cidade", "cidades", "nova", "novas"] : ["cliente", "clientes", "novo", "novos"];
      const partes = [[c.mais, "com mais"], [c.menos, "com menos"]].filter(([n]) => n).map(([n, t]) => `${monPlural(n, plural[0], plural[1])} ${t} ${monPesos.un === "peso" ? "peso" : "volume"}`);
      if (c.novos) partes.push(monPlural(c.novos, plural[2], plural[3]));
      if (c.sairam.length) partes.push(c.sairam.length === 1 ? "1 saiu" : `${c.sairam.length} saíram`);
      const fora = monPesosVisiveis().filter(x => !c.filiais.has(x.filial)).map(x => x.operacao);
      const dia = umaCidade || monEl("monPesosEntrega").value ? [] : monPesosDoDia();
      return `<details class="mon-peso-evolucao" ${monPesos.evolucao ? "open" : ""}><summary>${Math.abs(c.dif) < MON_PESOS_UN[monPesos.un].mudou ? clientesTag(monPesos.un === "peso" ? "Mesmo peso" : "Mesmo volume", "neutral") : clientesTag(monPesoSinal(c.dif), c.dif > 0 ? "info" : "warn")}<span>desde ${escapeHtml(contra)}</span><i class="bi bi-chevron-down" aria-hidden="true"></i></summary>
        <div><p>${partes.length ? `${escapeHtml(partes.join(", "))}.` : "Nada mudou desde então."}${fora.length ? ` Sem crítica anterior para comparar em ${escapeHtml(fora.join(", "))}.` : ""}</p>
        ${c.sairam.length ? `<h3>Saíram da crítica</h3><ul class="mon-peso-lista">${c.sairam.slice(0, 30).map(g => `<li><span>${escapeHtml(g.nome || "Nome não encontrado")}${por === "cliente" ? ` <small>NB ${escapeHtml(g.cliente)}</small>` : ""}</span><span>−${monMedida(g[monPesos.un])}</span></li>`).join("")}</ul>${c.sairam.length > 30 ? `<p class="form-text">E mais ${c.sairam.length - 30}. O Excel traz todos.</p>` : ""}` : ""}
        ${dia.length > 1 ? `<h3>Atualizações da entrega de ${escapeHtml(monExcDia(monPesosVisiveis()[0].data))}</h3><ul class="mon-peso-lista is-dia">${dia.map((d, i) => `<li><span>${escapeHtml(monQuando(d.em))}</span><b>${monMedida(d.valor)}</b><span>${i ? monPesoSinal(d.valor - dia[i - 1].valor) : "Primeira"}</span><small>${monPlural(d.pedidos, "pedido", "pedidos")}</small></li>`).reverse().join("")}</ul>` : ""}</div></details>`;
    }

    function renderMonPesosAviso() {
      const criticas = monPesos.dados.criticas.filter(c => monNoGrupo(c.filial) && (!monEl("monPesosFilial").value || c.filial === monEl("monPesosFilial").value));
      const semPeso = criticas.filter(c => c.sem_peso);
      const semHl = monPesos.un === "hl" ? criticas.filter(c => !c.sem_peso && c.sem_hl).map(c => c.operacao) : [];
      const dias = new Map();
      criticas.filter(c => !c.sem_peso).forEach(c => { const quando = `${c.data}|${c.importada_em}`; dias.set(quando, [...(dias.get(quando) || []), c.operacao]); });
      // Lotes importados juntos viram uma frase só; importações diferentes aparecem com o nome da operação.
      const partes = Array.from(dias, ([quando, nomes]) => { const [data, em] = quando.split("|"); return `${dias.size > 1 ? `${escapeHtml(nomes.join(", "))}: entrega de ` : "Entrega de "}<b>${escapeHtml(monExcDia(data))}</b>, importada ${escapeHtml(monQuando(em))}`; });
      const robo = monPesos.robo;
      const botao = state.panel?.canViewCritica ? `<button class="btn btn-outline-primary btn-sm" type="button" data-mon-peso-atualizar ${robo ? "disabled" : ""} title="Buscar crítica nova">${robo ? `<span class="spinner-border spinner-border-sm me-1" aria-hidden="true"></span>${escapeHtml(robo)}` : '<i class="bi bi-arrow-repeat me-1" aria-hidden="true"></i><span>Buscar crítica nova</span>'}</button>` : "";
      monEl("monPesosAviso").innerHTML = `<div class="mon-peso-fonte"><span>${partes.join(". ") || "Nenhuma crítica com peso importada."}</span>${botao}</div>
        ${semPeso.length ? `<div class="alert alert-warning py-2 mb-2" role="status">Sem peso em ${escapeHtml(semPeso.map(c => c.operacao).join(", "))}: a última crítica veio no formato antigo, que não traz o peso. Busque a crítica de novo.</div>` : ""}
        ${semHl.length ? `<div class="alert alert-warning py-2 mb-2" role="status">Sem hectolitro em ${escapeHtml(semHl.join(", "))}: a crítica importada não trouxe o volume.</div>` : ""}`;
    }

    // No computador as cidades marcadas filtram os clientes; no celular, a cidade em que a pessoa entrou.
    function monPesosCidadesFiltro() {
      const chaves = MON_PESOS_CELULAR.matches ? (monPesos.por === "cliente" ? monPesos.so : null) : Array.from(monPesos.marcados.cidade);
      return chaves?.length ? new Set(chaves) : null;
    }

    function monPesosOrdenar(grupos, por) {
      const { campo, sobe } = MON_PESOS_CELULAR.matches ? { campo: monEl("monPesosOrdem").value, sobe: monEl("monPesosOrdem").value === "nome" } : monPesos.ordem[por];
      const valor = { nome: g => g.nome || "", nb: g => Number(g.cliente), peso: g => g.peso, hl: g => g.hl, clientes: g => g.clientes.size, dif: g => Math.abs(g.dif || 0), media: g => monPesoMedia([g])?.dif ?? -Infinity }[campo] || (g => g[monPesos.un]);
      return grupos.slice().sort((a, b) => { const [x, y] = [valor(a), valor(b)]; return (typeof x === "string" ? x.localeCompare(y, "pt-BR") : x - y) * (sobe ? 1 : -1); });
    }

    function renderMonPesos() {
      if (!monPesos.dados) return;
      const por = monPesos.por;
      const celular = MON_PESOS_CELULAR.matches;
      const doDia = Array.from(new Set(monPesos.dados.linhas.map(l => l.entrega).filter(Boolean))).sort();
      monEl("monPesosEntregaCaixa").hidden = doDia.length < 2;
      monOpcoes(monEl("monPesosEntrega"), '<option value="">Todas</option>' + doDia.map(d => `<option value="${escapeHtml(d)}">${escapeHtml(monExcDia(d))}</option>`).join(""));
      renderMonPesosAviso();
      const linhas = monPesosLinhas();
      const cidades = monPesosSomar(linhas, "cidade");
      const variasOperacoes = new Set(cidades.map(c => c.filial)).size > 1;
      // O que sumiu dos filtros sai da soma: ela sempre bate com o que dá para ver.
      const existem = new Set(cidades.map(c => c.chave));
      monPesos.marcados.cidade.forEach(chave => { if (!existem.has(chave)) monPesos.marcados.cidade.delete(chave); });
      if (monPesos.so && !monPesos.so.some(chave => existem.has(chave))) monPesos.so = null;
      const filtro = monPesosCidadesFiltro();
      const recorte = filtro ? linhas.filter(l => filtro.has(`${l.filial}|${l.cidade}`)) : linhas;
      const clientes = monPesosSomar(recorte, "cliente");
      const dosClientes = new Set(clientes.map(g => g.chave));
      monPesos.marcados.cliente.forEach(chave => { if (!dosClientes.has(chave)) monPesos.marcados.cliente.delete(chave); });

      const base = monPesosBase();
      const comparacao = { cidade: monPesosComparar(base, cidades, { por: "cidade" }), cliente: monPesosComparar(base, clientes, { por: "cliente", cidades: filtro }) };
      const comparou = Boolean(comparacao.cidade?.base);
      monEl("monPesosMudouCaixa").hidden = !comparou;
      const soMudou = comparou && monEl("monPesosMudou").checked;
      const daEvolucao = celular ? por : "cidade";
      monEl("monPesosEvolucao").innerHTML = cidades.length ? renderMonPesosEvolucao(comparacao[daEvolucao], daEvolucao, celular && Boolean(filtro)) : "";

      const busca = monEl("monPesosBusca").value.trim().toLowerCase();
      const mostra = lista => soMudou ? lista.filter(monPesoMudou) : lista;
      const acharClientes = lista => busca ? lista.filter(g => `${g.cliente} ${g.nome} ${Array.from(g.cidades).join(" ")}`.toLowerCase().includes(busca)) : lista;
      // Quem procura um cliente também quer ver a cidade dele.
      let achadas = busca ? cidades.filter(g => g.nome.toLowerCase().includes(busca)) : cidades;
      if (busca && !achadas.length) { const dele = new Set(acharClientes(monPesosSomar(linhas, "cliente")).flatMap(g => Array.from(g.cidades, c => `${g.filial}|${c}`))); achadas = cidades.filter(c => dele.has(c.chave)); }
      const achados = { cidade: monPesosOrdenar(mostra(achadas), "cidade"), cliente: monPesosOrdenar(mostra(acharClientes(clientes)), "cliente") };

      const ativos = [monUi.grupo, monEl("monPesosFilial").value, monEl("monPesosEntrega").value, monEl("monPesosReposicao").checked, soMudou, monEl("monPesosComparar").value].filter(Boolean).length;
      monEl("monPesosAtivos").hidden = !ativos;
      monEl("monPesosAtivos").innerHTML = `${ativos}<span class="visually-hidden"> ${ativos === 1 ? "ativo" : "ativos"}</span>`;
      monEl("monPesosVerLista").textContent = `Ver ${por === "cidade" ? monPlural(achados.cidade.length, "cidade", "cidades") : monPlural(achados.cliente.length, "cliente", "clientes")}`;
      monEl("monPesosBusca").placeholder = celular ? "Cidade, NB ou cliente" : "Cidade, NB ou nome do cliente";
      const so = celular && filtro && cidades.filter(c => filtro.has(c.chave));
      monEl("monPesosVolta").innerHTML = so ? `<div class="mon-peso-volta"><button type="button" data-mon-peso-voltar><i class="bi bi-chevron-left" aria-hidden="true"></i>Cidades</button><h3 tabindex="-1">${escapeHtml(so.length === 1 ? so[0].nome : `${so.length} cidades`)}</h3></div>` : "";
      monEl("monPesosTotal").innerHTML = cidades.length ? renderMonPesosTotal(celular ? recorte : linhas, so ? so.length : cidades.length) : "";

      const alvo = monEl("monPesosDados");
      const devolverFoco = monGuardarFoco(alvo);
      const rolagens = Object.fromEntries(Array.from(alvo.querySelectorAll("[data-rolagem]"), el => [el.dataset.rolagem, el.scrollTop]));
      renderMonPesosSoma(celular ? (por === "cidade" ? cidades : clientes) : []);
      const opcoes = { variasOperacoes, comparou, soMudou, filtro, busca };
      if (!cidades.length) alvo.innerHTML = monVazio("Nenhum pedido com esses filtros.");
      else if (celular) alvo.innerHTML = renderMonPesosCards(achados[por], { ...opcoes, por });
      else alvo.innerHTML = `<div class="mon-peso-blocos">${renderMonPesosBloco("cidade", achados.cidade, cidades, opcoes)}${renderMonPesosBloco("cliente", achados.cliente, clientes, opcoes)}</div>`;
      // Outra seleção de cidades é outra lista de clientes: ela começa do topo.
      const recorteAtual = filtro ? Array.from(filtro).join() : "";
      if (recorteAtual !== monPesos.recorte) delete rolagens.cliente;
      monPesos.recorte = recorteAtual;
      alvo.querySelectorAll("[data-rolagem]").forEach(el => { el.scrollTop = rolagens[el.dataset.rolagem] || 0; });
      devolverFoco();
    }

    function monPesosEscolhidos(grupos, por) {
      const itens = grupos.filter(g => monPesos.marcados[por].has(g.chave));
      const soma = un => itens.reduce((t, g) => t + g[un], 0);
      return { itens, peso: soma("peso"), hl: soma("hl"), clientes: new Set(itens.flatMap(g => Array.from(g.clientes))).size };
    }

    // Só no celular: barra fixa logo acima do menu.
    function renderMonPesosSoma(grupos) {
      const por = monPesos.por;
      const { itens, ...soma } = monPesosEscolhidos(grupos, por);
      const alvo = monEl("monPesosSoma");
      alvo.className = itens.length ? "mon-peso-soma" : "";
      if (!itens.length) { alvo.innerHTML = ""; monPesos.nomes = false; return; }
      alvo.innerHTML = `${monPesos.nomes ? `<ul>${itens.map(g => `<li><span>${escapeHtml(g.nome || `NB ${g.cliente}`)}</span><b>${monMedida(g[monPesos.un])}</b><button type="button" data-mon-peso-tirar="${escapeHtml(g.chave)}" data-por="${por}" aria-label="Tirar ${escapeHtml(g.nome || g.cliente)} da soma"><i class="bi bi-x-lg" aria-hidden="true"></i></button></li>`).join("")}</ul>` : ""}
        <button type="button" class="mon-peso-soma-ver" data-mon-peso-nomes aria-expanded="${monPesos.nomes}"><span><strong>${monMedida(soma[monPesos.un])}</strong><small>${monMedida(soma[monOutraUn()], monOutraUn())}</small></span><em>${itens.length}<span class="visually-hidden"> ${por === "cidade" ? "na soma, cidades" : "na soma, clientes"}</span></em><i class="bi bi-chevron-${monPesos.nomes ? "down" : "up"}" aria-hidden="true"></i></button>
        ${por === "cidade" ? '<button class="btn btn-primary" type="button" data-mon-peso-abrir-marcadas aria-label="Clientes das cidades marcadas">Clientes</button>' : ""}<button class="btn btn-outline-secondary" type="button" data-mon-peso-limpar="${por}" aria-label="Limpar soma"><i class="bi bi-trash" aria-hidden="true"></i></button>`;
    }

    function monPesosExcel(por, grupos) {
      const params = new URLSearchParams({ por, unidade: MON_PESOS_UN[monPesos.un].sigla });
      const busca = monEl("monPesosBusca").value.trim();
      Object.entries({ filial: monFiliaisEscolhidas("monPesosFilial"), entrega: monEl("monPesosEntrega").value, busca: por === "cliente" ? busca : "", sem_reposicao: monEl("monPesosReposicao").checked ? "true" : "", antes: monPesosBase().map(b => b.lote).join(","), so_mudou: !monEl("monPesosMudouCaixa").hidden && monEl("monPesosMudou").checked ? "true" : "" })
        .forEach(([chave, valor]) => { if (valor) params.set(chave, valor); });
      const cidades = por === "cliente" ? monPesosCidadesFiltro() || [] : busca ? grupos.map(g => g.chave) : [];
      cidades.forEach(chave => params.append("cidade", chave));
      return `${monUrl("pesos.xlsx")}?${params}`;
    }

    function renderMonPesosTotal(linhas, cidades) {
      const soma = campo => linhas.reduce((t, l) => t + (l[campo] || 0), 0);
      const n = valor => Number(valor).toLocaleString("pt-BR");
      const quadros = [["peso", "Peso", monMedida(soma("peso"), "peso")], ["hl", "Hectolitros", monMedida(soma("hl"), "hl", 1)], ["", "Cidades", n(cidades)], ["", "Clientes", n(new Set(linhas.map(l => `${l.filial}/${l.cliente}`)).size)], ["", "Pedidos", n(soma("pedidos"))]];
      return `<dl class="mon-peso-kpis">${quadros.map(([un, rotulo, valor]) => `<div class="${un === monPesos.un ? "is-atual" : ""}"><dt>${rotulo}</dt><dd>${valor}</dd></div>`).join("")}</dl>`;
    }

    // Tocar no card soma; a seta da direita abre os clientes da cidade ou os produtos do cliente.
    function renderMonPesosCards(grupos, { por, variasOperacoes, soMudou, filtro }) {
      const { un, marcados } = monPesos;
      const maior = Math.max(...grupos.map(g => g[un]), 0.01);
      const lista = monPesos.todos ? grupos : grupos.slice(0, MON_PESOS_NA_TELA);
      const card = g => {
        const nome = g.nome || (por === "cidade" ? "Sem cidade" : "Nome não encontrado");
        const marcada = marcados[por].has(g.chave);
        const media = por === "cidade" && monPesoMedia([g]);
        const partes = por === "cidade"
          ? [monMedida(g[monOutraUn()], monOutraUn()), monPlural(g.clientes.size, "cliente", "clientes"), variasOperacoes ? g.operacao : ""]
          : [monMedida(g[monOutraUn()], monOutraUn()), `NB ${g.cliente}`, filtro?.size === 1 ? "" : Array.from(g.cidades).join(", ")];
        return `<li class="${marcada ? "is-marcada" : ""}">
          <label class="mon-peso-card"><input class="form-check-input" type="checkbox" data-mon-peso-marca="${escapeHtml(g.chave)}" data-por="${por}" ${marcada ? "checked" : ""}>
            <span class="mon-peso-nome">${escapeHtml(nome)}</span><b>${monMedida(g[un])}</b><small>${escapeHtml(partes.filter(Boolean).join(", "))}</small>${g.dif === undefined ? "" : `<span class="mon-peso-muda">${monPesoDif(g, por)}</span>`}${media ? `<span class="mon-peso-contra"><b>${media.texto}${media.texto === "Na média" ? "" : " da média"}</b> <span class="text-nowrap">(${monMedida(media.media)})</span></span>` : ""}
            <span class="mon-peso-barra" aria-hidden="true"><i style="width:${(g[un] / maior * 100).toFixed(1)}%"></i></span></label>
          <button type="button" class="mon-peso-ir" ${por === "cidade" ? `data-mon-peso-cidade="${escapeHtml(g.chave)}" aria-label="Ver clientes de ${escapeHtml(nome)}"` : `data-mon-peso-produtos="${escapeHtml(g.chave)}" aria-haspopup="dialog" aria-label="Ver produtos de ${escapeHtml(nome)}"`}><i class="bi bi-chevron-right" aria-hidden="true"></i></button></li>`;
      };
      return `${!grupos.length ? monPesosNada(por, soMudou) : `<ul class="mon-peso-cards">${lista.map(card).join("")}</ul>${por === "cidade" ? monPesosNotaMedia(grupos) : ""}`}
        <div class="mon-peso-fim">${grupos.length > lista.length ? `<button class="btn btn-outline-primary" type="button" data-mon-peso-todos>Mostrar todos (${grupos.length})</button>` : ""}
        <a class="btn btn-outline-secondary" href="${escapeHtml(monPesosExcel(por, grupos))}"><i class="bi bi-file-earmark-excel me-1" aria-hidden="true"></i>Baixar Excel</a></div>`;
    }
    function monPesosNada(por, soMudou) { return monVazio(soMudou ? "Nada mudou com esses filtros." : por === "cidade" ? "Nenhuma cidade encontrada." : "Nenhum cliente encontrado."); }

    function monPesosAbrirFolha(chave) {
      const [filial, cliente] = chave.split("/");
      const linhas = monPesosLinhas().filter(l => l.filial === filial && l.cliente === cliente);
      monPesos.folha = chave;
      monEl("monPesosFolhaTitulo").textContent = linhas[0]?.nome || "Nome não encontrado";
      monEl("monPesosFolhaSub").textContent = `NB ${cliente}, ${linhas[0]?.cidade || ""}`;
      renderMonPesosFolha();
      monEl("monPesosFolha").showModal();
      monEl("monPesosFolhaCorpo").scrollTop = 0;
      if (!monPesos.produtos[chave]?.pedidos) { monPesoProdutos(chave); renderMonPesosFolha(); }
    }
    function renderMonPesosFolha() { monEl("monPesosFolhaCorpo").innerHTML = renderMonPesoProdutos(monPesos.folha); }

    // Um bloco do computador: título, soma do que está marcado e a lista, que rola sozinha.
    function renderMonPesosBloco(por, grupos, todos, { variasOperacoes, comparou, soMudou, filtro }) {
      const daCidade = por === "cidade";
      const { un, marcados, ordem } = monPesos;
      const maior = Math.max(...grupos.map(g => g[un]), 0.01);
      const lista = monPesos.todos ? grupos : grupos.slice(0, MON_PESOS_NA_TELA);
      const { itens, clientes, ...soma } = monPesosEscolhidos(todos, por);
      const mediaMarcadas = daCidade && monPesoMedia(itens);
      const comMedia = daCidade && todos.some(g => monPesoMedia([g]));
      const celulaMedia = g => { const m = monPesoMedia([g]); return m ? `<td class="mon-n"><b>${m.texto}</b><small>${m.geral ? "média geral" : "média"} ${monMedida(m.media)}</small></td>` : '<td class="mon-n"><span class="mon-peso-igual">Sem média</span></td>'; };
      const nome = g => g.nome || (daCidade ? "Sem cidade" : "Nome não encontrado");
      const chip = g => `<button type="button" class="mon-peso-chip" data-mon-peso-tirar="${escapeHtml(g.chave)}" data-por="${por}" aria-label="Tirar ${escapeHtml(nome(g))} da soma">${escapeHtml(nome(g))}<i class="bi bi-x" aria-hidden="true"></i></button>`;
      const caixa = itens.length
        ? `<div class="mon-peso-caixa"><p><strong>${monMedida(soma[un])}</strong> <span>${monMedida(soma[monOutraUn()], monOutraUn())}${daCidade ? `, ${monPlural(clientes, "cliente", "clientes")}` : ""}${mediaMarcadas ? `. ${mediaMarcadas.texto}${mediaMarcadas.texto === "Na média" ? "" : " da média"} (${monMedida(mediaMarcadas.media)})` : ""}</span></p><button class="btn btn-outline-secondary btn-sm" type="button" data-mon-peso-limpar="${por}">Limpar</button><div>${itens.slice(0, 12).map(chip).join("")}${itens.length > 12 ? `<span>e mais ${itens.length - 12}</span>` : ""}</div></div>`
        : `<p class="mon-peso-dica">${daCidade ? "Clique nas cidades para somar e ver só os clientes delas." : "Clique nos clientes para somar."}</p>`;
      const atual = ordem[por].campo === "medida" ? un : ordem[por].campo;
      const coluna = (campo, rotulo, classe = "") => `<th class="${classe}" ${atual === campo ? `aria-sort="${ordem[por].sobe ? "ascending" : "descending"}"` : ""}><button type="button" data-mon-peso-ordem="${por}:${campo}">${rotulo}<i class="bi bi-chevron-${atual === campo && ordem[por].sobe ? "up" : "down"}" aria-hidden="true"></i></button></th>`;
      const medidas = [["peso", "Peso"], ["hl", "Hecto"]];
      const linha = g => {
        const marcada = marcados[por].has(g.chave);
        const aberta = !daCidade && monPesos.abertos.has(g.chave);
        const sub = daCidade ? [variasOperacoes ? g.operacao : "", monPlural(g.clientes.size, "cliente", "clientes")].filter(Boolean).join(", ") : [filtro?.size === 1 ? "" : Array.from(g.cidades).join(", "), variasOperacoes ? g.operacao : ""].filter(Boolean).join(", ");
        return `<tr class="${marcada ? "is-marcada" : ""}" data-mon-peso-linha="${escapeHtml(g.chave)}" data-por="${por}">
          <td class="mon-peso-marca"><input class="form-check-input" type="checkbox" data-mon-peso-marca="${escapeHtml(g.chave)}" data-por="${por}" ${marcada ? "checked" : ""} aria-label="Somar ${escapeHtml(nome(g))}"></td>
          ${daCidade ? "" : `<td>${escapeHtml(g.cliente)}</td>`}<td><b>${escapeHtml(nome(g))}</b>${sub ? `<small>${escapeHtml(sub)}</small>` : ""}<i class="mon-peso-fio" aria-hidden="true"><i style="width:${(g[un] / maior * 100).toFixed(1)}%"></i></i></td>
          ${medidas.map(([m]) => `<td class="mon-n ${m === un ? "is-atual" : ""}">${monMedida(g[m], m)}</td>`).join("")}${comparou ? `<td class="mon-n">${monPesoDif(g, por) || '<span class="mon-peso-igual">Sem anterior</span>'}</td>` : ""}
          ${daCidade ? (comMedia ? celulaMedia(g) : "") : `<td class="mon-peso-abre"><button type="button" data-mon-peso-produtos="${escapeHtml(g.chave)}" aria-expanded="${aberta}" aria-label="Produtos de ${escapeHtml(nome(g))}">Produtos<i class="bi bi-chevron-${aberta ? "up" : "down"}" aria-hidden="true"></i></button></td>`}</tr>
          ${aberta ? `<tr class="mon-dev-aberta"><td colspan="${comparou ? 7 : 6}">${renderMonPesoProdutos(g.chave)}</td></tr>` : ""}`;
      };
      const quantos = daCidade ? monPlural(grupos.length, "cidade", "cidades") : monPlural(grupos.length, "cliente", "clientes");
      return `<section class="mon-peso-bloco" aria-label="${daCidade ? "Cidades" : "Clientes"}">
        <header><h3>${quantos}${!daCidade && filtro ? ` <span>${filtro.size === 1 ? `de ${escapeHtml(Array.from(filtro)[0].split("|")[1])}` : `das ${filtro.size} cidades marcadas`}</span>` : ""}</h3><a class="btn btn-outline-secondary btn-sm" href="${escapeHtml(monPesosExcel(por, grupos))}" aria-label="Baixar Excel: ${daCidade ? "cidades" : "clientes"}"><i class="bi bi-file-earmark-excel me-1" aria-hidden="true"></i>Excel</a></header>
        ${caixa}
        ${!grupos.length ? monPesosNada(por, soMudou) : `<div class="mon-peso-rol" data-rolagem="${por}"><table class="table mon-peso-tabela"><thead><tr><th><span class="visually-hidden">Somar</span></th>${daCidade ? "" : coluna("nb", "NB")}${coluna("nome", daCidade ? "Cidade" : "Cliente")}${medidas.map(([m, rotulo]) => coluna(m, rotulo, "mon-n")).join("")}${comparou ? coluna("dif", "Mudou", "mon-n") : ""}${daCidade ? (comMedia ? coluna("media", "Média", "mon-n") : "") : '<th><span class="visually-hidden">Produtos</span></th>'}</tr></thead><tbody>${lista.map(linha).join("")}</tbody></table>
          ${grupos.length > lista.length ? `<button class="btn btn-outline-secondary m-2" type="button" data-mon-peso-todos>Mostrar todos (${grupos.length})</button>` : ""}</div>${daCidade ? monPesosNotaMedia(grupos) : ""}`}</section>`;
    }

    function renderMonPesoProdutos(chave) {
      const d = monPesos.produtos[chave];
      if (d?.erro) return monErro(d.erro, `peso:${chave}`);
      if (!d?.pedidos) return monCarregando("Buscando os produtos...");
      return d.pedidos.map(p => `<section class="mon-dev-nota"><header><b>Pedido ${escapeHtml(p.pedido)}</b>${p.entrega ? `<span>Entrega ${escapeHtml(monExcDia(p.entrega))}</span>` : ""}${p.reposicao ? clientesTag("Reposição", "neutral") : ""}<b class="mon-dev-total">${monMedida(p[monPesos.un], monPesos.un, 2)}</b></header>
        <ul class="mon-peso-itens">${p.produtos.map(x => `<li><span><small>${escapeHtml(x.codigo)}</small> ${escapeHtml(x.nome)}</span><span>${monQtde(x.quantidade)} ${escapeHtml(x.unidade)}</span><span>${monMedida(x[monPesos.un], monPesos.un, 2)}</span></li>`).join("")}</ul></section>`).join("");
    }

    async function monPesoProdutos(chave) {
      const pedido = monPesos.produtos[chave] = {};
      try {
        pedido.pedidos = (await req(monUrl(`pesos/${chave}`))).pedidos;
      } catch (error) {
        pedido.erro = error.message || "Não foi possível buscar os produtos.";
      }
      if (monPesos.produtos[chave] !== pedido) return;
      if (monPesos.folha === chave) renderMonPesosFolha();
      else if (monPesos.abertos.has(chave)) renderMonPesos();
    }

    // Usa a mesma busca da aba Crítica: o robô baixa no Cora e reimporta todas as operações.
    async function monPesosAtualizar() {
      if (monPesos.robo || !await askConfirmation("Buscar no Cora agora a crítica da próxima entrega? Todas as operações serão reimportadas, na aba Crítica também.")) return;
      const mostrar = texto => { monPesos.robo = texto; if (monPesos.dados) renderMonPesosAviso(); };
      mostrar("Pedindo...");
      try {
        const { geracao } = await req(CONFIG.endpoints.gerarCritica, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
        for (let i = 0; i < 90; i += 1) {
          const d = await req(CONFIG.endpoints.gerarCritica);
          const item = d.historico.find(x => x.id === geracao.id);
          if (!item || !item.ativo) {
            mostrar(null);
            if (item && (["failed", "cancelled"].includes(item.status) || (item.status === "partial_success" && item.erro))) { monRecado(`A crítica não foi atualizada: ${item.erro || item.situacao}`); return; }
            await monCarregarPesos();
            monRecado("Pesos atualizados.");
            return;
          }
          mostrar(d.fila_pausada ? "Fila do robô pausada" : item.status === "running" ? "Buscando no Cora..." : "Na fila do robô...");
          await new Promise(ok => setTimeout(ok, 8000));
        }
        monRecado("A crítica está demorando. Volte aqui daqui a pouco.");
      } catch (error) {
        monRecado(`Não consegui buscar a crítica: ${error.message}`);
      }
      mostrar(null);
    }

    function monPesosVer(por, so = null) {
      monPesos.por = por;
      monPesos.so = so;
      monPesos.todos = false;
      monEl("monPesosBusca").value = "";
      document.querySelectorAll("[data-mon-peso-por]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.monPesoPor === por)));
      renderMonPesos();
    }

    function monPesosMedida(un, desenhar = true) {
      if (!MON_PESOS_UN[un]) return;
      monPesos.un = un;
      // Quem ordenava pela outra medida continua vendo os maiores primeiro, agora nesta.
      Object.values(monPesos.ordem).forEach(o => { if (o.campo in MON_PESOS_UN) o.campo = "medida"; });
      document.querySelectorAll("[data-mon-peso-un]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.monPesoUn === un)));
      if (!desenhar) return;
      try { localStorage.setItem("mon_pesos_medida", un); } catch (_) { /* sem armazenamento: vale só agora */ }
      renderMonPesos();
      if (monPesos.folha) renderMonPesosFolha();
    }

    function monPesosMarcar(por, chave) {
      const marcados = monPesos.marcados[por];
      if (!marcados.delete(chave)) marcados.add(chave);
      renderMonPesos();
    }

    function monPesosOrdenarPor(texto) {
      const [por, campo] = texto.split(":");
      const atual = monPesos.ordem[por];
      const igual = (atual.campo === "medida" ? monPesos.un : atual.campo) === campo;
      monPesos.ordem[por] = { campo, sobe: igual ? !atual.sobe : ["nome", "nb"].includes(campo) };
      renderMonPesos();
    }

    // No celular a pessoa entra na cidade e volta para o mesmo ponto da lista.
    function monPesosEntrar(chaves) {
      monPesos.volta = { chave: chaves[0], rolagem: window.scrollY, busca: monEl("monPesosBusca").value, todos: monPesos.todos };
      monPesosVer("cliente", chaves);
      const titulo = monEl("monPesosVolta").querySelector("h3");
      titulo?.scrollIntoView({ block: "center" });
      titulo?.focus({ preventScroll: true });
    }
    function monPesosVoltar() {
      const volta = monPesos.volta || { rolagem: window.scrollY, busca: "", todos: false };
      monPesos.volta = null;
      monPesosVer("cidade");
      monEl("monPesosBusca").value = volta.busca;
      monPesos.todos = volta.todos;
      renderMonPesos();
      window.scrollTo(0, volta.rolagem);
      if (volta.chave) monEl("monPesosDados").querySelector(`[data-mon-peso-cidade="${CSS.escape(volta.chave)}"]`)?.focus({ preventScroll: true });
    }

    // Os mesmos campos servem às duas telas: na linha de filtros no computador, na gaveta no celular.
    function monPesosEncaixarFiltros() { monEl(MON_PESOS_CELULAR.matches ? "monPesosMaisCorpo" : "monPesosFiltros").append(monEl("monPesosCampos")); }
    function monPesosZerar() {
      ["monPesosFilial", "monPesosEntrega", "monPesosComparar"].forEach(id => { const campo = monEl(id); if (campo.querySelector('option[value=""]')) campo.value = ""; });
      monEl("monPesosOrdem").value = "medida";
      monEl("monPesosReposicao").checked = monEl("monPesosMudou").checked = false;
      monMarcarFilial(monEl("monPesosFilial"));
      if (monUi.grupo) monEscolherGrupo(""); else renderMonPesos();
    }

    function setupMonPesos() {
      const pane = monEl("monPesos");
      if (!pane) return;
      pane.addEventListener("click", event => {
        const achar = seletor => event.target.closest(seletor);
        let el;
        if ((el = achar("[data-mon-peso-por]"))) { monPesos.volta = null; monPesosVer(el.dataset.monPesoPor); }
        else if ((el = achar("[data-mon-peso-cidade]"))) monPesosEntrar([el.dataset.monPesoCidade]);
        else if (achar("[data-mon-peso-abrir-marcadas]")) monPesosEntrar(Array.from(monPesos.marcados.cidade));
        else if ((el = achar("[data-mon-peso-un]"))) monPesosMedida(el.dataset.monPesoUn);
        else if ((el = achar("[data-mon-peso-ordem]"))) monPesosOrdenarPor(el.dataset.monPesoOrdem);
        else if ((el = achar("[data-mon-peso-tirar]"))) monPesosMarcar(el.dataset.por, el.dataset.monPesoTirar);
        else if (achar("[data-mon-peso-voltar]")) monPesosVoltar();
        else if (achar("[data-mon-peso-nomes]")) { monPesos.nomes = !monPesos.nomes; renderMonPesos(); monEl("monPesosSoma").querySelector("[data-mon-peso-nomes]")?.focus({ preventScroll: true }); }
        else if (achar("#monPesosAbrirFiltros")) monEl("monPesosMais").showModal();
        else if (achar("[data-mon-peso-zerar]")) monPesosZerar();
        else if ((el = achar("[data-mon-peso-produtos]"))) {
          const chave = el.dataset.monPesoProdutos;
          if (MON_PESOS_CELULAR.matches) { monPesosAbrirFolha(chave); return; }
          if (!monPesos.abertos.delete(chave)) { monPesos.abertos.add(chave); if (!monPesos.produtos[chave]?.pedidos) monPesoProdutos(chave); }
          renderMonPesos();
        }
        else if ((el = achar("[data-mon-peso-limpar]"))) { monPesos.marcados[el.dataset.monPesoLimpar].clear(); monPesos.nomes = false; renderMonPesos(); }
        else if (achar("[data-mon-peso-todos]")) { monPesos.todos = true; renderMonPesos(); }
        else if (achar("[data-mon-peso-atualizar]")) monPesosAtualizar();
        // A linha toda soma, menos quando a pessoa está selecionando o texto para copiar.
        else if ((el = achar("[data-mon-peso-linha]")) && !achar("input") && !String(window.getSelection())) monPesosMarcar(el.dataset.por, el.dataset.monPesoLinha);
      });
      pane.addEventListener("change", event => {
        const marca = event.target.closest("[data-mon-peso-marca]");
        if (marca) monPesosMarcar(marca.dataset.por, marca.dataset.monPesoMarca);
        else if (["monPesosFilial", "monPesosEntrega", "monPesosOrdem", "monPesosReposicao", "monPesosComparar", "monPesosMudou"].includes(event.target.id)) renderMonPesos();
      });
      monEl("monPesosBusca").addEventListener("input", renderMonPesos);
      monEl("monPesosEvolucao").addEventListener("toggle", event => { monPesos.evolucao = event.target.open; }, true);
      const [filtros, folha] = [monEl("monPesosMais"), monEl("monPesosFolha")];
      [filtros, folha].forEach(gaveta => gaveta.addEventListener("click", event => {
        // Tocar fora fecha, como nas gavetas do celular.
        if (event.target.closest("[data-mon-peso-fechar]") || (event.target === gaveta && gaveta.open)) gaveta.close();
      }));
      folha.addEventListener("close", () => { monPesos.folha = null; });
      MON_PESOS_CELULAR.addEventListener("change", () => { [filtros, folha].forEach(g => { if (g.open) g.close(); }); monPesosEncaixarFiltros(); renderMonPesos(); });
      monPesosEncaixarFiltros();
      try { monPesosMedida(localStorage.getItem("mon_pesos_medida"), false); } catch (_) { /* sem armazenamento: começa em kg */ }
    }
