"""Acompanhamento por colaborador (aba Entrega).

Recebe a tabela da jornada já montada (ver ``JornadaMapasIndicadoresService``)
e devolve só os mapas de quem foi buscado, como motorista ou ajudante. Nunca
devolve a equipe inteira: sem uma busca não há resultado.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from typing import Any

from bot_api.services.liga_entrega_roster import chave_pessoa, codigo_promax

Equipe = Mapping[str, tuple[str, str]]
MAX_COLABORADORES = 20
JORNADA_LONGA_MIN = 12 * 60


def _normal(texto: Any) -> str:
    sem_acento = unicodedata.normalize("NFD", str(texto or "")).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", sem_acento).strip().upper()


def _ocupacao(row: Mapping[str, Any]) -> tuple[float | None, str]:
    if row.get("ocupacao_pallets_pct") is not None:
        return float(row["ocupacao_pallets_pct"]), "pallets"
    if row.get("ocupacao_percentual") is not None:
        return float(row["ocupacao_percentual"]), "peso"
    return None, ""


def _caixas(row: Mapping[str, Any]) -> float | None:
    """Caixas do caminhão: carregadas na 03.08.05 ou, sem ela, itens da 03.02.37."""
    for campo in ("cx_carregadas", "caixas"):
        if row.get(campo) is not None:
            return float(row[campo])
    return None


def _vuc(row: Mapping[str, Any]) -> bool | None:
    """VUC pela descrição do caminhão na aba Caminhões; None se não há descrição."""
    descricao = _normal(row.get("caminhao_descricao"))
    return bool(re.search(r"\bVUC\b", descricao)) if descricao else None


def _media(valores: Iterable[float | None]) -> float | None:
    lista = [float(valor) for valor in valores if valor is not None]
    return round(sum(lista) / len(lista), 2) if lista else None


def _pessoas_do_mapa(row: Mapping[str, Any]) -> list[tuple[str, str]]:
    filial = row.get("filial") or ""
    pessoas: list[tuple[str, str]] = []
    motorista = str(row.get("motorista") or "").strip()
    if motorista and motorista != "0":
        pessoas.append(("MOTORISTA", chave_pessoa(motorista, filial)))
    for ajudante in row.get("ajudantes") or []:
        if str(ajudante or "").strip() not in ("", "0"):
            pessoas.append(("AJUDANTE", chave_pessoa(ajudante, filial)))
    return pessoas


def consultar(
    dashboard: Mapping[str, Any],
    *,
    busca: str,
    motoristas: Equipe,
    ajudantes: Equipe,
    filial: str = "",
) -> dict[str, Any]:
    termo = _normal(busca)
    if len(termo) < 2 and not termo.isdigit():
        raise ValueError("Informe o código ou pelo menos 2 letras do nome do colaborador.")
    filtro_filial = _normal(filial)
    rows = [
        row for row in (dashboard.get("rows") or [])
        if not filtro_filial or _normal(row.get("filial")) == filtro_filial
    ]

    cadastro: dict[tuple[str, str], tuple[str, str]] = {}
    for funcao, equipe in (("MOTORISTA", motoristas), ("AJUDANTE", ajudantes)):
        for chave, (nome, operacao) in equipe.items():
            cadastro[(funcao, str(chave))] = (str(nome or ""), str(operacao or ""))

    # Quem aparece nos mapas da competência, por função e chave.
    mapas_por_pessoa: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for row in rows:
        for pessoa in _pessoas_do_mapa(row):
            mapas_por_pessoa.setdefault(pessoa, []).append(row)

    def combina(pessoa: tuple[str, str]) -> bool:
        if termo.isdigit():
            return codigo_promax(pessoa[1]) == termo.lstrip("0")
        nome = _normal(cadastro.get(pessoa, ("", ""))[0])
        return bool(nome) and all(parte in nome for parte in termo.split(" "))

    encontrados = sorted(
        (pessoa for pessoa in mapas_por_pessoa if combina(pessoa)),
        key=lambda pessoa: (-len(mapas_por_pessoa[pessoa]), cadastro.get(pessoa, ("~", ""))[0]),
    )
    total = len(encontrados)
    colaboradores = []
    for funcao, chave in encontrados[:MAX_COLABORADORES]:
        nome, operacao = cadastro.get((funcao, chave), ("", ""))
        mapas = sorted(mapas_por_pessoa[(funcao, chave)], key=lambda row: (str(row.get("data") or ""), str(row.get("mapa") or "")), reverse=True)
        linhas = []
        for row in mapas:
            ocupacao, fonte = _ocupacao(row)
            justificativa = row.get("justificativa") or {}
            linhas.append({
                "data": row.get("data") or "",
                "filial": row.get("filial") or "",
                "mapa": row.get("mapa") or "",
                "placa": row.get("placa") or "",
                "rota": row.get("rota") or "",
                "vuc": _vuc(row),
                "caminhao_descricao": row.get("caminhao_descricao") or "",
                "caixas": _caixas(row),
                "ocupacao_pct": ocupacao,
                "ocupacao_fonte": fonte,
                "entregas": row.get("entregas"),
                "prevista_min": row.get("prevista_min"),
                "jornada_min": row.get("jornada_min"),
                "dif_jornada_min": row.get("dif_jornada_min"),
                "pernoite": bool(row.get("pernoite")),
                "pernoite_fonte": row.get("pernoite_fonte") or "",
                "jornada_excedente_min": row.get("jornada_excedente_min"),
                "justificativa": str(justificativa.get("text") or ""),
            })
        jornadas = [linha["jornada_min"] for linha in linhas if linha["jornada_min"] is not None]
        colaboradores.append({
            "chave": chave,
            "codigo": codigo_promax(chave),
            "nome": nome or "Sem cadastro",
            "funcao": funcao,
            "operacao": operacao or (linhas[0]["filial"] if linhas else ""),
            "resumo": {
                "mapas": len(linhas),
                "entregas": sum(int(linha["entregas"] or 0) for linha in linhas),
                "ocupacao_media_pct": _media(linha["ocupacao_pct"] for linha in linhas),
                "jornada_media_min": _media(jornadas),
                "prevista_media_min": _media(linha["prevista_min"] for linha in linhas),
                "acima_12h": sum(valor > JORNADA_LONGA_MIN for valor in jornadas),
                "pernoites": sum(linha["pernoite"] for linha in linhas),
            },
            "mapas": linhas,
        })
    return {
        "ok": True,
        "competencia": dashboard.get("competencia") or "",
        "busca": str(busca or "").strip(),
        "colaboradores": colaboradores,
        "total_encontrados": total,
        "limitado": total > MAX_COLABORADORES,
    }
