from __future__ import annotations

from bot_api.services.filial_labels import codigo_da_operacao, operacao, operacoes_da_liga
from bot_api.services.liga_entrega_dashboard_service import filial_code_for_liga, filial_from_name
from bot_api.services.liga_entrega_rules_service import LigaEntregaRulesService


def test_as_oito_operacoes_da_drevendas():
    assert operacoes_da_liga() == ["SOUSA", "ITAPORANGA", "PATOS", "SUME", "GUARABIRA", "BRUMADO", "BARRA", "CACULE"]


def test_operacao_por_codigo_nome_e_arquivo():
    assert operacao("3") == "PATOS"
    assert operacao("0004") == "SUME"
    assert operacao("3610008") == "CACULE"
    assert operacao("Sumé") == "SUME"
    assert operacao("7 - BARRA") == "BARRA"
    assert operacao("03.02.24_ITAPORANGA_DEZ.csv") == "ITAPORANGA"
    assert operacao("GUARABIRA_09_12.csv") == "GUARABIRA"
    assert operacao("sem_filial.csv") == ""
    assert codigo_da_operacao("SOUSA") == "1"


def test_dashboard_reconhece_operacoes_novas():
    assert filial_from_name("03.08.05_BRUMADO_08_12.csv") == "BRUMADO"
    assert filial_from_name("PATOS_08_12.csv") == "PATOS"
    assert filial_code_for_liga("CACULE") == "8"
    assert filial_code_for_liga("0002") == "2"


def test_regras_aceitam_qualquer_operacao(tmp_path):
    service = LigaEntregaRulesService(tmp_path / "regras.json")
    regras = service.all_rules(competencia="2026-12")
    assert set(regras) == set(operacoes_da_liga())
    salvo = service.set_rules(competencia="2026-12", operation="Caculé", payload=regras["CACULE"])
    assert salvo["operation"] == "CACULE"
