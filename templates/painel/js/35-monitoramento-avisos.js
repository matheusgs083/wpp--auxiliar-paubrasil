    // Monitoramento: aviso de problema ou devolução para o grupo da rota (imagem pronta + legenda curta).
    // Quem envia é a pessoa. O painel registra o aviso para a equipe não mandar repetido.
    const MON_AVISO_CHAMAR = "monitoramento-aviso-chamar";
    const MON_AVISO_TITULO = { problema: "Problema na entrega", devolucao: "Devolução" };
    const monAviso = { aberto: null, gravado: "", rascunhos: {} };

    function monAvisoEtiqueta(aviso) {
      if (!aviso) return "";
      return clientesTag(`${aviso.tipo === "devolucao" ? "Devolução avisada" : "Avisado"} ${monQuando(aviso.em)}`, aviso.tipo === "devolucao" ? "err" : "warn", "bi-megaphone");
    }

    async function monAbrirAviso(chave) {
      const [filial, mapa, cliente] = chave.split("/");
      const m = monUi.rotas?.mapas.find(x => x.filial === filial && x.mapa === mapa);
      const c = monUi.detalhes[`${filial}/${mapa}`]?.detalhe?.clientes.find(x => x.cliente === cliente);
      const caixa = monEl("monAviso");
      if (!m || !c || !caixa) return;
      const a = { chave, m, c, ficha: null, motivos: null, erro: "", tipo: "problema", motivo: "", detalhe: "", notas: new Set(c.notas.map(n => n.nota)), copiado: false, ...monAviso.rascunhos[chave] };
      a.recuperado = Boolean(monAviso.rascunhos[chave]);
      monAviso.aberto = a;
      monAviso.gravado = "";
      renderMonAviso();
      if (!caixa.open) caixa.showModal();
      try {
        const dados = await req(monUrl(`mapas/${filial}/${mapa}/clientes/${cliente}/aviso`));
        a.ficha = dados.ficha;
        a.medidas = dados.medidas || {};
        a.motivos = dados.motivos;
      } catch (error) {
        a.erro = error.message || "Não foi possível buscar o cliente.";
      }
      if (monAviso.aberto === a) renderMonAviso();
    }

    function monAvisoChamar() {
      try { return localStorage.getItem(MON_AVISO_CHAMAR) || ""; } catch (_) { return ""; }
    }

    function renderMonAviso() {
      const a = monAviso.aberto;
      const corpo = monEl("monAvisoCorpo");
      if (!a) return;
      monEl("monAvisoTitulo").textContent = monAvisoNome(a);
      monEl("monAvisoSub").textContent = `NB ${a.c.cliente}, mapa ${a.m.mapa}, ${monMotorista(a.m)}`;
      const pe = monEl("monAvisoPe");
      pe.innerHTML = a.erro || !a.ficha ? "" : monAvisoPe(a);
      if (a.erro) { corpo.innerHTML = monErro(a.erro, `aviso:${a.chave}`); return; }
      if (!a.ficha) { corpo.innerHTML = monCarregando("Buscando os dados do cliente..."); return; }
      const anterior = a.c.aviso;
      const notas = a.c.notas;
      corpo.innerHTML = `${a.recuperado ? '<p class="mon-sem mb-2" role="status">Continuando o aviso que você não terminou.</p>' : ""}${anterior ? `<div class="alert alert-warning py-2" role="status">Já avisado ${escapeHtml(monQuando(anterior.em))}${anterior.por ? ` por ${escapeHtml(anterior.por)}` : ""}: ${escapeHtml(anterior.motivo)}.</div>` : ""}
        <div class="mon-seg mb-3" role="group" aria-label="Tipo do aviso">${Object.entries(MON_AVISO_TITULO).map(([id, nome]) => `<button type="button" data-mon-aviso-tipo="${id}" aria-pressed="${a.tipo === id}">${nome}</button>`).join("")}</div>
        <fieldset class="mon-motivos"><legend>Motivo</legend>${a.motivos[a.tipo].map(motivo => `<button type="button" data-mon-aviso-motivo="${escapeHtml(motivo)}" aria-pressed="${a.motivo === motivo}">${escapeHtml(motivo)}</button>`).join("")}</fieldset>
        ${a.motivo.includes("contato") || a.motivo.includes("Número") ? `<div class="mon-tentar"><b>Antes de avisar, tente os números do cadastro</b>${fichaTelefones(a.ficha)}</div>` : ""}
        <label class="form-label small fw-semibold mb-1" for="monAvisoDetalhe">Detalhe${a.motivo === "Outro" ? "" : " (opcional)"}</label>
        <textarea class="form-control mb-3" id="monAvisoDetalhe" rows="2" maxlength="600" placeholder="Ex.: equipe passou 3 vezes, vizinho disse que viajou">${escapeHtml(a.detalhe)}</textarea>
        ${notas.length > 1 ? `<fieldset class="mon-motivos"><legend>Notas</legend>${notas.map(n => `<button type="button" data-mon-aviso-nota="${escapeHtml(n.nota)}" aria-pressed="${a.notas.has(n.nota)}">${escapeHtml(n.nota)}, ${monDinheiro(n.total)}</button>`).join("")}</fieldset>` : ""}
        <label class="form-label small fw-semibold mb-1" for="monAvisoChamar">Chamar também</label>
        <input class="form-control mb-1" id="monAvisoChamar" type="text" maxlength="120" value="${escapeHtml(monAvisoChamar())}" placeholder="Ex.: Leonardo" autocomplete="off">
        <div class="form-text mb-3">${a.ficha.gerente ? `O gerente ${escapeHtml(a.ficha.gerente)} já entra sozinho.` : "Este cliente está sem nome de gerente no painel."} Este campo fica salvo neste computador.</div>
        <div id="monAvisoSaida">${monAvisoSaida(a)}</div>`;
      monAvisoDesenhar();
    }

    // O nome da nota às vezes chega com o acento quebrado; o do cadastro vem certo.
    function monAvisoNome(a) { return a.ficha?.nome || a.c.nome || `NB ${a.c.cliente}`; }

    function monAvisoPronto(a) { return Boolean(a.motivo && (a.motivo !== "Outro" || a.detalhe.trim())); }

    function monAvisoSaida(a) {
      return monAvisoPronto(a) ? '<canvas class="mon-aviso-previa" id="monAvisoPrevia" role="img" aria-label="Prévia da imagem que vai para o grupo"></canvas>' : "";
    }

    function monAvisoPe(a) {
      if (!monAvisoPronto(a)) return `<p class="mon-sem mb-0">${a.motivo ? "Escreva o detalhe para montar a imagem." : "Escolha o motivo para montar a imagem."}</p>`;
      const celular = Boolean(navigator.canShare && navigator.maxTouchPoints > 0 && navigator.canShare({ files: [new File([""], "a.png", { type: "image/png" })] }));
      return `<div class="mon-acoes"><button class="btn btn-primary" type="button" data-mon-aviso-enviar="imagem"><i class="bi bi-image me-1" aria-hidden="true"></i>Copiar imagem</button><button class="btn btn-outline-secondary" type="button" data-mon-aviso-enviar="texto"><i class="bi bi-clipboard me-1" aria-hidden="true"></i>Copiar legenda</button>${celular ? '<button class="btn btn-success" type="button" data-mon-aviso-enviar="compartilhar"><i class="bi bi-whatsapp me-1" aria-hidden="true"></i>Enviar no WhatsApp</button>' : ""}</div>
        <p class="mon-aviso-ok" id="monAvisoOk" role="status" aria-live="polite"></p>`;
    }

    function monAvisoDados(a) {
      const notas = a.c.notas.filter(n => a.notas.has(n.nota));
      const agora = new Date();
      const f = a.ficha;
      return {
        titulo: MON_AVISO_TITULO[a.tipo], devolucao: a.tipo === "devolucao", nome: monAvisoNome(a), nb: a.c.cliente, mapa: a.m.mapa,
        motorista: monMotorista(a.m), motivo: a.motivo === "Outro" ? "" : a.motivo, detalhe: a.detalhe.trim(), notas: notas.map(n => n.nota),
        valor: notas.length ? notas.reduce((s, n) => s + n.total, 0) : null, data: agora.toLocaleDateString("pt-BR"), hora: agora.toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" }),
        proprietario: f.razao_social, vendedor: [f.vendedor, f.setor ? `setor ${f.setor}` : ""].filter(Boolean).join(", "), gerente: f.gerente, endereco: f.endereco, telefones: f.telefones.map(t => t.numero),
        ...monAvisoMedidas(a, notas),
        repetida: Number(f.dias_com_devolucao || 0), chegada: a.c.bees?.chegada ? monQuando(a.c.bees.chegada) : "",
        chamar: [f.gerente, ...monAvisoChamar().split(",")].map(n => n.replace(/^[@\s]+|\s+$/g, "")).filter((n, i, l) => n && l.indexOf(n) === i)
      };
    }

    // Soma das notas escolhidas. Produto fora do cadastro (01.11) deixa a conta incompleta, e a imagem diz isso.
    function monAvisoMedidas(a, notas) {
      const lista = notas.map(n => a.medidas?.[n.nota]);
      const achadas = lista.filter(Boolean);
      if (!achadas.length) return { hl: null, kg: null, parcial: false };
      const somar = campo => achadas.reduce((s, m) => s + m[campo], 0);
      return { hl: somar("hl"), kg: somar("kg"), parcial: achadas.length < lista.length || achadas.some(m => m.parcial) };
    }

    function monAvisoNumero(valor, casas) { return valor.toLocaleString("pt-BR", { minimumFractionDigits: casas, maximumFractionDigits: casas }); }

    // Tudo está na imagem. A legenda só leva o que ela não faz: chamar as pessoas e ser achada na busca pelo NB.
    function monAvisoTexto(d) {
      return [`*${d.titulo}*: NB ${d.nb}, ${d.nome}`, d.chamar.map(n => `@${n}`).join(" ")].filter(Boolean).join("\n");
    }

    function monAvisoRepetida(n) { return `Atenção: já devolveu em ${n} ${n === 1 ? "dia" : "dias"} nos últimos 30.`; }

    // Mesma leitura da ficha do BEES que a equipe já manda, com motivo, valor e todos os telefones. Sempre em fundo claro.
    function monAvisoImagem(d, tela) {
      const L = 900, M = 36, fonte = "Montserrat, Arial, sans-serif", cor = d.devolucao ? "#b91c1c" : "#22316b";
      const c = tela.getContext("2d");
      const quebrar = (texto, estilo, max) => {
        c.font = `${estilo} ${fonte}`;
        const linhas = [];
        String(texto).split(/\s+/).forEach(p => {
          const junto = linhas.length ? `${linhas[linhas.length - 1]} ${p}` : p;
          if (linhas.length && c.measureText(junto).width <= max) linhas[linhas.length - 1] = junto; else linhas.push(p);
        });
        return linhas;
      };
      const campos = [
        ["Motorista", `${d.motorista}, mapa ${d.mapa}`], ["Chegada", d.chegada], ["Proprietário", d.proprietario !== d.nome ? d.proprietario : ""], ["Vendedor", d.vendedor], ["Gerente", d.gerente],
        [d.telefones.length > 1 ? "Telefones" : "Telefone", d.telefones.join("\n") || "Sem telefone no cadastro"], ["Endereço", d.endereco], [d.notas.length === 1 ? "Nota" : "Notas", d.notas.join(", ")]
      ].filter(([, v]) => v).map(([n, v]) => [n, String(v).split("\n").flatMap(parte => quebrar(parte, "500 25px", L - 2 * M - 190))]);
      const nome = quebrar(d.nome, "800 38px", L - 2 * M);
      const motivo = quebrar([d.motivo, d.detalhe].filter(Boolean).join(". "), "700 29px", L - 2 * M);
      const aviso = d.repetida ? monAvisoRepetida(d.repetida) : "";
      const parcial = d.parcial ? " (parcial)" : "";
      const numeros = [
        d.valor === null ? null : ["Valor", monDinheiro(d.valor)],
        d.hl === null ? null : [`Volume${parcial}`, `${monAvisoNumero(d.hl, d.hl > 0 && d.hl < 0.1 ? 3 : 2)} HL`],
        d.kg === null ? null : [`Peso${parcial}`, `${monAvisoNumero(d.kg, d.kg < 100 ? 1 : 0)} kg`]
      ].filter(Boolean);
      const topo = 74, blocoNome = 34 + nome.length * 44 + 52, blocoNumeros = numeros.length ? 104 : 0, blocoMotivo = 28 + motivo.length * 38 + 14, blocoCampos = campos.reduce((s, [, l]) => s + l.length * 34 + 14, 24);
      tela.width = L;
      tela.height = topo + blocoNome + blocoNumeros + blocoMotivo + blocoCampos + (aviso ? 62 : 14);
      const escrever = (t, x, y, estilo, tinta, direita) => { c.font = `${estilo} ${fonte}`; c.fillStyle = tinta; c.textAlign = direita ? "right" : "left"; c.fillText(t, x, y); };
      c.fillStyle = "#ffffff"; c.fillRect(0, 0, L, tela.height);
      c.fillStyle = cor; c.fillRect(0, 0, L, topo);
      escrever(d.titulo, M, 48, "800 30px", "#ffffff");
      escrever(`${d.data} ${d.hora}`, L - M, 47, "600 24px", "#ffffff", true);
      let y = topo + 34;
      nome.forEach(l => { y += 34; escrever(l, M, y, "800 38px", "#1a1a1a"); y += 10; });
      escrever(`NB ${d.nb}`, M, y + 28, "700 27px", "#4a4f5c");
      y = topo + blocoNome;
      numeros.forEach(([n, v], i) => {
        const x = M + i * ((L - 2 * M) / 3);
        if (i) { c.fillStyle = "#d9deea"; c.fillRect(x - 20, y + 8, 2, 66); }
        escrever(n, x, y + 28, "600 22px", "#4a4f5c");
        escrever(v, x, y + 68, "800 36px", "#1a1a1a");
      });
      y += blocoNumeros;
      c.fillStyle = d.devolucao ? "#fdecec" : "#eef1f8"; c.fillRect(0, y, L, blocoMotivo);
      motivo.forEach((l, i) => escrever(l, M, y + 50 + i * 38, "700 29px", cor));
      y += blocoMotivo + 24;
      campos.forEach(([n, linhas]) => {
        escrever(n, M, y + 25, "700 25px", "#1a1a1a");
        linhas.forEach((l, i) => escrever(l, M + 190, y + 25 + i * 34, "500 25px", "#4a4f5c"));
        y += linhas.length * 34 + 14;
      });
      if (aviso) { c.fillStyle = "#fff4d6"; c.fillRect(0, tela.height - 56, L, 56); escrever(aviso, M, tela.height - 20, "700 24px", "#7a4b00"); }
    }

    function monAvisoDesenhar() {
      const a = monAviso.aberto;
      const tela = monEl("monAvisoPrevia");
      if (a?.ficha && tela) monAvisoImagem(monAvisoDados(a), tela);
    }

    function monAvisoRefazerSaida() {
      const a = monAviso.aberto;
      if (!a?.ficha) return;
      const ligado = Boolean(monEl("monAvisoPrevia"));
      if (ligado !== monAvisoPronto(a)) { monEl("monAvisoSaida").innerHTML = monAvisoSaida(a); monEl("monAvisoPe").innerHTML = monAvisoPe(a); }
      monAvisoDesenhar();
    }

    async function monEnviarAviso(jeito) {
      const a = monAviso.aberto;
      const tela = monEl("monAvisoPrevia");
      if (!a || !tela) return;
      const d = monAvisoDados(a);
      const texto = monAvisoTexto(d);
      const imagem = new Promise((ok, erro) => tela.toBlob(b => b ? ok(b) : erro(new Error("imagem")), "image/png"));
      const dizer = t => { const alvo = monEl("monAvisoOk"); if (alvo) alvo.textContent = t; };
      try {
        if (jeito === "compartilhar") {
          await navigator.share({ files: [new File([await imagem], `aviso-${d.nb}.png`, { type: "image/png" })], text: texto });
          dizer("Aviso enviado para o aplicativo escolhido.");
        } else if (jeito === "texto") {
          await navigator.clipboard.writeText(texto);
          dizer("Legenda copiada. Cole junto da imagem.");
        } else {
          await navigator.clipboard.write([new ClipboardItem({ "image/png": imagem })]);
          dizer("Imagem copiada. Cole no grupo.");
        }
      } catch (error) {
        if (error?.name === "AbortError") return; // a pessoa fechou o compartilhar: nada foi enviado
        if (jeito === "texto") { window.prompt("Copie o texto abaixo:", texto); }
        else {
          const link = document.createElement("a");
          link.href = URL.createObjectURL(await imagem);
          link.download = `aviso-${d.nb}.png`;
          link.click();
          setTimeout(() => URL.revokeObjectURL(link.href), 10000);
          dizer("Este navegador não copia imagem. Baixei o arquivo para você anexar.");
        }
      }
      a.copiado = true;
      // Imagem e texto do mesmo aviso contam uma vez só.
      const marca = JSON.stringify([a.chave, a.tipo, a.motivo, a.detalhe.trim(), d.notas]);
      if (monAviso.gravado === marca) return;
      monAviso.gravado = marca;
      try {
        const r = await req(monUrl(`mapas/${a.m.filial}/${a.m.mapa}/clientes/${a.c.cliente}/aviso`), {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ tipo: a.tipo, motivo: a.motivo, detalhe: a.detalhe.trim(), notas: d.notas, valor: d.valor === null ? null : Math.round(d.valor * 100) / 100 })
        });
        a.c.aviso = r.aviso;
        renderMonRotas();
      } catch (error) {
        monAviso.gravado = "";
        dizer(`Copiado, mas não consegui marcar como avisado: ${error.message}`);
      }
    }

    function setupMonitoramentoAvisos() {
      const caixa = monEl("monAviso");
      if (!caixa) return;
      caixa.addEventListener("click", event => {
        const achar = seletor => event.target.closest(seletor);
        const a = monAviso.aberto;
        let el;
        // Clique fora não descarta o que a pessoa já escreveu.
        if (event.target === caixa && a?.detalhe.trim() && !a.copiado) return;
        if (event.target === caixa || achar("[data-mon-aviso-fechar]")) { caixa.close(); return; }
        if (!a) return;
        if ((el = achar("[data-mon-repetir]"))) monAbrirAviso(a.chave);
        else if ((el = achar("[data-mon-aviso-tipo]"))) { a.copiado = false; a.tipo = el.dataset.monAvisoTipo; if (!a.motivos[a.tipo].includes(a.motivo)) a.motivo = ""; renderMonAviso(); caixa.querySelector(`[data-mon-aviso-tipo="${a.tipo}"]`).focus(); }
        else if ((el = achar("[data-mon-aviso-motivo]"))) { a.copiado = false; a.motivo = el.dataset.monAvisoMotivo; renderMonAviso(); caixa.querySelector('[data-mon-aviso-motivo][aria-pressed="true"]').focus(); }
        else if ((el = achar("[data-mon-aviso-nota]"))) {
          const nota = el.dataset.monAvisoNota;
          if (!a.notas.has(nota)) a.notas.add(nota); else if (a.notas.size > 1) a.notas.delete(nota);
          el.setAttribute("aria-pressed", String(a.notas.has(nota)));
          monAvisoDesenhar();
        }
        else if ((el = achar("[data-mon-aviso-enviar]"))) monEnviarAviso(el.dataset.monAvisoEnviar);
      });
      caixa.addEventListener("input", event => {
        const a = monAviso.aberto;
        if (event.target.id === "monAvisoDetalhe" && a) { a.copiado = false; a.detalhe = event.target.value; monAvisoRefazerSaida(); }
        if (event.target.id === "monAvisoChamar") { try { localStorage.setItem(MON_AVISO_CHAMAR, event.target.value); } catch (_) { /* sem armazenamento: vale só agora */ } }
      });
      caixa.addEventListener("close", () => {
        const a = monAviso.aberto;
        monAviso.aberto = null;
        if (!a) return;
        if (!a.copiado && (a.motivo || a.detalhe.trim())) monAviso.rascunhos[a.chave] = { tipo: a.tipo, motivo: a.motivo, detalhe: a.detalhe, notas: a.notas };
        else delete monAviso.rascunhos[a.chave];
      });
    }

    // ---------------------------------------------------------------- histórico de avisos
    function monAvisosDia(diasAtras) {
      const d = new Date();
      d.setDate(d.getDate() - diasAtras);
      return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    }

    function monAvisosPeriodo(dias) {
      monEl("monAvisosDe").value = monAvisosDia(dias - 1);
      monEl("monAvisosAte").value = monAvisosDia(0);
      monAvisosMarcarPeriodo();
    }

    function monAvisosMarcarPeriodo() { monMarcarPeriodo("[data-mon-avisos-dias]", "monAvisosDias", "monAvisosDe", "monAvisosAte"); }
    function monMarcarPeriodo(botoes, dado, de, ate) {
      document.querySelectorAll(botoes).forEach(b => b.setAttribute("aria-pressed", String(monEl(ate).value === monAvisosDia(0) && monEl(de).value === monAvisosDia(Number(b.dataset[dado]) - 1))));
    }

    // A operação escolhida ou, em "Todas" com um grupo, as operações do grupo.
    function monFiliaisEscolhidas(id) {
      const operacao = monEl(id);
      return operacao.value || (monUi.grupo ? Array.from(operacao.options).map(o => o.value).filter(Boolean).join(",") : "");
    }

    function monAvisosConsulta() {
      const params = new URLSearchParams();
      const filial = monFiliaisEscolhidas("monAvisosFilial");
      Object.entries({ desde: monEl("monAvisosDe").value, ate: monEl("monAvisosAte").value, filial, tipo: monEl("monAvisosTipo").value, motivo: monEl("monAvisosMotivo").value, busca: monEl("monAvisosBusca").value.trim() })
        .forEach(([chave, valor]) => { if (valor) params.set(chave, valor); });
      return params;
    }

    async function monCarregarAvisos() {
      const alvo = monEl("monAvisosLista");
      if (!alvo) return;
      const vez = monVez("avisos");
      if (!alvo.querySelector("table")) alvo.innerHTML = monCarregando("Buscando os avisos...");
      const consulta = monAvisosConsulta();
      try {
        const d = await req(`${monUrl("avisos")}?${consulta}`);
        if (vez !== monUi.seq.avisos) return;
        monUi.motivosAviso = d.motivos;
        monAvisosMotivos();
        alvo.innerHTML = renderMonAvisos(d, consulta);
      } catch (error) {
        if (vez === monUi.seq.avisos) alvo.innerHTML = monErro(error.message || "Não foi possível buscar os avisos.", "avisos");
      }
    }

    // Os motivos dependem do tipo; sem tipo, a lista junta os dois sem repetir.
    function monAvisosMotivos() {
      const tipo = monEl("monAvisosTipo").value;
      const motivos = monUi.motivosAviso || {};
      const lista = tipo ? motivos[tipo] || [] : Array.from(new Set(Object.values(motivos).flat()));
      monOpcoes(monEl("monAvisosMotivo"), '<option value="">Todos</option>' + lista.map(m => `<option>${escapeHtml(m)}</option>`).join(""));
    }

    function monAvisoTipoTag(tipo) { return tipo === "devolucao" ? clientesTag("Devolução", "err") : clientesTag("Problema", "warn"); }

    function renderMonAvisos(d, consulta) {
      if (!d.total) return monVazio("Nenhum aviso com esses filtros. O aviso entra aqui quando alguém copia a imagem ou a legenda.");
      const problemas = d.total - d.devolucoes;
      const partes = [problemas ? `${problemas} ${problemas === 1 ? "problema" : "problemas"}` : "", d.devolucoes ? `${d.devolucoes} ${d.devolucoes === 1 ? "devolução" : "devoluções"}` : ""].filter(Boolean);
      const linhas = d.avisos.map(a => `<tr>
          <td class="mon-quando" data-rotulo="Quando"><b>${escapeHtml(monQuando(a.em))}</b></td>
          <td><button type="button" class="mon-link" data-mon-ficha="${escapeHtml(`${a.filial}/${a.cliente}`)}">${escapeHtml(a.nome || `NB ${a.cliente}`)}</button><small>NB ${escapeHtml(a.cliente)}, ${escapeHtml(a.operacao)}, mapa ${escapeHtml(a.mapa)}</small></td>
          <td class="mon-aviso-motivo"><div>${monAvisoTipoTag(a.tipo)} <b>${escapeHtml(a.motivo)}</b></div>${a.detalhe ? `<small>${escapeHtml(a.detalhe)}</small>` : ""}</td>
          <td data-rotulo="${a.notas.length === 1 ? "Nota" : "Notas"}">${escapeHtml(a.notas.join(", ")) || '<span class="mon-sem">-</span>'}</td>
          <td class="mon-n" data-rotulo="Valor">${a.valor === null ? '<span class="mon-sem">-</span>' : monDinheiro(a.valor)}</td>
          <td data-rotulo="Quem avisou">${escapeHtml(a.por || "Sem registro")}</td>
        </tr>`).join("");
      return `<div class="mon-historico-topo"><p class="mon-frase m-0"><b>${d.total} ${d.total === 1 ? "aviso" : "avisos"}</b> (${partes.join(" e ")}) de ${d.clientes} ${d.clientes === 1 ? "cliente" : "clientes"}.</p><a class="btn btn-outline-secondary" href="${escapeHtml(`${monUrl("avisos.xlsx")}?${consulta}`)}"><i class="bi bi-file-earmark-excel me-1" aria-hidden="true"></i>Baixar Excel</a></div>
        <div class="mon-rolagem"><table class="table mon-tabela mon-dev mon-historico"><thead><tr><th>Quando</th><th>Cliente</th><th>Aviso</th><th>Notas</th><th class="mon-n">Valor</th><th>Quem avisou</th></tr></thead><tbody>${linhas}</tbody></table></div>
        ${d.total > d.avisos.length ? `<p class="form-text">Mostrando os ${d.avisos.length} mais recentes. O Excel traz todos os ${d.total}.</p>` : ""}`;
    }

    // Avisos anteriores do cliente, dentro da ficha.
    function fichaAvisos(avisos) {
      if (!avisos?.length) return "";
      return `<h4 class="ficha-avisos-titulo">Últimos avisos</h4><ul class="ficha-avisos">${avisos.map(a => `<li><b>${escapeHtml(monQuando(a.em))}</b><span>${monAvisoTipoTag(a.tipo)} ${escapeHtml(a.motivo)}<small>${escapeHtml([a.detalhe, `mapa ${a.mapa}`, a.por ? `avisado por ${a.por}` : ""].filter(Boolean).join(", "))}</small></span></li>`).join("")}</ul>`;
    }

    function setupMonHistorico() {
      const filtros = monEl("monAvisosFiltros");
      if (!filtros) return;
      monAvisosPeriodo(7);
      filtros.addEventListener("click", event => {
        const botao = event.target.closest("[data-mon-avisos-dias]");
        if (botao) { monAvisosPeriodo(Number(botao.dataset.monAvisosDias)); monCarregarAvisos(); }
      });
      filtros.addEventListener("change", event => {
        if (event.target.matches("[data-mon-grupo], [type=search]")) return; // o grupo já recarrega; a busca, ao digitar
        if (event.target.id === "monAvisosTipo") monAvisosMotivos();
        monAvisosMarcarPeriodo();
        monCarregarAvisos();
      });
      monEl("monAvisosBusca").addEventListener("input", () => { clearTimeout(monUi.avisosTimer); monUi.avisosTimer = setTimeout(monCarregarAvisos, 350); });
    }
