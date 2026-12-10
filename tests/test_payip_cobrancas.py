from __future__ import annotations

import unittest

from bot_api.integrations.payip_api_client import PayipApiClient, PayipApiConfig, PayipApiError
from bot_api.services.clientes_fontes import _aplicar_cobrancas_payip, _cruzar_titulos_boletos
from bot_api.services.payip_cobrancas_service import PayipCobrancasService

EMPRESA = "6f1c2b8e-4a3d-4f7a-9c1e-2b3d4e5f6a7b"
COB_BOLETO = "f3e841bf-2c3d-4e5f-8a9b-0c1d2e3f4a5b"
COB_PIX = "a1e841bf-2c3d-4e5f-8a9b-0c1d2e3f4a5b"
COB_PAGA = "b2e841bf-2c3d-4e5f-8a9b-0c1d2e3f4a5b"


def _lista():
    base = {"externalId": "", "map": "332038", "amountDetails": None, "createdAt": "2026-12-01T12:00:00.000Z",
            "client": {"name": "CLIENTE", "taxPayerId": "1", "code": "3491"}, "paymentMethod": {"name": "A prazo", "slug": "APRAZO"}}
    return {
        "total": 3, "page": 1, "pageSize": 100,
        "data": [
            {**base, "id": COB_BOLETO, "invoice": "849136", "status": "PENDING", "amount": 150.5, "dueDate": "2026-12-09T03:00:00.000Z", "paidDate": None, "paymentShape": {"name": "Boleto", "slug": "BOLETO"}},
            {**base, "id": COB_PIX, "invoice": "849137", "status": "PENDING", "amount": 80, "dueDate": "2026-12-12T03:00:00.000Z", "paidDate": None, "paymentShape": {"name": "PIX", "slug": "PIX"}},
            {**base, "id": COB_PAGA, "invoice": "849100", "status": "PAID", "amount": 10, "dueDate": "2026-12-01T03:00:00.000Z", "paidDate": "2026-12-01T15:00:00.000Z"},
        ],
    }


def _detalhe(payment_id):
    if payment_id == COB_BOLETO:
        return {"id": COB_BOLETO, "qrCode": None, "billet": {"barCode": "50995165700001338680000000", "bankLine": "50990.00010 00000.000000 00000.018000 1 13380000015050", "status": "CREATED", "billetStatus": "PENDING", "pixEmv": "000201br.gov.bcb.pix-boleto"}}
    return {"id": payment_id, "qrCode": {"emv": "000201br.gov.bcb.pix-qr", "url": "qrcode.pix.celcoin.com.br/pixqrcode/v2/x", "status": "ACTIVE"}, "billet": None}


class _PayipFalsa:
    """Transporte falso: responde token, lista e detalhe e guarda as chamadas."""

    def __init__(self, *, status_lista=200, status_token=200):
        self.chamadas = []
        self.status_lista = status_lista
        self.status_token = status_token
        self.tokens = 0

    def __call__(self, metodo, url, headers, params, data, timeout):
        self.chamadas.append((metodo, url, dict(params or {}), dict(data or {})))
        if url.endswith("/openid-connect/token"):
            self.tokens += 1
            if self.status_token != 200:
                return self.status_token, {}, {"statusCode": self.status_token}
            return 200, {}, {"access_token": f"tok{self.tokens}", "expires_in": 300, "token_type": "Bearer"}
        assert headers["Authorization"].startswith("Bearer tok")
        assert params["companyId"] == EMPRESA
        if url.endswith("/v1/integrations/payments"):
            if self.status_lista != 200:
                return self.status_lista, {"Retry-After": "12"}, {"statusCode": self.status_lista}
            return 200, {}, _lista()
        pid = url.rsplit("/", 1)[1]
        da_lista = next((item for item in _lista()["data"] if item["id"] == pid), {})
        return 200, {}, {**da_lista, **_detalhe(pid)}  # o detalhe traz os campos da lista


def _cliente(transporte, relogio=None, limite=25):
    config = PayipApiConfig(client_id="revenda", client_secret="segredo", company_ids={"3": EMPRESA})
    return PayipApiClient(config, transporte=transporte, relogio=relogio or (lambda: 0.0), limite_por_minuto=limite)


