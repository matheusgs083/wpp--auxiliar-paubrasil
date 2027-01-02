from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import FastAPI

from bot_api.routes.admin_access import create_admin_access_router
from bot_api.routes.admin_broadcast import create_admin_broadcast_router
from bot_api.routes.admin_conferencia import create_admin_conferencia_router
from bot_api.routes.admin_critica import create_admin_critica_router
from bot_api.routes.admin_critica_carteira import create_admin_critica_carteira_router
from bot_api.routes.admin_critica_geracao import create_admin_critica_geracao_router
from bot_api.routes.admin_financeiro import create_admin_financeiro_router
from bot_api.routes.admin_giro import create_admin_giro_router
from bot_api.routes.admin_gerentes_vendas import create_admin_gerentes_vendas_router
from bot_api.services.alimentacao_espelhos import EspelhosDePonto
from bot_api.services.alimentacao_service import AlimentacaoService
from bot_api.services.alimentacao_store import AlimentacaoStore
from bot_api.services.diaristas_service import DiaristasService
from bot_api.services.gerentes_vendas_service import GerentesVendasService
from bot_api.services.vendedores_lote_service import VendedoresLoteService
from bot_api.services import liga_entrega_roster
from bot_api.routes.admin_imports import create_admin_imports_router
from bot_api.routes.admin_liga_entrega import create_admin_liga_entrega_router
from bot_api.routes.admin_panel import create_admin_panel_router
from bot_api.routes.admin_panel_vendedores_lote import create_admin_panel_vendedores_lote_router
from bot_api.routes.admin_payip import create_admin_payip_router
from bot_api.routes.admin_payip_documentos import create_admin_payip_documentos_router
from bot_api.routes.admin_clientes import create_admin_clientes_router
from bot_api.routes.admin_alimentacao import create_admin_alimentacao_router
from bot_api.routes.admin_diaristas import create_admin_diaristas_router
from bot_api.routes.admin_colaboradores import create_admin_colaboradores_router
from bot_api.routes.admin_pedidos import create_admin_pedidos_router
from bot_api.routes.admin_bees_excecoes import create_admin_bees_excecoes_router
from bot_api.routes.admin_pedidos_liberacoes import create_admin_pedidos_liberacoes_router
from bot_api.routes.admin_monitoramento import create_admin_monitoramento_router
from bot_api.routes.admin_rota_financeira import create_admin_rota_financeira_router
from bot_api.routes.admin_estoque import create_admin_estoque_router
from bot_api.routes.admin_promax import create_admin_promax_router
from bot_api.routes.admin_protestos import create_admin_protestos_router
from bot_api.routes.admin_recolhas import create_admin_recolhas_router
from bot_api.routes.admin_usage import create_admin_usage_router
from bot_api.routes.external_notas_diversas import create_external_notas_diversas_router
from bot_api.services.notas_diversas_service import NotasLimites
from bot_api.services.notas_diversas_service import parse_api_keys as parse_notas_api_keys

RouteRegistrar = Callable[[FastAPI], None]


