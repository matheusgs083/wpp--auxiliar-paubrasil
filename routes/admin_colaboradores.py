"""Cadastro de colaboradores (motoristas e ajudantes): lista, edição e exportação. Só admin.

Os dados entram pelos relatórios do Promax (01.20.01.47/48) e pela planilha da Caju,
na aba Relatórios; aqui o admin confere, corrige e baixa a base.
"""
from __future__ import annotations

import csv
import io
import unicodedata
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from bot_api.services.colaboradores_service import ColaboradoresService
from bot_api.services.filial_labels import FILIAL_LABELS
from bot_api.services.panel_escopo import exigir_filial, exigir_permissao, filiais_liberadas

FUNCOES = ("MOTORISTA", "AJUDANTE")  # o cadastro é só da entrega


class ColaboradorUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nome: str | None = Field(default=None, min_length=3, max_length=120)
    funcao: Literal["MOTORISTA", "AJUDANTE"] | None = None
    matricula_ponto: str | None = Field(default=None, max_length=16, pattern=r"^\d*$")
    recebe_alimentacao: bool | None = None
    ativo: bool | None = None


class ColaboradorNovo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filial: str = Field(pattern=r"^\d{1,4}$")
    nome: str = Field(min_length=3, max_length=120)
    funcao: Literal["MOTORISTA", "AJUDANTE"]
    matricula_ponto: str = Field(default="", max_length=16, pattern=r"^\d*$")
    recebe_alimentacao: bool = True


def _cpf_formatado(cpf: Any) -> str:
    digitos = str(cpf or "").strip()
    return f"{digitos[:3]}.{digitos[3:6]}.{digitos[6:9]}-{digitos[9:]}" if len(digitos) == 11 else ""


def _filial_nome(codigo: Any) -> str:
    return FILIAL_LABELS.get(str(codigo), f"Filial {codigo}")


def _ficha(linha: Mapping[str, Any]) -> dict[str, Any]:
    atualizado = linha.get("atualizado_em")
    return {
        "id": linha["id"],
        "filial": str(linha["filial"]),
        "filial_nome": _filial_nome(linha["filial"]),
        "nome": linha["nome"],
        "funcao": linha["funcao"],
        "codigo_promax": str(linha.get("codigo_promax") or ""),
        "matricula_ponto": str(linha.get("matricula_ponto") or ""),
        "cpf": _cpf_formatado(linha.get("cpf")),
        "status_promax": linha.get("status_promax") or "",
        "recebe_alimentacao": bool(linha.get("recebe_alimentacao")),
        "funcao_a_confirmar": bool(linha.get("funcao_a_confirmar")),
        "ativo": bool(linha.get("ativo")),
        "atualizado_por": linha.get("atualizado_por") or "",
        "atualizado_em": atualizado.isoformat() if isinstance(atualizado, datetime) else str(atualizado or ""),
    }


