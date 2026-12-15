from __future__ import annotations

import unittest
from tempfile import TemporaryDirectory

from bot_api.services import liga_entrega_roster
from bot_api.services.liga_entrega_dashboard_service import CANONICAL_MOTORISTAS, canonical_status, codigos_da_liga, equipe_da_liga
from bot_api.services.liga_entrega_status_service import LigaEntregaStatusService

LINHAS = [
    {"codigo_promax": "7302", "nome": "ADRIANO  DINIZ PAULO", "funcao": "MOTORISTA", "filial": "3", "ativo": True},
    {"codigo_promax": "9093", "nome": "CASSIO CAUE", "funcao": "AJUDANTE", "filial": "4", "ativo": True},
    {"codigo_promax": "7480", "nome": "EMANUEL", "funcao": "MOTORISTA", "filial": "3", "ativo": True},
    {"codigo_promax": "7480", "nome": "CARLOS ALBERTO", "funcao": "AJUDANTE", "filial": "3", "ativo": True},
    {"codigo_promax": "7999", "nome": "DESLIGADO", "funcao": "AJUDANTE", "filial": "3", "ativo": False},
    {"codigo_promax": None, "nome": "SO NA CAJU", "funcao": "AJUDANTE", "filial": "3", "ativo": True},
]


class LigaRosterTests(unittest.TestCase):
    def tearDown(self) -> None:
        liga_entrega_roster.definir_fonte(None)

    def test_sem_cadastro_usa_a_lista_de_reserva(self) -> None:
        liga_entrega_roster.definir_fonte(None)
        self.assertEqual(equipe_da_liga()[0], CANONICAL_MOTORISTAS)

    def test_cadastro_define_a_equipe(self) -> None:
        liga_entrega_roster.definir_fonte(lambda: LINHAS)
        motoristas, ajudantes = equipe_da_liga()
        self.assertEqual(motoristas, {"7302": ("ADRIANO DINIZ PAULO", "PATOS"), "7480": ("EMANUEL", "PATOS")})
        self.assertEqual(ajudantes, {"9093": ("CASSIO CAUE", "SUME"), "7480": ("CARLOS ALBERTO", "PATOS")})
        self.assertEqual(codigos_da_liga(), {"7302", "7480", "9093"})
        self.assertEqual(canonical_status("7302"), "ativo")
        self.assertEqual(canonical_status("7999"), "desligado")
        self.assertEqual(canonical_status("6096"), "desligado")  # estava só na lista antiga

    def test_banco_fora_ou_vazio_volta_para_a_reserva(self) -> None:
        def quebra():
            raise RuntimeError("banco fora")

        liga_entrega_roster.definir_fonte(quebra)
        self.assertEqual(equipe_da_liga()[0], CANONICAL_MOTORISTAS)
        liga_entrega_roster.definir_fonte(lambda: [])
        self.assertEqual(equipe_da_liga()[0], CANONICAL_MOTORISTAS)

    def test_assinatura_muda_com_a_equipe(self) -> None:
        a = liga_entrega_roster.assinatura(*liga_entrega_roster.montar_equipe(LINHAS))
        b = liga_entrega_roster.assinatura(*liga_entrega_roster.montar_equipe(LINHAS[:2]))
        self.assertNotEqual(a, b)

    def test_equipe_mensal_sincroniza_com_cadastro_principal_preservando_status(self) -> None:
        with TemporaryDirectory() as temp:
            status = LigaEntregaStatusService(f"{temp}/liga.json")
            status.set_roster(competencia="2026-12", cod="7302", nome="ADRIANO", filial="PATOS", funcao="MOTORISTA")
            status.set_status(competencia="2026-12", cod="7302", status="ferias")
            liga_entrega_roster.definir_fonte(lambda: LINHAS[1:2])

            motoristas, ajudantes = equipe_da_liga(competencia="2026-12", status_service=status)

            self.assertEqual(motoristas, {})
            self.assertEqual(ajudantes, {"9093": ("CASSIO CAUE", "SUME")})
            self.assertEqual(status.statuses("2026-12"), {"7302": "ferias"})

    def test_equipe_mensal_nova_parte_do_cadastro_principal(self) -> None:
        with TemporaryDirectory() as temp:
            status = LigaEntregaStatusService(f"{temp}/liga.json")
            liga_entrega_roster.definir_fonte(lambda: LINHAS[:2])

            motoristas, ajudantes = equipe_da_liga(competencia="2026-12", status_service=status)

            self.assertEqual(motoristas, {"7302": ("ADRIANO DINIZ PAULO", "PATOS")})
            self.assertEqual(ajudantes, {"9093": ("CASSIO CAUE", "SUME")})
            self.assertEqual(
                status.roster("2026-12"),
                {
                    "7302": {"cod": "7302", "nome": "ADRIANO DINIZ PAULO", "filial": "PATOS", "funcao": "MOTORISTA", "active": True},
                    "9093": {"cod": "9093", "nome": "CASSIO CAUE", "filial": "SUME", "funcao": "AJUDANTE", "active": True},
                },
            )