def build_admin_route_registrars(deps: dict[str, Any]) -> tuple[RouteRegistrar, ...]:
    dsetores = deps.get("dsetores_import_service")
    if dsetores is not None:
        deps["gerentes_vendas_service"] = GerentesVendasService(dsetores.database_url, dsetores.schema)
        if deps.get("admin_panel_user_service") is not None:
            deps["vendedores_lote_service"] = VendedoresLoteService(dsetores.database_url, dsetores.schema, deps["admin_panel_user_service"])
    colaboradores = deps.get("colaboradores_service")
    if colaboradores is not None:
        # A Liga Entrega joga com os motoristas e ajudantes ativos do cadastro.
        liga_entrega_roster.definir_fonte(colaboradores.listar_para_liga)
        deps["diaristas_service"] = DiaristasService(colaboradores.database_url, colaboradores.schema)
        deps["alimentacao_service"] = AlimentacaoService(
            AlimentacaoStore(colaboradores.database_url, colaboradores.schema),
            colaboradores,
            EspelhosDePonto(deps.get("liga_entrega_report_store")),
        )
    return (
        lambda app: app.include_router(create_admin_gerentes_vendas_router(service=deps["gerentes_vendas_service"], require_admin_panel_auth=deps["require_admin_panel_auth"], record_admin_panel_action=deps.get("record_admin_panel_action"))) if deps.get("gerentes_vendas_service") else None,
        lambda app: app.include_router(create_admin_colaboradores_router(service=deps["colaboradores_service"], require_admin_panel_auth=deps["require_admin_panel_auth"], record_admin_panel_action=deps.get("record_admin_panel_action"), pendencias_do_ponto=deps["alimentacao_service"].pendencias if deps.get("alimentacao_service") else None)) if deps.get("colaboradores_service") else None,
        lambda app: app.include_router(create_admin_alimentacao_router(service=deps["alimentacao_service"], require_admin_panel_auth=deps["require_admin_panel_auth"], require_admin_panel_feature=deps["require_admin_panel_feature"], record_admin_panel_action=deps.get("record_admin_panel_action"))) if deps.get("alimentacao_service") else None,
        lambda app: app.include_router(create_admin_diaristas_router(service=deps["diaristas_service"], require_admin_panel_auth=deps["require_admin_panel_auth"], require_admin_panel_feature=deps["require_admin_panel_feature"], record_admin_panel_action=deps.get("record_admin_panel_action"))) if deps.get("diaristas_service") else None,
        lambda app: _register_admin_access_routes(app, deps=deps),
        lambda app: _register_admin_import_routes(app, deps=deps),
        lambda app: _register_admin_giro_routes(app, deps=deps),
        lambda app: _register_admin_critica_routes(app, deps=deps),
        lambda app: _register_admin_critica_geracao_routes(app, deps=deps),
        lambda app: _register_admin_critica_carteira_routes(app, deps=deps),
        lambda app: app.include_router(create_admin_panel_vendedores_lote_router(service=deps["vendedores_lote_service"], require_admin_panel_auth=deps["require_admin_panel_auth"], record_admin_panel_action=deps.get("record_admin_panel_action"))) if deps.get("vendedores_lote_service") else None,
        lambda app: _register_admin_panel_routes(app, deps=deps),
        lambda app: _register_admin_recolha_routes(app, deps=deps),
        lambda app: _register_admin_financeiro_routes(app, deps=deps),
        lambda app: _register_admin_conferencia_routes(app, deps=deps),
        lambda app: _register_admin_protestos_routes(app, deps=deps),
        lambda app: _register_admin_payip_routes(app, deps=deps),
        lambda app: _register_admin_payip_documentos_routes(app, deps=deps),
        lambda app: _register_admin_pedidos_routes(app, deps=deps),
        lambda app: _register_admin_clientes_routes(app, deps=deps),
        lambda app: _register_admin_rota_financeira_routes(app, deps=deps),
        lambda app: _register_admin_monitoramento_routes(app, deps=deps),
        lambda app: _register_admin_bees_excecoes_routes(app, deps=deps),
        lambda app: _register_admin_estoque_routes(app, deps=deps),
        lambda app: _register_admin_usage_routes(app, deps=deps),
        lambda app: _register_admin_broadcast_routes(app, deps=deps),
        lambda app: _register_admin_promax_routes(app, deps=deps),
        lambda app: _register_external_notas_diversas_routes(app, deps=deps),
        lambda app: _register_admin_liga_entrega_routes(app, deps=deps),
    )


def _register_admin_access_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    app.include_router(
        create_admin_access_router(
            access_control=deps["access_control"],
            access_call=deps["access_call"],
            require_admin_api_auth=deps["require_admin_api_auth"],
            record_security_event=deps["record_security_event"],
        )
    )


