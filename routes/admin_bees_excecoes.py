from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time as hora_do_dia, timedelta
from secrets import compare_digest
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from bot_api.commercial_scope import normalize_numeric_code
from bot_api.services.bees_excecoes_gerencial import SITUACOES, excecoes_em_excel, resumir
from bot_api.services.bees_excecoes_service import DIAS_FIXOS, ExcecaoRepetida, conferir_datas
from bot_api.services.bees_rotas import FUSO_LOCAL
from bot_api.services.filial_labels import FILIAL_LABELS
from bot_api.services.monitoramento_service import MonitoramentoIndisponivel
from bot_api.services.panel_escopo import exigir_filial, exigir_permissao, filiais_liberadas, tem_permissao

PERMISSAO = "monitoramento_excecoes"
PERMISSAO_GERENCIAL = "monitoramento_excecoes_gerencial"
MAX_CLIENTES = 30
MAX_ACHADOS = 10
MAX_DIAS = 366
MAX_NA_TELA = 300


class ClienteDaExcecao(BaseModel):
    filial: str = Field(pattern=r"^\d{1,8}$")
    cliente: str = Field(pattern=r"^\d{1,20}$")


class NovaExcecao(BaseModel):
    clientes: list[ClienteDaExcecao] = Field(min_length=1, max_length=MAX_CLIENTES)
    tipo: Literal["inclusao", "exclusao", "fixo"] = "inclusao"
    data_entrega: date | None = None
    dias_fixos: list[Literal["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]] = Field(default_factory=list, max_length=7)
    prazo_data: date | None = None
    prazo_hora: hora_do_dia | None = None


class PedidoRobo(BaseModel):
    worker: str = Field(min_length=1, max_length=120)
    centros: list[str] = Field(default_factory=list, max_length=100)
    ligou: bool = False
    fixo: bool = False
    nota: str = Field(default="", max_length=600)


class ResultadoRobo(BaseModel):
    worker: str = Field(min_length=1, max_length=120)
    status: Literal["salva", "ja_existia", "recusada", "falhou", "conferir"]
    mensagem: str = Field(default="", max_length=600)
    protocolo: str = Field(default="", max_length=200)


class RoboTravado(BaseModel):
    worker: str = Field(min_length=1, max_length=120)
    erro: str = Field(default="", max_length=600)


def create_admin_bees_excecoes_router(
    *,
    service: Any,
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
        return context

    def quem_envia(context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        exigir_permissao(context, PERMISSAO, "Seu usuário não tem a permissão Datas no BEES.")
        return context

    def quem_acompanha(context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        exigir_permissao(context, PERMISSAO_GERENCIAL, "Seu usuário não tem a permissão Gerencial das datas.")
        return context

    def nome_de(context: dict[str, Any]) -> str:
        return str(context.get("display_name") or context.get("username") or "painel")

    def registrar(request: Request, context: dict[str, Any], acao: str, **dados: Any) -> None:
        if record_admin_panel_action:
            record_admin_panel_action(request=request, context=context, module="monitoramento", action=acao, metadata=dados)

    def alcanca(filial: str, conta: list[str]) -> bool:
        """Antes de o robô entrar pela primeira vez ninguém sabe o que a conta alcança: deixa ir para a fila."""
        return not conta or filial in conta

    @router.get("/api/admin/monitoramento/excecoes/clientes")
    def buscar_clientes(busca: str = Query(min_length=2, max_length=120), filial: str = Query(default="", max_length=40, description="Uma ou mais, separadas por vírgula"), context: dict[str, Any] = Depends(quem_envia)) -> dict[str, Any]:
        """O mesmo NB pode existir em mais de uma operação: volta um resultado para cada."""
        liberadas = filiais_liberadas(context)
        filiais = {exigir_filial(context, f) for f in filial.split(",") if f.strip()} or (set(FILIAL_LABELS) if liberadas is None else liberadas)
        if not filiais or len(busca.strip()) < 2:
            return {"ok": True, "clientes": []}
        conta = _tentar(service.robo)["filiais"]
        achados = _tentar(lambda: service.buscar_clientes(filiais, busca.strip(), limite=MAX_ACHADOS))
        return {"ok": True, "clientes": [{**{k: c[k] for k in ("filial", "cliente", "nome", "cidade")}, "operacao": FILIAL_LABELS.get(c["filial"], c["filial"]), "alcanca": alcanca(c["filial"], conta)} for c in achados]}

    @router.get("/api/admin/monitoramento/excecoes")
    def listar(context: dict[str, Any] = Depends(quem_envia)) -> dict[str, Any]:
        robo = _tentar(service.robo)
        return {
            "ok": True, "excecoes": _tentar(lambda: service.recentes(filiais_liberadas(context))), "max_clientes": MAX_CLIENTES,
            "robo": {"situacao": robo["situacao"], "erro": robo["erro"], "nota": robo["nota"], "operacoes": [FILIAL_LABELS.get(f, f) for f in robo["filiais"]]},
        }

    @router.post("/api/admin/monitoramento/excecoes", status_code=202)
    def criar(request: Request, nova: NovaExcecao, context: dict[str, Any] = Depends(quem_envia)) -> dict[str, Any]:
        pedidos = list(dict.fromkeys((exigir_filial(context, c.filial), normalize_numeric_code(c.cliente)) for c in nova.clientes))
        conta = _tentar(service.robo)["filiais"]
        fora = sorted({FILIAL_LABELS.get(f, f) for f, _ in pedidos if not alcanca(f, conta)})
        if fora:
            raise HTTPException(status_code=409, detail=f"A conta do BEES One usada pelo robô não tem acesso a {', '.join(fora)}. Nada foi enviado.")
        fixo = nova.tipo == "fixo"
        if fixo and not nova.dias_fixos:
            raise HTTPException(status_code=422, detail="Escolha pelo menos um dia da semana.")
        if not fixo and nova.data_entrega is None:
            raise HTTPException(status_code=422, detail="Informe a data da entrega.")
        entrega = None if fixo else nova.data_entrega
        try:
            prazo = None if entrega is None else conferir_datas(nova.tipo, entrega, nova.prazo_data, nova.prazo_hora, agora=agora())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        cadastro = _tentar(lambda: service.clientes(pedidos))
        faltam = [nb for filial, nb in pedidos if (filial, nb) not in cadastro]
        if faltam:
            raise HTTPException(status_code=422, detail=f"Não achei no cadastro: NB {', '.join(faltam)}. Nada foi enviado.")
        clientes = [cadastro[par] for par in pedidos]
        sem_documento = [c["cliente"] for c in clientes if not c["documento"]]
        if sem_documento:
            # O mesmo NB existe em mais de uma operação: sem o CPF/CNPJ o robô poderia lançar no cliente errado.
            raise HTTPException(status_code=422, detail=f"Sem CPF ou CNPJ no cadastro: NB {', '.join(sem_documento)}. Nada foi enviado.")
        try:
            criadas = _tentar(lambda: service.pedir(clientes, tipo=nova.tipo, data_entrega=entrega, prazo=prazo, por=nome_de(context), dias_fixos=nova.dias_fixos if fixo else ()))
        except ExcecaoRepetida as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        record_security_event(request, channel="api", event_type="admin_bees_excecao", decision="allowed", reason=f"filial={','.join(sorted({f for f, _ in pedidos}))};clientes={len(clientes)};tipo={nova.tipo};entrega={entrega or nova.dias_fixos}")
        registrar(request, context, "excecao_bees", clientes=[f"{filial}/{nb}" for filial, nb in pedidos], tipo=nova.tipo, data_entrega=entrega.isoformat() if entrega else "", dias_fixos=[DIAS_FIXOS[d] for d in nova.dias_fixos] if fixo else [], prazo=prazo.isoformat() if prazo else "")
        return {"ok": True, "excecoes": criadas}

    @router.post("/api/admin/monitoramento/excecoes/{identificador}/{acao}")
    def mudar(request: Request, identificador: int, acao: Literal["cancelar", "repetir"], context: dict[str, Any] = Depends(quem_envia)) -> dict[str, Any]:
        filial = _tentar(lambda: service.filial_de(identificador))
        if not filial:
            raise HTTPException(status_code=404, detail="Envio não encontrado.")
        exigir_filial(context, filial)
        try:
            feito = _tentar(lambda: getattr(service, acao)(identificador, nome_de(context)))
        except ExcecaoRepetida as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not feito:
            raise HTTPException(status_code=409, detail="Este envio já mudou de situação. Atualize a lista.")
        registrar(request, context, f"excecao_bees_{acao}", id=identificador)
        return {"ok": True}

    # --------------------------------------------------------------- gerencial
    def consulta_gerencial(
        desde: date | None = Query(default=None),
        ate: date | None = Query(default=None),
        filial: str = Query(default="", max_length=40, description="Uma ou mais, separadas por vírgula"),
        tipo: Literal["", "inclusao", "exclusao", "fixo"] = Query(default=""),
        situacao: str = Query(default="", max_length=20),
        por: str = Query(default="", max_length=160),
        busca: str = Query(default="", max_length=80),
        context: dict[str, Any] = Depends(quem_acompanha),
    ) -> dict[str, Any]:
        fim = ate or agora().astimezone(FUSO_LOCAL).date()
        inicio = desde or fim - timedelta(days=6)
        if inicio > fim:
            raise HTTPException(status_code=422, detail="A data inicial está depois da final.")
        if (fim - inicio).days >= MAX_DIAS:
            raise HTTPException(status_code=422, detail="Escolha um período de até um ano.")
        if situacao and situacao not in SITUACOES:
            raise HTTPException(status_code=422, detail="Situação inválida.")
        filiais = {exigir_filial(context, f) for f in filial.split(",") if f.strip()} or filiais_liberadas(context)
        itens = _tentar(lambda: service.do_periodo(filiais, desde=inicio, ate=fim, tipo=tipo, por=por, busca=busca))
        # A situação filtra só a auditoria e a planilha: os indicadores continuam mostrando o todo.
        return {"desde": inicio, "ate": fim, "todos": itens, "itens": [i for i in itens if not situacao or i["status"] in SITUACOES[situacao]]}

    @router.get("/api/admin/monitoramento/excecoes/gerencial")
    def gerencial(dados: dict[str, Any] = Depends(consulta_gerencial)) -> dict[str, Any]:
        itens = dados["itens"]
        return {"ok": True, "desde": dados["desde"], "ate": dados["ate"], "resumo": resumir(dados["todos"], desde=dados["desde"], ate=dados["ate"]), "total": len(itens), "excecoes": itens[:MAX_NA_TELA]}

    @router.get("/api/admin/monitoramento/excecoes/gerencial.xlsx")
    def gerencial_excel(dados: dict[str, Any] = Depends(consulta_gerencial)) -> Response:
        return Response(
            excecoes_em_excel(dados["itens"]), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="datas-bees-{dados["desde"]}-a-{dados["ate"]}.xlsx"', "Cache-Control": "no-store"},
        )

    @router.get("/api/admin/monitoramento/excecoes/{identificador}/historico")
    def historico(identificador: int, context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        if not (tem_permissao(context, PERMISSAO) or tem_permissao(context, PERMISSAO_GERENCIAL)):
            raise HTTPException(status_code=403, detail="Seu usuário não tem acesso às datas do BEES.")
        filial = _tentar(lambda: service.filial_de(identificador))
        if not filial:
            raise HTTPException(status_code=404, detail="Envio não encontrado.")
        exigir_filial(context, filial)
        return {"ok": True, "eventos": _tentar(lambda: service.historico(identificador))}

    # -------------------------------------------------------------------- robô
    def exigir_robo(request: Request, x_promax_worker_token: str | None = Header(default=None, alias="x-promax-worker-token")) -> None:
        if not token_esperado:
            raise HTTPException(status_code=503, detail="Token do worker não configurado.")
        if not x_promax_worker_token or not compare_digest(x_promax_worker_token.encode(), token_esperado.encode()):
            record_security_event(request, channel="api", event_type="bees_worker_auth", decision="denied", reason="invalid_worker_token")
            raise HTTPException(status_code=401, detail="Worker não autorizado.")

    @router.post("/api/internal/bees/excecoes/proximas")
    def proximas(pedido: PedidoRobo, _robo: None = Depends(exigir_robo)) -> dict[str, Any]:
        return {"ok": True, "excecoes": _tentar(lambda: service.proximas(pedido.worker, pedido.centros, ligou=pedido.ligou, nota=pedido.nota, fixo=pedido.fixo))}

    @router.post("/api/internal/bees/excecoes/travar")
    def travar(pedido: RoboTravado, _robo: None = Depends(exigir_robo)) -> dict[str, Any]:
        _tentar(lambda: service.travar(pedido.worker, pedido.erro))
        return {"ok": True}

    @router.post("/api/internal/bees/excecoes/{identificador}/resultado")
    def resultado(identificador: int, dados: ResultadoRobo, _robo: None = Depends(exigir_robo)) -> dict[str, Any]:
        return {"ok": True, "gravado": _tentar(lambda: service.resultado(identificador, dados.worker, status=dados.status, mensagem=dados.mensagem, protocolo=dados.protocolo))}

    return router


def _tentar(chamada: Callable[[], Any]) -> Any:
    try:
        return chamada()
    except MonitoramentoIndisponivel as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
