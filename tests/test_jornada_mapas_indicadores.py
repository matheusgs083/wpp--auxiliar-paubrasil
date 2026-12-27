from __future__ import annotations

from pathlib import Path

import pytest

from bot_api.services.jornada_mapas_indicadores_service import JornadaMapasIndicadoresService
from bot_api.services.jornada_mapas_justificativas_service import (
    JornadaMapasJustificativasService,
    jornada_mapa_id,
)


class FakeRawSql:
    def __init__(self, rows: dict[str, list[dict]]) -> None:
        self.rows = rows

    def rows_for_routine(self, *, routine, competencia, period):
        return [{"source_key": routine, "filename": "030805_PATOS.csv", "payload": row} for row in self.rows.get(routine, [])]


def _linha_030805(**campos):
    base = {"Data": "07112026", "UNB": "3", "Mapa": "029240", "Placa": "TOT4F49", "Entregas": "046",
            "CxCarreg": "0000193,54", "CxEntreg": "0000190,54", "PesoCargaKG": "0010262,00",
            "CapacidadeVeiculoKG": "0012000,00", "Ocup.": "085,52",
            "HrSai": "07:41", "HrEntr": "23:47", "TmpoInterno": "00:09", "TempoPrev": "10:22"}
    return base | campos


def _linha_031120(**campos):
    base = {"UNB": "3", "Mapa": "029240", "DtOper": "07112026", "HrOper": "07:41", "Fase": "Saída Cdd/Fab"}
    return base | campos


def _dashboard(*linhas, justificativas=None, portaria=None):
    service = JornadaMapasIndicadoresService(
        raw_sql_import_service=FakeRawSql({"030805_LIGA": list(linhas), "031120_BOT": list(portaria or [])}),
        justificativas_service=justificativas,
    )
    return service.build_dashboard(competencia="2026-11")


@pytest.mark.parametrize("hr_sai, hr_entr, interno, previsto, final, jornada, dif", [
    # Linhas da planilha "Jornada Patos / Sumé" usada como modelo.
    ("07:41", "23:47", "00:09", "10:22", "23:56", 15 * 60 + 15, 4 * 60 + 53),
    ("06:12", "21:43", "00:42", "23:24", "22:25", 15 * 60 + 13, -(8 * 60 + 11)),
    ("07:28", "22:02", "01:06", "07:39", "23:08", 14 * 60 + 40, 7 * 60 + 1),
])
def test_horarios_da_jornada_batem_com_a_planilha(hr_sai, hr_entr, interno, previsto, final, jornada, dif):
    row = _dashboard(_linha_030805(HrSai=hr_sai, HrEntr=hr_entr, TmpoInterno=interno, TempoPrev=previsto))["rows"][0]
    assert row["inicio_jornada"] == hr_sai
    assert row["hora_entrada"] == hr_entr
    assert row["hora_final"] == final
    assert row["jornada_min"] == jornada
    assert row["dif_jornada_min"] == dif


def test_jornada_que_passa_da_meia_noite():
    row = _dashboard(_linha_030805(HrSai="08:00", HrEntr="23:50", TmpoInterno="00:30"))["rows"][0]
    assert row["hora_final"] == "00:20"
    assert row["jornada_min"] == 15 * 60 + 20


def test_pernoite_e_confirmado_pela_data_de_entrada_da_portaria():
    row = _dashboard(
        _linha_030805(HrSai="08:00", HrEntr="22:00", TmpoInterno="00:00", TempoPrev="14:30"),
        portaria=[
            _linha_031120(),
            _linha_031120(Fase="Entrada Cdd/Fab", DtOper="08112026", HrOper="02:10"),
        ],
    )["rows"][0]
    assert row["pernoite"] is True
    assert row["pernoite_fonte"] == "031120"
    assert row["saida_data_031120"] == "2026-11-07"
    assert row["entrada_data_031120"] == "2026-11-08"
    assert row["jornada_min"] == 13 * 60
    assert row["jornada_excedente_min"] == -(90)


def test_rota_longa_sem_entrada_no_dia_seguinte_nao_vira_pernoite():
    row = _dashboard(
        _linha_030805(TempoPrev="28:33"),
        portaria=[
            _linha_031120(),
            _linha_031120(Fase="Entrada Cdd/Fab", DtOper="07112026", HrOper="23:47"),
        ],
    )["rows"][0]
    assert row["pernoite"] is False
    assert row["pernoite_fonte"] == ""
    assert row["prevista_min"] == 28 * 60 + 33


def test_sem_horario_nao_inventa_jornada():
    row = _dashboard(_linha_030805(HrSai="", TempoPrev=""))["rows"][0]
    assert row["inicio_jornada"] == ""
    assert row["jornada_min"] is None
    assert row["dif_jornada_min"] is None


