"""Escala do dia na aba Monitoramento: quem vai com qual carro em cada rota.

A escala é texto livre, como a planilha que ela substitui: nada impede de escrever um nome que não
está na equipe. Daqui saem a equipe (cadastro de colaboradores), os carros (cadastro de caminhões) e
as ausências. Quem está livre não fica gravado: é calculado, porque depende do pernoite do dia anterior.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime, timedelta
from io import BytesIO
from threading import Lock
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from psycopg import sql
from psycopg.types.json import Jsonb

from bot_api.services.entrega_frota_service import normalize_placa
from bot_api.services.filial_labels import FILIAL_LABELS
from bot_api.services.monitoramento_escala_rotas import calcular
from bot_api.services.monitoramento_escala_texto import comparavel, ler_peso, limpar

logger = logging.getLogger(__name__)

CAMPOS = ("placa", "rota", "pernoite", "peso", "motorista", "ajudante1", "ajudante2", "moto")
PESSOAS = ("motorista", "ajudante1", "ajudante2", "moto")
FUNCOES = ("MOTORISTA", "AJUDANTE")
PUXADA = "PUXADA"  # só leva o carro de madrugada para quem sai de outra cidade: não entra em rota
AUSENCIAS = {"folga": "Folga marcada", "ferias": "Férias", "atestado": "Atestado", "outro": "Ausente"}
DIAS = ("Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo")
DIAS_ANTES = 4  # para a segunda-feira saber quem folgou no último dia de escala
SEM_SOBRENOME = {"DA", "DE", "DO", "DAS", "DOS", "E"}


class EscalaMudou(Exception):
    """Outra pessoa salvou o mesmo dia depois que a tela o carregou."""


class EscalaService:
    def __init__(self, base: Any, *, colaboradores: Any | None = None, frota: Any | None = None, pesos: Any | None = None) -> None:
        self.base = base
        self.colaboradores = colaboradores
        self.frota = frota
        self.pesos = pesos
        self._pronto = False
        self._clientes: dict[str, tuple[Any, dict[str, Any]]] = {}
        self._lock = Lock()

    # ------------------------------------------------------------------ leitura
    def semana(self, filial: str, dia: date) -> dict[str, Any]:
        self._preparar()
        segunda = dia - timedelta(days=dia.weekday())
        inicio, fim = segunda - timedelta(days=DIAS_ANTES), segunda + timedelta(days=6)
        linhas = self.base._consultar(
            sql.SQL("SELECT filial, dia, linhas, versao, por, em FROM {} WHERE dia BETWEEN %s AND %s").format(self._t("dia")), (inicio, fim)
        )
        dias = {d.isoformat(): {"linhas": ls, "versao": v, "por": por, "em": _quando(em)} for f, d, ls, v, por, em in linhas if f == filial}
        outros: dict[str, dict[str, str]] = {}
        for f, d, ls, *_ in linhas:
            if f == filial:
                continue
            for l in ls:
                if placa := normalize_placa(l.get("placa")):
                    outros.setdefault(d.isoformat(), {})[placa] = FILIAL_LABELS.get(f, f)
        carros, critica = self.carros(filial), self.critica(filial)
        do_dia = dias.get(critica["dia"]) if critica else None
        calculo = None
        if do_dia and critica["dia"] >= segunda.isoformat():
            calculo = self.calcular(filial, critica["dia"], do_dia["linhas"], carros=carros)
            self._guardar_pesos(filial, critica["dia"], do_dia, calculo)
        return {
            "calculo": calculo, "apelidos": self.apelidos(filial),
            "semana": [(segunda + timedelta(days=n)).isoformat() for n in range(7)], "dias": dias, "outros_carros": outros,
            "pessoas": self.pessoas(filial), "carros": carros, "ausencias": self.ausencias(filial, inicio, fim), "pedidos": _por_cidade(critica),
        }

    def linhas_do_dia(self, filial: str, dia: date) -> list[dict[str, str]]:
        self._preparar()
        achado = self.base._consultar(sql.SQL("SELECT linhas FROM {} WHERE filial = %s AND dia = %s").format(self._t("dia")), (filial, dia))
        return achado[0][0] if achado else []

    def historico(self, filial: str, antes_de: date, semanas: int) -> dict[str, list[dict[str, str]]]:
        """Os dias já montados, do mais antigo ao mais novo, para a sugestão aprender."""
        self._preparar()
        achados = self.base._consultar(
            sql.SQL("SELECT dia, linhas FROM {} WHERE filial = %s AND dia >= %s AND dia < %s ORDER BY dia").format(self._t("dia")), (filial, antes_de - timedelta(weeks=semanas), antes_de)
        )
        return {d.isoformat(): ls for d, ls in achados}

    def importar(self, dias: Iterable[Mapping[str, Any]], *, por: str) -> list[dict[str, Any]]:
        """Só entra dia que ainda não tem escala: o que foi montado no painel nunca é trocado pela planilha."""
        self._preparar()
        novos = []
        with self.base._connect() as conn:
            for d in dias:
                if conn.execute(
                    sql.SQL("INSERT INTO {} AS d (filial, dia, linhas, versao, por, em) VALUES (%s, %s, %s, 1, %s, NOW()) ON CONFLICT (filial, dia) DO UPDATE SET linhas = EXCLUDED.linhas, versao = d.versao + 1, por = EXCLUDED.por, em = EXCLUDED.em WHERE d.linhas = '[]'::jsonb").format(self._t("dia")),
                    (d["filial"], d["dia"], Jsonb(limpar_linhas(d["linhas"])), por),
                ).rowcount:
                    novos.append({"filial": d["filial"], "dia": d["dia"].isoformat()})
        return novos

    def dias_com_escala(self, filiais: Iterable[str]) -> set[tuple[str, date]]:
        self._preparar()
        return set(self.base._consultar(sql.SQL("SELECT filial, dia FROM {} WHERE filial = ANY(%s) AND linhas <> '[]'::jsonb").format(self._t("dia")), (sorted(filiais),)))

    def pessoas(self, filial: str) -> list[dict[str, Any]]:
        """Motoristas e ajudantes ativos do cadastro, mais quem foi incluído só na escala."""
        ajustes = self.base._consultar(
            sql.SQL("SELECT id, colaborador_id, apelido, funcao, ativo, so_rotas, puxa FROM {} WHERE filial = %s ORDER BY apelido").format(self._t("pessoas")), (filial,)
        )
        cadastro = self.colaboradores.listar(filiais=[filial], somente_ativos=True) if self.colaboradores else []
        return montar_pessoas(cadastro, ajustes)

    def carros(self, filial: str) -> list[dict[str, Any]]:
        ajustes = {p: (limite, ativo) for p, limite, ativo in self.base._consultar(sql.SQL("SELECT placa, peso_limite::float8, ativo FROM {} WHERE filial = %s").format(self._t("carros")), (filial,))}
        nome = comparavel(FILIAL_LABELS.get(filial, filial))
        frota = {normalize_placa(c["placa"]): c for c in (self.frota.list()["caminhoes"] if self.frota else []) if comparavel(c["filial"]) in (nome, filial) and c.get("ativo", True)}
        carros = []
        for placa in {**frota, **ajustes}:
            limite, ativo = ajustes.get(placa, (None, True))
            carros.append({"placa": placa, "peso_limite": limite, "pallets": (frota.get(placa) or {}).get("capacidade_pallets"), "ativo": ativo, "da_frota": placa in frota})
        # Do maior para o menor, como na planilha; sem limite, no fim.
        return sorted(carros, key=lambda c: (-(c["peso_limite"] or 0), c["placa"]))

    def ausencias(self, filial: str, inicio: date, fim: date) -> list[dict[str, Any]]:
        linhas = self.base._consultar(
            sql.SQL("SELECT id, pessoa, tipo, de, ate FROM {} WHERE filial = %s AND de <= %s AND ate >= %s ORDER BY de, id").format(self._t("ausencias")), (filial, fim, inicio)
        )
        return [{"id": i, "pessoa": p, "tipo": t, "de": de.isoformat(), "ate": ate.isoformat()} for i, p, t, de, ate in linhas]

    # ------------------------------------------------------------------ peso da rota, pela crítica
    def critica(self, filial: str) -> dict[str, Any] | None:
        """Dia da entrega e clientes com peso, os mesmos da aba Pesos. A escala funciona sem isto."""
        if self.pesos is None:
            return None
        try:
            atual = self.pesos.atual()
            critica = next((c for c in atual["criticas"] if c["filial"] == filial and c["data"]), None)
            if not critica:
                return None
            chave = (critica.get("lote"), critica["data"])
            if (guardado := self._clientes.get(filial)) and guardado[0] == chave:
                return guardado[1]
            clientes: dict[str, dict[str, Any]] = {}
            for l in atual["linhas"]:
                # Pedido para outro dia aparece na mesma crítica, mas não sai nesta escala.
                if l["filial"] != filial or l.get("entrega") not in (None, "", critica["data"]) or l["peso"] <= 0:
                    continue
                nb = str(l["cliente"]).lstrip("0") or "0"
                c = clientes.setdefault(nb, {"nb": nb, "nome": l["nome"], "cidade": l["cidade"], "bairro": "", "kg": 0.0})
                c["kg"] += l["peso"]
            for (_, nb), dados in self.base._cadastro([(filial, nb) for nb in clientes]).items():
                if nb in clientes:
                    clientes[nb]["bairro"] = dados.get("bairro", "")
        except Exception:
            logger.exception("Escala sem o peso dos pedidos.")
            return None
        saida = {"dia": critica["data"], "clientes": list(clientes.values())}
        self._clientes[filial] = (chave, saida)
        return saida

    def calcular(self, filial: str, dia: date | str, linhas: list[Mapping[str, Any]], *, carros: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
        """``None`` quando a crítica atual é de outro dia."""
        critica = self.critica(filial)
        if not critica or critica["dia"] != str(dia):
            return None
        da_critica = {c["nb"] for c in critica["clientes"]}
        fora = {nb for l in linhas for nb in re.findall(r"(?<![\dA-Za-z])\d{3,7}(?![\dA-Za-z])", str(l.get("rota") or ""))} - da_critica
        cadastro = {nb: d for (_, nb), d in self.base._cadastro([(filial, nb) for nb in fora]).items()} if fora else {}
        calculo = calcular(linhas, critica["clientes"], apelidos=self.apelidos(filial), limites={c["placa"]: c["peso_limite"] for c in (carros if carros is not None else self.carros(filial))}, cadastro=cadastro)
        return {"dia": str(dia), **calculo}

    def apelidos(self, filial: str) -> dict[str, str]:
        """Nomes que só a operação usa: "ROTA DA FOME" → "CUBATI/SOSSEGO"."""
        self._preparar()
        return dict(self.base._consultar(sql.SQL("SELECT nome, cidades FROM {} WHERE filial = %s ORDER BY nome").format(self._t("apelidos")), (filial,)))

    def gravar_apelido(self, filial: str, nome: str, cidades: str) -> None:
        """Sem cidades, o apelido é esquecido."""
        self._preparar()
        nome, cidades = comparavel(nome)[:60], limpar(cidades).upper()[:200]
        if not nome:
            raise ValueError("Informe o nome da rota.")
        with self.base._connect() as conn:
            if cidades:
                conn.execute(sql.SQL("INSERT INTO {} (filial, nome, cidades) VALUES (%s, %s, %s) ON CONFLICT (filial, nome) DO UPDATE SET cidades = EXCLUDED.cidades").format(self._t("apelidos")), (filial, nome, cidades))
            else:
                conn.execute(sql.SQL("DELETE FROM {} WHERE filial = %s AND nome = %s").format(self._t("apelidos")), (filial, nome))

    def _guardar_pesos(self, filial: str, dia: str, do_dia: dict[str, Any], calculo: dict[str, Any] | None) -> None:
        """O peso calculado fica junto da linha: quando a crítica virar para o outro dia, este continua com o último."""
        novas = com_peso_calculado(do_dia["linhas"], calculo)
        if novas == do_dia["linhas"]:
            return
        do_dia["linhas"] = novas
        with self.base._connect() as conn:
            conn.execute(sql.SQL("UPDATE {} SET linhas = %s WHERE filial = %s AND dia = %s AND versao = %s").format(self._t("dia")), (Jsonb(novas), filial, dia, do_dia["versao"]))

    # ------------------------------------------------------------------ gravação
    def gravar(self, filial: str, dia: date, linhas: Iterable[Mapping[str, Any]], *, versao: int, por: str) -> dict[str, Any]:
        """Troca o dia inteiro. ``versao`` é a que a tela carregou (0 se o dia estava vazio)."""
        self._preparar()
        limpas = limpar_linhas(linhas)
        calculo = self.calcular(filial, dia, limpas)
        limpas = com_peso_calculado(limpas, calculo)
        with self.base._connect() as conn:
            gravado = conn.execute(
                sql.SQL(
                    "INSERT INTO {t} AS d (filial, dia, linhas, versao, por, em) SELECT %(filial)s::varchar, %(dia)s::date, %(linhas)s::jsonb, 1, %(por)s::varchar, NOW() "
                    "WHERE %(versao)s::int = 0 OR EXISTS (SELECT 1 FROM {t} WHERE filial = %(filial)s::varchar AND dia = %(dia)s::date) "
                    "ON CONFLICT (filial, dia) DO UPDATE SET linhas = EXCLUDED.linhas, versao = d.versao + 1, por = EXCLUDED.por, em = EXCLUDED.em "
                    "WHERE d.versao = %(versao)s::int RETURNING versao, por, em"
                ).format(t=self._t("dia")),
                {"filial": filial, "dia": dia, "linhas": Jsonb(limpas), "versao": versao, "por": por},
            ).fetchone()
        if gravado is None:
            raise EscalaMudou("Outra pessoa mudou esta escala enquanto você editava.")
        return {"versao": gravado[0], "por": gravado[1], "em": _quando(gravado[2]), "calculo": calculo}

    def gravar_cadastro(self, filial: str, pessoas: list[Mapping[str, Any]], carros: list[Mapping[str, Any]]) -> None:
        """``pessoas``: as mudadas ou novas (sem ``id``). ``carros``: idem, pela placa."""
        self._preparar()
        atuais = {p["id"]: p for p in self.pessoas(filial)}
        nomes: dict[str, str] = {comparavel(p["apelido"]): i for i, p in atuais.items() if p["ativo"] and i not in {m.get("id") for m in pessoas}}
        for n, p in enumerate(pessoas):
            if p.get("id") and p["id"] not in atuais:
                raise ValueError("Uma das pessoas não está mais na equipe. Abra de novo e confira.")
            apelido = comparavel(p["apelido"])
            if not apelido:
                raise ValueError("Informe o nome de todas as pessoas.")
            if p.get("ativo", True) and apelido in nomes:
                raise ValueError(f"Já existe {limpar(p['apelido'])} na equipe. Use um nome diferente, para a escala saber quem é quem.")
            if p.get("ativo", True):
                nomes[apelido] = str(p.get("id") or f"novo{n}")
        for c in carros:
            if not re.fullmatch(r"[A-Z]{3}[0-9][A-Z0-9][0-9]{2}", normalize_placa(c["placa"])):
                raise ValueError(f"Placa inválida: {c['placa'] or '(vazia)'}. Use ABC1234 ou ABC1D23.")
        with self.base._connect() as conn:
            for p in pessoas:
                valores = (limpar(p["apelido"]), p["funcao"], p.get("ativo", True), limpar(p.get("so_rotas")).upper(), str(p.get("puxa") or "") if p["funcao"] == PUXADA else "")
                ident = str(p.get("id") or "")
                if ident.startswith("c"):
                    conn.execute(
                        sql.SQL("INSERT INTO {} (filial, colaborador_id, apelido, funcao, ativo, so_rotas, puxa) VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (filial, colaborador_id) DO UPDATE SET apelido = EXCLUDED.apelido, funcao = EXCLUDED.funcao, ativo = EXCLUDED.ativo, so_rotas = EXCLUDED.so_rotas, puxa = EXCLUDED.puxa").format(self._t("pessoas")),
                        (filial, int(ident[1:]), *valores),
                    )
                elif ident:
                    conn.execute(sql.SQL("UPDATE {} SET apelido = %s, funcao = %s, ativo = %s, so_rotas = %s, puxa = %s WHERE filial = %s AND id = %s").format(self._t("pessoas")), (*valores, filial, int(ident[1:])))
                else:
                    conn.execute(sql.SQL("INSERT INTO {} (filial, apelido, funcao, ativo, so_rotas, puxa) VALUES (%s, %s, %s, %s, %s, %s)").format(self._t("pessoas")), (filial, *valores))
            for c in carros:
                conn.execute(
                    sql.SQL("INSERT INTO {} (filial, placa, peso_limite, ativo) VALUES (%s, %s, %s, %s) ON CONFLICT (filial, placa) DO UPDATE SET peso_limite = EXCLUDED.peso_limite, ativo = EXCLUDED.ativo").format(self._t("carros")),
                    (filial, normalize_placa(c["placa"]), c.get("peso_limite"), c.get("ativo", True)),
                )

    def criar_ausencia(self, filial: str, pessoa: str, tipo: str, de: date, ate: date, *, por: str) -> None:
        if ate < de:
            raise ValueError("A volta não pode ser antes do início.")
        if pessoa not in {p["id"] for p in self.semana(filial, de)["pessoas"]}:
            raise ValueError("Essa pessoa não está na equipe desta operação.")
        with self.base._connect() as conn:
            conn.execute(sql.SQL("INSERT INTO {} (filial, pessoa, tipo, de, ate, por) VALUES (%s, %s, %s, %s, %s, %s)").format(self._t("ausencias")), (filial, pessoa, tipo, de, ate, por))

    def apagar_ausencia(self, filial: str, ausencia: int) -> bool:
        self._preparar()
        with self.base._connect() as conn:
            return conn.execute(sql.SQL("DELETE FROM {} WHERE filial = %s AND id = %s").format(self._t("ausencias")), (filial, ausencia)).rowcount > 0

    def _t(self, nome: str) -> sql.Composed:
        return self.base._t(f"monitoramento_escala_{nome}")

    def _preparar(self) -> None:
        if self._pronto:
            return
        with self._lock, self.base._connect() as conn:
            conn.execute(sql.SQL(
                "CREATE TABLE IF NOT EXISTS {} (filial VARCHAR(10) NOT NULL, dia DATE NOT NULL, linhas JSONB NOT NULL, versao INTEGER NOT NULL, "
                "por VARCHAR(120) NOT NULL DEFAULT '', em TIMESTAMPTZ NOT NULL DEFAULT NOW(), PRIMARY KEY (filial, dia))"
            ).format(self._t("dia")))
            conn.execute(sql.SQL(
                "CREATE TABLE IF NOT EXISTS {} (id BIGSERIAL PRIMARY KEY, filial VARCHAR(10) NOT NULL, colaborador_id BIGINT, apelido VARCHAR(60) NOT NULL, "
                "funcao VARCHAR(16) NOT NULL, ativo BOOLEAN NOT NULL DEFAULT TRUE, UNIQUE (filial, colaborador_id))"
            ).format(self._t("pessoas")))
            conn.execute(sql.SQL("ALTER TABLE {} ADD COLUMN IF NOT EXISTS so_rotas VARCHAR(200) NOT NULL DEFAULT '', ADD COLUMN IF NOT EXISTS puxa VARCHAR(24) NOT NULL DEFAULT ''").format(self._t("pessoas")))
            conn.execute(sql.SQL(
                "CREATE TABLE IF NOT EXISTS {} (filial VARCHAR(10) NOT NULL, placa VARCHAR(8) NOT NULL, peso_limite NUMERIC(10, 2), ativo BOOLEAN NOT NULL DEFAULT TRUE, PRIMARY KEY (filial, placa))"
            ).format(self._t("carros")))
            conn.execute(sql.SQL(
                "CREATE TABLE IF NOT EXISTS {} (id BIGSERIAL PRIMARY KEY, filial VARCHAR(10) NOT NULL, pessoa VARCHAR(24) NOT NULL, tipo VARCHAR(16) NOT NULL, "
                "de DATE NOT NULL, ate DATE NOT NULL, por VARCHAR(120) NOT NULL DEFAULT '', em TIMESTAMPTZ NOT NULL DEFAULT NOW())"
            ).format(self._t("ausencias")))
            conn.execute(sql.SQL(
                "CREATE TABLE IF NOT EXISTS {} (filial VARCHAR(10) NOT NULL, nome VARCHAR(60) NOT NULL, cidades VARCHAR(200) NOT NULL, PRIMARY KEY (filial, nome))"
            ).format(self._t("apelidos")))
        self._pronto = True


# ------------------------------------------------------------------ funções puras
def _quando(em: datetime) -> str:
    return em.astimezone().isoformat(timespec="seconds")


def nomes_da_celula(texto: Any) -> list[str]:
    """Uma célula pode trazer dois nomes ("MARCIO / ALEX"). ``*`` é vaga em aberto, não é gente."""
    return [n for n in (comparavel(p) for p in re.split(r"[/+,;]", str(texto or ""))) if n]


def dorme_fora(texto: Any) -> bool:
    return comparavel(texto) in {"OK", "SIM", "S", "X", "PERNOITE"}


def base_do_peso(linha: Mapping[str, Any]) -> str:
    return f"{linha.get('rota') or ''}|{linha.get('peso') or ''}"


def peso_da_linha(linha: Mapping[str, Any]) -> float | None:
    """O que vai no carro: o calculado pela crítica; sem ele, o escrito."""
    if linha.get("kg") and linha.get("kg_de") == base_do_peso(linha):
        return float(linha["kg"])
    return ler_peso(linha.get("peso"))


def com_peso_calculado(linhas: Iterable[Mapping[str, Any]], calculo: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    linhas = [dict(l) for l in linhas]
    if calculo:
        for l, c in zip(linhas, calculo["linhas"]):
            l.pop("kg", None), l.pop("kg_de", None)
            if c["kg"] is not None:
                l |= {"kg": str(c["kg"]), "kg_de": base_do_peso(l)}
    return linhas


def _por_cidade(critica: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not critica:
        return None
    somas: Counter[str] = Counter()
    for c in critica["clientes"]:
        somas[c["cidade"]] += c["kg"]
    return {"dia": critica["dia"], "cidades": [{"cidade": c, "peso": round(p)} for c, p in somas.most_common()]}


def limpar_linhas(linhas: Iterable[Mapping[str, Any]]) -> list[dict[str, str]]:
    """Mantém a ordem e as linhas em branco do meio; tira as do fim."""
    linhas = list(linhas)
    # "destaque" é só a cor da rota: sozinho não segura uma linha vazia.
    limpas = [{campo: limpar(l.get(campo)) for campo in CAMPOS} | ({"destaque": "1"} if l.get("destaque") else {}) for l in linhas]
    for limpa, l in zip(limpas, linhas):
        # O peso calculado só vale para a rota e o limite com que foi feito.
        if l.get("kg") and l.get("kg_de") == base_do_peso(limpa):
            limpa |= {"kg": limpar(l["kg"]), "kg_de": l["kg_de"]}
    while limpas and not any(limpas[-1][campo] for campo in CAMPOS):
        limpas.pop()
    return limpas


def montar_pessoas(cadastro: Iterable[Mapping[str, Any]], ajustes: Iterable[tuple[Any, ...]]) -> list[dict[str, Any]]:
    cadastro = [c for c in cadastro if c["funcao"] in FUNCOES]
    """``ajustes``: id, colaborador (vazio se só existe na escala), apelido, função, ativo, as únicas rotas que faz e para quem puxa o carro."""
    ajustes = [(*a, "", "")[:7] for a in ajustes]
    por_colaborador = {colaborador: resto for _, colaborador, *resto in ajustes if colaborador is not None}
    curtos = nomes_curtos({c["id"]: c["nome"] for c in cadastro}, ocupados={comparavel(a[2]) for a in ajustes if a[4]})
    pessoas = []
    for c in cadastro:
        apelido, funcao, ativo, so_rotas, puxa = por_colaborador.get(c["id"], (curtos[c["id"]], c["funcao"], True, "", ""))
        pessoas.append({"id": f"c{c['id']}", "apelido": apelido, "nome": c["nome"], "codigo": c.get("codigo_promax") or "", "funcao": funcao, "ativo": ativo, "so_rotas": so_rotas, "puxa": puxa})
    pessoas += [{"id": f"x{i}", "apelido": apelido, "nome": "", "codigo": "", "funcao": funcao, "ativo": ativo, "so_rotas": so_rotas, "puxa": puxa} for i, colaborador, apelido, funcao, ativo, so_rotas, puxa in ajustes if colaborador is None]
    # A pessoa também é reconhecida por outra forma do nome ("CARLOS ALBERTO" e "CARLOS A"), desde que só sirva para ela.
    ativas = [p for p in pessoas if p["ativo"]]
    apelidos = {comparavel(p["apelido"]) for p in ativas}
    formas = {p["id"]: set(_formas(p["nome"])) if p["nome"] else set() for p in ativas}
    quantos = Counter(forma for lista in formas.values() for forma in lista)
    for p in pessoas:
        p["tambem"] = sorted(f for f in formas.get(p["id"], ()) if quantos[f] == 1 and f not in apelidos)
    return sorted(pessoas, key=lambda p: (p["funcao"] != "MOTORISTA", comparavel(p["apelido"])))


def _formas(nome: str) -> list[str]:
    """Do mais curto para o mais longo: PEDRO, PEDRO L, PEDRO LIMA, PEDRO LIMA SOUSA."""
    partes = [p for p in comparavel(nome).split() if p not in SEM_SOBRENOME] or [comparavel(nome)]
    saida = [partes[0]] if len(partes[0]) > 1 or len(partes) == 1 else []
    for parte in partes[1:]:
        saida += [f"{partes[0]} {parte[0]}", f"{partes[0]} {parte}"]
    return [*saida, " ".join(partes), comparavel(nome)]


def reconhecer(pessoas: Iterable[Mapping[str, Any]]) -> Callable[[Any], list[str]]:
    """Lê os nomes de uma célula já na forma do apelido."""
    outras = {forma: comparavel(p["apelido"]) for p in pessoas if p["ativo"] for forma in p["tambem"]}
    return lambda texto: [outras.get(n, n) for n in nomes_da_celula(texto)]


def nomes_curtos(nomes: Mapping[int, str], *, ocupados: set[str] = frozenset()) -> dict[int, str]:
    """Menor nome que não se repete na operação: "JACKSON"; havendo dois, "PEDRO L" e "PEDRO S"."""
    todas = {i: _formas(nome) for i, nome in nomes.items()}
    quantos = Counter(opcao for lista in todas.values() for opcao in set(lista))
    usados, curtos = set(ocupados), {}
    for i, lista in todas.items():
        livre = next((o for o in lista if quantos[o] == 1 and o not in usados), None)
        if livre is None:
            livre = next((f"{lista[-1]}{fim}" for fim in ["", *(f" {n}" for n in range(2, 99))] if f"{lista[-1]}{fim}" not in usados), lista[-1])
        usados.add(livre)
        curtos[i] = livre
    return curtos


def sem_quem_puxe(pessoas: Iterable[Mapping[str, Any]], situacao: Mapping[str, str]) -> dict[str, tuple[str, str]]:
    """Motorista de outra cidade → quem puxaria o carro dele e por que não pode hoje."""
    return {p["puxa"]: (p["apelido"], situacao[p["id"]]) for p in pessoas if p["ativo"] and p["funcao"] == PUXADA and p.get("puxa") and situacao.get(p["id"], "livre") != "livre"}


def situacao_do_dia(semana: Mapping[str, Any], dia: date) -> dict[str, Any]:
    """Quem está livre, quem dormiu fora e quem folgou. A tela faz a mesma conta para responder na hora."""
    linhas = lambda d: (semana["dias"].get(d.isoformat()) or {}).get("linhas") or []  # noqa: E731
    nomes = reconhecer(semana["pessoas"])
    fora, carros_fora = set(), set()
    for l in linhas(dia - timedelta(days=1)):
        if dorme_fora(l["pernoite"]):
            fora |= {n for c in PESSOAS for n in nomes(l[c])}
            carros_fora.add(normalize_placa(l["placa"]))
    escalados = {n for l in linhas(dia) for c in PESSOAS for n in nomes(l[c])}
    carros = {normalize_placa(l["placa"]) for l in linhas(dia)}
    ausentes = {a["pessoa"]: AUSENCIAS.get(a["tipo"], "Ausente") for a in semana["ausencias"] if a["de"] <= dia.isoformat() <= a["ate"]}
    pessoas = {}
    for p in semana["pessoas"]:
        if not p["ativo"]:
            continue
        nome = comparavel(p["apelido"])
        pessoas[p["id"]] = "escalado" if nome in escalados else "fora" if nome in fora else ausentes.get(p["id"]) or "livre"
    return {
        "pessoas": pessoas,
        "carros": {c["placa"]: "escalado" if c["placa"] in carros else "fora" if c["placa"] in carros_fora else "livre" for c in semana["carros"] if c["ativo"]},
    }


def escala_em_excel(semana: Mapping[str, Any], operacao: str) -> bytes:
    """Uma aba por dia com escala, no desenho da planilha antiga, e uma com a semana de cada pessoa."""
    livro = Workbook()
    livro.remove(livro.active)
    azul, papel, da_placa, do_nome, verde, vermelho = (PatternFill("solid", fgColor=c) for c in ("5B9BD5", "F2F2F2", "BFBFBF", "AEAAAA", "C6EFCE", "FFC7CE"))
    fio = Side(style="thin", color="FFFFFF")
    borda = Border(left=fio, right=fio, top=fio, bottom=fio)

    def por(folha: Any, linha: int, coluna: int, valor: Any, *, fundo: Any = papel, cor: str = "000000", tamanho: int = 11, formato: str = "") -> Any:
        celula = folha.cell(row=linha, column=coluna, value=valor)
        if isinstance(valor, str):
            celula.data_type = "s"  # texto que começa com "=" não é fórmula
        celula.border, celula.fill = borda, fundo
        celula.alignment = Alignment(horizontal="center", vertical="center", wrap_text=coluna == 2)
        celula.font = Font(name="Calibri", size=tamanho, bold=True, color=cor)
        if formato:
            celula.number_format = formato
        return celula

    com_escala = [date.fromisoformat(d) for d in semana["semana"] if (semana["dias"].get(d) or {}).get("linhas")]
    apelidos = {p["id"]: p["apelido"] for p in semana["pessoas"]}
    funcoes = {p["id"]: p["funcao"] for p in semana["pessoas"]}
    for dia in com_escala:
        folha = livro.create_sheet(f"{DIAS[dia.weekday()]} {dia:%d-%m}")
        folha.sheet_view.showGridLines = False
        # O mesmo desenho da planilha da operação: dia em cima, data embaixo de PLACA e as rotas a partir da linha 3.
        por(folha, 1, 1, "PLACA", fundo=azul, tamanho=16)
        for c in range(2, 9):
            por(folha, 1, c, f"{DIAS[dia.weekday()]}, {operacao}".upper() if c == 2 else None, fundo=azul, tamanho=16)
        folha.merge_cells("B1:H1")
        por(folha, 2, 1, dia, fundo=azul, formato="dd/mm/yyyy")
        for c, titulo in enumerate(("ROTA", "PERNOITE", "PESO", "MOTORISTA", "AJUDANTE", "AJUDANTE", "MOTO"), start=2):
            por(folha, 2, c, titulo, fundo=azul, tamanho=12)
        linhas = semana["dias"][dia.isoformat()]["linhas"]
        for n, l in enumerate(linhas, start=3):
            for c, campo in enumerate(CAMPOS, start=1):
                valor = l[campo]
                peso = peso_da_linha(l) if campo == "peso" else None
                fundo, cor = papel, "000000"
                if valor and campo == "placa":
                    fundo = da_placa
                elif valor and campo == "pernoite":
                    fundo, cor = (verde, "006100") if dorme_fora(valor) else (vermelho, "9C0006")
                elif valor and campo in PESSOAS:
                    fundo, cor = (verde, "006100") if valor == "*" else (do_nome, cor)
                elif campo == "rota" and l.get("destaque"):
                    cor = "C00000"
                por(folha, n, c, valor if peso is None else peso, fundo=fundo, cor=cor, formato="" if peso is None else "#,##0")
        fim = len(linhas) + 3
        por(folha, fim, 3, "TOTAL")
        por(folha, fim, 4, f"=SUM(D3:D{fim - 1})", formato="#,##0").data_type = "f"
        situacao = situacao_do_dia(semana, dia)
        listas = [
            ("Motoristas livres", [apelidos[i] for i, s in situacao["pessoas"].items() if s == "livre" and funcoes[i] == "MOTORISTA"]),
            ("Ajudantes livres", [apelidos[i] for i, s in situacao["pessoas"].items() if s == "livre" and funcoes[i] == "AJUDANTE"]),
            ("Carros livres", [p for p, s in situacao["carros"].items() if s == "livre"]),
            ("Dormiram fora", [apelidos[i] for i, s in situacao["pessoas"].items() if s == "fora"] + [p for p, s in situacao["carros"].items() if s == "fora"]),
        ]
        for c, (titulo, itens) in enumerate(listas, start=10):
            por(folha, 2, c, titulo.upper(), fundo=azul, tamanho=12)
            for n, item in enumerate(itens, start=3):
                por(folha, n, c, item)
        for c, largura in enumerate((13, 48, 12, 10, 19, 19, 19, 14, 3, 22, 22, 17, 18), start=1):
            folha.column_dimensions[get_column_letter(c)].width = largura
        folha.freeze_panes = "A3"
        folha.page_setup.orientation = "landscape"
        folha.page_setup.fitToWidth, folha.page_setup.fitToHeight = 1, 0
        folha.sheet_properties.pageSetUpPr.fitToPage = True
    resumo = livro.create_sheet("Semana")
    # Dia que só tem os carros ainda não diz quem folgou.
    com_escala = [d for d in com_escala if any(nomes_da_celula(l[c]) for l in semana["dias"][d.isoformat()]["linhas"] for c in PESSOAS)]
    for c, titulo in enumerate(("Pessoa", "Função", *(f"{DIAS[d.weekday()]} {d:%d/%m}" for d in com_escala), "Folgas"), start=1):
        por(resumo, 1, c, titulo.upper(), fundo=azul)
        resumo.column_dimensions[get_column_letter(c)].width = 20
    nomes = reconhecer(semana["pessoas"])
    situacoes = {d: situacao_do_dia(semana, d)["pessoas"] for d in com_escala}
    for n, p in enumerate((p for p in semana["pessoas"] if p["ativo"] and p["funcao"] != PUXADA), start=2):
        por(resumo, n, 1, p["apelido"], fundo=do_nome)
        por(resumo, n, 2, p["funcao"].capitalize())
        folgas = 0
        for c, d in enumerate(com_escala, start=3):
            s = situacoes[d][p["id"]]
            if s == "escalado":
                texto = next((l["rota"] or l["placa"] or "Escalado" for l in semana["dias"][d.isoformat()]["linhas"] if any(comparavel(p["apelido"]) in nomes(l[q]) for q in PESSOAS)), "")
            else:
                texto = {"livre": "Folga", "fora": "Dormiu fora"}.get(s, s)
                folgas += s in ("livre", AUSENCIAS["folga"])
            por(resumo, n, c, texto, fundo=papel if s == "escalado" else verde if texto == "Folga" else vermelho)
        por(resumo, n, len(com_escala) + 3, folgas)
    resumo.freeze_panes = "B2"
    saida = BytesIO()
    livro.save(saida)
    return saida.getvalue()
