from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, datetime, time as hora_do_dia
from secrets import compare_digest
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field

from bot_api.commercial_scope import normalize_numeric_code
from bot_api.routes.admin_pedidos import _load_authorized_client
from bot_api.services.bees_excecoes_service import ExcecaoRepetida, conferir_datas
from bot_api.services.bees_rotas import FUSO_LOCAL
from bot_api.services.clientes_escopo import EscopoClientes
from bot_api.services.filial_labels import FILIAL_LABELS
from bot_api.services.monitoramento_service import MonitoramentoIndisponivel
from bot_api.services.panel_escopo import exigir_filial, exigir_permissao, filiais_liberadas

PERMISSAO = "monitoramento_excecoes"
MAX_CLIENTES = 30
MAX_ACHADOS = 10


class ClienteDaExcecao(BaseModel):
    filial: str = Field(pattern=r"^\d{1,8}$")
    cliente: str = Field(pattern=r"^\d{1,20}$")


class NovaExcecao(BaseModel):
    clientes: list[ClienteDaExcecao] = Field(min_length=1, max_length=MAX_CLIENTES)
    tipo: Literal["inclusao", "exclusao"] = "inclusao"
    data_entrega: date
    prazo_data: date | None = None
    prazo_hora: hora_do_dia | None = None


class PedidoRobo(BaseModel):
    worker: str = Field(min_length=1, max_length=120)
    centros: list[str] = Field(default_factory=list, max_length=100)
    ligou: bool = False


class ResultadoRobo(BaseModel):
    worker: str = Field(min_length=1, max_length=120)
    status: Literal["salva", "ja_existia", "recusada", "falhou", "conferir"]
    mensagem: str = Field(default="", max_length=600)


class RoboTravado(BaseModel):
    worker: str = Field(min_length=1, max_length=120)
    erro: str = Field(default="", max_length=600)


