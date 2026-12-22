import pytest

from bot_api.services.entrega_acompanhamento_service import consultar
from bot_api.services.liga_entrega_roster import chave_pessoa

MOTORISTAS = {"7502": ("JOAO DA SILVA", "PATOS"), "9010": ("PEDRO SOUZA", "SUME")}
AJUDANTES = {"7343": ("JOSE ANTONIO DE MARIA NETO", "PATOS"), "7502": ("ANTONIO JOAO", "PATOS")}


def _row(mapa, motorista, ajudantes=(), **extra):
    base = {"data": "2026-11-0" + mapa[-1], "filial": "PATOS", "mapa": mapa, "placa": "ABC1D23", "rota": "PATOS (10)",
            "motorista": motorista, "ajudantes": list(ajudantes), "entregas": 10, "prevista_min": 600,
            "jornada_min": 700, "dif_jornada_min": 100, "ocupacao_pallets_pct": 80.0, "pernoite": False}
    base.update(extra)
    return base


DASH = {"competencia": "2026-11", "rows": [
    _row("1", "7502", ["7343"]),
    _row("2", "7502", jornada_min=800, ocupacao_pallets_pct=None, ocupacao_percentual=60.0),
    _row("3", "1111", ["7502"]),
    _row("4", "9010", filial="SUME"),
]}


def test_busca_por_codigo_separa_motorista_e_ajudante_com_o_mesmo_codigo():
    result = consultar(DASH, busca="7502", motoristas=MOTORISTAS, ajudantes=AJUDANTES)
    pessoas = {(c["funcao"], c["nome"]): c for c in result["colaboradores"]}
    motorista = pessoas[("MOTORISTA", "JOAO DA SILVA")]
    assert [m["mapa"] for m in motorista["mapas"]] == ["2", "1"]
    assert motorista["resumo"]["mapas"] == 2
    assert motorista["resumo"]["acima_12h"] == 1
    assert motorista["resumo"]["ocupacao_media_pct"] == 70.0
    assert motorista["mapas"][0]["ocupacao_fonte"] == "peso"
    assert [m["mapa"] for m in pessoas[("AJUDANTE", "ANTONIO JOAO")]["mapas"]] == ["3"]


def test_busca_por_nome_acha_ajudante_sem_acento_e_por_partes():
    result = consultar(DASH, busca="josé neto", motoristas=MOTORISTAS, ajudantes=AJUDANTES)
    assert [(c["funcao"], c["codigo"]) for c in result["colaboradores"]] == [("AJUDANTE", "7343")]
    assert result["colaboradores"][0]["mapas"][0]["mapa"] == "1"


def test_filtro_de_filial_e_chave_por_revenda():
    result = consultar(DASH, busca="pedro", motoristas=MOTORISTAS, ajudantes=AJUDANTES, filial="patos")
    assert result["colaboradores"] == []
    assert chave_pessoa("9010", "SUME") == "9010"


def test_sem_busca_nao_lista_ninguem():
    with pytest.raises(ValueError):
        consultar(DASH, busca=" ", motoristas=MOTORISTAS, ajudantes=AJUDANTES)


def test_codigo_sem_cadastro_aparece_como_sem_cadastro():
    result = consultar(DASH, busca="1111", motoristas=MOTORISTAS, ajudantes=AJUDANTES)
    assert result["colaboradores"][0]["nome"] == "Sem cadastro"


def test_linha_traz_caixas_e_vuc_para_a_ficha_de_integracao():
    dash = {"competencia": "2026-11", "rows": [
        _row("1", "7502", cx_carregadas=320.0, caixas=300.0, caminhao_descricao="Vuc 3/4"),
        _row("2", "7502", caixas=410.5, caminhao_descricao="Truck"),
        _row("3", "7502"),
    ]}
    pessoa = consultar(dash, busca="joao da silva", motoristas=MOTORISTAS, ajudantes={})["colaboradores"][0]
    assert [(m["mapa"], m["caixas"], m["vuc"]) for m in pessoa["mapas"]] == [("3", None, None), ("2", 410.5, False), ("1", 320.0, True)]
