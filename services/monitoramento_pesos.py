"""Pesos por cidade e por cliente, a partir da crítica por operação já importada.

O relatório de pedidos que alimenta a crítica traz o peso de cada item, a cidade e a situação.
Aqui ele só é lido e somado: não há importação própria, então os pesos mudam junto com a crítica.
Cada crítica importada deixa um resumo guardado, para a tela mostrar o que mudou de uma para outra.
"""

from __future__ import annotations

import json
import logging
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import date
from threading import Lock
from typing import Any

import psycopg
from psycopg import sql

from bot_api.commercial_scope import normalize_numeric_code
from bot_api.services.bees_rotas import FUSO_LOCAL
from bot_api.services.critica_operacao_import_service import _resolve_new_report_filial
from bot_api.services.filial_labels import FILIAL_LABELS
from bot_api.services.planilha_simples import DIA, lista_em_excel

logger = logging.getLogger(__name__)

# O importador só mantém as 3 últimas críticas inteiras; o resumo dos pesos fica por mais tempo.
DIAS_HISTORICO = 15
# Colunas do relatório, comparadas sem acento nem espaço (o cabeçalho muda de uma versão para outra).
COLUNAS = {
    "peso": ("pesoitem",),
    "quantidade": ("quantvenda",),
    "unidade": ("unidadevenda", "unidadeproduto"),
    "cidade": ("descmunicipio", "municipio"),
    "entrega": ("dataentrega",),
    "operacao": ("descoperacao",),
    "tipo_pedido": ("tipopedido",),
    "situacao_pedido": ("situacaoatendpedido",),
    "situacao_item": ("situacaoatenditem",),
    "unidade_codigo": ("codunidadeentrega",),
    "unidade_nome": ("descunidadeentrega",),
}
SEM_CIDADE = "Sem cidade"


