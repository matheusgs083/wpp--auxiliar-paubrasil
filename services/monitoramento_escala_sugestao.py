"""Sugestão de escala: aprende com os dias já montados e com o peso da crítica.

Nada aqui grava. Entram a escala do dia como está, o histórico da operação e quem está livre; sai uma
proposta só para as células vazias, com o motivo de cada escolha, para a pessoa conferir antes de usar.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, timedelta
from functools import lru_cache
from math import ceil, log1p
from statistics import median
from typing import Any

from bot_api.services.entrega_frota_service import normalize_placa
from bot_api.services.monitoramento_escala import CAMPOS, PESSOAS, PUXADA, dorme_fora, peso_da_linha, reconhecer, sem_quem_puxe, situacao_do_dia
from bot_api.services.monitoramento_escala_rotas import DIVISAO, RECADO, SEM_CONTA, achar_lugar, calcular, comparavel_com_sinais, kg_br as _kg, palavras as _palavras
from bot_api.services.monitoramento_escala_texto import comparavel, limpar

SEMANAS = 18
MINIMO_DIAS = 5
SEMANAS_DE_DESENHO = 4
FOLGA_DOS_MAIORES = 1.05
TOLERANCIA = 1.02
CIDADE_PEQUENA = 1500  # kg: cidade nova com menos que isto não ganha carro, fica na lista do que falta
MAX_ROTAS = 40
PERDE_POR_SEMANA = 0.85  # o que foi feito há um mês vale perto da metade do que foi feito ontem
MESMO_MOTORISTA = 3
DA_ROTA = 1.0
DA_PESSOA = 0.7
DUPLA = 2.0
PRESENTE = 0.6  # quem aparece na escala quase todo dia, contra o diarista de uma vez só
FOLGOU = 0.05
# Quem tem rota certa amanhã não deve dormir fora hoje: a rota dele ficaria sem ele.
DORME_E_FALTA = 4.0
SEMANAS_DA_CERTA = 8
NAO_PODE = -1000.0
MINIMO_DA_CERTA = 3
VAGA = "*"
NAO_E_CIDADE = RECADO | SEM_CONTA


class PoucoHistorico(ValueError):
    """Ainda não há dias suficientes para aprender."""


# ---------------------------------------------------------------- cidades escritas à mão
class Cidades:
    """Dá um nome só para cada cidade. As da crítica valem primeiro; depois, as mais escritas."""

    def __init__(self, da_critica: Iterable[str], rotas: Iterable[str], apelidos: Mapping[str, str] | None = None) -> None:
        self._nomes: dict[tuple[str, ...], str] = {}
        self._apelidos = {_palavras(n): t for n, t in (apelidos or {}).items()}
        for cidade in da_critica:
            if (p := _palavras(cidade)) and p != ("SEM", "CIDADE"):
                self._nomes.setdefault(p, limpar(cidade).upper())
        escritas: dict[tuple[str, ...], Counter[str]] = defaultdict(Counter)
        for rota in rotas:
            for p, texto, _ in self._pedacos(rota):
                escritas[p][texto] += 1
        vistas = {p: sum(textos.values()) for p, textos in escritas.items()}
        for p, _ in sorted(vistas.items(), key=lambda x: (-x[1], len(x[0]), x[0])):
            if self._achar(p) is None:
                self._nomes[p] = escritas[p].most_common(1)[0][0]
        self._cache: dict[str, tuple[tuple[str, bool], ...]] = {}

    def _pedacos(self, rota: str) -> list[tuple[tuple[str, ...], str, bool]]:
        """Palavras, texto e se são só os maiores, para cada lugar da rota."""
        pedacos: list[tuple[tuple[str, ...], str, bool]] = []
        for pedaco in DIVISAO.split(comparavel_com_sinais(rota))[::2]:
            todas = _palavras(pedaco)
            if (outro := self._apelidos.get(todas)) and outro != rota:
                pedacos += self._pedacos(outro)
                continue
            p, maiores = tuple(x for x in todas if x not in NAO_E_CIDADE), "MAIORES" in todas
            if p and len("".join(p)) >= 4 and not SEM_CONTA & set(todas):
                texto = " ".join(t for t in pedaco.split() if not any(c.isdigit() for c in t) and t != "MAIORES")
                pedacos.append((p, texto, maiores))
            elif maiores and not p and pedacos:
                pedacos[-1] = (*pedacos[-1][:2], True)
        return pedacos

    def _achar(self, p: tuple[str, ...]) -> str | None:
        achado = achar_lugar(p, self._nomes)
        return achado[0] if achado else None

    def partes(self, rota: str) -> tuple[tuple[str, bool], ...]:
        if rota not in self._cache:
            partes: dict[str, bool] = {}
            for p, _, maiores in self._pedacos(rota):
                if nome := self._achar(p):
                    partes[nome] = partes.get(nome, True) and maiores
            self._cache[rota] = tuple(partes.items())
        return self._cache[rota]

    def da_rota(self, rota: str) -> tuple[str, ...]:
        return tuple(c for c, _ in self.partes(rota))


def parecidas(a: Sequence[str], b: Sequence[str]) -> float:
    """1 quando a cidade principal (a primeira) é a mesma; menos quando só parte coincide."""
    if not a or not b:
        return 0.0
    comuns = len(set(a) & set(b))
    return 1.0 if a[0] == b[0] else 0.7 * comuns / min(len(a), len(b))


@lru_cache(maxsize=65536)
def mesmo_jeito(a: str, b: str) -> float:
    """PATOS, PATOS MAIORES e PATOS MERCADO são a mesma cidade, mas vai outro carro e outra equipe."""
    x, y = set(_palavras(a)), set(_palavras(b))
    return 0.6 + 0.4 * len(x & y) / len(x | y) if x and y else 1.0


# ---------------------------------------------------------------- o que o histórico ensina
class Historico:
    def __init__(self, dias: Mapping[str, Sequence[Mapping[str, str]]], dia: date, cidades: Cidades, nomes: Any) -> None:
        self.viagens: list[dict[str, Any]] = []
        for iso, linhas in sorted(dias.items()):
            quando = date.fromisoformat(iso)
            for l in linhas:
                if not (l.get("placa") or any(l.get(c) for c in PESSOAS)):
                    continue  # "SEGURAR 13092": recado, não rota
                self.viagens.append({
                    "dia": quando, "peso_no_tempo": PERDE_POR_SEMANA ** ((dia - quando).days / 7), "rota": l.get("rota", ""), "cidades": cidades.da_rota(l.get("rota", "")), "placa": normalize_placa(l.get("placa")),
                    "kg": peso_da_linha(l), "dorme": dorme_fora(l.get("pernoite")), "ajudante2": limpar(l.get("ajudante2")),
                    **{f"q_{c}": tuple(n for n in nomes(l.get(c)) if n) for c in PESSOAS},
                })

    def parecidas(self, cidades: Sequence[str], rota: str = "") -> list[tuple[float, dict[str, Any]]]:
        return [(s * v["peso_no_tempo"] * mesmo_jeito(rota, v["rota"]), v) for v in self.viagens if (s := parecidas(cidades, v["cidades"])) >= 0.35]


def menor_custo(custos: list[list[float]]) -> list[int]:
    """Para cada linha, a coluna que dá o menor custo somado (método húngaro). Exige colunas >= linhas."""
    n, m = len(custos), len(custos[0]) if custos else 0
    u, v, par, caminho = [0.0] * (n + 1), [0.0] * (m + 1), [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        par[0], j0 = i, 0
        menor, usado = [float("inf")] * (m + 1), [False] * (m + 1)
        while True:
            usado[j0] = True
            i0, delta, j1 = par[j0], float("inf"), 0
            for j in range(1, m + 1):
                if usado[j]:
                    continue
                atual = custos[i0 - 1][j - 1] - u[i0] - v[j]
                if atual < menor[j]:
                    menor[j], caminho[j] = atual, j0
                if menor[j] < delta:
                    delta, j1 = menor[j], j
            for j in range(m + 1):
                if usado[j]:
                    u[par[j]] += delta
                    v[j] -= delta
                else:
                    menor[j] -= delta
            j0 = j1
            if par[j0] == 0:
                break
        while j0:
            par[j0] = par[caminho[j0]]
            j0 = caminho[j0]
    escolha = [-1] * n
    for j in range(1, m + 1):
        if par[j]:
            escolha[par[j] - 1] = j - 1
    return escolha


def distribuir(pontos: list[list[float]], vazio: float = -5.0) -> list[int | None]:
    """Maior soma de pontos, uma coluna por linha. ``None`` quando não sobrou ninguém."""
    if not pontos:
        return []
    colunas = len(pontos[0])
    escolha = menor_custo([[-p for p in linha] + [-vazio] * len(pontos) for linha in pontos])
    return [j if j < colunas else None for j in escolha]


# ---------------------------------------------------------------- rotas a partir do peso da crítica
def montar_rotas(pesos: Mapping[str, float], historico: Historico, maior_carro: float, carros_livres: int = MAX_ROTAS) -> list[dict[str, Any]]:
    """Junta as cidades que costumam ir no mesmo carro e divide as que não cabem num só."""
    vezes: Counter[str] = Counter()
    juntas: Counter[frozenset[str]] = Counter()
    for v in historico.viagens:
        for c in v["cidades"]:
            vezes[c] += v["peso_no_tempo"]
        for i, a in enumerate(v["cidades"]):
            for b in v["cidades"][i + 1:]:
                juntas[frozenset((a, b))] += v["peso_no_tempo"]
    grupos: dict[str, list[str]] = {c: [c] for c in pesos}
    pares = sorted(((n / min(vezes[a], vezes[b]), a, b) for par, n in juntas.items() for a, b in [sorted(par)] if a in pesos and b in pesos), reverse=True)
    for forca, a, b in pares:
        ga, gb = grupos[a], grupos[b]
        if forca < 0.45 or ga is gb or sum(pesos[c] for c in ga + gb) > maior_carro:
            continue
        ga.extend(gb)
        for c in gb:
            grupos[c] = ga
    divisao = []
    for grupo in {id(g): g for g in grupos.values()}.values():
        grupo.sort(key=lambda c: -pesos[c])
        total = sum(pesos[c] for c in grupo)
        cargas = [v["kg"] for s, v in historico.parecidas(grupo) if v["kg"]]
        costume = min(median(cargas), maior_carro) if cargas else maior_carro
        minimo = max(ceil(total / maior_carro - 1e-9), 1)
        divisao.append({"grupo": grupo, "total": total, "minimo": minimo, "carros": max(minimo, round(total / max(costume, 1000)))})
    # Mais rotas do que carros: aperta primeiro onde cada carro sairia mais leve.
    while sum(d["carros"] for d in divisao) > carros_livres and (folga := [d for d in divisao if d["carros"] > d["minimo"]]):
        min(folga, key=lambda d: d["total"] / (d["carros"] - 1))["carros"] -= 1
    rotas = [
        {"rota": "/".join(d["grupo"]), "kg": d["total"] / d["carros"], "parte": (n + 1, d["carros"]), "nova": not any(vezes[c] for c in d["grupo"])}
        for d in divisao for n in range(d["carros"])
    ]
    return sorted(rotas, key=lambda r: (r["nova"], -r["kg"]))[:MAX_ROTAS]


def rotas_de_costume(pesos: Mapping[str, float] | None, dias: Mapping[str, Sequence[Mapping[str, str]]], dia: date, cidades: Cidades, maior_carro: float, carros_livres: int = MAX_ROTAS) -> tuple[list[dict[str, Any]], str]:
    """O desenho de um dia igual da semana (SOLEDADE/OLIVEDOS, SOLEDADE MAIORES...), ajustado ao peso de hoje.

    Entre as últimas semanas vale a que tinha a carga mais parecida com a de hoje.
    """
    iguais = [iso for iso in sorted(dias, reverse=True) if date.fromisoformat(iso).weekday() == dia.weekday()][:SEMANAS_DE_DESENHO]
    desenhos = []
    for n, iso in enumerate(iguais):
        rotas = []
        for l in dias[iso]:
            partes = cidades.partes(l.get("rota", ""))
            if pesos is not None:
                partes = tuple((c, m) for c, m in partes if c in pesos)
            if partes and (l.get("placa") or any(l.get(c) for c in PESSOAS)):
                rotas.append({"partes": partes, "antes": peso_da_linha(l) or 0})
        if not rotas:
            continue
        nota = 0.05 * n
        if pesos:
            levou: Counter[str] = Counter()
            for r in rotas:
                for c, _ in r["partes"]:
                    levou[c] += r["antes"] / len(r["partes"])
            hoje, total = sum(pesos.values()), sum(levou.values()) or 1
            nota += sum(abs(kg / hoje - levou[c] / total) for c, kg in pesos.items()) + 0.5 * abs(total - hoje) / hoje
        desenhos.append((nota, iso, rotas))
    if not desenhos:
        return [], ""
    _, iso, rotas = min(desenhos, key=lambda d: d[0])
    if pesos is None:
        return [{"partes": r["partes"], "kg": r["antes"], "grupo": None} for r in rotas][:MAX_ROTAS], iso
    normal = min(median([peso_da_linha(l) or 0 for ls in dias.values() for l in ls if l.get("placa") and peso_da_linha(l)] or [maior_carro]), maior_carro)
    grupos = []
    for grupo in _que_dividem_cidade(rotas):
        total = sum(pesos[c] for c in {c for r in grupo for c, _ in r["partes"]})
        costume = min(median([r["antes"] for r in grupo if r["antes"]] or [maior_carro]), maior_carro)
        principal = max({c for r in grupo for c, _ in r["partes"]}, key=lambda c: pesos[c])
        while total / len(grupo) > min(max(1.4 * costume, normal), maior_carro) and len(grupo) < MAX_ROTAS:
            grupo.append({"partes": ((principal, True),), "antes": costume})
        while len(grupo) > 1 and total / (len(grupo) - 1) <= 1.05 * costume and (sai := _dispensavel(grupo)):
            grupo.remove(sai)
        grupos.append((grupo, total, costume, principal))
    # Mais linhas do que carros: junta primeiro onde o carro sairia mais leve.
    while sum(len(g) for g, *_ in grupos) > carros_livres:
        podem = [(total / (len(g) - 1), n, sai) for n, (g, total, *_) in enumerate(grupos) if len(g) > 1 and total / (len(g) - 1) <= maior_carro and (sai := _dispensavel(g))]
        if not podem:
            break
        _, n, sai = min(podem, key=lambda x: x[:2])
        grupos[n][0].remove(sai)
    saida = []
    for grupo, total, costume, principal in grupos:
        base = sum(r["antes"] or costume for r in grupo)
        # Cidade que ficou só com linha de MAIORES precisa de alguém para levar os menores.
        so_maiores = {c for r in grupo for c, _ in r["partes"]} - {c for r in grupo for c, m in r["partes"] if not m}
        for c in so_maiores:
            dono = next(r for r in reversed(grupo) if c in dict(r["partes"]))
            dono["partes"] = tuple((x, m and x != c) for x, m in dono["partes"])
        for r in grupo:
            saida.append({"partes": r["partes"], "kg": total * (r["antes"] or costume) / base, "grupo": principal if len(grupo) > 1 else None})
    return saida[:MAX_ROTAS], iso


def _que_dividem_cidade(rotas: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    grupos: list[tuple[set[str], list[dict[str, Any]]]] = []
    for r in rotas:
        nomes, juntas = {c for c, _ in r["partes"]}, [r]
        outros = []
        for cs, rs in grupos:
            if cs & nomes:
                nomes, juntas = nomes | cs, rs + juntas
            else:
                outros.append((cs, rs))
        grupos = [*outros, (nomes, juntas)]
    return [rs for _, rs in grupos]


def _dispensavel(grupo: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A linha que pode sair sem deixar cidade descoberta; primeiro as de MAIORES."""
    for r in sorted(reversed(grupo), key=lambda r: not all(m for _, m in r["partes"])):
        if {c for c, _ in r["partes"]} <= {c for o in grupo if o is not r for c, _ in o["partes"]}:
            return r
    return None


