from __future__ import annotations

from bot_api.services.dclientes_query_service import DClientesQueryService


def test_liga_lookup_queries_every_operation_by_name():
    # A Liga manda o nome da operação; antes só PATOS e SUMÉ viravam código e as
    # devoluções de Sousa, Guarabira e Bahia ficavam sem GV.
    service = DClientesQueryService.__new__(DClientesQueryService)
    service.database_url = "postgresql://teste"
    service.schema = "reports"
    captured: dict[str, list] = {}

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, query, params):
            captured["params"] = list(params)

        def fetchall(self):
            return [
                {"filial": "0001", "cod_pdv": "10888", "nome_fantasia": "ESPETINHO", "setor_vde": "133", "area_vde": "013", "gv_vde": "2", "gv_vde_resolved": "2"},
                {"filial": "5", "cod_pdv": "5865", "nome_fantasia": "MERC RR", "setor_vde": "600", "area_vde": "", "gv_vde": "6", "gv_vde_resolved": "6"},
            ]

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def cursor(self):
            return Cursor()

    service._connect = lambda **_kwargs: Connection()

    result = service.lookup_liga_clientes([("SOUSA", "10888"), ("GUARABIRA", "5865"), ("PATOS", "1"), ("Sumé", "2"), ("CACULE", "3")])

    assert captured["params"] == ["1", "10888", "5", "5865", "3", "1", "4", "2", "8", "3"]
    assert result[("1", "10888")]["gv"] == "2"
    assert result[("5", "5865")]["gv"] == "6"
