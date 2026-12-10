"""Boletos do bot do WhatsApp com o Documento de Cobrança da PayIp.

Envolve o BoletosQueryService (boletos do painel, 03.02.06): a lista e o acesso
continuam iguais, mas na hora de mandar o PDF, o título que tem boleto ou Pix
em aberto na PayIp vai com o Documento de Cobrança da PayIp. Sem PayIp (não
configurada, fora do ar, limite, demora) ou sem cobrança aberta, vai o PDF do
painel.

Para o bot não ficar esperando a PayIp:
- a busca na PayIp começa em segundo plano assim que o bot lista os boletos do
  cliente (antes de a pessoa escolher), e o envio só aproveita o que já chegou;
- o envio espera no máximo ``ESPERA_MAXIMA_SEGUNDOS``; passou disso, vai o do painel.
"""

from __future__ import annotations

import dataclasses
import logging
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturoAtrasado
from typing import Any

from bot_api.services.payip_documento_pdf import ConfigDocumento, documento_da_cobranca, gerar_pdf

logger = logging.getLogger(__name__)

# Cada boleto trocado é uma consulta de detalhe na PayIp (limite de 30/min no sistema todo).
MAX_TROCAS_POR_ENVIO = 8
ESPERA_MAXIMA_SEGUNDOS = 4.0
VALIDADE_PREPARO_SEGUNDOS = 120


def _chave_titulo(registro: Any) -> tuple[str, str, int]:
    vencimento = registro.vencimento.isoformat() if getattr(registro, "vencimento", None) else ""
    return (str(registro.nota_fiscal or "").lstrip("0"), vencimento, int(registro.valor_centavos or 0))


class BoletosComPayip:
    def __init__(
        self,
        boletos: Any,
        cobrancas: Any,
        config: ConfigDocumento | None = None,
        *,
        espera_maxima: float = ESPERA_MAXIMA_SEGUNDOS,
        relogio: Any = time.monotonic,
    ) -> None:
        self.boletos = boletos
        self.cobrancas = cobrancas
        self.config = config or ConfigDocumento.from_env()
        self.espera_maxima = espera_maxima
        self._relogio = relogio
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="payip-bot")
        self._preparos: dict[tuple[str, str], tuple[float, Future]] = {}
        self._lock = threading.Lock()

    def __getattr__(self, nome: str) -> Any:  # status(), etc. seguem para o serviço original
        return getattr(self.boletos, nome)

    def search_by_registration(self, *args: Any, **kwargs: Any) -> list[Any]:
        registros = self.boletos.search_by_registration(*args, **kwargs)
        if not registros:
            return registros
        try:
            preparo = self._preparo(list(registros))
            if not kwargs.get("include_pdf", True):
                return registros  # só a lista: a PayIp já começou a ser buscada em segundo plano
            return self._trocar(list(registros), preparo)
        except Exception:  # a PayIp nunca derruba o envio do boleto do painel
            logger.exception("PayIp: falha ao montar os documentos do bot; seguem os boletos do painel")
            return registros

    # ---------------------------------------------------------------- preparo
    def _preparo(self, registros: list[Any]) -> Future:
        """Busca (uma vez por cliente, em segundo plano) as cobranças abertas e o detalhe de cada título."""
        primeiro = registros[0]
        chave = (str(primeiro.filial or ""), str(primeiro.cod_pdv or ""))
        agora = self._relogio()
        with self._lock:
            for k, (quando, _) in list(self._preparos.items()):
                if agora - quando > VALIDADE_PREPARO_SEGUNDOS:
                    self._preparos.pop(k, None)
            existente = self._preparos.get(chave)
            if existente is not None:
                futuro = existente[1]
                faltam = {_chave_titulo(r) for r in registros} - getattr(futuro, "titulos", set())
                if not faltam:
                    return futuro
            futuro = self._pool.submit(self._buscar, chave[0], chave[1], [(_chave_titulo(r), r) for r in registros])
            futuro.titulos = {_chave_titulo(r) for r in registros}  # type: ignore[attr-defined]
            self._preparos[chave] = (agora, futuro)
            return futuro

    def _buscar(self, filial: str, cliente: str, titulos: list[tuple[tuple[str, str, int], Any]]) -> dict[tuple[str, str, int], dict[str, Any]]:
        from bot_api.services.clientes_fontes import _cobranca_do_titulo

        vencimentos = [r.vencimento for _, r in titulos if getattr(r, "vencimento", None)]
        try:
            cobrancas = self.cobrancas.cobrancas(filial, cliente, vencimentos)
        except Exception as exc:
            logger.warning("PayIp indisponível para o bot (%s); seguem os boletos do painel", exc)
            return {}
        livres = [c for c in cobrancas if not c.get("pago")]
        achados: dict[tuple[str, str, int], dict[str, Any]] = {}
        for chave, registro in titulos:
            if len(achados) >= MAX_TROCAS_POR_ENVIO or not livres:
                break
            titulo = {
                "nota_fiscal": registro.nota_fiscal,
                "vencimento": registro.vencimento.strftime("%d/%m/%Y") if registro.vencimento else "",
                "valor_pendente": f"{int(registro.valor_centavos or 0) / 100:.2f}".replace(".", ","),
            }
            cobranca = _cobranca_do_titulo(titulo, livres)
            if cobranca is None:
                continue
            livres.remove(cobranca)
            try:
                completa = self.cobrancas.detalhar(filial, cobranca)  # em sequência, como a PayIp pede
            except Exception as exc:
                logger.warning("PayIp: sem detalhe da NF %s (%s); vai o boleto do painel", registro.nota_fiscal, exc)
                continue
            if completa.get("linha_digitavel") or completa.get("pix_copia_cola"):
                achados[chave] = completa
        return achados

    # ---------------------------------------------------------------- envio
    def _trocar(self, registros: list[Any], preparo: Future) -> list[Any]:
        try:
            achados = preparo.result(timeout=self.espera_maxima)
        except FuturoAtrasado:
            logger.warning("PayIp demorou mais de %ss para o bot; seguem os boletos do painel", self.espera_maxima)
            return registros
        if not achados:
            return registros
        filial = str(registros[0].filial or "")
        saida = []
        for registro in registros:
            completa = achados.get(_chave_titulo(registro))
            if completa is None:
                saida.append(registro)
                continue
            pdf = gerar_pdf(documento_da_cobranca(completa, filial, self.config))
            saida.append(
                dataclasses.replace(
                    registro,
                    pdf_bytes=pdf,
                    linha_digitavel=completa.get("linha_digitavel", ""),
                    nosso_numero="",  # a PayIp não informa; o texto do bot mostra "-"
                )
            )
        return saida


def boletos_com_payip(boletos: Any) -> Any:
    """O serviço do bot: com PayIp configurada, envolve; sem, devolve o original."""
    from bot_api.services.payip_cobrancas_service import servico_compartilhado

    cobrancas = servico_compartilhado()
    if boletos is None or cobrancas is None:
        return boletos
    return BoletosComPayip(boletos, cobrancas)