def _register_admin_import_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    app.include_router(
        create_admin_imports_router(
            access_call=deps["access_call"],
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            require_admin_panel_import_dataset=deps["require_admin_panel_import_dataset"],
            list_admin_import_status=deps["list_admin_import_status"],
            filter_admin_import_status_for_context=deps["filter_admin_import_status_for_context"],
            list_admin_import_history=deps["list_admin_import_history"],
            filter_admin_import_history_for_context=deps["filter_admin_import_history_for_context"],
            run_admin_import_validation=deps["run_admin_import_validation"],
            queue_admin_import=deps["queue_admin_import"],
            store_admin_import_uploads=deps["store_admin_import_uploads"],
            run_admin_critica_geral_import=deps["run_admin_critica_geral_import"],
            record_security_event=deps["record_security_event"],
            record_admin_panel_action=deps["record_admin_panel_action"],
        )
    )


def _register_admin_giro_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    app.include_router(
        create_admin_giro_router(
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            build_admin_giro_recolha_dashboard=deps["build_admin_giro_recolha_dashboard"],
            build_admin_giro_recolha_filter_options=deps["build_admin_giro_recolha_filter_options"],
            build_admin_giro_recolha_routes=deps["build_admin_giro_recolha_routes"],
            record_security_event=deps["record_security_event"],
        )
    )


def _register_admin_critica_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    app.include_router(
        create_admin_critica_router(
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            parse_admin_critica_date=deps["parse_admin_critica_date"],
            build_admin_critica_dashboard=deps["build_admin_critica_dashboard"],
            build_admin_critica_sector_pdf_response=deps["build_admin_critica_sector_pdf_response"],
            record_security_event=deps["record_security_event"],
            record_admin_panel_action=deps["record_admin_panel_action"],
        )
    )


def _register_admin_panel_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    app.include_router(
        create_admin_panel_router(
            admin_panel_context_from_session_cookie=deps["admin_panel_context_from_session_cookie"],
            load_admin_login_html=deps["load_admin_login_html"],
            load_admin_change_password_html=deps["load_admin_change_password_html"],
            load_admin_import_panel_html=deps["load_admin_import_panel_html"],
            load_admin_panel_asset=deps.get("load_admin_panel_asset"),
            check_admin_panel_login_rate_limit=deps["check_admin_panel_login_rate_limit"],
            admin_panel_context_from_token=deps["admin_panel_context_from_token"],
            admin_panel_context_from_credentials=deps["admin_panel_context_from_credentials"],
            record_admin_panel_login_failure=deps["record_admin_panel_login_failure"],
            clear_admin_panel_login_failures=deps["clear_admin_panel_login_failures"],
            set_admin_panel_session_cookie=deps["set_admin_panel_session_cookie"],
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            panel_context_mode=deps["panel_context_mode"],
            panel_context_can_access_feature=deps["panel_context_can_access_feature"],
            admin_panel_user_service=deps["admin_panel_user_service"],
            record_security_event=deps["record_security_event"],
            record_admin_panel_action=deps["record_admin_panel_action"],
            session_cookie_name=deps["admin_panel_session_cookie"],
            session_ttl_seconds=deps["admin_panel_session_ttl_seconds"],
        )
    )


def _register_admin_recolha_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    app.include_router(
        create_admin_recolhas_router(
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            list_admin_recolhas=deps["list_admin_recolhas"],
            update_admin_recolhas_bulk=deps["update_admin_recolhas_bulk"],
            import_admin_recolhas_csv=deps["import_admin_recolhas_csv"],
            export_admin_recolhas_csv=deps["export_admin_recolhas_csv"],
            update_admin_recolha=deps["update_admin_recolha"],
            delete_admin_recolha=deps["delete_admin_recolha"],
            record_security_event=deps["record_security_event"],
            record_admin_panel_action=deps["record_admin_panel_action"],
        )
    )


