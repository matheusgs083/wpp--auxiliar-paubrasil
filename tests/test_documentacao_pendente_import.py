from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from bot_api.services.documentacao_pendente_import_service import DocumentacaoPendenteImportService

CSV = "UNB;Codigo Cliente;Tipo Documento;Nome Arquivo\n3;100;CPF - Cpf;a.pdf\n3;100;RG - Rg;Documento não Encontrado\n"


class DocumentacaoPendenteImportTest(unittest.TestCase):
    def setUp(self) -> None:
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.pasta = Path(pasta.name)
        self.service = DocumentacaoPendenteImportService("postgresql://teste", "reports")

    def test_aceita_a_pasta_que_o_worker_entrega_e_o_arquivo_da_tela(self) -> None:
        arquivo = self.pasta / "031702 bot.csv"
        arquivo.write_text(CSV, encoding="cp1252")
        for origem in (self.pasta, arquivo):
            self.assertEqual(self.service.summarize_source(origem).rows, 1)

    def test_pasta_sem_csv_ou_com_dois_diz_o_motivo(self) -> None:
        with self.assertRaisesRegex(ValueError, "recebi 0"):
            self.service.summarize_source(self.pasta)


if __name__ == "__main__":
    unittest.main()
