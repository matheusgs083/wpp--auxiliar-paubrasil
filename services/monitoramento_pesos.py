"""Pesos por cidade e por cliente, a partir da crítica por operação já importada.

O relatório de pedidos que alimenta a crítica traz o peso de cada item, a cidade e a situação.
Aqui ele só é lido e somado: não há importação própria, então os pesos mudam junto com a crítica.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Mapping
from datetime import date
from threading import Lock
from typing import Any

from psycopg import sql

from bot_api.commercial_scope import normalize_numeric_code
from bot_api.services.bees_rotas import FUSO_LOCAL
from bot_api.services.filial_labels import FILIAL_LABELS
from bot_api.services.planilha_simples import DIA, lista_em_excel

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
        return {
            "criticas": [
                {"filial": c["filial"], "operacao": nomes[c["filial"]], "data": c["data"], "importada_em": c["importada_em"], "sem_peso": not c["colunas"]["peso"]}
                for c in criticas
            ],
            "linhas": linhas,
        }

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
    def _criticas(self) -> list[dict[str, Any]]:
        """A crítica ativa de cada operação e o nome das colunas dela."""
        (existe,) = self.base._consultar(sql.SQL("SELECT to_regclass(%s) IS NOT NULL AND to_regclass(%s) IS NOT NULL"), tuple(f"{self.base.schema}.{t}" for t in ("critica_operacao_snapshot", "dataset_state")))[0]
        if not existe:
            return []
        linhas = self.base._consultar(
            sql.SQL(
                "SELECT s.dataset_name, b.id, b.reference_date, b.imported_at, "
                "ARRAY(SELECT jsonb_object_keys(c.payload) FROM (SELECT payload FROM {c} WHERE batch_id = b.id ORDER BY row_number LIMIT 1) c) "
                "FROM {s} s JOIN {b} b ON b.id = s.active_batch_id WHERE s.dataset_name LIKE 'critica\\_op\\_%%'"
            ).format(c=self.base._t("critica_operacao_snapshot"), s=self.base._t("dataset_state"), b=self.base._t("import_batches")),
            (),
        )
        saida = [
            {
                "filial": normalize_numeric_code(str(nome).rsplit("_", 1)[-1]), "lote": lote, "data": data.isoformat() if data else "",
                "importada_em": em.astimezone(FUSO_LOCAL).isoformat(timespec="minutes")[:16] if em else "", "colunas": achar_colunas(chaves or ()),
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
        linhas = somar_por_cliente(self._itens(criticas))
        # Cidade que o relatório não trouxe sai do cadastro do cliente.
        cadastro = self.base._cadastro([(l["filial"], l["cliente"]) for l in linhas if not l["cidade"]])
        for linha in linhas:
            linha["cidade"] = linha["cidade"] or cadastro.get((linha["filial"], linha["cliente"]), {}).get("cidade", "").upper() or SEM_CIDADE
        with self._lock:
            self._cache = (chave, linhas)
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
                item = ler_item(dict(zip(COLUNAS, valores)))
                if item:
                    itens.append({**item, "filial": filial, "cliente": nb, "nome": nome, "pedido": pedido, "produto": produto, "nome_produto": nome_produto})
        return itens


# ------------------------------------------------------------------ funções puras
def _chave(texto: Any) -> str:
    sem_acento = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode("ascii")
    return "".join(c for c in sem_acento.lower() if c.isalnum())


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
        "cidade": " ".join(campos["cidade"].upper().split()), "entrega": _dia(campos["entrega"]),
        "reposicao": _chave(campos["tipo_pedido"] or campos["operacao"]) == "reposicao",
    }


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


def pesos_em_excel(linhas: Iterable[Mapping[str, Any]], *, por: str, sem_reposicao: bool = False) -> bytes:
    """Mesma conta da tela, com os filtros já aplicados nas linhas."""
    grupos: dict[tuple[str, ...], dict[str, Any]] = {}
    for l in linhas:
        pedidos, peso = l["pedidos"] - (l["reposicoes"] if sem_reposicao else 0), l["peso"] - (l["peso_reposicao"] if sem_reposicao else 0)
        if pedidos <= 0:
            continue
        chave = (l["operacao"], l["cidade"]) if por == "cidade" else (l["operacao"], l["cliente"], l["nome"], l["cidade"], l["entrega"])
        g = grupos.setdefault(chave, {"peso": 0.0, "pedidos": 0, "clientes": set()})
        g["peso"] += peso
        g["pedidos"] += pedidos
        g["clientes"].add((l["filial"], l["cliente"]))
    ordenados = sorted(grupos.items(), key=lambda par: -par[1]["peso"])
    kg = "#,##0.00"
    if por == "cidade":
        colunas = [("Operação", 14), ("Cidade", 30), ("Peso (kg)", 14, kg), ("Clientes", 10), ("Pedidos", 10), ("Média por cliente (kg)", 22, kg)]
        return lista_em_excel("Pesos por cidade", colunas, [(*c, round(g["peso"], 2), len(g["clientes"]), g["pedidos"], round(g["peso"] / len(g["clientes"]), 2)) for c, g in ordenados])
    colunas = [("Operação", 14), ("NB", 10), ("Cliente", 38), ("Cidade", 28), ("Entrega", 12, DIA), ("Peso (kg)", 14, kg), ("Pedidos", 10)]
    return lista_em_excel("Pesos por cliente", colunas, [(*c[:4], date.fromisoformat(c[4]) if c[4] else None, round(g["peso"], 2), g["pedidos"]) for c, g in ordenados])