def _register_admin_financeiro_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    app.include_router(
        create_admin_financeiro_router(
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            list_financeiro_caixa=deps["list_financeiro_caixa"],
            upsert_financeiro_mapa=deps["upsert_financeiro_mapa"],
            get_financeiro_mapa_prestacao_contas=deps["get_financeiro_mapa_prestacao_contas"],
            export_financeiro_caixa_pdf=deps["export_financeiro_caixa_pdf"],
            sync_financeiro_fechamento_promax=deps["sync_financeiro_fechamento_promax"],
            sync_conferencia_fechamento_promax=deps["sync_conferencia_fechamento_promax"],
            resolve_financeiro_fechamento_km=deps["resolve_financeiro_fechamento_km"],
            relatorio_031120_import_services=deps["relatorio_031120_import_services"],
            enqueue_promax_job=deps["enqueue_promax_job"],
            list_promax_jobs=deps["promax_jobs_service"].list_jobs,
            get_promax_job=deps["promax_jobs_service"].get_job,
            list_promax_job_logs=deps["promax_jobs_service"].list_job_logs,
            cancel_promax_job=deps["promax_jobs_service"].cancel_job,
            list_promax_worker_heartbeats=deps["promax_jobs_service"].list_worker_heartbeats,
            delete_financeiro_mapa=deps["delete_financeiro_mapa"],
            worker_token=deps["settings"].promax_worker_token,
            record_security_event=deps["record_security_event"],
            record_admin_panel_action=deps["record_admin_panel_action"],
        )
    )


def _register_admin_conferencia_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    app.include_router(
        create_admin_conferencia_router(
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            panel_context_can_access_feature=deps["panel_context_can_access_feature"],
            list_conferencia_mapas=deps["list_conferencia_mapas"],
            list_conferencia_garrafeiras=deps["list_conferencia_garrafeiras"],
            create_conferencia_mapa=deps["create_conferencia_mapa"],
            get_conferencia_mapa=deps["get_conferencia_mapa"],
            save_conferencia_counts=deps["save_conferencia_counts"],
            search_conferencia_products=deps["search_conferencia_products"],
            record_security_event=deps["record_security_event"],
            record_admin_panel_action=deps["record_admin_panel_action"],
        )
    )


def _register_admin_protestos_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    app.include_router(
        create_admin_protestos_router(
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            list_admin_protestos=deps["list_admin_protestos"],
            update_admin_protesto=deps["update_admin_protesto"],
            upload_admin_protesto_document=deps["upload_admin_protesto_document"],
            download_admin_protesto_document=deps["download_admin_protesto_document"],
            record_security_event=deps["record_security_event"],
            record_admin_panel_action=deps["record_admin_panel_action"],
        )
    )


def _register_admin_payip_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    app.include_router(
        create_admin_payip_router(
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            preview_payip_batch=deps["preview_payip_batch"],
            queue_payip_batch=deps["queue_payip_batch"],
            snapshot_payip_batch=deps["snapshot_payip_batch"],
            export_payip_batch_csv=deps["export_payip_batch_csv"],
            payip_batch_pdf_bytes=deps["payip_batch_pdf_bytes"],
            validate_payip_promax_import=deps["validate_payip_promax_import"],
            create_payip_promax_import_clients=deps["create_payip_promax_import_clients"],
            run_payip_promax_import=deps["run_payip_promax_import"],
            list_payip_generated_batches=deps["list_payip_generated_batches"],
            payip_generated_batch_process=deps["payip_generated_batch_process"],
            payip_generated_batch_file_bytes=deps["payip_generated_batch_file_bytes"],
            record_security_event=deps["record_security_event"],
            record_admin_panel_action=deps["record_admin_panel_action"],
        )
    )


