"""Cobranças da PayIp (API oficial) para a ficha do cliente.

``abertas`` lista as cobranças ainda não pagas de um cliente (uma chamada) e
``detalhar`` busca, só para as que interessam, a linha digitável, o Pix copia e
cola e o QR code (uma chamada cada). As duas respostas ficam em cache curto,
porque a PayIp aceita 30 consultas por minuto somando todo o sistema.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from bot_api.integrations.payip_api_client import PayipApiClient, PayipApiConfig, PayipApiError

logger = logging.getLogger(__name__)

FUSO_LOCAL = timezone(timedelta(hours=-3))
STATUS_CANCELADOS = {"CANCELED", "CANCELLED", "REFUNDED", "DELETED"}
CACHE_LISTA_SEGUNDOS = 120
# Depois de uma falha da PayIp (rede, timeout, credencial, limite), as fichas
# seguintes nem tentam por este tempo: mostram o painel na hora em vez de
# esperar o timeout de novo.
PAUSA_APOS_FALHA_SEGUNDOS = 60
CACHE_DETALHE_SEGUNDOS = 600
MAX_DETALHES_POR_FICHA = 8
# Janela de vencimento em volta dos títulos: boleto reemitido pode vencer depois.
JANELA_ANTES_DIAS = 3
JANELA_DEPOIS_DIAS = 45


class PayipCobrancasService:
    def __init__(
        self,
        client: PayipApiClient,
        *,
        relogio: Callable[[], float] = time.monotonic,
        cache_lista: int = CACHE_LISTA_SEGUNDOS,
        cache_detalhe: int = CACHE_DETALHE_SEGUNDOS,
    ) -> None:
        self.client = client
        self._relogio = relogio
        self._ttl_lista = cache_lista
        self._ttl_detalhe = cache_detalhe
        self._cache: dict[tuple[str, ...], tuple[float, Any]] = {}
        self._lock = threading.Lock()
        self._pausa_ate = 0.0
        self._ultima_falha: PayipApiError | None = None

    @classmethod
    def from_env(cls) -> PayipCobrancasService | None:
        config = PayipApiConfig.from_env()
        return cls(PayipApiClient(config)) if config.enabled else None

    def status(self) -> dict[str, Any]:
        return {"ready": self.client.config.enabled}

    def abertas(self, filial: str, cliente: str, vencimentos: Iterable[date] = ()) -> list[dict[str, Any]]:
        """Cobranças em aberto do cliente na filial. Erros da PayIp sobem como PayipApiError."""
        return [c for c in self.cobrancas(filial, cliente, vencimentos) if not c["pago"]]

    def cobrancas(self, filial: str, cliente: str, vencimentos: Iterable[date] = ()) -> list[dict[str, Any]]:
        """Cobranças do cliente (abertas e pagas; canceladas ficam de fora), uma consulta só.

        Com ``vencimentos`` (os dos títulos da ficha), a busca vai só pela janela
        de vencimento deles: a busca só pelo código varre o histórico inteiro do
        cliente na PayIp e passa do tempo limite em cliente grande.
        """
        empresa = self.client.company_id(filial)
        codigo = str(cliente or "").strip().lstrip("0")
        if not empresa or not codigo:
            return []
        filtros: dict[str, Any] = {"code": codigo, "pageSize": 100, "page": 1}
        datas = sorted(set(vencimentos))
        if datas:
            filtros["dueDateStart"] = (datas[0] - timedelta(days=JANELA_ANTES_DIAS)).isoformat()
            filtros["dueDateEnd"] = (datas[-1] + timedelta(days=JANELA_DEPOIS_DIAS)).isoformat()
        chave = ("lista", empresa, codigo, filtros.get("dueDateStart", ""), filtros.get("dueDateEnd", ""))
        guardado = self._do_cache(chave, self._ttl_lista)
        if guardado is not None:
            return guardado
        resposta = self._chamar(lambda: self.client.list_payments(empresa, **filtros))
        itens = [
            _cobranca(item)
            for item in resposta.get("data") or []
            if isinstance(item, dict) and str(item.get("status") or "").upper() not in STATUS_CANCELADOS
        ]
        itens = [item for item in itens if item["payment_id"]]
        self._guardar(chave, itens)
        return itens

    def detalhar(self, filial: str, cobranca: dict[str, Any]) -> dict[str, Any]:
        """Acrescenta linha digitável, código de barras, Pix e QR code à cobrança."""
        empresa = self.client.company_id(filial)
        return _com_detalhe(cobranca, self._detalhe(empresa, cobranca["payment_id"]))

    def completa(self, filial: str, payment_id: str) -> dict[str, Any]:
        """Cobrança pelo id, já com o detalhe (para o PDF da ficha)."""
        empresa = self.client.company_id(filial)
        if not empresa:
            raise PayipApiError("Revenda sem empresa PayIp configurada.", status_code=404)
        detalhe = self._detalhe(empresa, payment_id)
        return _com_detalhe(_cobranca(detalhe), detalhe)

    def listar(self, filial: str, filtros: dict[str, Any], *, max_itens: int = 500, antes_de_cada: Callable[[], None] | None = None) -> list[dict[str, Any]]:
        """Todas as páginas de uma consulta filtrada (lote de PDFs), sem cache e sem canceladas."""
        empresa = self.client.company_id(filial)
        if not empresa:
            raise PayipApiError("Revenda sem empresa PayIp configurada.", status_code=404)
        itens: list[dict[str, Any]] = []
        pagina = 1
        while len(itens) < max_itens:
            if antes_de_cada:
                antes_de_cada()
            resposta = self._chamar(lambda: self.client.list_payments(empresa, **filtros, pageSize=100, page=pagina))
            dados = [item for item in resposta.get("data") or [] if isinstance(item, dict)]
            for item in dados:
                if str(item.get("status") or "").upper() not in STATUS_CANCELADOS and item.get("id"):
                    itens.append(_cobranca(item))
            total = resposta.get("total")
            if len(dados) < 100 or (isinstance(total, int) and pagina * 100 >= total):
                break
            pagina += 1
        return itens[:max_itens]

    def _detalhe(self, empresa: str, payment_id: str) -> dict[str, Any]:
        chave = ("detalhe", empresa, payment_id)
        detalhe = self._do_cache(chave, self._ttl_detalhe)
        if detalhe is None:
            detalhe = self._chamar(lambda: self.client.get_payment(empresa, payment_id))
            self._guardar(chave, detalhe)
        return detalhe


    # ---------------------------------------------------------------- falhas
    def _chamar(self, chamada: Callable[[], Any]) -> Any:
        with self._lock:
            pausado = self._relogio() < self._pausa_ate
            ultima = self._ultima_falha
        if pausado and ultima is not None:
            raise ultima
        try:
            return chamada()
        except PayipApiError as exc:
            if exc.status_code not in (400, 404):  # 400/404 são só daquela consulta, não da PayIp
                pausa = max(PAUSA_APOS_FALHA_SEGUNDOS, int(exc.retry_after or 0))
                with self._lock:
                    self._pausa_ate = self._relogio() + pausa
                    self._ultima_falha = exc
                logger.warning("PayIp API falhou (HTTP %s): %s; pausando %ss", exc.status_code or "-", exc, pausa)
            raise

    # ---------------------------------------------------------------- cache
    def _do_cache(self, chave: tuple[str, ...], ttl: int) -> Any | None:
        with self._lock:
            guardado = self._cache.get(chave)
            if guardado and self._relogio() - guardado[0] < ttl:
                return guardado[1]
        return None

    def _guardar(self, chave: tuple[str, ...], valor: Any) -> None:
        with self._lock:
            if len(self._cache) > 2000:
                self._cache.clear()
            self._cache[chave] = (self._relogio(), valor)



_COMPARTILHADO: list[PayipCobrancasService | None] = []
_COMPARTILHADO_LOCK = threading.Lock()


def servico_compartilhado() -> PayipCobrancasService | None:
    """Uma instância só no processo (painel e bot): o limite de consultas e o cache são da credencial."""
    with _COMPARTILHADO_LOCK:
        if not _COMPARTILHADO:
            _COMPARTILHADO.append(PayipCobrancasService.from_env())
        return _COMPARTILHADO[0]


def _com_detalhe(cobranca: dict[str, Any], detalhe: dict[str, Any]) -> dict[str, Any]:
    qr = detalhe.get("qrCode") if isinstance(detalhe.get("qrCode"), dict) else {}
    boleto = detalhe.get("billet") if isinstance(detalhe.get("billet"), dict) else {}
    linha = _digitos(boleto.get("bankLine"))
    pix = str(qr.get("emv") or boleto.get("pixEmv") or "")
    return {
        **cobranca,
        "linha_digitavel": linha,
        "codigo_barras": _digitos(boleto.get("barCode")),
        "boleto_status": str(boleto.get("billetStatus") or boleto.get("status") or ""),
        "pix_copia_cola": pix,
        "qr_code_url": _url_https(qr.get("url")),
        "tem_boleto": bool(linha),
        "detalhado": True,
    }


def _qr_imagem(texto: str) -> str:
    """QR code do Pix copia e cola como imagem SVG (data URI) para a ficha mostrar.

    Feito aqui a partir do próprio código, sem depender de site de terceiros.
    Sem a biblioteca ``qrcode`` ou com erro, a ficha fica só com o copia e cola.
    """
    if not texto:
        return ""
    try:
        import base64

        import qrcode
        import qrcode.image.svg

        imagem = qrcode.make(texto, image_factory=qrcode.image.svg.SvgPathFillImage, box_size=10, border=2)
        svg = imagem.to_string()
        if isinstance(svg, str):
            svg = svg.encode("utf-8")
        return "data:image/svg+xml;base64," + base64.b64encode(svg).decode("ascii")
    except Exception as exc:  # biblioteca ausente ou texto que não cabe num QR
        logger.warning("QR code do Pix não gerado: %s", type(exc).__name__)
        return ""


def _cobranca(item: dict[str, Any]) -> dict[str, Any]:
    valor = _decimal(item.get("amount"))
    forma = item.get("paymentShape") if isinstance(item.get("paymentShape"), dict) else {}
    metodo = item.get("paymentMethod") if isinstance(item.get("paymentMethod"), dict) else {}
    cliente = item.get("client") if isinstance(item.get("client"), dict) else {}
    detalhes = item.get("amountDetails") if isinstance(item.get("amountDetails"), dict) else {}
    return {
        "origem": "payip",
        "payment_id": str(item.get("id") or ""),
        "nota_fiscal": str(item.get("invoice") or item.get("externalId") or ""),
        "mapa": str(item.get("map") or ""),
        "status": str(item.get("status") or ""),
        "pago": str(item.get("status") or "").upper() == "PAID" or bool(item.get("paidDate")),
        "pago_em": _data_local(item.get("paidDate")),
        "vencimento": _data_local(item.get("dueDate")),
        "valor": _dinheiro(valor),
        "valor_centavos": int((valor * 100).to_integral_value()),
        "forma": str(forma.get("name") or ""),
        # Pela lista já dá para saber o tipo; linha digitável e Pix só vêm no detalhe.
        "so_pix": _so_pix(forma),
        "metodo": str(metodo.get("name") or ""),
        "nosso_numero": "",
        "num_documento": str(item.get("externalId") or ""),
        "cliente_nome": str(cliente.get("name") or "").strip(),
        "cliente_documento": _documento(cliente.get("taxPayerId")),
        "cliente_codigo": str(cliente.get("code") or "").strip(),
        "valor_original": _valor_detalhe(detalhes, "originalAmount", "original", "baseAmount", "principal"),
        "multa": _valor_detalhe(detalhes, "fine", "fineAmount", "penalty", "penaltyAmount"),
        "juros": _valor_detalhe(detalhes, "interest", "interestAmount"),
        "linha_digitavel": "",
        "pix_copia_cola": "",
        "qr_code_url": "",
        "tem_boleto": False,
        "detalhado": False,
    }


def _data_local(valor: Any) -> str:
    """ISO UTC da PayIp -> dd/mm/aaaa no horário de Brasília (vencimento 03:00Z = o próprio dia)."""
    texto = str(valor or "").strip()
    if not texto:
        return ""
    try:
        momento = datetime.fromisoformat(texto.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)
    return momento.astimezone(FUSO_LOCAL).strftime("%d/%m/%Y")


def _decimal(valor: Any) -> Decimal:
    try:
        return Decimal(str(valor if valor is not None else "0")).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return Decimal("0.00")


def _dinheiro(valor: Decimal) -> str:
    inteiro, _, centavos = f"{valor:.2f}".partition(".")
    grupos = []
    while inteiro:
        grupos.insert(0, inteiro[-3:])
        inteiro = inteiro[:-3]
    return f"{'.'.join(grupos) or '0'},{centavos}"


def _so_pix(forma: dict[str, Any]) -> bool:
    texto = f"{forma.get('slug') or ''} {forma.get('name') or ''}".upper()
    return "PIX" in texto and "BOLETO" not in texto


def qr_imagem(texto: str) -> str:
    return _qr_imagem(texto)


def _valor_detalhe(detalhes: dict[str, Any], *chaves: str) -> str:
    """Valor de ``amountDetails`` quando a PayIp manda (o formato não está no contrato)."""
    for chave in chaves:
        valor = detalhes.get(chave)
        if isinstance(valor, dict):
            valor = valor.get("amount", valor.get("value"))
        if isinstance(valor, (int, float, str)) and str(valor).strip():
            try:
                return _dinheiro(Decimal(str(valor)).quantize(Decimal("0.01")))
            except (InvalidOperation, ValueError):
                continue
    return ""


def _documento(valor: Any) -> str:
    d = _digitos(valor)
    if len(d) == 11:
        return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}"
    if len(d) == 14:
        return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"
    return str(valor or "").strip()


def _digitos(valor: Any) -> str:
    return "".join(ch for ch in str(valor or "") if ch.isdigit())


def _url_https(valor: Any) -> str:
    texto = str(valor or "").strip()
    if not texto:
        return ""
    if texto.startswith("https://"):
        return texto
    if "://" not in texto:
        return f"https://{texto}"
    return ""
