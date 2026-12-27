from __future__ import annotations

import unittest
from datetime import date, datetime
from unittest.mock import patch

from bot_api.services import customer_lookup_flow as flow
from bot_api.services.datas_sem_ano import data_sem_ano
from bot_api.services.liga_entrega_dashboard_service import _competencias_from_030805_manifest, _competencias_from_manifest_filenames, canonical_status
from bot_api.services.liga_entrega_import_service import LigaEntregaReportImportService


def lote(referencia: str, *nomes: str) -> dict:
    return {"reference_date": referencia, "files": [{"filename": nome} for nome in nomes]}


class ViradaDeAno(unittest.TestCase):
    def test_data_sem_ano(self) -> None:
        janeiro, dezembro = date(2027, 1, 2), date(2026, 12, 27)
        self.assertEqual(data_sem_ano(31, 12, janeiro), date(2026, 12, 31))
        self.assertEqual(data_sem_ano(5, 1, janeiro), date(2027, 1, 5))
        self.assertEqual(data_sem_ano(1, 5, dezembro), date(2026, 5, 1))
        self.assertEqual(data_sem_ano(28, 11, date(2026, 11, 1)), date(2026, 11, 28), "lote marcado com o início do mês")
        self.assertIsNone(data_sem_ano(31, 2, janeiro))

    def test_arquivo_de_dezembro_enviado_em_janeiro(self) -> None:
        ler = LigaEntregaReportImportService._date_from_filename
        self.assertEqual(ler("0308_31_12.csv", reference_date=date(2027, 1, 1)), date(2026, 12, 31))
        self.assertEqual(ler("0308_04_01.csv", reference_date=date(2027, 1, 5)), date(2027, 1, 4))
        self.assertEqual(_competencias_from_030805_manifest(lote("2027-01-01", "x_31_12.csv")), {"2026-12"})

    def test_janeiro_nao_puxa_lote_do_janeiro_anterior(self) -> None:
        antigo = lote("2026-01-31", "x_15_01.csv")
        self.assertFalse(_competencias_from_manifest_filenames(antigo, "2027-01"))
        self.assertTrue(_competencias_from_manifest_filenames(antigo, "2026-01"))

    def test_ferias_antigas_nao_valem_no_ano_novo(self) -> None:
        self.assertEqual(canonical_status("7213", {}, "2026-11"), "ferias", "mês já apurado não muda")
        self.assertEqual(canonical_status("7213", {}, "2027-01"), "ativo")
        self.assertEqual(canonical_status("7213", {"7213": "ferias"}, "2027-01"), "ferias", "o painel continua mandando")

    def test_whatsapp_entende_dezembro_em_janeiro(self) -> None:
        class Relogio(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2027, 1, 2, 10, tzinfo=tz)

        with patch.object(flow, "datetime", Relogio):
            self.assertEqual(
                flow._normalize_payip_statement_period(date_start="01/12", date_end="31/12"),
                (date(2026, 12, 1), date(2026, 12, 31), False),
            )


if __name__ == "__main__":
    unittest.main()
