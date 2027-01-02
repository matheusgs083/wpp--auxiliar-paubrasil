"""Permissões específicas e operações do usuário do painel, num lugar só.

Sem isto, cada recurso mais sensível exigia ``is_admin`` e a pessoa virava administradora
só para usar uma tela.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from fastapi import HTTPException

from bot_api.commercial_scope import normalize_numeric_code, normalize_sector_scope_input
from bot_api.services.clientes_escopo import EscopoClientes

# Permissão específica -> bloco da tela onde ela aparece (marcado junto, porque sozinha não abre nada).
PERMISSOES_ESPECIFICAS: dict[str, str] = {
    "pedidos_gerencial": "pedidos",
    "pedidos_liberar": "pedidos",
    "pedidos_bonificacao": "pedidos",
    "pedidos_fora_horario": "pedidos",
    "pedidos_regras": "pedidos",
    "estoque_atualizar": "estoque",
    "colaboradores": "entrega",
    "entrega_valores": "entrega",
    "liga_regras": "entrega",
    "monitoramento_escala": "monitoramento",
    "monitoramento_motoristas": "monitoramento",
    "monitoramento_excecoes": "monitoramento",
    "monitoramento_excecoes_gerencial": "monitoramento",
}


def completar_permissoes(permissoes: Iterable[str]) -> list[str]:
    """Acrescenta o bloco de cada permissão específica."""
    lista = list(permissoes)
    for item in tuple(lista):
        bloco = PERMISSOES_ESPECIFICAS.get(item)
        # Valores da alimentação também servem a quem só tem Alimentação.
        if item == "entrega_valores" and "alimentacao" in lista:
            continue
        if bloco and bloco not in lista:
            lista.append(bloco)
    return lista


def tem_permissao(context: Mapping[str, Any] | None, permissao: str) -> bool:
    """Administrador ou permissão marcada no usuário. Os acessos por token não ganham permissão específica."""
    if not context:
        return False
    return bool(context.get("is_admin")) or permissao in {str(item).strip().lower() for item in context.get("features") or ()}


def exigir_permissao(context: Mapping[str, Any] | None, permissao: str, mensagem: str) -> None:
    if not tem_permissao(context, permissao):
        raise HTTPException(status_code=403, detail=mensagem)


def filiais_liberadas(context: Mapping[str, Any] | None) -> set[str] | None:
    """Operações do usuário: ``None`` é todas; conjunto vazio é nenhuma.

    Vale o que está marcado em Operações mais as filiais da carteira (setores e GVs).
    """
    context = context or {}
    if context.get("is_admin"):
        return None
    marcadas = [str(item).strip() for item in context.get("filiais") or () if str(item).strip()]
    if "*" in marcadas:
        return None
    carteira = [normalize_sector_scope_input(str(item)).split("_", 1)[0] for campo in ("seller_scopes", "gv_scopes") for item in context.get(campo) or ()]
    return {codigo for codigo in (normalize_numeric_code(item) for item in [*marcadas, *carteira]) if codigo}


def exigir_filial(context: Mapping[str, Any] | None, filial: Any) -> str:
    codigo = normalize_numeric_code(str(filial or ""))
    liberadas = filiais_liberadas(context)
    if liberadas is not None and codigo not in liberadas:
        raise HTTPException(status_code=403, detail="Operação fora do seu acesso.")
    return codigo


def pedido_no_escopo(escopo: EscopoClientes, filial: str, pedido: Mapping[str, Any]) -> bool:
    """O pedido é da carteira (setor ou GV) ou da operação de quem consulta?"""
    if escopo.irrestrito:
        return True
    if escopo.filiais:
        return filial in escopo.filiais
    setor = normalize_sector_scope_input(f"{filial}-{pedido.get('vendedor') or ''}")
    gv = normalize_sector_scope_input(f"{filial}-{pedido.get('gv') or ''}")
    return bool((setor and setor in escopo.setores) or (gv and gv in escopo.gvs))