class PesosService:
    def __init__(self, base: Any) -> None:
        self.base = base
        self._cache: tuple[Any, list[dict[str, Any]]] | None = None
        self._lock = Lock()

    def pesos(self, filiais: set[str] | None) -> dict[str, Any]:
        """Uma linha por cliente, cidade e dia de entrega; a tela soma por cidade."""
        criticas = [c for c in self._criticas() if filiais is None or c["filial"] in filiais]
        nomes = {c["filial"]: FILIAL_LABELS.get(c["filial"], c["filial"]) for c in criticas}
        linhas = [{**l, "operacao": nomes[l["filial"]]} for l in self._linhas() if l["filial"] in nomes]
        # O que interessa é o dia da entrega; a data da importação é a de quando a crítica foi buscada.
        entregas = {filial: dia_da_entrega(l for l in linhas if l["filial"] == filial) for filial in nomes}
        return {
            "criticas": [
                {"filial": c["filial"], "operacao": nomes[c["filial"]], "lote": c["lote"], "data": entregas[c["filial"]] or c["data"], "importada_em": c["importada_em"], "sem_peso": not c["colunas"]["peso"]}
                for c in criticas
            ],
            "linhas": linhas,
            "historico": self._historico(sorted(nomes)),
        }

    def anteriores(self, filiais: set[str] | None, lotes: Iterable[int]) -> list[dict[str, Any]]:
        """As linhas de críticas já substituídas, no mesmo formato da atual."""
        escolhidos = sorted(set(lotes))
        if not escolhidos or not self._tem_historico():
            return []
        guardadas = self.base._consultar(sql.SQL("SELECT lote, filial, data, linhas FROM {} WHERE lote = ANY(%s)").format(self._tabela()), (escolhidos,))
        return [
            {**linha, "lote": lote, "data": data.isoformat() if data else "", "operacao": FILIAL_LABELS.get(filial, filial)}
            for lote, filial, data, linhas in guardadas if filiais is None or filial in filiais
            for linha in linhas
        ]

    def guardar(self) -> int:
        """Guarda o resumo de cada crítica que ainda não tem um. Chamado depois da importação e ao abrir a tela."""
        try:
            with self.base._connect() as conn:
                conn.execute(
                    sql.SQL(
                        "CREATE TABLE IF NOT EXISTS {} (lote BIGINT PRIMARY KEY, filial VARCHAR(16) NOT NULL, data DATE, importada_em TIMESTAMPTZ NOT NULL, "
                        "peso NUMERIC(16, 2) NOT NULL, peso_reposicao NUMERIC(16, 2) NOT NULL, pedidos INTEGER NOT NULL, reposicoes INTEGER NOT NULL, linhas JSONB NOT NULL)"
                    ).format(self._tabela())
                )
                conn.execute(sql.SQL("ALTER TABLE {} ADD COLUMN IF NOT EXISTS por_entrega BOOLEAN NOT NULL DEFAULT FALSE").format(self._tabela()))
                conn.execute(
                    sql.SQL("UPDATE {} SET por_entrega = TRUE, data = COALESCE(NULLIF(linhas->0->>'entrega', '')::date, data) WHERE NOT por_entrega").format(self._tabela())
                )
            novas = [c for c in self._criticas(ativas=False) if c["colunas"]["peso"]]
            for critica in novas:
                linhas = self._somar([critica])
                total = {campo: sum(l[campo] for l in linhas) for campo in ("peso", "peso_reposicao", "pedidos", "reposicoes")}
                with self.base._connect() as conn:
                    conn.execute(
                        sql.SQL(
                            "INSERT INTO {t} (lote, filial, data, importada_em, peso, peso_reposicao, pedidos, reposicoes, linhas, por_entrega) "
                            "SELECT b.id, %(filial)s, COALESCE(NULLIF(%(entrega)s, '')::date, b.reference_date), b.imported_at, %(peso)s, %(peso_reposicao)s, %(pedidos)s, %(reposicoes)s, %(linhas)s::jsonb, TRUE "
                            "FROM {b} b WHERE b.id = %(lote)s ON CONFLICT (lote) DO NOTHING"
                        ).format(t=self._tabela(), b=self.base._t("import_batches")),
                        {**total, "filial": critica["filial"], "lote": critica["lote"], "entrega": dia_da_entrega(linhas), "linhas": json.dumps(linhas, ensure_ascii=False)},
                    )
            if novas:
                with self.base._connect() as conn:
                    conn.execute(sql.SQL("DELETE FROM {} WHERE importada_em < NOW() - make_interval(days => %s)").format(self._tabela()), (DIAS_HISTORICO,))
            return len(novas)
        except (psycopg.Error, RuntimeError):
            logger.exception("Não consegui guardar o histórico dos pesos.")  # a comparação falta, mas os pesos de agora continuam
            return 0

    def _tabela(self) -> sql.Composed:
        return self.base._t("monitoramento_pesos_historico")

    def _tem_historico(self) -> bool:
        return bool(self.base._consultar(sql.SQL("SELECT to_regclass(%s) IS NOT NULL"), (f"{self.base.schema}.monitoramento_pesos_historico",))[0][0])

    def _historico(self, filiais: list[str]) -> list[dict[str, Any]]:
        if not self._tem_historico():
            return []
        linhas = self.base._consultar(
            sql.SQL("SELECT lote, filial, data, importada_em, peso, peso_reposicao, pedidos, reposicoes FROM {} WHERE filial = ANY(%s) ORDER BY importada_em, lote").format(self._tabela()), (filiais,)
        )
        return [
            {"lote": lote, "filial": filial, "data": data.isoformat() if data else "", "importada_em": _momento(em), "peso": float(peso), "peso_reposicao": float(rep), "pedidos": pedidos, "reposicoes": reposicoes}
            for lote, filial, data, em, peso, rep, pedidos, reposicoes in linhas
        ]

    def produtos(self, filial: str, cliente: str) -> list[dict[str, Any]]:
        """Pedidos do cliente na crítica atual, com os produtos e o peso de cada um."""
        pedidos: dict[str, dict[str, Any]] = {}
        for item in self._itens([c for c in self._criticas() if c["filial"] == filial], cliente=cliente):
            pedido = pedidos.setdefault(item["pedido"], {"pedido": item["pedido"], "entrega": item["entrega"], "reposicao": item["reposicao"], "peso": 0.0, "produtos": {}})
            pedido["peso"] += item["peso"]
            produto = pedido["produtos"].setdefault(
                (item["produto"], item["unidade"]), {"codigo": item["produto"], "nome": item["nome_produto"], "unidade": item["unidade"], "quantidade": 0.0, "peso": 0.0}
            )
            produto["quantidade"] += item["quantidade"]
            produto["peso"] += item["peso"]
        return [
            {**p, "peso": round(p["peso"], 2), "produtos": [{**x, "quantidade": round(x["quantidade"], 3), "peso": round(x["peso"], 2)} for x in sorted(p["produtos"].values(), key=lambda x: -x["peso"])]}
            for p in sorted(pedidos.values(), key=lambda p: -p["peso"])
        ]

    # ------------------------------------------------------------------ leitura
    def _criticas(self, *, ativas: bool = True) -> list[dict[str, Any]]:
        """A crítica ativa de cada operação (ou as que faltam no histórico) e o nome das colunas dela."""
        (existe,) = self.base._consultar(sql.SQL("SELECT to_regclass(%s) IS NOT NULL AND to_regclass(%s) IS NOT NULL"), tuple(f"{self.base.schema}.{t}" for t in ("critica_operacao_snapshot", "dataset_state")))[0]
        if not existe:
            return []
        origem = (
            sql.SQL("{s} s JOIN {b} b ON b.id = s.active_batch_id WHERE s.dataset_name").format(s=self.base._t("dataset_state"), b=self.base._t("import_batches"))
            if ativas else sql.SQL("{b} b WHERE NOT EXISTS (SELECT 1 FROM {h} h WHERE h.lote = b.id) AND b.dataset_name").format(b=self.base._t("import_batches"), h=self._tabela())
        )
        linhas = self.base._consultar(
            sql.SQL(
                "SELECT b.dataset_name, b.id, b.reference_date, b.imported_at, "
                "ARRAY(SELECT jsonb_object_keys(c.payload) FROM (SELECT payload FROM {c} WHERE batch_id = b.id ORDER BY row_number LIMIT 1) c) "
                "FROM {origem} LIKE 'critica\\_op\\_%%'"
            ).format(c=self.base._t("critica_operacao_snapshot"), origem=origem),
            (),
        )
        saida = [
            {
                "filial": normalize_numeric_code(str(nome).rsplit("_", 1)[-1]), "lote": lote, "data": data.isoformat() if data else "",
                "importada_em": _momento(em), "colunas": achar_colunas(chaves or ()),
            }
            for nome, lote, data, em, chaves in linhas
        ]
        return sorted(saida, key=lambda c: int(c["filial"] or 0))

    def _linhas(self) -> list[dict[str, Any]]:
        criticas = self._criticas()
        chave = tuple(sorted((c["filial"], c["lote"]) for c in criticas))
        with self._lock:
            if self._cache and self._cache[0] == chave:
                return self._cache[1]
        linhas = self._somar(criticas)
        if criticas:
            self.guardar()  # cobre a crítica enviada à mão, que não passa pelo robô
        with self._lock:
            self._cache = (chave, linhas)
        return linhas

    def _somar(self, criticas: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
        linhas = somar_por_cliente(self._itens(criticas))
        # Cidade que o relatório não trouxe sai do cadastro do cliente.
        cadastro = self.base._cadastro([(l["filial"], l["cliente"]) for l in linhas if not l["cidade"]])
        for linha in linhas:
            linha["cidade"] = linha["cidade"] or cadastro.get((linha["filial"], linha["cliente"]), {}).get("cidade", "") or SEM_CIDADE
            if linha["cidade"] != SEM_CIDADE:
                linha["cidade"] = nome_cidade(linha["cidade"])
        return linhas

    def _itens(self, criticas: Iterable[Mapping[str, Any]], *, cliente: str = "") -> list[dict[str, Any]]:
        formatos: dict[tuple[str, ...], list[int]] = {}
        for critica in criticas:
            if critica["colunas"]["peso"]:
                formatos.setdefault(tuple(critica["colunas"][nome] for nome in COLUNAS), []).append(critica["lote"])
        itens: list[dict[str, Any]] = []
        for colunas, lotes in formatos.items():
            # jsonb_to_record abre a linha guardada uma vez só; coluna que não veio fica vazia.
            campos = sql.SQL(", ").join(sql.SQL("COALESCE(p.{}, '')").format(sql.Identifier(c)) if c else sql.SQL("''") for c in colunas)
            definicao = sql.SQL(", ").join(sql.SQL("{} text").format(sql.Identifier(c)) for c in dict.fromkeys(c for c in colunas if c))
            consulta = sql.SQL(
                "SELECT s.filial, s.cod_pdv, s.nome_pdv, s.pedido, s.produto_codigo, s.nome_produto, {campos} "
                "FROM {t} s CROSS JOIN LATERAL jsonb_to_record(s.payload) AS p({definicao}) WHERE s.batch_id = ANY(%s)"
            ).format(campos=campos, t=self.base._t("critica_operacao_snapshot"), definicao=definicao)
            parametros: tuple[Any, ...] = (lotes,)
            if cliente:
                consulta, parametros = consulta + sql.SQL(" AND s.cod_pdv = %s"), (lotes, cliente)
            for filial, nb, nome, pedido, produto, nome_produto, *valores in self.base._consultar(consulta, parametros):
                campos_da_linha = dict(zip(COLUNAS, valores))
                # Crítica importada antes da correção trazia pedidos de Itaporanga em todas as operações.
                if _resolve_new_report_filial(campos_da_linha["unidade_nome"], campos_da_linha["unidade_codigo"], filial) != filial:
                    continue
                item = ler_item(campos_da_linha)
                if item:
                    itens.append({**item, "filial": filial, "cliente": nb, "nome": nome, "pedido": pedido, "produto": produto, "nome_produto": nome_produto})
        return itens


# ------------------------------------------------------------------ funções puras
def _chave(texto: Any) -> str:
    sem_acento = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode("ascii")
    return "".join(c for c in sem_acento.lower() if c.isalnum())


def nome_cidade(texto: str) -> str:
    """CONCEIÇÃO e CONCEICAO vêm no mesmo relatório e são a mesma cidade."""
    sem_acento = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode("ascii")
    return " ".join(sem_acento.upper().split()).replace("' ", "'")


def achar_colunas(cabecalho: Iterable[str]) -> dict[str, str]:
    """Nome real de cada coluna no relatório; vazio quando não veio."""
    por_chave = {_chave(nome): nome for nome in cabecalho}
    return {campo: next((por_chave[c] for c in aceitas if c in por_chave), "") for campo, aceitas in COLUNAS.items()}


def numero_br(texto: Any) -> float:
    """O relatório vem em formato brasileiro: ponto é sempre milhar."""
    try:
        return float(str(texto or "").strip().replace(".", "").replace(",", "."))
    except ValueError:
        return 0.0


def ler_item(campos: Mapping[str, str]) -> dict[str, Any] | None:
    """O item como carga; ``None`` quando ele não vai no caminhão."""
    if _chave(campos["operacao"]).startswith("vendaprodconsignad"):
        return None
    if _chave(campos["situacao_pedido"]).startswith(("anulado", "cancelado")) or _chave(campos["situacao_item"]).startswith(("anulado", "falta")):
        return None
    return {
        "peso": numero_br(campos["peso"]), "quantidade": numero_br(campos["quantidade"]), "unidade": campos["unidade"].strip(),
        "cidade": nome_cidade(campos["cidade"]), "entrega": _dia(campos["entrega"]),
        "reposicao": _chave(campos["tipo_pedido"] or campos["operacao"]) == "reposicao",
    }


def _momento(em: Any) -> str:
    return em.astimezone(FUSO_LOCAL).isoformat(timespec="minutes")[:16] if em else ""


def dia_da_entrega(linhas: Iterable[Mapping[str, Any]]) -> str:
    dias = Counter(l["entrega"] for l in linhas if l["entrega"])
    return dias.most_common(1)[0][0] if dias else ""


def _dia(texto: str) -> str:
    """``31/12/2026`` ou ``2026-12-31 ...`` → ``2026-12-31``."""
    texto = texto.strip()[:10]
    partes = texto.split("/")
    return "-".join(reversed(partes)) if len(partes) == 3 and len(texto) == 10 else texto if texto[4:5] == "-" else ""


def somar_por_cliente(itens: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    grupos: dict[tuple[str, ...], dict[str, Any]] = {}
    for item in itens:
        chave = (item["filial"], item["cliente"], item["cidade"], item["entrega"])
        grupo = grupos.setdefault(chave, {"nome": item["nome"], "peso": 0.0, "peso_reposicao": 0.0, "pedidos": set(), "reposicoes": set()})
        grupo["peso"] += item["peso"]
        grupo["pedidos"].add(item["pedido"])
        if item["reposicao"]:
            grupo["peso_reposicao"] += item["peso"]
            grupo["reposicoes"].add(item["pedido"])
    return [
        {
            "filial": filial, "cliente": cliente, "nome": g["nome"], "cidade": cidade, "entrega": entrega, "peso": round(g["peso"], 2), "peso_reposicao": round(g["peso_reposicao"], 2),
            "pedidos": len(g["pedidos"]), "reposicoes": len(g["reposicoes"]),
        }
        for (filial, cliente, cidade, entrega), g in grupos.items()
    ]


def _agrupar(linhas: Iterable[Mapping[str, Any]], *, por: str, sem_reposicao: bool, com_entrega: bool) -> dict[tuple[str, ...], dict[str, Any]]:
    grupos: dict[tuple[str, ...], dict[str, Any]] = {}
    for l in linhas:
        pedidos, peso = l["pedidos"] - (l["reposicoes"] if sem_reposicao else 0), l["peso"] - (l["peso_reposicao"] if sem_reposicao else 0)
        if pedidos <= 0:
            continue
        chave = (l["operacao"], l["cidade"]) if por == "cidade" else (l["operacao"], l["cliente"], l["cidade"], *([l["entrega"]] if com_entrega else []))
        g = grupos.setdefault(chave, {"nome": l["nome"], "peso": 0.0, "pedidos": 0, "clientes": set()})
        g["peso"] += peso
        g["pedidos"] += pedidos
        g["clientes"].add((l["filial"], l["cliente"]))
    return grupos


def pesos_em_excel(linhas: Iterable[Mapping[str, Any]], *, por: str, sem_reposicao: bool = False, antes: Iterable[Mapping[str, Any]] | None = None, so_mudou: bool = False) -> bytes:
    """Mesma conta da tela, com os filtros já aplicados nas linhas. ``antes`` acrescenta a comparação."""
    comparar, antes = antes is not None, list(antes or ())
    opcoes = {"por": por, "sem_reposicao": sem_reposicao, "com_entrega": not comparar}
    agora, velhos = _agrupar(linhas, **opcoes), _agrupar(antes, **opcoes)
    comparaveis = {l["operacao"] for l in antes}
    vazio = {"peso": 0.0, "pedidos": 0, "clientes": set()}
    saida = []
    for chave in {**agora, **velhos}:
        g = agora.get(chave) or {**vazio, "nome": velhos[chave]["nome"]}
        velho = velhos.get(chave, vazio)["peso"] if chave[0] in comparaveis else None
        if so_mudou and comparar and (velho is None or abs(g["peso"] - velho) < 0.5):
            continue
        evolucao = [None if velho is None else round(velho, 2), None if velho is None else round(g["peso"] - velho, 2)] if comparar else []
        if por == "cidade":
            saida.append([*chave, round(g["peso"], 2), *evolucao, len(g["clientes"]), g["pedidos"], round(g["peso"] / len(g["clientes"]), 2) if g["clientes"] else 0])
        else:
            entrega = [] if comparar else [date.fromisoformat(chave[3]) if chave[3] else None]
            saida.append([chave[0], chave[1], g["nome"], chave[2], *entrega, round(g["peso"], 2), *evolucao, g["pedidos"]])
    kg = "#,##0.00"
    colunas_evolucao = [("Antes (kg)", 14, kg), ("Diferença (kg)", 15, "+#,##0.00;-#,##0.00;0.00")] if comparar else []
    if por == "cidade":
        colunas = [("Operação", 14), ("Cidade", 30), ("Peso (kg)", 14, kg), *colunas_evolucao, ("Clientes", 10), ("Pedidos", 10), ("Média por cliente (kg)", 22, kg)]
    else:
        colunas = [("Operação", 14), ("NB", 10), ("Cliente", 38), ("Cidade", 28), *([] if comparar else [("Entrega", 12, DIA)]), ("Peso (kg)", 14, kg), *colunas_evolucao, ("Pedidos", 10)]
    posicao = next(i for i, c in enumerate(colunas) if c[0] == "Peso (kg)")
    return lista_em_excel(f"Pesos por {por}", colunas, sorted(saida, key=lambda l: -l[posicao]))