def create_admin_colaboradores_router(
    *,
    service: ColaboradoresService,
    require_admin_panel_auth: Callable[..., dict[str, Any]],
    record_admin_panel_action: Callable[..., None] | None = None,
    pendencias_do_ponto: Callable[[], list[dict[str, Any]]] | None = None,
) -> APIRouter:
    """``pendencias_do_ponto``: matrículas do espelho de ponto que não estão no cadastro."""
    router = APIRouter()

    def colaboradores_context(request: Request, authorization: str | None, x_api_token: str | None, x_admin_token: str | None) -> dict[str, Any]:
        context = require_admin_panel_auth(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        exigir_permissao(context, "colaboradores", "Seu usuário não tem a permissão Colaboradores.")
        return context

    def buscar(context: dict[str, Any], filial: str | None, busca: str | None, situacao: str) -> list[dict[str, Any]]:
        liberadas = filiais_liberadas(context)
        filiais = [exigir_filial(context, filial)] if filial else None if liberadas is None else sorted(liberadas, key=int)
        try:
            linhas = service.listar(filiais=filiais, busca=busca or "", somente_ativos=situacao == "ativos")
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="O banco de relatórios não está disponível agora.") from exc
        fichas = [_ficha(linha) for linha in linhas]
        if situacao == "inativos":
            fichas = [f for f in fichas if not f["ativo"]]
        elif situacao == "a_conferir":
            fichas = [f for f in fichas if f["funcao_a_confirmar"] or (f["ativo"] and f["recebe_alimentacao"] and not f["matricula_ponto"])]
        return fichas

    @router.get("/api/admin/colaboradores")
    def listar(
        request: Request,
        filial: str | None = Query(default=None, max_length=8, pattern=r"^\d*$"),
        busca: str | None = Query(default=None, max_length=120),
        situacao: Literal["ativos", "inativos", "todos", "a_conferir"] = Query(default="ativos"),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = colaboradores_context(request, authorization, x_api_token, x_admin_token)
        liberadas = filiais_liberadas(context)
        fichas = buscar(context, filial, busca, situacao)
        return {
            "ok": True,
            "colaboradores": fichas,
            "total": len(fichas),
            "filiais": [{"codigo": codigo, "nome": nome} for codigo, nome in sorted(FILIAL_LABELS.items(), key=lambda par: int(par[0])) if liberadas is None or codigo in liberadas],
        }

    @router.get("/api/admin/colaboradores/pendencias")
    def pendencias(
        request: Request,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        liberadas = filiais_liberadas(colaboradores_context(request, authorization, x_api_token, x_admin_token))
        if pendencias_do_ponto is None:
            return {"ok": True, "pendencias": []}
        try:
            return {"ok": True, "pendencias": [item for item in pendencias_do_ponto() if liberadas is None or str(item.get("filial") or "") in liberadas]}
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="O banco de relatórios não está disponível agora.") from exc

    @router.post("/api/admin/colaboradores")
    def criar(
        request: Request,
        payload: ColaboradorNovo,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = colaboradores_context(request, authorization, x_api_token, x_admin_token)
        if payload.filial not in FILIAL_LABELS:
            raise HTTPException(status_code=422, detail="Operação desconhecida.")
        exigir_filial(context, payload.filial)
        actor = str(context.get("username") or context.get("user_id") or "admin")
        try:
            linha = service.criar(**payload.model_dump(), actor=actor)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if record_admin_panel_action:
            record_admin_panel_action(request=request, context=context, module="colaboradores", action="criar_colaborador", metadata={"id": linha["id"], "filial": payload.filial})
        return {"ok": True, "colaborador": _ficha(linha)}

    @router.put("/api/admin/colaboradores/{colaborador_id}")
    def atualizar(
        request: Request,
        colaborador_id: int,
        payload: ColaboradorUpdate,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = colaboradores_context(request, authorization, x_api_token, x_admin_token)
        campos = payload.model_dump(exclude_unset=True)
        if not campos:
            raise HTTPException(status_code=422, detail="Nada para alterar.")
        liberadas = filiais_liberadas(context)
        if liberadas is not None and not any(int(linha["id"]) == colaborador_id for linha in service.listar(filiais=sorted(liberadas, key=int))):
            raise HTTPException(status_code=404, detail="Colaborador não encontrado.")
        actor = str(context.get("username") or context.get("user_id") or "admin")
        try:
            linha = service.atualizar(colaborador_id, campos, actor=actor)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if linha is None:
            raise HTTPException(status_code=404, detail="Colaborador não encontrado.")
        if record_admin_panel_action:
            record_admin_panel_action(request=request, context=context, module="colaboradores", action="atualizar_colaborador", metadata={"id": colaborador_id, "campos": sorted(campos)})
        return {"ok": True, "colaborador": _ficha(linha)}

    @router.get("/api/admin/colaboradores/exportar")
    def exportar(
        request: Request,
        filial: str | None = Query(default=None, max_length=8, pattern=r"^\d*$"),
        busca: str | None = Query(default=None, max_length=120),
        situacao: Literal["ativos", "inativos", "todos", "a_conferir"] = Query(default="ativos"),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> Response:
        context = colaboradores_context(request, authorization, x_api_token, x_admin_token)
        fichas = buscar(context, filial, busca, situacao)
        saida = io.StringIO()
        escritor = csv.writer(saida, delimiter=";")
        escritor.writerow(["Operação", "Nome", "Função", "Código Promax", "Matrícula do ponto", "CPF", "Situação no Promax", "Recebe alimentação", "Ativo"])
        for f in fichas:
            escritor.writerow([
                f["filial_nome"], f["nome"], f["funcao"], f["codigo_promax"], f["matricula_ponto"], f["cpf"],
                f["status_promax"], "Sim" if f["recebe_alimentacao"] else "Não", "Sim" if f["ativo"] else "Não",
            ])
        if record_admin_panel_action:
            record_admin_panel_action(request=request, context=context, module="colaboradores", action="exportar_colaboradores", metadata={"filial": filial or "", "total": len(fichas)})
        rotulo = unicodedata.normalize("NFD", _filial_nome(filial) if filial else "todas").encode("ascii", "ignore").decode("ascii")
        nome = f"colaboradores_{rotulo.lower().replace(' ', '_')}.csv"
        return Response(
            content=saida.getvalue().encode("utf-8-sig"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{nome}"'},
        )

    return router