def test_justificativa_de_ocupacao_e_separada_da_de_jornada(tmp_path: Path):
    store = JornadaMapasJustificativasService(tmp_path / "just.json")
    row = _dashboard(_linha_030805(), justificativas=store)["rows"][0]
    assert row["justificativa_id"] != row["ocupacao_justificativa_id"]
    # A chave da jornada continua a mesma de antes (dados já salvos não se perdem).
    assert row["justificativa_id"] == jornada_mapa_id({k: row[k] for k in ("competencia", "data", "filial", "mapa")})

    store.save(row, "Carga fracionada", actor="teste", tipo="ocupacao")
    row = _dashboard(_linha_030805(), justificativas=store)["rows"][0]
    assert row["ocupacao_justificada"] is True
    assert row["ocupacao_justificativa"]["text"] == "Carga fracionada"
    assert row["ocupacao_justificativa"]["tipo"] == "ocupacao"
    assert row["justificada"] is False


def test_tipo_de_justificativa_invalido():
    with pytest.raises(ValueError):
        jornada_mapa_id({"competencia": "2026-11", "data": "2026-11-07", "filial": "PATOS", "mapa": "1"}, "outro")


class FakeRawSqlComEntregas(FakeRawSql):
    def __init__(self, rows, clientes_por_mapa):
        super().__init__(rows)
        self.clientes_por_mapa = clientes_por_mapa
        self.chamadas = []

    def fetch_030237_map_clients(self, *, competencia, keys):
        self.chamadas.append((competencia, list(keys)))
        return {chave: set(clientes) for chave, clientes in self.clientes_por_mapa.items() if chave in keys}


class FakeDClientes:
    def __init__(self, cidades):
        self.cidades = cidades

    def lookup_liga_clientes(self, keys):
        return {chave: {"cidade": self.cidades[chave]} for chave in keys if chave in self.cidades}


def _dashboard_extra(linha, clientes_por_mapa, cidades):
    raw = FakeRawSqlComEntregas({"030805_LIGA": [linha]}, clientes_por_mapa)
    service = JornadaMapasIndicadoresService(raw_sql_import_service=raw, dclientes_query_service=FakeDClientes(cidades))
    return service.build_dashboard(competencia="2026-12"), raw


def test_carga_extra_ganha_rota_pelas_cidades_dos_clientes_entregues():
    linha = _linha_030805(Data="16122026", Mapa="098197", CargaAtual="Extra")
    clientes = {("3", "98197"): {"9983", "100", "200", "300"}}
    cidades = {("3", "9983"): "Varzea", ("3", "100"): "PATOS", ("3", "200"): "PATOS", ("3", "300"): "SAO MAMEDE"}
    dashboard, raw = _dashboard_extra(linha, clientes, cidades)
    row = dashboard["rows"][0]
    assert row["rota"] == "PATOS (2) / SAO MAMEDE (1) / VARZEA (1)"
    assert row["rota_fonte"] == "030237"
    assert raw.chamadas == [("2026-12", [("3", "98197")])]


def test_carga_extra_sem_entregas_na_030237_vira_carga_extra():
    linha = _linha_030805(Data="16122026", Mapa="098207", CargaAtual="Extra")
    row = _dashboard_extra(linha, {}, {})[0]["rows"][0]
    assert row["rota"] == "Carga extra"
    assert row["rota_fonte"] == "030805"


def test_mapa_roteirizado_sem_entregas_continua_nao_informado():
    linha = _linha_030805(Data="16122026", Mapa="098300", CargaAtual="Roteriz")
    row = _dashboard_extra(linha, {}, {})[0]["rows"][0]
    assert row["rota"] == "Não informada"


def test_mapa_da_031149_nao_consulta_as_entregas():
    planejado = {"Filial": "3", "Mapa": "29240", "Data Entrega": "07/11/2026", "Cidades +Entregas": "MONTEIRO (57)"}
    raw = FakeRawSqlComEntregas({"03114902_BOT": [planejado], "030805_LIGA": [_linha_030805()]}, {})
    row = JornadaMapasIndicadoresService(raw_sql_import_service=raw, dclientes_query_service=FakeDClientes({})).build_dashboard(competencia="2026-11")["rows"][0]
    assert row["rota"] == "MONTEIRO (57)"
    assert raw.chamadas == []


class FakeRawSqlComMarca(FakeRawSql):
    def __init__(self, rows):
        super().__init__(rows)
        self.marca = ("v1",)
        self.leituras = 0

    def rows_for_routine(self, **kwargs):
        self.leituras += 1
        return super().rows_for_routine(**kwargs)

    def latest_import_marker(self, *, routines, competencia):
        return self.marca


class FakeJustificativas:
    def __init__(self):
        self.texto = ""

    def annotate(self, rows):
        for row in rows:
            row["justificativa_id"] = "k"
            row["justificativa"] = {"text": self.texto} if self.texto else None
            row["ocupacao_justificativa_id"] = "o"
            row["ocupacao_justificativa"] = None


