"""Alimentação (Caju) na aba Entrega: conta do mês, ajustes, configuração, fechamento e planilha.

Quem tem a permissão "alimentacao" vê e ajusta as operações dele e pode fechar o mês.
Configuração e planilha para a Caju (que leva CPF) são só do admin; o CPF não aparece
para quem não é admin.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from bot_api.services.alimentacao_exportar import planilha_caju
from bot_api.services.alimentacao_pdf import build_alimentacao_pdf
from bot_api.services.alimentacao_service import AlimentacaoService
from bot_api.services.alimentacao_store import MesFechado
from bot_api.services.filial_labels import FILIAL_LABELS
from bot_api.services.panel_escopo import exigir_permissao, tem_permissao

FEATURE = "alimentacao"
_COMPETENCIA = r"^\d{4}-(0[1-9]|1[0-2])$"
_HORA = r"^([01]\d|2[0-3]):[0-5]\d$"


class AjustePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    competencia: str = Field(pattern=_COMPETENCIA)
    filial: str = Field(pattern=r"^\d{1,4}$")
    colaborador_id: int
    almoco: bool = False
    janta: bool = False
    primeiro_mes: bool = False
    ferias: bool = False
    sai_ferias: bool = False


class ParametrosPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filial: str = Field(pattern=r"^\d{1,4}$")
    valor_almoco: float = Field(ge=0, le=500)
    valor_janta: float = Field(ge=0, le=500)
    corte_janta: str = Field(pattern=_HORA)
    jornada_janta: str = Field(pattern=_HORA)
    puxadores: str = Field(default="", max_length=2000)
    dias_uteis_mes_seguinte: float = Field(ge=0, le=31)
    adiantamento: float = Field(ge=0, le=10000)


class FecharPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    competencia: str = Field(pattern=_COMPETENCIA)
    filial: str = Field(pattern=r"^\d{1,4}$")


def create_admin_alimentacao_router(
    *,
    service: AlimentacaoService,
    require_admin_panel_auth: Callable[..., dict[str, Any]],
    require_admin_panel_feature: Callable[[dict[str, Any], str], None],
    record_admin_panel_action: Callable[..., None] | None = None,
) -> APIRouter:
    router = APIRouter()

    def contexto(request: Request, authorization: str | None, x_api_token: str | None, x_admin_token: str | None) -> dict[str, Any]:
        context = require_admin_panel_auth(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        require_admin_panel_feature(context, FEATURE)
        return context

    def exigir_valores(context: dict[str, Any]) -> None:
        exigir_permissao(context, "entrega_valores", "Seu usuário não tem a permissão Valores e metas da Entrega.")

    def filiais_do_usuario(context: dict[str, Any]) -> list[str]:
        todas = sorted(FILIAL_LABELS, key=lambda codigo: int(codigo))
        if context.get("is_admin"):
            return todas
        dele = {str(f).strip() for f in context.get("filiais", ()) if str(f).strip()}
        if not dele or "*" in dele:
            return todas
        return [f for f in todas if f in dele]

    def checar_filial(context: dict[str, Any], filial: str) -> str:
        if str(filial) not in filiais_do_usuario(context):
            raise HTTPException(status_code=403, detail="Operação fora do seu acesso.")
        return str(filial)

    def autor(context: dict[str, Any]) -> str:
        return str(context.get("username") or context.get("user_id") or ("admin" if context.get("is_admin") else context.get("mode") or ""))

    def registrar(request: Request, context: dict[str, Any], acao: str, dados: dict[str, Any]) -> None:
        if record_admin_panel_action:
            record_admin_panel_action(request=request, context=context, module="alimentacao", action=acao, metadata=dados)

    def sem_cpf(resultado: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        if tem_permissao(context, "entrega_valores"):
            return resultado
        return {**resultado, "linhas": [{**linha, "cpf": ""} for linha in resultado.get("linhas", [])]}

    def calcular(competencia: str, filial: str) -> dict[str, Any]:
        try:
            return service.calcular(competencia, filial)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="O banco de relatórios não está disponível agora.") from exc

    @router.get("/api/admin/alimentacao")
    def ver(
        request: Request,
        filial: str | None = Query(default=None, pattern=r"^\d{1,4}$"),
        competencia: str | None = Query(default=None, pattern=_COMPETENCIA),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = contexto(request, authorization, x_api_token, x_admin_token)
        filiais = filiais_do_usuario(context)
        if not filiais:
            raise HTTPException(status_code=403, detail="Nenhuma operação liberada para você.")
        arquivos = service.espelhos.arquivos()
        competencias = sorted({c for c, f in arquivos if f in filiais}, reverse=True)
        mes = competencia or (competencias[0] if competencias else "")
        # Sem operação escolhida, abre a primeira que tem espelho no mês.
        com_espelho = [f for f in filiais if (mes, f) in arquivos]
        escolhida = filial or (com_espelho[0] if com_espelho else filiais[0])
        checar_filial(context, escolhida)
        return {
            "ok": True,
            "pode_configurar": tem_permissao(context, "entrega_valores"),
            "filial": escolhida,
            "filiais": [{"codigo": f, "nome": FILIAL_LABELS.get(f, f), "tem_espelho": (mes, f) in arquivos} for f in filiais],
            "competencias": competencias,
            "parametros": asdict(service.parametros(escolhida)),
            "espelhos_ignorados": list(getattr(service.espelhos, "ignorados", [])) if tem_permissao(context, "entrega_valores") else [],
            "resultado": sem_cpf(calcular(mes, escolhida), context) if mes else None,
        }

    @router.put("/api/admin/alimentacao/ajustes")
    def ajustar(
        request: Request,
        payload: AjustePayload,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = contexto(request, authorization, x_api_token, x_admin_token)
        filial = checar_filial(context, payload.filial)
        marcados = payload.model_dump(include={"almoco", "janta", "primeiro_mes", "ferias", "sai_ferias"})
        try:
            service.salvar_ajuste(payload.competencia, filial, payload.colaborador_id, marcados, actor=autor(context))
        except MesFechado as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        registrar(request, context, "ajustar", {"competencia": payload.competencia, "filial": filial, "colaborador_id": payload.colaborador_id, **marcados})
        return {"ok": True, "resultado": sem_cpf(calcular(payload.competencia, filial), context)}

    @router.get("/api/admin/alimentacao/parametros")
    def ver_parametros(
        request: Request,
        filial: str = Query(pattern=r"^\d{1,4}$"),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = contexto(request, authorization, x_api_token, x_admin_token)
        parametros = service.parametros(checar_filial(context, filial))
        return {"ok": True, "filial": filial, "parametros": asdict(parametros), "valor_mes_seguinte": parametros.valor_mes_seguinte}

    @router.put("/api/admin/alimentacao/parametros")
    def salvar_parametros(
        request: Request,
        payload: ParametrosPayload,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = contexto(request, authorization, x_api_token, x_admin_token)
        exigir_valores(context)
        checar_filial(context, payload.filial)
        dados = payload.model_dump(exclude={"filial"})
        service.salvar_parametros(payload.filial, dados, actor=autor(context))
        registrar(request, context, "salvar_parametros", {"filial": payload.filial, **dados})
        return {"ok": True}

    @router.post("/api/admin/alimentacao/fechar")
    def fechar(
        request: Request,
        payload: FecharPayload,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = contexto(request, authorization, x_api_token, x_admin_token)
        filial = checar_filial(context, payload.filial)
        try:
            resultado = service.fechar(payload.competencia, filial, actor=autor(context))
        except MesFechado as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        registrar(request, context, "fechar", {"competencia": payload.competencia, "filial": filial, "total": resultado["totais"]["a_receber"]})
        return {"ok": True, "resultado": sem_cpf(resultado, context)}

    @router.get("/api/admin/alimentacao/exportar")
    def exportar(
        request: Request,
        competencia: str = Query(pattern=_COMPETENCIA),
        filial: str | None = Query(default=None, pattern=r"^\d{1,4}$"),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> Response:
        context = contexto(request, authorization, x_api_token, x_admin_token)
        exigir_valores(context)
        permitidas = filiais_do_usuario(context)
        filiais = [checar_filial(context, filial)] if filial else [f for c, f in service.espelhos.arquivos() if c == competencia and f in permitidas]
        resultados = [calcular(competencia, f) for f in sorted(set(filiais), key=int)]
        registrar(request, context, "exportar", {"competencia": competencia, "filiais": [r["filial"] for r in resultados]})
        return Response(
            content=planilha_caju(resultados),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="alimentacao_caju_{competencia}.xlsx"'},
        )

    @router.get("/api/admin/alimentacao/pdf")
    def pdf(
        request: Request,
        competencia: str = Query(pattern=_COMPETENCIA),
        filial: str = Query(pattern=r"^\d{1,4}$"),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> Response:
        """Relação visual para a equipe da Entrega, no padrão já usado na Caju."""
        context = contexto(request, authorization, x_api_token, x_admin_token)
        filial = checar_filial(context, filial)
        try:
            content, filename = build_alimentacao_pdf(calcular(competencia, filial))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        registrar(request, context, "exportar_pdf", {"competencia": competencia, "filial": filial})
        return Response(
            content=content,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    return router