if __name__ == "__main__":
    unittest.main()


def test_same_code_in_two_operations_are_two_people():
    from bot_api.services.liga_entrega_roster import chave_pessoa, codigo_promax, montar_equipe

    motoristas, _ = montar_equipe([
        {"codigo_promax": "20", "nome": "SOUSA X", "funcao": "MOTORISTA", "filial": "1", "ativo": True},
        {"codigo_promax": "20", "nome": "ROMARIO", "funcao": "MOTORISTA", "filial": "3", "ativo": True},
        {"codigo_promax": "20", "nome": "GBA Y", "funcao": "MOTORISTA", "filial": "5", "ativo": True},
    ])

    assert motoristas["20"] == ("ROMARIO", "PATOS")
    assert motoristas[chave_pessoa("20", "SOUSA")] == ("SOUSA X", "SOUSA")
    assert motoristas[chave_pessoa("20", "GUARABIRA")] == ("GBA Y", "GUARABIRA")
    assert chave_pessoa("20", "SUME") == "20"  # Patos e Sumé seguem com o código puro
    assert chave_pessoa(chave_pessoa("20", "GUARABIRA"), "PATOS") == chave_pessoa("20", "GUARABIRA")
    assert codigo_promax(chave_pessoa("7302", "CACULE")) == "7302"


def test_month_roster_keeps_driver_and_helper_with_the_same_code(tmp_path):
    # O Promax numera motoristas e ajudantes em listas separadas: o 7480 é o
    # motorista Emanuel e também o ajudante Carlos Alberto. O ajudante apagava o
    # motorista da equipe do mês.
    from bot_api.services import liga_entrega_roster
    from bot_api.services.liga_entrega_dashboard_service import equipe_da_liga
    from bot_api.services.liga_entrega_status_service import LigaEntregaStatusService

    status = LigaEntregaStatusService(tmp_path / "status.json")
    liga_entrega_roster.definir_fonte(lambda: [
        {"codigo_promax": "7480", "nome": "EMANUEL DA SILVA GUEDES", "funcao": "MOTORISTA", "filial": "3", "ativo": True},
        {"codigo_promax": "7480", "nome": "CARLOS ALBERTO", "funcao": "AJUDANTE", "filial": "3", "ativo": True},
    ])
    try:
        motoristas, ajudantes = equipe_da_liga("2026-12", status)
    finally:
        liga_entrega_roster.definir_fonte(None)

    assert motoristas == {"7480": ("EMANUEL DA SILVA GUEDES", "PATOS")}
    assert ajudantes == {"7480": ("CARLOS ALBERTO", "PATOS")}
    salvo = status.roster("2026-12")["7480"]
    assert sorted(salvo["funcoes"]) == ["AJUDANTE", "MOTORISTA"]
