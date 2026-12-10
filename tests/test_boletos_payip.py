from __future__ import annotations

import unittest
from dataclasses import dataclass
from datetime import date

from bot_api.services.boletos_payip import BoletosComPayip
from bot_api.services.payip_cobrancas_service import PayipCobrancasService
from bot_api.services.payip_documento_pdf import ConfigDocumento
from bot_api.tests.test_payip_cobrancas import _cliente, _PayipFalsa


@dataclass(frozen=True)
class Registro:  # mesmos campos usados do BoletoRecord
    filial: str
    cod_pdv: str
    nota_fiscal: str
    vencimento: date | None
    valor_centavos: int
    nosso_numero: str
    linha_digitavel: str
    pdf_bytes: bytes


class _Painel:
    def __init__(self, registros):
        self.registros = registros
        self.chamadas = []

    def status(self):
        return {"ready": True}

    def search_by_registration(self, **kwargs):
        self.chamadas.append(kwargs)
        return list(self.registros)


def _registros():
    return [
        Registro("3", "3491", "849136", date(2026, 12, 9), 15050, "111", "linha-painel", b"PDF-PAINEL-1"),
        Registro("3", "3491", "777", date(2026, 12, 15), 5000, "333", "linha-painel", b"PDF-PAINEL-3"),
        Registro("3", "3491", "849100", date(2026, 12, 1), 1000, "999", "linha-painel", b"PDF-PAINEL-PAGO"),
    ]


class BoletosComPayipTest(unittest.TestCase):
    def _bot(self, falsa=None):
        falsa = falsa or _PayipFalsa()
        cobrancas = PayipCobrancasService(_cliente(falsa), relogio=lambda: 0.0)
        return BoletosComPayip(_Painel(_registros()), cobrancas, ConfigDocumento()), falsa

    def test_troca_pelo_documento_da_payip_quando_tem_boleto_aberto(self):
        bot, _ = self._bot()
        saida = bot.search_by_registration(filial="3", cod_pdv="3491", include_pdf=True)
        self.assertTrue(saida[0].pdf_bytes.startswith(b"%PDF"))  # NF 849136: boleto aberto na PayIp
        self.assertEqual(saida[0].nosso_numero, "")
        self.assertEqual(saida[1].pdf_bytes, b"PDF-PAINEL-3")  # sem cobrança na PayIp
        self.assertEqual(saida[2].pdf_bytes, b"PDF-PAINEL-PAGO")  # paga na PayIp: não troca

    def test_lista_ja_comeca_a_buscar_e_o_envio_aproveita(self):
        bot, falsa = self._bot()
        bot.search_by_registration(filial="3", cod_pdv="3491", include_pdf=False)
        bot._preparos[("3", "3491")][1].result(timeout=5)  # a busca em segundo plano terminou
        antes = len(falsa.chamadas)
        self.assertGreater(antes, 0)
        saida = bot.search_by_registration(filial="3", cod_pdv="3491", include_pdf=True)
        self.assertEqual(len(falsa.chamadas), antes)  # o envio não consultou de novo
        self.assertTrue(saida[0].pdf_bytes.startswith(b"%PDF"))
        self.assertEqual(bot.status(), {"ready": True})

    def test_payip_lenta_manda_o_do_painel_sem_esperar(self):
        import threading
        import time as _time

        liberar = threading.Event()
        falsa = _PayipFalsa()

        def lenta(*args):
            liberar.wait(5)
            return falsa(*args)

        cobrancas = PayipCobrancasService(_cliente(lenta), relogio=lambda: 0.0)
        bot = BoletosComPayip(_Painel(_registros()), cobrancas, ConfigDocumento(), espera_maxima=0.2)
        inicio = _time.monotonic()
        saida = bot.search_by_registration(filial="3", cod_pdv="3491", include_pdf=True)
        self.assertLess(_time.monotonic() - inicio, 2)
        self.assertEqual(saida[0].pdf_bytes, b"PDF-PAINEL-1")
        liberar.set()

    def test_payip_fora_manda_o_do_painel(self):
        bot, _ = self._bot(_PayipFalsa(status_lista=503))
        saida = bot.search_by_registration(filial="3", cod_pdv="3491", include_pdf=True)
        self.assertEqual([r.pdf_bytes for r in saida], [b"PDF-PAINEL-1", b"PDF-PAINEL-3", b"PDF-PAINEL-PAGO"])


if __name__ == "__main__":
    unittest.main()