def _register_admin_pedidos_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    app.include_router(
        create_admin_pedidos_router(
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            dclientes_query_service=deps["dclientes_query_service"],
            inadimplencia_query_service=deps["inadimplencia_query_service"],
            cora_estoque_query_service=deps["cora_estoque_query_service"],
            promax_jobs_service=deps["promax_jobs_service"],
            record_security_event=deps["record_security_event"],
            record_admin_panel_action=deps["record_admin_panel_action"],
            pedido_liberacoes_service=deps.get("pedido_liberacoes_service"),
            dprecos_import_service=deps.get("dprecos_import_service"),
            dprecos_ba_import_service=deps.get("dprecos_ba_import_service"),
            gerentes_vendas_service=deps.get("gerentes_vendas_service"),
            dprodutos_import_service=deps.get("dprodutos_import_service"),
        )
    )
    if deps.get("pedido_liberacoes_service") is None:
        return  # sem o arquivo de liberações, a digitação segue só com o bloqueio da 12.06.01
    app.include_router(
        create_admin_pedidos_liberacoes_router(
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            inadimplencia_query_service=deps["inadimplencia_query_service"],
            pedido_liberacoes_service=deps["pedido_liberacoes_service"],
            record_security_event=deps["record_security_event"],
            record_admin_panel_action=deps.get("record_admin_panel_action"),
        )
    )


def _register_admin_bees_excecoes_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    from bot_api.services.bees_excecoes_service import BeesExcecoesService
    from bot_api.services.filial_labels import CDD_POR_FILIAL, codigo_da_operacao
    from bot_api.services.monitoramento_service import MonitoramentoService

    settings = deps["settings"]
    drevendas = deps.get("drevendas_import_service")

    def centros() -> dict[str, str]:
        da_planilha = {puxada: codigo_da_operacao(nome) for puxada, nome in drevendas.latest_labels_by_puxada().items()} if drevendas else {}
        return {**{cdd: filial for filial, cdd in CDD_POR_FILIAL.items() if filial not in da_planilha.values()}, **da_planilha}

    app.include_router(
        create_admin_bees_excecoes_router(
            # Só a conexão com escrita e o schema dos relatórios; a fila tem tabelas próprias.
            service=BeesExcecoesService(base=MonitoramentoService(database_url=settings.reports_database_url, schema=settings.reports_db_schema), centros=centros),
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            record_security_event=deps["record_security_event"],
            record_admin_panel_action=deps.get("record_admin_panel_action"),
            worker_token=settings.promax_worker_token,
        )
    )


def _register_admin_clientes_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    app.include_router(
        create_admin_clientes_router(
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            dclientes_query_service=deps["dclientes_query_service"],
            inadimplencia_query_service=deps["inadimplencia_query_service"],
            comodatos_query_service=deps.get("comodatos_query_service"),
            boletos_query_service=deps.get("boletos_query_service"),
            record_security_event=deps["record_security_event"],
            record_admin_panel_action=deps.get("record_admin_panel_action"),
            prazo_limite_query_service=deps.get("prazo_limite_query_service"),
            giro_vasilhame_service=deps.get("giro_vasilhame_service"),
            giro_equipamentos_service=deps.get("giro_equipamentos_service"),
            documentacao_pendente_query_service=deps.get("documentacao_pendente_query_service"),
            coordenadas_012012_service=deps.get("coordenadas_012012_service"),
            compras_030237_service=deps.get("compras_030237_service"),
            devolucoes_justificativas_service=deps.get("devolucoes_justificativas_service"),
            dcondicoes_import_service=deps.get("dcondicoes_import_service"),
            payip_cobrancas_service=_payip_cobrancas(deps),
            payip_documentos_service=_payip_documentos(deps),
        )
    )


def _payip_cobrancas(deps: dict[str, Any]) -> Any | None:
    """Cobranças pela API oficial da PayIp: só existe com PAYIP_API_CLIENT_ID/SECRET no .env."""
    if "payip_cobrancas_service" not in deps:
        from bot_api.services.payip_cobrancas_service import servico_compartilhado

        # A mesma instância do bot do WhatsApp: limite de consultas e cache são da credencial.
        deps["payip_cobrancas_service"] = servico_compartilhado()
    return deps["payip_cobrancas_service"]


