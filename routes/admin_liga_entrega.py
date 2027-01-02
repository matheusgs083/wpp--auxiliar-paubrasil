
from __future__ import annotations

from collections.abc import Callable
from datetime import date
import re
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from bot_api.services.panel_escopo import exigir_permissao
from bot_api.services.filial_labels import operacao, operacoes_da_liga
from bot_api.services.liga_entrega_escopo import SEM_OPERACAO, exigir_grupo_inteiro, exigir_operacao, exigir_pessoa, filiais_da_liga, filtrar_rankings, grupos_visiveis, operacao_liberada, recortar_cadastros, recortar_dashboard, recortar_devolucoes, recortar_indicadores, recortar_mapas_mensais, recortar_mapas_operacionais
from bot_api.services.liga_entrega_dashboard_snapshot_store import SnapshotIndisponivel
from bot_api.services.liga_entrega_dashboard_service import LigaEntregaDashboardService, equipe_da_liga, roster_funcoes, apply_liga_rules_to_dashboard, build_cobertura, build_operacao, invalidate_dashboard_cache, refresh_snapshot_from_sql, filial_code_for_liga, norm_code, norm_mapa, to_float, to_iso
from bot_api.services.liga_entrega_pdf_service import build_liga_entrega_dashboard_pdf
from bot_api.services.operational_indicators_service import OperationalIndicatorsService
from bot_api.services.monthly_map_cities_service import MonthlyMapCitiesService
from bot_api.services.liga_entrega_operational_maps_service import LigaEntregaOperationalMapsService
from bot_api.services.liga_entrega_operational_maps_pdf_service import build_liga_entrega_operational_maps_pdf
from bot_api.services.devolucoes_operacionais_service import build_devolucoes_operacionais_dashboard, list_dsetores_catalog
from bot_api.services.devolucoes_justificativas_service import devolucao_id, JustificativaConflict
from bot_api.services.jornada_mapas_indicadores_service import ROTINAS_DA_JORNADA, JornadaMapasIndicadoresService, limpar_cache_jornada
from bot_api.services.entrega_pallets_service import EntregaPalletsService
from bot_api.services.jornada_mapas_justificativas_service import jornada_mapa_id, JornadaMapaJustificativaConflict


LIGA_ENTREGA_REPORTS = (
    {"routine": "030805_LIGA", "code": "03.08.05", "label": "Rotas do dia", "kind": "Diario"},
    {"routine": "030224_RESUMO_LIGA", "code": "03.02.24", "label": "Devolucoes - resumo", "kind": "Mensal"},
    {"routine": "031120_BOT", "code": "03.11.20", "label": "Portaria", "kind": "Mensal"},
    {"routine": "030224_MOTORISTA_LIGA", "code": "03.02.24", "label": "Devolucoes por motorista", "kind": "Mensal"},
    {"routine": "030224_AJUDANTE_LIGA", "code": "03.02.24", "label": "Devolucoes por ajudante", "kind": "Mensal"},
    {"routine": "030237", "code": "03.02.37", "label": "Entregas", "kind": "Mensal"},
    {"routine": "03114902_BOT", "code": "03.11.49.02", "label": "Cidades por mapa", "kind": "Mensal"},
    {"routine": "03114902_MENSAL_LIGA", "code": "03.11.49.02", "label": "Cidades por mapa · mensal", "kind": "Mensal"},
    {"routine": "031129_LIGA", "code": "03.11.29", "label": "Equipe do dia por mapa", "kind": "Mensal"},
    {"routine": "1706_BI_INDICADORES", "code": "17.06", "label": "Indicadores BI", "kind": "Mensal"},
    {"routine": "PONTOMAIS_ESPELHO", "code": "PONTO", "label": "Espelho de ponto", "kind": "Mensal"},
    {"routine": "CHECKLIST_FROTA", "code": "XLSX", "label": "Checklist Frota", "kind": "Mensal"},
)


class LigaEntregaExpurgoRequest(BaseModel):
    tipo: str = Field(..., description="devolucao, km, tml ou dispersao")
    escopo: str = Field(default="individual", description="individual, equipe ou dia (todas as devolucoes da filial na data)")
    competencia: str = Field(..., description="AAAA-MM")
    filial: str = ""
    data: str = ""
    mapa: str = ""
    cliente: str = ""
    motivo: str = ""
    observacao: str = ""
    active: bool = True


class LigaEntregaStatusRequest(BaseModel):
    competencia: str = Field(..., description="AAAA-MM")
    status: str = Field(..., description="ativo, ferias, afastado, fora_liga ou desligado")


class LigaEntregaRosterRequest(BaseModel):
    competencia: str = Field(..., description="AAAA-MM")
    cod: str = Field(..., description="Código do colaborador")
    nome: str = Field(..., description="Nome do colaborador")
    filial: str = ""
    funcao: str = Field(..., description="MOTORISTA ou AJUDANTE")


class LigaEntregaRouteTeamRequest(BaseModel):
    competencia: str = Field(..., description="AAAA-MM")
    data: str = Field(..., description="AAAA-MM-DD")
    filial: str = ""
    mapa: str = Field(..., description="Mapa da rota")
    motorista: str = Field(..., description="Codigo do motorista")
    ajudantes: list[str] = Field(default_factory=list, description="Ate dois codigos de ajudante")


class LigaEntregaRulesRequest(BaseModel):
    competencia: str = Field(..., description="AAAA-MM")
    operation: str = Field(..., description="Operação da dRevendas (PATOS, SUME, SOUSA...)")
    rules: dict[str, Any]


class LigaEntregaRemuneracaoRequest(BaseModel):
    competencia: str = Field(..., description="AAAA-MM")
    operacao: str = Field(default="", description="Operação dona dos valores")
    remuneracao: dict[str, Any]
    pessoas: dict[str, Any] | None = None


class LigaEntregaPremiosRequest(BaseModel):
    competencia: str = Field(..., description="AAAA-MM")
    motoristas: list[float | Literal["BRINDE"]] = Field(default_factory=list, max_length=100, description="Prêmio de cada lugar, a partir do 1º")
    ajudantes: list[float | Literal["BRINDE"]] = Field(default_factory=list, max_length=100)


class LigaEntregaOperationalMapsPdfRequest(BaseModel):
    competencia: str = Field(default="", max_length=7)
    maps: list[dict[str, Any]] = Field(default_factory=list, max_length=1500)


class DevolucoesCadastrosRequest(BaseModel):
    setores: list[dict[str, Any]] = Field(default_factory=list, max_length=1000)
    gerentes: list[dict[str, Any]] = Field(default_factory=list, max_length=1000)


class EntregaFrotaRequest(BaseModel):
    caminhoes: list[dict[str, Any]] = Field(default_factory=list, max_length=500)
    metas: list[dict[str, Any]] = Field(default_factory=list, max_length=50)


class DevolucaoJustificativaRequest(BaseModel):
    competencia: str = Field(pattern=r'^\d{4}-(0[1-9]|1[0-2])$')
    texto: str = Field(min_length=1, max_length=5000)
    version: str = Field(default='', max_length=64)
    plano_acao: str | None = Field(default=None, max_length=5000)


class JornadaMapaJustificativaRequest(BaseModel):
    competencia: str = Field(pattern=r'^\d{4}-(0[1-9]|1[0-2])$')
    texto: str = Field(min_length=1, max_length=5000)
    version: str = Field(default='', max_length=64)
    tipo: Literal['jornada', 'ocupacao'] = 'jornada'