class PayipApiClientTest(unittest.TestCase):
    def test_config_do_env_reaproveita_company_ids_antigos(self):
        config = PayipApiConfig.from_env({"PAYIP_API_CLIENT_ID": "revenda", "PAYIP_API_CLIENT_SECRET": "s", "PAYIP_COMPANY_IDS": f"3:{EMPRESA},4:nao-uuid"})
        self.assertTrue(config.enabled)
        self.assertEqual(dict(config.company_ids), {"3": EMPRESA})
        self.assertEqual(config.base_url, "https://api.prod.payip.com.br")
        self.assertNotIn("segredo", repr(PayipApiConfig(client_secret="segredo")))
        self.assertFalse(PayipApiConfig.from_env({}).enabled)

    def test_token_e_reaproveitado_e_renovado_antes_de_vencer(self):
        agora = [0.0]
        falsa = _PayipFalsa()
        cliente = _cliente(falsa, relogio=lambda: agora[0])
        cliente.list_payments(EMPRESA, code="3491")
        cliente.list_payments(EMPRESA, code="3491")
        self.assertEqual(falsa.tokens, 1)
        agora[0] = 271.0  # 300 s de validade, renova 30 s antes
        cliente.list_payments(EMPRESA, code="3491")
        self.assertEqual(falsa.tokens, 2)
        token = falsa.chamadas[0]
        self.assertEqual(token[0], "POST")
        self.assertEqual(token[3]["grant_type"], "client_credentials")
        self.assertEqual(cliente.company_id("2210003"), EMPRESA)
        self.assertEqual(cliente.company_id("0003"), EMPRESA)
        self.assertEqual(cliente.company_id("4"), "")

    def test_erros_viram_payip_api_error_com_retry_after(self):
        with self.assertRaises(PayipApiError) as erro:
            _cliente(_PayipFalsa(status_lista=429)).list_payments(EMPRESA)
        self.assertEqual((erro.exception.status_code, erro.exception.retry_after), (429, 12))
        with self.assertRaises(PayipApiError) as erro:
            _cliente(_PayipFalsa(status_token=401)).list_payments(EMPRESA)
        self.assertEqual(erro.exception.status_code, 401)
        with self.assertRaises(PayipApiError):
            _cliente(_PayipFalsa()).get_payment(EMPRESA, "../../admin")

    def test_teto_local_de_consultas_por_minuto(self):
        cliente = _cliente(_PayipFalsa(), limite=3)  # token + 2 consultas
        cliente.list_payments(EMPRESA)
        cliente.list_payments(EMPRESA)
        with self.assertRaises(PayipApiError) as erro:
            cliente.list_payments(EMPRESA)
        self.assertEqual(erro.exception.status_code, 429)


class PayipCobrancasServiceTest(unittest.TestCase):
    def test_abertas_ignora_paga_e_converte_vencimento_para_brasilia(self):
        falsa = _PayipFalsa()
        servico = PayipCobrancasService(_cliente(falsa), relogio=lambda: 0.0)
        abertas = servico.abertas("3", "03491")
        self.assertEqual([c["nota_fiscal"] for c in abertas], ["849136", "849137"])
        self.assertEqual(abertas[0]["vencimento"], "09/12/2026")
        self.assertEqual(abertas[0]["valor"], "150,50")
        lista = [c for c in falsa.chamadas if c[1].endswith("/payments")][0]
        self.assertEqual(lista[2]["code"], "3491")
        # Segunda abertura da ficha sai do cache: nenhuma consulta nova.
        antes = len(falsa.chamadas)
        servico.abertas("3", "3491")
        self.assertEqual(len(falsa.chamadas), antes)
        self.assertEqual(servico.abertas("4", "3491"), [])

    def test_detalhe_traz_linha_digitavel_pix_e_qr(self):
        servico = PayipCobrancasService(_cliente(_PayipFalsa()), relogio=lambda: 0.0)
        boleto, pix = servico.abertas("3", "3491")
        boleto = servico.detalhar("3", boleto)
        self.assertTrue(boleto["tem_boleto"])
        self.assertEqual(boleto["linha_digitavel"], "50990000100000000000000000018000113380000015050")
        self.assertEqual(boleto["pix_copia_cola"], "000201br.gov.bcb.pix-boleto")
        pix = servico.detalhar("3", pix)
        self.assertFalse(pix["tem_boleto"])
        self.assertEqual(pix["qr_code_url"], "https://qrcode.pix.celcoin.com.br/pixqrcode/v2/x")