def _payip_documentos(deps: dict[str, Any]) -> Any | None:
    """PDFs "Documento de Cobrança" da PayIp (um ou em lote), montados pela API oficial."""
    if "payip_documentos_service" not in deps:
        cobrancas = _payip_cobrancas(deps)
        if cobrancas is None:
            deps["payip_documentos_service"] = None
        else:
            from bot_api.services.payip_documentos_service import PayipDocumentosService

            deps["payip_documentos_service"] = PayipDocumentosService(cobrancas)
    return deps["payip_documentos_service"]


def _register_admin_payip_documentos_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    service = _payip_documentos(deps)
    if service is None:
        return
    # Mesmo escopo de revendas do restante da aba PayIp.
    lotes_antigos = getattr(deps.get("list_payip_generated_batches"), "__self__", None)

    def checar_filial(filial: str, context: dict[str, Any] | None) -> None:
        if lotes_antigos is not None and hasattr(lotes_antigos, "_ensure_filial_allowed"):
            lotes_antigos._ensure_filial_allowed(filial, context)

    app.include_router(
        create_admin_payip_documentos_router(
            service=service,
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            checar_filial=checar_filial,
            record_security_event=deps["record_security_event"],
            record_admin_panel_action=deps.get("record_admin_panel_action"),
        )
    )


def _register_admin_rota_financeira_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    app.include_router(
        create_admin_rota_financeira_router(
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            dclientes_query_service=deps["dclientes_query_service"],
            inadimplencia_query_service=deps["inadimplencia_query_service"],
            boletos_query_service=deps.get("boletos_query_service"),
            rota_financeira_query_service=deps.get("rota_financeira_query_service"),
            gerentes_vendas_service=deps.get("gerentes_vendas_service"),
            giro_vasilhame_service=deps.get("giro_vasilhame_service"),
            record_security_event=deps["record_security_event"],
            record_admin_panel_action=deps.get("record_admin_panel_action"),
        )
    )


def _guardar_pesos_da_critica(deps: dict[str, Any]) -> Callable[[str], Any]:
    """Depois da crítica entrar, guarda o resumo dos pesos para a aba Pesos mostrar a evolução."""
    from bot_api.services.monitoramento_pesos import PesosService
    from bot_api.services.monitoramento_service import MonitoramentoService

    settings, seguir = deps["settings"], deps["after_critica_operacao_import"]
    pesos = PesosService(MonitoramentoService(database_url=settings.reports_database_url, schema=settings.reports_db_schema))

    def depois(motivo: str) -> Any:
        try:
            return seguir(motivo)
        finally:
            pesos.guardar()

    return depois