def create_admin_liga_entrega_router(
    *,
    require_admin_panel_auth: Callable[..., dict[str, Any]],
    require_admin_panel_feature: Callable[[dict[str, Any] | None, str], None],
    liga_entrega_expurgo_service: Any,
    liga_entrega_status_service: Any | None = None,
    liga_entrega_rules_service: Any | None = None,
    devolucoes_cadastros_service: Any | None = None,
    devolucoes_justificativas_service: Any | None = None,
    jornada_mapas_justificativas_service: Any | None = None,
    entrega_frota_service: Any | None = None,
    dsetores_import_service: Any | None = None,
    drevendas_import_service: Any | None = None,
    dclientes_query_service: Any | None = None,
    dprodutos_import_service: Any | None = None,
    liga_entrega_report_store: Any | None = None,
    liga_entrega_snapshot_store: Any | None = None,
    liga_entrega_raw_sql_import_service: Any | None = None,
    liga_entrega_route_team_service: Any | None = None,
    record_security_event: Callable[..., None],
    record_admin_panel_action: Callable[..., None] | None = None,
) -> APIRouter:
    router = APIRouter()
    # Uma instância por processo: guarda em cache os pallets da última 03.02.37.
    entrega_pallets_service = EntregaPalletsService(
        report_store=liga_entrega_report_store,
        dprodutos_import_service=dprodutos_import_service,
    )

    def require_liga_context(
        *,
        request: Request,
        authorization: str | None,
        x_api_token: str | None,
        x_admin_token: str | None,
    ) -> dict[str, Any]:
        context = require_admin_panel_auth(
            request=request,
            authorization=authorization,
            x_api_token=x_api_token,
            x_admin_token=x_admin_token,
        )
        # Liga Entrega é um bloco próprio: não deve exigir acesso amplo aos
        # uploads/histórico de Relatórios para o usuário operacional.
        require_admin_panel_feature(context, "entrega")
        return context

    def require_liga_regras(**credenciais: Any) -> dict[str, Any]:
        """Regras e remuneração da Liga: permissão própria, além da Entrega."""
        context = require_liga_context(**credenciais)
        exigir_permissao(context, "liga_regras", "Seu usuário não tem a permissão Regras e remuneração da Liga.")
        return context

    def actor_from_context(context: dict[str, Any] | None) -> str:
        if not context:
            return ""
        if context.get("is_admin"):
            return "admin"
        mode = str(context.get("mode") or "").strip()
        user_id = str(context.get("user_id") or context.get("phone") or "").strip()
        return f"{mode}:{user_id}" if user_id else mode

    def record_panel_action(
        request: Request,
        context: dict[str, Any] | None,
        *,
        action: str,
        target_type: str = "expurgo",
        target_id: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> None:
        if record_admin_panel_action is None:
            return
        record_admin_panel_action(
            request=request,
            context=context,
            module="liga_entrega",
            action=action,
            target_type=target_type,
            target_id=target_id,
            metadata=metadata or {},
        )

    def apply_current_rules(payload: dict[str, Any]) -> dict[str, Any]:
        competencia = str((payload or {}).get("competencia") or "").strip()
        rules = liga_entrega_rules_service.all_rules(competencia=competencia) if liga_entrega_rules_service is not None and re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", competencia) else None
        return apply_liga_rules_to_dashboard(payload, rules)

    def recorte(payload: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        """O dashboard só com as operações de quem está vendo, e os totais por grupo."""
        liberadas = filiais_da_liga(context)
        novo = recortar_dashboard(payload, liberadas=liberadas, resumir=lambda rotas, devols: build_operacao(rotas, devols, [], []), cobertura=build_cobertura)
        competencia = str(novo.get("competencia") or "")
        if liga_entrega_rules_service is not None and re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", competencia):
            novo["premios"] = {grupo: liga_entrega_rules_service.premios_for(grupo, competencia=competencia) for grupo in grupos_visiveis(operacoes_da_liga(), liberadas)}
            novo["regras_origem"] = {op: mes for op, mes in liga_entrega_rules_service.origem_das_regras(competencia=competencia).items() if operacao_liberada(op, liberadas)}
        return novo

    def exigir_colaborador(cod: str, competencia: str, liberadas: set[str] | None) -> None:
        if liberadas is None:
            return
        codigo = norm_code(cod)
        operacoes = [equipe[codigo][1] for equipe in equipe_da_liga(competencia, liga_entrega_status_service) if codigo in equipe]
        exigir_pessoa(codigo, operacoes, liberadas)

    def regras_visiveis(competencia: str, liberadas: set[str] | None) -> dict[str, Any]:
        return {op: regra for op, regra in liga_entrega_rules_service.all_rules(competencia=competencia).items() if operacao_liberada(op, liberadas)}

    def devolucoes_source(competencia: str | None, period: str) -> dict[str, Any]:
        if liga_entrega_snapshot_store is None:
            raise HTTPException(status_code=503, detail="Dados operacionais de devoluções indisponíveis.")
        selected = str(competencia or "").strip()
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", selected):
            selected = date.today().strftime("%Y-%m")
        try:
            latest = liga_entrega_snapshot_store.get_latest(competencia=selected, period=period)
        except SnapshotIndisponivel as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        if latest is None or not isinstance(latest[1], dict):
            raise HTTPException(status_code=404, detail="Não há devoluções importadas para a competência selecionada.")
        payload = latest[1]
        # Corrige snapshots já materializados antes do enriquecimento por
        # dClientes. Sem isso, a aba de devoluções só enxerga ``gv`` vazio e
        # agrupa todos os registros como "Sem informação".
        missing_gv = any(
            isinstance(item, dict)
            and str(item.get("cliente_cod") or "").strip().lstrip("0")
            and not str(item.get("gv") or "").strip()
            for item in payload.get("devolucoes_auxiliares") or []
        )
        if missing_gv and dclientes_query_service is not None:
            refresh_snapshot_from_sql(
                liga_entrega_snapshot_store,
                liga_entrega_expurgo_service,
                selected,
                status_service=liga_entrega_status_service,
                route_team_service=liga_entrega_route_team_service,
                dclientes_query_service=dclientes_query_service,
            )
            try:
                refreshed = liga_entrega_snapshot_store.get_latest(competencia=selected, period=period)
            except SnapshotIndisponivel:
                refreshed = None  # segue com o que já foi lido
            if refreshed is not None and isinstance(refreshed[1], dict):
                payload = refreshed[1]
        return payload

    def jornada_service() -> JornadaMapasIndicadoresService:
        return JornadaMapasIndicadoresService(
            raw_sql_import_service=liga_entrega_raw_sql_import_service,
            justificativas_service=jornada_mapas_justificativas_service,
            pallets_service=entrega_pallets_service,
            frota_service=entrega_frota_service,
            dclientes_query_service=dclientes_query_service,
        )

    def jornada_mapas_source(competencia: str | None, liberadas: set[str] | None) -> dict[str, Any]:
        selected = str(competencia or "").strip()
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", selected):
            selected = date.today().strftime("%Y-%m")
        return jornada_service().build_dashboard(competencia=selected, visivel=lambda filial: operacao_liberada(filial, liberadas))

    def aquecer_jornada(manifests: dict[str, list[dict[str, Any]]]) -> None:
        """Chegou relatório novo: refaz a tabela do mês dele agora, e não quando alguém abrir."""
        meses = set()
        for rotina in ROTINAS_DA_JORNADA:
            for manifest in manifests.get(rotina) or []:
                metadata = manifest.get("metadata") or {}
                meses.add(str(metadata.get("operational_competencia") or metadata.get("competencia") or manifest.get("reference_date") or "")[:7])
        for mes in sorted((mes for mes in meses if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", mes)), reverse=True)[:2]:
            jornada_service().aquecer(mes)

    if hasattr(liga_entrega_raw_sql_import_service, "ao_importar"):
        liga_entrega_raw_sql_import_service.ao_importar(aquecer_jornada)

    @router.get("/api/admin/liga-entrega/indicadores/jornada-mapas")
    def api_admin_liga_entrega_indicadores_jornada_mapas(
        request: Request,
        competencia: str | None = Query(default=None),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> Response:
        liberadas = filiais_da_liga(require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token))
        result = jornada_mapas_source(competencia, liberadas)
        if liberadas is not None and not liberadas:
            result["warnings"] = [SEM_OPERACAO]
        record_security_event(request, channel="api", event_type="admin_liga_indicadores_jornada", decision="allowed", reason=f"mapas={result['summary']['mapas']}")
        # "vehicles" repete as mesmas linhas de "rows"; a tela filtra. Já são tipos
        # simples, então o JSON sai direto, sem a conversão campo a campo do FastAPI.
        result.pop("vehicles", None)
        return JSONResponse(result)

    @router.get("/api/admin/liga-entrega/acompanhamento")
    def api_admin_liga_entrega_acompanhamento(
        request: Request,
        colaborador: str = Query(default=""),
        competencia: str | None = Query(default=None),
        filial: str = Query(default=""),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        """Mapas de um colaborador (motorista ou ajudante) na competência.

        Só responde a uma busca: sem código ou nome não lista ninguém.
        """
        context = require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        from bot_api.services.entrega_acompanhamento_service import consultar
        from bot_api.services.liga_entrega_dashboard_service import equipe_da_liga

        dashboard = jornada_mapas_source(competencia, filiais_da_liga(context))
        motoristas, ajudantes = equipe_da_liga()
        try:
            result = consultar(dashboard, busca=colaborador, motoristas=motoristas, ajudantes=ajudantes, filial=filial)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        record_security_event(request, channel="api", event_type="admin_liga_acompanhamento", decision="allowed", reason=f"encontrados={result['total_encontrados']}")
        return result

    @router.put("/api/admin/liga-entrega/indicadores/jornada-mapas/{key}/justificativa")
    def save_jornada_mapa_justificativa(
        key: str,
        payload: JornadaMapaJustificativaRequest,
        request: Request,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        if jornada_mapas_justificativas_service is None:
            raise HTTPException(status_code=503, detail="Justificativas de jornada indisponíveis.")
        previous = jornada_mapas_justificativas_service.get(key)
        if previous:
            row = previous["mapa"]
        else:
            rows = jornada_mapas_source(payload.competencia, filiais_da_liga(context)).get("rows") or []
            row = next((item for item in rows if isinstance(item, dict) and jornada_mapa_id(item, payload.tipo) == key), None)
        if row is None:
            raise HTTPException(status_code=404, detail="Mapa não encontrado na competência selecionada. Atualize os indicadores.")
        exigir_operacao(row.get("filial"), filiais_da_liga(context))
        try:
            item = jornada_mapas_justificativas_service.save(row, payload.texto, actor=actor_from_context(context), version=payload.version, tipo=previous.get("tipo", "jornada") if previous else payload.tipo)
        except JornadaMapaJustificativaConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        record_panel_action(request, context, action="salvar_justificativa_jornada", target_type="justificativa_jornada", target_id=key)
        return {"ok": True, "item": item}

    @router.get("/api/admin/liga-entrega/devolucoes")
    def api_admin_devolucoes_operacionais(
        request: Request,
        competencia: str | None = Query(default=None),
        period: str = Query(default="atual", pattern="^(atual|fechado)$"),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        liberadas = filiais_da_liga(require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token))
        cadastros = devolucoes_cadastros_service.list() if devolucoes_cadastros_service is not None else {"setores": [], "gerentes": []}
        cadastros["operacoes"] = list_dsetores_catalog(dsetores_import_service, drevendas_import_service).get("operacoes", [])
        result = recortar_devolucoes(build_devolucoes_operacionais_dashboard(devolucoes_source(competencia, period), cadastros), liberadas)
        if devolucoes_justificativas_service is not None:
            devolucoes_justificativas_service.annotate(result['rows'])
        record_security_event(request, channel="api", event_type="admin_devolucoes_operacionais", decision="allowed", reason=f"linhas={len(result['rows'])}")
        return result

    @router.get('/api/admin/liga-entrega/devolucoes/justificativas')
    def list_devolucoes_justificativas(
        request: Request, q: str = Query(default='', max_length=200),
        filial: str = Query(default='', max_length=60),
        inicio: date | None = Query(default=None), fim: date | None = Query(default=None),
        status: str = Query(default='', pattern='^(|pendente|justificada)$'),
        plano: str = Query(default='', pattern='^(|com|sem)$'),
        authorization: str | None = Header(default=None), x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        liberadas = filiais_da_liga(require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token))
        if devolucoes_justificativas_service is None:
            raise HTTPException(status_code=503, detail='Justificativas indisponíveis.')
        if inicio and fim and inicio > fim:
            raise HTTPException(status_code=400, detail='A data inicial deve ser anterior ou igual à final.')
        return {'ok': True, **devolucoes_justificativas_service.list(q=q, filial=filial, inicio=inicio.isoformat() if inicio else '', fim=fim.isoformat() if fim else '', status=status, plano=plano, visivel=lambda filial: operacao_liberada(filial, liberadas))}

    @router.put('/api/admin/liga-entrega/devolucoes/justificativas/{key}')
    def save_devolucao_justificativa(
        key: str, payload: DevolucaoJustificativaRequest, request: Request,
        authorization: str | None = Header(default=None), x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        if devolucoes_justificativas_service is None:
            raise HTTPException(status_code=503, detail='Justificativas indisponíveis.')
        # Registros já justificados seguem consultáveis mesmo após reimportação.
        previous = devolucoes_justificativas_service.get(key)
        if previous:
            row = previous['devolucao']
        else:
            source = devolucoes_source(payload.competencia, 'atual')
            candidates = source.get('devolucoes_auxiliares') or source.get('devolucoes') or []
            row = next((r for r in candidates if isinstance(r, dict) and devolucao_id(r) == key), None)
        if row is None:
            raise HTTPException(status_code=404, detail='Devolução não encontrada. Atualize os registros.')
        exigir_operacao(row.get('filial'), filiais_da_liga(context))
        try:
            item = devolucoes_justificativas_service.save(row, payload.texto, actor=actor_from_context(context), version=payload.version, action_plan=payload.plano_acao)
        except JustificativaConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        record_panel_action(request, context, action='salvar_justificativa_devolucao', target_type='justificativa_devolucao', target_id=key)
        return {'ok': True, 'item': item}

    @router.get("/api/admin/liga-entrega/devolucoes/cadastros")
    def api_admin_devolucoes_cadastros(
        request: Request,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        liberadas = filiais_da_liga(require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token))
        if devolucoes_cadastros_service is None:
            raise HTTPException(status_code=503, detail="Cadastro de setores e gerentes indisponível.")
        return {"ok": True, **recortar_cadastros(devolucoes_cadastros_service.list(), liberadas), "catalogo": recortar_cadastros(list_dsetores_catalog(dsetores_import_service, drevendas_import_service), liberadas)}

    @router.put("/api/admin/liga-entrega/devolucoes/cadastros")
    def api_admin_devolucoes_cadastros_update(
        request: Request,
        payload: DevolucoesCadastrosRequest,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        if devolucoes_cadastros_service is None:
            raise HTTPException(status_code=503, detail="Cadastro de setores e gerentes indisponível.")
        try:
            liberadas = filiais_da_liga(context)
            result = recortar_cadastros(devolucoes_cadastros_service.replace(payload.model_dump(), actor=actor_from_context(context), liberadas=liberadas), liberadas)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        record_panel_action(request, context, action="salvar_cadastros_devolucoes", target_type="cadastro_devolucoes", target_id="setores-gerentes", metadata={"setores": len(result["setores"]), "gerentes": len(result["gerentes"])})
        return {"ok": True, **result}

    def entrega_operacoes(liberadas: set[str] | None) -> list[str]:
        catalog = list_dsetores_catalog(dsetores_import_service, drevendas_import_service).get("operacoes", [])
        names = [str(item.get("nome") or "").strip().upper() for item in catalog if isinstance(item, dict)]
        return [name for name in ([name for name in dict.fromkeys(names) if name] or operacoes_da_liga()) if operacao_liberada(name, liberadas)]

    @router.get("/api/admin/liga-entrega/frota")
    def api_admin_entrega_frota(
        request: Request,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        liberadas = filiais_da_liga(require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token))
        if entrega_frota_service is None:
            raise HTTPException(status_code=503, detail="Cadastro de caminhões indisponível.")
        return {"ok": True, **recortar_cadastros(entrega_frota_service.list(), liberadas), "operacoes": entrega_operacoes(liberadas)}

    @router.put("/api/admin/liga-entrega/frota")
    def api_admin_entrega_frota_update(
        request: Request,
        payload: EntregaFrotaRequest,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        if entrega_frota_service is None:
            raise HTTPException(status_code=503, detail="Cadastro de caminhões indisponível.")
        try:
            liberadas = filiais_da_liga(context)
            result = recortar_cadastros(entrega_frota_service.replace(payload.model_dump(), actor=actor_from_context(context), liberadas=liberadas), liberadas)
            # Capacidade e meta entram na ocupação da jornada, que fica em cache.
            limpar_cache_jornada()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        record_panel_action(request, context, action="salvar_frota_entrega", target_type="cadastro_frota", target_id="caminhoes-metas", metadata={"caminhoes": len(result["caminhoes"]), "metas": len(result["metas"])})
        return {"ok": True, **result, "operacoes": entrega_operacoes(liberadas)}

    @router.get("/api/admin/liga-entrega/regras")
    def api_admin_liga_entrega_rules(
        request: Request,
        competencia: str = Query(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        if liga_entrega_rules_service is None:
            raise HTTPException(status_code=503, detail="Regras da Liga indisponíveis.")
        return {"ok": True, "competencia": competencia, "operations": regras_visiveis(competencia, filiais_da_liga(context))}

    @router.put("/api/admin/liga-entrega/regras/{operation}")
    def api_admin_liga_entrega_rules_update(
        request: Request,
        operation: str,
        payload: LigaEntregaRulesRequest,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_liga_regras(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        if liga_entrega_rules_service is None:
            raise HTTPException(status_code=503, detail="Regras da Liga indisponíveis.")
        if str(payload.operation or "").strip().upper() != str(operation or "").strip().upper():
            raise HTTPException(status_code=400, detail="A operação da URL deve ser igual à operação informada.")
        liberadas = filiais_da_liga(context)
        exigir_operacao(operation, liberadas)
        try:
            item = liga_entrega_rules_service.set_rules(competencia=payload.competencia, operation=operation, payload=payload.rules, actor=actor_from_context(context))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        invalidate_dashboard_cache("")
        record_panel_action(request, context, action="salvar_regras", target_id=f"{item.get('competencia', '')}:{item.get('operation', '')}", metadata=item.get("rules") or {})
        return {"ok": True, **item, "operations": regras_visiveis(str(item.get("competencia") or ""), liberadas)}

    @router.put("/api/admin/liga-entrega/premios/{grupo}")
    def api_admin_liga_entrega_premios_update(
        request: Request, grupo: str, payload: LigaEntregaPremiosRequest,
        authorization: str | None = Header(default=None), x_api_token: str | None = Header(default=None), x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_liga_regras(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        if liga_entrega_rules_service is None:
            raise HTTPException(status_code=503, detail="Prêmios da Liga indisponíveis.")
        exigir_grupo_inteiro(grupo, operacoes_da_liga(), filiais_da_liga(context))
        try:
            tabela = liga_entrega_rules_service.set_premios(grupo, competencia=payload.competencia, motoristas=payload.motoristas, ajudantes=payload.ajudantes, actor=actor_from_context(context))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        record_panel_action(request, context, action="salvar_premios", target_type="premios", target_id=f"{payload.competencia}:{grupo}", metadata=tabela)
        return {"ok": True, "grupo": grupo, "premios": tabela}

    @router.get("/api/admin/liga-entrega/remuneracao")
    def api_admin_liga_entrega_remuneracao(
        request: Request, competencia: str = Query(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
        authorization: str | None = Header(default=None), x_api_token: str | None = Header(default=None), x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_liga_regras(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        if liga_entrega_rules_service is None:
            raise HTTPException(status_code=503, detail="Configuração de remuneração indisponível.")
        dashboard = LigaEntregaDashboardService(
            report_store=liga_entrega_report_store, expurgo_service=liga_entrega_expurgo_service,
            status_service=liga_entrega_status_service, dclientes_query_service=dclientes_query_service,
            dprodutos_import_service=dprodutos_import_service, snapshot_store=liga_entrega_snapshot_store,
            raw_sql_import_service=liga_entrega_raw_sql_import_service, route_team_service=liga_entrega_route_team_service,
            allow_source_files=liga_entrega_snapshot_store is None and liga_entrega_raw_sql_import_service is None,
        ).build_dashboard(competencia=competencia, period="atual")
        dashboard = recorte(apply_current_rules(dashboard), context)
        config = liga_entrega_rules_service.remuneracao_for(competencia=competencia)
        configuracoes = {op: liga_entrega_rules_service.remuneracao_for(competencia=competencia, operation=op) for op in dashboard.get("regras_operacao", {})}
        pessoas = liga_entrega_rules_service.remuneracao_pessoas_for(competencia=competencia)
        auditoria = liga_entrega_rules_service.remuneracao_audit_for(competencia=competencia)
        rows = []
        for role, label in (("motoristas", "motorista"), ("ajudantes", "ajudante")):
            for item in dashboard.get("rankings", {}).get(role, []):
                codigo = str(item.get("cod") or "")
                cadastro = pessoas.get(codigo, {})
                nivel = int(cadastro.get("nivel") or 1)
                extra_nivel = int(cadastro.get("funcao_extra_nivel") or 0) if label == "ajudante" else 0
                regras = dashboard.get("regras_operacao", {}).get(str(item.get("filial") or "").upper(), {}).get("metas", {})
                min_rotas = int(regras.get("min_rotas", 3) or 0)
                min_clientes = int(regras.get("min_clientes", 30) or 0)
                rotas = int(item.get("rotas_validas") if item.get("rotas_validas") is not None else item.get("rotas") or 0)
                clientes = int(item.get("entregas") or 0)
                elegivel = bool(item.get("status") == "ativo" and rotas >= min_rotas and clientes >= min_clientes)
                devolucao_ok = bool(elegivel and item.get("pdev") is not None and float(item.get("pdev") or 0) <= float(regras.get("devol", 1.4)))
                dispersao_ok = bool(elegivel and item.get("km_desv") is not None and float(item.get("km_desv") or 0) <= float(regras.get("km", 10.0)))
                metas_batidas = int(devolucao_ok) + int(dispersao_ok)
                valores = configuracoes.get(operacao(item.get("filial"))) or config
                premio_meta = float(valores[label][f"nivel_{nivel}"])
                premio = round(metas_batidas * premio_meta, 2)
                adicional = round(float(valores["funcao_extra"].get(f"nivel_{extra_nivel}", 0.0)) if extra_nivel else 0.0, 2)
                rows.append({"codigo": codigo, "nome": item.get("nome"), "filial": item.get("filial"), "funcao": label, "nivel": nivel, "funcao_extra_nivel": extra_nivel, "rotas": rotas, "clientes": clientes, "devolucao_pct": item.get("pdev"), "dispersao_pct": item.get("km_desv"), "expurgos": item.get("expurgos") or {}, "elegivel": elegivel, "meta_devolucao": devolucao_ok, "meta_dispersao": dispersao_ok, "metas_batidas": metas_batidas, "premio_meta": premio_meta, "premio": premio, "adicional": adicional, "valor": round(premio + adicional, 2), "regras": {"min_rotas": min_rotas, "min_clientes": min_clientes, "devolucao": float(regras.get("devol", 1.4)), "dispersao": float(regras.get("km", 10.0))}})
        return {"ok": True, "competencia": competencia, "configuracao": config, "configuracoes": configuracoes, "origens": {op: liga_entrega_rules_service.origem_da_remuneracao(competencia=competencia, operation=op) for op in configuracoes}, "pessoas": {row["codigo"]: pessoas[row["codigo"]] for row in rows if row["codigo"] in pessoas} if filiais_da_liga(context) is not None else pessoas, "auditoria": auditoria, "regras_operacao": dashboard.get("regras_operacao", {}), "itens": rows, "total": round(sum(float(row["valor"]) for row in rows), 2)}

    @router.put("/api/admin/liga-entrega/remuneracao")
    def api_admin_liga_entrega_remuneracao_update(
        request: Request, payload: LigaEntregaRemuneracaoRequest,
        authorization: str | None = Header(default=None), x_api_token: str | None = Header(default=None), x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_liga_regras(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        if liga_entrega_rules_service is None:
            raise HTTPException(status_code=503, detail="Configuração de remuneração indisponível.")
        liberadas = filiais_da_liga(context)
        exigir_operacao(payload.operacao, liberadas)
        for codigo in payload.pessoas or {}:
            exigir_colaborador(codigo, payload.competencia, liberadas)
        try:
            item = liga_entrega_rules_service.set_remuneracao(competencia=payload.competencia, payload=payload.remuneracao, pessoas=payload.pessoas, actor=actor_from_context(context), operation=payload.operacao)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        record_panel_action(request, context, action="salvar_configuracao_remuneracao", target_type="remuneracao", target_id=":".join(filter(None, (payload.competencia, payload.operacao))), metadata=item["remuneracao"])
        return {"ok": True, **item, "pessoas": {codigo: item["pessoas"][codigo] for codigo in payload.pessoas or {} if codigo in item["pessoas"]}}

    @router.get("/api/admin/liga-entrega/relatorios")
    def api_admin_liga_entrega_relatorios(
        request: Request,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        require_liga_context(
            request=request,
            authorization=authorization,
            x_api_token=x_api_token,
            x_admin_token=x_admin_token,
        )
        items: list[dict[str, Any]] = []
        loaded = 0
        for spec in LIGA_ENTREGA_REPORTS:
            manifest = None
            if liga_entrega_report_store is not None:
                try:
                    manifest = liga_entrega_report_store.latest_manifest(str(spec["routine"]))
                except ValueError:
                    manifest = None
            if manifest:
                loaded += 1
            items.append(
                {
                    **spec,
                    "loaded": bool(manifest),
                    "manifest": manifest,
                }
            )
        loaded_items = [item for item in items if item.get("loaded")]
        latest_stored_at = max(
            (str((item.get("manifest") or {}).get("stored_at") or "") for item in loaded_items),
            default="",
        )
        latest_reference_date = max(
            (str((item.get("manifest") or {}).get("reference_date") or "") for item in loaded_items),
            default="",
        )
        total_files = sum(
            int((item.get("manifest") or {}).get("file_count") or 0)
            for item in loaded_items
        )
        result = {
            "ok": True,
            "items": items,
            "summary": {
                "total": len(items),
                "loaded": loaded,
                "missing": len(items) - loaded,
                "ready": loaded == len(items),
                "total_files": total_files,
                "latest_reference_date": latest_reference_date,
                "latest_stored_at": latest_stored_at,
            },
        }
        record_security_event(
            request,
            channel="api",
            event_type="admin_liga_relatorios_list",
            decision="allowed",
            reason=f"loaded={loaded}",
        )
        return result

    @router.get("/api/admin/liga-entrega/dashboard")
    def api_admin_liga_entrega_dashboard(
        request: Request,
        competencia: str | None = Query(default=None),
        period: str = Query(default="atual", pattern="^(atual|fechado)$"),
        bootstrap: bool = Query(default=False),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_liga_context(
            request=request,
            authorization=authorization,
            x_api_token=x_api_token,
            x_admin_token=x_admin_token,
        )
        if liga_entrega_report_store is None:
            raise HTTPException(status_code=503, detail="Armazenamento da Liga Entrega indisponivel.")
        try:
            result = LigaEntregaDashboardService(
                report_store=liga_entrega_report_store,
                expurgo_service=liga_entrega_expurgo_service,
                status_service=liga_entrega_status_service,
                dclientes_query_service=dclientes_query_service,
                dprodutos_import_service=dprodutos_import_service,
                snapshot_store=liga_entrega_snapshot_store,
                raw_sql_import_service=liga_entrega_raw_sql_import_service,
                route_team_service=liga_entrega_route_team_service,
                # Compatibilidade apenas para testes/instalações sem o banco
                # configurado; em produção ambos os serviços estão presentes
                # e o painel permanece SQL-only.
                allow_source_files=bootstrap or (liga_entrega_snapshot_store is None and liga_entrega_raw_sql_import_service is None),
            ).build_dashboard(competencia=competencia, period=period)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        result = recorte(apply_current_rules(result), context)
        summary = result.get("summary") if isinstance(result.get("summary"), dict) else {}
        record_security_event(
            request,
            channel="api",
            event_type="admin_liga_dashboard",
            decision="allowed",
            reason=f"rotas={summary.get('rotas', 0)}",
        )
        return result

    @router.get("/api/admin/liga-entrega/rotas/detalhe")
    def api_admin_liga_entrega_rota_detalhe(
        request: Request,
        competencia: str = Query(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
        data: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
        filial: str = Query(...),
        mapa: str = Query(...),
        motorista: str = Query(default=""),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        """Detalha um mapa sem transportar a 03.02.37 inteira no dashboard."""
        exigir_operacao(filial, filiais_da_liga(require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)))
        if liga_entrega_raw_sql_import_service is None:
            raise HTTPException(status_code=503, detail="Fonte SQL da 03.02.37 indisponível.")

        def valor(row: dict[str, Any], *names: str) -> str:
            wanted = {re.sub(r"[^a-z0-9]", "", str(name).lower()) for name in names}
            for key, item in row.items():
                if re.sub(r"[^a-z0-9]", "", str(key).lower()) in wanted:
                    return str(item or "").strip()
            return ""

        filial_key = filial_code_for_liga(filial)
        mapa_key = norm_mapa(mapa)
        try:
            rows = liga_entrega_raw_sql_import_service.fetch_030237_route_rows(competencia=competencia, filial=filial_key, mapa=mapa_key)
        except TypeError:
            rows = liga_entrega_raw_sql_import_service.fetch_rows(routine="030237", competencia=competencia, period="atual")
        pedidos: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
        for row in rows:
            if str(valor(row, "Status")).upper() not in {"A", "E"}:
                continue
            if filial_code_for_liga(valor(row, "Filial")) != filial_key or norm_mapa(valor(row, "Mapa")) != mapa_key:
                continue
            data_operacao = to_iso(valor(row, "Dt. Operacao", "Dt Operacao", "Data"), fallback="")
            # Na 03.02.37, o número de negócio (NB) é o próprio campo
            # "Cliente". "Nr Tit. Bco" é outra referência financeira e não
            # identifica o cliente/pedido exibido na rota.
            nb = norm_code(valor(row, "Cliente", "Cod Cliente", "Cod. Cliente"))
            cliente_cod = nb
            fantasia = valor(row, "Nome", "Nome Cliente", "Cliente Nome")
            nota, serie = valor(row, "Nota"), valor(row, "Serie", "Série")
            operacao = valor(row, "Operacao .", "Operacao", "Operação")
            key = (nb, cliente_cod, nota, serie, operacao)
            pedido = pedidos.setdefault(key, {"nb": nb, "cliente_cod": cliente_cod, "fantasia": fantasia, "nota": nota, "serie": serie, "operacao_codigo": operacao, "data_operacao": data_operacao, "valor": 0.0})
            pedido["valor"] = round(float(pedido["valor"]) + to_float(valor(row, "Total", "Valor")), 2)
            if not pedido.get("fantasia") and fantasia:
                pedido["fantasia"] = fantasia
            if data_operacao == data:
                pedido["data_operacao"] = data_operacao
        operacoes = liga_entrega_raw_sql_import_service.lookup_doperacoes(item.get("operacao_codigo") for item in pedidos.values())
        entregas = []
        for pedido in pedidos.values():
            codigo_operacao = norm_code(pedido.get("operacao_codigo"))
            pedido["operacao"] = operacoes.get(codigo_operacao) or pedido.get("operacao_codigo") or "—"
            entregas.append(pedido)
        devolucoes: list[dict[str, Any]] = []
        if liga_entrega_snapshot_store is not None:
            try:
                latest = liga_entrega_snapshot_store.get_latest(competencia=competencia, period="atual")
            except SnapshotIndisponivel as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            payload = latest[1] if latest else {}
            for item in payload.get("devolucoes_auxiliares") or []:
                if not isinstance(item, dict):
                    continue
                item_date = str(item.get("data_devolucao") or item.get("data") or "")
                if item_date != data or filial_code_for_liga(item.get("filial")) != filial_key:
                    continue
                if motorista and norm_code(item.get("cod")) != norm_code(motorista):
                    continue
                devolucoes.append({key: item.get(key) for key in ("nota", "serie", "cliente", "cliente_cod", "valor", "volume_hl", "motivo", "excluida")})
        # Em alguns lotes a data da 03.02.37 é a emissão/fechamento e difere
        # da data operacional da 03.08.05. O mapa + filial é a chave estável;
        # preferimos a mesma data quando existir, mas nunca descartamos uma NF
        # real apenas por esse deslocamento de um ou dois dias.
        entregas.sort(key=lambda item: (str(item.get("data_operacao") or "") != data, str(item.get("cliente") or ""), str(item.get("nota") or "")))
        devolucoes.sort(key=lambda item: (str(item.get("cliente") or ""), str(item.get("nota") or "")))
        record_security_event(request, channel="api", event_type="admin_liga_rota_detalhe", decision="allowed", reason=f"{competencia}|{data}|{filial_key}|{mapa_key}")
        return {"competencia": competencia, "data": data, "filial": filial, "mapa": mapa_key, "pedidos": entregas, "devolucoes": devolucoes}

    @router.get("/api/admin/liga-entrega/indicadores")
    def api_admin_liga_entrega_indicadores(
        request: Request,
        competencia: str | None = Query(default=None),
        period: str = Query(default="atual", pattern="^(atual|fechado)$"),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        liberadas = filiais_da_liga(require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token))
        if liga_entrega_report_store is None:
            raise HTTPException(status_code=503, detail="Armazenamento da Liga Entrega indisponível.")
        try:
            result = OperationalIndicatorsService(
                report_store=liga_entrega_report_store,
                drevendas_import_service=drevendas_import_service,
                raw_sql_import_service=liga_entrega_raw_sql_import_service,
            ).build_dashboard(competencia=competencia, period=period)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        result = recortar_indicadores(result, liberadas)
        record_security_event(request, channel="api", event_type="admin_liga_indicadores", decision="allowed", reason=f"filiais={result['summary']['branches']}")
        return result

    @router.get("/api/admin/liga-entrega/mapas-mensais")
    def api_admin_liga_entrega_mapas_mensais(
        request: Request,
        competencia: str | None = Query(default=None),
        period: str = Query(default="atual", pattern="^(atual|fechado)$"),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        liberadas = filiais_da_liga(require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token))
        if liga_entrega_report_store is None:
            raise HTTPException(status_code=503, detail="Armazenamento da Liga Entrega indisponível.")
        result = MonthlyMapCitiesService(
            report_store=liga_entrega_report_store,
            raw_sql_import_service=liga_entrega_raw_sql_import_service,
        ).build_dashboard(competencia=competencia, period=period)
        result = recortar_mapas_mensais(result, liberadas)
        record_security_event(request, channel="api", event_type="admin_liga_mapas_mensais", decision="allowed", reason=f"mapas={result['summary']['mapas']}")
        return result

    @router.get("/api/admin/liga-entrega/mapas-operacionais")
    def api_admin_liga_entrega_mapas_operacionais(
        request: Request,
        competencia: str | None = Query(default=None),
        period: str = Query(default="atual", pattern="^(atual|fechado)$"),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        liberadas = filiais_da_liga(require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token))
        result = LigaEntregaOperationalMapsService(
            raw_sql_import_service=liga_entrega_raw_sql_import_service,
        ).build_dashboard(competencia=competencia, period=period)
        result = recortar_mapas_operacionais(result, liberadas, resumir=LigaEntregaOperationalMapsService._summary)
        record_security_event(
            request,
            channel="api",
            event_type="admin_liga_mapas_operacionais",
            decision="allowed",
            reason=f"mapas={result['summary']['mapas']}",
        )
        return result

    @router.post("/api/admin/liga-entrega/mapas-operacionais/pdf")
    def api_admin_liga_entrega_mapas_operacionais_pdf(
        request: Request,
        payload: LigaEntregaOperationalMapsPdfRequest,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> Response:
        require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        try:
            content, filename = build_liga_entrega_operational_maps_pdf(
                competencia=payload.competencia,
                maps=payload.maps,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        record_security_event(
            request,
            channel="api",
            event_type="admin_liga_mapas_operacionais_pdf",
            decision="allowed",
            reason=f"mapas={len(payload.maps)}",
        )
        return Response(
            content=content,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @router.get("/api/admin/liga-entrega/dashboard/pdf")
    def api_admin_liga_entrega_dashboard_pdf(
        request: Request,
        view: str = Query(default="completo"),
        grupo: str = Query(default="", max_length=40),
        filial: str = Query(default="", max_length=60),
        competencia: str | None = Query(default=None),
        period: str = Query(default="atual", pattern="^(atual|fechado)$"),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> Response:
        """Download the current Liga dashboard ranking as a PDF."""

        context = require_liga_context(
            request=request,
            authorization=authorization,
            x_api_token=x_api_token,
            x_admin_token=x_admin_token,
        )
        if liga_entrega_report_store is None:
            raise HTTPException(status_code=503, detail="Armazenamento da Liga Entrega indisponivel.")
        try:
            dashboard = LigaEntregaDashboardService(
                report_store=liga_entrega_report_store,
                expurgo_service=liga_entrega_expurgo_service,
                status_service=liga_entrega_status_service,
                dclientes_query_service=dclientes_query_service,
                dprodutos_import_service=dprodutos_import_service,
                snapshot_store=liga_entrega_snapshot_store,
                raw_sql_import_service=liga_entrega_raw_sql_import_service,
                allow_source_files=liga_entrega_snapshot_store is None and liga_entrega_raw_sql_import_service is None,
            ).build_dashboard(competencia=competencia, period=period)
            dashboard = filtrar_rankings(recorte(apply_current_rules(dashboard), context), grupo=grupo, operacao=filial)
            content, filename = build_liga_entrega_dashboard_pdf(dashboard, view=view)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        record_security_event(
            request,
            channel="api",
            event_type="admin_liga_dashboard_pdf",
            decision="allowed",
            reason=f"view={view}",
        )
        return Response(
            content=content,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @router.get("/api/admin/liga-entrega/rotas/equipe")
    def api_admin_liga_entrega_route_team_list(
        request: Request,
        competencia: str = Query(...),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        liberadas = filiais_da_liga(require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token))
        if liga_entrega_route_team_service is None:
            raise HTTPException(status_code=503, detail="Ajuste de equipe por rota indisponivel.")
        return {"ok": True, "items": [item for item in liga_entrega_route_team_service.list_overrides(competencia=competencia) if operacao_liberada(item.get("filial"), liberadas)]}

    @router.put("/api/admin/liga-entrega/rotas/equipe")
    def api_admin_liga_entrega_route_team_upsert(
        request: Request,
        payload: LigaEntregaRouteTeamRequest,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        if liga_entrega_route_team_service is None:
            raise HTTPException(status_code=503, detail="Ajuste de equipe por rota indisponivel.")
        exigir_operacao(payload.filial, filiais_da_liga(context))
        driver_code = re.sub(r"\D", "", str(payload.motorista or ""))
        driver_code = driver_code.lstrip("0") or "0"
        helper_codes = []
        for item in payload.ajudantes:
            code = re.sub(r"\D", "", str(item or "")).lstrip("0") or "0"
            if code != "0" and code not in helper_codes:
                helper_codes.append(code)
        # A equipe vem do cadastro de colaboradores. Quem não está lá só pode ser
        # usado depois do cadastro explícito na Liga.
        # O mesmo código pode ser motorista e ajudante (listas separadas no Promax).
        equipe_motoristas, equipe_ajudantes = equipe_da_liga()
        candidatos: dict[str, set[str]] = {}
        for funcao, pessoas in (("MOTORISTA", equipe_motoristas), ("AJUDANTE", equipe_ajudantes)):
            for code in pessoas:
                candidatos.setdefault(str(code), set()).add(funcao)
        if liga_entrega_status_service is not None and hasattr(liga_entrega_status_service, "roster"):
            for code, item in liga_entrega_status_service.roster(payload.competencia).items():
                candidatos.setdefault(re.sub(r"\D", "", str(code)).lstrip("0") or "0", set()).update(roster_funcoes(item))
        if "MOTORISTA" not in candidatos.get(driver_code, set()):
            raise HTTPException(status_code=400, detail="motorista nao foi encontrado nos relatorios desta competencia.")
        if any("AJUDANTE" not in candidatos.get(code, set()) for code in helper_codes):
            raise HTTPException(status_code=400, detail="ajudante nao foi encontrado nos relatorios desta competencia.")
        try:
            normalized_payload = payload.model_dump()
            normalized_payload["motorista"] = driver_code
            normalized_payload["ajudantes"] = helper_codes
            item = liga_entrega_route_team_service.upsert_override(normalized_payload, actor=actor_from_context(context))
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if liga_entrega_snapshot_store is not None:
            refresh_snapshot_from_sql(
                liga_entrega_snapshot_store,
                liga_entrega_expurgo_service,
                payload.competencia,
                status_service=liga_entrega_status_service,
                route_team_service=liga_entrega_route_team_service,
            )
        invalidate_dashboard_cache(payload.competencia)
        record_security_event(request, channel="api", event_type="admin_liga_route_team_upsert", decision="allowed", reason=f"{payload.competencia}:{payload.mapa}")
        record_panel_action(request, context, action="salvar_equipe_rota", target_id=str(payload.mapa), metadata=payload.model_dump())
        return {"ok": True, "item": item}

    @router.delete("/api/admin/liga-entrega/rotas/equipe")
    def api_admin_liga_entrega_route_team_delete(
        request: Request,
        competencia: str = Query(...),
        data: str = Query(...),
        filial: str = Query(default=""),
        mapa: str = Query(...),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        if liga_entrega_route_team_service is None:
            raise HTTPException(status_code=503, detail="Ajuste de equipe por rota indisponivel.")
        exigir_operacao(filial, filiais_da_liga(context))
        try:
            changed = liga_entrega_route_team_service.delete_override(competencia=competencia, data=data, filial=filial, mapa=mapa, actor=actor_from_context(context))
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        invalidate_dashboard_cache(competencia)
        return {"ok": True, "changed": changed}

    @router.get("/api/admin/liga-entrega/expurgos")
    def api_admin_liga_entrega_expurgos(
        request: Request,
        competencia: str | None = Query(default=None),
        tipo: str | None = Query(default=None),
        active_only: bool = Query(default=True),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_liga_context(
            request=request,
            authorization=authorization,
            x_api_token=x_api_token,
            x_admin_token=x_admin_token,
        )
        try:
            result = liga_entrega_expurgo_service.list_expurgos(
                competencia=competencia,
                tipo=tipo,
                active_only=active_only,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        liberadas = filiais_da_liga(context)
        if liberadas is not None:
            items = [item for item in result.get("items") or [] if operacao_liberada(item.get("filial"), liberadas)]
            result = {**result, "items": items, "total": len(items)}
        record_security_event(request, channel="api", event_type="admin_liga_expurgos_list", decision="allowed", reason=f"total={result.get('total')}")
        return {"ok": True, **result}

    @router.post("/api/admin/liga-entrega/expurgos")
    def api_admin_liga_entrega_expurgo_upsert(
        request: Request,
        payload: LigaEntregaExpurgoRequest,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_liga_context(
            request=request,
            authorization=authorization,
            x_api_token=x_api_token,
            x_admin_token=x_admin_token,
        )
        exigir_operacao(payload.filial, filiais_da_liga(context))
        try:
            item = liga_entrega_expurgo_service.upsert_expurgo(
                payload.model_dump(),
                actor=actor_from_context(context),
            )
            if liga_entrega_snapshot_store is not None:
                refreshed = refresh_snapshot_from_sql(liga_entrega_snapshot_store, liga_entrega_expurgo_service, payload.competencia, status_service=liga_entrega_status_service, route_team_service=liga_entrega_route_team_service)
                # Em caso de falha transitória, preserve o último snapshot;
                # a próxima leitura tentará reaplicar o expurgo novamente.
            invalidate_dashboard_cache(payload.competencia)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        record_security_event(request, channel="api", event_type="admin_liga_expurgo_upsert", decision="allowed", reason=str(item.get("id") or ""))
        record_panel_action(request, context, action="salvar_expurgo", target_id=str(item.get("id") or ""), metadata={"tipo": item.get("tipo"), "competencia": item.get("competencia")})
        return {"ok": True, "item": item}

    @router.put("/api/admin/liga-entrega/equipe/{cod}")
    def api_admin_liga_entrega_equipe_status(
        cod: str,
        request: Request,
        payload: LigaEntregaStatusRequest,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        if liga_entrega_status_service is None:
            raise HTTPException(status_code=503, detail="Status da equipe indisponível.")
        exigir_colaborador(cod, payload.competencia, filiais_da_liga(context))
        try:
            item = liga_entrega_status_service.set_status(competencia=payload.competencia, cod=cod, status=payload.status, actor=actor_from_context(context))
            if liga_entrega_snapshot_store is not None:
                # Preserve the SQL facts/routes and refresh only the team
                # status and rankings. Invalidating the snapshot would make
                # the SQL-only dashboard appear empty until a full import.
                refresh_snapshot_from_sql(
                    liga_entrega_snapshot_store,
                    liga_entrega_expurgo_service,
                    payload.competencia,
                    status_service=liga_entrega_status_service,
                    route_team_service=liga_entrega_route_team_service,
                )
            invalidate_dashboard_cache(payload.competencia)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        record_security_event(request, channel="api", event_type="admin_liga_equipe_status", decision="allowed", reason=str(item.get("cod") or ""))
        record_panel_action(request, context, action="salvar_status_equipe", target_id=str(item.get("cod") or ""), metadata=item)
        return {"ok": True, "item": item}

    @router.post("/api/admin/liga-entrega/equipe/cadastro")
    def api_admin_liga_entrega_equipe_cadastro(
        request: Request,
        payload: LigaEntregaRosterRequest,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        if liga_entrega_status_service is None or not hasattr(liga_entrega_status_service, "set_roster"):
            raise HTTPException(status_code=503, detail="Cadastro da equipe da Liga indisponível.")
        liberadas = filiais_da_liga(context)
        exigir_operacao(payload.filial, liberadas)
        exigir_pessoa(payload.cod, [payload.filial], liberadas)
        try:
            item = liga_entrega_status_service.set_roster(**payload.model_dump(), actor=actor_from_context(context))
            if liga_entrega_snapshot_store is not None:
                refresh_snapshot_from_sql(liga_entrega_snapshot_store, liga_entrega_expurgo_service, payload.competencia, status_service=liga_entrega_status_service, route_team_service=liga_entrega_route_team_service)
            invalidate_dashboard_cache(payload.competencia)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        record_security_event(request, channel="api", event_type="admin_liga_equipe_cadastro", decision="allowed", reason=str(item.get("cod") or ""))
        record_panel_action(request, context, action="cadastrar_colaborador_liga", target_id=str(item.get("cod") or ""), metadata=item)
        return {"ok": True, "item": item}

    @router.delete("/api/admin/liga-entrega/equipe/cadastro/{cod}")
    def api_admin_liga_entrega_equipe_cadastro_delete(
        cod: str,
        request: Request,
        competencia: str = Query(...),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_liga_context(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        if liga_entrega_status_service is None or not hasattr(liga_entrega_status_service, "remove_roster"):
            raise HTTPException(status_code=503, detail="Cadastro da equipe da Liga indisponível.")
        exigir_colaborador(cod, competencia, filiais_da_liga(context))
        try:
            changed = liga_entrega_status_service.remove_roster(competencia=competencia, cod=cod, actor=actor_from_context(context))
            if changed and liga_entrega_snapshot_store is not None:
                refresh_snapshot_from_sql(liga_entrega_snapshot_store, liga_entrega_expurgo_service, competencia, status_service=liga_entrega_status_service, route_team_service=liga_entrega_route_team_service)
            invalidate_dashboard_cache(competencia)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        record_security_event(request, channel="api", event_type="admin_liga_equipe_cadastro_delete", decision="allowed", reason=str(cod or ""))
        record_panel_action(request, context, action="remover_colaborador_liga", target_id=str(cod or ""), metadata={"competencia": competencia})
        return {"ok": True, "changed": changed}

    @router.delete("/api/admin/liga-entrega/expurgos/{expurgo_id}")
    def api_admin_liga_entrega_expurgo_delete(
        expurgo_id: str,
        request: Request,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_liga_context(
            request=request,
            authorization=authorization,
            x_api_token=x_api_token,
            x_admin_token=x_admin_token,
        )
        liberadas = filiais_da_liga(context)
        if liberadas is not None:
            alvo = next((item for item in liga_entrega_expurgo_service.list_expurgos(active_only=False)["items"] if str(item.get("id")) == expurgo_id), None)
            if alvo is not None:
                exigir_operacao(alvo.get("filial"), liberadas)
        try:
            item = liga_entrega_expurgo_service.delete_expurgo(expurgo_id, actor=actor_from_context(context))
            if liga_entrega_snapshot_store is not None:
                competencia_item = str(item.get("competencia") or "")
                refreshed = refresh_snapshot_from_sql(liga_entrega_snapshot_store, liga_entrega_expurgo_service, competencia_item, status_service=liga_entrega_status_service, route_team_service=liga_entrega_route_team_service)
            invalidate_dashboard_cache(str(item.get("competencia") or ""))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        record_security_event(request, channel="api", event_type="admin_liga_expurgo_delete", decision="allowed", reason=str(item.get("id") or expurgo_id))
        record_panel_action(request, context, action="remover_expurgo", target_id=str(item.get("id") or expurgo_id), metadata={"tipo": item.get("tipo"), "competencia": item.get("competencia")})
        return {"ok": True, "item": item}

    return router