class PausaAposFalhaTest(unittest.TestCase):
    def test_falha_pausa_as_proximas_consultas_por_um_minuto(self):
        agora = [0.0]
        falsa = _PayipFalsa(status_lista=503)
        servico = PayipCobrancasService(_cliente(falsa, relogio=lambda: agora[0]), relogio=lambda: agora[0])
        with self.assertRaises(PayipApiError):
            servico.abertas("3", "3491")
        chamadas = len(falsa.chamadas)
        with self.assertRaises(PayipApiError):
            servico.abertas("3", "9999")  # outra ficha: falha na hora, sem chamar a PayIp
        self.assertEqual(len(falsa.chamadas), chamadas)
        agora[0] = 61.0
        falsa.status_lista = 200
        self.assertEqual(len(servico.abertas("3", "3491")), 2)


class AplicarPayipNaFichaTest(unittest.TestCase):
    def _titulos(self):
        return [
            {"nota_fiscal": "849136", "vencimento": "09/12/2026", "valor_pendente": "150,50", "boleto": None},
            {"nota_fiscal": "849137", "vencimento": "12/12/2026", "valor_pendente": "80,00", "boleto": None},
            {"nota_fiscal": "777", "vencimento": "15/12/2026", "valor_pendente": "50,00", "boleto": None},
        ]

    def _painel(self):
        return [
            {"nosso_numero": "1", "nota_fiscal": "849136", "num_documento": "", "linha_digitavel": "111", "vencimento": "09/12/2026", "valor": "150,50", "origem": "painel"},
            {"nosso_numero": "2", "nota_fiscal": "849137", "num_documento": "", "linha_digitavel": "222", "vencimento": "12/12/2026", "valor": "80,00", "origem": "painel"},
            {"nosso_numero": "3", "nota_fiscal": "777", "num_documento": "", "linha_digitavel": "333", "vencimento": "15/12/2026", "valor": "50,00", "origem": "painel"},
        ]

    def test_boleto_payip_substitui_o_do_painel_e_pix_fica_ao_lado(self):
        titulos = self._titulos()
        _cruzar_titulos_boletos(titulos, self._painel())
        servico = PayipCobrancasService(_cliente(_PayipFalsa()), relogio=lambda: 0.0)
        fonte = _aplicar_cobrancas_payip(servico, "3", "3491", titulos)
        self.assertTrue(fonte["disponivel"])
        self.assertEqual(titulos[0]["boleto"]["origem"], "payip")  # boleto da PayIp no lugar
        self.assertTrue(titulos[0]["boleto"]["linha_digitavel"])
        self.assertEqual(titulos[0]["boleto"]["pix_copia_cola"], "000201br.gov.bcb.pix-boleto")  # boleto e Pix juntos
        self.assertEqual(titulos[1]["boleto"]["origem"], "painel")  # cobrança só Pix: painel continua
        self.assertEqual(titulos[1]["pix_payip"]["pix_copia_cola"], "000201br.gov.bcb.pix-qr")
        self.assertEqual(titulos[2]["boleto"]["origem"], "painel")  # sem cobrança na PayIp
        self.assertNotIn("pix_payip", titulos[2])

    def test_so_pix_na_payip_sem_boleto_no_painel(self):
        titulos = self._titulos()
        _cruzar_titulos_boletos(titulos, [])
        servico = PayipCobrancasService(_cliente(_PayipFalsa()), relogio=lambda: 0.0)
        _aplicar_cobrancas_payip(servico, "3", "3491", titulos)
        self.assertIsNone(titulos[1]["boleto"])
        self.assertEqual(titulos[1]["pix_payip"]["pix_copia_cola"], "000201br.gov.bcb.pix-qr")
        self.assertTrue(titulos[1]["pix_payip"]["qr_code_url"].startswith("https://"))

    def test_busca_pela_janela_de_vencimento_dos_titulos(self):
        titulos = self._titulos()
        _cruzar_titulos_boletos(titulos, self._painel())
        falsa = _PayipFalsa()
        servico = PayipCobrancasService(_cliente(falsa), relogio=lambda: 0.0)
        _aplicar_cobrancas_payip(servico, "3", "3491", titulos)
        lista = [c[2] for c in falsa.chamadas if c[1].endswith("/v1/integrations/payments")]
        self.assertEqual(len(lista), 1)
        self.assertEqual(lista[0]["code"], "3491")
        self.assertEqual((lista[0]["dueDateStart"], lista[0]["dueDateEnd"]), ("2026-12-06", "2027-01-29"))

    def test_detalhes_saem_ao_mesmo_tempo(self):
        import threading
        import time as _time

        falsa = _PayipFalsa()
        juntos = {"agora": 0, "max": 0}
        trava = threading.Lock()

        def transporte(*args):
            if "/payments/" in args[1]:
                with trava:
                    juntos["agora"] += 1
                    juntos["max"] = max(juntos["max"], juntos["agora"])
                _time.sleep(0.05)
                with trava:
                    juntos["agora"] -= 1
            return falsa(*args)

        titulos = self._titulos()
        _cruzar_titulos_boletos(titulos, self._painel())
        servico = PayipCobrancasService(_cliente(transporte), relogio=lambda: 0.0)
        _aplicar_cobrancas_payip(servico, "3", "3491", titulos)
        self.assertEqual(juntos["max"], 2)  # os 2 títulos com cobrança aberta detalhados juntos
        self.assertEqual(titulos[0]["boleto"]["origem"], "payip")
        self.assertEqual(falsa.tokens, 1)  # um token só, mesmo com consultas simultâneas

    def test_sem_titulos_nao_consulta_a_payip(self):
        falsa = _PayipFalsa()
        servico = PayipCobrancasService(_cliente(falsa), relogio=lambda: 0.0)
        fonte = _aplicar_cobrancas_payip(servico, "3", "3491", [])
        self.assertTrue(fonte["disponivel"])
        self.assertEqual(falsa.chamadas, [])

    def test_titulo_pago_na_payip_aparece_como_pago_sem_boleto(self):
        titulos = [{"nota_fiscal": "849100", "vencimento": "01/12/2026", "valor_pendente": "10,00", "boleto": None}]
        _cruzar_titulos_boletos(titulos, [{"nosso_numero": "9", "nota_fiscal": "849100", "num_documento": "", "linha_digitavel": "9", "vencimento": "01/12/2026", "valor": "10,00", "origem": "painel"}])
        falsa = _PayipFalsa()
        servico = PayipCobrancasService(_cliente(falsa), relogio=lambda: 0.0)
        _aplicar_cobrancas_payip(servico, "3", "3491", titulos)
        self.assertEqual(titulos[0]["pago_payip"], {"pago_em": "01/12/2026", "valor": "10,00"})
        self.assertFalse(any(c[1].endswith(COB_PAGA) for c in falsa.chamadas))  # sem detalhe para cobrança paga
        self.assertEqual([c["nota_fiscal"] for c in servico.abertas("3", "3491")], ["849136", "849137"])

    def test_payip_fora_do_ar_mantem_o_painel(self):
        titulos = self._titulos()
        _cruzar_titulos_boletos(titulos, self._painel())
        servico = PayipCobrancasService(_cliente(_PayipFalsa(status_lista=503)), relogio=lambda: 0.0)
        fonte = _aplicar_cobrancas_payip(servico, "3", "3491", titulos)
        self.assertFalse(fonte["disponivel"])
        self.assertIn("painel", fonte["mensagem"])
        self.assertIn("HTTP 503", fonte["mensagem"])
        self.assertEqual([t["boleto"]["origem"] for t in titulos], ["painel"] * 3)

    def test_sem_payip_configurada_nada_muda(self):
        titulos = self._titulos()
        fonte = _aplicar_cobrancas_payip(None, "3", "3491", titulos)
        self.assertEqual(fonte, {"configurada": False, "disponivel": False, "mensagem": ""})
        self.assertTrue(all(t["boleto"] is None for t in titulos))


if __name__ == "__main__":
    unittest.main()
