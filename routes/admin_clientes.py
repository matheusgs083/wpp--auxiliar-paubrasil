"""Pesquisa e ficha de clientes; acesso pela aba Clientes ou pela Rota Financeira."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response

from bot_api.commercial_scope import normalize_numeric_code
from bot_api.services.clientes_escopo import EscopoClientes, escopo_do_contexto, telefone_discagem, telefone_whatsapp, telefones_contato
from bot_api.services.clientes_fontes import (
    _cadastro_completo,
    _carregar_boletos,
    _carregar_comodatos,
    _carregar_titulos,
    _cruzar_titulos_boletos,
    _decimal,
    _dinheiro,
    _inteiro,
    _so_digitos,
    situacao_vencimento,
)
from bot_api.services.panel_escopo import filiais_liberadas, tem_permissao
from bot_api.services.ficha_cliente_blocos import BLOCOS, ClienteAutorizado, Fontes, cabecalho, montar_bloco

FEATURE_CLIENTES = "cliente"
# A Rota Financeira abre o detalhe e o PDF do boleto por estes mesmos endpoints.
FEATURE_ROTA_FINANCEIRA = "rota_financeira"
# O Monitoramento pesquisa e abre a ficha dos clientes das operações do usuário.
FEATURE_MONITORAMENTO = "monitoramento"
LIMITE_RESULTADOS = 10
FILTROS_VALIDOS = ("pendencia", "vencidos", "boleto", "comodato")
MENSAGEM_FORA_DA_CARTEIRA = "Cliente não encontrado na carteira autorizada para este usuário."


def create_admin_clientes_router(
    *,
    require_admin_panel_auth: Callable[..., dict[str, Any]],
    require_admin_panel_feature: Callable[[dict[str, Any] | None, str], None],
    dclientes_query_service: Any,
    inadimplencia_query_service: Any,
    comodatos_query_service: Any | None,
    boletos_query_service: Any | None,
    record_security_event: Callable[..., None],
    record_admin_panel_action: Callable[..., None] | None = None,
    prazo_limite_query_service: Any | None = None,
    giro_vasilhame_service: Any | None = None,
    giro_equipamentos_service: Any | None = None,
    documentacao_pendente_query_service: Any | None = None,
    coordenadas_012012_service: Any | None = None,
    compras_030237_service: Any | None = None,
    devolucoes_justificativas_service: Any | None = None,
    dcondicoes_import_service: Any | None = None,
    payip_cobrancas_service: Any | None = None,
    payip_documentos_service: Any | None = None,
    hoje: Callable[[], date] = date.today,
) -> APIRouter:
    router = APIRouter()
    fontes = Fontes(
        dclientes=dclientes_query_service,
        inadimplencia=inadimplencia_query_service,
        boletos=boletos_query_service,
        comodatos=comodatos_query_service,
        prazo_limite=prazo_limite_query_service,
        giro_vasilhame=giro_vasilhame_service,
        giro_equipamentos=giro_equipamentos_service,
        documentacao=documentacao_pendente_query_service,
        coordenadas=coordenadas_012012_service,
        compras=compras_030237_service,
        justificativas=devolucoes_justificativas_service,
        condicoes=dcondicoes_import_service,
        payip=payip_cobrancas_service,
    )

    def autenticar(
        request: Request,
        authorization: str | None,
        x_api_token: str | None,
        x_admin_token: str | None,
        *,
        aceita_rota_financeira: bool = False,
    ) -> tuple[dict[str, Any], EscopoClientes]:
        context = require_admin_panel_auth(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        try:
            require_admin_panel_feature(context, FEATURE_CLIENTES)
            # A aba Clientes permite consultar qualquer carteira, inclusive a ficha.
            return context, EscopoClientes(irrestrito=True)
        except HTTPException:
            escopo = _escopo_monitoramento(context)
            if escopo is not None:
                return context, escopo
            if not aceita_rota_financeira:
                raise
            require_admin_panel_feature(context, FEATURE_ROTA_FINANCEIRA)
            return context, escopo_do_contexto(context)

    def registrar_acao(request: Request, context: Mapping[str, Any], acao: str, **metadata: Any) -> None:
        if record_admin_panel_action:
            record_admin_panel_action(request=request, context=context, module="clientes", action=acao, metadata=metadata)

    def cliente_autorizado(request: Request, escopo: EscopoClientes, filial: str, cliente: str, evento: str) -> Any:
        if not escopo.permite_filial(filial):
            negar(request, evento, filial, cliente)
        try:
            rows = dclientes_query_service.search_by_registration(str(filial), str(cliente), allowed_sectors=escopo.allowed_sectors, allowed_gv_vdes=escopo.allowed_gv_vdes)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="Cadastro de clientes indisponível no momento. Tente de novo em instantes.") from exc
        if not rows:
            negar(request, evento, filial, cliente)
        return rows[0]

    def negar(request: Request, evento: str, filial: str, cliente: str) -> None:
        record_security_event(request, channel="api", event_type=evento, decision="denied", reason=f"filial={filial};cliente={cliente};fora_da_carteira")
        raise HTTPException(status_code=403, detail=MENSAGEM_FORA_DA_CARTEIRA)

    @router.get("/api/admin/clientes")
    def pesquisar_clientes(
        request: Request,
        busca: str = Query(min_length=2, max_length=120),
        filial: str | None = Query(default=None, max_length=8),
        filtros: str | None = Query(default=None, max_length=80),
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context, escopo = autenticar(request, authorization, x_api_token, x_admin_token)
        filtros_ativos = _filtros(filtros)
        texto = str(busca).strip()
        digitos = re.sub(r"\D+", "", texto)
        filial_code = normalize_numeric_code(filial or "")
        try:
            # CPF/CNPJ (11 ou 14 dígitos, com ou sem pontuação). NB nunca chega a esse tamanho.
            if len(digitos) in (11, 14) and not re.search(r"[A-Za-zÀ-ÿ]", texto):
                rows = dclientes_query_service.search_by_document(digitos, allowed_sectors=escopo.allowed_sectors, allowed_gv_vdes=escopo.allowed_gv_vdes, limit=LIMITE_RESULTADOS, filial=filial_code or None)
            elif texto.isdigit():
                if not filial_code:
                    raise HTTPException(status_code=422, detail="Para buscar pelo NB, escolha a filial.")
                rows = dclientes_query_service.search_by_registration(filial_code, texto, allowed_sectors=escopo.allowed_sectors, allowed_gv_vdes=escopo.allowed_gv_vdes)
            else:
                rows = dclientes_query_service.search_by_fantasia(texto, allowed_sectors=escopo.allowed_sectors, allowed_gv_vdes=escopo.allowed_gv_vdes, limit=LIMITE_RESULTADOS, filial=filial_code or None)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="Cadastro de clientes indisponível no momento. Tente de novo em instantes.") from exc

        rows = [row for row in rows if escopo.permite_filial(str(row.filial))]
        if filial_code:
            rows = [row for row in rows if normalize_numeric_code(str(row.filial)) == filial_code]
        clientes = [_cliente_payload(row) for row in rows[:LIMITE_RESULTADOS]]

        # Vencidos e boleto exigem consulta por cliente: só roda quando o filtro é pedido,
        # e no máximo para os LIMITE_RESULTADOS clientes já autorizados.
        if {"vencidos", "boleto"} & set(filtros_ativos):
            for item in clientes:
                item["resumo"] = _resumo_rapido(item["filial"], item["cliente"], escopo, inadimplencia_query_service, boletos_query_service)
        clientes = [item for item in clientes if _passa_filtros(item, filtros_ativos)]

        record_security_event(request, channel="api", event_type="admin_clientes_busca", decision="allowed", reason=f"total={len(clientes)};filtros={','.join(filtros_ativos) or '-'}")
        return {"ok": True, "clientes": clientes, "total": len(clientes), "limite": LIMITE_RESULTADOS, "escopo": escopo.descricao(), "filtros": filtros_ativos}

    @router.get("/api/admin/clientes/{filial}/{cliente}")
    def ficha_cliente(
        request: Request,
        filial: str,
        cliente: str,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context, escopo = autenticar(request, authorization, x_api_token, x_admin_token, aceita_rota_financeira=True)
        registro = cliente_autorizado(request, escopo, filial, cliente, "admin_clientes_ficha")
        filial_code = normalize_numeric_code(str(registro.filial))
        cliente_code = normalize_numeric_code(str(registro.cod_pdv))

        financeiro = _carregar_titulos(inadimplencia_query_service, filial_code, cliente_code, escopo)
        boletos = _carregar_boletos(boletos_query_service, filial_code, cliente_code, escopo)
        comodatos = _carregar_comodatos(comodatos_query_service, filial_code, cliente_code, escopo)
        _cruzar_titulos_boletos(financeiro["titulos"], boletos["itens"])

        payload = _cliente_payload(registro)
        payload["cadastro"] = _cadastro_completo(dclientes_query_service, filial_code, cliente_code)
        kpis = _kpis(financeiro, boletos, comodatos)

        record_security_event(request, channel="api", event_type="admin_clientes_ficha", decision="allowed", reason=f"filial={filial_code};cliente={cliente_code}")
        registrar_acao(request, context, "consultar_ficha", filial=filial_code, cliente=cliente_code)
        return {"ok": True, "cliente": payload, "kpis": kpis, "financeiro": financeiro, "boletos": boletos, "comodatos": comodatos, "escopo": escopo.descricao()}

    @router.get("/api/admin/clientes/{filial}/{cliente}/cabecalho")
    def cabecalho_cliente(
        request: Request,
        filial: str,
        cliente: str,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context, escopo = autenticar(request, authorization, x_api_token, x_admin_token, aceita_rota_financeira=True)
        autorizado = _autorizado(cliente_autorizado(request, escopo, filial, cliente, "admin_clientes_ficha"), escopo)
        record_security_event(request, channel="api", event_type="admin_clientes_ficha", decision="allowed", reason=f"filial={autorizado.filial};cliente={autorizado.cliente}")
        registrar_acao(request, context, "consultar_ficha", filial=autorizado.filial, cliente=autorizado.cliente)
        return {"ok": True, "cliente": cabecalho(autorizado, fontes, _cliente_payload(autorizado.registro)), "escopo": escopo.descricao()}

    @router.get("/api/admin/clientes/{filial}/{cliente}/blocos/{bloco}")
    def bloco_cliente(
        request: Request,
        filial: str,
        cliente: str,
        bloco: str,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        if bloco not in BLOCOS:
            raise HTTPException(status_code=404, detail="Bloco desconhecido.")
        context, escopo = autenticar(request, authorization, x_api_token, x_admin_token, aceita_rota_financeira=True)
        # O escopo é conferido de novo em cada bloco: o navegador não guarda autorização.
        autorizado = _autorizado(cliente_autorizado(request, escopo, filial, cliente, "admin_clientes_bloco"), escopo)
        resultado = montar_bloco(bloco, autorizado, fontes, hoje=hoje())
        record_security_event(request, channel="api", event_type="admin_clientes_bloco", decision="allowed", reason=f"filial={autorizado.filial};cliente={autorizado.cliente};bloco={bloco}")
        return {"ok": True, **resultado}

    @router.get("/api/admin/clientes/{filial}/{cliente}/boletos/{nosso_numero}/pdf")
    def boleto_pdf(
        request: Request,
        filial: str,
        cliente: str,
        nosso_numero: str,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> Response:
        context, escopo = autenticar(request, authorization, x_api_token, x_admin_token, aceita_rota_financeira=True)
        registro = cliente_autorizado(request, escopo, filial, cliente, "admin_clientes_boleto_pdf")
        filial_code = normalize_numeric_code(str(registro.filial))
        cliente_code = normalize_numeric_code(str(registro.cod_pdv))
        alvo = _so_digitos(nosso_numero)
        if not alvo or boletos_query_service is None:
            raise HTTPException(status_code=404, detail="Boleto não encontrado para este cliente.")
        try:
            records = boletos_query_service.search_by_registration(
                filial=filial_code,
                cod_pdv=cliente_code,
                allowed_sectors=None,
                limit=20,
                include_pdf=True,
            )
        except Exception as exc:
            raise HTTPException(status_code=503, detail="Boletos indisponíveis no momento.") from exc
        record = next((item for item in records if _so_digitos(item.nosso_numero) == alvo), None)
        if record is None or not record.pdf_bytes:
            raise HTTPException(status_code=404, detail="Boleto não encontrado para este cliente.")
        record_security_event(request, channel="api", event_type="admin_clientes_boleto_pdf", decision="allowed", reason=f"filial={filial_code};cliente={cliente_code};nosso_numero={alvo}")
        registrar_acao(request, context, "abrir_boleto_pdf", filial=filial_code, cliente=cliente_code, nosso_numero=alvo)
        nome = f"boleto-{filial_code}-{cliente_code}-{alvo}.pdf"
        return Response(
            content=record.pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'inline; filename="{nome}"', "Cache-Control": "private, no-store"},
        )

    @router.get("/api/admin/clientes/{filial}/{cliente}/payip/{payment_id}")
    def payip_cobranca(
        request: Request,
        filial: str,
        cliente: str,
        payment_id: str,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        """Linha digitável, Pix e QR code de uma cobrança da PayIp (buscado só no clique)."""
        context, escopo = autenticar(request, authorization, x_api_token, x_admin_token, aceita_rota_financeira=True)
        registro = cliente_autorizado(request, escopo, filial, cliente, "admin_clientes_payip_cobranca")
        filial_code = normalize_numeric_code(str(registro.filial))
        cliente_code = normalize_numeric_code(str(registro.cod_pdv))
        if payip_cobrancas_service is None:
            raise HTTPException(status_code=404, detail="PayIp não configurada.")
        try:
            cobranca = payip_cobrancas_service.completa(filial_code, payment_id)
        except Exception as exc:
            codigo = getattr(exc, "status_code", 0)
            if codigo in (400, 404):
                raise HTTPException(status_code=404, detail="Cobrança não encontrada na PayIp.") from exc
            raise HTTPException(status_code=503, detail=f"PayIp indisponível agora: {exc}") from exc
        if normalize_numeric_code(str(cobranca.get("cliente_codigo") or "")) != cliente_code:
            negar(request, "admin_clientes_payip_cobranca", filial_code, cliente_code)
        from bot_api.services.payip_cobrancas_service import qr_imagem

        campos = ("payment_id", "nota_fiscal", "vencimento", "valor", "linha_digitavel", "codigo_barras", "pix_copia_cola", "qr_code_url", "tem_boleto")
        return {"ok": True, "cobranca": {**{c: cobranca.get(c) for c in campos}, "pix_qr_imagem": qr_imagem(cobranca.get("pix_copia_cola", ""))}}

    @router.get("/api/admin/clientes/{filial}/{cliente}/payip/{payment_id}/pdf")
    def payip_documento_pdf(
        request: Request,
        filial: str,
        cliente: str,
        payment_id: str,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> Response:
        """Documento de Cobrança (PDF) de uma cobrança da PayIp do cliente."""
        context, escopo = autenticar(request, authorization, x_api_token, x_admin_token, aceita_rota_financeira=True)
        registro = cliente_autorizado(request, escopo, filial, cliente, "admin_clientes_payip_pdf")
        filial_code = normalize_numeric_code(str(registro.filial))
        cliente_code = normalize_numeric_code(str(registro.cod_pdv))
        if payip_documentos_service is None:
            raise HTTPException(status_code=404, detail="PayIp não configurada.")
        try:
            cobranca, conteudo = payip_documentos_service.pdf_da_cobranca(filial_code, payment_id)
        except ValueError as exc:  # id inválido ou cobrança sem boleto/Pix
            raise HTTPException(status_code=404, detail=str(exc) or "Cobrança não encontrada.") from exc
        except Exception as exc:
            codigo = getattr(exc, "status_code", 0)
            if codigo in (400, 404):
                raise HTTPException(status_code=404, detail="Cobrança não encontrada na PayIp.") from exc
            raise HTTPException(status_code=503, detail=f"PayIp indisponível agora: {exc}") from exc
        # A cobrança precisa ser deste cliente: o id vem do navegador.
        if normalize_numeric_code(str(cobranca.get("cliente_codigo") or "")) != cliente_code:
            negar(request, "admin_clientes_payip_pdf", filial_code, cliente_code)
        nf = _so_digitos(cobranca.get("nota_fiscal")) or "sem-nf"
        record_security_event(request, channel="api", event_type="admin_clientes_payip_pdf", decision="allowed", reason=f"filial={filial_code};cliente={cliente_code};nf={nf}")
        registrar_acao(request, context, "abrir_documento_payip", filial=filial_code, cliente=cliente_code, nota_fiscal=nf)
        return Response(
            content=conteudo,
            media_type="application/pdf",
            headers={"Content-Disposition": f'inline; filename="documento-cobranca-{filial_code}-{cliente_code}-{nf}.pdf"', "Cache-Control": "private, no-store"},
        )

    return router


def _autorizado(registro: Any, escopo: EscopoClientes) -> ClienteAutorizado:
    return ClienteAutorizado(
        filial=normalize_numeric_code(str(registro.filial)),
        cliente=normalize_numeric_code(str(registro.cod_pdv)),
        registro=registro,
        escopo=escopo,
    )


def _kpis(financeiro: Mapping[str, Any], boletos: Mapping[str, Any], comodatos: Mapping[str, Any]) -> dict[str, Any]:
    titulos = financeiro.get("titulos") or []
    total = sum((_decimal(t["valor_pendente"]) for t in titulos), Decimal("0"))
    vencidos = [t for t in titulos if t["situacao"] == "vencido"]
    total_vencido = sum((_decimal(t["valor_pendente"]) for t in vencidos), Decimal("0"))
    futuros = sorted((t for t in titulos if t["dias"] is not None and t["dias"] >= 0), key=lambda t: t["dias"])
    return {
        "titulos": len(titulos),
        "total_pendente": _dinheiro(total),
        "titulos_vencidos": len(vencidos),
        "total_vencido": _dinheiro(total_vencido),
        "proximo_vencimento": futuros[0]["vencimento"] if futuros else "",
        "boletos_disponiveis": len(boletos.get("itens") or []),
        "comodatos": len(comodatos.get("itens") or []),
        "saldo_material": comodatos.get("saldo_total") or "0",
    }


def _resumo_rapido(filial: str, cliente: str, escopo: EscopoClientes, inadimplencia: Any, boletos: Any | None) -> dict[str, Any]:
    resumo: dict[str, Any] = {"vencidos": None, "boletos": None}
    try:
        rows = inadimplencia.search_by_registration(filial, cliente, allowed_sectors=escopo.allowed_sectors, allowed_gv_vdes=escopo.allowed_gv_vdes, limit=100)
        resumo["vencidos"] = sum(1 for row in rows if situacao_vencimento(_inteiro(row.dias)) == "vencido")
    except Exception:
        pass
    if boletos is not None:
        try:
            resumo["boletos"] = len(boletos.search_by_registration(filial=filial, cod_pdv=cliente, allowed_sectors=None, limit=20, include_pdf=False))
        except Exception:
            pass
    return resumo


def _passa_filtros(item: Mapping[str, Any], filtros: Sequence[str]) -> bool:
    resumo = item.get("resumo") or {}
    for filtro in filtros:
        if filtro == "pendencia" and not item["tem_pendencia"]:
            return False
        if filtro == "comodato" and not item["tem_comodato"]:
            return False
        if filtro == "vencidos" and not (resumo.get("vencidos") or 0):
            return False
        if filtro == "boleto" and not (resumo.get("boletos") or 0):
            return False
    return True


def _escopo_monitoramento(context: Mapping[str, Any]) -> EscopoClientes | None:
    """Operações de quem tem o Monitoramento; ``None`` quando a pessoa não tem a aba."""
    if not tem_permissao(context, FEATURE_MONITORAMENTO):
        return None
    liberadas = filiais_liberadas(context)
    if liberadas is None:
        return EscopoClientes(irrestrito=True)
    return EscopoClientes(irrestrito=False, filiais=tuple(sorted(liberadas))) if liberadas else None


def _filtros(valor: str | None) -> list[str]:
    pedidos = [item.strip().lower() for item in str(valor or "").split(",") if item.strip()]
    return [item for item in FILTROS_VALIDOS if item in pedidos]


def _cliente_payload(row: Any) -> dict[str, Any]:
    telefone = str(row.telefone or "")
    comodatos = _inteiro(row.total_comodatos_pendentes) or 0
    pendente = _decimal(row.total_pendente)
    return {
        "filial": normalize_numeric_code(str(row.filial)),
        "cliente": normalize_numeric_code(str(row.cod_pdv)),
        "nome": str(row.nome_fantasia or row.razao_social or ""),
        "razao_social": str(row.razao_social or ""),
        "cidade": str(row.cidade or ""),
        "telefone": telefone,
        "telefone_whatsapp": telefone_whatsapp(telefone),
        "telefone_discagem": telefone_discagem(telefone),
        "telefones": telefones_contato(telefone),
        "dia_visita": str(row.dia_visita or ""),
        "setor": str(row.vendedor or ""),
        "gv": str(getattr(row, "gv", "") or ""),
        "status": str(row.status or ""),
        "cond_pagto": str(row.cond_pag_atual or ""),
        "limite_credito": str(row.limite_credito or ""),
        "total_pendente": str(row.total_pendente or ""),
        "comodatos_pendentes": comodatos,
        "tem_pendencia": pendente > 0,
        "tem_comodato": comodatos > 0,
        "atualizado_em": str(row.ultima_atualizacao_tabela or ""),
    }
