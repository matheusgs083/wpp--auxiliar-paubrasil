from __future__ import annotations

import unittest

from bot_api.services.payip_cobrancas_service import PayipCobrancasService
from bot_api.services.payip_documento_pdf import ConfigDocumento, cnpj_da_chave, documento_da_cobranca, gerar_pdf
from bot_api.services.payip_documentos_service import LoteInvalido, LoteOcupado, PayipDocumentosService, _filtros
from bot_api.tests.test_payip_cobrancas import COB_BOLETO, _cliente, _PayipFalsa

CHAVE = "25261220983885000101550030002453421446411806"


def _servico(falsa=None, dormidas=None):
    falsa = falsa or _PayipFalsa()
    cobrancas = PayipCobrancasService(_cliente(falsa), relogio=lambda: 0.0)
    return PayipDocumentosService(cobrancas, config=ConfigDocumento(), dormir=(dormidas.append if dormidas is not None else lambda s: None), em_segundo_plano=False), falsa


class FiltrosTest(unittest.TestCase):
    def test_monta_filtros_da_api(self):
        filtros, notas = _filtros({"mapa": "97920", "cliente": "011613", "vencimento_de": "01/12/2026", "vencimento_ate": "2026-12-31", "notas": "245575, 245576\n0245575"})
        self.assertEqual(filtros, {"map": "97920", "code": "11613", "dueDateStart": "2026-12-01", "dueDateEnd": "2026-12-31"})
        self.assertEqual(notas, ["245575", "245576"])

    def test_exige_algum_filtro_e_periodo_valido(self):
        with self.assertRaises(LoteInvalido):
            _filtros({})
        with self.assertRaises(LoteInvalido):
            _filtros({"vencimento_de": "2026-12-10", "vencimento_ate": "2026-12-01"})
        with self.assertRaises(LoteInvalido):
            _filtros({"criado_de": "2026-01-01", "criado_ate": "2026-12-01"})


class DocumentoTest(unittest.TestCase):
    def test_cnpj_sai_da_chave_da_nfe(self):
        self.assertEqual(cnpj_da_chave(CHAVE), "20.983.885/0001-01")
        self.assertEqual(cnpj_da_chave("123"), "")

    def test_documento_e_pdf_de_varias_paginas(self):
        cobranca = {"nota_fiscal": "245575", "vencimento": "11/12/2026", "valor": "404,77", "num_documento": CHAVE, "cliente_nome": "CLIENTE", "cliente_documento": "30.361.429/0001-75", "cliente_codigo": "11713", "mapa": "97920",
                    "linha_digitavel": "50990000010000000000000193834785116570000040477", "codigo_barras": "50991165700000404770000000000000000019383478", "pix_copia_cola": "000201teste"}
        doc = documento_da_cobranca(cobranca, "3")
        self.assertEqual(doc.beneficiario_documento, "20.983.885/0001-01")
        self.assertEqual(doc.unidade, "Unidade Patos-PB")
        self.assertNotIn("TARIFA", " ".join(doc.descricao).upper())
        pdf = gerar_pdf([doc, doc])
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertEqual(pdf.count(b"/Type /Page\n") + pdf.count(b"/Type /Page "), 2)


class LoteTest(unittest.TestCase):
    def test_lote_pelo_mapa_pula_paga_e_gera_pdf(self):
        servico, falsa = _servico()
        lote = servico.iniciar("3", {"mapa": "332038"})
        self.assertEqual(lote["situacao"], "pronto", lote)
        self.assertEqual(lote["total"], 2)  # a paga fica de fora
        self.assertEqual(lote["gerados"], 2)
        self.assertTrue(any("paga" in p for p in lote["pulados"]))
        lista = [c[2] for c in falsa.chamadas if c[1].endswith("/v1/integrations/payments")]
        self.assertEqual(lista[0]["map"], "332038")
        conteudo, nome = servico.pdf(lote["id"])
        self.assertTrue(conteudo.startswith(b"%PDF"))
        self.assertTrue(nome.endswith(".pdf"))

    def test_lote_por_notas_consulta_cada_nf(self):
        servico, falsa = _servico()
        lote = servico.iniciar("3", {"notas": "849136 849137"})
        self.assertEqual(lote["situacao"], "pronto")
        notas = [c[2].get("invoice") for c in falsa.chamadas if c[1].endswith("/v1/integrations/payments")]
        self.assertEqual(notas, ["849136", "849137"])
        self.assertEqual(lote["gerados"], 2)  # a lista falsa devolve as mesmas cobranças: sem repetir

    def test_um_lote_por_vez(self):
        servico, _ = _servico()
        servico._lotes["x"] = {"id": "x", "situacao": "andamento", "iniciado_em": "0", "pdf": b""}
        with self.assertRaises(LoteOcupado):
            servico.iniciar("3", {"mapa": "1"})

    def test_payip_fora_termina_com_erro_sem_travar(self):
        dormidas = []
        servico, _ = _servico(_PayipFalsa(status_lista=503), dormidas)
        lote = servico.iniciar("3", {"mapa": "1"})
        self.assertEqual(lote["situacao"], "erro")
        self.assertIn("PayIp", lote["erro"])
        self.assertTrue(dormidas)  # esperou antes de desistir

    def test_pdf_de_uma_cobranca(self):
        servico, _ = _servico()
        cobranca, pdf = servico.pdf_da_cobranca("3", COB_BOLETO)
        self.assertEqual(cobranca["cliente_codigo"], "3491")
        self.assertTrue(pdf.startswith(b"%PDF"))


if __name__ == "__main__":
    unittest.main()
