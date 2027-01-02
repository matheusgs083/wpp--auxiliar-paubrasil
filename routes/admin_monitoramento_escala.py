"""Escala do dia na aba Monitoramento: a grade, a equipe, os carros e as ausências."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field

from bot_api.services.filial_labels import FILIAL_LABELS
from bot_api.services.monitoramento_escala import EscalaMudou, escala_em_excel
from bot_api.services.monitoramento_escala_importar import MAX_BYTES, ler_planilha, sem_copias
from bot_api.services.monitoramento_escala_sugestao import SEMANAS, SEMANAS_DA_CERTA, aprendido_da_semana, quem_costuma, sugerir
from bot_api.services.monitoramento_service import MonitoramentoIndisponivel
from bot_api.services.panel_escopo import exigir_filial, exigir_permissao, filiais_liberadas, tem_permissao

logger = logging.getLogger(__name__)

PERMISSAO = "monitoramento_escala"
MAX_LINHAS = 120
MAX_PLANILHAS = 12


class LinhaDaEscala(BaseModel):
    placa: str = Field(default="", max_length=40)
    rota: str = Field(default="", max_length=300)
    pernoite: str = Field(default="", max_length=20)
    peso: str = Field(default="", max_length=80)
    motorista: str = Field(default="", max_length=80)
    ajudante1: str = Field(default="", max_length=80)
    ajudante2: str = Field(default="", max_length=80)
    moto: str = Field(default="", max_length=80)
    destaque: str = Field(default="", max_length=1)
    kg: str = Field(default="", max_length=7, pattern=r"^\d*$")
    kg_de: str = Field(default="", max_length=400)


class DiaDaEscala(BaseModel):
    linhas: list[LinhaDaEscala] = Field(max_length=MAX_LINHAS)
    versao: int = Field(ge=0)


class LinhasDaEscala(BaseModel):
    linhas: list[LinhaDaEscala] = Field(max_length=MAX_LINHAS)


class ApelidoDeRota(BaseModel):
    nome: str = Field(min_length=3, max_length=60)
    cidades: str = Field(default="", max_length=200)


class PessoaDaEscala(BaseModel):
    id: str = Field(default="", pattern=r"^([cx]\d{1,18})?$")
    apelido: str = Field(min_length=1, max_length=60)
    funcao: Literal["MOTORISTA", "AJUDANTE", "PUXADA"]
    ativo: bool = True
    so_rotas: str = Field(default="", max_length=200)
    puxa: str = Field(default="", pattern=r"^([cx]\d{1,18})?$")


class CarroDaEscala(BaseModel):
    placa: str = Field(max_length=10)
    peso_limite: float | None = Field(default=None, gt=0, le=100_000)
    ativo: bool = True


class CadastroDaEscala(BaseModel):
    pessoas: list[PessoaDaEscala] = Field(default_factory=list, max_length=400)
    carros: list[CarroDaEscala] = Field(default_factory=list, max_length=200)


class NovaAusencia(BaseModel):
    pessoa: str = Field(pattern=r"^[cx]\d{1,18}$")
    tipo: Literal["folga", "ferias", "atestado", "outro"]
    de: date
    ate: date


def create_admin_monitoramento_escala_router(
    *,
    service: Any,
    require_admin_panel_auth: Callable[..., dict[str, Any]],
    require_admin_panel_feature: Callable[[dict[str, Any] | None, str], None],
    record_admin_panel_action: Callable[..., None] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/admin/monitoramento/escala")

    def contexto(
        request: Request,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_admin_panel_auth(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        require_admin_panel_feature(context, "monitoramento")
        return context

    def quem_monta(context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        exigir_permissao(context, PERMISSAO, "Seu usuário só pode ver a escala. Para mudar, peça a permissão Montar escala.")
        return context

    def nome_de(context: dict[str, Any]) -> str:
        return str(context.get("display_name") or context.get("username") or "painel")[:120]

    def registrar(request: Request, context: dict[str, Any], acao: str, **dados: Any) -> None:
        if record_admin_panel_action:
            record_admin_panel_action(request=request, context=context, module="monitoramento", action=acao, metadata=dados)

    @router.get("")
    def semana(filial: str = Query(max_length=8), dia: date = Query(), context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        """A semana inteira do dia pedido, mais os dias logo antes dela."""
        codigo = exigir_filial(context, filial)
        dados = _tentar(lambda: service.semana(codigo, dia))
        segunda = date.fromisoformat(dados["semana"][0])
        aprendido = aprendido_da_semana(dados["pessoas"], _tentar(lambda: service.historico(codigo, segunda, SEMANAS_DA_CERTA + 2)), segunda, dados.get("apelidos"))
        return {"ok": True, "pode_montar": tem_permissao(context, PERMISSAO), **dados, **aprendido}

    @router.get("/escala.xlsx")
    def planilha(filial: str = Query(max_length=8), dia: date = Query(), context: dict[str, Any] = Depends(contexto)) -> Response:
        codigo = exigir_filial(context, filial)
        dados = _tentar(lambda: service.semana(codigo, dia))
        operacao = FILIAL_LABELS.get(codigo, codigo)
        return Response(
            escala_em_excel(dados, operacao),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="escala-{codigo}-{dados["semana"][0]}.xlsx"', "Cache-Control": "no-store"},
        )

    @router.post("/importar")
    def importar(request: Request, arquivos: list[UploadFile] = File(...), gravar: bool = Query(default=False), context: dict[str, Any] = Depends(quem_monta)) -> dict[str, Any]:
        """Escalas antigas das planilhas. Sem ``gravar``, só conta o que entraria."""
        if len(arquivos) > MAX_PLANILHAS:
            raise HTTPException(status_code=422, detail=f"Mande até {MAX_PLANILHAS} planilhas por vez.")
        filiais = filiais_liberadas(context)
        operacoes = {f: nome for f, nome in FILIAL_LABELS.items() if filiais is None or f in filiais}
        dias = sem_copias(d for a in arquivos for d in _ler(a, operacoes))
        if gravar:
            novos = _tentar(lambda: service.importar(dias, por="planilha"))
            registrar(request, context, "escala_importada", dias=len(novos))
        else:
            ja_tem = _tentar(lambda: service.dias_com_escala(operacoes))
            novos = [{"filial": d["filial"], "dia": d["dia"].isoformat()} for d in dias if (d["filial"], d["dia"]) not in ja_tem]
        resumo = []
        for f in sorted({d["filial"] for d in dias}):
            todos = [d["dia"].isoformat() for d in dias if d["filial"] == f]
            resumo.append({"operacao": FILIAL_LABELS.get(f, f), "dias": len(todos), "novos": sum(1 for n in novos if n["filial"] == f), "de": min(todos), "ate": max(todos)})
        return {"ok": True, "gravado": gravar, "operacoes": resumo, "novos": len(novos)}

    @router.post("/{filial}/{dia}/calcular")
    def calcular(filial: str, dia: date, dados: LinhasDaEscala, context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        """Peso de cada rota pela crítica, com os clientes, enquanto a pessoa escreve. Não grava."""
        codigo = exigir_filial(context, filial)
        return {"ok": True, "calculo": _tentar(lambda: service.calcular(codigo, dia, [l.model_dump() for l in dados.linhas]))}

    @router.put("/{filial}/apelidos")
    def apelido(request: Request, filial: str, dados: ApelidoDeRota, context: dict[str, Any] = Depends(quem_monta)) -> dict[str, Any]:
        """Ensina o que um nome de rota quer dizer. Cidades em branco esquecem o nome."""
        codigo = exigir_filial(context, filial)
        _tentar(lambda: service.gravar_apelido(codigo, dados.nome, dados.cidades))
        registrar(request, context, "escala_apelido", filial=codigo, nome=dados.nome)
        return {"ok": True}

    @router.get("/{filial}/{dia}/quem")
    def quem(filial: str, dia: date, rota: str = Query(max_length=300), motorista: str = Query(default="", max_length=80), context: dict[str, Any] = Depends(quem_monta)) -> dict[str, Any]:
        """Quem mais combina com a rota, para ordenar a lista de nomes."""
        codigo = exigir_filial(context, filial)
        equipe = lambda: {"pessoas": service.pessoas(codigo), "apelidos": service.apelidos(codigo)}  # noqa: E731
        return {"ok": True, "pessoas": _tentar(lambda: quem_costuma(equipe(), service.historico(codigo, dia, SEMANAS), dia, rota=rota, motorista=motorista))}

    @router.get("/{filial}/{dia}/sugestao")
    def sugestao(filial: str, dia: date, context: dict[str, Any] = Depends(quem_monta)) -> dict[str, Any]:
        """Proposta para as células vazias. Não grava: quem monta confere e usa na tela."""
        codigo = exigir_filial(context, filial)
        return {"ok": True, **_tentar(lambda: sugerir(service.semana(codigo, dia), service.historico(codigo, dia, SEMANAS), dia, critica=service.critica(codigo)))}

    @router.get("/{filial}/{dia}")
    def um_dia(filial: str, dia: date, context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        codigo = exigir_filial(context, filial)
        return {"ok": True, "linhas": _tentar(lambda: service.linhas_do_dia(codigo, dia))}

    @router.put("/{filial}/cadastro")
    def cadastro(request: Request, filial: str, dados: CadastroDaEscala, context: dict[str, Any] = Depends(quem_monta)) -> dict[str, Any]:
        codigo = exigir_filial(context, filial)
        _tentar(lambda: service.gravar_cadastro(codigo, [p.model_dump() for p in dados.pessoas], [c.model_dump() for c in dados.carros]))
        registrar(request, context, "escala_cadastro", filial=codigo, pessoas=len(dados.pessoas), carros=len(dados.carros))
        return {"ok": True}

    @router.post("/{filial}/ausencias", status_code=201)
    def criar_ausencia(request: Request, filial: str, nova: NovaAusencia, context: dict[str, Any] = Depends(quem_monta)) -> dict[str, Any]:
        codigo = exigir_filial(context, filial)
        _tentar(lambda: service.criar_ausencia(codigo, nova.pessoa, nova.tipo, nova.de, nova.ate, por=nome_de(context)))
        registrar(request, context, "escala_ausencia", filial=codigo, pessoa=nova.pessoa, tipo=nova.tipo, de=nova.de.isoformat(), ate=nova.ate.isoformat())
        return {"ok": True}

    @router.delete("/{filial}/ausencias/{ausencia}")
    def apagar_ausencia(request: Request, filial: str, ausencia: int, context: dict[str, Any] = Depends(quem_monta)) -> dict[str, Any]:
        codigo = exigir_filial(context, filial)
        if not _tentar(lambda: service.apagar_ausencia(codigo, ausencia)):
            raise HTTPException(status_code=404, detail="Essa ausência já tinha sido tirada.")
        registrar(request, context, "escala_ausencia_tirada", filial=codigo, ausencia=ausencia)
        return {"ok": True}

    @router.put("/{filial}/{dia}")
    def gravar(request: Request, filial: str, dia: date, dados: DiaDaEscala, context: dict[str, Any] = Depends(quem_monta)) -> dict[str, Any]:
        codigo = exigir_filial(context, filial)
        gravado = _tentar(lambda: service.gravar(codigo, dia, [l.model_dump() for l in dados.linhas], versao=dados.versao, por=nome_de(context)))
        # A tela salva sozinha a cada mudança: no histórico entra só a primeira gravação do dia.
        if gravado["versao"] == 1:
            registrar(request, context, "escala_criada", filial=codigo, dia=dia.isoformat())
        return {"ok": True, **gravado}

    return router


def _ler(arquivo: UploadFile, operacoes: dict[str, str]) -> list[dict[str, Any]]:
    try:
        return ler_planilha(arquivo.file.read(MAX_BYTES + 1), operacoes)["dias"]
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"{arquivo.filename or 'Planilha'}: {exc}") from exc


def _tentar(chamada: Callable[[], Any]) -> Any:
    try:
        return chamada()
    except EscalaMudou as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except MonitoramentoIndisponivel as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