def create_admin_bees_excecoes_router(
    *,
    service: Any,
    dclientes_query_service: Any,
    require_admin_panel_auth: Callable[..., dict[str, Any]],
    require_admin_panel_feature: Callable[[dict[str, Any] | None, str], None],
    record_security_event: Callable[..., None],
    record_admin_panel_action: Callable[..., None] | None = None,
    worker_token: str = "",
    agora: Callable[[], datetime] = lambda: datetime.now(FUSO_LOCAL),
) -> APIRouter:
    router = APIRouter()
    token_esperado = str(worker_token or "").strip()

    def contexto(
        request: Request,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_admin_panel_auth(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        require_admin_panel_feature(context, "monitoramento")
        exigir_permissao(context, PERMISSAO, "Seu usuário não tem a permissão Exceções do BEES.")
        return context

    def registrar(request: Request, context: dict[str, Any], acao: str, **dados: Any) -> None:
        if record_admin_panel_action:
            record_admin_panel_action(request=request, context=context, module="monitoramento", action=acao, metadata=dados)

    def filiais_do_envio(context: dict[str, Any]) -> list[str]:
        """Operações da pessoa que a conta do BEES One alcança. Ninguém precisa escolher: vem do CDD."""
        liberadas = filiais_liberadas(context)
        return [f for f in _tentar(service.robo)["filiais"] if liberadas is None or f in liberadas]

    @router.get("/api/admin/monitoramento/excecoes/clientes")
    def buscar_clientes(busca: str = Query(min_length=2, max_length=120), context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        """O mesmo NB pode existir em mais de uma operação: volta um resultado para cada."""
        filiais, texto = filiais_do_envio(context), busca.strip()
        if not filiais or len(texto) < 2:
            return {"ok": True, "clientes": []}
        setores = EscopoClientes(irrestrito=False, filiais=tuple(filiais)).allowed_sectors
        digitos = re.sub(r"\D+", "", texto)
        try:
            if len(digitos) in (11, 14) and not re.search(r"[A-Za-zÀ-ÿ]", texto):
                achados = dclientes_query_service.search_by_document(digitos, allowed_sectors=setores, limit=MAX_ACHADOS)
            elif texto.isdigit():
                achados = [c for f in filiais for c in dclientes_query_service.search_by_registration(f, texto, allowed_sectors=setores)]
            else:
                achados = dclientes_query_service.search_by_fantasia(texto, allowed_sectors=setores, limit=MAX_ACHADOS)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="Cadastro de clientes indisponível no momento. Tente de novo em instantes.") from exc
        clientes = []
        for c in achados:
            filial = normalize_numeric_code(str(c.filial))
            if filial in filiais:
                clientes.append({"filial": filial, "operacao": FILIAL_LABELS.get(filial, filial), "cliente": normalize_numeric_code(str(c.cod_pdv)), "nome": str(c.nome_fantasia or c.razao_social or ""), "cidade": str(c.cidade or "")})
        return {"ok": True, "clientes": clientes[:MAX_ACHADOS]}

    @router.get("/api/admin/monitoramento/excecoes")
    def listar(context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        robo = _tentar(service.robo)
        liberadas = filiais_liberadas(context)
        filiais = [FILIAL_LABELS.get(f, f) for f in robo["filiais"] if liberadas is None or f in liberadas]
        return {"ok": True, "excecoes": _tentar(lambda: service.recentes(liberadas)), "robo": {"situacao": robo["situacao"], "erro": robo["erro"]}, "operacoes": filiais, "max_clientes": MAX_CLIENTES}

    @router.post("/api/admin/monitoramento/excecoes", status_code=202)
    def criar(request: Request, nova: NovaExcecao, context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        pedidos = list(dict.fromkeys((exigir_filial(context, c.filial), normalize_numeric_code(c.cliente)) for c in nova.clientes))
        filiais = sorted({filial for filial, _ in pedidos})
        if not set(filiais) <= set(filiais_do_envio(context)):
            raise HTTPException(status_code=409, detail="A conta do BEES One usada pelo robô não alcança a operação de um dos clientes.")
        escopo = EscopoClientes(irrestrito=False, filiais=tuple(filiais))
        try:
            prazo = conferir_datas(nova.tipo, nova.data_entrega, nova.prazo_data, nova.prazo_hora, agora=agora())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        clientes, sem_documento = [], []
        for filial, nb in pedidos:
            registro = _load_authorized_client(dclientes_query_service, filial=filial, cliente=nb, escopo=escopo)
            documento = str(getattr(registro, "documento", "") or "")
            if not documento:
                sem_documento.append(nb)
            clientes.append({"filial": filial, "cliente": nb, "documento": documento, "nome": str(registro.nome_fantasia or registro.razao_social or "")})
        if sem_documento:
            # O mesmo NB existe em mais de uma operação: sem o CPF/CNPJ o robô poderia lançar no cliente errado.
            raise HTTPException(status_code=422, detail=f"Sem CPF ou CNPJ no cadastro: NB {', '.join(sem_documento)}. Nada foi enviado.")
        try:
            criadas = _tentar(lambda: service.pedir(clientes, tipo=nova.tipo, data_entrega=nova.data_entrega, prazo=prazo, por=str(context.get("display_name") or context.get("username") or "painel")))
        except ExcecaoRepetida as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        record_security_event(request, channel="api", event_type="admin_bees_excecao", decision="allowed", reason=f"filial={','.join(filiais)};clientes={len(clientes)};tipo={nova.tipo};entrega={nova.data_entrega}")
        registrar(request, context, "excecao_bees", clientes=[f"{filial}/{nb}" for filial, nb in pedidos], tipo=nova.tipo, data_entrega=nova.data_entrega.isoformat(), prazo=prazo.isoformat() if prazo else "")
        return {"ok": True, "excecoes": criadas}

    @router.post("/api/admin/monitoramento/excecoes/{identificador}/{acao}")
    def mudar(request: Request, identificador: int, acao: Literal["cancelar", "repetir"], context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        filial = _tentar(lambda: service.filial_de(identificador))
        if not filial:
            raise HTTPException(status_code=404, detail="Exceção não encontrada.")
        exigir_filial(context, filial)
        try:
            feito = _tentar(lambda: getattr(service, acao)(identificador))
        except ExcecaoRepetida as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not feito:
            raise HTTPException(status_code=409, detail="Esta exceção já mudou de situação. Atualize a lista.")
        registrar(request, context, f"excecao_bees_{acao}", id=identificador)
        return {"ok": True}

    # -------------------------------------------------------------------- robô
    def exigir_robo(request: Request, x_promax_worker_token: str | None = Header(default=None, alias="x-promax-worker-token")) -> None:
        if not token_esperado:
            raise HTTPException(status_code=503, detail="Token do worker não configurado.")
        if not x_promax_worker_token or not compare_digest(x_promax_worker_token.encode(), token_esperado.encode()):
            record_security_event(request, channel="api", event_type="bees_worker_auth", decision="denied", reason="invalid_worker_token")
            raise HTTPException(status_code=401, detail="Worker não autorizado.")

    @router.post("/api/internal/bees/excecoes/proximas")
    def proximas(pedido: PedidoRobo, _robo: None = Depends(exigir_robo)) -> dict[str, Any]:
        return {"ok": True, "excecoes": _tentar(lambda: service.proximas(pedido.worker, pedido.centros, ligou=pedido.ligou))}

    @router.post("/api/internal/bees/excecoes/travar")
    def travar(pedido: RoboTravado, _robo: None = Depends(exigir_robo)) -> dict[str, Any]:
        _tentar(lambda: service.travar(pedido.worker, pedido.erro))
        return {"ok": True}

    @router.post("/api/internal/bees/excecoes/{identificador}/resultado")
    def resultado(identificador: int, dados: ResultadoRobo, _robo: None = Depends(exigir_robo)) -> dict[str, Any]:
        return {"ok": True, "gravado": _tentar(lambda: service.resultado(identificador, dados.worker, status=dados.status, mensagem=dados.mensagem))}

    return router


def _tentar(chamada: Callable[[], Any]) -> Any:
    try:
        return chamada()
    except MonitoramentoIndisponivel as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