def _register_admin_monitoramento_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    from bot_api.services.bees_controle import BeesControleService
    from bot_api.routes.admin_monitoramento_escala import create_admin_monitoramento_escala_router
    from bot_api.services.monitoramento_avisos import AvisosService
    from bot_api.services.monitoramento_escala import EscalaService
    from bot_api.routes.admin_monitoramento_motoristas import create_admin_monitoramento_motoristas_router
    from bot_api.services.monitoramento_medias import MediasService
    from bot_api.services.monitoramento_motoristas import MotoristasPayipService
    from bot_api.services.monitoramento_pesos import PesosService
    from bot_api.services.monitoramento_service import MonitoramentoService

    dclientes = deps["dclientes_query_service"]
    gerentes = deps.get("gerentes_vendas_service")
    acesso = deps.get("access_control")
    settings = deps["settings"]
    # Precisa do acesso com escrita: o do dClientes é só de leitura e a aba grava BEES e avisos.
    service = MonitoramentoService(
        database_url=settings.reports_database_url,
        schema=settings.reports_db_schema,
        raw_sql=deps.get("liga_entrega_raw_sql_import_service"),
        compras=deps.get("compras_030237_service"),
    )
    pesos = PesosService(service)
    app.include_router(
        create_admin_monitoramento_router(
            service=service,
            bees_controle=BeesControleService(monitoramento=service),
            pesos=pesos,
            medias=MediasService(service, getattr(deps.get("dprodutos_import_service"), "lookup_medidas", None)),
            avisos=AvisosService(
                monitoramento=service,
                dclientes=dclientes,
                nomes_gerentes=getattr(gerentes, "nomes", None),
                usuarios=getattr(acesso, "list_users", None),
                medidas_produtos=getattr(deps.get("dprodutos_import_service"), "lookup_medidas", None),
            ),
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            record_security_event=deps["record_security_event"],
            record_admin_panel_action=deps.get("record_admin_panel_action"),
            payip_cobrancas_service=_payip_cobrancas(deps),
            payip_documentos_service=_payip_documentos(deps),
            worker_token=deps["settings"].promax_worker_token,
        )
    )
    escala = EscalaService(service, colaboradores=deps.get("colaboradores_service"), frota=deps.get("entrega_frota_service"), pesos=pesos)
    app.include_router(
        create_admin_monitoramento_motoristas_router(
            # Mesmo cliente das cobranças: token e limite por minuto são da credencial.
            service=MotoristasPayipService(service, payip=getattr(_payip_cobrancas(deps), "client", None), escala=escala),
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            record_admin_panel_action=deps.get("record_admin_panel_action"),
        )
    )
    app.include_router(
        create_admin_monitoramento_escala_router(
            service=escala,
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            record_admin_panel_action=deps.get("record_admin_panel_action"),
        )
    )


def _register_admin_critica_geracao_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    app.include_router(
        create_admin_critica_geracao_router(
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            promax_jobs_service=deps["promax_jobs_service"],
            record_security_event=deps["record_security_event"],
            record_admin_panel_action=deps.get("record_admin_panel_action"),
        )
    )


def _register_admin_critica_carteira_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    if deps.get("critica_rn_query_service") is None:
        return  # sem a base da crítica (ex.: testes de rotas) a aba fica sem as rotas do PDF
    app.include_router(
        create_admin_critica_carteira_router(
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            dclientes_query_service=deps["dclientes_query_service"],
            critica_rn_query_service=deps["critica_rn_query_service"],
            gerentes_vendas_service=deps.get("gerentes_vendas_service"),
            parse_admin_critica_date=deps["parse_admin_critica_date"],
            record_security_event=deps["record_security_event"],
            record_admin_panel_action=deps.get("record_admin_panel_action"),
        )
    )


def _register_admin_estoque_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    app.include_router(
        create_admin_estoque_router(
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            estoque_import_service=deps["cora_estoque_import_service"],
            estoque_query_service=deps["cora_estoque_query_service"],
            promax_jobs_service=deps["promax_jobs_service"],
            record_security_event=deps["record_security_event"],
            record_admin_panel_action=deps["record_admin_panel_action"],
        )
    )


def _register_admin_usage_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    app.include_router(
        create_admin_usage_router(
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            list_admin_evolution_usage=deps["list_admin_evolution_usage"],
            build_evolution_usage_avg_report_csv=deps["build_evolution_usage_avg_report_csv"],
            build_evolution_function_usage_report_csv=deps["build_evolution_function_usage_report_csv"],
            list_admin_panel_audit_actions=deps["list_admin_panel_audit_actions"],
            build_admin_panel_audit_report_csv=deps["build_admin_panel_audit_report_csv"],
            record_security_event=deps["record_security_event"],
            record_admin_panel_action=deps["record_admin_panel_action"],
        )
    )


