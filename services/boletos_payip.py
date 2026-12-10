"""Boletos do bot do WhatsApp com o Documento de Cobrança da PayIp.

Envolve o BoletosQueryService (boletos do painel, 03.02.06): a lista e o acesso
continuam iguais, mas na hora de mandar o PDF, o título que tem boleto ou Pix
em aberto na PayIp vai com o Documento de Cobrança da PayIp. Sem PayIp (não
configurada, fora do ar, limite) ou sem cobrança aberta, vai o PDF do painel.
"""

from __future__ import annotations

import dataclasses
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from bot_api.services.payip_documento_pdf import ConfigDocumento, documento_da_cobranca, gerar_pdf

logger = logging.getLogger(__name__)

# Cada boleto trocado é uma consulta de detalhe na PayIp (limite de 30/min no sistema todo).
MAX_TROCAS_POR_ENVIO = 8
CONSULTAS_JUNTAS = 2


class BoletosComPayip:
    def __init__(self, boletos: Any, cobrancas: Any, config: ConfigDocumento | None = None) -> None:
        self.boletos = boletos
        self.cobrancas = cobrancas
        self.config = config or ConfigDocumento.from_env()

    def __getattr__(self, nome: str) -> Any:  # status(), etc. seguem para o serviço original
        return getattr(self.boletos, nome)

    def search_by_registration(self, *args: Any, **kwargs: Any) -> list[Any]:
        registros = self.boletos.search_by_registration(*args, **kwargs)
        if not kwargs.get("include_pdf", True) or not registros:
            return registros
        try:
            return self._trocar_pela_payip(list(registros))
        except Exception:  # a PayIp nunca derruba o envio do boleto do painel
            logger.exception("PayIp: falha ao montar os documentos do bot; seguem os boletos do painel")
            return registros

    def _trocar_pela_payip(self, registros: list[Any]) -> list[Any]:
        from bot_api.services.clientes_fontes import _cobranca_do_titulo

        primeiro = registros[0]
        filial, cliente = str(primeiro.filial or ""), str(primeiro.cod_pdv or "")
        vencimentos = [r.vencimento for r in registros if getattr(r, "vencimento", None)]
        try:
            cobrancas = self.cobrancas.cobrancas(filial, cliente, vencimentos)
        except Exception as exc:
            logger.warning("PayIp indisponível para o bot (%s); seguem os boletos do painel", exc)
            return registros
        livres = [c for c in cobrancas if not c.get("pago")]
        pares: list[tuple[int, dict[str, Any]]] = []
        for indice, registro in enumerate(registros):
            titulo = {
                "nota_fiscal": registro.nota_fiscal,
                "vencimento": registro.vencimento.strftime("%d/%m/%Y") if registro.vencimento else "",
                "valor_pendente": f"{int(registro.valor_centavos or 0) / 100:.2f}".replace(".", ","),
            }
            cobranca = _cobranca_do_titulo(titulo, livres)
            if cobranca is None:
                continue
            livres.remove(cobranca)
            if len(pares) < MAX_TROCAS_POR_ENVIO:
                pares.append((indice, cobranca))
        if not pares:
            return registros
        with ThreadPoolExecutor(max_workers=min(CONSULTAS_JUNTAS, len(pares))) as pool:
            futuros = [(indice, pool.submit(self.cobrancas.detalhar, filial, cobranca)) for indice, cobranca in pares]
        saida = list(registros)
        for indice, futuro in futuros:
            try:
                completa = futuro.result()
            except Exception as exc:
                logger.warning("PayIp: sem detalhe da NF %s (%s); vai o boleto do painel", registros[indice].nota_fiscal, exc)
                continue
            if not completa.get("linha_digitavel") and not completa.get("pix_copia_cola"):
                continue
            pdf = gerar_pdf(documento_da_cobranca(completa, filial, self.config))
            saida[indice] = dataclasses.replace(
                registros[indice],
                pdf_bytes=pdf,
                linha_digitavel=completa.get("linha_digitavel", ""),
                nosso_numero="",  # a PayIp não informa; o texto do bot mostra "-"
            )
        return saida


def boletos_com_payip(boletos: Any) -> Any:
    """O serviço do bot: com PayIp configurada, envolve; sem, devolve o original."""
    from bot_api.services.payip_cobrancas_service import servico_compartilhado

    cobrancas = servico_compartilhado()
    if boletos is None or cobrancas is None:
        return boletos
    return BoletosComPayip(boletos, cobrancas)
