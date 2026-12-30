"""Rotas do BEES Deliver lidas pelo robô (``bees-web-driver``), já no formato do painel.

O robô manda a resposta do portal; aqui ficam só os campos que a tela usa. Do cliente ficam
o contato e as notas; dados do motorista e do aparelho (telefone, token, CPF) não são gravados.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from bot_api.commercial_scope import normalize_numeric_code

FUSO_LOCAL = timezone(timedelta(hours=-3))

# status do BEES -> (texto, tom da etiqueta, conta como visita encerrada)
STATUS_VISITA: dict[str, tuple[str, str, bool]] = {
    "CONCLUDED": ("Concluída", "ok", True),
    "PARTIALLY_CONCLUDED": ("Concluída em parte", "warn", True),
    "UNFULFILLED": ("Não entregue", "err", True),
    "NOT_CONCLUDED": ("Não entregue", "err", True),
    "RESCHEDULED": ("Reagendada", "warn", True),
    "POSTPONED": ("Adiada", "warn", False),
    "WAITING_MODULATION": ("Aguardando tratativa", "warn", False),
    "IN_TREATMENT": ("Em tratativa", "warn", False),
    "DELIVERY_STARTED": ("Entregando agora", "info", False),
    "ON_THE_WAY": ("A caminho", "info", False),
    "NOT_STARTED": ("Pendente", "neutral", False),
    "PENDING": ("Pendente", "neutral", False),
}


def normalizar_rota(resumo: Mapping[str, Any], detalhe: Mapping[str, Any] | None, documentos: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """Uma rota do portal (lista + visitas + notas). ``None`` sem número de mapa."""
    mapa = normalize_numeric_code(str(resumo.get("displayId") or ""))
    if not mapa:
        return None
    visitas = _dict(resumo.get("visitsAmount"))
    pendencias = _dict(resumo.get("documentPendencies"))
    detalhe = _dict(detalhe)
    aparelho = _dict(detalhe.get("deviceInformation"))
    clientes: dict[str, dict[str, Any]] = {}
    for viagem in _lista(detalhe.get("trips")):
        for ordem, visita in enumerate(_lista(viagem.get("visits")), start=1):
            nb = normalize_numeric_code(str(visita.get("accountExternalId") or ""))
            if nb:
                clientes[nb] = _visita(visita, ordem)
    for nb, extra in _notas_por_cliente(documentos).items():
        clientes.setdefault(nb, _visita({}, 9999)).update(extra)
    return {
        "mapa": mapa,
        "motorista": str(resumo.get("driverName") or "").strip(),
        "placa": str(_dict(resumo.get("vehicle")).get("licensePlate") or "").strip(),
        "status": str(resumo.get("status") or ""),
        "inicio": hora_local(resumo.get("actualStartTimestamp")),
        "fim": hora_local(resumo.get("actualEndTimestamp")),
        "visitas_total": _inteiro(visitas.get("total")),
        "visitas_concluidas": _inteiro(visitas.get("concluded")),
        "visitas_nao_entregues": _inteiro(visitas.get("unfulfilled")),
        "visitas_reagendadas": _inteiro(visitas.get("rescheduled")) + _inteiro(visitas.get("postponed")),
        "raio_percentual": _numero(resumo.get("radiusAdherencePercentage")),
        "pendente_valor": _numero(pendencias.get("totalAmount")),
        "pendente_hl": _numero(pendencias.get("volumeHectoliters")),
        "ultimo_evento": hora_local(detalhe.get("lastUpdateTimestamp") or resumo.get("lastUpdateTimestamp")),
        "bateria": _numero(aparelho.get("batteryLevel")),
        "gps": aparelho.get("gpsEnabled") if isinstance(aparelho.get("gpsEnabled"), bool) else None,
        "detalhada": bool(clientes),
        "clientes": clientes,
    }


def _visita(visita: Mapping[str, Any], ordem: int) -> dict[str, Any]:
    status = str(visita.get("status") or "").upper()
    texto, tom, encerrada = STATUS_VISITA.get(status, (status.replace("_", " ").capitalize() or "Sem status", "neutral", False))
    etiquetas = _dict(visita.get("tags"))
    fora = etiquetas.get("outOfRadius")
    return {
        "ordem": ordem,
        "nome": str(visita.get("accountName") or "").strip(),
        "status": status,
        "status_texto": texto,
        "tom": tom,
        "encerrada": encerrada,
        "chegada": hora_local(visita.get("arrivedAt")),
        "previsao": hora_local(visita.get("arrivesAt")) if not visita.get("arrivedAt") else "",
        "minutos": _numero(visita.get("actualDeliveryTime")),
        "minutos_previstos": _numero(visita.get("expectedDeliveryTime")),
        # O portal só sabe dizer se foi dentro do raio depois que a visita aconteceu.
        "dentro_do_raio": (not fora) if isinstance(fora, bool) and visita.get("arrivedAt") else None,
        "pendente": _numero(visita.get("totalPending")),
        "cliente_novo": bool(etiquetas.get("newAccount")),
    }


def _notas_por_cliente(documentos: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    saida: dict[str, dict[str, Any]] = {}
    for viagem in _lista(_dict(documentos).get("trips")):
        for visita in _lista(viagem.get("visits")):
            conta = _dict(visita.get("account"))
            nb = normalize_numeric_code(str(conta.get("accountExternalId") or ""))
            if not nb:
                continue
            dono = _dict(conta.get("owner"))
            item = saida.setdefault(nb, {
                "nome": str(conta.get("displayName") or conta.get("name") or "").strip(),
                "proprietario": " ".join(str(dono.get(k) or "").strip() for k in ("firstName", "lastName")).strip(),
                "telefone": str(dono.get("phone") or "").strip(),
                "vendedor": str(_dict(conta.get("salesRepresentative")).get("name") or "").strip(),
                "notas": [],
            })
            item["notas"].extend(_nota(d) for d in _lista(visita.get("documents")) if d.get("externalId"))
    return saida


def _nota(doc: Mapping[str, Any]) -> dict[str, Any]:
    # externalId: "<centro>-<nota>-<série>"
    partes = str(doc.get("externalId") or "").split("-")
    ultimo = next(iter(_lista(doc.get("updates"))), {})
    motivo = str(ultimo.get("reason") or "").strip()
    return {
        "nota": normalize_numeric_code(partes[1]) if len(partes) > 1 else "",
        "serie": partes[2] if len(partes) > 2 else "",
        "chave": "".join(ch for ch in str(doc.get("accessKey") or "") if ch.isdigit()),
        "tipo": str(doc.get("type") or ""),
        "status": str(doc.get("status") or "").upper(),
        "motivo": "" if ultimo.get("reasonId") == "NOT_DEFINED" else motivo,
        "total": _numero(doc.get("total")) or 0.0,
        "forma": str(doc.get("paymentType") or "").upper(),
        "recebido": doc.get("paymentCollected") is True,
        "itens": [_item(i) for i in _lista(doc.get("items"))],
    }


def _item(item: Mapping[str, Any]) -> dict[str, Any]:
    # A quantidade do BEES já é em caixas ("Caixa Com 12 Unidades"); só "1 Unidade" é avulso.
    embalagem = re.search(r"\d+", str(_dict(item.get("package")).get("name") or ""))
    return {
        "produto": normalize_numeric_code(str(item.get("sku") or "")),
        "descricao": str(item.get("itemName") or "").strip(),
        "unidade": "un" if embalagem and embalagem.group() == "1" else "cx",
        "qtde": _numero(item.get("quantity")) or 0.0,
        "total": _numero(item.get("total")) or 0.0,
    }


def hora_local(valor: Any) -> str:
    """ISO em UTC -> ISO no horário de Brasília, sem segundos. Vazio quando não dá para ler."""
    texto = str(valor or "").strip()
    if not texto:
        return ""
    # Python só aceita até 6 casas de fração.
    texto = re.sub(r"(\.\d{6})\d+", r"\1", texto.replace("Z", "+00:00"))
    try:
        momento = datetime.fromisoformat(texto)
    except ValueError:
        return ""
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)
    return momento.astimezone(FUSO_LOCAL).strftime("%Y-%m-%dT%H:%M")


def _dict(valor: Any) -> dict[str, Any]:
    return dict(valor) if isinstance(valor, Mapping) else {}


def _lista(valor: Any) -> list[dict[str, Any]]:
    return [item for item in valor if isinstance(item, Mapping)] if isinstance(valor, list) else []


def _numero(valor: Any) -> float | None:
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return None
    return round(float(valor), 2)


def _inteiro(valor: Any) -> int:
    return int(valor) if isinstance(valor, (int, float)) and not isinstance(valor, bool) else 0
