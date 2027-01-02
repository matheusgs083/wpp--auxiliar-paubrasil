    // Escala do dia: uma grade livre como a planilha. Nada é bloqueado, só avisado; quem está livre é calculado
    // aqui a cada mudança, e quem dormiu fora ontem sai da lista de hoje.
    const MON_ESC_COLUNAS = [
      { campo: "placa", nome: "Placa", tipo: "carro" }, { campo: "rota", nome: "Rota", tipo: "rota" }, { campo: "pernoite", nome: "Pernoite", tipo: "pernoite" }, { campo: "peso", nome: "Peso", tipo: "peso" },
      { campo: "motorista", nome: "Motorista", tipo: "pessoa", funcao: "MOTORISTA" }, { campo: "ajudante1", nome: "Ajudante", tipo: "pessoa", funcao: "AJUDANTE" },
      { campo: "ajudante2", nome: "2º ajudante", titulo: "Ajudante", tipo: "pessoa", funcao: "AJUDANTE" }, { campo: "moto", nome: "Moto", tipo: "pessoa", funcao: "AJUDANTE" }
    ];
    // As cores da planilha que a operação já usa; a imagem para enviar sai com as mesmas.
    const MON_ESC_CORES = { azul: "#5b9bd5", papel: "#f2f2f2", placa: "#bfbfbf", nome: "#aeaaaa", sim: ["#c6efce", "#006100"], nao: ["#ffc7ce", "#9c0006"], destaque: "#c00000" };
    const MON_ESC_CELULAR = window.matchMedia("(max-width: 767.98px)");
    const MON_ESC_MINIMO = 12;
    const MON_ESC_AUSENCIAS = { folga: "Folga marcada", ferias: "Férias", atestado: "Atestado", outro: "Ausente" };
    const MON_ESC_DIAS = ["domingo", "segunda", "terça", "quarta", "quinta", "sexta", "sábado"];
    const monEsc = { filial: "", dia: "", dados: null, pode: false, modo: "dia", sel: { l: 0, c: 0, l2: 0, c2: 0 }, editor: null, desfazer: [], refazer: [], sujos: new Set(), salvando: null, timer: null, conflito: "", falha: "", arraste: null, cad: null, rota: -1, calc: {}, formas: new Map(), quem: new Map() };

    function monEscChave(texto) { return String(texto || "").normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toUpperCase().replace(/[^A-Z0-9]+/g, " ").trim(); }
    function monEscPlaca(texto) { return String(texto || "").toUpperCase().replace(/[^A-Z0-9]/g, ""); }
    // "CARLOS ALBERTO" e "CARLOS A" são a mesma pessoa quando só uma tem esse nome: o servidor manda as outras formas.
    function monEscNomes(texto) { return String(texto || "").split(/[/+,;]/).map(monEscChave).filter(Boolean).map(n => monEsc.formas.get(n) || n); }
    function monEscDorme(texto) { return ["OK", "SIM", "S", "X", "PERNOITE"].includes(monEscChave(texto)); }
    function monEscIso(data) { return `${data.getFullYear()}-${String(data.getMonth() + 1).padStart(2, "0")}-${String(data.getDate()).padStart(2, "0")}`; }
    function monEscSoma(iso, dias) { const d = new Date(`${iso}T12:00:00`); d.setDate(d.getDate() + dias); return monEscIso(d); }
    function monEscNomeDia(iso) { return MON_ESC_DIAS[new Date(`${iso}T12:00:00`).getDay()]; }
    function monEscCurta(iso) { return `${iso.slice(8)}/${iso.slice(5, 7)}`; }
    function monEscVazia(l) { return !l || MON_ESC_COLUNAS.every(c => !l[c.campo]); }
    function monEscLinhas(dia = monEsc.dia) { return monEsc.dados?.dias[dia]?.linhas || []; }
    function monEscMaiuscula(texto) { return texto.charAt(0).toUpperCase() + texto.slice(1); }

    // Aceita a conta da planilha: =27890-11500-7500
    function monEscPeso(texto) {
      const conta = String(texto || "").replace(/^=/, "").replace(/\s|kg/gi, "");
      if (!/^[+-]?[\d.,]+([-+*][\d.,]+)*$/.test(conta)) return null;
      let total = 0;
      for (const [, sinal, termo] of conta.matchAll(/([+-]?)([\d.,*]+)/g)) {
        const valor = termo.split("*").reduce((t, fator) => t * Number(fator.replace(/\.(?=\d{3}(\D|$))/g, "").replace(",", ".")), 1);
        total += sinal === "-" ? -valor : valor;
      }
      return Number.isFinite(total) ? total : null;
    }
    function monEscKg(valor) { return `${Math.round(valor).toLocaleString("pt-BR")} kg`; }

    // ---------------------------------------------------------------- peso da rota: o servidor lê a rota e soma os clientes da crítica
    function monEscBase(l) { return `${l?.rota || ""}|${l?.peso || ""}`; }
    function monEscTemCritica(dia = monEsc.dia) { return monEsc.dados?.pedidos?.dia === dia; }
    function monEscDaRota(i, dia = monEsc.dia) { const p = monEsc.peso; return p && p.dia === dia && p.chaves[i] === monEscBase(monEscLinhas(dia)[i]) ? p.linhas[i] : null; }
    // O calculado agora; sem ele, o que ficou guardado na linha; por último, o escrito.
    function monEscKgLinha(l, i, dia = monEsc.dia) { return monEscDaRota(i, dia)?.kg ?? (l?.kg && l.kg_de === monEscBase(l) ? Number(l.kg) : monEscPeso(l?.peso)); }
    function monEscReceberPeso(calculo) {
      if (!calculo) { monEsc.peso = null; return; }
      const linhas = monEscLinhas(calculo.dia);
      monEsc.peso = { ...calculo, chaves: calculo.linhas.map((_, i) => monEscBase(linhas[i])) };
      calculo.linhas.forEach((c, i) => { if (!linhas[i]) return; if (c.kg === null) { delete linhas[i].kg; delete linhas[i].kg_de; } else Object.assign(linhas[i], { kg: String(c.kg), kg_de: monEscBase(linhas[i]) }); });
    }
    function monEscRecalcular() {
      clearTimeout(monEsc.timerPeso);
      if (!monEscTemCritica()) return;
      monEsc.timerPeso = setTimeout(async () => {
        const { dia, filial } = monEsc;
        const vez = monVez("escala-peso");
        const enviadas = monEscLinhas(dia);
        try {
          const r = await req(`${monUrl("escala")}/${filial}/${dia}/calcular`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ linhas: enviadas.map(monEscParaEnviar) }) });
          if (vez !== monUi.seq["escala-peso"] || dia !== monEsc.dia || filial !== monEsc.filial || enviadas !== monEscLinhas(dia)) return;
          monEscReceberPeso(r.calculo);
          // Com uma célula aberta, a tela é redesenhada quando ela fechar.
          if (monEsc.editor) renderMonEscDetalhe(); else renderMonEscala();
          const daRota = monEl("monEscRotaDetalhe");
          if (daRota) daRota.innerHTML = monEscResumoDaRota(monEsc.rota, { botoes: false });
        } catch { /* fica o último peso; a próxima mudança calcula de novo */ }
      }, 250);
    }
    function monEscParaEnviar(l) { return Object.fromEntries([...MON_ESC_COLUNAS.map(c => c.campo), "destaque", "kg", "kg_de"].map(campo => [campo, String(l[campo] || "")])); }

    // ---------------------------------------------------------------- carga e gravação
    async function monEscCarregar({ silent = false } = {}) {
      const filial = monEl("monEscFilial").value;
      if (!filial) { monEl("monEscDados").innerHTML = monVazio("Nenhuma operação liberada para o seu usuário."); return; }
      if (!monEsc.dia) monEsc.dia = monEscIso(new Date());
      // A atualização sozinha não pode passar por cima do que a pessoa está escrevendo.
      if (silent && (monEsc.editor || monEsc.sujos.size || monEsc.salvando || document.querySelector("#monEscRota[open], #monEscCadastro[open]"))) return;
      if (!silent) await monEscSalvarAgora();
      const mudouFilial = monEsc.filial !== filial;
      const vez = monVez("escala");
      if (!monEsc.dados || mudouFilial) { monEsc.dados = null; monEl("monEscDados").innerHTML = monCarregando("Abrindo a escala..."); }
      monEsc.filial = filial;
      try {
        const d = await req(`${monUrl("escala")}?${new URLSearchParams({ filial, dia: monEsc.dia })}`);
        if (vez !== monUi.seq.escala || (silent && (monEsc.editor || monEsc.sujos.size))) return;
        monEsc.dados = d;
        monEsc.pode = d.pode_montar;
        monEscReceberPeso(d.calculo);
        monEsc.formas = new Map(d.pessoas.filter(p => p.ativo).flatMap(p => p.tambem.map(f => [f, monEscChave(p.apelido)])));
        if (!silent) { monEsc.desfazer = []; monEsc.refazer = []; monEsc.conflito = ""; monEsc.falha = ""; }
        monEl("monEscErro").innerHTML = "";
        renderMonEscala();
      } catch (error) {
        if (vez === monUi.seq.escala && !(silent && monEsc.dados)) { monEl("monEscDados").innerHTML = ""; monEl("monEscErro").innerHTML = monErro(error.message || "Não foi possível abrir a escala.", "escala"); }
      }
    }

    async function monEscIr(dia) {
      monEscFecharEditor(true);
      await monEscSalvarAgora();
      if (monEsc.falha || monEsc.conflito) return;
      monEsc.dia = dia;
      monEsc.sel = { l: 0, c: 0, l2: 0, c2: 0 };
      monEsc.desfazer = []; monEsc.refazer = [];
      if (monEsc.dados?.semana.includes(dia)) { renderMonEscala(); monEscRecalcular(); } else monEscCarregar();
    }

    // Toda mudança passa por aqui: guarda como estava (para desfazer) e salva sozinha logo depois.
    function monEscMudar(fazer, { fala = "" } = {}) {
      if (!monEsc.pode || !monEsc.dados) return;
      const dia = monEsc.dia;
      monEsc.desfazer.push(JSON.stringify(monEscLinhas()));
      if (monEsc.desfazer.length > 100) monEsc.desfazer.shift();
      monEsc.refazer = [];
      const linhas = monEscLinhas().map(l => ({ ...l }));
      fazer(linhas);
      monEscTrocar(dia, linhas);
      if (fala) monEl("monEscFala").textContent = fala;
    }
    function monEscTrocar(dia, linhas) {
      while (linhas.length && monEscVazia(linhas[linhas.length - 1])) linhas.pop();
      for (let i = 0; i < linhas.length; i += 1) linhas[i] = linhas[i] || {};
      monEsc.dados.dias[dia] = { ...(monEsc.dados.dias[dia] || { versao: 0 }), linhas };
      monEsc.sujos.add(dia);
      clearTimeout(monEsc.timer);
      monEsc.timer = setTimeout(monEscSalvarAgora, 900);
      renderMonEscala();
      monEscRecalcular();
    }
    function monEscVoltar(de, para, texto) {
      if (!monEsc.pode || !monEsc[de].length) return;
      monEsc[para].push(JSON.stringify(monEscLinhas()));
      monEscTrocar(monEsc.dia, JSON.parse(monEsc[de].pop()));
      monEl("monEscFala").textContent = texto;
    }

    async function monEscSalvarAgora() {
      clearTimeout(monEsc.timer);
      if (monEsc.salvando) await monEsc.salvando;
      if (!monEsc.sujos.size || monEsc.conflito) return;
      monEsc.salvando = (async () => {
        for (const dia of Array.from(monEsc.sujos)) {
          const d = monEsc.dados.dias[dia];
          monEsc.sujos.delete(dia);
          try {
            const r = await req(`${monUrl("escala")}/${monEsc.filial}/${dia}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ linhas: d.linhas.map(monEscParaEnviar), versao: d.versao }) });
            Object.assign(monEsc.dados.dias[dia], { versao: r.versao, por: r.por, em: r.em });
            monEsc.falha = "";
          } catch (error) {
            monEsc.sujos.add(dia);
            if (/enquanto você editava/.test(error.message || "")) monEsc.conflito = dia; else monEsc.falha = error.message || "Não consegui salvar.";
          }
        }
      })();
      renderMonEscSituacao();
      await monEsc.salvando;
      monEsc.salvando = null;
      renderMonEscSituacao();
      // Escreveram mais enquanto salvava: salva de novo.
      if (monEsc.sujos.size && !monEsc.conflito && !monEsc.falha) { clearTimeout(monEsc.timer); monEsc.timer = setTimeout(monEscSalvarAgora, 300); }
    }

    async function monEscResolver(qual) {
      const dia = monEsc.conflito;
      const minhas = monEscLinhas(dia);
      monEsc.conflito = "";
      monEsc.sujos.clear();
      await monEscCarregar();
      if (qual !== "minha" || !monEsc.dados) return;
      monEsc.dia = dia;
      monEsc.desfazer.push(JSON.stringify(monEscLinhas(dia)));
      monEscTrocar(dia, minhas);
    }

    // ---------------------------------------------------------------- quem está livre
    function monEscCalcular(dia) {
      const d = monEsc.dados;
      const linhas = monEscLinhas(dia);
      const fora = new Map();
      const carrosFora = new Map();
      monEscLinhas(monEscSoma(dia, -1)).forEach(l => {
        if (!monEscDorme(l.pernoite)) return;
        const onde = [l.rota, l.placa].filter(Boolean).join(", ");
        if (monEscPlaca(l.placa)) carrosFora.set(monEscPlaca(l.placa), l.rota || "sem rota");
        MON_ESC_COLUNAS.filter(c => c.tipo === "pessoa").forEach(c => monEscNomes(l[c.campo]).forEach(n => fora.set(n, onde)));
      });
      const usos = new Map();
      const usosCarro = new Map();
      const juntar = (mapa, chave, lugar) => mapa.set(chave, [...(mapa.get(chave) || []), lugar]);
      linhas.forEach((l, i) => {
        if (monEscPlaca(l.placa)) juntar(usosCarro, monEscPlaca(l.placa), { l: i, c: 0 });
        MON_ESC_COLUNAS.forEach((c, j) => { if (c.tipo === "pessoa") monEscNomes(l[c.campo]).forEach(n => juntar(usos, n, { l: i, c: j })); });
      });
      const ausentes = new Map(d.ausencias.filter(a => a.de <= dia && a.ate >= dia).map(a => [a.pessoa, a]));
      const ativos = d.pessoas.filter(p => p.ativo);
      const pessoas = new Map(ativos.map(p => [monEscChave(p.apelido), p]));
      const carros = new Map(d.carros.filter(c => c.ativo).map(c => [c.placa, c]));
      const estado = p => {
        const n = monEscChave(p.apelido);
        if (usos.has(n)) return "escalado";
        if (fora.has(n)) return "fora";
        return ausentes.has(p.id) ? "ausente" : "livre";
      };
      const outros = d.outros_carros[dia] || {};
      const estadoCarro = c => usosCarro.has(c.placa) ? "escalado" : carrosFora.has(c.placa) ? "fora" : outros[c.placa] ? "outra" : "livre";

      const avisos = [];
      const avisar = (l, c, texto, tom = "erro") => avisos.push({ l, c, texto, tom });
      const linhasDe = lugares => lugares.map(x => x.l + 1).filter((n, i, t) => t.indexOf(n) === i).join(" e ");
      usos.forEach((lugares, n) => {
        const nome = pessoas.get(n)?.apelido || n;
        const ausente = ausentes.get(pessoas.get(n)?.id);
        lugares.forEach(({ l, c }, i) => {
          if (fora.has(n)) avisar(l, c, `${nome} dormiu fora na véspera (${fora.get(n)}).`);
          else if (ausente) avisar(l, c, `${nome}: ${MON_ESC_AUSENCIAS[ausente.tipo].toLowerCase()} até ${monEscCurta(ausente.ate)}.`);
          if (lugares.length > 1 && i) avisar(l, c, `${nome} está mais de uma vez (linhas ${linhasDe(lugares)}).`);
        });
      });
      linhas.forEach((l, i) => MON_ESC_COLUNAS.forEach((c, j) => {
        if (c.tipo === "pessoa" && l.rota) monEscNomes(l[c.campo]).forEach(n => {
          const p = pessoas.get(n);
          if (p?.funcao === "PUXADA") avisar(i, j, `${p.apelido} só puxa o carro, não entra em rota.`);
          const quemPuxa = p && ativos.find(x => x.funcao === "PUXADA" && x.puxa === p.id);
          if (quemPuxa && ausentes.has(quemPuxa.id)) avisar(i, j, `${quemPuxa.apelido}, que puxa o carro para ${p.apelido}, está ausente (${MON_ESC_AUSENCIAS[ausentes.get(quemPuxa.id).tipo].toLowerCase()}): o carro não chega.`);
          if (p?.funcao !== "PUXADA" && p && !monEscPodeIr(p, l.rota)) avisar(i, j, `${p.apelido} só faz ${p.so_rotas}.`);
        });
      }));
      // Quem dorme fora hoje não faz a rota que costuma ser dele amanhã.
      linhas.forEach((l, i) => {
        if (!monEscDorme(l.pernoite)) return;
        MON_ESC_COLUNAS.forEach((c, j) => { if (c.tipo === "pessoa") monEscNomes(l[c.campo]).forEach(n => { const p = pessoas.get(n); const certa = p && monEscCertaAmanha(p.id, dia); if (certa) avisar(i, j, `${p.apelido} costuma fazer ${certa.rota} no dia seguinte, ${monEscNomeDia(monEscSoma(dia, 1))} (${certa.vezes} de ${certa.de}): dormindo fora, não vai.`, "atencao"); }); });
      });
      usosCarro.forEach((lugares, placa) => lugares.forEach(({ l }, i) => {
        if (carrosFora.has(placa)) avisar(l, 0, `${placa} dormiu fora na véspera (${carrosFora.get(placa)}).`);
        if (outros[placa]) avisar(l, 0, `${placa} está na escala de ${outros[placa]} neste dia.`);
        if (lugares.length > 1 && i) avisar(l, 0, `${placa} está mais de uma vez (linhas ${linhasDe(lugares)}).`, "atencao");
      }));
      let peso = 0;
      let vagas = 0;
      let semMotorista = 0;
      linhas.forEach((l, i) => {
        const daRota = monEscDaRota(i, dia);
        daRota?.avisos.forEach(texto => avisar(i, 1, texto, "atencao"));
        if (daRota?.segurar || /^SEGURAR\b/.test(l.rota || "")) return;
        const kg = monEscKgLinha(l, i, dia);
        if (kg) peso += kg;
        const limite = carros.get(monEscPlaca(l.placa))?.peso_limite;
        if (kg && limite && kg > limite) avisar(i, 3, `${l.placa} leva até ${monEscKg(limite)}; estão ${monEscKg(kg)}.`, "atencao");
        if (l.placa && !l.motorista) semMotorista += 1;
        vagas += MON_ESC_COLUNAS.filter(c => c.tipo === "pessoa" && String(l[c.campo] || "").trim() === "*").length;
      });
      avisos.sort((a, b) => a.l - b.l || a.c - b.c);
      const porCelula = new Map();
      avisos.forEach(a => juntar(porCelula, `${a.l}:${a.c}`, a));

      // Folga é de quem não foi escalado, não estava voltando e não estava de férias, em dia que teve escala.
      const anteriores = Object.keys(d.dias).filter(iso => iso < dia && iso >= monEscSoma(dia, -4) && monEscComGente(iso)).sort();
      return { linhas, fora, carrosFora, usos, pessoas, carros, ausentes, estado, estadoCarro, outros, avisos, porCelula, peso, vagas, semMotorista, ativos, ultimo: anteriores[anteriores.length - 1] || "" };
    }
    // Quem sai de outra cidade só faz as rotas de lá: basta uma delas aparecer na rota.
    function monEscPodeIr(p, rota) {
      const comuns = ["SANTA", "SANTO", "SAO", "NOVA", "FREI", "JOSE", "JOAO", "DO", "DA", "DE", "DOS", "DAS"];
      const escrito = monEscChave(rota).split(" ");
      if (!p.so_rotas || !escrito.some(t => /^[A-Z]{4,}$/.test(t))) return true;
      return p.so_rotas.split("/").some(cidade => monEscChave(cidade).split(" ").some(t => !comuns.includes(t) && t.length > 3 && escrito.includes(t)));
    }
    function monEscCertaAmanha(pessoa, dia) { return monEsc.dados.certas?.[monEscSoma(dia, 1)]?.[pessoa]; }
    // Dia que só tem os carros ainda não diz quem folgou.
    function monEscComGente(iso) { return monEscLinhas(iso).some(l => MON_ESC_COLUNAS.some(c => c.tipo === "pessoa" && monEscNomes(l[c.campo]).length)); }
    function monEscFolgou(p, dia, calc) { return Boolean(dia) && (calc[dia] ||= monEscCalcular(dia)).estado(p) === "livre"; }

    // ---------------------------------------------------------------- desenho
    function renderMonEscala() {
      const d = monEsc.dados;
      if (!d) return;
      const calc = {};
      const hoje = monEscIso(new Date());
      const k = calc[monEsc.dia] = monEscCalcular(monEsc.dia);
      monEsc.calc = calc;
      monEl("monEscExcel").href = `${monUrl("escala/escala.xlsx")}?${new URLSearchParams({ filial: monEsc.filial, dia: monEsc.dia })}`;
      const dias = monEl("monEscDias");
      const focoDia = document.activeElement?.dataset?.escDia;
      dias.innerHTML = d.semana.filter((iso, i) => i < 6 || monEscLinhas(iso).length || iso === monEsc.dia).map(iso => {
        const rotas = monEscLinhas(iso).filter(l => !monEscVazia(l)).length;
        return `<button type="button" data-esc-dia="${iso}" ${iso === monEsc.dia && monEsc.modo === "dia" ? 'aria-current="date"' : ""}><b>${monEscMaiuscula(monEscNomeDia(iso))}${iso === hoje ? " (hoje)" : ""}</b><span>${monEscCurta(iso)}, ${rotas ? monPlural(rotas, "rota", "rotas") : "vazia"}</span></button>`;
      }).join("") + `<button type="button" data-esc-modo ${monEsc.modo === "semana" ? 'aria-current="true"' : ""}><b>Semana</b><span>folgas de cada um</span></button>`;
      // Só no celular a faixa de dias desliza: o dia aberto fica à vista.
      const aberto = dias.querySelector("[aria-current]");
      if (aberto && dias.scrollWidth > dias.clientWidth) dias.scrollLeft = aberto.offsetLeft - dias.offsetLeft - (dias.clientWidth - aberto.offsetWidth) / 2;
      if (focoDia) dias.querySelector(`[data-esc-dia="${focoDia}"]`)?.focus();

      const alvo = monEl("monEscDados");
      const naGrade = alvo.querySelector(".mon-esc-grade")?.contains(document.activeElement);
      const rolar = alvo.querySelector(".mon-esc-rol");
      const posicao = rolar ? [rolar.scrollLeft, rolar.scrollTop] : null;
      const devolverFoco = naGrade ? null : monGuardarFoco(alvo);
      if (monEsc.modo === "semana") alvo.innerHTML = renderMonEscSemana(calc);
      else {
        const celular = MON_ESC_CELULAR.matches;
        alvo.innerHTML = `<div id="monEscTopo"></div><div class="mon-esc-corpo"><div class="mon-esc-principal">${celular ? renderMonEscCards(k) : renderMonEscGrade(k)}</div>${renderMonEscLivres(k, calc)}</div>`;
        renderMonEscTopo(k);
      }
      const novo = alvo.querySelector(".mon-esc-rol");
      if (novo && posicao) [novo.scrollLeft, novo.scrollTop] = posicao;
      if (naGrade) monEscFocar(); else devolverFoco?.();
    }

    function renderMonEscTopo(k) {
      const pernoites = k.linhas.filter(l => monEscDorme(l.pernoite)).length;
      const pedidos = monEsc.dados.pedidos?.dia === monEsc.dia ? monEsc.dados.pedidos.cidades.reduce((t, c) => t + c.peso, 0) : 0;
      const numeros = [`<b>${k.linhas.filter(l => l.placa).length}</b> carros`, `<b>${monEscKg(k.peso)}</b>${pedidos ? ` na escala, ${monEscKg(pedidos)} na crítica` : ""}`, monEsc.peso?.dia === monEsc.dia && monEsc.peso.segurado_kg ? `<b>${monEscKg(monEsc.peso.segurado_kg)}</b> segurados` : "", `<b>${pernoites}</b> ${pernoites === 1 ? "pernoite" : "pernoites"}`, k.semMotorista ? `<b>${k.semMotorista}</b> sem motorista` : "", k.vagas ? `<b>${k.vagas}</b> ${k.vagas === 1 ? "vaga em aberto" : "vagas em aberto"} (*)` : ""].filter(Boolean);
      const erros = k.avisos.filter(a => a.tom === "erro").length;
      monEl("monEscTopo").innerHTML = `<div class="mon-esc-resumo"><p>${numeros.map(n => `<span>${n}</span>`).join("")}</p><p class="mon-esc-situacao" id="monEscSituacao" role="status"></p></div>
        <div id="monEscConflito"></div>
        ${k.avisos.length ? `<details class="mon-esc-avisos" data-tom="${erros ? "erro" : "atencao"}" ${monEsc.avisosAbertos ? "open" : ""}><summary><i class="bi bi-exclamation-triangle-fill" aria-hidden="true"></i>${monPlural(k.avisos.length, "ponto para conferir", "pontos para conferir")}</summary><ul>${k.avisos.map(a => `<li><button type="button" data-esc-ir="${a.l}:${a.c}">${escapeHtml(a.texto)}</button></li>`).join("")}</ul></details>` : ""}`;
      renderMonEscSituacao();
    }

    function renderMonEscSituacao() {
      const alvo = monEl("monEscSituacao");
      if (!alvo) return;
      const d = monEsc.dados?.dias[monEsc.dia];
      const conflito = monEl("monEscConflito");
      const html = monEsc.conflito ? `<div class="alert alert-danger" role="alert"><b>Outra pessoa mudou esta escala enquanto você editava.</b> O que você escreveu ainda não foi salvo.<div class="mt-2"><button class="btn btn-danger btn-sm me-2" type="button" data-esc-resolver="minha">Ficar com a minha</button><button class="btn btn-outline-danger btn-sm" type="button" data-esc-resolver="outra">Ver a da outra pessoa</button></div></div>`
        : monEsc.falha ? `<div class="alert alert-danger" role="alert">${escapeHtml(monEsc.falha)} O que você escreveu continua na tela. <button class="btn btn-outline-danger btn-sm ms-2" type="button" data-esc-salvar>Salvar de novo</button></div>` : "";
      if (conflito.innerHTML !== html) conflito.innerHTML = html;
      const texto = monEsc.conflito || monEsc.falha ? "Não salvo" : monEsc.salvando || monEsc.sujos.size ? "Salvando..." : d?.em ? `Salvo ${monQuando(d.em)}${d.por ? ` por ${d.por}` : ""}` : monEsc.pode ? "Salva sozinha enquanto você escreve" : "";
      if (alvo.textContent !== texto) alvo.textContent = texto;
    }

    function monEscTexto(coluna, valor, kgDaLinha = null) {
      if (coluna.tipo === "peso" && kgDaLinha !== null) return Math.round(kgDaLinha).toLocaleString("pt-BR");
      if (coluna.tipo === "peso") { const kg = monEscPeso(valor); return kg === null ? valor : Math.round(kg).toLocaleString("pt-BR"); }
      return coluna.tipo === "pernoite" ? String(valor).toUpperCase() : valor;
    }

    function renderMonEscGrade(k) {
      const total = monEsc.pode ? Math.max(MON_ESC_MINIMO, k.linhas.length + 3) : k.linhas.length;
      const { sel } = monEsc;
      sel.l = Math.min(sel.l, Math.max(total - 1, 0)); sel.l2 = Math.min(sel.l2, Math.max(total - 1, 0));
      if (!total) return monVazio("Ainda não há escala para este dia.");
      const celula = (i, j) => {
        const c = MON_ESC_COLUNAS[j];
        const l = k.linhas[i];
        const kg = c.tipo === "peso" && l ? monEscKgLinha(l, i) : null;
        const valor = l?.[c.campo] || (kg === null ? "" : String(kg));
        // O escrito é o limite; o número grande é o que de fato vai no carro.
        const limite = kg !== null && l.peso && monEscPeso(l.peso) && Math.abs(monEscPeso(l.peso) - kg) > 0.02 * monEscPeso(l.peso) ? monEscPeso(l.peso) : null;
        const avisos = k.porCelula.get(`${i}:${j}`);
        const desconhecido = valor && ((c.tipo === "pessoa" && valor.trim() !== "*" && monEscNomes(valor).some(n => !k.pessoas.has(n))) || (c.tipo === "carro" && !k.carros.has(monEscPlaca(valor))));
        const classes = [`is-${c.tipo}`, avisos ? `is-${avisos.some(a => a.tom === "erro") ? "erro" : "atencao"}` : "", desconhecido ? "is-avulso" : "", c.tipo === "pernoite" && valor ? (monEscDorme(valor) ? "is-dorme" : "is-volta") : "", c.tipo === "rota" && k.linhas[i]?.destaque ? "is-destaque" : "", valor ? "tem" : "", valor.trim() === "*" ? "is-vaga" : ""].filter(Boolean).join(" ");
        const nota = avisos ? avisos.map(a => a.texto).join(" ") : desconhecido ? "Não está na equipe ou nos carros desta operação." : "";
        return `<td role="gridcell" class="${classes}" data-l="${i}" data-c="${j}" tabindex="${i === sel.l && j === sel.c ? 0 : -1}" ${nota ? `title="${escapeHtml(nota)}"` : ""}>${escapeHtml(monEscTexto(c, valor, kg)).replaceAll("/", "/<wbr>")}${limite ? `<small>até ${Math.round(limite).toLocaleString("pt-BR")}</small>` : ""}${nota ? `<span class="visually-hidden"> (${escapeHtml(nota)})</span>` : ""}</td>`;
      };
      const linha = (_, i) => `<tr role="row"${/^SEGURAR\b/.test(k.linhas[i]?.rota || "") ? ' class="is-segurar"' : ""}><th scope="row" data-esc-linha="${i}">${i + 1}</th>${MON_ESC_COLUNAS.map((c, j) => celula(i, j)).join("")}</tr>`;
      const botao = (acao, icone, texto, ligado = true) => `<button class="btn btn-outline-secondary btn-sm" type="button" data-esc-acao="${acao}" ${ligado ? "" : "disabled"}><i class="bi ${icone} me-1" aria-hidden="true"></i>${texto}</button>`;
      const soIcone = (acao, icone, texto, ligado) => `<button class="btn btn-outline-secondary btn-sm" type="button" data-esc-acao="${acao}" ${ligado ? "" : "disabled"} title="${texto}" aria-label="${texto}"><i class="bi ${icone}" aria-hidden="true"></i></button>`;
      const barra = monEsc.pode ? `<div class="mon-esc-barra" role="group" aria-label="Ferramentas da grade"><button class="btn btn-primary btn-sm" type="button" data-esc-sugerir><i class="bi bi-magic me-1" aria-hidden="true"></i>Sugerir escala</button>${soIcone("desfazer", "bi-arrow-counterclockwise", "Desfazer", monEsc.desfazer.length)}${soIcone("refazer", "bi-arrow-clockwise", "Refazer", monEsc.refazer.length)}${botao("inserir", "bi-plus-lg", "Inserir linha")}${botao("excluir", "bi-trash", "Excluir linha")}${botao("destacar", "bi-type", "Rota em vermelho")}${botao("semana", "bi-files", "Copiar semana passada")}${botao("ontem", "bi-files", "Copiar dia anterior")}</div>` : "";
      return `${barra}<div class="mon-esc-detalhe" id="monEscDetalhe">${monEscResumoDaRota(sel.l)}</div><div class="mon-esc-rol"><table class="mon-esc-grade" role="grid" aria-label="Escala de ${escapeHtml(monEscNomeDia(monEsc.dia))}" ${monEsc.pode ? "" : 'aria-readonly="true"'}>
        <colgroup><col class="c-n">${MON_ESC_COLUNAS.map(c => `<col class="c-${c.campo}">`).join("")}</colgroup>
        <thead><tr role="row"><th class="mon-esc-dia-titulo" colspan="${MON_ESC_COLUNAS.length + 1}">${escapeHtml(monEscNomeDia(monEsc.dia))} ${monEscCurta(monEsc.dia)}</th></tr><tr role="row"><th scope="col"><span class="visually-hidden">Linha</span></th>${MON_ESC_COLUNAS.map(c => `<th scope="col">${c.titulo || c.nome}</th>`).join("")}</tr></thead><tbody>${Array.from({ length: total }, linha).join("")}</tbody></table></div>
        ${monEsc.pode ? '<p class="mon-esc-dica">Funciona como no Excel: setas, Tab, Ctrl+C e Ctrl+V (pode colar direto da planilha). Use * para vaga que o diarista vai cobrir.</p>'
        : ""}${monEsc.pode ? '<p class="mon-esc-dica"><b>Rota:</b> SOLEDADE é a cidade toda. SOLEDADE MAIORES são os maiores clientes até o limite do peso. CATINGUEIRA + 16900 junta um cliente. PRINCESA - 13092 14439 são só esses. SEGURAR 13092 tira da conta. <b>Peso:</b> em branco, sai da crítica; escrito, é o limite do carro.</p>' : ""}`;
    }

    // O que a rota escolhida leva: aparece em cima da grade e dentro da rota, no celular.
    function monEscResumoDaRota(i, { botoes = true } = {}) {
      const l = monEscLinhas()[i];
      if (!l?.rota) return monEscTemCritica() ? '<span class="mon-esc-apagado">Escolha uma linha para ver os clientes e o peso da rota.</span>' : `<span class="mon-esc-apagado">${monEsc.dados.pedidos ? `A crítica atual é de ${monEscNomeDia(monEsc.dados.pedidos.dia)} ${monEscCurta(monEsc.dados.pedidos.dia)}. Neste dia vale o peso escrito.` : "Sem crítica desta operação: vale o peso escrito."}</span>`;
      const c = monEscDaRota(i);
      if (!c) return `<b>${escapeHtml(l.rota)}</b>${monEscTemCritica() ? '<span class="mon-esc-apagado">Calculando...</span>' : ""}`;
      const kg = monEscKgLinha(l, i);
      const deFora = c.clientes.filter(x => x.de_fora).map(x => `<span><b>${escapeHtml(x.nb)}</b> ${escapeHtml(x.nome)} é de ${escapeHtml(x.cidade)}, ${monEscKg(x.kg)}</span>`);
      const cidades = c.cidades.length > 1 ? `<span>${c.cidades.map(x => `${escapeHtml(x.cidade)} ${monEscKg(x.kg)}`).join(", ")}</span>` : "";
      return `<b>${escapeHtml(l.rota)}</b><span>${c.clientes.length ? `${monPlural(c.clientes.length, "cliente", "clientes")}, ` : ""}${kg === null ? "sem peso" : monEscKg(kg)}${c.segurar ? " fora das rotas" : c.limite ? ` de ${monEscKg(c.limite)}` : ""}</span>${cidades}${deFora.join("")}${c.avisos.map(a => `<span class="mon-esc-detalhe-aviso"><i class="bi bi-exclamation-triangle-fill me-1" aria-hidden="true"></i>${escapeHtml(a)}</span>`).join("")}
        ${botoes && c.clientes.length ? `<button class="btn btn-link btn-sm" type="button" data-esc-clientes="${i}">Ver clientes</button>` : ""}${botoes && c.ensinar && monEsc.pode ? `<button class="btn btn-link btn-sm" type="button" data-esc-ensinar="${escapeHtml(c.ensinar)}">Ensinar ${escapeHtml(c.ensinar)}</button>` : ""}`;
    }
    function renderMonEscDetalhe() {
      const alvo = monEl("monEscDetalhe");
      if (!alvo || alvo.contains(document.activeElement)) return;
      const html = monEscResumoDaRota(monEsc.sel.l);
      if (alvo.dataset.html !== html) { alvo.innerHTML = html; alvo.dataset.html = html; }
    }
    function monEscAbrirClientes(titulo, clientes) {
      monEl("monEscClientesTitulo").textContent = titulo;
      monEl("monEscClientesCorpo").innerHTML = `<div class="mon-esc-rol" tabindex="0" role="region" aria-label="Clientes"><table class="mon-esc-cad-tabela mon-esc-clientes"><thead><tr><th scope="col">NB</th><th scope="col">Cliente</th><th scope="col">Cidade</th><th scope="col" class="mon-n">Peso</th></tr></thead><tbody>${clientes.map(c => `<tr><td>${escapeHtml(c.nb)}</td><td>${escapeHtml(c.nome)}</td><td>${escapeHtml(c.cidade)}${c.de_fora ? ` ${clientesTag("Outra cidade", "info")}` : ""}</td><td class="mon-n">${monEscKg(c.kg)}</td></tr>`).join("")}</tbody></table></div>`;
      monEl("monEscClientes").showModal();
    }
    function monEscAbrirEnsinar(nome) {
      monEl("monEscClientesTitulo").textContent = "Nomes de rota";
      const ja = Object.entries(monEsc.dados.apelidos);
      monEl("monEscClientesCorpo").innerHTML = `<form id="monEscEnsinar" class="mon-esc-ensinar"><div><label class="form-label fw-semibold mb-1" for="monEscApelido">Nome que vocês usam</label><input class="form-control" id="monEscApelido" value="${escapeHtml(nome)}" maxlength="60" required></div><div><label class="form-label fw-semibold mb-1" for="monEscApelidoCidades">Cidades desta rota</label><input class="form-control" id="monEscApelidoCidades" placeholder="CUBATI/SOSSEGO" maxlength="200" required></div><button class="btn btn-primary" type="submit">Guardar</button><p class="mon-esc-aus-erro" id="monEscEnsinarErro" role="alert"></p></form>
        ${ja.length ? `<ul class="mon-esc-aus-lista">${ja.map(([n, c]) => `<li><span><b>${escapeHtml(n)}</b> ${escapeHtml(c)}</span><button class="btn btn-outline-secondary btn-sm" type="button" data-esc-esquecer="${escapeHtml(n)}" aria-label="Esquecer ${escapeHtml(n)}">Esquecer</button></li>`).join("")}</ul>` : ""}`;
      const dialogo = monEl("monEscClientes");
      if (!dialogo.open) dialogo.showModal();
      monEl("monEscApelidoCidades").focus();
    }
    async function monEscGuardarApelido(nome, cidades) {
      try {
        await monEscSalvarAgora();
        await req(`${monUrl("escala")}/${monEsc.filial}/apelidos`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ nome, cidades }) });
        await monEscCarregar();
        if (cidades) { monEl("monEscClientes").close(); monRecado(`${nome} guardado. O peso já foi recalculado.`); } else monEscAbrirEnsinar("");
      } catch (error) { monEl("monEscEnsinarErro").textContent = error.message || "Não consegui guardar."; }
    }

    // No celular cada rota é um card; tocar abre a rota para mudar.
    function renderMonEscCards(k) {
      const card = (l, i) => {
        if (monEscVazia(l)) return "";
        const avisos = k.avisos.filter(a => a.l === i);
        const equipe = [l.motorista && `<b>${escapeHtml(l.motorista)}</b>`, ...[l.ajudante1, l.ajudante2].filter(Boolean).map(escapeHtml), l.moto && `moto: ${escapeHtml(l.moto)}`].filter(Boolean).join(", ");
        const miolo = `<span class="mon-esc-card-topo"><b${l.destaque ? ' class="is-destaque"' : ""}>${escapeHtml(l.rota || "Sem rota").replaceAll("/", "/<wbr>")}</b>${monEscDorme(l.pernoite) ? clientesTag("Pernoite", "info", "bi-moon-stars") : ""}</span>
          <span>${[l.placa && escapeHtml(l.placa), monEscKgLinha(l, i) === null ? escapeHtml(l.peso || "") : monEscKg(monEscKgLinha(l, i)), monEscDaRota(i)?.clientes.length && monPlural(monEscDaRota(i).clientes.length, "cliente", "clientes")].filter(Boolean).join(", ")}</span><span>${equipe || "Sem equipe"}</span>
          ${avisos.map(a => `<span class="mon-esc-card-aviso" data-tom="${a.tom}"><i class="bi bi-exclamation-triangle-fill" aria-hidden="true"></i>${escapeHtml(a.texto)}</span>`).join("")}`;
        return `<li>${monEsc.pode ? `<button type="button" data-esc-abrir="${i}" aria-haspopup="dialog">${miolo}</button>` : `<div>${miolo}</div>`}</li>`;
      };
      const cards = k.linhas.map(card).join("");
      return `${cards ? `<ul class="mon-esc-cards">${cards}</ul>` : monVazio("Ainda não há escala para este dia.")}
        ${monEsc.pode ? `<div class="mon-esc-card-acoes"><button class="btn btn-outline-secondary mon-esc-larga" type="button" data-esc-sugerir><i class="bi bi-magic me-1" aria-hidden="true"></i>Sugerir escala</button><button class="btn btn-primary" type="button" data-esc-abrir="${k.linhas.length}"><i class="bi bi-plus-lg me-1" aria-hidden="true"></i>Nova rota</button>${k.linhas.length ? `<button class="btn btn-outline-secondary" type="button" data-esc-acao="desfazer" ${monEsc.desfazer.length ? "" : "disabled"}>Desfazer</button>` : '<button class="btn btn-outline-secondary" type="button" data-esc-acao="semana">Copiar da semana passada</button>'}</div>` : ""}`;
    }

    function renderMonEscLivres(k, calc) {
      const dePessoas = funcao => k.ativos.filter(p => p.funcao === funcao && k.estado(p) === "livre");
      const folgou = p => monEscFolgou(p, k.ultimo, calc);
      const chip = (tipo, valor, extra = "", nota = "") => monEsc.pode
        ? `<button type="button" class="mon-esc-chip" draggable="true" data-esc-por="${tipo}" data-valor="${escapeHtml(valor)}" ${nota ? `title="${escapeHtml(nota)}"` : ""}>${escapeHtml(valor)}${extra}</button>`
        : `<span class="mon-esc-chip">${escapeHtml(valor)}${extra}</span>`;
      const bloco = (titulo, quantos, miolo, vazio) => `<section><h4>${titulo} <span>${quantos}</span></h4>${quantos ? miolo : `<p>${vazio}</p>`}</section>`;
      // Quem folgou no último dia vem primeiro: é a vez dele de rodar.
      const gente = (titulo, lista, tipo) => {
        const partes = [["Vieram de folga", lista.filter(folgou)], ["Rodaram", lista.filter(p => !folgou(p))]].filter(([, l]) => l.length);
        return bloco(titulo, lista.length, partes.map(([nome, l]) => `${k.ultimo ? `<p>${nome} ${nome !== "Rodaram" ? "de" : /^(sáb|dom)/.test(monEscNomeDia(k.ultimo)) ? "no" : "na"} ${monEscNomeDia(k.ultimo)}</p>` : ""}<div>${l.map(p => chip(tipo, p.apelido, "", p.nome)).join("")}</div>`).join(""), "Todos escalados.");
      };
      const motoristas = dePessoas("MOTORISTA");
      const ajudantes = dePessoas("AJUDANTE");
      // Quem puxa, com o carro e a rota do motorista dele quando já estão na escala.
      const puxada = dePessoas("PUXADA").map(p => {
        const para = k.ativos.find(x => x.id === p.puxa);
        const uso = para && k.usos.get(monEscChave(para.apelido))?.[0];
        const l = uso && k.linhas[uso.l];
        return `<li><b>${escapeHtml(p.apelido)}</b>${para ? ` leva ${l?.placa ? escapeHtml(l.placa) : "o carro"} para ${escapeHtml(para.apelido)}${l?.rota ? `, ${escapeHtml(l.rota)}` : ""}` : ""}</li>`;
      });
      const carros = Array.from(k.carros.values()).filter(c => k.estadoCarro(c) === "livre");
      const fora = [...k.ativos.filter(p => k.estado(p) === "fora").map(p => [p.apelido, k.fora.get(monEscChave(p.apelido))]), ...Array.from(k.carros.values()).filter(c => k.estadoCarro(c) === "fora").map(c => [c.placa, k.carrosFora.get(c.placa)])];
      const ausentes = k.ativos.filter(p => k.estado(p) === "ausente").map(p => { const a = k.ausentes.get(p.id); return [p.apelido, `${MON_ESC_AUSENCIAS[a.tipo]} até ${monEscCurta(a.ate)}`]; });
      const nomes = lista => lista.map(([nome, nota]) => `<span title="${escapeHtml(nota || "")}">${escapeHtml(nome)}<span class="visually-hidden"> (${escapeHtml(nota || "")})</span></span>`).join(", ");
      const falta = monEsc.peso?.dia === monEsc.dia ? monEsc.peso.sem_rota : [];
      const semRota = falta.length ? `<section class="mon-esc-falta"><h4>Sem rota <span>${monEscKg(falta.reduce((t, c) => t + c.kg, 0))}</span></h4><div>${falta.map(c => chip("rota", c.cidade, ` <small>${monEscKg(c.kg)}</small>`)).join("")}</div><button class="btn btn-link btn-sm p-0" type="button" data-esc-clientes="falta">Ver clientes</button></section>` : "";
      const livres = `${semRota}${!k.ativos.length ? '<p class="mon-esc-vazio">A equipe desta operação ainda não está no cadastro. Inclua em Equipe e carros.</p>' : ""}
        ${fora.length ? `<section class="mon-esc-fora"><h4><i class="bi bi-moon-stars" aria-hidden="true"></i>Dormiram fora <span>${fora.length}</span></h4><p>${nomes(fora)}</p></section>` : ""}
        ${ausentes.length ? `<section class="mon-esc-fora"><h4>Ausentes <span>${ausentes.length}</span></h4><p>${nomes(ausentes)}</p></section>` : ""}
        ${gente("Motoristas", motoristas, "motorista")}${gente("Ajudantes", ajudantes, "ajudante")}${puxada.length ? `<section class="mon-esc-fora"><h4>Puxada <span>${puxada.length}</span></h4><ul class="mon-esc-puxada">${puxada.join("")}</ul></section>` : ""}
        ${bloco("Carros", carros.length, `<div>${carros.map(c => chip("carro", c.placa, c.peso_limite ? ` <small>${Math.round(c.peso_limite).toLocaleString("pt-BR")} kg</small>` : "")).join("")}</div>`, k.carros.size ? "Todos escalados." : "Nenhum carro cadastrado. Inclua em Equipe e carros.")}`;
      const conta = `${motoristas.length} mot., ${ajudantes.length} ajud., ${monPlural(carros.length, "carro", "carros")}`;
      return MON_ESC_CELULAR.matches
        ? `<details class="mon-esc-livres" ${monEsc.livresAbertos ? "open" : ""}><summary>Disponíveis <span>${conta}</span></summary>${livres}</details>`
        : `<aside class="mon-esc-livres" aria-label="Disponíveis" ${monEsc.pode ? "" : 'tabindex="0"'}><h3>Disponíveis</h3>${monEsc.pode ? "<p>Clique para pôr na próxima vaga, ou arraste até a rota.</p>" : ""}${livres}</aside>`;
    }

    function renderMonEscSemana(calc) {
      const d = monEsc.dados;
      const dias = d.semana.filter(monEscComGente);
      if (!dias.length) return monVazio("Nenhum dia desta semana tem gente escalada ainda.");
      const de = iso => (calc[iso] ||= monEscCalcular(iso));
      const celula = (p, iso) => {
        const k = de(iso);
        const estado = k.estado(p);
        if (estado === "escalado") {
          const l = k.linhas[k.usos.get(monEscChave(p.apelido))[0].l];
          return { html: `${escapeHtml(l.rota || l.placa || "Escalado")}${monEscDorme(l.pernoite) ? ' <i class="bi bi-moon-stars" aria-hidden="true"></i><span class="visually-hidden"> (pernoite)</span>' : ""}`, classe: "" };
        }
        if (estado === "fora") return { html: "Voltando do pernoite", classe: "is-fora" };
        if (estado === "ausente") { const a = k.ausentes.get(p.id); return { html: MON_ESC_AUSENCIAS[a.tipo], classe: "is-fora", folga: a.tipo === "folga" }; }
        return { html: "Folga", classe: "is-folga", folga: true };
      };
      const linha = p => {
        const celulas = dias.map(iso => celula(p, iso));
        return `<tr><th scope="row">${escapeHtml(p.apelido)}</th>${celulas.map(c => `<td class="${c.classe}">${c.html}</td>`).join("")}<td class="mon-n"><b>${celulas.filter(c => c.folga).length}</b></td></tr>`;
      };
      const grupo = (funcao, titulo) => { const gente = d.pessoas.filter(p => p.ativo && p.funcao === funcao); return gente.length ? `<tbody><tr class="mon-esc-funcao"><th scope="rowgroup" colspan="${dias.length + 2}">${titulo}</th></tr>${gente.map(linha).join("")}</tbody>` : ""; };
      return `<div class="mon-esc-rol mon-esc-rol-semana" tabindex="0" role="region" aria-label="Semana de cada pessoa"><table class="mon-esc-semana-tabela"><thead><tr><th scope="col">Pessoa</th>${dias.map(iso => `<th scope="col">${monEscMaiuscula(monEscNomeDia(iso))} ${monEscCurta(iso)}</th>`).join("")}<th scope="col" class="mon-n">Folgas</th></tr></thead>${grupo("MOTORISTA", "Motoristas")}${grupo("AJUDANTE", "Ajudantes")}</table></div>`;
    }

    // ---------------------------------------------------------------- grade: seleção e teclado
    function monEscCelula(l, c) { return monEl("monEscDados").querySelector(`td[data-l="${l}"][data-c="${c}"]`); }
    function monEscFaixa() { const { l, c, l2, c2 } = monEsc.sel; return { l1: Math.min(l, l2), l2: Math.max(l, l2), c1: Math.min(c, c2), c2: Math.max(c, c2) }; }
    function monEscPintar() {
      const f = monEscFaixa();
      monEl("monEscDados").querySelectorAll(".mon-esc-grade td").forEach(td => {
        const l = Number(td.dataset.l), c = Number(td.dataset.c);
        const dentro = l >= f.l1 && l <= f.l2 && c >= f.c1 && c <= f.c2;
        td.classList.toggle("is-sel", dentro && (f.l1 !== f.l2 || f.c1 !== f.c2));
        td.setAttribute("aria-selected", String(dentro));
        td.tabIndex = l === monEsc.sel.l && c === monEsc.sel.c ? 0 : -1;
      });
      renderMonEscDetalhe();
    }
    function monEscFocar() {
      monEscPintar();
      const td = monEscCelula(monEsc.sel.l, monEsc.sel.c);
      td?.focus({ preventScroll: true });
      td?.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
    function monEscMover(dl, dc, { esticar = false } = {}) {
      const ultima = monEl("monEscDados").querySelectorAll(".mon-esc-grade tbody tr").length - 1;
      const { sel } = monEsc;
      const nl = Math.max(0, Math.min(ultima, (esticar ? sel.l2 : sel.l) + dl));
      const nc = Math.max(0, Math.min(MON_ESC_COLUNAS.length - 1, (esticar ? sel.c2 : sel.c) + dc));
      if (esticar) { sel.l2 = nl; sel.c2 = nc; monEscPintar(); monEscCelula(nl, nc)?.scrollIntoView({ block: "nearest", inline: "nearest" }); }
      else { monEsc.sel = { l: nl, c: nc, l2: nl, c2: nc }; monEscFocar(); }
    }
    function monEscEscrever(l, c, valor) {
      const campo = MON_ESC_COLUNAS[c].campo;
      let texto = String(valor || "").trim().slice(0, campo === "rota" ? 300 : campo === "pernoite" ? 20 : campo === "placa" ? 40 : 80);
      if (campo !== "peso") texto = texto.toUpperCase();
      if ((monEscLinhas()[l]?.[campo] || "") === texto) return;
      monEscMudar(linhas => { while (linhas.length <= l) linhas.push({}); linhas[l][campo] = texto; });
    }

    function monEscEditar(inicial = null) {
      if (!monEsc.pode) return;
      const { l, c } = monEsc.sel;
      const td = monEscCelula(l, c);
      if (!td) return;
      const coluna = MON_ESC_COLUNAS[c];
      monEsc.sel.l2 = l; monEsc.sel.c2 = c;
      monEscPintar();
      const entrada = document.createElement("input");
      entrada.type = "text"; entrada.autocomplete = "off"; entrada.spellcheck = false;
      entrada.value = inicial ?? (monEscLinhas()[l]?.[coluna.campo] || "");
      entrada.setAttribute("aria-label", `${coluna.nome}, linha ${l + 1}`);
      entrada.setAttribute("role", "combobox"); entrada.setAttribute("aria-controls", "monEscSugestoes"); entrada.setAttribute("aria-autocomplete", "list");
      td.classList.add("is-editando");
      td.replaceChildren(entrada);
      monEsc.editor = { l, c, entrada, direto: inicial !== null };
      entrada.addEventListener("input", () => monEscSugerir(entrada, coluna, l));
      entrada.addEventListener("blur", () => setTimeout(() => { if (monEsc.editor?.entrada === entrada && document.activeElement !== entrada) monEscFecharEditor(true); }, 0));
      entrada.focus();
      if (inicial === null) entrada.select();
      monEscSugerir(entrada, coluna, l, inicial === null);
      if (coluna.tipo === "pessoa") monEscBuscarQuem(l, () => { if (monEsc.editor?.entrada === entrada && monEsc.opcao < 0) monEscSugerir(entrada, coluna, l, entrada.value === (monEscLinhas()[l]?.[coluna.campo] || "")); });
    }
    function monEscFecharEditor(valer) {
      const ed = monEsc.editor;
      if (!ed) return;
      monEsc.editor = null;
      monEscEsconderSugestoes();
      const antes = monEscLinhas()[ed.l]?.[MON_ESC_COLUNAS[ed.c].campo] || "";
      if (valer && ed.entrada.value.trim() !== antes) monEscEscrever(ed.l, ed.c, ed.entrada.value);
      if (ed.entrada.isConnected) renderMonEscala();
    }

    // ---------------------------------------------------------------- sugestões: livres primeiro, os outros com o motivo
    function monEscOpcoes(coluna, linha, busca) {
      const k = monEsc.calc[monEsc.dia];
      const termo = monEscChave(busca);
      const serve = (...textos) => !termo || textos.some(t => monEscChave(t).split(" ").some((_, i, p) => p.slice(i).join(" ").startsWith(termo)));
      const motivos = { escalado: "já escalado", fora: "dormiu fora", outra: "em outra operação" };
      const ordem = { livre: 0, escalado: 2, fora: 3, outra: 3, ausente: 3 };
      let itens = [];
      if (coluna.tipo === "pessoa") {
        const quem = monEsc.quem.get(monEscChaveQuem(linha));
        const rota = monEscLinhas()[linha]?.rota || "";
        itens = k.ativos.filter(p => (p.funcao !== "PUXADA" || termo) && serve(p.apelido, p.nome, p.codigo)).map(p => {
          const dele = quem?.get(p.id);
          const estado = k.estado(p);
          const aqui = estado === "escalado" && k.usos.get(monEscChave(p.apelido)).every(u => u.l === linha);
          const nota = estado === "ausente" ? MON_ESC_AUSENCIAS[k.ausentes.get(p.id).tipo].toLowerCase() : aqui ? "nesta rota" : motivos[estado] || (monEscFolgou(p, k.ultimo, monEsc.calc) ? "folgou" : "");
          // O lugar só desempata dentro do grupo: livre continua antes de quem já está escalado.
          const certa = estado === "livre" && monEscDorme(monEscLinhas()[linha]?.pernoite) && monEscCertaAmanha(p.id, monEsc.dia);
          const naoPode = p.funcao === "PUXADA" ? "só puxa o carro" : monEscPodeIr(p, rota) ? "" : `só ${p.so_rotas}`;
          const foi = certa ? `amanhã: ${certa.rota}` : dele?.vezes ? `foi ${dele.vezes}x` : "";
          return { valor: p.apelido, nota: naoPode ? naoPode : certa ? foi : [foi, nota].filter(Boolean).join(", "), livre: estado === "livre" && !naoPode, peso: (naoPode ? 2 : 0) + ordem[estado] + (p.funcao === coluna.funcao ? 0 : 1) + (certa ? 0.95 : dele ? dele.lugar / 1000 : 0.9) };
        });
        if (!termo) itens = itens.filter(i => i.peso < 1);
        if (!termo) itens.push({ valor: "*", nota: "vaga para diarista", livre: true, peso: 1 });
      } else if (coluna.tipo === "carro") {
        itens = Array.from(k.carros.values()).filter(c => serve(c.placa)).map(c => { const estado = k.estadoCarro(c); return { valor: c.placa, nota: motivos[estado] || (c.peso_limite ? `até ${monEscKg(c.peso_limite)}` : ""), livre: estado === "livre", peso: ordem[estado] }; });
      } else if (coluna.tipo === "rota") {
        // Em "SOLEDADE/OL" completa só o último pedaço.
        const [, comeco = "", resto = ""] = String(busca).match(/^(.*[+/,]\s*)?(.*)$/) || [];
        if (comeco.trim() && monEscTemCritica()) {
          const fim = monEscChave(resto);
          return monEsc.dados.pedidos.cidades.filter(c => fim && monEscChave(c.cidade).startsWith(fim)).map(c => ({ valor: `${comeco}${c.cidade}`, nota: monEscKg(c.peso), livre: true, peso: 0 })).slice(0, 12);
        }
        const pedidos = monEscTemCritica() ? monEsc.dados.pedidos.cidades : [];
        itens = pedidos.filter(c => serve(c.cidade)).map(c => ({ valor: c.cidade, nota: `${monEscKg(c.peso)} na crítica`, livre: true, peso: 0 }));
        const jaTem = new Set(itens.map(i => monEscChave(i.valor)));
        const usadas = new Set(Object.values(monEsc.dados.dias).flatMap(d => d.linhas.map(l => l.rota)).filter(Boolean));
        if (termo) usadas.forEach(r => { if (serve(r) && !jaTem.has(monEscChave(r)) && monEscChave(r) !== termo) itens.push({ valor: r, nota: "", livre: true, peso: 1 }); });
      } else if (coluna.tipo === "pernoite") itens = [{ valor: "OK", nota: "dorme fora", livre: true, peso: 0 }, { valor: "NOK", nota: "volta no dia", livre: true, peso: 0 }].filter(i => serve(i.valor));
      return itens.sort((a, b) => a.peso - b.peso).slice(0, 40);
    }

    // Quem costuma fazer a rota desta linha vem primeiro na lista de nomes.
    function monEscChaveQuem(linha) { const l = monEscLinhas()[linha] || {}; return `${monEsc.filial}|${monEsc.dia}|${l.rota || ""}|${l.motorista || ""}`; }
    async function monEscBuscarQuem(linha, depois) {
      const l = monEscLinhas()[linha] || {};
      const chave = monEscChaveQuem(linha);
      if (!l.rota || monEsc.quem.has(chave)) return;
      monEsc.quem.set(chave, new Map());
      try {
        const r = await req(`${monUrl("escala")}/${monEsc.filial}/${monEsc.dia}/quem?${new URLSearchParams({ rota: l.rota, motorista: l.motorista || "" })}`);
        monEsc.quem.set(chave, new Map(r.pessoas.map((p, i) => [p.id, { ...p, lugar: i }])));
        if (monEscChaveQuem(linha) === chave) depois();
      } catch { monEsc.quem.delete(chave); }
    }

    function monEscSugerir(entrada, coluna, linha, tudo = false) {
      const caixa = monEl("monEscSugestoes");
      const itens = monEscOpcoes(coluna, linha, tudo ? "" : entrada.value);
      monEsc.opcao = -1;
      entrada.setAttribute("aria-expanded", String(Boolean(itens.length)));
      entrada.removeAttribute("aria-activedescendant");
      caixa.hidden = !itens.length;
      if (!itens.length) return;
      caixa.innerHTML = itens.map((o, i) => `<div role="option" id="monEscOpcao${i}" aria-selected="false" class="${o.livre ? "" : "is-ocupado"}" data-esc-opcao="${escapeHtml(o.valor)}"><b>${escapeHtml(o.valor)}</b><span>${escapeHtml(o.nota)}</span></div>`).join("");
      caixa.scrollTop = 0;
      monEscPosicionarSugestoes();
    }
    function monEscPosicionarSugestoes() {
      const caixa = monEl("monEscSugestoes");
      const entrada = monEsc.editor?.entrada;
      if (!entrada || caixa.hidden) return;
      const r = entrada.getBoundingClientRect();
      const altura = Math.min(caixa.scrollHeight, 280);
      const abaixo = innerHeight - r.bottom > altura + 8 || r.top < altura;
      caixa.style.left = `${Math.max(8, Math.min(r.left, innerWidth - caixa.offsetWidth - 8))}px`;
      caixa.style.top = abaixo ? `${r.bottom + 2}px` : `${r.top - Math.min(altura, caixa.offsetHeight) - 2}px`;
    }
    function monEscEsconderSugestoes() { const caixa = monEl("monEscSugestoes"); caixa.hidden = true; caixa.innerHTML = ""; monEsc.opcao = -1; }
    function monEscMarcarOpcao(passo) {
      const opcoes = Array.from(monEl("monEscSugestoes").children);
      if (!opcoes.length) return false;
      monEsc.opcao = (monEsc.opcao + passo + opcoes.length + (monEsc.opcao < 0 && passo < 0 ? 1 : 0)) % opcoes.length;
      opcoes.forEach((o, i) => o.setAttribute("aria-selected", String(i === monEsc.opcao)));
      opcoes[monEsc.opcao].scrollIntoView({ block: "nearest" });
      monEsc.editor?.entrada.setAttribute("aria-activedescendant", opcoes[monEsc.opcao].id);
      return true;
    }
    function monEscOpcaoMarcada() { return monEsc.opcao >= 0 ? monEl("monEscSugestoes").children[monEsc.opcao]?.dataset.escOpcao : null; }

    function monEscTecla(event) {
      if (!event.target.closest(".mon-esc-grade")) return;
      const ed = monEsc.editor;
      const ctrl = event.ctrlKey || event.metaKey;
      const fazer = acao => { event.preventDefault(); acao(); };
      if (ed) {
        if (event.key === "ArrowDown" || event.key === "ArrowUp") { if (monEscMarcarOpcao(event.key === "ArrowDown" ? 1 : -1)) event.preventDefault(); return; }
        if (event.key === "Escape") return fazer(() => { monEscFecharEditor(false); monEscFocar(); });
        if (event.key === "Enter" || event.key === "Tab") return fazer(() => {
          const marcada = monEscOpcaoMarcada();
          if (marcada !== null) ed.entrada.value = marcada;
          const volta = event.shiftKey ? -1 : 1;
          monEscFecharEditor(true);
          if (event.key === "Enter") monEscMover(volta, 0); else monEscTab(volta);
        });
        return;
      }
      if (!event.target.matches("td")) return;
      const setas = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] }[event.key];
      if (setas) return fazer(() => monEscMover(...setas.map(n => ctrl ? n * 500 : n), { esticar: event.shiftKey }));
      if (ctrl && event.key.toLowerCase() === "z") return fazer(() => event.shiftKey ? monEscVoltar("refazer", "desfazer", "Refeito.") : monEscVoltar("desfazer", "refazer", "Desfeito."));
      if (ctrl && event.key.toLowerCase() === "y") return fazer(() => monEscVoltar("refazer", "desfazer", "Refeito."));
      if (ctrl && event.key.toLowerCase() === "a") return fazer(() => { monEsc.sel = { l: 0, c: 0, l2: Math.max(monEscLinhas().length - 1, 0), c2: MON_ESC_COLUNAS.length - 1 }; monEscPintar(); });
      if (ctrl && event.key.toLowerCase() === "d") return fazer(monEscRepetirAcima);
      if (event.key === "Home") return fazer(() => monEscMover(0, -99));
      if (event.key === "End") return fazer(() => monEscMover(0, 99));
      // Nas pontas da grade o Tab segue a página, para ninguém ficar preso.
      if (event.key === "Tab") { if (monEscTab(event.shiftKey ? -1 : 1)) event.preventDefault(); return; }
      if (event.key === "Enter" || event.key === "F2") return fazer(() => monEscEditar());
      if (event.key === "Delete" || event.key === "Backspace") return fazer(monEscLimpar);
      if (event.key === " " && MON_ESC_COLUNAS[monEsc.sel.c].tipo === "pernoite") return fazer(() => monEscEscrever(monEsc.sel.l, monEsc.sel.c, monEscDorme(monEscLinhas()[monEsc.sel.l]?.pernoite) ? "NOK" : "OK"));
      if (event.key.length === 1 && !ctrl && !event.altKey) fazer(() => monEscEditar(event.key));
    }
    function monEscTab(passo) {
      const { l, c } = monEsc.sel;
      const ultima = monEl("monEscDados").querySelectorAll(".mon-esc-grade tbody tr").length - 1;
      const n = l * MON_ESC_COLUNAS.length + c + passo;
      if (n < 0 || n >= (ultima + 1) * MON_ESC_COLUNAS.length) return false;
      const nl = Math.floor(n / MON_ESC_COLUNAS.length), nc = n % MON_ESC_COLUNAS.length;
      monEsc.sel = { l: nl, c: nc, l2: nl, c2: nc };
      monEscFocar();
      return true;
    }
    function monEscLimpar() {
      const f = monEscFaixa();
      monEscMudar(linhas => { for (let l = f.l1; l <= f.l2 && l < linhas.length; l += 1) for (let c = f.c1; c <= f.c2; c += 1) linhas[l][MON_ESC_COLUNAS[c].campo] = ""; }, { fala: "Apagado." });
    }
    function monEscRepetirAcima() {
      const f = monEscFaixa();
      const origem = f.l1 === f.l2 ? f.l1 - 1 : f.l1;
      if (origem < 0) return;
      monEscMudar(linhas => { for (let l = origem + 1; l <= f.l2; l += 1) { while (linhas.length <= l) linhas.push({}); for (let c = f.c1; c <= f.c2; c += 1) { const campo = MON_ESC_COLUNAS[c].campo; linhas[l][campo] = linhas[origem]?.[campo] || ""; } } });
    }
    function monEscCopiar(event, cortar) {
      if (monEsc.editor || !event.target.closest?.(".mon-esc-grade")) return;
      const f = monEscFaixa();
      const linhas = monEscLinhas();
      const texto = Array.from({ length: f.l2 - f.l1 + 1 }, (_, i) => MON_ESC_COLUNAS.slice(f.c1, f.c2 + 1).map(c => linhas[f.l1 + i]?.[c.campo] || "").join("\t")).join("\n");
      event.clipboardData.setData("text/plain", texto);
      event.preventDefault();
      if (cortar) monEscLimpar();
    }
    function monEscColar(event) {
      if (monEsc.editor || !monEsc.pode || !event.target.closest?.(".mon-esc-grade")) return;
      const texto = event.clipboardData.getData("text/plain").replace(/\r/g, "").replace(/\n$/, "");
      event.preventDefault();
      if (!texto) return;
      const blocos = texto.split("\n").slice(0, 120).map(l => l.split("\t"));
      const f = monEscFaixa();
      const um = blocos.length === 1 && blocos[0].length === 1;
      monEscMudar(linhas => {
        const por = (l, c, valor) => {
          if (c >= MON_ESC_COLUNAS.length || l >= 120) return;
          while (linhas.length <= l) linhas.push({});
          const { campo } = MON_ESC_COLUNAS[c];
          linhas[l][campo] = campo === "peso" ? valor.trim().slice(0, 80) : valor.trim().toUpperCase().slice(0, campo === "rota" ? 300 : campo === "pernoite" ? 20 : campo === "placa" ? 40 : 80);
        };
        if (um) for (let l = f.l1; l <= f.l2; l += 1) for (let c = f.c1; c <= f.c2; c += 1) por(l, c, blocos[0][0]);
        else blocos.forEach((valores, i) => valores.forEach((valor, j) => por(f.l1 + i, f.c1 + j, valor)));
      }, { fala: "Colado." });
      if (!um) { monEsc.sel = { l: f.l1, c: f.c1, l2: f.l1 + blocos.length - 1, c2: Math.min(f.c1 + Math.max(...blocos.map(b => b.length)) - 1, MON_ESC_COLUNAS.length - 1) }; monEscPintar(); }
    }

    // ---------------------------------------------------------------- pôr quem está livre
    function monEscProximaVaga(tipo) {
      const linhas = monEscLinhas();
      if (tipo === "rota") { const { l, c } = monEsc.sel; return { l: !MON_ESC_CELULAR.matches && monEsc.tocou && MON_ESC_COLUNAS[c].tipo === "rota" && !linhas[l]?.rota ? l : linhas.length, campo: "rota" }; }
      const livre = (l, campo) => !l[campo] || (campo !== "placa" && l[campo].trim() === "*");
      const campos = { motorista: ["motorista"], ajudante: ["ajudante1", "ajudante2"], carro: ["placa"] }[tipo];
      const aceita = c => campos.includes(MON_ESC_COLUNAS[c].campo) || (tipo === "ajudante" && MON_ESC_COLUNAS[c].campo === "moto") || (tipo === "motorista" && MON_ESC_COLUNAS[c].tipo === "pessoa");
      const { l, c } = monEsc.sel;
      // A célula que a pessoa deixou marcada vale primeiro; depois, a primeira vaga de cima para baixo.
      if (!MON_ESC_CELULAR.matches && monEsc.tocou && aceita(c) && livre(linhas[l] || {}, MON_ESC_COLUNAS[c].campo)) return { l, campo: MON_ESC_COLUNAS[c].campo };
      for (const campo of campos) { const i = linhas.findIndex(x => !monEscVazia(x) && (x.placa || x.rota) && !(campo === "placa" && !x.motorista && !x.peso) && livre(x, campo)); if (i >= 0) return { l: i, campo }; }
      return { l: linhas.length, campo: campos[0] };
    }
    function monEscPorNaVaga(tipo, valor, destino = monEscProximaVaga(tipo)) {
      const { l, campo } = destino;
      const rota = monEscLinhas()[l]?.rota;
      const fala = `${valor} foi para ${rota ? rota : `a linha ${l + 1}`}.`;
      // Cidade solta numa rota que já existe entra junto com ela.
      monEscMudar(linhas => { while (linhas.length <= l) linhas.push({}); linhas[l][campo] = campo === "rota" && linhas[l].rota ? `${linhas[l].rota}/${valor}` : valor; }, { fala });
      const c = MON_ESC_COLUNAS.findIndex(x => x.campo === campo);
      monEsc.sel = { l, c, l2: l, c2: c };
      monEsc.tocou = false;
      if (MON_ESC_CELULAR.matches) monRecado(fala);
      else { monEscPintar(); const td = monEscCelula(l, c); td?.scrollIntoView({ block: "nearest", inline: "nearest" }); td?.classList.add("is-novo"); }
    }

    async function monEscAcao(acao) {
      const f = monEscFaixa();
      if (acao === "desfazer") return monEscVoltar("desfazer", "refazer", "Desfeito.");
      if (acao === "refazer") return monEscVoltar("refazer", "desfazer", "Refeito.");
      if (acao === "inserir") return monEscMudar(linhas => { while (linhas.length < f.l1) linhas.push({}); linhas.splice(f.l1, 0, ...Array.from({ length: f.l2 - f.l1 + 1 }, () => ({}))); }, { fala: "Linha inserida." });
      if (acao === "destacar") {
        const alvo = monEscLinhas().slice(f.l1, f.l2 + 1).filter(l => l.rota);
        if (!alvo.length) { monRecado("Clique numa linha que já tenha rota."); return; }
        const marca = alvo.every(l => l.destaque) ? "" : "1";
        return monEscMudar(linhas => linhas.slice(f.l1, f.l2 + 1).forEach(l => { if (l.rota) l.destaque = marca; }), { fala: marca ? "Rota em vermelho." : "Rota sem destaque." });
      }
      if (acao === "excluir") return monEscMudar(linhas => linhas.splice(f.l1, f.l2 - f.l1 + 1), { fala: "Linha excluída." });
      // "Dia anterior" é o último dia com escala: na segunda-feira, a sexta ou o sábado.
      const origem = acao === "semana" ? monEscSoma(monEsc.dia, -7) : Object.keys(monEsc.dados.dias).filter(d => d < monEsc.dia && monEscLinhas(d).length).sort().pop();
      if (!origem) { monRecado("Não há escala nos dias anteriores."); return; }
      let linhas = monEscLinhas(origem);
      if (!monEsc.dados.dias[origem]) {
        try { linhas = (await req(`${monUrl("escala")}/${monEsc.filial}/${origem}`)).linhas; } catch (error) { monRecado(error.message || "Não consegui buscar a outra escala."); return; }
      }
      if (!linhas.length) { monRecado(`${monEscMaiuscula(monEscNomeDia(origem))} ${monEscCurta(origem)} não tem escala.`); return; }
      if (monEscLinhas().length && !(await askConfirmation(`Trocar o que já está escrito pela escala de ${monEscNomeDia(origem)} ${monEscCurta(origem)}? Dá para desfazer depois.`))) return;
      monEscMudar(atuais => { atuais.splice(0, atuais.length, ...linhas.map(({ kg, kg_de, ...l }) => ({ ...l }))); });
      monRecado(`Copiada a escala de ${monEscNomeDia(origem)} ${monEscCurta(origem)}. Confira os avisos.`);
    }

    // ---------------------------------------------------------------- celular: uma rota por vez
    function monEscAbrirRota(i) {
      monEsc.rota = i;
      monEsc.campoRota = "";
      const l = monEscLinhas()[i] || {};
      monEl("monEscRotaTitulo").textContent = l.rota || l.placa || "Nova rota";
      monEl("monEscRotaCorpo").innerHTML = `<div class="mon-esc-form">${MON_ESC_COLUNAS.map(c => c.tipo === "pernoite"
        ? `<label class="mon-esc-chave"><input class="form-check-input" type="checkbox" id="monEscCampo-pernoite" data-esc-campo="pernoite" ${monEscDorme(l.pernoite) ? "checked" : ""}>Dorme fora (pernoite)</label>`
        : `<div><label class="form-label fw-semibold mb-1" for="monEscCampo-${c.campo}">${c.tipo === "peso" ? "Limite de peso (em branco, sai da crítica)" : c.nome}</label><input class="form-control" id="monEscCampo-${c.campo}" data-esc-campo="${c.campo}" value="${escapeHtml(l[c.campo] || "")}" autocomplete="off" maxlength="${c.campo === "rota" ? 300 : c.campo === "placa" ? 40 : 80}"><div class="mon-esc-opcoes" data-esc-opcoes="${c.campo}"></div>${c.tipo === "peso" ? `<div class="mon-esc-detalhe" id="monEscRotaDetalhe" role="status">${monEscResumoDaRota(i, { botoes: false })}</div>` : ""}</div>`).join("")}<label class="mon-esc-chave"><input class="form-check-input" type="checkbox" id="monEscDestaque" ${l.destaque ? "checked" : ""}>Rota em vermelho</label></div>`;
      monEl("monEscRota").showModal();
      if (monEscVazia(l)) monEl("monEscCampo-rota").focus();
    }
    function monEscOpcoesDaRota(campo) {
      monEl("monEscRotaCorpo").querySelectorAll("[data-esc-opcoes]").forEach(el => {
        const coluna = MON_ESC_COLUNAS.find(c => c.campo === el.dataset.escOpcoes);
        if (coluna.campo !== campo || coluna.tipo === "peso") { el.innerHTML = ""; return; }
        const entrada = monEl(`monEscCampo-${campo}`);
        const atual = monEscLinhas()[monEsc.rota]?.[campo] || "";
        el.innerHTML = monEscOpcoes(coluna, monEsc.rota, entrada.value === atual ? "" : entrada.value).map(o => `<button type="button" class="${o.livre ? "" : "is-ocupado"}" data-esc-escolher="${escapeHtml(o.valor)}">${escapeHtml(o.valor)}${o.nota ? ` <small>${escapeHtml(o.nota)}</small>` : ""}</button>`).join("");
      });
    }
    function monEscGravarCampo(campo) {
      const entrada = monEl(`monEscCampo-${campo}`);
      const c = MON_ESC_COLUNAS.findIndex(x => x.campo === campo);
      monEscEscrever(monEsc.rota, c, campo === "pernoite" ? (entrada.checked ? "OK" : "NOK") : entrada.value);
    }

    // ---------------------------------------------------------------- imagem para enviar
    function monEscDesenhar(dia) {
      const cores = MON_ESC_CORES;
      const linhas = monEscLinhas(dia).filter(l => !monEscVazia(l));
      const colunas = MON_ESC_COLUNAS.filter(c => c.campo !== "moto" || linhas.some(l => l.moto));
      const tela = document.createElement("canvas");
      const x = tela.getContext("2d");
      const familia = getComputedStyle(document.body).fontFamily;
      const letra = (tamanho, peso = 700) => { x.font = `${peso} ${tamanho}px ${familia}`; };
      const ROTA = 430, LINHA = 20, FOLGA = 2;
      letra(16);
      const quebrar = texto => {
        const partes = [""];
        String(texto).split(/(?<=[\s/+])/).forEach(p => { const i = partes.length - 1; if (partes[i] && x.measureText(partes[i] + p.trimEnd()).width > ROTA) partes.push(p); else partes[i] += p; });
        return partes.map(p => p.trim());
      };
      const pesos = monEscLinhas(dia).map((l, i) => [l, monEscKgLinha(l, i, dia)]).filter(([l]) => !monEscVazia(l)).map(([, kg]) => kg);
      const textos = linhas.map((l, i) => colunas.map(c => c.tipo === "rota" ? quebrar(l.rota || "") : [c.tipo === "peso" && pesos[i] === null ? (l.peso || "") : monEscTexto(c, l[c.campo] || "", c.tipo === "peso" ? pesos[i] : null)]));
      const larguras = colunas.map((c, j) => Math.ceil(Math.max(x.measureText((c.titulo || c.nome).toUpperCase()).width, ...textos.flatMap(t => t[j].map(p => x.measureText(p).width))) + 26));
      const alturas = textos.map(t => Math.max(...t.map(p => p.length)) * LINHA + 14);
      const TITULO = 48, CABECA = 34;
      const largura = larguras.reduce((t, n) => t + n, 0) + FOLGA;
      const altura = TITULO + CABECA + alturas.reduce((t, n) => t + n, 0) + FOLGA;
      tela.width = largura * 2; tela.height = altura * 2;
      x.scale(2, 2);
      x.fillStyle = "#ffffff"; x.fillRect(0, 0, largura, altura);
      x.textBaseline = "middle";
      const caixa = (px, py, w, h, fundo) => { x.fillStyle = fundo; x.fillRect(px + FOLGA, py + FOLGA, w - FOLGA, h - FOLGA); };
      const escrever = (texto, px, py, cor, lado = "center") => { x.fillStyle = cor; x.textAlign = lado; x.fillText(texto, px, py); };
      caixa(0, 0, largura - FOLGA, TITULO, cores.azul);
      letra(26, 800); escrever(monEscNomeDia(dia).toUpperCase(), largura / 2, TITULO / 2 + 2, "#000000");
      letra(17); escrever(`${monEscCurta(dia)}/${dia.slice(0, 4)}`, 16, TITULO / 2 + 2, "#000000", "left");
      const operacao = monEl("monEscFilial").selectedOptions[0]?.textContent.trim() || "";
      escrever(operacao.toUpperCase(), largura - 16, TITULO / 2 + 2, "#000000", "right");
      let px = 0;
      letra(16);
      colunas.forEach((c, j) => { caixa(px, TITULO, larguras[j], CABECA, cores.azul); escrever((c.titulo || c.nome).toUpperCase(), px + larguras[j] / 2 + 1, TITULO + CABECA / 2 + 2, "#000000"); px += larguras[j]; });
      let py = TITULO + CABECA;
      linhas.forEach((l, i) => {
        px = 0;
        colunas.forEach((c, j) => {
          const valor = String(l[c.campo] || "").trim();
          const [fundo, cor] = !valor ? [cores.papel, "#000000"] : c.tipo === "carro" ? [cores.placa, "#000000"] : c.tipo === "pernoite" ? (monEscDorme(valor) ? cores.sim : cores.nao) : c.tipo === "pessoa" ? (valor === "*" ? cores.sim : [cores.nome, "#000000"]) : [cores.papel, c.tipo === "rota" && l.destaque ? cores.destaque : "#000000"];
          caixa(px, py, larguras[j], alturas[i], fundo);
          const partes = textos[i][j];
          partes.forEach((p, n) => escrever(p, px + larguras[j] / 2 + 1, py + alturas[i] / 2 + 2 + (n - (partes.length - 1) / 2) * LINHA, cor));
          px += larguras[j];
        });
        py += alturas[i];
      });
      tela.setAttribute("role", "img");
      tela.setAttribute("aria-label", `Escala de ${monEscNomeDia(dia)} ${monEscCurta(dia)}, ${monPlural(linhas.length, "rota", "rotas")}`);
      return tela;
    }
    async function monEscAbrirImagem() {
      if (!monEsc.dados) return;
      monEscFecharEditor(true);
      const dia = monEsc.dia;
      const nome = `${monEscNomeDia(dia)} ${monEscCurta(dia)}`;
      if (monEscLinhas(dia).every(monEscVazia)) { monRecado(`${monEscMaiuscula(nome)} ainda não tem escala.`); return; }
      await document.fonts?.ready;
      const tela = monEscDesenhar(dia);
      monEsc.imagem = { nome: `escala-${monEscChave(monEl("monEscFilial").selectedOptions[0]?.textContent).toLowerCase().replace(/ /g, "-")}-${dia}.png`, blob: new Promise((ok, erro) => tela.toBlob(b => b ? ok(b) : erro(new Error("imagem")), "image/png")) };
      monEl("monEscImagemTitulo").textContent = `Escala de ${nome}`;
      monEl("monEscImagemPreview").replaceChildren(tela);
      const erros = monEscCalcular(dia).avisos.length;
      monEl("monEscImagemAviso").textContent = erros ? `Antes de enviar: ${monPlural(erros, "ponto para conferir", "pontos para conferir")} na escala.` : "";
      const arquivo = new File([await monEsc.imagem.blob], monEsc.imagem.nome, { type: "image/png" });
      monEsc.imagem.arquivo = arquivo;
      const compartilha = MON_ESC_CELULAR.matches && Boolean(navigator.canShare?.({ files: [arquivo] }));
      monEl("monEscImagem").querySelector('[data-esc-img="compartilhar"]').hidden = !compartilha;
      const copiar = monEl("monEscImagem").querySelector('[data-esc-img="copiar"]');
      copiar.hidden = compartilha;
      monEl("monEscImagem").showModal();
      (compartilha ? copiar.previousElementSibling : copiar).focus();
    }
    async function monEscMandarImagem(como) {
      const { arquivo, nome } = monEsc.imagem;
      const aviso = monEl("monEscImagemAviso");
      try {
        if (como === "copiar") { await navigator.clipboard.write([new ClipboardItem({ "image/png": arquivo })]); aviso.textContent = "Imagem copiada. Cole na conversa com Ctrl+V."; }
        else if (como === "compartilhar") await navigator.share({ files: [arquivo], title: monEl("monEscImagemTitulo").textContent });
        else {
          const link = document.createElement("a");
          link.href = URL.createObjectURL(arquivo); link.download = nome; link.click();
          setTimeout(() => URL.revokeObjectURL(link.href), 10000);
          aviso.textContent = "Imagem baixada.";
        }
      } catch (error) { if (error.name !== "AbortError") aviso.textContent = "O navegador não deixou. Use Baixar imagem."; }
    }

    // ---------------------------------------------------------------- equipe, carros e ausências
    function monEscAbrirCadastro(parte = "equipe") {
      monEsc.cad = { parte, pessoas: monEsc.dados.pessoas.map(p => ({ ...p })), carros: monEsc.dados.carros.map(c => ({ ...c, limite: c.peso_limite ? String(Math.round(c.peso_limite)) : "" })) };
      monEl("monEscCadastroAviso").textContent = "";
      renderMonEscCadastro();
      monEl("monEscCadastro").showModal();
    }
    function renderMonEscCadastro() {
      const { parte, pessoas, carros } = monEsc.cad;
      const trava = monEsc.pode ? "" : "disabled";
      document.querySelectorAll("[data-esc-cad]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.escCad === parte)));
      monEl("monEscCadastroPe").hidden = !monEsc.pode || ["ausencias", "antigas"].includes(parte);
      const corpo = monEl("monEscCadastroCorpo");
      if (parte === "equipe") corpo.innerHTML = `<p class="form-text mt-0">A equipe vem do cadastro de colaboradores. Mude aqui o nome curto usado na escala. <b>Só puxa o carro</b> é quem leva o carro de madrugada e não entra em rota; diga ao lado para quem ele leva. Em <b>Só estas rotas</b>, para quem sai de outra cidade, clique no campo para usar as que a pessoa já faz.</p>
        <div class="mon-esc-rol"><table class="mon-esc-cad-tabela"><thead><tr><th scope="col">Na escala</th><th scope="col">Nome curto</th><th scope="col">Função</th><th scope="col">Só estas rotas, ou puxa para</th><th scope="col">Nome completo</th></tr></thead><tbody>${pessoas.map((p, i) => `<tr><td><input class="form-check-input" type="checkbox" data-esc-pessoa="${i}:ativo" ${p.ativo ? "checked" : ""} ${trava} aria-label="${escapeHtml(p.apelido || "Nova pessoa")} na escala"></td><td><input class="form-control" data-esc-pessoa="${i}:apelido" value="${escapeHtml(p.apelido)}" maxlength="60" ${trava} aria-label="Nome curto"></td><td><select class="form-select" data-esc-pessoa="${i}:funcao" ${trava} aria-label="Função de ${escapeHtml(p.apelido || "nova pessoa")}"><option value="MOTORISTA" ${p.funcao === "MOTORISTA" ? "selected" : ""}>Motorista</option><option value="AJUDANTE" ${p.funcao === "AJUDANTE" ? "selected" : ""}>Ajudante</option><option value="PUXADA" ${p.funcao === "PUXADA" ? "selected" : ""}>Só puxa o carro</option></select></td><td>${p.funcao === "PUXADA" ? `<select class="form-select" data-esc-pessoa="${i}:puxa" ${trava} aria-label="${escapeHtml(p.apelido)} puxa para"><option value="">Puxa para...</option>${pessoas.filter(x => x.id && x.ativo && x.funcao === "MOTORISTA").map(x => `<option value="${x.id}" ${x.id === p.puxa ? "selected" : ""}>Puxa para ${escapeHtml(x.apelido)}</option>`).join("")}</select>` : `<input class="form-control" data-esc-pessoa="${i}:so_rotas" value="${escapeHtml(p.so_rotas || "")}" maxlength="200" placeholder="Todas" ${trava} aria-label="Só estas rotas, ${escapeHtml(p.apelido || "nova pessoa")}" ${monEsc.dados.fez?.[p.id] ? `list="monEscFez${i}"` : ""}>${monEsc.dados.fez?.[p.id] ? `<datalist id="monEscFez${i}"><option value="${escapeHtml(monEsc.dados.fez[p.id])}"></option></datalist>` : ""}`}</td><td>${escapeHtml(p.nome || "Incluído só na escala")}</td></tr>`).join("")}</tbody></table></div>
        ${monEsc.pode ? '<button class="btn btn-outline-primary mt-2" type="button" data-esc-nova="pessoa"><i class="bi bi-plus-lg me-1" aria-hidden="true"></i>Incluir pessoa (diarista, por exemplo)</button>' : ""}`;
      if (parte === "carros") corpo.innerHTML = `<p class="form-text mt-0">Os carros vêm de Entrega, Caminhões. O limite de peso faz a escala avisar quando a carga passa. Dá para colar do Excel: placa e limite, a partir da primeira placa nova.</p>
        <div class="mon-esc-rol"><table class="mon-esc-cad-tabela"><thead><tr><th scope="col">Na escala</th><th scope="col">Placa</th><th scope="col">Limite (kg)</th></tr></thead><tbody>${carros.map((c, i) => `<tr><td><input class="form-check-input" type="checkbox" data-esc-carro="${i}:ativo" ${c.ativo ? "checked" : ""} ${trava} aria-label="${escapeHtml(c.placa || "Novo carro")} na escala"></td><td>${c.novo ? `<input class="form-control" data-esc-carro="${i}:placa" value="${escapeHtml(c.placa)}" maxlength="10" aria-label="Placa">` : `<b>${escapeHtml(c.placa)}</b>`}</td><td><input class="form-control" inputmode="numeric" data-esc-carro="${i}:limite" value="${escapeHtml(c.limite)}" maxlength="10" ${trava} aria-label="Limite de peso de ${escapeHtml(c.placa || "novo carro")}"></td></tr>`).join("")}</tbody></table></div>
        ${monEsc.pode ? '<button class="btn btn-outline-primary mt-2" type="button" data-esc-nova="carro"><i class="bi bi-plus-lg me-1" aria-hidden="true"></i>Incluir carro</button>' : ""}`;
      if (parte === "antigas") renderMonEscAntigas(corpo);
      if (parte === "ausencias") {
        const nomes = new Map(monEsc.dados.pessoas.map(p => [p.id, p.apelido]));
        corpo.innerHTML = `${monEsc.pode ? `<form class="mon-esc-ausencia" id="monEscAusencia">
            <div><label class="form-label small fw-semibold mb-1" for="monEscAusPessoa">Pessoa</label><select class="form-select" id="monEscAusPessoa" required><option value="">Escolha</option>${monEsc.dados.pessoas.filter(p => p.ativo).map(p => `<option value="${p.id}">${escapeHtml(p.apelido)}</option>`).join("")}</select></div>
            <div><label class="form-label small fw-semibold mb-1" for="monEscAusTipo">Motivo</label><select class="form-select" id="monEscAusTipo">${Object.entries({ folga: "Folga marcada", ferias: "Férias", atestado: "Atestado", outro: "Outro motivo" }).map(([v, t]) => `<option value="${v}">${t}</option>`).join("")}</select></div>
            <div><label class="form-label small fw-semibold mb-1" for="monEscAusDe">De</label><input class="form-control" type="date" id="monEscAusDe" value="${monEsc.dia}" required></div>
            <div><label class="form-label small fw-semibold mb-1" for="monEscAusAte">Até</label><input class="form-control" type="date" id="monEscAusAte" value="${monEsc.dia}" required></div>
            <button class="btn btn-primary" type="submit">Incluir</button><p class="mon-esc-aus-erro" id="monEscAusErro" role="alert"></p></form>` : ""}
          ${monEsc.dados.ausencias.length ? `<ul class="mon-esc-aus-lista">${monEsc.dados.ausencias.map(a => `<li><span><b>${escapeHtml(nomes.get(a.pessoa) || "Saiu da equipe")}</b> ${MON_ESC_AUSENCIAS[a.tipo].toLowerCase()}, ${a.de === a.ate ? monEscCurta(a.de) : `${monEscCurta(a.de)} a ${monEscCurta(a.ate)}`}</span>${monEsc.pode ? `<button class="btn btn-outline-secondary btn-sm" type="button" data-esc-aus-tirar="${a.id}" aria-label="Tirar ausência de ${escapeHtml(nomes.get(a.pessoa) || "pessoa")}">Tirar</button>` : ""}</li>`).join("")}</ul>` : monVazio("Ninguém ausente nesta semana.")}`;
      }
    }
    // ---------------------------------------------------------------- escalas antigas: primeiro conta, depois grava
    function renderMonEscAntigas(corpo) {
      corpo.innerHTML = `<p class="form-text mt-0">As escalas antigas ensinam a sugestão: quem costuma ir em cada rota, com qual carro e quanto peso. Dia que já tem escala no painel não é trocado.</p>
        <label class="form-label fw-semibold mb-1" for="monEscArquivo">Planilhas da escala (.xlsx), pode escolher várias</label><input class="form-control" type="file" id="monEscArquivo" accept=".xlsx" multiple>
        <div id="monEscAntigas" role="status" class="mt-3"></div>`;
    }
    async function monEscImportar(gravar) {
      const alvo = monEl("monEscAntigas");
      const arquivos = Array.from(monEl("monEscArquivo").files);
      if (!arquivos.length) { alvo.innerHTML = ""; return; }
      alvo.innerHTML = monCarregando(gravar ? "Guardando..." : arquivos.length > 1 ? `Lendo ${arquivos.length} planilhas...` : "Lendo a planilha...");
      try {
        const corpo = new FormData();
        arquivos.forEach(a => corpo.append("arquivos", a));
        const r = await req(`${monUrl("escala/importar")}?gravar=${gravar}`, { method: "POST", body: corpo });
        if (gravar) { await monEscCarregar(); alvo.innerHTML = `<p class="mb-0"><b>${monPlural(r.novos, "dia guardado", "dias guardados")}.</b> A sugestão já aprende com eles.</p>`; return; }
        const data = iso => `${monEscCurta(iso)}/${iso.slice(0, 4)}`;
        alvo.innerHTML = r.operacoes.length
          ? `<ul class="mon-esc-aus-lista">${r.operacoes.map(o => `<li><span><b>${escapeHtml(o.operacao)}</b> ${monPlural(o.dias, "dia", "dias")}, de ${data(o.de)} a ${data(o.ate)}</span><span>${o.novos ? monPlural(o.novos, "novo", "novos") : "já estão no painel"}</span></li>`).join("")}</ul>${r.novos ? `<button class="btn btn-primary mt-3" type="button" data-esc-importar>Guardar ${monPlural(r.novos, "dia", "dias")}</button>` : ""}`
          : '<p class="mb-0">Não achei escala das suas operações aqui. O nome da aba precisa ter a operação, como "4ª PATOS".</p>';
      } catch (error) { alvo.innerHTML = `<p class="mon-esc-aus-erro">${escapeHtml(error.message || "Não consegui ler a planilha.")}</p>`; }
    }

    // ---------------------------------------------------------------- sugestão: só preenche o que está vazio
    async function monEscSugestao(botao) {
      monEscFecharEditor(true);
      await monEscSalvarAgora();
      if (monEsc.falha || monEsc.conflito) return;
      const dia = monEsc.dia;
      const filial = monEsc.filial;
      const corpo = monEl("monEscSugCorpo");
      monEsc.sugestao = [];
      monEl("monEscSugTitulo").textContent = `Sugestão para ${monEscNomeDia(dia)} ${monEscCurta(dia)}`;
      monEl("monEscSugPe").hidden = true;
      corpo.innerHTML = monCarregando("Comparando com as escalas antigas...");
      monEl("monEscSugestao").showModal();
      botao.disabled = true;
      try {
        const r = await req(`${monUrl("escala")}/${filial}/${dia}/sugestao`);
        if (monEsc.dia !== dia || monEsc.filial !== filial) return;
        monEsc.sugestao = r.linhas.map((s, i) => ({ ...s, i, nova: s.novos.includes("rota"), usar: true })).filter(s => s.novos.length);
        corpo.innerHTML = renderMonEscSugestao(r);
        monEl("monEscSugPe").hidden = !monEsc.sugestao.length;
        monEscContarSugestao();
      } catch (error) {
        corpo.innerHTML = `<p>${escapeHtml(error.message || "Não consegui montar a sugestão.")}</p>${/preciso de pelo menos/.test(error.message || "") ? '<button class="btn btn-primary" type="button" data-esc-sug-trazer>Trazer escalas antigas</button>' : ""}`;
      } finally { if (botao.isConnected) botao.disabled = false; }
    }
    function renderMonEscSugestao(r) {
      if (!monEsc.sugestao.length) return "<p>Não há nada vazio para completar neste dia.</p>";
      const novas = monEsc.sugestao.some(s => s.nova);
      const deOnde = !novas ? "Completei só o que estava vazio nas rotas que você escreveu."
        : r.critica ? `${r.base ? `As rotas seguem o desenho de ${monEscNomeDia(r.base)} ${monEscCurta(r.base)}, ajustado` : "As rotas foram montadas"} ao peso da crítica deste dia, cliente por cliente.`
        : `Ainda não há crítica deste dia: usei as rotas de ${monEscNomeDia(r.base)} ${monEscCurta(r.base)} com o peso de costume. Confira os pesos.`;
      const intro = `<p>${deOnde} A equipe e os carros vêm de ${monPlural(r.dias, "dia", "dias")} de escala, de ${monEscCurta(r.de)} a ${monEscCurta(r.ate)}. O que é sugestão está sublinhado.</p>${r.falta_kg ? `<p class="mon-esc-sug-falta"><i class="bi bi-exclamation-triangle-fill me-2" aria-hidden="true"></i><b>Faltam ${monEscKg(r.falta_kg)} de carro.</b> São ${monEscKg(r.carga_kg)} para carros livres que levam ${monEscKg(r.aguentam_kg)}: vai precisar de frete, recarga ou segurar pedido.</p>` : ""}${r.sem_puxada.map(x => `<p class="mon-esc-sug-falta"><i class="bi bi-exclamation-triangle-fill me-2" aria-hidden="true"></i><b>${escapeHtml(x.motorista)} ficou de fora.</b> ${escapeHtml(x.quem)}, que puxa o carro dele, não pode neste dia (${escapeHtml(x.motivo)}).</p>`).join("")}${r.sem_rota.length ? `<p><b>Ficou sem rota:</b> ${r.sem_rota.map(c => `${escapeHtml(c.cidade)} ${monEscKg(c.kg)}`).join(", ")}.</p>` : ""}`;
      const motivos = s => s.motivos.map(m => escapeHtml(m)).join(" ");
      const usar = (s, n) => `<input class="form-check-input" type="checkbox" data-esc-usar="${n}" checked aria-label="Usar ${escapeHtml(s.linha.rota || s.linha.placa)}">`;
      if (MON_ESC_CELULAR.matches) return `${intro}<ul class="mon-esc-cards mon-esc-sug-cards">${monEsc.sugestao.map((s, n) => { const l = s.linha; return `<li><label>${usar(s, n)}<span><b>${escapeHtml(l.rota).replaceAll("/", "/<wbr>")}</b><span>${[escapeHtml(l.placa || "sem carro"), s.kg && monEscKg(s.kg), monEscDorme(l.pernoite) && "pernoite"].filter(Boolean).join(", ")}</span><span><b>${escapeHtml(l.motorista)}</b>${[l.ajudante1, l.ajudante2, l.moto && `moto: ${l.moto}`].filter(Boolean).map(x => `, ${escapeHtml(x)}`).join("")}</span><small>${motivos(s)}</small></span></label></li>`; }).join("")}</ul>`;
      const celula = (s, c) => {
        if (c.tipo === "peso") return `<td class="is-peso">${s.kg === null ? "" : `<u>${monEscTexto(c, "", s.kg)}</u>`}${s.linha.peso ? `<small>até ${escapeHtml(monEscTexto(c, s.linha.peso))}</small>` : ""}</td>`;
        const valor = s.linha[c.campo] || "";
        const tipo = c.tipo === "pernoite" && valor ? (monEscDorme(valor) ? "is-dorme" : "is-volta") : valor.trim() === "*" ? "is-vaga" : "";
        return `<td class="is-${c.tipo} ${tipo} ${valor ? "tem" : ""}">${s.novos.includes(c.campo) ? `<u>${escapeHtml(monEscTexto(c, valor)).replaceAll("/", "/<wbr>")}</u>` : escapeHtml(monEscTexto(c, valor)).replaceAll("/", "/<wbr>")}</td>`;
      };
      return `${intro}<div class="mon-esc-rol" tabindex="0" role="region" aria-label="Escala sugerida"><table class="mon-esc-grade mon-esc-sug-tabela"><colgroup><col class="c-n">${MON_ESC_COLUNAS.map(c => `<col class="c-${c.campo}">`).join("")}<col class="c-porque"></colgroup>
        <thead><tr><th scope="col"><input class="form-check-input" type="checkbox" data-esc-usar="todas" checked aria-label="Usar todas"></th>${MON_ESC_COLUNAS.map(c => `<th scope="col">${c.titulo || c.nome}</th>`).join("")}<th scope="col">Por quê</th></tr></thead>
        <tbody>${monEsc.sugestao.map((s, n) => `<tr><th scope="row">${usar(s, n)}</th>${MON_ESC_COLUNAS.map(c => celula(s, c)).join("")}<td class="is-porque">${motivos(s)}</td></tr>`).join("")}</tbody></table></div>`;
    }
    function monEscContarSugestao() {
      const n = monEsc.sugestao.filter(s => s.usar).length;
      const botao = monEl("monEscSugestao").querySelector("[data-esc-sug-usar]");
      botao.disabled = !n;
      botao.textContent = n === monEsc.sugestao.length ? "Usar esta sugestão" : `Usar ${monPlural(n, "rota", "rotas")}`;
      const todas = monEl("monEscSugestao").querySelector('[data-esc-usar="todas"]');
      if (todas) { todas.checked = n === monEsc.sugestao.length; todas.indeterminate = Boolean(n) && !todas.checked; }
    }
    function monEscUsarSugestao() {
      const usadas = monEsc.sugestao.filter(s => s.usar);
      monEscMudar(linhas => usadas.forEach(s => {
        if (s.nova) { linhas.push({ ...s.linha }); return; }
        const l = linhas[s.i];
        if (l && l.rota === s.linha.rota) s.novos.forEach(campo => { if (!l[campo]) l[campo] = s.linha[campo]; });
      }), { fala: "Sugestão aplicada." });
      monEl("monEscSugestao").close();
      monRecado("Sugestão na escala. Confira e mude o que quiser; Desfazer volta tudo.");
    }

    async function monEscSalvarCadastro(botao) {
      const aviso = monEl("monEscCadastroAviso");
      const mudou = (novo, antes, campos) => !antes || campos.some(c => novo[c] !== antes[c]);
      const pessoas = monEsc.cad.pessoas.filter(p => (p.id || p.apelido.trim()) && mudou(p, monEsc.dados.pessoas.find(x => x.id === p.id), ["apelido", "funcao", "ativo", "so_rotas", "puxa"])).map(p => ({ id: p.id || "", apelido: p.apelido.trim().toUpperCase(), funcao: p.funcao, ativo: p.ativo, so_rotas: (p.so_rotas || "").trim().toUpperCase(), puxa: p.funcao === "PUXADA" ? p.puxa || "" : "" }));
      const carros = monEsc.cad.carros.filter(c => c.placa).map(c => ({ placa: monEscPlaca(c.placa), peso_limite: c.limite.trim() ? monEscPeso(c.limite) : null, ativo: c.ativo })).filter(c => mudou(c, monEsc.dados.carros.find(x => x.placa === c.placa), ["peso_limite", "ativo"]));
      if (pessoas.some(p => !p.apelido)) { aviso.textContent = "Há uma pessoa sem nome curto."; return; }
      if (carros.some(c => c.peso_limite !== null && !(c.peso_limite > 0))) { aviso.textContent = "Confira os limites de peso: use só números."; return; }
      if (!pessoas.length && !carros.length) { monEl("monEscCadastro").close(); return; }
      botao.disabled = true;
      aviso.textContent = "Salvando...";
      try {
        await monEscSalvarAgora();
        await req(`${monUrl("escala")}/${monEsc.filial}/cadastro`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pessoas, carros }) });
        monEl("monEscCadastro").close();
        await monEscCarregar();
        monRecado("Equipe e carros salvos.");
      } catch (error) { aviso.textContent = error.message || "Não consegui salvar."; }
      finally { botao.disabled = false; }
    }
    async function monEscAusencia(pedido, erro) {
      try { await monEscSalvarAgora(); await pedido(); await monEscCarregar(); renderMonEscCadastro(); }
      catch (error) { erro(error.message || "Não consegui salvar."); }
    }

    // ---------------------------------------------------------------- eventos
    function setupMonEscala() {
      const aba = monEl("monEscala");
      const dados = monEl("monEscDados");
      aba.addEventListener("click", event => {
        const achar = s => event.target.closest(s);
        let el;
        if ((el = achar("[data-esc-dia]"))) { monEsc.modo = "dia"; monEscIr(el.dataset.escDia); }
        else if (achar("[data-esc-modo]")) { monEscFecharEditor(true); monEsc.modo = monEsc.modo === "semana" ? "dia" : "semana"; renderMonEscala(); }
        else if ((el = achar("[data-esc-semana]"))) monEscIr(Number(el.dataset.escSemana) ? monEscSoma(monEsc.dia, Number(el.dataset.escSemana)) : monEscIso(new Date()));
        else if (achar("[data-esc-cadastro]")) { if (monEsc.dados) monEscAbrirCadastro(); }
        else if ((el = achar("[data-esc-sugerir]"))) monEscSugestao(el);
        else if ((el = achar("[data-esc-clientes]"))) {
          const qual = el.dataset.escClientes;
          if (qual === "falta") monEscAbrirClientes("Clientes sem rota", monEsc.peso.sem_rota.flatMap(c => c.clientes.map(x => ({ ...x, cidade: c.cidade }))));
          else monEscAbrirClientes(monEscLinhas()[Number(qual)].rota, monEscDaRota(Number(qual)).clientes);
        }
        else if ((el = achar("[data-esc-ensinar]"))) monEscAbrirEnsinar(el.dataset.escEnsinar);
        else if (achar("[data-esc-imagem]")) monEscAbrirImagem();
        else if ((el = achar("[data-esc-acao]"))) monEscAcao(el.dataset.escAcao);
        else if ((el = achar("[data-esc-por]"))) {
          // O nome usado sai da lista: o foco passa para o seguinte, para ir pondo vários em sequência.
          const daLista = () => Array.from(aba.querySelectorAll(`[data-esc-por="${el.dataset.escPor}"]`));
          const posicao = daLista().indexOf(el);
          monEscPorNaVaga(el.dataset.escPor, el.dataset.valor);
          const restam = daLista();
          restam[Math.min(posicao, restam.length - 1)]?.focus({ preventScroll: true });
        }
        else if ((el = achar("[data-esc-resolver]"))) monEscResolver(el.dataset.escResolver);
        else if (achar("[data-esc-salvar]")) { monEsc.falha = ""; monEscSalvarAgora(); }
        else if ((el = achar("[data-esc-abrir]"))) monEscAbrirRota(Number(el.dataset.escAbrir));
        else if ((el = achar("[data-esc-ir]"))) {
          const [l, c] = el.dataset.escIr.split(":").map(Number);
          if (MON_ESC_CELULAR.matches) { if (monEsc.pode) monEscAbrirRota(l); } else { monEsc.sel = { l, c, l2: l, c2: c }; monEscFocar(); }
        }
        else if ((el = achar("[data-esc-linha]"))) { const l = Number(el.dataset.escLinha); monEsc.sel = { l, c: 0, l2: event.shiftKey ? monEsc.sel.l : l, c2: MON_ESC_COLUNAS.length - 1 }; monEscFocar(); }
      });
      dados.addEventListener("toggle", event => {
        if (event.target.matches(".mon-esc-avisos")) monEsc.avisosAbertos = event.target.open;
        if (event.target.matches("details.mon-esc-livres")) monEsc.livresAbertos = event.target.open;
      }, true);
      // Mouse na grade: clique marca, arrastar seleciona, dois cliques editam.
      dados.addEventListener("mousedown", event => {
        const td = event.target.closest(".mon-esc-grade td");
        if (!td || event.target.matches("input") || event.button) return;
        event.preventDefault();
        monEscFecharEditor(true);
        const l = Number(td.dataset.l), c = Number(td.dataset.c);
        if (event.shiftKey) { monEsc.sel.l2 = l; monEsc.sel.c2 = c; monEscPintar(); return; }
        monEsc.sel = { l, c, l2: l, c2: c };
        monEsc.tocou = true;
        monEsc.arraste = true;
        monEscFocar();
      });
      dados.addEventListener("mouseover", event => {
        const td = monEsc.arraste && event.target.closest(".mon-esc-grade td");
        if (td) { monEsc.sel.l2 = Number(td.dataset.l); monEsc.sel.c2 = Number(td.dataset.c); monEscPintar(); }
      });
      document.addEventListener("mouseup", () => { monEsc.arraste = null; });
      dados.addEventListener("dblclick", event => { if (event.target.closest(".mon-esc-grade td") && !monEsc.editor) monEscEditar(); });
      dados.addEventListener("keydown", monEscTecla);
      dados.addEventListener("copy", event => monEscCopiar(event, false));
      dados.addEventListener("cut", event => monEscCopiar(event, monEsc.pode));
      dados.addEventListener("paste", monEscColar);
      // Arrastar quem está livre até a célula.
      const alvoDoArraste = event => monEsc.puxando && event.target.closest(monEsc.puxando.tipo === "rota" ? ".mon-esc-grade td.is-rota" : ".mon-esc-grade td:not(.is-peso):not(.is-rota):not(.is-pernoite)");
      dados.addEventListener("dragstart", event => {
        const chip = event.target.closest("[data-esc-por]");
        if (!chip) return;
        monEsc.puxando = { tipo: chip.dataset.escPor, valor: chip.dataset.valor };
        event.dataTransfer.setData("text/plain", chip.dataset.valor);
        event.dataTransfer.effectAllowed = "copy";
      });
      dados.addEventListener("dragover", event => {
        const td = alvoDoArraste(event);
        dados.querySelectorAll(".is-alvo").forEach(x => { if (x !== td) x.classList.remove("is-alvo"); });
        if (!td || (monEsc.puxando.tipo === "carro") !== td.classList.contains("is-carro")) return;
        event.preventDefault();
        td.classList.add("is-alvo");
      });
      dados.addEventListener("drop", event => {
        const td = alvoDoArraste(event);
        if (!td) return;
        event.preventDefault();
        const { tipo, valor } = monEsc.puxando;
        monEscPorNaVaga(tipo, valor, { l: Number(td.dataset.l), campo: MON_ESC_COLUNAS[Number(td.dataset.c)].campo });
      });
      dados.addEventListener("dragend", () => { monEsc.puxando = null; dados.querySelectorAll(".is-alvo").forEach(x => x.classList.remove("is-alvo")); });
      const sugestoes = monEl("monEscSugestoes");
      sugestoes.addEventListener("mousedown", event => {
        event.preventDefault(); // o foco continua na célula
        const opcao = event.target.closest("[data-esc-opcao]");
        if (!opcao || !monEsc.editor) return;
        monEsc.editor.entrada.value = opcao.dataset.escOpcao;
        monEscFecharEditor(true);
        monEscTab(1);
      });
      window.addEventListener("scroll", event => { if (monEsc.editor && event.target !== sugestoes) monEscPosicionarSugestoes(); }, true);
      monEl("monEscFilial").addEventListener("change", () => monEscCarregar());
      MON_ESC_CELULAR.addEventListener("change", renderMonEscala);
      window.addEventListener("beforeunload", event => { if (monEsc.sujos.size) { monEscSalvarAgora(); event.preventDefault(); } });

      const rota = monEl("monEscRota");
      rota.addEventListener("focusin", event => { const campo = event.target.dataset.escCampo; if (campo && campo !== monEsc.campoRota) { monEsc.campoRota = campo; monEscOpcoesDaRota(campo); if (MON_ESC_COLUNAS.some(c => c.campo === campo && c.tipo === "pessoa")) monEscBuscarQuem(monEsc.rota, () => { if (monEsc.campoRota === campo) monEscOpcoesDaRota(campo); }); } });
      rota.addEventListener("input", event => { if (event.target.dataset.escCampo) monEscOpcoesDaRota(event.target.dataset.escCampo); });
      rota.addEventListener("change", event => {
        if (event.target.id === "monEscDestaque") monEscMudar(linhas => { while (linhas.length <= monEsc.rota) linhas.push({}); linhas[monEsc.rota].destaque = event.target.checked ? "1" : ""; });
        if (event.target.dataset.escCampo) monEscGravarCampo(event.target.dataset.escCampo); });
      rota.addEventListener("click", async event => {
        const el = event.target.closest("[data-esc-escolher]");
        if (el) { monEl(`monEscCampo-${monEsc.campoRota}`).value = el.dataset.escEscolher; monEscGravarCampo(monEsc.campoRota); monEscOpcoesDaRota(""); monEsc.campoRota = ""; }
        else if (event.target.closest("[data-esc-rota-apagar]")) { const i = monEsc.rota; rota.close(); if (i < monEscLinhas().length) { monEscMudar(linhas => linhas.splice(i, 1)); monRecado("Rota apagada. Use Desfazer para voltar."); } }
      });
      const cad = monEl("monEscCadastro");
      const imagem = monEl("monEscImagem");
      imagem.addEventListener("click", event => { const el = event.target.closest("[data-esc-img]"); if (el) monEscMandarImagem(el.dataset.escImg); });
      const sugestao = monEl("monEscSugestao");
      sugestao.addEventListener("change", event => {
        const i = event.target.dataset.escUsar;
        if (i === undefined) return;
        if (i === "todas") monEsc.sugestao.forEach(s => { s.usar = event.target.checked; }); else monEsc.sugestao[Number(i)].usar = event.target.checked;
        sugestao.querySelectorAll("[data-esc-usar]").forEach(x => { if (x.dataset.escUsar !== "todas") x.checked = monEsc.sugestao[Number(x.dataset.escUsar)].usar; });
        monEscContarSugestao();
      });
      sugestao.addEventListener("click", event => {
        if (event.target.closest("[data-esc-sug-usar]")) monEscUsarSugestao();
        else if (event.target.closest("[data-esc-sug-trazer]")) { sugestao.close(); monEscAbrirCadastro("antigas"); }
      });
      const clientes = monEl("monEscClientes");
      clientes.addEventListener("submit", event => { event.preventDefault(); monEscGuardarApelido(monEl("monEscApelido").value.trim().toUpperCase(), monEl("monEscApelidoCidades").value.trim()); });
      clientes.addEventListener("click", event => { const el = event.target.closest("[data-esc-esquecer]"); if (el) monEscGuardarApelido(el.dataset.escEsquecer, ""); });
      [rota, cad, imagem, sugestao, clientes].forEach(d => d.addEventListener("click", event => { if (event.target === d || event.target.closest("[data-esc-fechar]")) d.close(); }));
      const anotar = event => {
        const t = event.target;
        const [lista, marca] = t.dataset.escPessoa ? [monEsc.cad.pessoas, t.dataset.escPessoa] : t.dataset.escCarro ? [monEsc.cad.carros, t.dataset.escCarro] : [];
        if (!lista) return;
        const [i, campo] = marca.split(":");
        lista[i][campo] = t.type === "checkbox" ? t.checked : t.value;
        // Mudou para "Só puxa o carro": o campo ao lado vira "Puxa para".
        if (campo === "funcao" && event.type === "change") {
          const rol = cad.querySelector(".mon-esc-rol");
          const onde = rol.scrollTop;
          renderMonEscCadastro();
          cad.querySelector(".mon-esc-rol").scrollTop = onde;
          cad.querySelector(`[data-esc-pessoa="${i}:funcao"]`)?.focus({ preventScroll: true });
        }
      };
      cad.addEventListener("change", event => { if (event.target.id === "monEscArquivo") monEscImportar(false); });
      cad.addEventListener("input", anotar);
      cad.addEventListener("change", anotar);
      cad.addEventListener("paste", event => {
        const marca = event.target.dataset.escCarro;
        const linhas = event.clipboardData.getData("text/plain").replace(/\r/g, "").trim().split("\n").map(l => l.split("\t"));
        if (!marca?.endsWith(":placa") || (linhas.length < 2 && linhas[0].length < 2)) return;
        event.preventDefault();
        monEsc.cad.carros.splice(Number(marca.split(":")[0]), 1);
        linhas.forEach(([placa, limite = ""]) => {
          const p = monEscPlaca(placa);
          if (!p) return;
          const ja = monEsc.cad.carros.find(c => c.placa === p);
          if (ja) ja.limite = limite.trim() || ja.limite; else monEsc.cad.carros.push({ placa: p, limite: limite.trim(), ativo: true, novo: true });
        });
        renderMonEscCadastro();
      });
      cad.addEventListener("click", event => {
        const achar = s => event.target.closest(s);
        let el;
        if ((el = achar("[data-esc-cad]"))) { monEsc.cad.parte = el.dataset.escCad; renderMonEscCadastro(); }
        else if ((el = achar("[data-esc-nova]"))) {
          const pessoa = el.dataset.escNova === "pessoa";
          if (pessoa) monEsc.cad.pessoas.push({ id: "", apelido: "", nome: "", funcao: "AJUDANTE", ativo: true, so_rotas: "", puxa: "" }); else monEsc.cad.carros.push({ placa: "", limite: "", ativo: true, novo: true });
          renderMonEscCadastro();
          Array.from(cad.querySelectorAll(pessoa ? '[data-esc-pessoa$=":apelido"]' : '[data-esc-carro$=":placa"]')).pop()?.focus();
        }
        else if (achar("[data-esc-importar]")) monEscImportar(true);
        else if ((el = achar("[data-esc-cad-salvar]"))) monEscSalvarCadastro(el);
        else if ((el = achar("[data-esc-aus-tirar]"))) monEscAusencia(() => req(`${monUrl("escala")}/${monEsc.filial}/ausencias/${el.dataset.escAusTirar}`, { method: "DELETE" }), monRecado);
      });
      cad.addEventListener("submit", event => {
        event.preventDefault();
        const corpo = { pessoa: monEl("monEscAusPessoa").value, tipo: monEl("monEscAusTipo").value, de: monEl("monEscAusDe").value, ate: monEl("monEscAusAte").value };
        monEscAusencia(() => req(`${monUrl("escala")}/${monEsc.filial}/ausencias`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(corpo) }), texto => { monEl("monEscAusErro").textContent = texto; });
      });
    }
