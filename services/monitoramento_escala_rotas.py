"""Lê a coluna Rota como a operação escreve e calcula o peso dela, cliente por cliente, pela crítica.

    SOLEDADE                  a cidade toda, menos o que outras linhas já levam
    SOLEDADE/OLIVEDOS         as duas cidades
    SOLEDADE MAIORES          os maiores clientes da cidade, até o limite posto na coluna Peso
    CATINGUEIRA + 16900       a cidade e mais aquele cliente, seja de onde for
    PRINCESA - 13092 14439    esses clientes; havendo limite de peso, completa com a cidade
    PRINCESA 40 ENTREGAS      só essa quantidade de clientes
    PATOS JATOBA              o bairro
    SEGURAR 13092             fica fora de todas as rotas

O peso escrito é o limite da linha. Sem limite, a linha leva tudo o que é dela.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any

from bot_api.services.entrega_frota_service import normalize_placa
from bot_api.services.monitoramento_escala_texto import comparavel, ler_peso, limpar

CHEIO = 0.95  # com isto do limite, os "maiores" já fecharam o carro
SOBRA_MINIMA = 1.0  # kg
MAX_CLIENTES = 400
LIGACAO = {"DE", "DA", "DO", "DAS", "DOS", "D", "E", "AS", "NO", "NA", "EM", "O", "A", "OS", "PRA", "PARA", "COM"}
ABREVIADAS = {"SJ": ("SAO", "JOSE"), "STA": ("SANTA",), "STO": ("SANTO",), "S": ("SAO",)}
# Jeito de levar, não lugar.
RECADO = {"MAIORES", "MAIOR", "ENTREGA", "ENTREGAS", "NOTA", "NOTAS", "PDV", "PDVS", "CLIENTE", "CLIENTES", "NB", "NBS", "CHAO", "HORA", "HORAS", "DEIXAR", "RECARGA", "ROTA", "SEGURAR", "METADE", "PEDIDO", "PEDIDOS"}
# Depende do que outro carro deixou: a crítica não sabe dizer.
SEM_CONTA = {"TERMINAR", "CARGA", "FORAS", "SITIO", "SITIOS"}
# Palavra que está no nome de muitos clientes não identifica nenhum.
NOME_COMUM = {"MERCADO", "MERCADINHO", "SUPERMERCADO", "BAR", "ATACADO", "LANCHONETE", "RESTAURANTE", "COMERCIO", "BEBIDAS", "DISTRIBUIDORA", "CENTRO"}
CONTAGEM = re.compile(r"\b(\d{1,3})\s+(?:ENTREGAS?|NOTAS?|PDVS?|CLIENTES?)\b")
PARTE_SEGURADA = re.compile(r"\b(\d+(?:[.,]\d+)?)\s*K(?:G|GS)?\b")
NB = re.compile(r"(?<![\dA-Z])\d{3,7}(?![\dA-Z])")
DIVISAO = re.compile(r"(\s*[+/,;]\s*|\s+-+\s*|-+\s+|(?<=MAIORES)\s+E\s+)")


# ---------------------------------------------------------------- palavras
@lru_cache(maxsize=8192)
def palavras(texto: str) -> tuple[str, ...]:
    """Só o que dá nome a um lugar, sem acento, número nem ligação."""
    partes: list[str] = []
    for p in comparavel(str(texto).replace("'", "").replace("’", "")).split():
        if p not in LIGACAO and not any(c.isdigit() for c in p):
            partes.extend(ABREVIADAS.get(p, (p,)))
    return tuple(partes)


@lru_cache(maxsize=65536)
def quase_igual(a: str, b: str) -> bool:
    return a == b or (min(len(a), len(b)) >= 4 and SequenceMatcher(None, a, b).ratio() >= 0.8)


def achar_lugar(procurado: Sequence[str], lugares: Mapping[tuple[str, ...], str]) -> tuple[str, tuple[str, ...]] | None:
    """O lugar e as palavras que sobraram: ("PATOS", ("JATOBA",)). Prefere o que explica mais palavras."""
    procurado = tuple(procurado)
    if not procurado:
        return None
    if procurado in lugares:
        return lugares[procurado], ()
    melhor: tuple[tuple[float, ...], str, tuple[str, ...]] | None = None
    for nome, lugar in lugares.items():
        if quase_igual("".join(procurado), "".join(nome)):
            casadas, sobra = len(nome), ()
        else:
            sobra = tuple(p for p in procurado if not any(quase_igual(p, n) for n in nome))
            casadas = len(procurado) - len(sobra)
            faltam = sum(1 for n in nome if not any(quase_igual(p, n) for p in procurado))
            # Ou o escrito abrevia o nome (PRINCESA), ou traz o nome inteiro e mais alguma coisa (PATOS JATOBA).
            if not casadas or (sobra and faltam):
                continue
        nota = (casadas, -len(sobra), -abs(len(nome) - casadas))
        if melhor is None or nota > melhor[0]:
            melhor = (nota, lugar, sobra)
    return (melhor[1], melhor[2]) if melhor else None


# ---------------------------------------------------------------- leitura
@dataclass
class Parte:
    """Um pedaço da rota que é lugar."""
    cidade: str = ""
    bairro: str = ""
    maiores: bool = False
    quantos: int = 0
    so_os_nbs: bool = False


@dataclass
class Rota:
    texto: str
    partes: list[Parte] = field(default_factory=list)
    nbs: list[str] = field(default_factory=list)
    segurar: bool = False
    segurar_kg: float | None = None
    metade: bool = False
    nao_li: list[str] = field(default_factory=list)
    sem_conta: list[str] = field(default_factory=list)
    do_chao: bool = False


class Leitor:
    def __init__(self, clientes: Iterable[Mapping[str, Any]], *, apelidos: Mapping[str, str] | None = None) -> None:
        clientes = list(clientes)
        self.cidades = {p: c for c in dict.fromkeys(x["cidade"] for x in clientes) if (p := palavras(c)) and p != ("SEM", "CIDADE")}
        self.bairros: dict[tuple[str, ...], str] = {}
        for x in clientes:
            if p := palavras(x.get("bairro") or ""):
                self.bairros.setdefault(p, x["bairro"])
        self.nomes = [(x["nb"], x["cidade"], set(palavras(x.get("nome") or ""))) for x in clientes]
        self.apelidos = {palavras(n): t for n, t in (apelidos or {}).items() if palavras(n)}

    def ler(self, texto: str) -> Rota:
        rota = Rota(limpar(texto).upper())
        self._ler(rota, rota.texto, aninhado=False)
        return rota

    def _ler(self, rota: Rota, texto: str, *, aninhado: bool) -> None:
        cru = comparavel_com_sinais(texto)
        if re.search(r"\bSEGURAR\b", cru):
            rota.segurar = True
            rota.metade = bool(re.search(r"\bMETADE\b", cru))
            if achado := PARTE_SEGURADA.search(cru):
                rota.segurar_kg = float(achado[1].replace(",", ".")) * (1000 if float(achado[1].replace(",", ".")) < 100 else 1)
                cru = cru.replace(achado[0], " ")
            if re.search(r"\bPEDIDOS?\b", cru):
                rota.sem_conta.append(rota.texto)
                return
        rota.do_chao = rota.do_chao or bool(re.search(r"\bCHAO\b", cru))
        pedacos = DIVISAO.split(cru)
        ultima: Parte | None = None
        for n in range(0, len(pedacos), 2):
            pedaco, sinal = pedacos[n], pedacos[n - 1].strip()[:1] if n else ""
            if not pedaco.strip():
                continue
            quantos = CONTAGEM.search(pedaco)
            if quantos:
                pedaco = pedaco.replace(quantos[0], " ")
            nbs = [x.lstrip("0") for x in NB.findall(pedaco)]
            todas = palavras(re.sub(r"\bHORAS?\s+\d+\b|\b[A-Z]{3}\d[A-Z0-9]\d{2}\b", " ", pedaco))
            maiores = bool({"MAIORES", "MAIOR"} & set(todas))
            if SEM_CONTA & set(todas):
                rota.sem_conta.append(pedaco.strip())
                rota.nbs += nbs
                ultima = None
                continue
            nome = tuple(p for p in todas if p not in RECADO)
            achada = None
            apelido = None
            if todas and not aninhado:
                apelido = self.apelidos.get(tuple(p for p in todas if p not in RECADO - {"ROTA"})) or self.apelidos.get(nome)
            if apelido:
                antes = len(rota.partes)
                self._ler(rota, apelido, aninhado=True)
                achada = rota.partes[-1] if len(rota.partes) > antes else None
                for p in rota.partes[antes:]:
                    p.maiores = p.maiores or maiores
            elif nome:
                achada = self._lugar(rota, nome, pedaco.strip(), tem_nb=bool(nbs) or self._nb_logo_depois(pedacos, n))
                if achada and not achada.cidade and ultima and ultima.cidade:
                    achada.cidade = ultima.cidade  # "PATOS SANTA CLARA/BIVAR": os dois bairros são de Patos
                    if sinal == "-" and not ultima.bairro:
                        rota.partes.remove(ultima)  # "PATOS - JATOBA" é só o Jatobá
                if achada:
                    achada.maiores = maiores
                    rota.partes.append(achada)
            elif maiores and ultima:
                ultima.maiores = True  # "TAPEROA - MAIORES"
            dona = achada or (ultima if sinal == "-" else None)
            if quantos and (alvo := achada or ultima):
                alvo.quantos = int(quantos[1])
            if nbs:
                rota.nbs += nbs
                # "PRINCESA - 13092" e "PRINCESA 13092" dizem quais são; "PRINCESA + 13092" acrescenta.
                if dona:
                    dona.so_os_nbs = True
            if achada or not nbs:
                ultima = achada or ultima
        rota.nbs = list(dict.fromkeys(rota.nbs))

    @staticmethod
    def _nb_logo_depois(pedacos: list[str], n: int) -> bool:
        return n + 2 < len(pedacos) and pedacos[n + 1].strip().startswith("-") and bool(NB.search(pedacos[n + 2]))

    def _lugar(self, rota: Rota, nome: tuple[str, ...], escrito: str, *, tem_nb: bool) -> Parte | None:
        achado = achar_lugar(nome, self.cidades)
        if achado and not achado[1]:
            return Parte(cidade=achado[0])
        cidade, resto = achado if achado else ("", nome)
        if tem_nb and not cidade:
            return None  # "HIPER QUEIROZ - 11613": o NB já diz quem é
        if (bairro := achar_lugar(resto, self.bairros)) and not bairro[1]:
            return Parte(cidade=cidade, bairro=bairro[0])
        if not tem_nb:
            quem = self._pelo_nome(resto, cidade)
            if len(quem) == 1:
                rota.nbs += quem
                return None
            if quem:
                rota.nao_li.append(f"{' '.join(resto)} pode ser {' ou '.join(quem[:4])}")
                return Parte(cidade=cidade) if cidade else None
        if cidade:
            if not tem_nb:
                rota.nao_li.append(f"{' '.join(resto)}, contei como {cidade}")
            return Parte(cidade=cidade)
        rota.nao_li.append(escrito)
        return None

    def _pelo_nome(self, nome: Sequence[str], cidade: str) -> list[str]:
        procura = {p for p in nome if p not in NOME_COMUM and len(p) >= 4}
        return [nb for nb, c, palavras_dele in self.nomes if procura and all(any(_mesmo_nome(p, d) for d in palavras_dele) for p in procura) and (not cidade or c == cidade)]


def _mesmo_nome(escrito: str, no_promax: str) -> bool:
    """O Promax corta o nome do cliente em vinte letras: "MERCADINHO DO ADEILT" é o ADEILTON."""
    return escrito == no_promax or (len(no_promax) >= 5 and escrito.startswith(no_promax))


def comparavel_com_sinais(texto: str) -> str:
    """Sem acento e em maiúscula, mas ainda com + / - , que separam os pedaços."""
    return " ".join(comparavel(p) if p not in "+/,;-" else p for p in re.split(r"([+/,;]|(?<!\w)-+|-+(?!\w))", str(texto or "")) if p and p.strip())


# ---------------------------------------------------------------- conta
class _Linha:
    def __init__(self, n: int, rota: Rota, limite: float | None, carro: float | None) -> None:
        self.n, self.rota, self.limite, self.carro = n, rota, limite, carro
        self.leva: dict[str, float] = {}
        self.avisos: list[str] = []

    @property
    def kg(self) -> float:
        return sum(self.leva.values())

    def espaco(self, limite: float | None = None) -> float:
        limite = limite if limite is not None else self.limite
        return float("inf") if limite is None else limite - self.kg


def calcular(linhas: Sequence[Mapping[str, Any]], clientes: Sequence[Mapping[str, Any]], *, apelidos: Mapping[str, str] | None = None, limites: Mapping[str, float | None] | None = None, cadastro: Mapping[str, Mapping[str, str]] | None = None) -> dict[str, Any]:
    """``clientes``: nb, nome, cidade, bairro e kg da crítica. ``limites``: o que cada placa aguenta."""
    leitor = Leitor(clientes, apelidos=apelidos)
    dados = {c["nb"]: c for c in clientes}
    resta = {c["nb"]: float(c["kg"]) for c in clientes}
    todas = [_Linha(n, leitor.ler(l.get("rota") or ""), ler_peso(l.get("peso")), (limites or {}).get(normalize_placa(l.get("placa")))) for n, l in enumerate(linhas)]
    for x in todas:
        if x.limite is not None and x.limite <= 0:
            x.limite = None
    segurado = _segurar([x for x in todas if x.rota.segurar], resta)
    rotas = [x for x in todas if not x.rota.segurar]
    de_onde = _Lugares(clientes)

    def por(x: _Linha, nb: str, kg: float | None = None) -> None:
        kg = resta[nb] if kg is None else min(kg, resta[nb])
        if kg > 0:
            x.leva[nb] = x.leva.get(nb, 0) + kg
            resta[nb] -= kg

    _clientes_escritos(rotas, resta, por)
    # Quantas linhas querem a cidade inteira: se for uma só, o que é dela já ocupa espaço antes dos "maiores".
    inteiras: dict[tuple[str, str], int] = defaultdict(int)
    for x in rotas:
        for p in x.rota.partes:
            if not (p.maiores or p.quantos or _so_nbs(x, p)):
                inteiras[p.cidade, p.bairro] += 1
    normais = [x for x in rotas if any(not (p.maiores or p.quantos or _so_nbs(x, p)) for p in x.rota.partes)]
    # Bairro antes de tudo: senão "PATOS MAIORES" e "PATOS" levariam também o que é de "PATOS JATOBA".
    _cidades_inteiras(normais, True, de_onde, resta, por)
    for x in rotas:
        partes = [p for p in x.rota.partes if p.maiores and not _so_nbs(x, p)]
        if partes:
            _maiores(x, partes, de_onde, resta, por, inteiras)
    for x in rotas:
        for p in x.rota.partes:
            if p.quantos and not p.maiores:
                livres = sorted((nb for nb in de_onde.de(p) if resta[nb] > 0), key=lambda nb: (resta[nb], nb))
                for nb in livres[:max(p.quantos - sum(1 for nb in x.leva if nb in de_onde.de(p)), 0)]:
                    if resta[nb] <= x.espaco():
                        por(x, nb)
    _cidades_inteiras(normais, False, de_onde, resta, por)
    return {
        "linhas": [_saida(x, dados, cadastro or {}) for x in todas],
        "sem_rota": _sem_rota(resta, dados),
        "segurado_kg": round(segurado),
        "total_kg": round(sum(float(c["kg"]) for c in clientes)),
    }


class _Lugares:
    def __init__(self, clientes: Iterable[Mapping[str, Any]]) -> None:
        self._por: dict[tuple[str, str], list[str]] = defaultdict(list)
        for c in clientes:
            bairro = c.get("bairro") or ""
            for chave in {(c["cidade"], ""), (c["cidade"], bairro), ("", bairro)} - {("", "")}:
                self._por[chave].append(c["nb"])

    def de(self, p: Parte) -> list[str]:
        return self._por.get((p.cidade, p.bairro), [])


def _so_nbs(x: _Linha, p: Parte) -> bool:
    """"PRINCESA - 13092" sem limite de peso é só o 13092; com limite, a cidade completa o carro."""
    return p.so_os_nbs and x.limite is None


def _segurar(linhas: Iterable[_Linha], resta: dict[str, float]) -> float:
    total = 0.0
    for x in linhas:
        for nb in x.rota.nbs:
            if nb in resta:
                kg = min(x.rota.segurar_kg, resta[nb]) if x.rota.segurar_kg else resta[nb] / 2 if x.rota.metade else resta[nb]
                x.leva[nb] = kg
                resta[nb] -= kg
                total += kg
    return total


def _clientes_escritos(rotas: Sequence[_Linha], resta: dict[str, float], por: Any) -> None:
    donos: dict[str, list[_Linha]] = defaultdict(list)
    for x in rotas:
        for nb in x.rota.nbs:
            if nb in resta:
                donos[nb].append(x)
    for nb, lista in donos.items():
        # Cliente grande em dois carros: quem tem limite enche primeiro, o resto divide o que sobrar.
        com, sem = [x for x in lista if x.limite is not None], [x for x in lista if x.limite is None]
        if len(lista) == 1:
            por(lista[0], nb)
            continue
        for x in com:
            por(x, nb, max(x.espaco(), 0))
        parte = resta[nb] / len(sem) if sem else 0
        for x in sem:
            por(x, nb, parte)
        for x in lista:
            x.avisos.append(f"{nb} está em {len(lista)} rotas: o peso foi dividido.")


def _maiores(x: _Linha, partes: list[Parte], de_onde: _Lugares, resta: dict[str, float], por: Any, inteiras: Mapping[tuple[str, str], int]) -> None:
    limite = x.limite if x.limite is not None else x.carro
    if limite is None:
        x.avisos.append("MAIORES precisa de um limite: ponha o peso ou a placa.")
        return
    guardar = sum(resta[nb] for p in x.rota.partes if not (p.maiores or p.quantos or _so_nbs(x, p)) and inteiras[p.cidade, p.bairro] == 1 for nb in de_onde.de(p))
    alvo = limite - guardar
    quantos = sum(p.quantos for p in partes) or MAX_CLIENTES
    for nb in sorted({nb for p in partes for nb in de_onde.de(p) if resta[nb] > 0}, key=lambda nb: (-resta[nb], nb)):
        if quantos <= 0 or x.kg >= CHEIO * alvo:
            break
        if resta[nb] <= x.espaco(alvo):
            por(x, nb)
            quantos -= 1
        elif resta[nb] > limite:
            x.avisos.append(f"{nb} sozinho tem {kg_br(resta[nb])} e não cabe no limite.")


def _cidades_inteiras(normais: Sequence[_Linha], com_bairro: bool, de_onde: _Lugares, resta: dict[str, float], por: Any) -> None:
    def lugares(x: _Linha) -> list[Parte]:
        return [p for p in x.rota.partes if bool(p.bairro) == com_bairro and not (p.maiores or p.quantos or _so_nbs(x, p))]

    # Quem tem limite escolhe primeiro, e do menor para o maior: os grandes são dos "maiores".
    for x in (x for x in normais if x.limite is not None and lugares(x)):
        nbs = {nb for p in lugares(x) for nb in de_onde.de(p) if resta[nb] > 0}
        for nb in _que_cabem(sorted(nbs, key=lambda nb: (resta[nb], nb)), resta, x.espaco()):
            por(x, nb)
    interessados: dict[str, list[_Linha]] = defaultdict(list)
    for x in normais:
        if x.limite is None:
            for nb in {nb for p in lugares(x) for nb in de_onde.de(p)}:
                interessados[nb].append(x)
    # Duas linhas sem limite na mesma cidade: cada cliente vai para o carro que está mais vazio.
    for nb in sorted(interessados, key=lambda nb: (len(interessados[nb]) > 1, -resta[nb], nb)):
        donos = interessados[nb]
        if all(x.carro for x in donos):
            por(min(donos, key=lambda x: (x.kg + resta[nb]) / x.carro), nb)
        else:
            por(min(donos, key=lambda x: x.kg), nb)


def _que_cabem(nbs: list[str], resta: Mapping[str, float], espaco: float) -> list[str]:
    """Dos menores para os maiores; se assim o carro sair mais vazio, dos maiores para os menores."""
    def encher(ordem: Iterable[str]) -> tuple[float, list[str]]:
        cheio, leva = 0.0, []
        for nb in ordem:
            if cheio + resta[nb] <= espaco:
                cheio += resta[nb]
                leva.append(nb)
        return cheio, leva

    menores, maiores = encher(nbs), encher(reversed(nbs))
    return maiores[1] if maiores[0] > 1.05 * menores[0] else menores[1]


def _saida(x: _Linha, dados: Mapping[str, Mapping[str, Any]], cadastro: Mapping[str, Mapping[str, str]]) -> dict[str, Any]:
    rota = x.rota
    das_cidades = {p.cidade for p in rota.partes if p.cidade}
    avisos = list(x.avisos)
    for nb in rota.nbs:
        if nb not in dados:
            quem = cadastro.get(nb)
            avisos.append(f"{nb} {quem['nome']} ({quem['cidade']}) não tem pedido nesta crítica." if quem else f"Não achei o NB {nb}.")
    avisos += [f"Não reconheci {t}." for t in rota.nao_li]
    avisos += [f"Não dá para calcular {t}: confira o peso." for t in rota.sem_conta]
    if rota.do_chao:
        avisos.append("DO CHÃO: o que ficou de outros dias não está na crítica. " + ("Vale o peso escrito." if x.limite is not None else "Escreva o peso total."))
    cidades: dict[str, dict[str, Any]] = {}
    for nb, kg in x.leva.items():
        c = cidades.setdefault(dados[nb]["cidade"], {"cidade": dados[nb]["cidade"], "kg": 0.0, "clientes": 0})
        c["kg"] += kg
        c["clientes"] += 1
    leu = bool(rota.partes or any(nb in dados for nb in rota.nbs))
    # Parte da rota que a crítica não explica: vale o peso escrito.
    incompleta = bool(rota.sem_conta or rota.do_chao or any("contei como" not in t for t in rota.nao_li))
    kg = None if not leu or (incompleta and x.limite is not None) else round(x.kg)
    if kg == 0 and x.avisos:
        kg = None
    return {
        "kg": kg, "limite": None if x.limite is None else round(x.limite), "segurar": rota.segurar, "avisos": avisos,
        "ensinar": next((t for t in rota.nao_li if "," not in t and " pode ser " not in t), ""),
        "cidades": sorted(({**c, "kg": round(c["kg"])} for c in cidades.values()), key=lambda c: -c["kg"]),
        "clientes": sorted(
            ({"nb": nb, "nome": dados[nb]["nome"], "cidade": dados[nb]["cidade"], "kg": round(kg), "escrito": nb in rota.nbs, "de_fora": nb in rota.nbs and bool(das_cidades) and dados[nb]["cidade"] not in das_cidades} for nb, kg in x.leva.items()),
            key=lambda c: (not c["escrito"], -c["kg"]),
        ),
    }


def _sem_rota(resta: Mapping[str, float], dados: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    cidades: dict[str, dict[str, Any]] = {}
    for nb, kg in resta.items():
        if kg >= SOBRA_MINIMA:
            c = cidades.setdefault(dados[nb]["cidade"], {"cidade": dados[nb]["cidade"], "kg": 0.0, "clientes": []})
            c["kg"] += kg
            c["clientes"].append({"nb": nb, "nome": dados[nb]["nome"], "kg": round(kg)})
    return sorted(({**c, "kg": round(c["kg"]), "clientes": sorted(c["clientes"], key=lambda x: -x["kg"])} for c in cidades.values()), key=lambda c: -c["kg"])


def kg_br(valor: float) -> str:
    return f"{round(valor):,} kg".replace(",", ".")
