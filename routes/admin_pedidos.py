from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

from bot_api.services.clientes_escopo import EscopoClientes, escopo_do_contexto
from bot_api.services.filial_labels import FILIAL_LABELS, UNIDADE_PROMAX_POR_FILIAL as _UNIT_BY_FILIAL
from bot_api.services.pedido_auditoria import CONFERIR, MAX_JOBS, SITUACAO_LABELS, ajustar_ao_estoque, antes_de, aplicar_hectolitros, bonificacoes, buscar_jobs, codigo_condicao, codigo_produto, comparacao, condicao_fora_da_lista, dia_local, erro_do_pedido, itens_recusados, nome_do_gerente, produtos_em_falta, ranking_gerentes, resultado_do_pedido, resumo, situacao_do_pedido, texto_da_recusa, valor_de_tabela
from bot_api.services.pedido_caixa_fechada import DUZIAS_POR_CAIXA, exige_caixa_fechada, mensagem_caixa_fechada
from bot_api.services.panel_escopo import exigir_permissao, pedido_no_escopo, tem_permissao
from bot_api.services.pedido_horario_bloqueio import normalizar_horario_abertura, normalizar_horario_bloqueio, situacao_bloqueio, validar_janela




class _StrictPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class PedidoItemRequest(_StrictPayload):
    produto: str = Field(min_length=1, max_length=20)
    quantidade: int = Field(ge=1, le=99999)
    # Vazio só na bonificação (operação 2): o preço vem da tabela do Promax.
    preco: str = Field(default="", max_length=20)

    @field_validator("produto")
    @classmethod
    def produto_numerico(cls, value: str) -> str:
        value = str(value).strip()
        if not value.isdigit():
            raise ValueError("Código do produto deve conter apenas números.")
        return value

    @field_validator("preco")
    @classmethod
    def preco_valido(cls, value: str) -> str:
        normalized = str(value or "").strip().replace("R$", "").replace(" ", "")
        if not normalized:
            return ""
        if normalized.count(",") > 1 or normalized.count(".") > 1:
            raise ValueError("Preço inválido.")
        if "," in normalized and "." in normalized:
            if normalized.rfind(",") > normalized.rfind("."):
                normalized = normalized.replace(".", "").replace(",", ".")
            else:
                normalized = normalized.replace(",", "")
        else:
            normalized = normalized.replace(",", ".")
        try:
            price = Decimal(normalized)
        except InvalidOperation as exc:
            raise ValueError("Preço inválido.") from exc
        if price <= 0 or price > Decimal("999999.99"):
            raise ValueError("Preço deve ser maior que zero e menor que R$ 1.000.000,00.")
        return f"{price:.2f}".replace(".", ",")


class PedidoCreateRequest(_StrictPayload):
    filial: str = Field(min_length=1, max_length=8)
    cliente: str = Field(min_length=1, max_length=20)
    itens: list[PedidoItemRequest] = Field(min_length=1, max_length=200)
    cond_pagto: str = Field(default="", max_length=8)
    motivo_digitacao: str = Field(min_length=1, max_length=80)
    # Operação da 03.01.04: 1 = venda (sempre, para todos); 2 = bonificação (só admin, sem preço).
    operacao: Literal["1", "2"] = "1"
    target_worker_id: str | None = Field(default=None, min_length=1, max_length=160)

    @model_validator(mode="after")
    def preco_conforme_operacao(self) -> "PedidoCreateRequest":
        if self.operacao == "1" and any(not item.preco for item in self.itens):
            raise ValueError("Informe o preço unitário de cada item.")
        if self.operacao == "2":
            for item in self.itens:
                item.preco = ""
        return self

    @field_validator("filial", "cliente")
    @classmethod
    def somente_numeros(cls, value: str) -> str:
        value = str(value).strip()
        if not value.isdigit():
            raise ValueError("Filial e cliente devem conter apenas números.")
        return value.lstrip("0") or "0"

    @field_validator("cond_pagto")
    @classmethod
    def condicao_numerica(cls, value: str) -> str:
        value = str(value).strip()
        if value and not value.isdigit():
            raise ValueError("Condição de pagamento deve conter apenas números.")
        return value

    @field_validator("motivo_digitacao")
    @classmethod
    def motivo_preenchido(cls, value: str) -> str:
        value = str(value).strip()
        if not value:
            raise ValueError("Selecione um motivo de digitação.")
        return value