def _register_admin_broadcast_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    app.include_router(
        create_admin_broadcast_router(
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            list_admin_broadcast_options=deps["list_admin_broadcast_options"],
            snapshot_admin_broadcast_state=deps["snapshot_admin_broadcast_state"],
            build_admin_broadcast_payload=deps["build_admin_broadcast_payload"],
            queue_admin_broadcast=deps["queue_admin_broadcast"],
            record_security_event=deps["record_security_event"],
        )
    )


def _register_admin_liga_entrega_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    app.include_router(
        create_admin_liga_entrega_router(
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            liga_entrega_expurgo_service=deps["liga_entrega_expurgo_service"],
            liga_entrega_status_service=deps.get("liga_entrega_status_service"),
            liga_entrega_rules_service=deps.get("liga_entrega_rules_service"),
            devolucoes_cadastros_service=deps.get("devolucoes_cadastros_service"),
            devolucoes_justificativas_service=deps.get("devolucoes_justificativas_service"),
            jornada_mapas_justificativas_service=deps.get("jornada_mapas_justificativas_service"),
            entrega_frota_service=deps.get("entrega_frota_service"),
            dsetores_import_service=deps.get("dsetores_import_service"),
            drevendas_import_service=deps.get("drevendas_import_service"),
            liga_entrega_route_team_service=deps.get("liga_entrega_route_team_service"),
            dclientes_query_service=deps.get("dclientes_query_service"),
            dprodutos_import_service=deps.get("dprodutos_import_service"),
            liga_entrega_report_store=deps["liga_entrega_report_store"],
            liga_entrega_snapshot_store=deps.get("liga_entrega_snapshot_store"),
            liga_entrega_raw_sql_import_service=deps.get("liga_entrega_raw_sql_import_service"),
            record_security_event=deps["record_security_event"],
            record_admin_panel_action=deps["record_admin_panel_action"],
        )
    )


def _register_external_notas_diversas_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    app.include_router(
        create_external_notas_diversas_router(
            service=deps["promax_jobs_service"],
            api_keys=parse_notas_api_keys(getattr(deps["settings"], "promax_notas_api_keys", "")),
            record_security_event=deps["record_security_event"],
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            limites=NotasLimites.from_settings(deps["settings"]),
        )
    )


def _register_admin_promax_routes(app: FastAPI, *, deps: dict[str, Any]) -> None:
    app.include_router(
        create_admin_promax_router(
            service=deps["promax_jobs_service"],
            catalog=deps["promax_catalog"],
            worker_token=deps["settings"].promax_worker_token,
            boletos_pdf_import_services=deps["boletos_pdf_import_services"],
            estoque_020304_import_services=deps["estoque_020304_import_services"],
            cora_estoque_import_service=deps["cora_estoque_import_service"],
            relatorio_031120_import_services=deps["relatorio_031120_import_services"],
            relatorio_03114902_import_service=deps["relatorio_03114902_import_service"],
            inadimplencia_import_service=deps["inadimplencia_import_service"],
            comodatos_import_service=deps["comodatos_import_service"],
            compras_030237_service=deps.get("compras_030237_service"),
            dclientes_import_service=deps["dclientes_import_service"],
            dmateriais_import_service=deps["dmateriais_import_service"],
            colaboradores_service=deps.get("colaboradores_service"),
            documentacao_pendente_import_service=deps["documentacao_pendente_import_service"],
            coordenadas_012012_service=deps.get("coordenadas_012012_service"),
            drevendas_import_service=deps.get("drevendas_import_service"),
            critica_operacao_import_services=deps["critica_operacao_import_services"],
            liga_entrega_report_store=deps["liga_entrega_report_store"],
            liga_entrega_raw_sql_import_service=deps.get("liga_entrega_raw_sql_import_service"),
            after_critica_operacao_import=_guardar_pesos_da_critica(deps),
            require_admin_panel_auth=deps["require_admin_panel_auth"],
            require_admin_panel_feature=deps["require_admin_panel_feature"],
            record_security_event=deps["record_security_event"],
            record_admin_panel_action=deps["record_admin_panel_action"],
        )
    )
