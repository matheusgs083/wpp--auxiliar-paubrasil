from __future__ import annotations

from tempfile import TemporaryDirectory
import unittest

from bot_api.services.liga_entrega_status_service import LigaEntregaStatusService


class LigaEntregaStatusServiceTests(unittest.TestCase):
    def test_sincroniza_roster_substitui_elenco_e_preserva_status(self) -> None:
        with TemporaryDirectory() as temp:
            service = LigaEntregaStatusService(f"{temp}/liga.json")
            anterior = {
                "7302": {"cod": "7302", "nome": "ADRIANO", "filial": "PATOS", "funcao": "MOTORISTA", "active": True},
            }
            novo = {
                "9093": {"cod": "9093", "nome": "CASSIO", "filial": "SUME", "funcao": "AJUDANTE", "active": True},
            }
            service.ensure_roster(competencia="2026-12", membros=anterior)
            service.set_status(competencia="2026-12", cod="7302", status="ferias")

            self.assertEqual(service.sync_roster(competencia="2026-12", membros=novo), novo)
            self.assertEqual(service.roster("2026-12"), novo)
            self.assertEqual(service.statuses("2026-12"), {"7302": "ferias"})

    def test_inicializa_roster_uma_vez_sem_substituir_equipe_existente(self) -> None:
        with TemporaryDirectory() as temp:
            service = LigaEntregaStatusService(f"{temp}/liga.json")
            inicial = {
                "7302": {"cod": "7302", "nome": "ADRIANO", "filial": "PATOS", "funcao": "MOTORISTA", "active": True},
            }
            self.assertEqual(service.ensure_roster(competencia="2026-12", membros=inicial), inicial)

            posterior = {
                "9093": {"cod": "9093", "nome": "CASSIO", "filial": "SUME", "funcao": "AJUDANTE", "active": True},
            }
            self.assertEqual(service.ensure_roster(competencia="2026-12", membros=posterior), inicial)
            self.assertEqual(service.roster("2026-12"), inicial)


if __name__ == "__main__":
    unittest.main()