class PedidoGerencialConfigRequest(_StrictPayload):
    motivos: list[str] = Field(min_length=1, max_length=20)
    motivos_bonificacao: list[str] = Field(default_factory=lambda: ["Bonificação comercial"], min_length=1, max_length=20)
    max_caixas_por_produto: int = Field(ge=1, le=99_999)
    limites_por_produto: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    horario_bloqueio: str = Field(default="", max_length=5)
    horario_abertura: str = Field(default="", max_length=5)
    liberar_todos_inadimplentes: StrictBool | None = None

    @field_validator("horario_abertura")
    @classmethod
    def abertura_valida(cls, value: str) -> str:
        return normalizar_horario_abertura(value)

    @model_validator(mode="after")
    def janela_valida(self):
        validar_janela(self.horario_abertura, self.horario_bloqueio)
        return self

    @field_validator("horario_bloqueio")
    @classmethod
    def horario_valido(cls, value: str) -> str:
        return normalizar_horario_bloqueio(value)

    @field_validator("motivos", "motivos_bonificacao")
    @classmethod
    def motivos_validos(cls, values: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(str(value).strip() for value in values if str(value).strip()))
        if not cleaned or any(len(value) > 80 for value in cleaned):
            raise ValueError("Informe ao menos um motivo com até 80 caracteres.")
        return cleaned

    @field_validator("limites_por_produto")
    @classmethod
    def limites_validos(cls, values: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for item in values:
            if not str(item.get("produto") or "").strip().isdigit():
                raise ValueError("Cada limite deve indicar um produto numérico.")
        return values


def create_admin_pedidos_router(
    *,
    require_admin_panel_auth: Callable[..., dict[str, Any]],
    require_admin_panel_feature: Callable[[dict[str, Any] | None, str], None],
    dclientes_query_service: Any,
    inadimplencia_query_service: Any,
    cora_estoque_query_service: Any,
    promax_jobs_service: Any,
    record_security_event: Callable[..., None],
    record_admin_panel_action: Callable[..., None] | None = None,
    pedido_liberacoes_service: Any | None = None,
    dprecos_import_service: Any | None = None,
    dprecos_ba_import_service: Any | None = None,
    gerentes_vendas_service: Any | None = None,
    dprodutos_import_service: Any | None = None,
) -> APIRouter:
    router = APIRouter()

    def liberacao_do_cliente(filial: str, cliente: str) -> dict[str, Any] | None:
        """Liberação do administrador que deixa digitar mesmo com título na 12.06.01."""
        if pedido_liberacoes_service is None:
            return None
        try:
            return pedido_liberacoes_service.ativa(filial, cliente)
        except ValueError:
            return None

    def nomes_dos_gerentes() -> dict[str, str]:
        """Sem o cadastro, o ranking continua saindo pelo código do GV."""
        if gerentes_vendas_service is None:
            return {}
        try:
            return dict(gerentes_vendas_service.nomes())
        except Exception:
            return {}

    def fatores_hecto(produtos: set[str]) -> dict[str, float]:
        """Fator de hectolitros da 01.11. Sem o cadastro, o painel segue só com valores."""
        if dprodutos_import_service is None or not produtos:
            return {}
        try:
            return {codigo_produto(codigo): float(fator or 0) for codigo, fator in dprodutos_import_service.lookup_fatores_hecto(produtos).items()}
        except Exception:
            return {}

    def precos_da_filial(filial: str, codigos: list[str]) -> tuple[dict[str, Any], bool]:
        tabela = dprecos_import_service if filial in {"1", "2", "3", "4", "5"} else dprecos_ba_import_service if filial in {"6", "7", "8"} else None
        if tabela is None:
            return {}, True
        try:
            return tabela.consultar_precos(codigos), False
        except Exception:
            return {}, True

    def context_for_pedidos(request: Request, authorization: str | None, x_api_token: str | None, x_admin_token: str | None) -> dict[str, Any]:
        context = require_admin_panel_auth(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        require_admin_panel_feature(context, "pedidos")
        # Setores, GVs ou operações: a mesma carteira das abas Clientes e Rota Financeira.
        escopo_do_contexto(context)
        return context

    def record_action(request: Request, context: Mapping[str, Any], action: str, **metadata: Any) -> None:
        if record_admin_panel_action:
            record_admin_panel_action(request=request, context=context, module="pedidos", action=action, metadata=metadata)

    def gerencial_context(request: Request, authorization: str | None, x_api_token: str | None, x_admin_token: str | None) -> dict[str, Any]:
        context = context_for_pedidos(request, authorization, x_api_token, x_admin_token)
        exigir_permissao(context, "pedidos_gerencial", "Seu usuário não tem a permissão Gerencial de pedidos.")
        return context

    def regras_context(request: Request, authorization: str | None, x_api_token: str | None, x_admin_token: str | None) -> dict[str, Any]:
        """Motivos, limites e horário valem para todas as operações."""
        context = context_for_pedidos(request, authorization, x_api_token, x_admin_token)
        exigir_permissao(context, "pedidos_regras", "Seu usuário não tem a permissão Regras da digitação.")
        return context

    @router.get("/api/admin/pedidos/clientes")
    def pesquisar_clientes(
        request: Request,
        busca: str = Query(min_length=2, max_length=120),
        filial: str | None = Query(default=None, max_length=8),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = context_for_pedidos(request, authorization, x_api_token, x_admin_token)
        escopo = escopo_do_contexto(context)
        filial = (str(filial or "").strip().lstrip("0") or "0") if filial else None
        if filial and filial not in {item["codigo"] for item in _filiais_permitidas(escopo)}:
            raise HTTPException(status_code=403, detail="Sua carteira não tem clientes nesta filial.")
        try:
            if str(busca).strip().isdigit() and filial:
                rows = dclientes_query_service.search_by_registration(str(filial), str(busca), allowed_sectors=escopo.allowed_sectors, allowed_gv_vdes=escopo.allowed_gv_vdes)
            else:
                rows = dclientes_query_service.search_by_fantasia(str(busca), allowed_sectors=escopo.allowed_sectors, allowed_gv_vdes=escopo.allowed_gv_vdes, limit=10)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=422 if isinstance(exc, ValueError) else 503, detail=str(exc)) from exc
        result = [_client_payload(item) for item in rows]
        if filial:
            # Busca por nome cobre a carteira inteira; fica só a filial escolhida.
            result = [item for item in result if (item["filial"].lstrip("0") or "0") == filial]
        record_security_event(request, channel="api", event_type="admin_pedidos_clientes", decision="allowed", reason=f"total={len(result)}")
        return {"ok": True, "clientes": result, "total": len(result), "seller_scopes": list(escopo.setores), "gv_scopes": list(escopo.gvs), "filiais": list(escopo.filiais)}

    @router.get("/api/admin/pedidos/clientes/{filial}/{cliente}")
    def detalhar_cliente(
        request: Request,
        filial: str,
        cliente: str,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = context_for_pedidos(request, authorization, x_api_token, x_admin_token)
        escopo = escopo_do_contexto(context)
        cliente_registro = _load_authorized_client(
            dclientes_query_service,
            filial=filial,
            cliente=cliente,
            escopo=escopo,
        )
        inadimplencia = _load_inadimplencia(
            inadimplencia_query_service,
            filial=filial,
            cliente=cliente,
            escopo=escopo,
        )
        payload = _client_payload(cliente_registro)
        inadimplencia["liberacao"] = liberacao_do_cliente(filial, cliente) if inadimplencia["bloqueado"] else None
        inadimplencia["liberacao_geral"] = bool(inadimplencia["bloqueado"] and promax_jobs_service.get_pedido_digitacao_config().get("liberar_todos_inadimplentes", False))
        payload["inadimplencia"] = inadimplencia
        payload["pedido_liberado"] = not bool(inadimplencia["bloqueado"]) or bool(inadimplencia["liberacao"]) or inadimplencia["liberacao_geral"]
        record_security_event(
            request,
            channel="api",
            event_type="admin_pedidos_cliente_detalhe",
            decision="allowed",
            reason=f"filial={filial};cliente={cliente};bloqueado={inadimplencia['bloqueado']}",
        )
        return {"ok": True, "cliente": payload}

    @router.get("/api/admin/pedidos/estoque")
    def pesquisar_produtos_estoque(
        request: Request,
        filial: str = Query(min_length=1, max_length=8),
        busca: str = Query(min_length=1, max_length=120),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = context_for_pedidos(request, authorization, x_api_token, x_admin_token)
        filial = str(filial).strip().lstrip("0") or "0"
        if not filial.isdigit():
            raise HTTPException(status_code=422, detail="Filial inválida.")
        allowed_filiais = escopo_do_contexto(context).filiais_alcancadas()
        if allowed_filiais is not None:
            if filial not in allowed_filiais:
                raise HTTPException(status_code=403, detail="Sua carteira não permite consultar a grade desta filial.")
        try:
            result = cora_estoque_query_service.dashboard(filial=filial, search=busca, limit=12)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="Não foi possível consultar a grade de estoque.") from exc
        # A consulta de preços é complementar: uma falha não deve impedir a grade.
        items = result.get("items") or []
        if items:
            precos, indisponiveis = precos_da_filial(filial, [str(item.get("codigo_produto") or "") for item in items])
            for item in items:
                codigo = str(item.get("codigo_produto") or "").strip().lstrip("0") or "0"
                item["precos_referencia"] = precos.get(codigo)
            if indisponiveis:
                result["precos_indisponiveis"] = True
        record_security_event(
            request,
            channel="api",
            event_type="admin_pedidos_estoque",
            decision="allowed",
            reason=f"filial={filial};total={len(result.get('items') or ())}",
        )
        return {"ok": True, **result}

    @router.get("/api/admin/pedidos/condicoes")
    def listar_condicoes_pagamento(
        request: Request,
        filial: str = Query(min_length=1, max_length=8),
        cliente: str = Query(min_length=1, max_length=20),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = context_for_pedidos(request, authorization, x_api_token, x_admin_token)
        filial = str(filial).strip().lstrip("0") or "0"
        unidade = _UNIT_BY_FILIAL.get(filial)
        if not unidade:
            raise HTTPException(status_code=422, detail="Filial sem unidade Promax mapeada.")
        allowed_filiais = escopo_do_contexto(context).filiais_alcancadas()
        if allowed_filiais is not None:
            if filial not in allowed_filiais:
                raise HTTPException(status_code=403, detail="Sua carteira não permite consultar as condições desta filial.")
        escopo = escopo_do_contexto(context)
        cliente_registro = _load_authorized_client(
            dclientes_query_service,
            filial=filial,
            cliente=str(cliente).strip().lstrip("0") or "0",
            escopo=escopo,
        )
        catalogo = _load_promax_conditions_catalog(unidade, promax_jobs_service)
        condicao_atual = str(cliente_registro.cond_pag_atual or "").strip()
        condicoes = _allowed_payment_conditions(catalogo["condicoes"], condicao_atual)
        faixa = _payment_condition_range(condicao_atual)
        mensagem = _payment_condition_message(condicao_atual, faixa, bool(catalogo["condicoes"]))
        record_security_event(
            request,
            channel="api",
            event_type="admin_pedidos_condicoes",
            decision="allowed",
            reason=f"filial={filial};cliente={cliente_registro.cod_pdv};atual={condicao_atual};condicoes={len(condicoes)}",
        )
        return {
            "ok": True,
            "filial": filial,
            "unidade": unidade,
            "cliente": str(cliente_registro.cod_pdv),
            "condicao_atual": condicao_atual,
            "faixa_liberada": _payment_condition_range_payload(faixa),
            **catalogo,
            "condicoes": condicoes,
            "disponivel": bool(condicoes),
            "mensagem": mensagem,
        }

    @router.get("/api/admin/pedidos/config")
    def obter_configuracao_pedidos(
        request: Request,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = context_for_pedidos(request, authorization, x_api_token, x_admin_token)
        config = promax_jobs_service.get_pedido_digitacao_config()
        filiais = _filiais_permitidas(escopo_do_contexto(context))
        return {"ok": True, **config, **_bloqueio_payload(config, context), "filiais": filiais}

    @router.get("/api/admin/pedidos/gerencial/config")
    def obter_configuracao_gerencial_pedidos(
        request: Request,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = regras_context(request, authorization, x_api_token, x_admin_token)
        config = promax_jobs_service.get_pedido_digitacao_config()
        record_security_event(request, channel="api", event_type="admin_pedidos_gerencial_config", decision="allowed", reason=f"user={_pedido_created_by(context)}")
        return {"ok": True, **config, **_bloqueio_payload(config, context)}

    @router.get("/api/admin/pedidos/gerencial/produtos")
    def pesquisar_produtos_gerencial_pedidos(
        request: Request,
        filial: str = Query(min_length=1, max_length=8),
        busca: str = Query(min_length=2, max_length=120),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        regras_context(request, authorization, x_api_token, x_admin_token)
        normalized_filial = str(filial).strip().lstrip("0") or "0"
        try:
            result = cora_estoque_query_service.dashboard(filial=normalized_filial, search=busca, limit=12)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="Não foi possível consultar a grade para selecionar o produto.") from exc
        return {"ok": True, "items": [{"produto": str(item.get("codigo_produto") or ""), "descricao": str(item.get("descricao_produto") or "")} for item in result.get("items") or []]}

    @router.put("/api/admin/pedidos/gerencial/config")
    def atualizar_configuracao_gerencial_pedidos(
        request: Request,
        payload: PedidoGerencialConfigRequest,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = regras_context(request, authorization, x_api_token, x_admin_token)
        config = promax_jobs_service.update_pedido_digitacao_config(
            motivos=payload.motivos,
            motivos_bonificacao=payload.motivos_bonificacao,
            max_caixas_por_produto=payload.max_caixas_por_produto,
            limites_por_produto=payload.limites_por_produto,
            horario_bloqueio=payload.horario_bloqueio,
            horario_abertura=payload.horario_abertura,
            liberar_todos_inadimplentes=payload.liberar_todos_inadimplentes,
            updated_by=_pedido_created_by(context),
        )
        motivos_bonificacao = config.get("motivos_bonificacao", config["motivos"])
        record_security_event(request, channel="api", event_type="admin_pedidos_gerencial_config_update", decision="allowed", reason=f"motivos_venda={len(config['motivos'])};motivos_bonificacao={len(motivos_bonificacao)};limite={config['max_caixas_por_produto']};produtos={len(config['limites_por_produto'])};bloqueio={config['horario_bloqueio'] or 'sem'}")
        record_action(request, context, "configurar_digitacao_pedidos", motivos=config["motivos"], motivos_bonificacao=motivos_bonificacao, max_caixas_por_produto=config["max_caixas_por_produto"], limites_por_produto=config["limites_por_produto"], horario_abertura=config.get("horario_abertura", ""), horario_bloqueio=config["horario_bloqueio"], liberar_todos_inadimplentes=config.get("liberar_todos_inadimplentes", False))
        return {"ok": True, **config, **_bloqueio_payload(config, context)}

    @router.get("/api/admin/pedidos/gerencial/auditoria")
    def auditoria_gerencial_pedidos(
        request: Request,
        data_de: str | None = Query(default=None, max_length=10),
        data_ate: str | None = Query(default=None, max_length=10),
        filial: str | None = Query(default=None, max_length=32),
        motivo: str | None = Query(default=None, max_length=80),
        status: str | None = Query(default=None, max_length=32),
        gv: str | None = Query(default=None, max_length=32),
        rn: str | None = Query(default=None, max_length=160),
        condicao: str | None = Query(default=None, max_length=16),
        gerente: str | None = Query(default=None, max_length=160),
        erro: str | None = Query(default=None, max_length=200),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = gerencial_context(request, authorization, x_api_token, x_admin_token)
        escopo = escopo_do_contexto(context)
        try:
            start = date.fromisoformat(data_de) if data_de else None
            end = date.fromisoformat(data_ate) if data_ate else None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Use datas no formato AAAA-MM-DD.") from exc
        if start and end and end < start:
            raise HTTPException(status_code=422, detail="A data final deve ser igual ou posterior à inicial.")
        # Um grupo de operações chega como várias filiais: "1,2".
        normalized_filiais = {codigo.strip().lstrip("0") for codigo in str(filial or "").split(",")} - {""}
        normalized_motivo = str(motivo or "").strip() or None
        normalized_status = str(status or "").strip().lower() or None
        normalized_gv = str(gv or "").strip() or None
        normalized_rn = str(rn or "").strip() or None
        normalized_condicao = codigo_condicao(condicao) or None
        normalized_gerente = str(gerente or "").strip() or None
        normalized_erro = str(erro or "").strip() or None
        nomes = nomes_dos_gerentes()

        def montar_linhas(jobs: list[dict[str, Any]], inicio: date | None, fim: date | None) -> list[dict[str, Any]]:
            rows: list[dict[str, Any]] = []
            for job in jobs:
                if job.get("job_type") != "digitacao_030104":
                    continue
                payload = job.get("payload") if isinstance(job.get("payload"), Mapping) else {}
                digitacao = payload.get("digitacao") if isinstance(payload.get("digitacao"), Mapping) else {}
                unidade = str(digitacao.get("unidade") or "")
                job_filial = next((code for code, unit in _UNIT_BY_FILIAL.items() if unit == unidade), "")
                created_at = str(job.get("created_at") or "")
                created_day = dia_local(created_at)
                if inicio and (created_day is None or created_day < inicio):
                    continue
                if fim and (created_day is None or created_day > fim):
                    continue
                if normalized_filiais and job_filial not in normalized_filiais:
                    continue
                pedidos = digitacao.get("pedidos") if isinstance(digitacao.get("pedidos"), list) else []
                for pedido in pedidos:
                    if not isinstance(pedido, Mapping) or not pedido_no_escopo(escopo, job_filial, pedido):
                        continue
                    pedido_motivo = str(pedido.get("motivo_digitacao") or "Sem motivo registrado")
                    if normalized_motivo and pedido_motivo != normalized_motivo:
                        continue
                    pedido_gv = str(pedido.get("gv") or pedido.get("vendedor") or "-")
                    pedido_rn = str(job.get("created_by") or "-")
                    pedido_condicao = codigo_condicao(pedido.get("cond_pagto")) or "Padrão"
                    recusados = itens_recusados(job, pedido)
                    situacao = situacao_do_pedido(job, pedido, _pedido_execution_detail(job.get("result") if isinstance(job.get("result"), Mapping) else {}, pedido))
                    if normalized_status and normalized_status not in {situacao["situacao"], str(job.get("status") or "").lower()}:
                        continue
                    if normalized_gv and pedido_gv != normalized_gv:
                        continue
                    if normalized_rn and pedido_rn != normalized_rn:
                        continue
                    if normalized_condicao and pedido_condicao != normalized_condicao:
                        continue
                    pedido_gerente = nome_do_gerente(job_filial, str(pedido.get("gv") or ""), nomes)
                    if normalized_gerente and pedido_gerente != normalized_gerente:
                        continue
                    falha = erro_do_pedido(situacao, recusados)
                    if normalized_erro and falha["erro_label"] != normalized_erro:
                        continue
                    itens = pedido.get("itens") if isinstance(pedido.get("itens"), list) else []
                    total_caixas = sum(int(item.get("quantidade") or 0) for item in itens if isinstance(item, Mapping))
                    total_valor = sum(_item_total(item) for item in itens if isinstance(item, Mapping))
                    rows.append({
                        "job_id": str(job.get("id") or ""), "status": str(job.get("status") or "pending"),
                        **situacao, **falha, "recusados": recusados, "situacao_label": SITUACAO_LABELS[situacao["situacao"]], "ref": str(pedido.get("ref") or ""),
                        "gerente": pedido_gerente, "dia": created_day.isoformat() if created_day else "",
                        "filial": job_filial, "operacao": FILIAL_LABELS.get(job_filial, job_filial), "unidade": unidade, "cliente": str(pedido.get("cliente") or "-"),
                        "mapa": str(pedido.get("mapa") or "NOVO1"), "vendedor": pedido_gv, "condicao": pedido_condicao,
                        "motivo": pedido_motivo, "criado_por": pedido_rn,
                        "criado_em": created_at, "iniciado_em": job.get("started_at"), "finalizado_em": job.get("finished_at"),
                        "bonificacao": str(pedido.get("operacao") or "1") == "2", "valor_tabela": valor_de_tabela(resultado_do_pedido(job, pedido)),
                        "_itens": [(str(item.get("produto") or ""), int(item.get("quantidade") or 0)) for item in itens if isinstance(item, Mapping)],
                        "itens": len(itens), "caixas": total_caixas, "valor": float(total_valor),
                        "produtos": ", ".join(str(item.get("produto") or "-") for item in itens if isinstance(item, Mapping)),
                    })
            return rows

        jobs, limitado = buscar_jobs(promax_jobs_service.list_jobs, start, end)
        rows = montar_linhas(jobs, start, end)
        anterior = comparacao(start, end)
        comparado = None
        linhas_anteriores: list[dict[str, Any]] = []
        if anterior:
            jobs_anteriores, _ = buscar_jobs(promax_jobs_service.list_jobs, anterior["inicio"], anterior["fim"])
            linhas_anteriores = [row for row in montar_linhas(jobs_anteriores, anterior["inicio"], anterior["fim"]) if antes_de(row["criado_em"], anterior["limite"])]
        fatores = fatores_hecto({codigo_produto(produto) for row in [*rows, *linhas_anteriores] for produto, _ in row["_itens"]})
        sem_fator = aplicar_hectolitros(rows, fatores)
        aplicar_hectolitros(linhas_anteriores, fatores)
        if anterior:
            comparado = {**resumo(linhas_anteriores), "de": anterior["inicio"].isoformat(), "ate": anterior["fim"].isoformat(), "mesma_hora": anterior["parcial"]}
        faltas = produtos_em_falta(rows)[:30]
        for codigo in {item["filial"] for item in faltas}:
            da_filial = [item for item in faltas if item["filial"] == codigo]
            try:
                grade = cora_estoque_query_service.availability(filial=codigo, products=[{"produto": item["produto"], "quantidade": 1} for item in da_filial])
                cadastro = grade.get("produtos") if isinstance(grade.get("produtos"), Mapping) else {}
            except Exception:
                # A descrição é complementar: sem a grade, a lista mostra o código.
                cadastro = {}
            for item in da_filial:
                item["descricao"] = str((cadastro.get(item["produto"]) or {}).get("descricao") or "")
        motivos = _group_count(rows, "motivo")
        statuses = _group_count(rows, "situacao_label")
        usuarios = _group_count(rows, "criado_por")
        by_day = _group_count_by_day(rows)
        filters = {"gvs": _filter_values(rows, "vendedor"), "gerentes": _filter_values(rows, "gerente"), "erros": _filter_values(rows, "erro_label"), "rns": _filter_values(rows, "criado_por"), "condicoes": _filter_values(rows, "condicao"), "motivos": _filter_values(rows, "motivo")}
        summary = resumo(rows)
        record_security_event(request, channel="api", event_type="admin_pedidos_gerencial_auditoria", decision="allowed", reason=f"user={_pedido_created_by(context)};rows={len(rows)}")
        return {"ok": True, "summary": summary, "motivos": motivos, "statuses": statuses, "usuarios": usuarios, "por_dia": by_day, "gerentes": ranking_gerentes(rows), "comparacao": comparado, "produtos_sem_hecto": sem_fator, "produtos_em_falta": faltas, "bonificacoes": bonificacoes(rows), "erros": _group_count([row for row in rows if row["erro_label"]], "erro_label"), "filters": filters, "rows": rows, "limitado": limitado, "limite_jobs": MAX_JOBS}

    @router.get("/api/admin/pedidos/gerencial/auditoria/{job_id}")
    def detalhar_pedido_gerencial(
        request: Request,
        job_id: str,
        ref: str = Query(default="", max_length=160),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        """Itens e resultado de um pedido, para a janela aberta pela auditoria."""
        escopo = escopo_do_contexto(gerencial_context(request, authorization, x_api_token, x_admin_token))
        try:
            job = promax_jobs_service.get_job(job_id)
        except (ValueError, LookupError) as exc:
            raise HTTPException(status_code=404, detail="Pedido não encontrado.") from exc
        if not isinstance(job, Mapping) or job.get("job_type") != "digitacao_030104":
            raise HTTPException(status_code=404, detail="Pedido não encontrado.")
        payload = job.get("payload") if isinstance(job.get("payload"), Mapping) else {}
        digitacao = payload.get("digitacao") if isinstance(payload.get("digitacao"), Mapping) else {}
        pedidos = [item for item in (digitacao.get("pedidos") or []) if isinstance(item, Mapping)]
        pedido = next((item for item in pedidos if not ref or str(item.get("ref") or "") == ref), None)
        if pedido is None:
            raise HTTPException(status_code=404, detail="Pedido não encontrado.")
        unidade = str(digitacao.get("unidade") or payload.get("unidade") or "")
        filial = next((code for code, unit in _UNIT_BY_FILIAL.items() if unit == unidade), "")
        if not pedido_no_escopo(escopo, filial, pedido):
            raise HTTPException(status_code=404, detail="Pedido não encontrado.")
        itens = [item for item in (pedido.get("itens") or []) if isinstance(item, Mapping)]
        try:
            grade = cora_estoque_query_service.availability(filial=filial, products=[{"produto": str(item.get("produto") or ""), "quantidade": int(item.get("quantidade") or 0)} for item in itens])
            cadastro = grade.get("produtos") if isinstance(grade.get("produtos"), Mapping) else {}
        except Exception:
            # A descrição é complementar: sem a grade, a janela mostra o código.
            cadastro = {}
        fatores = fatores_hecto({codigo_produto(item.get("produto")) for item in itens})

        def hl_do_item(item: Mapping[str, Any]) -> float:
            return round(fatores.get(codigo_produto(item.get("produto")), 0.0) * int(item.get("quantidade") or 0), 4)

        result = job.get("result") if isinstance(job.get("result"), Mapping) else {}
        situacao = situacao_do_pedido(job, pedido, _pedido_execution_detail(result, pedido))
        linha = resultado_do_pedido(job, pedido)
        lista_recusados = itens_recusados(job, pedido)
        recusados = {item["produto"]: texto_da_recusa(item) for item in lista_recusados}
        gv = str(pedido.get("gv") or "")
        return {
            "ok": True,
            "pedido": {
                **situacao,
                **erro_do_pedido(situacao, lista_recusados),
                "situacao_label": SITUACAO_LABELS[situacao["situacao"]],
                "mapa": str(linha.get("mapa") or ""),
                "filial": filial, "operacao_nome": FILIAL_LABELS.get(filial, filial), "cliente": str(pedido.get("cliente") or "-"),
                "gerente": nome_do_gerente(filial, gv, nomes_dos_gerentes()), "criado_por": str(job.get("created_by") or "-"),
                "condicao": codigo_condicao(pedido.get("cond_pagto")) or "Padrão", "motivo": str(pedido.get("motivo_digitacao") or ""),
                "bonificacao": str(pedido.get("operacao") or "1") == "2",
                "criado_em": job.get("created_at"), "finalizado_em": job.get("finished_at"),
                "caixas": sum(int(item.get("quantidade") or 0) for item in itens),
                "valor": float(sum((_item_total(item) for item in itens), Decimal("0"))),
                "hl": round(sum(hl_do_item(item) for item in itens), 4),
                "itens": [
                    {
                        "produto": str(item.get("produto") or "-"),
                        "descricao": str((cadastro.get(str(item.get("produto") or "")) or {}).get("descricao") or ""),
                        "quantidade": int(item.get("quantidade") or 0),
                        "preco": str(item.get("preco") or ""),
                        "total": float(_item_total(item)),
                        "hl": hl_do_item(item),
                        "erro": recusados.get(str(item.get("produto") or ""), ""),
                    }
                    for item in itens
                ],
            },
        }

    @router.get("/api/admin/pedidos/jobs")
    def listar_meus_pedidos(
        request: Request,
        limit: int = Query(default=50, ge=1, le=100),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        """Lista somente os pedidos criados pela identidade autenticada."""
        context = context_for_pedidos(request, authorization, x_api_token, x_admin_token)
        created_by = _pedido_created_by(context)
        jobs: list[dict[str, Any]] = []
        for job in promax_jobs_service.list_jobs(limit=500):
            if job.get("job_type") != "digitacao_030104" or str(job.get("created_by") or "") != created_by:
                continue
            payload = job.get("payload") if isinstance(job.get("payload"), Mapping) else {}
            digitacao = payload.get("digitacao") if isinstance(payload.get("digitacao"), Mapping) else {}
            pedidos = digitacao.get("pedidos") if isinstance(digitacao.get("pedidos"), list) else []
            pedido = pedidos[0] if pedidos and isinstance(pedidos[0], Mapping) else {}
            result = job.get("result") if isinstance(job.get("result"), Mapping) else {}
            detail = _pedido_execution_detail(result, pedido)
            recusados = itens_recusados(job, pedido)
            situacao = situacao_do_pedido(job, pedido, detail)
            falha = erro_do_pedido(situacao, recusados)
            if situacao["situacao"] == CONFERIR:
                falha = {**falha, "erro": situacao["erro"], "orientacao": "Veja no Promax se o pedido entrou antes de refazer, para não duplicar."}
            faltas = sum(item["tipo"] == "estoque" for item in recusados)
            originais = [{"produto": str(item.get("produto") or ""), "quantidade": int(item.get("quantidade") or 0)} for item in (pedido.get("itens") or []) if isinstance(item, Mapping)]
            jobs.append({
                "orientacao": falha["orientacao"],
                # Só vale ajustar quando sobra algum item no pedido.
                "itens_sem_estoque": faltas if faltas and ajustar_ao_estoque(originais, recusados) else 0,
                "id": str(job.get("id") or ""),
                "status": str(job.get("status") or "pending"),
                "cliente": str(pedido.get("cliente") or "-"),
                "motivo_digitacao": str(pedido.get("motivo_digitacao") or ""),
                "created_at": job.get("created_at"),
                "started_at": job.get("started_at"),
                "finished_at": job.get("finished_at"),
                "message": str(result.get("message") or job.get("error") or job.get("failure_reason") or "Aguardando execução."),
                "detail": falha.get("erro") or detail,
                "erro_tipo": falha["erro_tipo"] or situacao["situacao"],
                "pode_refazer": _pedido_pode_refazer(job, pedido),
            })
            if len(jobs) >= limit:
                break
        record_security_event(
            request,
            channel="api",
            event_type="admin_pedidos_jobs",
            decision="allowed",
            reason=f"created_by={created_by};total={len(jobs)}",
        )
        return {"ok": True, "jobs": jobs, "total": len(jobs)}

    @router.get("/api/admin/pedidos/jobs/{job_id}/refazer")
    def obter_pedido_para_refazer(
        request: Request, job_id: str,
        sem_estoque: bool = Query(default=False),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = context_for_pedidos(request, authorization, x_api_token, x_admin_token)
        try:
            job = promax_jobs_service.get_job(job_id)
        except (ValueError, LookupError) as exc:
            raise HTTPException(status_code=404, detail="Pedido não encontrado.") from exc
        if not isinstance(job, Mapping) or job.get("job_type") != "digitacao_030104" or str(job.get("created_by") or "") != _pedido_created_by(context):
            raise HTTPException(status_code=404, detail="Pedido não encontrado.")
        payload = job.get("payload") if isinstance(job.get("payload"), Mapping) else {}
        digitacao = payload.get("digitacao") if isinstance(payload.get("digitacao"), Mapping) else {}
        pedidos = digitacao.get("pedidos") if isinstance(digitacao.get("pedidos"), list) else []
        if len(pedidos) != 1 or not isinstance(pedidos[0], Mapping) or not _pedido_pode_refazer(job, pedidos[0]):
            raise HTTPException(status_code=409, detail="Este pedido não está disponível para refazer.")
        original = pedidos[0]
        unidade = str(digitacao.get("unidade") or payload.get("unidade") or "")
        filial = next((f for f, u in _UNIT_BY_FILIAL.items() if u == unidade), "")
        if not filial:
            raise HTTPException(status_code=422, detail="Filial do pedido não identificada.")
        _load_authorized_client(dclientes_query_service, filial=filial, cliente=str(original.get("cliente") or ""), escopo=escopo_do_contexto(context))
        itens = original.get("itens") if isinstance(original.get("itens"), list) else []
        limpos = [{"produto": str(item.get("produto") or ""), "quantidade": int(item.get("quantidade") or 0), "preco": str(item.get("preco") or "")} for item in itens if isinstance(item, Mapping)]
        if sem_estoque:
            limpos = ajustar_ao_estoque(limpos, itens_recusados(job, original))
            if not limpos:
                raise HTTPException(status_code=409, detail="Todos os itens deste pedido estão sem estoque.")
        try:
            grade = cora_estoque_query_service.availability(filial=filial, products=limpos)
        except RuntimeError:
            grade = {}
        produtos = grade.get("produtos") if isinstance(grade.get("produtos"), Mapping) else {}
        precos, precos_indisponiveis = precos_da_filial(filial, [item["produto"] for item in limpos])
        for item in limpos:
            info = produtos.get(item["produto"]) or {}
            codigo = item["produto"].strip().lstrip("0") or "0"
            item.update(descricao=str(info.get("descricao") or ""), unidade=str(info.get("unidade") or ""), precos_referencia=precos.get(codigo))
        record_security_event(request, channel="api", event_type="admin_pedidos_refazer", decision="allowed", reason=f"job={job_id};filial={filial}")
        return {"ok": True, "precos_indisponiveis": precos_indisponiveis, "pedido": {"filial": filial, "cliente": str(original.get("cliente") or ""), "motivo_digitacao": str(original.get("motivo_digitacao") or ""), "cond_pagto": str(original.get("cond_pagto") or ""), "operacao": str(original.get("operacao") or "1"), "itens": limpos}}

    @router.post("/api/admin/pedidos/jobs", status_code=202)
    def criar_pedido(
        request: Request,
        payload: PedidoCreateRequest,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = context_for_pedidos(request, authorization, x_api_token, x_admin_token)
        if payload.operacao == "2" and not tem_permissao(context, "pedidos_bonificacao"):
            record_security_event(request, channel="api", event_type="admin_pedidos_create", decision="denied", reason=f"bonificacao_sem_permissao;filial={payload.filial};cliente={payload.cliente}")
            raise HTTPException(status_code=403, detail="Seu usuário não tem permissão para digitar bonificação.")
        filial = str(payload.filial)
        unidade = _UNIT_BY_FILIAL.get(filial)
        if not unidade:
            raise HTTPException(status_code=422, detail="Filial sem unidade Promax mapeada.")
        config = promax_jobs_service.get_pedido_digitacao_config()
        bloqueio = _bloqueio_payload(config, context)
        if bloqueio["bloqueado"] and not bloqueio["pode_ignorar_bloqueio"]:
            record_security_event(request, channel="api", event_type="admin_pedidos_create", decision="denied", reason=f"horario_bloqueio={bloqueio['horario_bloqueio']};filial={filial};cliente={payload.cliente}")
            raise HTTPException(status_code=409, detail=bloqueio["mensagem"])
        # Instalações ainda rodando com a configuração anterior não tinham a
        # coluna própria. A lista separada passa a valer assim que a migração
        # local cria e devolve ``motivos_bonificacao``.
        motivos_permitidos = config.get("motivos_bonificacao", config.get("motivos", [])) if payload.operacao == "2" else config.get("motivos", [])
        if payload.motivo_digitacao not in set(motivos_permitidos):
            tipo = "bonificação" if payload.operacao == "2" else "venda"
            raise HTTPException(status_code=422, detail=f"O motivo escolhido não está liberado para {tipo} no gerencial de pedidos.")
        limits_by_product = {str(item.get("produto")): int(item.get("limite") or 0) for item in config.get("limites_por_produto") or []}
        for item in payload.itens:
            limit = limits_by_product.get(item.produto, int(config["max_caixas_por_produto"]))
            if item.quantidade > limit:
                raise HTTPException(status_code=422, detail=f"Produto {item.produto}: máximo de {limit:,} caixa(s) por pedido.")
        escopo = escopo_do_contexto(context)
        cliente = _load_authorized_client(
            dclientes_query_service,
            filial=filial,
            cliente=payload.cliente,
            escopo=escopo,
        )
        inadimplencia = _load_inadimplencia(
            inadimplencia_query_service,
            filial=filial,
            cliente=payload.cliente,
            escopo=escopo,
        )
        liberacao = liberacao_do_cliente(filial, payload.cliente) if inadimplencia["bloqueado"] else None
        liberacao_geral = bool(inadimplencia["bloqueado"] and config.get("liberar_todos_inadimplentes", False))
        if inadimplencia["bloqueado"] and not liberacao and not liberacao_geral:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Cliente possui títulos em aberto. "
                    "A digitação de pedido está bloqueada até a regularização."
                ),
            )
        vendedor = str(cliente.vendedor or "").strip()
        if not vendedor:
            raise HTTPException(status_code=422, detail="Cliente sem vendedor/setor na dClientes. O pedido não foi enviado.")
        if payload.cond_pagto:
            catalogo_condicoes = _load_promax_conditions_catalog(unidade, promax_jobs_service)
            # Dinheiro é uma exceção operacional: pode ser usado mesmo antes
            # da consulta do catálogo Promax terminar.
            if not catalogo_condicoes["condicoes"] and payload.cond_pagto != "2":
                raise HTTPException(
                    status_code=409,
                    detail="A lista de condições desta filial ainda não foi retornada pelo Promax. Mantenha a condição padrão do cliente.",
                )
            codigos_liberados = {
                item["codigo"]
                for item in _allowed_payment_conditions(
                    catalogo_condicoes["condicoes"],
                    str(cliente.cond_pag_atual or ""),
                )
            }
            if payload.cond_pagto not in codigos_liberados:
                faixa = _payment_condition_range(str(cliente.cond_pag_atual or ""))
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"Condição {payload.cond_pagto} não é permitida para este cliente. "
                        f"{_payment_condition_message(str(cliente.cond_pag_atual or ''), faixa, True)}"
                    ),
                )
        if payload.operacao == "1" and payload.cond_pagto != "2":
            condicao = payload.cond_pagto or str(cliente.cond_pag_atual or "").strip()
            if condicao_fora_da_lista(condicao, _load_promax_conditions_catalog(unidade, promax_jobs_service)["condicoes"]):
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"A condição {condicao}{'' if payload.cond_pagto else ', padrão deste cliente,'} não está liberada nesta filial no Promax. "
                        "Escolha outra condição de pagamento, por exemplo Dinheiro (2), ou peça a correção do cadastro do cliente."
                    ),
                )
        produtos = [item.produto for item in payload.itens]
        if len(set(produtos)) != len(produtos):
            raise HTTPException(status_code=422, detail="Não inclua o mesmo produto duas vezes no pedido.")
        try:
            estoque = cora_estoque_query_service.availability(
                filial=filial,
                products=[{"produto": item.produto, "quantidade": item.quantidade} for item in payload.itens],
            )
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="Não foi possível consultar a grade de estoque. O pedido não foi enviado por segurança.") from exc
        if not estoque.get("ready"):
            raise HTTPException(status_code=409, detail="Não existe grade Stock_Product atualizada para esta filial. Importe o relatório do Cora antes de digitar pedidos.")
        # 600 retornável: digitado em dúzias, só sai em caixa (2 dúzias). Venda e bonificação.
        produtos_da_grade = estoque.get("produtos") or {}
        for item in payload.itens:
            dados = produtos_da_grade.get(item.produto) or {}
            if exige_caixa_fechada(str(dados.get("descricao") or ""), str(dados.get("unidade") or "")) and item.quantidade % DUZIAS_POR_CAIXA:
                raise HTTPException(status_code=422, detail=mensagem_caixa_fechada(item.produto, str(dados.get("descricao") or ""), item.quantidade))
        if not estoque.get("ok"):
            detalhes = []
            for item in estoque.get("indisponiveis", []):
                produto = str(item.get("produto") or "")
                motivo = str(item.get("motivo") or "indisponível")
                saldo = item.get("saldo_disponivel")
                detalhes.append(f"{produto}: {motivo}{f' Saldo: {saldo}.' if saldo is not None else ''}")
            raise HTTPException(
                status_code=409,
                detail="Pedido bloqueado pela grade de estoque atual. " + " ".join(detalhes[:8]),
            )
        pedido = {
            "ref": f"painel-{context.get('user_id') or 'admin'}-{filial}-{payload.cliente}",
            # Cada envio é um novo pedido. O mapa é apenas uma referência interna
            # para o Promax e não é escolhido nem exposto ao vendedor.
            "mapa": "NOVO1",
            "vendedor": vendedor,
            "gv": str(getattr(cliente, "gv", "") or ""),
            "cliente": payload.cliente,
            "cond_pagto": payload.cond_pagto,
            "motivo_digitacao": payload.motivo_digitacao,
            "operacao": payload.operacao,
            # Quem liberou o cliente bloqueado na 12.06.01, para a auditoria do pedido.
            "liberacao_inadimplencia": "Liberação geral" if liberacao_geral else (liberacao["liberado_por"] if liberacao else ""),
            "itens": [{"produto": item.produto, "quantidade": item.quantidade, "preco": item.preco} for item in payload.itens],
        }
        job = promax_jobs_service.enqueue_job(
            job_type="digitacao_030104",
            payload={"operation": "digitacao_030104", "unidade": unidade, "target_worker_id": payload.target_worker_id, "digitacao": {"unidade": unidade, "pedidos": [pedido]}},
            priority=80,
            created_by=_pedido_created_by(context),
        )
        record_security_event(request, channel="api", event_type="admin_pedidos_create", decision="allowed", reason=f"filial={filial};cliente={payload.cliente};motivo={payload.motivo_digitacao};operacao={payload.operacao};itens={len(payload.itens)}")
        record_action(request, context, "enviar_pedido", filial=filial, cliente=payload.cliente, vendedor=vendedor, motivo=payload.motivo_digitacao, operacao=payload.operacao, itens=len(payload.itens), job_id=str(job.get("id") or ""))
        return {"ok": True, "job": job, "cliente": _client_payload(cliente), "unidade": unidade}

    return router


def _bloqueio_payload(config: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any]:
    """Situação do horário de bloqueio para quem está logado.

    Administradores e quem tem ``pedidos_fora_horario`` não são bloqueados: o
    escritório ainda pode lançar um pedido urgente depois do horário.
    """
    return {
        **situacao_bloqueio(str(config.get("horario_bloqueio") or ""), horario_abertura=str(config.get("horario_abertura") or "")),
        "pode_ignorar_bloqueio": tem_permissao(context, "pedidos_fora_horario"),
        "pode_bonificar": tem_permissao(context, "pedidos_bonificacao"),
    }


def _pedido_created_by(context: Mapping[str, Any]) -> str:
    return str(context.get("username") or context.get("user_id") or "painel")


def _pedido_pode_refazer(job: Mapping[str, Any], pedido: Mapping[str, Any]) -> bool:
    if str(job.get("status") or "").lower() not in {"failed", "partial_success"}:
        return False
    result = job.get("result") if isinstance(job.get("result"), Mapping) else {}
    metadata = result.get("metadata") if isinstance(result.get("metadata"), Mapping) else {}
    entries = metadata.get("pedidos") if isinstance(metadata.get("pedidos"), list) else []
    ref = str(pedido.get("ref") or "")
    return not any(isinstance(item, Mapping) and (not ref or str(item.get("ref") or "") == ref) and (str(item.get("status") or "").lower() == "salvo" or bool(item.get("pedido"))) for item in entries)


def _pedido_execution_detail(result: Mapping[str, Any], pedido: Mapping[str, Any]) -> str:
    """Retorna a causa do Promax para o pedido, quando ela estiver disponível."""
    metadata = result.get("metadata") if isinstance(result.get("metadata"), Mapping) else {}
    results = metadata.get("pedidos") if isinstance(metadata.get("pedidos"), list) else []
    expected_ref = str(pedido.get("ref") or "").strip()
    for item in results:
        if not isinstance(item, Mapping):
            continue
        if expected_ref and str(item.get("ref") or "").strip() != expected_ref:
            continue
        detail = str(item.get("motivo") or item.get("erro") or item.get("mensagem") or "").strip()
        if not detail:
            continue
        detail = detail.replace("Adicionar item: Promax respondeu", "").strip()
        detail = detail.replace("\\n", " ").replace("\n", " ").replace("\\", " ")
        detail = " ".join(detail.strip(" []'").split())
        return detail
    return ""


def _item_total(item: Mapping[str, Any]) -> Decimal:
    raw_price = str(item.get("preco") or "0").strip().replace("R$", "").replace(" ", "")
    if "," in raw_price and "." in raw_price:
        raw_price = raw_price.replace(".", "").replace(",", ".") if raw_price.rfind(",") > raw_price.rfind(".") else raw_price.replace(",", "")
    else:
        raw_price = raw_price.replace(",", ".")
    try:
        return Decimal(raw_price or "0") * Decimal(int(item.get("quantidade") or 0))
    except (InvalidOperation, ValueError):
        return Decimal("0")


def _group_count(rows: Sequence[Mapping[str, Any]], key: str) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    for row in rows:
        label = str(row.get(key) or "Sem informação")
        counts[label] = counts.get(label, 0) + 1
    return [{"label": label, "value": value} for label, value in sorted(counts.items(), key=lambda item: (-item[1], item[0]))]


def _filter_values(rows: Sequence[Mapping[str, Any]], key: str) -> list[str]:
    return sorted({str(row.get(key) or "").strip() for row in rows if str(row.get(key) or "").strip()})


def _group_count_by_day(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    for row in rows:
        day = str(row.get("dia") or "")
        if len(day) == 10:
            counts[day] = counts.get(day, 0) + 1
    return [{"date": day, "value": value} for day, value in sorted(counts.items())]


def _load_authorized_client(
    service: Any,
    *,
    filial: str,
    cliente: str,
    escopo: EscopoClientes,
) -> Any:
    try:
        rows = service.search_by_registration(
            str(filial), str(cliente), allowed_sectors=escopo.allowed_sectors, allowed_gv_vdes=escopo.allowed_gv_vdes
        )
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=422 if isinstance(exc, ValueError) else 503, detail=str(exc)) from exc
    if not rows:
        raise HTTPException(status_code=403, detail="Cliente não encontrado na carteira autorizada para este usuário.")
    return rows[0]


def _load_inadimplencia(
    service: Any,
    *,
    filial: str,
    cliente: str,
    escopo: EscopoClientes,
) -> dict[str, Any]:
    try:
        rows = service.search_by_registration(
            str(filial), str(cliente), allowed_sectors=escopo.allowed_sectors, allowed_gv_vdes=escopo.allowed_gv_vdes, limit=50
        )
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(
            status_code=503 if isinstance(exc, RuntimeError) else 422,
            detail=(
                "Não foi possível validar a inadimplência na 12.06.01. "
                "O pedido não foi enviado por segurança."
            ),
        ) from exc
    titles = [
        {
            "nota_fiscal": str(row.nota_fiscal or ""),
            "vencimento": str(row.data_vencimento or ""),
            "valor_pendente": str(row.valor_pendente or ""),
            "dias": str(row.dias or ""),
        }
        for row in rows
    ]
    return {
        "bloqueado": bool(titles),
        "quantidade_titulos": len(titles),
        "titulos": titles,
    }


def _filiais_permitidas(escopo: EscopoClientes) -> list[dict[str, str]]:
    """Filiais que a carteira alcança (setores, GVs ou operações), com o nome da dRevendas."""
    alcancadas = escopo.filiais_alcancadas()
    codigos = [codigo for codigo in _UNIT_BY_FILIAL if alcancadas is None or codigo in alcancadas]
    return [{"codigo": codigo, "nome": FILIAL_LABELS.get(codigo) or f"Filial {codigo}"} for codigo in codigos]


def _client_payload(row: Any) -> dict[str, str]:
    return {
        "filial": str(row.filial),
        "cliente": str(row.cod_pdv),
        "nome": str(row.nome_fantasia or row.razao_social),
        "razao_social": str(row.razao_social),
        "cidade": str(row.cidade),
        "telefone": str(row.telefone),
        "dia_visita": str(row.dia_visita),
        "vendedor": str(row.vendedor),
        "gv": str(getattr(row, "gv", "") or ""),
        "cond_pagto": str(row.cond_pag_atual),
        "status": str(row.status),
        "limite_credito": str(row.limite_credito),
        "total_pendente": str(row.total_pendente),
        "comodatos_pendentes": str(row.total_comodatos_pendentes),
        "atualizado_em": str(row.ultima_atualizacao_tabela),
    }


def _load_promax_conditions_catalog(unidade: str, jobs_service: Any | None = None) -> dict[str, Any]:
    """Obtém a lista retornada pelo robô, persistida no resultado mais recente da 03.01.04."""
    if jobs_service is not None:
        try:
            for job in jobs_service.list_jobs(limit=500):
                if str(job.get("job_type") or "") != "digitacao_030104":
                    continue
                payload = job.get("payload") if isinstance(job.get("payload"), Mapping) else {}
                digitacao = payload.get("digitacao") if isinstance(payload, Mapping) else {}
                if not isinstance(digitacao, Mapping):
                    digitacao = {}
                if str(digitacao.get("unidade") or payload.get("unidade") or "") != unidade:
                    continue
                result = job.get("result") if isinstance(job.get("result"), Mapping) else {}
                metadata = result.get("metadata") if isinstance(result, Mapping) else {}
                catalogo = metadata.get("catalogo") if isinstance(metadata, Mapping) else None
                parsed = _normalize_conditions_catalog(catalogo, updated_at=str(job.get("finished_at") or "") or None)
                if parsed["condicoes"]:
                    return parsed
        except Exception:
            # A indisponibilidade do histórico não deve impedir o uso da condição padrão.
            pass

    # Fallback para o host Windows: o mesmo arquivo é gravado pelo robô no fim da leitura.
    driver_dir = Path(
        os.environ.get("PROMAX_DRIVER_DIR")
        or Path(__file__).resolve().parents[2] / "promax-web-driver"
    ).expanduser()
    path = driver_dir / "data" / "catalogos" / f"030104_condicoes_{unidade}.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {
            "condicoes": [],
            "atualizado_em": None,
            "disponivel": False,
            "mensagem": "O robô ainda não retornou a lista de condições desta unidade.",
        }
    except (OSError, json.JSONDecodeError):
        return {
            "condicoes": [],
            "atualizado_em": None,
            "disponivel": False,
            "mensagem": "A lista de condições retornada pelo robô está inválida.",
        }
    return _normalize_conditions_catalog(raw)


def _normalize_conditions_catalog(raw: Any, *, updated_at: str | None = None) -> dict[str, Any]:
    rows = raw.get("condicoes") if isinstance(raw, Mapping) else None
    conditions: list[dict[str, str]] = []
    seen: set[str] = set()
    if isinstance(rows, list):
        for item in rows:
            if not isinstance(item, Mapping):
                continue
            code = str(item.get("codigo") or "").strip()
            description = str(item.get("descricao") or "").strip()
            if not code.isdigit() or code in seen:
                continue
            seen.add(code)
            conditions.append({"codigo": code, "descricao": description})
    conditions.sort(key=lambda item: (int(item["codigo"]), item["descricao"]))
    return {
        "condicoes": conditions,
        "atualizado_em": updated_at or (str(raw.get("lido_em") or "") or None if isinstance(raw, Mapping) else None),
        "disponivel": bool(conditions),
        "mensagem": "" if conditions else "O robô não retornou condições válidas para esta unidade.",
    }


def _payment_condition_range(client_condition: str) -> tuple[int, int] | None:
    """Retorna as condições permitidas na mesma família até a condição atual.

    Exemplo: condição 605 permite de 601 a 605; 715 permite de 701 a 715.
    O valor vazio continua mantendo o padrão do cliente no Promax.
    """
    value = str(client_condition or "").strip()
    if not value.isdigit() or len(value) < 3:
        return None
    numeric = int(value)
    family_start = (numeric // 100) * 100 + 1
    return family_start, numeric


def _allowed_payment_conditions(
    catalog: Sequence[Mapping[str, Any]],
    client_condition: str,
) -> list[dict[str, str]]:
    allowed_range = _payment_condition_range(client_condition)
    start, end = allowed_range or (0, -1)
    conditions = {
        str(item.get("codigo") or "").strip(): str(item.get("descricao") or "").strip()
        for item in catalog
        if str(item.get("codigo") or "").strip().isdigit()
        and start <= int(str(item.get("codigo") or "").strip()) <= end
    }
    # Condição 2 = Dinheiro. É liberada para todos os clientes, fora da
    # família de prazo do cliente, e permanece disponível sem catálogo.
    conditions["2"] = next(
        (
            str(item.get("descricao") or "").strip() or "Dinheiro"
            for item in catalog
            if str(item.get("codigo") or "").strip() == "2"
        ),
        "Dinheiro",
    )
    # A condição cadastrada é segura por definição e precisa ficar visível
    # mesmo se o catálogo do Promax estiver desatualizado ou incompleto.
    current = str(client_condition).strip()
    if current:
        conditions.setdefault(current, "Condição atual do cliente")
    return [
        {"codigo": code, "descricao": description}
        for code, description in sorted(conditions.items(), key=lambda item: int(item[0]))
    ]


def _payment_condition_range_payload(value: tuple[int, int] | None) -> dict[str, str] | None:
    if value is None:
        return None
    start, end = value
    return {"de": str(start), "ate": str(end)}


def _payment_condition_message(
    client_condition: str,
    allowed_range: tuple[int, int] | None,
    catalog_available: bool,
) -> str:
    if allowed_range is None:
        return (
            f"A condição atual do cliente ({client_condition or 'não informada'}) não possui alternativas inferiores "
            "na mesma família. A condição 2 (Dinheiro) continua liberada."
        )
    start, end = allowed_range
    if not catalog_available:
        return f"A condição padrão é {client_condition}. A lista do Promax ainda não está disponível para liberar {start} a {end}; Dinheiro (2) está liberado."
    return f"Condição padrão {client_condition}. São permitidas as alternativas de {start} a {end} e Dinheiro (2)."
