"""Grupos da Liga e operações que cada pessoa enxerga nela.

Cada grupo disputa a própria Liga: a posição e o prêmio saem do ranking do grupo, não de
uma lista única com todas as operações.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from fastapi import HTTPException

from bot_api.commercial_scope import normalize_numeric_code
from bot_api.services.filial_labels import codigo_da_operacao, operacao_da_filial
from bot_api.services.panel_escopo import filiais_liberadas

# (código, nome na tela, filiais) - mesma divisão de ENTREGA_GRUPOS em 00-estado.js.
GRUPOS_DA_LIGA: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("SOUSA_ITAPORANGA", "Sousa + Itaporanga", ("1", "2")),
    ("PATOS_SUME", "Patos + Sumé", ("3", "4")),
    ("BREJO", "Brejo (Guarabira)", ("5",)),
    ("BAHIA", "Bahia (Brumado, Barra e Caculé)", ("6", "7", "8")),
)
_GRUPO_DA_FILIAL = {filial: codigo for codigo, _, filiais in GRUPOS_DA_LIGA for filial in filiais}
SEM_OPERACAO = "Seu usuário está sem operação marcada. Peça ao administrador para marcar as suas operações."
_NOMES = {codigo: nome for codigo, nome, _ in GRUPOS_DA_LIGA}
_ORDEM = {codigo: ordem for ordem, (codigo, _, _) in enumerate(GRUPOS_DA_LIGA)}


def grupo_da_operacao(operacao: Any) -> str:
    """``PATOS`` → ``PATOS_SUME``. Operação nova, fora dos grupos, disputa sozinha."""
    codigo = codigo_da_operacao(operacao)
    return _GRUPO_DA_FILIAL.get(codigo) or operacao_da_filial(codigo) or str(operacao or "").strip().upper()


def nome_do_grupo(grupo: Any) -> str:
    return _NOMES.get(str(grupo or ""), str(grupo or "") or "Sem operação")


def ordem_do_grupo(grupo: Any) -> tuple[int, str]:
    return _ORDEM.get(str(grupo or ""), len(_ORDEM)), str(grupo or "")


def filiais_da_liga(context: Mapping[str, Any] | None) -> set[str] | None:
    """Operações da pessoa na Liga (``None`` = todas). Acessos por token seguem vendo todas."""
    if not context or context.get("auth_type") != "user":
        return None
    return filiais_liberadas(context)


def operacao_liberada(operacao: Any, liberadas: set[str] | None) -> bool:
    return liberadas is None or codigo_da_operacao(operacao) in liberadas


def exigir_operacao(operacao: Any, liberadas: set[str] | None) -> None:
    if not operacao_liberada(operacao, liberadas):
        raise HTTPException(status_code=403, detail="Operação fora do seu acesso.")


def grupos_visiveis(operacoes: Iterable[Any], liberadas: set[str] | None) -> list[str]:
    return sorted({grupo_da_operacao(op) for op in operacoes if operacao_liberada(op, liberadas)}, key=ordem_do_grupo)


def exigir_grupo_inteiro(grupo: str, operacoes: Iterable[Any], liberadas: set[str] | None) -> None:
    """O prêmio é disputado por todo o grupo: só altera quem responde por todas as operações dele."""
    do_grupo = [op for op in operacoes if grupo_da_operacao(op) == grupo]
    if not do_grupo:
        raise HTTPException(status_code=404, detail="Grupo da Liga não encontrado.")
    if not all(operacao_liberada(op, liberadas) for op in do_grupo):
        raise HTTPException(status_code=403, detail="Só quem tem todas as operações do grupo pode alterar os prêmios dele.")


def exigir_pessoa(cod: Any, operacoes: Iterable[Any], liberadas: set[str] | None) -> None:
    """A pessoa é de alguma operação de quem está mexendo? Desconhecida conta como fora."""
    if liberadas is None:
        return
    # Fora de Patos/Sumé o código já traz a filial (filial x 1.000.000 + código).
    digitos = normalize_numeric_code("".join(c for c in str(cod or "") if c.isdigit()))
    if digitos and len(digitos) > 6:
        operacoes = [str(int(digitos) // 1_000_000)]
    if not any(operacao_liberada(operacao, liberadas) for operacao in operacoes):
        raise HTTPException(status_code=403, detail="Colaborador fora das suas operações.")


def recortar_dashboard(
    payload: dict[str, Any],
    *,
    liberadas: set[str] | None,
    resumir: Callable[[list[dict[str, Any]], list[dict[str, Any]]], dict[str, Any]],
    cobertura: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
) -> dict[str, Any]:
    """Tira o que é de outra operação e soma os cartões por grupo e por operação.

    Devolve um dicionário novo: o original pode estar no cache que serve às outras pessoas.
    A posição não muda no recorte; quem vê só Patos vê a posição dela no grupo Patos + Sumé.
    """
    def linhas(valor: Any) -> list[dict[str, Any]]:
        return [item for item in valor or [] if isinstance(item, dict) and operacao_liberada(item.get("filial"), liberadas)]

    novo = dict(payload)
    if liberadas is not None:
        novo["rankings"] = {funcao: linhas(itens) for funcao, itens in (payload.get("rankings") or {}).items()}
        for campo in ("rotas", "devolucoes", "devolucoes_auxiliares", "equipe", "equipe_candidatos"):
            if campo in payload:
                novo[campo] = linhas(payload[campo])
        novo["regras_operacao"] = {op: regra for op, regra in (payload.get("regras_operacao") or {}).items() if operacao_liberada(op, liberadas)}
        expurgos = payload.get("expurgos") or {}
        novo["expurgos"] = {**expurgos, "items": linhas(expurgos.get("items"))}
        competencia = str(payload.get("competencia") or "")
        novo["cobertura"] = cobertura([rota for rota in novo.get("rotas") or [] if str(rota.get("data") or "").startswith(competencia)])
        novo.pop("_liga_facts", None)

    rotas = novo.get("rotas") or []
    devolucoes = novo.get("devolucoes_auxiliares") or novo.get("devolucoes") or []
    motoristas = (novo.get("rankings") or {}).get("motoristas") or []
    ajudantes = (novo.get("rankings") or {}).get("ajudantes") or []
    itens_expurgo = (novo.get("expurgos") or {}).get("items") or []

    def cartao(escolhe: Callable[[Any], bool]) -> dict[str, Any]:
        def so(itens: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return [item for item in itens if isinstance(item, dict) and escolhe(item.get("filial"))]

        devols, pessoas, expurgados = so(devolucoes), so(motoristas), so(itens_expurgo)
        return {
            **resumir(so(rotas), devols),
            "rotas": len(so(rotas)),
            "devolucoes": sum(not item.get("excluida") for item in devols),
            "devolucoes_expurgadas": sum(bool(item.get("excluida")) for item in devols),
            "motoristas": len(pessoas),
            "motoristas_ativos": sum(item.get("status") == "ativo" for item in pessoas),
            "motoristas_elegiveis": sum(bool(item.get("elegivel")) for item in pessoas),
            "ajudantes": len(so(ajudantes)),
            "expurgos": len(expurgados),
            "expurgos_km": sum(item.get("tipo") in ("km", "dispersao") for item in expurgados),
        }

    operacoes = list(novo.get("regras_operacao") or {})
    grupos = sorted({grupo_da_operacao(op) for op in operacoes}, key=ordem_do_grupo)
    novo["resumos"] = {
        "total": cartao(lambda _: True),
        "grupos": {grupo: cartao(lambda filial, g=grupo: grupo_da_operacao(filial) == g) for grupo in grupos},
        "operacoes": {op: cartao(lambda filial, o=op: codigo_da_operacao(filial) == codigo_da_operacao(o)) for op in operacoes},
    }
    if liberadas is not None:
        total = novo["resumos"]["total"]
        novo["summary"] = {**(payload.get("summary") or {}), **{campo: total[campo] for campo in ("rotas", "motoristas", "motoristas_ativos", "motoristas_elegiveis", "ajudantes", "devolucoes", "devolucoes_expurgadas", "expurgos")}}
        novo["operacao"] = {**total, "filiais": {op: dados for op, dados in ((payload.get("operacao") or {}).get("filiais") or {}).items() if operacao_liberada(op, liberadas)}}
        if not liberadas:
            novo["warnings"] = [SEM_OPERACAO]
    return novo


def _das_operacoes(itens: Iterable[Any] | None, liberadas: set[str] | None) -> list[dict[str, Any]]:
    return [item for item in itens or [] if isinstance(item, dict) and operacao_liberada(item.get("filial"), liberadas)]


def _avisos(payload: Mapping[str, Any], liberadas: set[str], linhas: list[Any]) -> list[str]:
    if not liberadas:
        return [SEM_OPERACAO]
    return list(payload.get("warnings") or []) if linhas or not payload.get("warnings") else ["Nada para as suas operações nesta competência."]


def recortar_indicadores(payload: dict[str, Any], liberadas: set[str] | None) -> dict[str, Any]:
    """Cartões do 17.06 (uma linha por revenda)."""
    if liberadas is None:
        return payload
    filiais = _das_operacoes(payload.get("branches"), liberadas)
    # Os avisos do 17.06 citam outras revendas pelo nome: só ficam os de quem não tem operação.
    return {**payload, "branches": filiais, "summary": {**payload["summary"], "branches": len(filiais)}, "warnings": [] if filiais else _avisos(payload, liberadas, filiais)}


def recortar_mapas_mensais(payload: dict[str, Any], liberadas: set[str] | None) -> dict[str, Any]:
    if liberadas is None:
        return payload
    linhas = _das_operacoes(payload.get("rows"), liberadas)
    cidades = {linha["cidade"] for linha in linhas if linha["cidade"] != "Não informada"}
    return {**payload, "rows": linhas, "summary": {**payload["summary"], "mapas": len(linhas), "cidades": len(cidades)}, "warnings": _avisos(payload, liberadas, linhas)}


def recortar_mapas_operacionais(payload: dict[str, Any], liberadas: set[str] | None, *, resumir: Callable[[list[dict[str, Any]]], dict[str, Any]]) -> dict[str, Any]:
    """Fechamento: refaz a soma de cada dia só com os mapas da pessoa."""
    if liberadas is None:
        return payload
    dias = [{"data": dia["data"], "summary": resumir(mapas), "maps": mapas} for dia in payload.get("days") or [] if (mapas := _das_operacoes(dia.get("maps"), liberadas))]
    todos = [mapa for dia in dias for mapa in dia["maps"]]
    return {**payload, "days": dias, "summary": {**payload["summary"], **resumir(todos), "dias": len(dias)}, "warnings": _avisos(payload, liberadas, dias)}


def recortar_devolucoes(payload: dict[str, Any], liberadas: set[str] | None) -> dict[str, Any]:
    if liberadas is None:
        return payload
    filiais = {op: base for op, base in payload["bases_entrega"]["filiais"].items() if operacao_liberada(op, liberadas)}
    geral = {campo: sum(base[campo] for base in filiais.values()) for campo in payload["bases_entrega"]["geral"]}
    cadastros = payload.get("cadastros") or {}
    return {
        **payload,
        "rows": _das_operacoes(payload.get("rows"), liberadas),
        "bases_entrega": {"geral": geral, "filiais": filiais},
        # Nome cadastrado sem filial vale para todas, então continua aparecendo.
        "cadastros": recortar_cadastros(cadastros, liberadas, com_gerais=True),
    }


def recortar_cadastros(cadastros: Mapping[str, Any], liberadas: set[str] | None, *, com_gerais: bool = False) -> dict[str, Any]:
    """Listas de cadastro da Entrega (setores, gerentes, caminhões, metas e operações)."""
    if liberadas is None:
        return dict(cadastros)

    def visivel(item: Mapping[str, Any]) -> bool:
        # A lista de operações do catálogo não tem ``filial``: o código dela é o da própria operação.
        filial = item["filial"] if "filial" in item else item.get("codigo")
        return operacao_liberada(filial, liberadas) or (com_gerais and not filial)

    return {campo: [item for item in valor if visivel(item)] if isinstance(valor, list) else valor for campo, valor in cadastros.items()}


def juntar_cadastro(atual: Iterable[dict[str, Any]] | None, novo: list[dict[str, Any]], liberadas: set[str] | None) -> list[dict[str, Any]]:
    """O que a pessoa salvou, mais o que é das outras operações, que ela nem recebeu na tela."""
    if liberadas is None:
        return novo
    dos_outros = [item for item in atual or [] if not operacao_liberada(item.get("filial"), liberadas)]
    if any(not operacao_liberada(item.get("filial"), liberadas) and item not in dos_outros for item in novo):
        raise HTTPException(status_code=403, detail="O cadastro tem uma operação fora do seu acesso.")
    return dos_outros + _das_operacoes(novo, liberadas)


def filtrar_rankings(payload: Mapping[str, Any], *, grupo: str = "", operacao: str = "") -> dict[str, Any]:
    """Mesmo filtro da tela, para o PDF sair com o que está sendo visto."""
    alvo = codigo_da_operacao(operacao)
    return {**payload, "rankings": {
        funcao: [
            item for item in itens or []
            if isinstance(item, Mapping)
            and (not grupo or grupo_da_operacao(item.get("filial")) == grupo)
            and (not operacao or codigo_da_operacao(item.get("filial")) == alvo)
        ]
        for funcao, itens in (payload.get("rankings") or {}).items()
    }}