# ---------------------------------------------------------------- a sugestão
def sugerir(semana: Mapping[str, Any], dias: Mapping[str, Sequence[Mapping[str, str]]], dia: date, *, critica: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """``semana`` é a da tela (equipe, carros, ausências); ``dias``, o histórico antes do dia; ``critica``, os clientes com peso."""
    dias = {iso: ls for iso, ls in dias.items() if iso < dia.isoformat() and any(l.get(c) for l in ls for c in PESSOAS)}
    if len(dias) < MINIMO_DIAS:
        raise PoucoHistorico(f"Para sugerir, preciso de pelo menos {MINIMO_DIAS} dias de escala guardados antes deste. Há {len(dias)}.")
    nomes = reconhecer(semana["pessoas"])
    atuais = [dict(l) for l in (semana["dias"].get(dia.isoformat()) or {}).get("linhas", [])]
    clientes = critica["clientes"] if critica and critica["dia"] == dia.isoformat() else None
    apelidos = semana.get("apelidos") or {}
    cidades = Cidades(dict.fromkeys(c["cidade"] for c in clientes or ()), [l.get("rota", "") for ls in [*dias.values(), atuais] for l in ls], apelidos)
    historico = Historico(dias, dia, cidades, nomes)
    situacao = situacao_do_dia(semana, dia)
    livres = [c for c in semana["carros"] if c["ativo"] and situacao["carros"].get(c["placa"]) == "livre" and c["placa"] not in semana["outros_carros"].get(dia.isoformat(), {})]
    levou = defaultdict(list)
    for v in historico.viagens:
        if v["kg"]:
            levou[v["placa"]].append(v["kg"])
    # Sem limite no cadastro, vale o que o carro costuma levar.
    limite = {c["placa"]: c["peso_limite"] or (median(levou[c["placa"]]) if levou[c["placa"]] else None) for c in semana["carros"]}
    maior = max([limite[c["placa"]] for c in livres if limite[c["placa"]]] or [max((v["kg"] or 0 for v in historico.viagens), default=0) or 10_000])
    conta = lambda ls: calcular(ls, clientes, apelidos=apelidos, limites={c["placa"]: c["peso_limite"] for c in semana["carros"]}) if clientes else None  # noqa: E731

    linhas = [{"linha": l, "novos": [], "motivos": []} for l in atuais]
    agora = conta(atuais)
    for n, x in enumerate(linhas):
        x["kg"] = (agora["linhas"][n]["kg"] if agora else None) or peso_da_linha(x["linha"])
    novas: list[dict[str, Any]] = []
    base = ""
    if clientes:
        cobertas = {c for l in atuais for c in cidades.da_rota(l.get("rota", ""))}
        pesos = {c["cidade"]: float(c["kg"]) for c in agora["sem_rota"] if c["cidade"] not in cobertas and comparavel(c["cidade"]) != "SEM CIDADE"}
        if pesos:
            novas, base = rotas_de_costume(pesos, dias, dia, cidades, maior, max(len(livres) - sum(1 for l in atuais if l.get("rota") and not l.get("placa")), 1))
            desenhadas = {c for r in novas for c, _ in r["partes"]}
            resto = montar_rotas({c: kg for c, kg in pesos.items() if c not in desenhadas}, historico, maior) if set(pesos) - desenhadas else []
            novas += [{"partes": tuple((c, False) for c in r["rota"].split("/")), "kg": r["kg"], "grupo": r["rota"] if r["parte"][1] > 1 else None, "nova": r["nova"]} for r in resto if not (r["nova"] and r["kg"] < CIDADE_PEQUENA)]
    elif not any(l.get("rota") for l in atuais):
        novas, base = rotas_de_costume(None, dias, dia, cidades, maior)
    for r in novas:
        texto = "/".join(f"{c} MAIORES" if m else c for c, m in r["partes"])
        linhas.append({
            "linha": {**dict.fromkeys(CAMPOS, ""), "rota": texto}, "novos": ["rota"], "kg": r["kg"] or None, "divide": r["grupo"], "maiores": any(m for _, m in r["partes"]),
            "motivos": ["Não achei esta cidade nas escalas antigas: veja se junta com outra rota."] if r.get("nova") else [],
        })

    abertas = [x for x in linhas if x["linha"].get("rota") and not x["linha"]["rota"].upper().startswith("SEGURAR")]
    for x in abertas:
        x["cidades"] = cidades.da_rota(x["linha"]["rota"])
        x["antes"] = historico.parecidas(x["cidades"], x["linha"]["rota"])
        x["ja_fez"], x["dupla_de"], x["nunca"] = [], [], []
    _pernoites(abertas)
    _carros(abertas, livres, limite)
    _gente(abertas, semana, situacao, historico, dias, dia, nomes)
    # Com a placa escolhida, o peso de cada linha é o dos clientes de verdade.
    final = conta([x["linha"] for x in linhas])
    # Carro sugerido não sai acima do limite do cadastro: o que não cabe aparece em "sem rota", para a pessoa decidir.
    do_carro = {c["placa"]: c["peso_limite"] for c in livres}
    for _ in range(3 if final else 0):
        passou = [x for x, c in zip(linhas, final["linhas"]) if "placa" in x["novos"] and "peso" not in x["novos"] and not x["linha"].get("peso") and (cabe := do_carro.get(x["linha"]["placa"])) and (c["kg"] or 0) > cabe * TOLERANCIA]
        if not passou:
            break
        for x in passou:
            _por(x, "peso", str(int(do_carro[x["linha"]["placa"]] // 10 * 10)))
        final = conta([x["linha"] for x in linhas])
    for n, x in enumerate(linhas):
        if final:
            x["kg"] = final["linhas"][n]["kg"]
        elif "rota" in x["novos"] and x["kg"]:
            x["linha"] |= {"kg": str(round(x["kg"])), "kg_de": f"{x['linha']['rota']}|{x['linha']['peso']}"}
    _motivos_do_carro(abertas, do_carro)
    for x in abertas:
        if x["ja_fez"]:
            x["motivos"].append(f"Já fizeram esta rota: {', '.join(x['ja_fez'])}.")
        x["motivos"] += x["dupla_de"]
        if x["nunca"]:
            x["motivos"].append(f"Sem histórico nesta rota: {', '.join(x['nunca'])}.")
    # Só entra na conta a carga que ainda não tinha carro, contra os carros que estavam livres.
    carga = sum(x["kg"] or 0 for x in abertas if "placa" in x["novos"] or not x["linha"].get("placa"))
    carga += sum(c["kg"] for c in final["sem_rota"]) if final else 0
    aguentam = sum(limite[c["placa"]] or 0 for c in livres)
    return {
        "falta_kg": round(max(carga - aguentam, 0)), "carga_kg": round(carga), "aguentam_kg": round(aguentam),
        "linhas": [{"linha": x["linha"], "novos": x["novos"], "motivos": x["motivos"], "kg": None if x["kg"] is None else round(x["kg"])} for x in linhas],
        "sem_rota": [{"cidade": c["cidade"], "kg": c["kg"], "clientes": len(c["clientes"])} for c in final["sem_rota"]] if final else [],
        "sem_puxada": [
            {"motorista": p["apelido"], "quem": quem, "motivo": motivo.lower()}
            for p in semana["pessoas"] if (falta := sem_quem_puxe(semana["pessoas"], situacao["pessoas"]).get(p["id"])) for quem, motivo in [falta]
        ],
        "critica": bool(clientes), "base": base, "dias": len(dias), "de": min(dias), "ate": max(dias),
    }


def _por(x: dict[str, Any], campo: str, valor: str, motivo: str = "") -> None:
    x["linha"][campo] = valor
    x["novos"].append(campo)
    if motivo:
        x["motivos"].append(motivo)


def _pernoites(abertas: list[dict[str, Any]]) -> None:
    for x in abertas:
        if x["linha"].get("pernoite"):
            continue
        total = sum(s for s, _ in x["antes"])
        fora = sum(s for s, v in x["antes"] if v["dorme"])
        dorme = total > 0 and fora / total > 0.5
        vezes = sum(1 for _, v in x["antes"] if v["dorme"])
        _por(x, "pernoite", "OK" if dorme else "NOK", f"Dormiu fora em {vezes} das {len(x['antes'])} vezes que foi." if dorme else "")


def _carros(abertas: list[dict[str, Any]], livres: list[Mapping[str, Any]], limite: Mapping[str, float | None]) -> None:
    faltam = [x for x in abertas if not x["linha"].get("placa")]
    if not faltam or not livres:
        return
    pontos = []
    for x in faltam:
        total = sum(s for s, _ in x["antes"]) or 1
        linha = []
        for c in livres:
            cabe, p = limite[c["placa"]], sum(s for s, v in x["antes"] if v["placa"] == c["placa"]) / total
            if x["kg"] and cabe:
                sobra = (cabe - x["kg"]) / 1000
                # Passar do limite pesa muito mais do que sair com espaço vazio.
                p -= 2 + 3 * -sobra if sobra < 0 else 0.15 * sobra
            elif x["kg"]:
                p -= 1
            linha.append(p)
        pontos.append(linha)
    escolha = distribuir(pontos, vazio=-60.0)
    _trocar_carros(faltam, escolha, [limite[c["placa"]] for c in livres], pontos)
    for x, j in zip(faltam, escolha):
        if j is None:
            x["motivos"].append("Não sobrou carro livre.")
        else:
            _por(x, "placa", livres[j]["placa"])
    # Na rota dividida, o carro maior leva mais. Só a linha de MAIORES ganha limite; a outra fica com o resto.
    for irmaos in _divididas(faltam).values():
        cabem = [limite.get(x["linha"]["placa"]) for x in irmaos]
        if any(cabem):
            total, meio = sum(x["kg"] for x in irmaos), median(c for c in cabem if c)
            cabem = [c or meio for c in cabem]
            for x, cabe in zip(irmaos, cabem):
                x["kg"] = total * cabe / sum(cabem)
                if x.get("maiores") and not x["linha"].get("peso"):
                    _por(x, "peso", str(int(min(x["kg"] * FOLGA_DOS_MAIORES, cabe) // 50 * 50)))


def _divididas(linhas: list[dict[str, Any]]) -> dict[Any, list[dict[str, Any]]]:
    grupos: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for x in linhas:
        if x.get("divide") and x["kg"]:
            grupos[x["divide"]].append(x)
    return grupos


def _trocar_carros(faltam: list[dict[str, Any]], escolha: list[int | None], cabe: list[float | None], pontos: list[list[float]]) -> None:
    """Troca carros entre rotas enquanto isso tirar peso acima do limite. Os carros da mesma rota somam."""
    grupo = [x.get("divide") or n for n, x in enumerate(faltam)]
    total: Counter[Any] = Counter()
    for g, x in zip(grupo, faltam):
        total[g] += x["kg"] or 0

    def custo() -> float:
        leva: Counter[Any] = Counter()
        for g, j in zip(grupo, escolha):
            leva[g] += (cabe[j] or 0) if j is not None else 0
        sobra = sum(max(total[g] - leva[g], 0) for g in total) / 1000
        return 10 * sobra - sum(0.2 * max(pontos[n][j], -2) for n, j in enumerate(escolha) if j is not None)

    atual = custo()
    for _ in range(60):
        melhor = None
        parados = [j for j in range(len(cabe)) if j not in escolha]
        for a in range(len(escolha)):
            for b in range(a + 1, len(escolha)):
                if grupo[a] == grupo[b]:
                    continue
                escolha[a], escolha[b] = escolha[b], escolha[a]
                if (c := custo()) < atual - 1e-6 and (melhor is None or c < melhor[0]):
                    melhor = (c, a, escolha[a], b, escolha[b])
                escolha[a], escolha[b] = escolha[b], escolha[a]
            antes = escolha[a]
            for j in parados:
                escolha[a] = j
                if (c := custo()) < atual - 1e-6 and (melhor is None or c < melhor[0]):
                    melhor = (c, a, j, a, j)
            escolha[a] = antes
        if melhor is None:
            return
        atual, a, ja, b, jb = melhor
        escolha[a], escolha[b] = ja, jb


def _motivos_do_carro(abertas: list[dict[str, Any]], do_cadastro: Mapping[str, float | None]) -> None:
    for x in abertas:
        placa = x["linha"]["placa"] if "placa" in x["novos"] else ""
        if cabe := do_cadastro.get(placa):
            passa = (x["kg"] or 0) - cabe
            x["motivos"].append(f"{placa} passa {_kg(passa)} do limite." if passa > 5 else f"{placa} leva {_kg(cabe)}.")


class Gente:
    """Quanto cada pessoa combina com uma rota. Os pesos saíram das escolhas de setembro a novembro e foram conferidos em dezembro."""

    def __init__(self, historico: Historico, dia: date) -> None:
        self.historico = historico
        self.viagens_de: Counter[str] = Counter()
        self._ha_duas_semanas: Counter[str] = Counter()
        for v in historico.viagens:
            for n in {n for c in PESSOAS for n in v[f"q_{c}"]}:
                self.viagens_de[n] += v["peso_no_tempo"]
                self._ha_duas_semanas[n] += (dia - v["dia"]).days <= 14
        ultimo = max((v["dia"] for v in historico.viagens), default=None)
        self._rodou = {n for v in historico.viagens if v["dia"] == ultimo for c in PESSOAS for n in v[f"q_{c}"]}

    def costume(self, antes: Sequence[tuple[float, dict[str, Any]]], campos: Sequence[str]) -> Counter[str]:
        """De 0 a 1: em quantas das idas a esta rota a pessoa estava."""
        total = sum(s for s, _ in antes) or 1
        soma: Counter[str] = Counter()
        for s, v in antes:
            for n in {n for c in campos for n in v[f"q_{c}"]}:
                soma[n] += s / total
        return soma

    def dupla(self, motorista: str) -> Counter[str]:
        """De 0 a 1: em quantas saídas deste motorista a pessoa foi junto."""
        juntos = [v for v in self.historico.viagens if motorista and motorista in v["q_motorista"]]
        total = sum(v["peso_no_tempo"] for v in juntos)
        soma: Counter[str] = Counter()
        for v in juntos:
            for n in {*v["q_ajudante1"], *v["q_ajudante2"]}:
                soma[n] += v["peso_no_tempo"] / total
        return soma

    def nota(self, n: str, antes: Sequence[tuple[float, dict[str, Any]]], campos: Sequence[str], costume: Mapping[str, float], dupla: Mapping[str, float]) -> float:
        # Quem quase só faz esta rota é a escolha natural para ela, mesmo que outros também a façam.
        dedicada = sum(s for s, v in antes if any(n in v[f"q_{c}"] for c in campos)) / max(self.viagens_de[n], 1)
        return (
            DA_ROTA * log1p(10 * costume.get(n, 0)) + DA_PESSOA * log1p(10 * dedicada) + DUPLA * dupla.get(n, 0)
            + PRESENTE * min(self._ha_duas_semanas[n] / 10, 1) + (0 if n in self._rodou else FOLGOU)
        )


def rotas_certas(historico: Historico, dia: date) -> dict[str, dict[str, Any]]:
    """Quem quase sempre faz a mesma rota neste dia da semana: ADRIANO, na quinta, MALTA/SANTA GERTRUDES.

    Cidade que sai em vários carros no mesmo dia (PATOS) não prende ninguém: outro faz no lugar.
    """
    dias = sorted({v["dia"] for v in historico.viagens if v["dia"].weekday() == dia.weekday() and v["dia"] < dia})[-SEMANAS_DA_CERTA:]
    foi: dict[str, dict[str, set[date]]] = defaultdict(lambda: defaultdict(set))
    carros: Counter[str] = Counter()
    nomes: dict[str, Counter[str]] = defaultdict(Counter)
    for v in historico.viagens:
        if v["dia"] not in dias or not v["cidades"]:
            continue
        for c in v["cidades"]:
            carros[c] += 1
        for n in {n for c in PESSOAS for n in v[f"q_{c}"]}:
            for c in v["cidades"]:
                foi[n][c].add(v["dia"])
            nomes[n]["/".join(v["cidades"])] += 1
    certas = {}
    for n, cidades in foi.items():
        cidade, quando = max(cidades.items(), key=lambda x: (len(x[1]), x[0]))
        if len(quando) >= MINIMO_DA_CERTA and 2 * len(quando) >= len(dias) and carros[cidade] < 2 * len(dias):
            rota = next((r for r, _ in nomes[n].most_common() if cidade in r.split("/")), cidade)
            certas[n] = {"rota": rota, "vezes": len(quando), "de": len(dias)}
    return certas


def aprendido_da_semana(pessoas: Sequence[Mapping[str, Any]], dias: Mapping[str, Sequence[Mapping[str, str]]], segunda: date, apelidos: Mapping[str, str] | None = None) -> dict[str, Any]:
    """``certas``: por dia da semana e pessoa, para avisar quem tem rota certa amanhã e vai dormir fora. ``fez``: as cidades de cada um."""
    dias = {iso: ls for iso, ls in dias.items() if iso < segunda.isoformat()}
    cidades = Cidades((), [l.get("rota", "") for ls in dias.values() for l in ls], apelidos)
    historico = Historico(dias, segunda, cidades, reconhecer(pessoas))
    quem = {comparavel(p["apelido"]): p["id"] for p in pessoas if p["ativo"]}
    certas = {
        (dia := segunda + timedelta(days=n)).isoformat(): {quem[nome]: certa for nome, certa in rotas_certas(historico, dia).items() if nome in quem}
        for n in range(8)
    }
    foi: dict[str, Counter[str]] = defaultdict(Counter)
    for v in historico.viagens:
        for n in {n for c in PESSOAS for n in v[f"q_{c}"]} & set(quem):
            foi[quem[n]].update(v["cidades"])
    return {"certas": certas, "fez": {i: "/".join(cidade for cidade, n in c.most_common(12) if n > 1)[:200] for i, c in foi.items()}}


def pode_ir(so_rotas: str, cidades: Sequence[str], rota: str = "") -> bool:
    """Quem sai de outra cidade só faz as rotas de lá. Vale a cidade principal da rota."""
    permitidas = {p: p for pedaco in str(so_rotas or "").split("/") if (p := _palavras(pedaco))}
    if not permitidas:
        return True
    principal = cidades[0] if cidades else rota
    return bool(achar_lugar(_palavras(principal), permitidas))


def vezes_que_foi(antes: Sequence[tuple[float, dict[str, Any]]], n: str) -> int:
    return sum(1 for _, v in antes if any(n in v[f"q_{c}"] for c in PESSOAS))


def quem_costuma(semana: Mapping[str, Any], dias: Mapping[str, Sequence[Mapping[str, str]]], dia: date, *, rota: str, motorista: str = "") -> list[dict[str, Any]]:
    """A equipe na ordem de quem mais combina com a rota, para a lista que abre ao escrever o nome."""
    dias = {iso: ls for iso, ls in dias.items() if iso < dia.isoformat() and any(l.get(c) for l in ls for c in PESSOAS)}
    if not rota or not dias:
        return []
    nomes = reconhecer(semana["pessoas"])
    cidades = Cidades((), [rota, *(l.get("rota", "") for ls in dias.values() for l in ls)], semana.get("apelidos"))
    historico = Historico(dias, dia, cidades, nomes)
    gente, antes = Gente(historico, dia), historico.parecidas(cidades.da_rota(rota), rota)
    dupla = gente.dupla(next(iter(nomes(motorista)), ""))
    saida = []
    for p in semana["pessoas"]:
        if p["ativo"] and p["funcao"] != PUXADA and pode_ir(p.get("so_rotas", ""), cidades.da_rota(rota), rota):
            n, campos = comparavel(p["apelido"]), ("motorista",) if p["funcao"] == "MOTORISTA" else ("ajudante1", "ajudante2", "moto")
            juntos = dupla if p["funcao"] != "MOTORISTA" else {}
            if (foi := vezes_que_foi(antes, n)) or juntos.get(n):
                saida.append({"id": p["id"], "vezes": foi, "nota": round(gente.nota(n, antes, campos, gente.costume(antes, campos), juntos), 3)})
    return sorted(saida, key=lambda x: -x["nota"])


def _gente(abertas: list[dict[str, Any]], semana: Mapping[str, Any], situacao: Mapping[str, Any], historico: Historico, dias: Mapping[str, Any], dia: date, nomes: Any) -> None:
    sem_carro = sem_quem_puxe(semana["pessoas"], situacao["pessoas"])
    livres = {comparavel(p["apelido"]): p for p in semana["pessoas"] if p["ativo"] and p["id"] not in sem_carro and situacao["pessoas"].get(p["id"]) == "livre"}
    gente = Gente(historico, dia)
    hoje, amanha = rotas_certas(historico, dia), rotas_certas(historico, dia + timedelta(days=1))

    def falta(x: dict[str, Any], n: str) -> float:
        """Quanto pesa contra a pessoa dormir fora hoje. Se a de hoje também é a rota dela, só conta o que amanhã tem a mais."""
        certa, de_hoje = amanha.get(n), hoje.get(n)
        if not certa or not dorme_fora(x["linha"].get("pernoite")):
            return 0.0
        dona = de_hoje["vezes"] / de_hoje["de"] if de_hoje and set(de_hoje["rota"].split("/")) & set(x["cidades"]) else 0
        return DORME_E_FALTA * max(certa["vezes"] / certa["de"] - dona, 0)

    def escalar(faltam: list[dict[str, Any]], campo: str, quem: list[str], pontuar: Any, sem_ninguem: str) -> None:
        if not faltam:
            return
        escolhas = distribuir([[pontuar(x, n) if pode_ir(livres[n].get("so_rotas", ""), x["cidades"], x["linha"]["rota"]) else NAO_PODE for n in quem] for x in faltam]) if quem else [None] * len(faltam)
        for x, j in zip(faltam, escolhas):
            if j is None:
                _por(x, campo, VAGA, sem_ninguem)
                continue
            n = quem[j]
            ja = vezes_que_foi(x["antes"], n)
            dupla = sum(1 for v in historico.viagens if n in v["q_ajudante1"] + v["q_ajudante2"] + v["q_moto"] and x.get("motorista") and x["motorista"] in v["q_motorista"])
            apelido = livres.pop(n)["apelido"]
            _por(x, campo, apelido)
            if n in amanha and dorme_fora(x["linha"].get("pernoite")):
                x["dupla_de"].append(f"{apelido} costuma fazer {amanha[n]['rota']} no dia seguinte ({amanha[n]['vezes']} de {amanha[n]['de']}): dormindo fora, não vai.")
            if ja:
                x["ja_fez"].append(f"{apelido} ({ja})")
            elif dupla:
                x["dupla_de"].append(f"{apelido} já rodou {_vezes(dupla)} com {x['linha']['motorista']}.")
            else:
                x["nunca"].append(apelido)

    motoristas = [n for n, p in livres.items() if p["funcao"] == "MOTORISTA"]
    for x in abertas:
        x["costume_mot"] = gente.costume(x["antes"], ("motorista",))
    escalar([x for x in abertas if not x["linha"].get("motorista")], "motorista", motoristas, lambda x, n: gente.nota(n, x["antes"], ("motorista",), x["costume_mot"], {}) - falta(x, n), "Sem motorista livre: vaga em aberto.")
    for x in abertas:
        x["motorista"] = next(iter(nomes(x["linha"].get("motorista"))), "")
        x["costume_aju"] = gente.costume(x["antes"], ("ajudante1", "ajudante2"))
        x["dupla"] = gente.dupla(x["motorista"])
    # A moto vai só em rota que costuma ter, com quem costuma ir nela; conta mais quando o motorista é o mesmo.
    for x in abertas:
        pesos = [(s * (MESMO_MOTORISTA if x["motorista"] and x["motorista"] in v["q_motorista"] else 1), v) for s, v in x["antes"]]
        total = sum(s for s, _ in pesos) or 1
        x["costume_moto"] = Counter()
        for s, v in pesos:
            for n in v["q_moto"]:
                x["costume_moto"][n] += s / total
    com_moto = [x for x in abertas if not x["linha"].get("moto") and sum(x["costume_moto"].values()) > 0.4]
    for x in sorted(com_moto, key=lambda x: -sum(x["costume_moto"].values())):
        candidatos = [n for n in x["costume_moto"] if n in livres]
        if candidatos:
            escalar([x], "moto", candidatos, lambda x, n: x["costume_moto"][n], "")
    ajudantes = lambda: [n for n, p in livres.items() if p["funcao"] == "AJUDANTE"]
    pontuar = lambda x, n: gente.nota(n, x["antes"], ("ajudante1", "ajudante2"), x["costume_aju"], x["dupla"]) - falta(x, n)
    escalar([x for x in abertas if not x["linha"].get("ajudante1")], "ajudante1", ajudantes(), pontuar, "Sem ajudante livre: vaga em aberto.")
    segundos = []
    for x in abertas:
        if x["linha"].get("ajudante2") or x["linha"].get("moto") and not x["antes"]:
            continue
        total = sum(s for s, _ in x["antes"])
        como = {c: sum(s for s, v in x["antes"] if (v["ajudante2"] == VAGA if c == VAGA else bool(v["q_ajudante2"]))) / total if total else 0 for c in (VAGA, "nome")}
        if como["nome"] + como[VAGA] <= 0.5:
            continue
        if como[VAGA] > como["nome"]:
            _por(x, "ajudante2", VAGA)
        else:
            segundos.append(x)
    escalar(segundos, "ajudante2", ajudantes(), pontuar, "")


def _vezes(n: int) -> str:
    return "1 vez" if n == 1 else f"{n} vezes"

