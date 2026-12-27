"""Controle de diaristas na aba Entrega.

Quem tem acesso à Entrega cuida do cadastro, lança, marca refeições, exclui e imprime recibos das operações dele.
Valores, metas e a importação do controle antigo pedem a permissão ``entrega_valores``.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from bot_api.services.diaristas_pdf import recibos_pdf
from bot_api.services.diaristas_service import CONTAS, SETORES, DiaristasService, NomeJaCadastrado, PessoaRepetida
from bot_api.services.filial_labels import FILIAL_LABELS
from bot_api.services.panel_escopo import exigir_permissao, tem_permissao

FEATURE = "entrega"
_FILIAL = r"^\d{1,4}$"
_MES = r"^20\d{2}-(0[1-9]|1[0-2])$"


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class PessoaPayload(_Payload):
    nome: str = Field(default="", max_length=120)
    funcao_id: str = Field(default="", max_length=60)


class LancarPayload(_Payload):
    filial: str = Field(pattern=_FILIAL)
    data: date
    setor: str = Field(max_length=8)
    conta: str = Field(max_length=16)
    pessoas: list[PessoaPayload] = Field(min_length=1, max_length=100)
    confirmar_repetidos: bool = False


class CadastroPayload(_Payload):
    nome: str = Field(min_length=1, max_length=120)
    telefone: str = Field(default="", max_length=30)
    funcao_id: str = Field(default="", max_length=60)
    observacao: str = Field(default="", max_length=500)


class NovoCadastroPayload(CadastroPayload):
    filial: str = Field(pattern=_FILIAL)


class RefeicoesPayload(_Payload):
    almoco: bool
    jantar: bool


class FuncaoPayload(_Payload):
    id: str = Field(default="", max_length=60)
    nome: str = Field(min_length=1, max_length=60)
    valor: float = Field(ge=0, le=10_000)


class ConfigPayload(_Payload):
    filial: str = Field(pattern=_FILIAL)
    funcoes: list[FuncaoPayload] = Field(min_length=1, max_length=30)
    limite_diarias: float = Field(ge=0, le=1_000_000)
    limite_alimentacao: float = Field(ge=0, le=1_000_000)
    valor_almoco: float = Field(ge=0, le=500)
    valor_jantar: float = Field(ge=0, le=500)
    cidade: str = Field(default="", max_length=80)
    uf: str = Field(default="", max_length=2)


class MetaPayload(_Payload):
    filial: str = Field(pattern=_FILIAL)
    competencia: str = Field(pattern=_MES)
    limite_diarias: float = Field(ge=0, le=1_000_000)
    limite_alimentacao: float = Field(ge=0, le=1_000_000)


class ImportarPayload(_Payload):
    filial: str = Field(pattern=_FILIAL)
    dados: dict[str, Any]


def create_admin_diaristas_router(
    *,
    service: DiaristasService,
    require_admin_panel_auth: Callable[..., dict[str, Any]],
    require_admin_panel_feature: Callable[[dict[str, Any], str], None],
    record_admin_panel_action: Callable[..., None] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/admin/diaristas")

    def contexto(
        request: Request,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_admin_panel_auth(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        require_admin_panel_feature(context, FEATURE)
        return context

    def com_valores(context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        exigir_permissao(context, "entrega_valores", "Seu usuário não tem a permissão Valores e metas da Entrega.")
        return context

    def filiais_do_usuario(context: dict[str, Any]) -> list[str]:
        todas = sorted(FILIAL_LABELS, key=int)
        dele = {str(filial).strip() for filial in context.get("filiais") or () if str(filial).strip()}
        if context.get("is_admin") or not dele or "*" in dele:
            return todas
        return [filial for filial in todas if filial in dele]

    def checar_filial(context: dict[str, Any], filial: str) -> str:
        if filial not in filiais_do_usuario(context):
            raise HTTPException(status_code=403, detail="Operação fora do seu acesso.")
        return filial

    def autor(context: dict[str, Any]) -> str:
        return str(context.get("username") or context.get("user_id") or ("admin" if context.get("is_admin") else context.get("mode") or ""))

    def registrar(request: Request, context: dict[str, Any], acao: str, dados: dict[str, Any]) -> None:
        if record_admin_panel_action:
            record_admin_panel_action(request=request, context=context, module="diaristas", action=acao, metadata=dados)

    def tentar(acao: Callable[[], Any]) -> Any:
        try:
            return acao()
        except (PessoaRepetida, NomeJaCadastrado) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="O banco de relatórios não está disponível agora.") from exc

    @router.get("")
    def ver(
        filial: str | None = Query(default=None, pattern=_FILIAL),
        competencia: str = Query(pattern=_MES),
        context: dict[str, Any] = Depends(contexto),
    ) -> dict[str, Any]:
        filiais = filiais_do_usuario(context)
        if not filiais:
            raise HTTPException(status_code=403, detail="Nenhuma operação liberada para você.")
        escolhida = checar_filial(context, filial or ("3" if "3" in filiais else filiais[0]))
        return {
            "ok": True,
            "pode_configurar": tem_permissao(context, "entrega_valores"),
            "filial": escolhida,
            "filiais": [{"codigo": codigo, "nome": FILIAL_LABELS.get(codigo, codigo)} for codigo in filiais],
            "contas": [{"codigo": codigo, "nome": nome} for codigo, nome in CONTAS.items()],
            "setores": list(SETORES),
            **tentar(lambda: service.mes(escolhida, competencia)),
        }

    @router.post("/lancamentos")
    def lancar(request: Request, payload: LancarPayload, context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        filial = checar_filial(context, payload.filial)
        resultado = tentar(lambda: service.lancar(
            filial, payload.data, setor=payload.setor, conta=payload.conta,
            pessoas=[pessoa.model_dump() for pessoa in payload.pessoas], actor=autor(context), confirmar_repetidos=payload.confirmar_repetidos,
        ))
        registrar(request, context, "lancar", {"filial": filial, "data": payload.data.isoformat(), "pessoas": resultado["lancados"], "repetidos_confirmados": payload.confirmar_repetidos})
        return {"ok": True, **resultado}

    # O log guarda de quem foi a mudança, sem copiar o telefone nem a observação para lá.
    @router.post("/pessoas")
    def cadastrar(request: Request, payload: NovoCadastroPayload, context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        checar_filial(context, payload.filial)
        pessoa = tentar(lambda: service.salvar_pessoa([payload.filial], actor=autor(context), **payload.model_dump()))
        registrar(request, context, "cadastrar_pessoa", {"id": pessoa["id"], "filial": pessoa["filial"], "nome": pessoa["nome"]})
        return {"ok": True, "pessoa": pessoa}

    @router.put("/pessoas/{pessoa_id}")
    def alterar_cadastro(request: Request, payload: CadastroPayload, pessoa_id: int = Path(ge=1), context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        pessoa = tentar(lambda: service.salvar_pessoa(filiais_do_usuario(context), pessoa_id=pessoa_id, actor=autor(context), **payload.model_dump()))
        if pessoa is None:
            raise HTTPException(status_code=404, detail="Diarista não encontrado no cadastro.")
        registrar(request, context, "alterar_pessoa", {"id": pessoa_id, "filial": pessoa["filial"], "nome": pessoa["nome"]})
        return {"ok": True, "pessoa": pessoa}

    @router.delete("/pessoas/{pessoa_id}")
    def remover_cadastro(request: Request, pessoa_id: int = Path(ge=1), context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        pessoa = tentar(lambda: service.remover_pessoa(filiais_do_usuario(context), pessoa_id))
        if pessoa is None:
            raise HTTPException(status_code=404, detail="Diarista não encontrado no cadastro.")
        registrar(request, context, "remover_pessoa", {"id": pessoa_id, **pessoa})
        return {"ok": True}

    @router.put("/lancamentos/{lancamento_id}/refeicoes")
    def refeicoes(payload: RefeicoesPayload, lancamento_id: int = Path(ge=1), context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        item = tentar(lambda: service.marcar_refeicoes(filiais_do_usuario(context), lancamento_id, almoco=payload.almoco, jantar=payload.jantar))
        if item is None:
            raise HTTPException(status_code=404, detail="Lançamento não encontrado.")
        return {"ok": True, "lancamento": item}

    @router.delete("/lancamentos/{lancamento_id}")
    def excluir(request: Request, lancamento_id: int = Path(ge=1), context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        item = tentar(lambda: service.excluir(filiais_do_usuario(context), lancamento_id, actor=autor(context)))
        if item is None:
            raise HTTPException(status_code=404, detail="Lançamento não encontrado.")
        registrar(request, context, "excluir", {"id": lancamento_id, "filial": item["filial"], "data": item["data"], "nome": item["nome"], "valor": item["valor"]})
        return {"ok": True}

    @router.get("/recibos")
    def recibos(
        request: Request,
        filial: str = Query(pattern=_FILIAL),
        data: date = Query(),
        lancamento_id: int | None = Query(default=None, ge=1),
        context: dict[str, Any] = Depends(contexto),
    ) -> Response:
        checar_filial(context, filial)
        itens = tentar(lambda: service.do_dia(filial, data, lancamento_id))
        if not itens:
            raise HTTPException(status_code=404, detail="Nenhum diarista nesta data.")
        config = tentar(lambda: service.config(filial))
        registrar(request, context, "baixar_recibos", {"filial": filial, "data": data.isoformat(), "recibos": len(itens)})
        nome = "recibos"
        if lancamento_id is not None:
            sem_acento = unicodedata.normalize("NFKD", itens[0]["nome"]).encode("ascii", "ignore").decode("ascii").lower()
            nome = "recibo-" + (re.sub(r"[^a-z0-9]+", "-", sem_acento).strip("-") or "diarista")
        return Response(
            content=recibos_pdf(itens, cidade=config["cidade"], uf=config["uf"]),
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{nome}-{data.isoformat()}.pdf"'},
        )

    @router.put("/config")
    def salvar_config(request: Request, payload: ConfigPayload, context: dict[str, Any] = Depends(com_valores)) -> dict[str, Any]:
        filial = checar_filial(context, payload.filial)
        config = tentar(lambda: service.salvar_config(filial, payload.model_dump(exclude={"filial"}), actor=autor(context)))
        registrar(request, context, "salvar_config", {"filial": filial, **config})
        return {"ok": True, "config": config}

    @router.put("/metas")
    def salvar_meta(request: Request, payload: MetaPayload, context: dict[str, Any] = Depends(com_valores)) -> dict[str, Any]:
        checar_filial(context, payload.filial)
        tentar(lambda: service.salvar_meta(actor=autor(context), **payload.model_dump()))
        registrar(request, context, "salvar_meta", payload.model_dump())
        return {"ok": True}

    @router.delete("/metas")
    def remover_meta(
        request: Request,
        filial: str = Query(pattern=_FILIAL),
        competencia: str = Query(pattern=_MES),
        context: dict[str, Any] = Depends(com_valores),
    ) -> dict[str, Any]:
        checar_filial(context, filial)
        if not tentar(lambda: service.remover_meta(filial, competencia)):
            raise HTTPException(status_code=404, detail="Este mês não tem meta própria.")
        registrar(request, context, "remover_meta", {"filial": filial, "competencia": competencia})
        return {"ok": True}

    @router.post("/importar")
    def importar(request: Request, payload: ImportarPayload, context: dict[str, Any] = Depends(com_valores)) -> dict[str, Any]:
        filial = checar_filial(context, payload.filial)
        resultado = tentar(lambda: service.importar_backup(filial, payload.dados, actor=autor(context)))
        resultado["ultimo_dia"] = resultado["ultimo_dia"].isoformat() if resultado["ultimo_dia"] else ""
        registrar(request, context, "importar_backup", {"filial": filial, **resultado})
        return {"ok": True, **resultado}

    return router