def test_jornada_reaproveita_a_montagem_e_aplica_justificativa_nova():
    from bot_api.services import jornada_mapas_indicadores_service as modulo

    modulo.limpar_cache_jornada()
    raw = FakeRawSqlComMarca({"030805_LIGA": [_linha_030805()]})
    justificativas = FakeJustificativas()
    service = modulo.JornadaMapasIndicadoresService(raw_sql_import_service=raw, justificativas_service=justificativas)

    primeira = service.build_dashboard(competencia="2026-11")
    leituras = raw.leituras
    justificativas.texto = "Chuva na rota"
    segunda = service.build_dashboard(competencia="2026-11")

    assert raw.leituras == leituras
    assert primeira["rows"][0]["justificada"] is False
    assert segunda["rows"][0]["justificada"] is True
    assert segunda["summary"]["justificados"] == 1


def test_jornada_remonta_quando_uma_rotina_e_reimportada():
    from bot_api.services import jornada_mapas_indicadores_service as modulo

    modulo.limpar_cache_jornada()
    raw = FakeRawSqlComMarca({"030805_LIGA": [_linha_030805()]})
    service = modulo.JornadaMapasIndicadoresService(raw_sql_import_service=raw)
    service.build_dashboard(competencia="2026-11")
    leituras = raw.leituras
    raw.marca = ("v2",)
    service.build_dashboard(competencia="2026-11")
    assert raw.leituras > leituras


def test_jornada_guarda_os_ajudantes_da_030805():
    linha = _linha_030805(CdAju1="07343", CdAju2="00000")
    row = JornadaMapasIndicadoresService(raw_sql_import_service=FakeRawSql({"030805_LIGA": [linha]})).build_dashboard(competencia="2026-11")["rows"][0]
    assert row["ajudantes"] == ["7343"]


def test_consultas_simultaneas_montam_a_tabela_uma_vez_so():
    from concurrent.futures import ThreadPoolExecutor
    from time import sleep

    from bot_api.services import jornada_mapas_indicadores_service as modulo

    class Raw:
        def latest_import_marker(self, **_kwargs):
            return (("030805_LIGA", "2026-12-22"),)

    montagens = []

    class Servico(modulo.JornadaMapasIndicadoresService):
        def _montar_base(self, comp):
            montagens.append(comp)
            sleep(0.1)
            return [], []

    modulo.limpar_cache_jornada()
    try:
        with ThreadPoolExecutor(4) as executor:
            list(executor.map(lambda _i: Servico(raw_sql_import_service=Raw()).build_dashboard(competencia="2026-12"), range(4)))
        assert montagens == ["2026-12"]
    finally:
        modulo.limpar_cache_jornada()


def test_jornada_vencida_responde_na_hora_e_refaz_por_tras(monkeypatch):
    from threading import Event

    from bot_api.services import jornada_mapas_indicadores_service as modulo

    modulo.limpar_cache_jornada()
    raw = FakeRawSqlComMarca({"030805_LIGA": [_linha_030805()]})
    service = modulo.JornadaMapasIndicadoresService(raw_sql_import_service=raw)
    service.build_dashboard(competencia="2026-11")
    leituras = raw.leituras
    liberar, refeita = Event(), Event()
    montar = service._montar_base

    def montagem_lenta(comp):
        assert liberar.wait(5)
        base = montar(comp)
        refeita.set()
        return base

    monkeypatch.setattr(service, "_montar_base", montagem_lenta)
    monkeypatch.setattr(modulo, "CACHE_SEGUNDOS", 0)
    # A montagem está presa: se a consulta esperasse por ela, o teste travaria aqui.
    assert len(service.build_dashboard(competencia="2026-11")["rows"]) == 1
    assert raw.leituras == leituras
    liberar.set()
    assert refeita.wait(5)
    assert raw.leituras > leituras


def test_importacao_deixa_a_jornada_pronta():
    from bot_api.routes.admin_liga_entrega import create_admin_liga_entrega_router
    from bot_api.services import jornada_mapas_indicadores_service as modulo
    from bot_api.tests.test_permissoes_painel import ADMIN, cliente

    modulo.limpar_cache_jornada()
    raw = FakeRawSqlComMarca({"030805_LIGA": [_linha_030805()]})
    avisar = []
    raw.ao_importar = avisar.append
    client = cliente(create_admin_liga_entrega_router, ADMIN, liga_entrega_raw_sql_import_service=raw)
    avisar[0]({"1706_BI_INDICADORES": [{"metadata": {"competencia": "2026-11"}}]})
    assert raw.leituras == 0
    avisar[0]({"030805_LIGA": [{"metadata": {"competencia": "2026-11"}}]})
    leituras = raw.leituras
    assert leituras > 0
    resposta = client.get("/api/admin/liga-entrega/indicadores/jornada-mapas?competencia=2026-11")
    assert resposta.status_code == 200
    assert raw.leituras == leituras
    assert len(resposta.json()["rows"]) == 1 and "vehicles" not in resposta.json()
